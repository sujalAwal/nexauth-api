"""Validation layer — arithmetic, dates, and per-field confidence.

This is the safety net that makes multi-format extraction trustworthy: we do
not need to extract every bill perfectly on day one, we need to know *which*
bills are wrong. Anything that fails a check is flagged and routed to review.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, timedelta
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
