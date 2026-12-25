"""Validation layer — arithmetic, dates, and per-field confidence.

This is the safety net that makes multi-format extraction trustworthy: we do
not need to extract every bill perfectly on day one, we need to know *which*
bills are wrong. Anything that fails a check is flagged and routed to review.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any

from app.core.config import settings
from app.modules.ocr.services.extract import (
    CANONICAL_FIELDS,
    MONEY_FIELDS,
    REQUIRED_FIELDS,
    ExtractionResult,
    words_to_number,
)
from app.modules.ocr.services.recognize import RecognitionResult

# Nepal VAT rate. If a bill prints VAT, this should hold.
VAT_RATE = 0.13

# Bills are usually settled within days; a 5-year-old bill is suspicious but
# not impossible, so this only produces a flag.
MAX_PAST_YEARS = 6
MAX_FUTURE_DAYS = 370

AMOUNT_TOLERANCE = 1.0  # rupees


@dataclass
class ValidationOutcome:
    is_valid: bool = True
    needs_review: bool = True
    flags: list[dict[str, Any]] = field(default_factory=list)
    checks: dict[str, Any] = field(default_factory=dict)
    field_confidence: dict[str, float] = field(default_factory=dict)
    overall_confidence: float | None = None

    def flag(self, code: str, detail: str, fields: list[str] | None = None) -> None:
        self.flags.append({"code": code, "detail": detail, "fields": fields or []})
        if code not in {"missing_fields", "low_confidence"}:
            self.is_valid = False
        self.needs_review = True

    @property
    def flag_codes(self) -> list[str]:
        return [f["code"] for f in self.flags]

    def to_dict(self) -> dict[str, Any]:
        return {
            "is_valid": self.is_valid,
            "needs_review": self.needs_review,
            "flags": self.flags,
            "checks": self.checks,
            "field_confidence": {k: round(v, 3) for k, v in self.field_confidence.items()},
            "overall_confidence": round(self.overall_confidence, 3)
            if self.overall_confidence is not None
            else None,
        }


def _close(a: float | None, b: float | None, tolerance: float = AMOUNT_TOLERANCE) -> bool:
    if a is None or b is None:
        return False
    return abs(a - b) <= tolerance


def _token_conf_for_bbox(recognition: RecognitionResult, bbox: list[float] | None) -> float | None:
    """Minimum OCR confidence of the tokens overlapping ``bbox``.

    Min, not mean: a single misread digit ruins an amount.
    """
    if not bbox:
        return None
    x0, y0, x1, y1 = bbox
    confs: list[float] = []
    for page in recognition.pages:
        for token in page.tokens:
            tx0, ty0, tx1, ty1 = token.bbox
            if tx1 < x0 or tx0 > x1 or ty1 < y0 or ty0 > y1:
                continue
            overlap_x = min(tx1, x1) - max(tx0, x0)
            overlap_y = min(ty1, y1) - max(ty0, y0)
            if overlap_x > 0 and overlap_y > 0:
                confs.append(token.conf)
    return min(confs) if confs else None


def validate(
    extraction: ExtractionResult,
    recognition: RecognitionResult,
    *,
    llm_agreement: dict[str, bool] | None = None,
) -> ValidationOutcome:
    outcome = ValidationOutcome()
    values = extraction.values()
    items = extraction.items or []

    # ---------------- required fields ----------------
    missing = [
        name
        for name in REQUIRED_FIELDS
        if values.get(name) in (None, "", [])
    ]
    # a bill needs *a* date, in either calendar
    if not values.get("bill_date_ad") and not values.get("bill_date_bs"):
        missing.append("bill_date_ad|bill_date_bs")
    if missing:
        outcome.flag("missing_fields", f"Missing: {', '.join(missing)}", missing)

    # ---------------- line sum ----------------
    if items and isinstance(values.get("sub_total"), (int, float)):
        item_sum = sum(
            float(item.get("amount") or 0) for item in items if isinstance(item.get("amount"), (int, float))
        )
        if item_sum:
            outcome.checks["line_sum"] = {"items_total": item_sum, "sub_total": values["sub_total"]}
            if not _close(item_sum, float(values["sub_total"])):
                outcome.flag(
                    "sum_mismatch",
                    f"items sum {item_sum:.2f} != sub_total {values['sub_total']:.2f}",
                    ["sub_total"],
                )

    # ---------------- totals math ----------------
    sub_total = values.get("sub_total")
    discount = values.get("discount") or 0
    vat = values.get("vat") or 0
    total = values.get("total")
    if isinstance(total, (int, float)) and isinstance(sub_total, (int, float)):
        expected = float(sub_total) - float(discount) + float(vat)
        outcome.checks["total_math"] = {"expected": round(expected, 2), "total": total}
        if not _close(expected, float(total)):
            outcome.flag(
                "total_mismatch",
                f"sub_total - discount + vat = {expected:.2f} but total = {total:.2f}",
                ["total"],
            )

    # ---------------- VAT rate ----------------
    taxable = values.get("taxable")
    if isinstance(vat, (int, float)) and isinstance(taxable, (int, float)) and taxable:
        expected_vat = float(taxable) * VAT_RATE
        outcome.checks["vat_rate"] = {"expected": round(expected_vat, 2), "vat": vat}
        if abs(expected_vat - float(vat)) > max(2.0, expected_vat * 0.02):
            outcome.flag(
                "vat_mismatch",
                f"13% of {taxable} = {expected_vat:.2f} but vat = {vat}",
                ["vat", "taxable"],
            )

    # ---------------- amount in words ----------------
    if values.get("in_words") and isinstance(total, (int, float)):
        parsed_words = words_to_number(str(values["in_words"]))
        outcome.checks["in_words"] = {"parsed": parsed_words, "total": total}
        if parsed_words is not None and not _close(parsed_words, float(total), tolerance=1.0):
            outcome.flag(
                "words_mismatch",
                f"amount in words ({parsed_words:.2f}) != total ({total:.2f})",
                ["total", "in_words"],
            )

    # ---------------- dates ----------------
    for name in ("bill_date_ad", "bill_date_bs"):
        value = values.get(name)
        if not value:
            continue
        try:
            parsed = date.fromisoformat(str(value))
        except ValueError:
            outcome.flag("date_parse_error", f"{name} is not a valid date: {value}", [name])
            continue
        # BS years run ~56y ahead of AD, so only AD dates get a range check;
        # BS correctness is enforced by the BS -> AD round-trip below.
        if name != "bill_date_ad":
            if not (1975 <= parsed.year <= 2100):
                outcome.flag("date_out_of_range", f"{name} outside BS range: {value}", [name])
            continue
        today = date.today()
        if parsed > today + timedelta(days=MAX_FUTURE_DAYS):
            outcome.flag("date_out_of_range", f"{name} is in the future: {value}", [name])
        elif parsed < today.replace(year=today.year - MAX_PAST_YEARS):
            outcome.flag("date_out_of_range", f"{name} is more than {MAX_PAST_YEARS}y old: {value}", [name])
    if values.get("bill_date_ad") and values.get("bill_date_bs"):
        # Both present: they must describe the same day (BS -> AD round trip).
        try:
            from nepali_datetime import date as NepaliDate

            bs_year, bs_month, bs_day = str(values["bill_date_bs"]).split("-")
            converted = NepaliDate(int(bs_year), int(bs_month), int(bs_day)).to_datetime_date()
            if converted.isoformat() != str(values["bill_date_ad"]):
                outcome.flag(
                    "date_calendar_mismatch",
                    f"BS {values['bill_date_bs']} -> {converted.isoformat()} != AD {values['bill_date_ad']}",
                    ["bill_date_ad", "bill_date_bs"],
                )
        except Exception:
            pass

    # ---------------- identifiers ----------------
    pan = values.get("issuer_pan")
    if pan and not re.fullmatch(r"\d{9}", str(pan)):
        outcome.flag("pan_format", f"PAN '{pan}' is not 9 digits", ["issuer_pan"])

    contact = values.get("contact")
    if contact and not re.fullmatch(r"\+?[\d\s-]{7,15}", str(contact)):
        outcome.flag("contact_format", f"contact '{contact}' is not phone-like", ["contact"])

    age = values.get("age")
    if isinstance(age, (int, float)) and not (0 <= float(age) <= 120):
        outcome.flag("age_out_of_range", f"age {age} outside 0-120", ["age"])

    for name in MONEY_FIELDS:
        value = values.get(name)
        if isinstance(value, (int, float)) and float(value) < 0:
            outcome.flag("negative_amount", f"{name} is negative ({value})", [name])

    # ---------------- per-field confidence ----------------
    llm_agreement = llm_agreement or {}
    for name in CANONICAL_FIELDS:
        field_obj = extraction.fields.get(name)
        if field_obj is None or field_obj.value in (None, "", []):
            outcome.field_confidence[name] = 0.0
            continue
        token_conf = _token_conf_for_bbox(recognition, field_obj.bbox)
        if token_conf is None:
            token_conf = recognition.confidence or 0.5
        anchor_quality = field_obj.confidence
        passed = 1.0 if outcome.is_valid else 0.6
        agreement = 0.7  # neutral when the LLM was not consulted
        if name in llm_agreement:
            agreement = 1.0 if llm_agreement[name] else 0.2
        composite = (
            0.45 * float(token_conf)
            + 0.25 * float(anchor_quality)
            + 0.20 * passed
            + 0.10 * agreement
        )
        outcome.field_confidence[name] = round(min(1.0, max(0.0, composite)), 4)

    present = [c for c in outcome.field_confidence.values() if c > 0]
    outcome.overall_confidence = round(sum(present) / len(present), 4) if present else 0.0

    # ---------------- review decision ----------------
    low_conf = [
        name
        for name, conf in outcome.field_confidence.items()
        if name in REQUIRED_FIELDS and 0 < conf < settings.OCR_CONFIDENCE_THRESHOLD
    ]
    if low_conf:
        outcome.flag("low_confidence", f"Low confidence: {', '.join(low_conf)}", low_conf)

    auto_accept = (
        settings.OCR_AUTO_ACCEPT
        and not outcome.flags
        and outcome.overall_confidence is not None
        and outcome.overall_confidence >= settings.OCR_CONFIDENCE_THRESHOLD
    )
    outcome.needs_review = not auto_accept
    outcome.is_valid = outcome.is_valid and bool(
        [name for name in REQUIRED_FIELDS if outcome.field_confidence.get(name, 0) > 0]
    )
    return outcome


# ---------------------------------------------------------------------------
# Canonical nested-document validation (all entity types / remote engine)
# ---------------------------------------------------------------------------

def _parse_date_any(value: Any) -> date | None:
    if not value:
        return None
    text = str(value).strip()
    if not text:
        return None
    for fmt in ("%Y-%m-%d", "%Y/%m/%d", "%d-%m-%Y", "%d/%m/%Y", "%Y.%m.%d", "%Y%m%d"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


def _flatten_present(doc: Any) -> dict[str, Any]:
    from app.modules.ocr.services.document_schema import flatten_document

    flat = flatten_document(doc)
    return {
        path: value
        for path, value in flat.items()
        if value not in (None, "", []) and not isinstance(value, (dict,))
    }


def validate_document(
    doc: dict[str, Any],
    *,
    entity_type: str,
    field_confidence: dict[str, float] | None = None,
    default_confidence: float | None = None,
    page_flags: list[dict[str, Any]] | None = None,
    requested_entity_type: str | None = None,
) -> ValidationOutcome:
    """Validate and score a canonical nested document.

    ``field_confidence`` is keyed by dotted canonical path (including list
    indexes, e.g. ``line_items.0.amount``).  Unknown/missing paths get 0.0.
    """
    from app.modules.ocr.services.document_schema import (
        LIST_ITEM_FIELDS,
        MONEY_FIELDS as CANON_MONEY_FIELDS,
        required_paths,
    )

    outcome = ValidationOutcome()
    if field_confidence is None:
        field_confidence = {}
    default_conf = (
        float(default_confidence)
        if default_confidence is not None
        else float(getattr(settings, "OCR_REMOTE_FIELD_CONFIDENCE", 0.8))
    )

    if page_flags:
        for flag in page_flags:
            if not isinstance(flag, dict):
                continue
            code = str(flag.get("code") or "page_issue")
            detail = str(flag.get("detail") or code)
            fields = flag.get("fields") if isinstance(flag.get("fields"), list) else []
            outcome.flags.append({"code": code, "detail": detail, "fields": fields})
            outcome.needs_review = True

    requested = requested_entity_type or entity_type
    detected = doc.get("document_type")
    if requested and requested != "auto" and detected and detected != requested:
        outcome.flag(
            "document_type_mismatch",
            f"Requested '{requested}' but remote detected '{detected}'",
            ["document_type"],
        )

    # ---------------- required ----------------
    missing = []
    for path in required_paths(entity_type):
        cur: Any = doc
        for part in path.split("."):
            if isinstance(cur, dict):
                cur = cur.get(part)
            elif isinstance(cur, list) and part.isdigit() and int(part) < len(cur):
                cur = cur[int(part)]
            else:
                cur = None
            if cur is None:
                break
        if cur in (None, "", []):
            missing.append(path)
    if missing:
        outcome.flag("missing_fields", f"Missing: {', '.join(missing)}", missing)

    # ---------------- arithmetic / financials ----------------
    financials = doc.get("financials") or {}
    line_items = doc.get("line_items") or []
    subtotal = financials.get("subtotal")
    discount = financials.get("discount") or 0
    vat = financials.get("vat_tax") or 0
    total = financials.get("grand_total")
    taxable = financials.get("taxable")

    item_amounts = [
        (idx, item.get("amount"))
        for idx, item in enumerate(line_items)
        if isinstance(item, dict) and isinstance(item.get("amount"), (int, float))
    ]
    if item_amounts and isinstance(subtotal, (int, float)):
        item_sum = sum(float(v) for _, v in item_amounts)
        outcome.checks["line_sum"] = {"items_total": item_sum, "subtotal": subtotal}
        if item_sum and not _close(item_sum, float(subtotal)):
            outcome.flag(
                "sum_mismatch",
                f"line_items sum {item_sum:.2f} != subtotal {float(subtotal):.2f}",
                ["financials.subtotal"],
            )
    if isinstance(total, (int, float)) and isinstance(subtotal, (int, float)):
        expected = float(subtotal) - float(discount) + float(vat)
        outcome.checks["total_math"] = {"expected": round(expected, 2), "grand_total": total}
        if not _close(expected, float(total)):
            outcome.flag(
                "total_mismatch",
                f"subtotal - discount + vat_tax = {expected:.2f} but grand_total = {float(total):.2f}",
                ["financials.grand_total"],
            )
    if isinstance(vat, (int, float)) and isinstance(taxable, (int, float)) and taxable:
        expected_vat = float(taxable) * VAT_RATE
        outcome.checks["vat_rate"] = {"expected": round(expected_vat, 2), "vat_tax": vat}
        if abs(expected_vat - float(vat)) > max(2.0, expected_vat * 0.02):
            outcome.flag(
                "vat_mismatch",
                f"13% of {taxable} = {expected_vat:.2f} but vat_tax = {vat}",
                ["financials.vat_tax", "financials.taxable"],
            )
    if financials.get("amount_in_words") and isinstance(total, (int, float)):
        parsed_words = words_to_number(str(financials["amount_in_words"]))
        outcome.checks["in_words"] = {"parsed": parsed_words, "grand_total": total}
        if parsed_words is not None and not _close(parsed_words, float(total), tolerance=1.0):
            outcome.flag(
                "words_mismatch",
                f"amount in words ({parsed_words:.2f}) != grand_total ({float(total):.2f})",
                ["financials.amount_in_words", "financials.grand_total"],
            )

    # ---------------- dates ----------------
    date_paths = [
        ("bill.date_ad", True),
        ("bill.date", False),
        ("bill.date_bs", "bs"),
        ("clinical.admission_date", False),
        ("clinical.discharge_date", False),
        ("clinical.admission_time", False),
        ("clinical.discharge_time", False),
    ]
    for path, mode in date_paths:
        value = _get_doc_path(doc, path)
        if not value:
            continue
        if mode is True:
            parsed = _parse_date_any(value)
            if parsed is None:
                outcome.flag("date_parse_error", f"{path} is not a valid date: {value}", [path])
                continue
            today = date.today()
            if parsed > today + timedelta(days=MAX_FUTURE_DAYS):
                outcome.flag("date_out_of_range", f"{path} is in the future: {value}", [path])
            else:
                try:
                    cutoff = today.replace(year=today.year - MAX_PAST_YEARS)
                    if parsed < cutoff:
                        outcome.flag(
                            "date_out_of_range",
                            f"{path} is more than {MAX_PAST_YEARS}y old: {value}",
                            [path],
                        )
                except ValueError:
                    pass
        elif mode == "bs":
            text = str(value).strip()
            match = re.fullmatch(r"(\d{4})[-/](\d{1,2})[-/](\d{1,2})", text)
            if not match:
                outcome.flag(
                    "date_parse_error",
                    f"{path} is not a valid BS date (YYYY-MM-DD): {value}",
                    [path],
                )
            elif not (1975 <= int(match.group(1)) <= 2100):
                outcome.flag("date_out_of_range", f"{path} outside BS range: {value}", [path])
        else:
            # date/time as written: validate only when it clearly looks like a full date.
            text = str(value).strip()
            if re.search(r"\d{4}[-/]\d{1,2}[-/]\d{1,2}", text):
                parsed = _parse_date_any(text[:10])
                if parsed is None:
                    outcome.flag("date_parse_error", f"{path} is not a valid date: {value}", [path])

    ad_date = _get_doc_path(doc, "bill.date_ad")
    bs_date = _get_doc_path(doc, "bill.date_bs")
    if ad_date and bs_date:
        try:
            from nepali_datetime import date as NepaliDate

            bs_year, bs_month, bs_day = re.split(r"[-/]", str(bs_date))
            converted = NepaliDate(int(bs_year), int(bs_month), int(bs_day)).to_datetime_date()
            parsed_ad = _parse_date_any(ad_date)
            if parsed_ad and converted != parsed_ad:
                outcome.flag(
                    "date_calendar_mismatch",
                    f"BS {bs_date} -> {converted.isoformat()} != AD {ad_date}",
                    ["bill.date_ad", "bill.date_bs"],
                )
        except Exception:
            pass

    # ---------------- identifiers / demographics ----------------
    pan = _get_doc_path(doc, "facility.pan_vat_registration")
    if pan and not re.fullmatch(r"\d{9}", str(pan).strip()):
        outcome.flag(
            "pan_format",
            f"PAN/VAT '{pan}' is not 9 digits",
            ["facility.pan_vat_registration"],
        )
    contact = _get_doc_path(doc, "patient.contact") or _get_doc_path(doc, "facility.phone")
    if contact and not re.fullmatch(r"\+?[\d\s-]{7,18}", str(contact).strip()):
        outcome.flag("contact_format", f"contact '{contact}' is not phone-like", ["patient.contact"])
    age = _get_doc_path(doc, "patient.age")
    age_num = None
    if age not in (None, ""):
        from app.modules.ocr.services.document_schema import parse_number

        age_num = parse_number(age)
    if isinstance(age_num, (int, float)) and not (0 <= float(age_num) <= 120):
        outcome.flag("age_out_of_range", f"age {age} outside 0-120", ["patient.age"])
    sex = _get_doc_path(doc, "patient.sex")
    if sex and str(sex).strip().lower() not in {
        "m", "f", "o", "male", "female", "other", "unknown", "purush", "mahila", "पुरुष", "महिला",
    }:
        # Informational only for unusual local spellings; still useful review signal.
        outcome.flag("sex_format", f"Unrecognised sex value: {sex}", ["patient.sex"])

    # negative amounts
    for key in CANON_MONEY_FIELDS:
        value = financials.get(key)
        if isinstance(value, (int, float)) and float(value) < 0:
            outcome.flag("negative_amount", f"financials.{key} is negative ({value})", [f"financials.{key}"])
    for list_name in ("line_items", "medications", "procedures"):
        for idx, item in enumerate(doc.get(list_name) or []):
            if not isinstance(item, dict):
                continue
            for key in ("amount", "rate", "quantity"):
                value = item.get(key)
                if isinstance(value, (int, float)) and float(value) < 0:
                    outcome.flag(
                        "negative_amount",
                        f"{list_name}.{idx}.{key} is negative ({value})",
                        [f"{list_name}.{idx}.{key}"],
                    )

    # ---------------- confidence ----------------
    flat_present = _flatten_present(doc)
    for path, value in flat_present.items():
        if path in field_confidence:
            conf = float(field_confidence[path] or 0.0)
        else:
            conf = default_conf
        outcome.field_confidence[path] = round(min(1.0, max(0.0, conf)), 4)
    present_values = [c for c in outcome.field_confidence.values() if c > 0]
    outcome.overall_confidence = (
        round(sum(present_values) / len(present_values), 4) if present_values else 0.0
    )

    threshold = float(getattr(settings, "OCR_CONFIDENCE_THRESHOLD", 0.7))
    low_conf = [
        path for path in required_paths(entity_type)
        if 0 < outcome.field_confidence.get(path, 0) < threshold
    ]
    if low_conf:
        outcome.flag("low_confidence", f"Low confidence: {', '.join(low_conf)}", low_conf)

    auto_accept = (
        bool(getattr(settings, "OCR_AUTO_ACCEPT", False))
        and not outcome.flags
        and outcome.overall_confidence is not None
        and outcome.overall_confidence >= threshold
    )
    outcome.needs_review = not auto_accept
    outcome.is_valid = not any(
        f for f in outcome.flags if f.get("code") not in {"missing_fields", "low_confidence"}
    )
    return outcome


def _get_doc_path(doc: dict[str, Any], path: str) -> Any:
    cur: Any = doc
    for part in path.split("."):
        if isinstance(cur, dict):
            cur = cur.get(part)
        elif isinstance(cur, list) and part.isdigit() and int(part) < len(cur):
            cur = cur[int(part)]
        else:
            return None
        if cur is None:
            return None
    return cur
