"""Extraction layer — page artifact in, canonical fields out.

Design rules (see readme_modules/ocr_module.md):

* **Field identity is anchor-based, never position-based.** Coordinates change
  per bill and per printer; the label ("Grand Total", "Patient Name") does not.
* **Value binding *is* geometric.** Once an anchor is found we take the value to
  its right on the same visual row, or the row below, and we use coordinates to
  decide which. That keeps two-column headers from swapping patient/hospital.
* **Table columns come from the data, not from a fixed count.** We detect a
  header row for the *labels*, then cluster x-centres across the body to get the
  actual column boundaries, so 5/6/7/10-column bills all work.
* **Numbers are never invented.** Every amount/date/ID is parsed from a token
  that exists in the artifact.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Iterable

from app.modules.ocr.services.recognize import (
    PageArtifact,
    RecognitionResult,
    Token,
    build_lines,
)

# ---------------------------------------------------------------------------
# Canonical schema
# ---------------------------------------------------------------------------

ISSUER_FIELDS = [
    "issuer_name",
    "issuer_pan",
    "issuer_reg_no",
    "issuer_address",
    "issuer_phone",
    "issuer_type",
]
BILL_FIELDS = ["bill_no", "bill_date_bs", "bill_date_ad", "bill_time"]
PATIENT_FIELDS = [
    "patient_name",
    "patient_id",
    "age",
    "sex",
    "age_sex_raw",
    "contact",
    "address",
    "patient_type",
    "scheme",
    "policy_no",
    "claim_no",
    "doctor_name",
]
MONEY_FIELDS = [
    "sub_total",
    "discount",
    "taxable",
    "vat",
    "total",
    "amount_paid",
    "balance",
    "in_words",
    "currency",
]

CANONICAL_FIELDS = ISSUER_FIELDS + BILL_FIELDS + PATIENT_FIELDS + MONEY_FIELDS

# Fields that must be present for a bill to be auto-accepted.
REQUIRED_FIELDS = ["issuer_name", "patient_name", "bill_no", "total"]

MONEY_SET = set(MONEY_FIELDS)
DATE_SET = {"bill_date_bs", "bill_date_ad"}

# Legacy profile field names -> canonical names (old `ocr_profiles` rows keep
# working after the schema change).
FIELD_ALIASES = {
    "date_of_service": "bill_date_ad",
    "provider_name": "issuer_name",
    "provider_id": "issuer_reg_no",
    "insurance_company": "scheme",
    "policy_number": "policy_no",
    "total_billed": "total",
    "total_adjustments": "discount",
    "total_paid": "amount_paid",
    "patient_responsibility": "balance",
    "rendering_provider": "doctor_name",
    "date_of_prescription": "bill_date_ad",
    "prescribing_provider": "doctor_name",
    "prescription_id": "bill_no",
    "consultant": "doctor_name",
    "consultation_date": "bill_date_ad",
    "consulting_dr": "doctor_name",
}


# ---------------------------------------------------------------------------
# Anchors (labels seen on real bills — extend freely, order matters)
# ---------------------------------------------------------------------------

FIELD_ANCHORS: dict[str, list[str]] = {
    # ---- issuer ----
    "issuer_pan": [r"\bpan\b\s*(?:no\.?|number)?", r"\bvat\s*(?:no\.?|number)?", r"\bpan\s*/?\s*vat"],
    "issuer_reg_no": [
        r"\breg(?:d|istration)?\.?\s*(?:no\.?|number)?",
        r"\bhospital\s*reg",
        r"\bswc\s*(?:no\.?)?",
        r"\blicense\s*(?:no\.?)?",
    ],
    "issuer_address": [r"\baddress\b", r"\baddr\b"],
    "issuer_phone": [r"\bphone\b", r"\btel\b", r"\bcontact\b", r"\bmobile\b", r"\bph\.?\s*no"],
    # ---- bill ----
    "bill_no": [
        r"\bbill\s*(?:no\.?|number|num)\b",
        r"\binvoice\s*(?:no\.?|number)\b",
        r"\breceipt\s*(?:no\.?|number)\b",
        r"\binv\.?\s*no\b",
        r"\breceipt\s*(?:no\.?|number)\b",
        r"\bref(?:erence)?\.?\s*no\b",
    ],
    "bill_date_bs": [
        r"\bmiti\b",
        r"\bdate\s*\(?\s*b\.?s\.?\s*\)?",
        r"\bbs\s*date\b",
        r"\bnepali\s*date\b",
    ],
    "bill_date_ad": [
        r"\bdate\s*\(?\s*a\.?d\.?\s*\)?",
        r"\b(?:bill|invoice|receipt)\s*date\b",
        r"\bdate\s*of\s*(?:bill|invoice)\b",
         r"\bdate\s*/?\s*time\b",
    ],
    "bill_time": [r"\btime\b"],
    # ---- patient ----
    "patient_name": [
        r"\bpatie\s*nt\s*(?:'s)?\s*name\b",
        r"\bname\s*of\s*(?:the\s*)?patie\s*nt\b",
        r"\bpt\.?\s*name\b",
        # bare "patient" only when it is not the start of another label
        r"\bpatie\s*nt\b(?!\s*(?:type|id|no|code|category|name|sex|age|address|contact))",
        r"\bname\b(?!\s*(?:of|:?\s*doctor|:?\s*patient))"
    ],
    "patient_id": [
        r"\bhospital\s*(?:no\.?|number|id)\b",
        r"\buhid\b",
        r"\bpatient\s*(?:id|no\.?|number|code)\b",
        r"\bmr\.?\s*(?:no\.?|number)\b",
        r"\b(?:ipd|opd)\s*(?:no\.?|number)\b",
        r"\breg\.?\s*no\b",
        r"\b(?:ipd|opd)\s*(?:no\.?|number)\b"
    ],
    "age_sex_raw": [
        r"\bage\s*/\s*sex\b",
        r"\bsex\s*/\s*age\b",
        r"\bage\s*(?:&|and)\s*sex\b",
        r"\bage\b",
        r"\bsex\b",
        r"\bgender\b",
    ],
    "contact": [
        r"\bpatient\s*contact\b",
        r"\bmobile\s*(?:no\.?|number)?\b",
        r"\bcell\b",
        r"(?<![a-z])contact\s*(?:no\.?|number)?\b",
        r"\bphone\b",
    ],
    "address": [r"\baddress\b", r"\bresidence\b", r"\baddr\b"],
    "patient_type": [r"\bpatient\s*type\b", r"\bpt\.?\s*type\b", r"\bpatient\s*category\b"],
    "scheme": [
        r"\bscheme\b",
        r"\binsurance\s*(?:company|name)?\b",
        r"\btpa\b",
        r"\bmediclaim\b",
        r"\bclaim\s*against\b",
    ],
    "policy_no": [r"\bpolicy\s*(?:no\.?|number)?\b", r"\bcard\s*no\b", r"\binsurance\s*no\b"],
    "claim_no": [r"\bclaim\s*(?:no\.?|number|id)\b"],
    "doctor_name": [
        r"\b(?:ref(?:erred)?|consultant|doctor|dr\.?|physician)\s*(?:name)?\b",
        r"\bconsulted\s*(?:to|by)\b",
    ],
    # ---- money ----
    "sub_total": [r"\bsub\s*-?\s*total\b", r"\bgross\s*(?:amount|total)\b"],
    "discount": [r"\bdiscount\b", r"\bdisc\.?\b", r"\brebate\b"],
    "taxable": [r"\btaxable\s*(?:amount|value)?\b", r"\bnet\s*amount\b"],
    "vat": [
        r"\bvat\b",
        r"\bvat(?=\s*\d)",          # OCR merges cells: "VAT13%286.00"
        r"\bsales\s*tax\b",
        r"\btax\s*(?:13%)?\b",
    ],
    "total": [
        r"\bgrand\s*total\b",
        r"\btotal\s*(?:amount|payable|bill\s*amount)\b",
        r"\bnet\s*(?:payable|amount|total)\b",
        r"\bamount\s*(?:payable|due)\b",
        r"\bpayable\b",
        # `total` must not re-bind a "sub total" / "sub-total" label
        r"(?<!sub )(?<!sub-)total\b",
    ],
    "amount_paid": [r"\b(?:amount\s*)?(?:paid|received|deposit(?:ed)?)\b", r"\bpayment\b"],
    "balance": [r"\bbalance\b", r"\bdue\b", r"\boutstanding\b"],
    "in_words": [r"\bin\s*words\b", r"\bamount\s*in\s*words\b", r"\brupees\s*in\s*words\b"],
}

# Labels that must never be treated as a *value* when scanning the next line.
_ALL_ANCHOR_RE = re.compile(
    "|".join(f"(?:{p})" for patterns in FIELD_ANCHORS.values() for p in patterns),
    re.IGNORECASE,
)

# Words that identify the issuing organisation on the letterhead.
_ORG_KEYWORDS = {
    "hospital": "hospital",
    "clinic": "clinic",
    "pharmacy": "pharmacy",
    "medical": "clinic",
    "health": "hospital",
    "diagnostic": "lab",
    "laborator": "lab",
    "lab": "lab",
    "polyclinic": "clinic",
    "dental": "clinic",
    "ayurved": "clinic",
    "nursing home": "hospital",
    "research centre": "hospital",
    "research center": "hospital",
    "institute": "hospital",
}

_CONTACT_RE = re.compile(r"(?:\+977[-\s]?)?(?:9[6-8]\d{8}|0\d{1,2}[-\s]?\d{6,7})")
_PAN_RE = re.compile(r"\b(\d{9})\b")
_NUMBER_RE = re.compile(r"\d[\d,]*(?:\.\d{1,2})?")


# ---------------------------------------------------------------------------
# Result containers
# ---------------------------------------------------------------------------

@dataclass
class ExtractedField:
    name: str
    value: Any = None
    raw: str | None = None
    confidence: float = 0.0
    layer: str = "rules"  # rules | table | llm | fallback | review
    anchor: str | None = None
    bbox: list[float] | None = None
    page_no: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "value": self.value,
            "raw": self.raw,
            "confidence": round(self.confidence, 4),
            "layer": self.layer,
            "anchor": self.anchor,
            "bbox": [round(v, 1) for v in self.bbox] if self.bbox else None,
            "page_no": self.page_no,
        }


@dataclass
class ExtractionResult:
    fields: dict[str, ExtractedField] = field(default_factory=dict)
    items: list[dict[str, Any]] = field(default_factory=list)
    debug: dict[str, Any] = field(default_factory=dict)
    timings_ms: dict[str, float] = field(default_factory=dict)

    def values(self) -> dict[str, Any]:
        return {name: f.value for name, f in self.fields.items()}

    def to_dict(self) -> dict[str, Any]:
        return {
            "fields": {name: f.to_dict() for name, f in self.fields.items()},
            "items": self.items,
            "debug": self.debug,
        }


# ---------------------------------------------------------------------------
# Text normalisation
# ---------------------------------------------------------------------------

_DEVANAGARI_DIGITS = str.maketrans("०१२३४५६७८९", "0123456789")

# OCR confusions that are safe *inside numeric context only*.
_DIGIT_FIX = str.maketrans({"O": "0", "o": "0", "I": "1", "l": "1", "|": "1",
                            "S": "5", "B": "8", "Z": "2"})


def normalize_text(text: str, *, devanagari: bool = False) -> str:
    """Lower-case, unify whitespace, strip decorative separators."""
    if not text:
        return ""
    out = unicodedata.normalize("NFKC", text)
    if devanagari:
        out = out.translate(_DEVANAGARI_DIGITS)
    out = out.replace("\u00a0", " ").replace("\u200b", "")
    out = re.sub(r"[|¦_]{1,}", " ", out)
    out = re.sub(r"[ \t]{2,}", " ", out)
    return out.strip()


def _fix_numeric(text: str) -> str:
    return text.translate(_DIGIT_FIX)


def parse_amount(text: str | None) -> float | None:
    """Parse a money value. Handles ``Rs. 1,25,000.00`` (lakh grouping)."""
    if not text:
        return None
    raw = normalize_text(text)
    # Guessing digits inside words ("Consultation" -> "C0nsultati0n" -> 0) is
    # worse than returning nothing: only fix digit-lookalikes when the string is
    # already predominantly numeric.
    letters = sum(ch.isalpha() for ch in raw)
    digits = sum(ch.isdigit() for ch in raw)
    if letters > max(2, digits * 2):
        return None
    candidate = _fix_numeric(raw)
    candidate = re.sub(
        r"(?i)\b(?:rs|nrs|inr|npr|rupees?|रु)\.?\s*", "", candidate
    )
    # "VAT 13% 247.00" — the rate is not the amount.
    candidate = re.sub(r"\d+(?:\.\d+)?\s*%", " ", candidate)
    candidate = candidate.replace("/-", " ").replace("-", " ")
    match = _NUMBER_RE.search(candidate)
    if not match:
        return None
    raw = match.group(0).rstrip(",")
    try:
        return float(raw.replace(",", ""))
    except ValueError:
        return None


def parse_int(text: str | None) -> int | None:
    amount = parse_amount(text)
    return int(amount) if amount is not None and float(amount).is_integer() else None


# ---------------------------------------------------------------------------
# Dates (AD + Bikram Sambat)
# ---------------------------------------------------------------------------

_MONTHS = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
    "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12,
}

# Bikram Sambat "now" is ~2082, so a 4-digit year >= 2035 is BS, not a future AD
# date. Anything 1990..2034 is treated as AD. Anything outside is rejected.
_BS_YEAR_MIN = 1975  # nepali_datetime supports 1975..2100
_AD_YEAR_MAX = 2034


@dataclass
class DateCandidate:
    raw: str
    year: int
    month: int
    day: int
    kind: str  # "bs" | "ad"


def find_date_candidates(text: str) -> list[DateCandidate]:
    """Find ISO-ish / numeric / month-name dates and tag them BS or AD."""
    if not text:
        return []
    norm = _fix_numeric(normalize_text(text))
    found: list[DateCandidate] = []

    # YYYY-MM-DD / YYYY/MM/DD / YYYY.MM.DD
    for m in re.finditer(r"\b(19|20|21)(\d{2})[-/.](\d{1,2})[-/.](\d{1,2})\b", norm):
        year = int(m.group(1) + m.group(2))
        month, day = int(m.group(3)), int(m.group(4))
        kind = "bs" if year >= _BS_YEAR_MIN and year > _AD_YEAR_MAX else "ad"
        found.append(DateCandidate(m.group(0), year, month, day, kind))

    # DD-MM-YYYY / DD/MM/YYYY (Nepali/Indian order is day first)
    for m in re.finditer(r"\b(\d{1,2})[-/.](\d{1,2})[-/.]((?:19|20|21)\d{2})\b", norm):
        day, month = int(m.group(1)), int(m.group(2))
        year = int(m.group(3))
        if day > 31 or month > 12:
            day, month = month, day
        kind = "bs" if year >= _BS_YEAR_MIN and year > _AD_YEAR_MAX else "ad"
        found.append(DateCandidate(m.group(0), year, month, day, kind))

    # 12 Jul 2024 / Jul 12, 2024
    for m in re.finditer(
        r"\b(\d{1,2})[\s-]+([A-Za-z]{3,9})\.?[\s,-]+((?:19|20|21)\d{2})\b", norm
    ):
        month = _MONTHS.get(m.group(2)[:3].lower())
        if month:
            found.append(DateCandidate(m.group(0), int(m.group(3)), month, int(m.group(1)), "ad"))
    for m in re.finditer(
        r"\b([A-Za-z]{3,9})\.?\s+(\d{1,2}),?\s+((?:19|20|21)\d{2})\b", norm
    ):
        month = _MONTHS.get(m.group(1)[:3].lower())
        if month:
            found.append(DateCandidate(m.group(0), int(m.group(3)), month, int(m.group(2)), "ad"))
    return found


def bs_to_ad(year: int, month: int, day: int) -> date | None:
    try:
        from nepali_datetime import date as NepaliDate

        return NepaliDate(year, month, day).to_datetime_date()
    except Exception:
        return None


def ad_to_bs(value: date) -> tuple[int, int, int] | None:
    try:
        from nepali_datetime import date as NepaliDate

        bs = NepaliDate.from_datetime_date(value)
        return bs.year, bs.month, bs.day
    except Exception:
        return None


def resolve_dates(candidates: Iterable[DateCandidate]) -> dict[str, Any]:
    """Produce AD + BS representations for the first usable candidate."""
    best_ad: date | None = None
    best_bs: tuple[int, int, int] | None = None
    raw: str | None = None
    for cand in candidates:
        if cand.kind == "bs":
            converted = bs_to_ad(cand.year, cand.month, cand.day)
            if converted:
                return {
                    "ad": converted.isoformat(),
                    "bs": f"{cand.year:04d}-{cand.month:02d}-{cand.day:02d}",
                    "raw": cand.raw,
                    "ambiguous": False,
                }
            continue
        try:
            parsed = date(cand.year, cand.month, cand.day)
        except ValueError:
            continue
        if best_ad is None:
            best_ad, best_bs, raw = parsed, ad_to_bs(parsed), cand.raw
    if best_ad is None:
        return {"ad": None, "bs": None, "raw": raw, "ambiguous": True}
    bs_text = f"{best_bs[0]:04d}-{best_bs[1]:02d}-{best_bs[2]:02d}" if best_bs else None
    return {"ad": best_ad.isoformat(), "bs": bs_text, "raw": raw, "ambiguous": False}


# ---------------------------------------------------------------------------
# Age / sex
# ---------------------------------------------------------------------------

_AGE_SEX_RE = re.compile(
    r"\b(?P<age>\d{1,3})\s*(?:(?:y|yr|yrs|years?)\b\s*)?(?:[/(\-,]\s*)?"
    r"(?P<sex>male|female|m|f|other|o)\b",
    re.IGNORECASE,
)
_AGE_ONLY_RE = re.compile(r"\b(\d{1,3})\s*(?:y|yr|yrs|years?)\b", re.IGNORECASE)


def _fix_digit_letters(text: str) -> str:
    """Turn letter lookalikes (O/I/l/S) into digits inside digit-like tokens only.

    "6O/M" is a 60-year-old, but the same substitution applied to "Hospital"
    would turn it into "H0sp1ta1". So only tokens that already contain a digit
    are translated.
    """
    def repl(match: re.Match[str]) -> str:
        token = match.group(0)
        if not any(ch.isdigit() for ch in token):
            return token
        return token.translate(_DIGIT_FIX)

    return re.sub(r"[A-Za-z0-9]{1,5}", repl, text)


def parse_age_sex(text: str) -> dict[str, Any]:
    if not text:
        return {"age": None, "sex": None}
    norm = _fix_digit_letters(normalize_text(text))
    match = _AGE_SEX_RE.search(norm)
    if match:
        age = int(match.group("age"))
        if 0 <= age <= 120:
            sex_raw = match.group("sex").lower()
            sex = {"m": "M", "male": "M", "f": "F", "female": "F"}.get(sex_raw, "O")
            return {"age": age, "sex": sex}
    match = _AGE_ONLY_RE.search(norm)
    if match and 0 <= int(match.group(1)) <= 120:
        return {"age": int(match.group(1)), "sex": None}
    if re.search(r"\bfemale\b", norm):
        return {"age": None, "sex": "F"}
    if re.search(r"\bmale\b", norm):
        return {"age": None, "sex": "M"}
    return {"age": None, "sex": None}


# ---------------------------------------------------------------------------
# Amount in words (English / Indian numbering: thousand, lakh, crore)
# ---------------------------------------------------------------------------

_WORD_UNITS = {
    "zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6,
    "seven": 7, "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12,
    "thirteen": 13, "fourteen": 14, "fifteen": 15, "sixteen": 16,
    "seventeen": 17, "eighteen": 18, "nineteen": 19, "twenty": 20,
    "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70,
    "eighty": 80, "ninety": 90,
}
_WORD_SCALES = {"hundred": 100, "thousand": 1000, "lakh": 100000,
                "lac": 100000, "lakhs": 100000, "million": 1000000,
                "crore": 10000000, "crores": 10000000}
_WORD_TENS_PAIRS = {
    "twentyone": 21, "twentytwo": 22, "twentythree": 23, "twentyfour": 24,
    "twentyfive": 25, "twentysix": 26, "twentyseven": 27, "twentyeight": 28,
    "twentynine": 29, "thirtyone": 31, "thirtytwo": 32, "thirtythree": 33,
    "thirtyfour": 34, "thirtyfive": 35, "thirtysix": 36, "thirtyseven": 37,
    "thirtyeight": 38, "thirtynine": 39, "fortyone": 41, "fortytwo": 42,
    "fortythree": 43, "fortyfour": 44, "fortyfive": 45, "fortysix": 46,
    "fortyseven": 47, "fortyeight": 48, "fortynine": 49, "fiftyone": 51,
}


def words_to_number(text: str) -> float | None:
    """Convert ``one lakh twenty five thousand rupees only`` -> 125000.0."""
    if not text:
        return None
    cleaned = re.sub(r"[^a-z\s]", " ", normalize_text(text).lower())
    tokens = [t for t in cleaned.split() if t]
    tokens = [t for t in tokens if t not in {"rupees", "rupee", "rs", "only", "and",
                                             "npr", "paisa", "paisas", "paise"}]
    if not tokens:
        return None

    total = 0
    current = 0
    seen = False
    for token in tokens:
        if token in _WORD_UNITS:
            current += _WORD_UNITS[token]
            seen = True
        elif token in _WORD_TENS_PAIRS:
            current += _WORD_TENS_PAIRS[token]
            seen = True
        elif token in _WORD_SCALES:
            scale = _WORD_SCALES[token]
            if current == 0:
                current = 1
            if scale == 100:
                current *= 100
            else:
                total += current * scale
                current = 0
            seen = True
        elif token.isdigit():
            current += int(token)
            seen = True
        # unknown words are ignored (e.g. "amount", "in", "words")
    if not seen:
        return None
    return float(total + current)


# ---------------------------------------------------------------------------
# Anchor scanning
# ---------------------------------------------------------------------------

@dataclass
class AnchorHit:
    field: str
    pattern: str
    line_index: int
    token: Token
    remainder: str
    score: float
    page_no: int = 0
    priority: int = 0        # index in the field's pattern list (0 = most specific)
    page_height: float = 0.0


def _compile(patterns: list[str]) -> list[re.Pattern[str]]:
    return [re.compile(p, re.IGNORECASE) for p in patterns]


_COMPILED_ANCHORS: dict[str, list[re.Pattern[str]]] = {
    name: _compile(patterns) for name, patterns in FIELD_ANCHORS.items()
}


def _line_text(line: list[Token]) -> str:
    return normalize_text(" ".join(t.text for t in line))


def _line_bbox(line: list[Token]) -> list[float]:
    return [
        min(t.bbox[0] for t in line),
        min(t.bbox[1] for t in line),
        max(t.bbox[2] for t in line),
        max(t.bbox[3] for t in line),
    ]


def _line_token(line: list[Token], line_text: str, match_end: int) -> Token:
    """The token on this line that contains character ``match_end``."""
    cursor = 0
    for token in line:
        piece = normalize_text(token.text)
        end = cursor + len(piece) + 1
        if match_end <= end:
            return token
        cursor = end
    return line[0]


def find_anchors(
    lines: list[list[Token]], page_no: int = 0, page_height: float = 0.0
) -> list[AnchorHit]:
    """Locate every known label and capture the text that follows it."""
    hits: list[AnchorHit] = []
    for idx, line in enumerate(lines):
        text = _fix_label_ocr(_line_text(line))
        if not text:
            continue
        for field_name, patterns in _COMPILED_ANCHORS.items():
            for priority, pattern in enumerate(patterns):
                match = pattern.search(text)
                if not match:
                    continue
                remainder = text[match.end():]
                remainder = re.sub(r"^[\s:\-–—|.]+", "", remainder).strip()
                hits.append(
                    AnchorHit(
                        field=field_name,
                        pattern=pattern.pattern,
                        line_index=idx,
                        token=_line_token(line, text, match.end()),
                        remainder=remainder,
                        score=1.0 if remainder else 0.85,
                        page_no=page_no,
                        priority=priority,
                        page_height=page_height,
                    )
                )
                break  # one pattern per field per line is enough
    return hits


def _cut_at_next_label(value: str) -> str:
    """Drop a trailing second label (``ram thapa  age/sex: 45/m`` -> ``ram thapa``)."""
    match = _ALL_ANCHOR_RE.search(value)
    if match and match.start() > 2:
        return value[: match.start()].strip(" :-–—|.")
    return value.strip(" :-–—|.")


def _clean_text_value(value: str, *, require_alpha: bool = True) -> str:
    value = _cut_at_next_label(value)
    value = re.sub(r"\s{2,}", " ", value)
    value = value.strip(" .:-–—|")
    if len(value) < 1:
        return ""
    if require_alpha and not re.search(r"[A-Za-z]", value):
        return ""
    return value


# ---------------------------------------------------------------------------
# Table reconstruction
# ---------------------------------------------------------------------------

_HEADER_TOKENS = {
    "sn": "sn", "s.n": "sn", "s.n.": "sn", "sno": "sn", "#": "sn",
    "no": "sn", "sl": "sn", "sl.no": "sn", "slno": "sn",
    "description": "description", "particulars": "description",
    "particular": "description", "service": "description",
    "services": "description", "item": "description", "items": "description",
    "details": "description", "investigation": "description",
    "hs": "hs_code", "hs code": "hs_code", "hsn": "hs_code", "hscode": "hs_code",
    "qty": "qty", "quantity": "qty", "qnty": "qty",
    "rate": "rate", "price": "rate", "unit price": "rate",
    "amount": "amount", "total": "amount", "value": "amount",
}
_TOTALS_LINE_RE = re.compile(
    r"(?:sub\s*-?\s*total|grand\s*total|total|discount|vat|tax)\b", re.IGNORECASE
)


def _cluster_columns(xs: list[float], tolerance: float) -> list[float]:
    """1-D clustering of x-centres -> column centres (ascending)."""
    if not xs:
        return []
    xs = sorted(xs)
    clusters: list[list[float]] = [[xs[0]]]
    for value in xs[1:]:
        if value - clusters[-1][-1] <= tolerance:
            clusters[-1].append(value)
        else:
            clusters.append([value])
    return [sum(c) / len(c) for c in clusters]


def _header_labels(text: str) -> set[str]:
    """Header labels present in a token/line, tolerating merged cells."""
    labels: set[str] = set()
    for word in normalize_text(text).lower().split():
        word = word.rstrip(":")
        if word in _HEADER_TOKENS:
            labels.add(_HEADER_TOKENS[word])
    whole = normalize_text(text).lower().rstrip(":")
    if whole in _HEADER_TOKENS:
        labels.add(_HEADER_TOKENS[whole])
    return labels


def _find_header_line(lines: list[list[Token]]) -> int | None:
    for idx, line in enumerate(lines[:25]):
        labels: set[str] = set()
        for token in line:
            labels |= _header_labels(token.text)
        if len(labels) >= 2:
            return idx
    return None


def row_tokens_for(line: list[Token]) -> list[Token]:
    """Tokens that can be treated as separate cells (merged rows yield 1)."""
    return [token for token in line if token.text.strip()]


def reconstruct_table(
    lines: list[list[Token]],
    page: PageArtifact,
    columns: dict[str, float] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Build line items from a detected header row + x-clustered columns.

    ``columns`` may carry the column map of the previous page: a table that
    continues after a page break usually has no repeated header, and without the
    previous columns those rows would be silently lost.
    """
    header_idx = _find_header_line(lines)
    continuation = False
    if header_idx is None:
        if not columns:
            return [], {"header_found": False}
        columns = dict(columns)
        header_idx = -1
        continuation = True

    header_line = lines[header_idx] if header_idx >= 0 else []
    if header_idx >= 0:
        columns = {}
        for token in header_line:
            # OCR often merges adjacent header cells ("SN Description"); split them
            # so both columns exist instead of pretending the row has 4 columns.
            parts = [part for part in re.split(r"\s{1,}", normalize_text(token.text).lower()) if part]
            keys = [_HEADER_TOKENS.get(part.rstrip(":")) for part in parts]
            keys = [key for key in keys if key]
            if len(keys) > 1 and len(set(keys)) > 1:
                span = max(1.0, token.bbox[2] - token.bbox[0])
                for offset, key in enumerate(dict.fromkeys(keys)):
                    if key not in columns:
                        columns[key] = token.bbox[0] + span * (offset + 0.5) / len(set(keys))
                continue
            key = normalize_text(token.text).lower().rstrip(":")
            canonical = _HEADER_TOKENS.get(key)
            if canonical and canonical not in columns:
                columns[canonical] = token.x_center
        if "amount" not in columns and "rate" not in columns:
            return [], {"header_found": True, "reason": "no amount/rate column"}

    body_rows: list[list[Token]] = []
    unparsed = 0
    for line in lines[header_idx + 1:]:
        text = _line_text(line)
        if not text:
            continue
        if _TOTALS_LINE_RE.search(text) and not re.search(r"\d", text.split(" ")[0]):
            break
        # Skip repeated headers on page breaks.
        if sum(len(_header_labels(t.text)) for t in line) >= 2:
            continue
        if not re.search(r"\d", text):
            continue
        # A one-token row means OCR merged the whole row (cells touching). We
        # cannot tell qty from rate inside it, so drop the row rather than
        # invent numbers; it is reported as unparsed.
        if len(row_tokens_for(line)) < 2:
            unparsed += 1
            continue
        body_rows.append(line)
        if len(body_rows) >= 40:
            break

    if not body_rows:
        return [], {
            "header_found": True,
            "reason": "no separable body rows",
            "unparsed_rows": unparsed,
            "continuation": continuation,
            "columns": dict(columns),
        }

    tolerance = max(12.0, (page.width or 800) * 0.02)
    centres = _cluster_columns([t.x_center for row in body_rows for t in row], tolerance)
    debug = {
        "header_found": True,
        "header_tokens": [normalize_text(t.text) for t in header_line],
        "column_centres": [round(c, 1) for c in centres],
        "rows": len(body_rows),
        "unparsed_rows": unparsed,
        "continuation": continuation,
        # Handed back so the next page can keep parsing without a header.
        "columns": dict(columns),
    }

    # Columns that only ever hold digits: qty/rate/amount, plus the serial no.
    numeric_columns = {"qty", "rate", "amount", "sn"}
    # Order that the canonical columns appear in, left to right.
    _COLUMN_ORDER = ["sn", "hs_code", "description", "qty", "rate", "amount"]
    if "sn" in columns and "description" in columns and columns["sn"] > columns["description"]:
        columns["sn"], columns["description"] = columns["description"], columns["sn"]
    items: list[dict[str, Any]] = []
    for row in body_rows:
        cells: dict[str, list[str]] = {}
        for token in row:
            label = min(columns, key=lambda name: abs(columns[name] - token.x_center))
            has_digit = bool(re.search(r"\d", token.text))
            alpha_count = sum(ch.isalpha() for ch in token.text)
            # "3 X-Ray Chest" is a description that happens to start with the
            # serial number; keep the words out of the numeric columns.
            if label in numeric_columns and (not has_digit or alpha_count >= 2):
                # A word sitting near the rate column is a description, not a
                # number — assign it to the nearest text column instead.
                text_columns = [c for c in columns if c not in numeric_columns]
                if not text_columns:
                    continue
                label = min(text_columns, key=lambda name: abs(columns[name] - token.x_center))
            cells.setdefault(label, []).append(token.text)
        item: dict[str, Any] = {}
        for label, parts in cells.items():
            text = " ".join(parts).strip()
            if label in {"qty", "rate", "amount"}:
                item[label] = parse_amount(text)
            elif label == "sn":
                item[label] = parse_int(text)
            else:
                item[label] = text
        if not item.get("description") and not item.get("amount"):
            continue
        items.append(item)
    return items, debug


# ---------------------------------------------------------------------------
# Issuer (letterhead) detection
# ---------------------------------------------------------------------------

def _detect_issuer(
    pages: list[PageArtifact], lines_by_page: list[list[list[Token]]]
) -> tuple[ExtractedField, str | None]:
    """Find the letterhead organisation and, opportunistically, its address."""
    best: tuple[float, Token, str, str | None] | None = None
    for page, lines in zip(pages, lines_by_page):
        if not lines:
            continue
        top = [line for line in lines if _line_bbox(line)[1] <= (page.height or 1000) * 0.45][:10]
        for position, line in enumerate(top):
            text = _line_text(line)
            if not text or len(text) < 4:
                continue
            lower = text.lower()
            kind = next((v for k, v in _ORG_KEYWORDS.items() if k in lower), None)
            if not kind:
                continue
            digits = sum(ch.isdigit() for ch in text)
            if digits > 6:
                continue
            score = 0.55
            if kind:
                score += 0.25
            upper_ratio = sum(ch.isupper() for ch in text if ch.isalpha()) / max(
                1, sum(ch.isalpha() for ch in text)
            )
            score += 0.15 * upper_ratio
            if 6 <= len(text) <= 60:
                score += 0.05
            if re.search(r"\b(?:pvt|ltd|private|limited|\(p\))\b", lower):
                score += 0.05
            if best is None or score > best[0]:
                bbox = _line_bbox(line)
                address = None
                if position + 1 < len(top):
                    candidate = _line_text(top[position + 1])
                    # A letterhead address usually shares its line with a phone
                    # number; judge the line by what is left after removing it.
                    candidate_wo_phone = re.sub(
                        r"(?i)\b(?:ph|tel|phone|mobile|contact|fax)\b\.?\s*[:\-]?\s*[\d\s\-()+]{6,}",
                        " ",
                        candidate,
                    )
                    digits = sum(ch.isdigit() for ch in candidate_wo_phone)
                    if (
                        candidate
                        and not _ALL_ANCHOR_RE.match(candidate)
                        and not _looks_like_table_header(candidate)
                        and digits <= 4
                        and sum(ch.isalpha() for ch in candidate) >= 5
                    ):
                        address = _clean_text_value(candidate)
                best = (
                    score,
                    Token(text, bbox, min(1.0, score), "pdf"),
                    kind,
                    address,
                )
    if best is None:
        return ExtractedField(name="issuer_name"), None
    score, token, kind, address = best
    cleaned = _clean_text_value(token.text)
    if not cleaned:
        return ExtractedField(name="issuer_name"), address
    return (
        ExtractedField(
            name="issuer_name",
            value=cleaned.title() if cleaned.isupper() else cleaned,
            raw=token.text,
            confidence=round(min(0.95, score + 0.15), 3),
            layer="fallback",
            anchor="letterhead",
            bbox=token.bbox,
        ),
        address,
    )


# ---------------------------------------------------------------------------
# Main extraction
# ---------------------------------------------------------------------------

_LABEL_OCR_FIX_RE = re.compile(
    r"\b(pan|bill|invoice|receipt|voucher|reg|registration|hospital|patient|contact"
    r"|phone|mobile|policy|claim|account|ac|sr|sl|serial|token|ticket)[\s.:#-]{0,3}(?:na|n0)\b",
    re.IGNORECASE,
)


def _fix_label_ocr(text: str) -> str:
    """Repair the most common label misreads before anchor matching.

    Small fonts turn "No" into "Na" / "N0" ("PAN Na:", "Bill Na:"), which makes
    every ``no`` anchor miss. Only label-adjacent occurrences are touched, so
    values (place names, etc.) are left alone.
    """
    return _LABEL_OCR_FIX_RE.sub(lambda m: f"{m.group(1)} No", text)


def _looks_like_table_header(text: str) -> bool:
    """Reject table header rows as field values ("SN Particulars Qty Rate")."""
    tokens = [t.rstrip(":") for t in normalize_text(text).lower().split()]
    labels = {_HEADER_TOKENS[t] for t in tokens if t in _HEADER_TOKENS}
    return len(labels) >= 2 or len(_ALL_ANCHOR_RE.findall(text)) >= 2


def _best_contact(hits: list[AnchorHit]) -> str | None:
    """Prefer a 10-digit mobile over an office landline."""
    candidates: list[str] = []
    for hit in hits:
        for match in _CONTACT_RE.finditer(_fix_numeric(hit.remainder)):
            candidates.append(match.group(0))
    if not candidates:
        return None
    mobile = [c for c in candidates if re.fullmatch(r"(?:\+977[-\s]?)?9[6-8]\d{8}", c)]
    return mobile[0] if mobile else candidates[0]


def _pick_number_hits(hits: list[AnchorHit], lines: list[list[Token]], prefer_bottom: bool = False) -> AnchorHit | None:
    """Choose the best anchor hit for a numeric field."""
    scored: list[tuple[float, AnchorHit]] = []
    max_y = max((_line_bbox(line)[3] for line in lines), default=1.0)
    for hit in hits:
        if not _NUMBER_RE.search(hit.remainder):
            continue
        score = 0.6 + 0.2 * hit.score
        if prefer_bottom:
            y_ratio = hit.token.y_center / max_y if max_y else 0
            score += 0.2 * y_ratio
        if "/" in hit.remainder and not re.search(r"\d+\s*/\s*\d+", hit.remainder):
            score -= 0.05
        scored.append((score, hit))
    if not scored:
        return None
    scored.sort(key=lambda item: item[0], reverse=True)
    return scored[0][1]


def extract_fields(recognition: RecognitionResult) -> ExtractionResult:
    """Run anchor + table extraction over a recognition result."""
    result = ExtractionResult()
    lines_by_page = [build_lines(page.tokens) for page in recognition.pages]
    all_lines = [line for lines in lines_by_page for line in lines]

    def next_line_text(hit: AnchorHit) -> str:
        page_lines = lines_by_page[hit.page_no] if hit.page_no < len(lines_by_page) else []
        if hit.line_index + 1 < len(page_lines):
            return _line_text(page_lines[hit.line_index + 1])
        return ""

    hits_by_field: dict[str, list[AnchorHit]] = {}
    for page_no, (page, lines) in enumerate(zip(recognition.pages, lines_by_page)):
        for hit in find_anchors(lines, page_no, page.height or 0.0):
            hits_by_field.setdefault(hit.field, []).append(hit)

    def add(name: str, value: Any, *, raw: str | None = None, conf: float = 0.0,
            layer: str = "rules", anchor: str | None = None,
            bbox: list[float] | None = None) -> None:
        if value in (None, "", []):
            return
        result.fields[name] = ExtractedField(
            name=name,
            value=value,
            raw=raw,
            confidence=max(0.0, min(1.0, conf)),
            layer=layer,
            anchor=anchor,
            bbox=bbox,
        )

    # ---- simple label:text fields ----
    for name in (
        "bill_no",
        "patient_id",
        "patient_name",
        "patient_type",
        "scheme",
        "policy_no",
        "claim_no",
        "doctor_name",
        "contact",
        "address",
        "issuer_address",
        "issuer_phone",
        "issuer_pan",
        "issuer_reg_no",
    ):
        hits = hits_by_field.get(name, [])
        chosen = None
        id_like = name.endswith(("_no", "_pan", "_id")) or name in {
            "contact", "bill_no", "issuer_phone",
        }
        # Most specific anchor first, then document order. Without this the
        # first line that merely *contains* a word wins (e.g. "Reg No" beating
        # "Hospital No" for patient_id).
        hits = sorted(hits, key=lambda h: (h.priority, h.line_index))
        if name.startswith("issuer_"):
            # Issuer details live on the letterhead, not in the patient block.
            hits = [h for h in hits if h.page_height and h.token.y_center < h.page_height * 0.35]
        for hit in hits:
            candidate = _clean_text_value(hit.remainder, require_alpha=not id_like)
            if not candidate:
                # value may be on the next line (label-only rows)
                nxt = next_line_text(hit)
                if nxt and not _ALL_ANCHOR_RE.match(nxt) and not _looks_like_table_header(nxt):
                    candidate = _clean_text_value(nxt, require_alpha=not id_like)
                    hit.score = 0.55
            if candidate:
                # numeric/ID fields must not swallow the next field's label
                if id_like:
                    candidate = re.split(r"\s{2,}", candidate)[0].strip()
                    # OCR glues label+value when cells touch: "B-3322Contact"
                    candidate = re.split(r"(?<=[0-9])(?=[A-Za-z])", candidate)[0].strip()
                    candidate = candidate.split()[0] if candidate.split() else candidate
                hit.remainder = candidate
                chosen = hit
                break
        if not chosen:
            continue
        value: Any = chosen.remainder
        if name in {"issuer_pan"}:
            match = _PAN_RE.search(_fix_numeric(chosen.remainder))
            value = match.group(1) if match else None
        elif name == "contact":
            value = _best_contact(hits) or chosen.remainder
        elif name == "patient_name":
            value = re.sub(r"^(?:mr|mrs|ms|miss|master|shri|smt)\.?\s+", "", chosen.remainder, flags=re.I)
        add(
            name,
            value,
            raw=chosen.remainder,
            conf=0.55 + 0.35 * chosen.score,
            anchor=chosen.pattern,
            bbox=chosen.token.bbox,
        )

    # ---- issuer name ----
    issuer, letterhead_address = _detect_issuer(recognition.pages, lines_by_page)
    if letterhead_address and "issuer_address" not in result.fields:
        add(
            "issuer_address",
            letterhead_address,
            raw=letterhead_address,
            conf=0.6,
            layer="fallback",
            anchor="letterhead line 2",
        )
    if issuer.value:
        anchored = hits_by_field.get("issuer_name") or []
        if anchored and anchored[0].remainder:
            hit = anchored[0]
            add("issuer_name", _clean_text_value(hit.remainder), raw=hit.remainder,
                conf=0.85, anchor=hit.pattern, bbox=hit.token.bbox)
        else:
            result.fields["issuer_name"] = issuer
    # issuer_type from the name
    if "issuer_name" in result.fields and result.fields["issuer_name"].value:
        lower = str(result.fields["issuer_name"].value).lower()
        kind = next((v for k, v in _ORG_KEYWORDS.items() if k in lower), None)
        if kind:
            add("issuer_type", kind, conf=0.8, layer="fallback", anchor="letterhead keyword")

    # ---- dates ----
    date_hits: list[AnchorHit] = (
        hits_by_field.get("bill_date_bs", []) + hits_by_field.get("bill_date_ad", [])
    )
    date_source = next(
        (h for h in hits_by_field.get("bill_date_bs", [])), None
    ) or next((h for h in hits_by_field.get("bill_date_ad", [])), None)

    candidates: list[DateCandidate] = []
    if date_source:
        candidates = find_date_candidates(date_source.remainder)
        if not candidates:
            candidates = find_date_candidates(next_line_text(date_source))
    if not candidates:
        candidates = find_date_candidates("\n".join(_line_text(line) for line in all_lines[:40]))

    resolved = resolve_dates(candidates)
    if resolved.get("ad"):
        add("bill_date_ad", resolved["ad"], raw=resolved.get("raw"),
            conf=0.85 if date_source else 0.6,
            anchor=date_source.pattern if date_source else "date-scan",
            bbox=date_source.token.bbox if date_source else None)
    if resolved.get("bs"):
        add("bill_date_bs", resolved["bs"], raw=resolved.get("raw"),
            conf=0.85 if date_source else 0.6,
            anchor=date_source.pattern if date_source else "derived",
            bbox=date_source.token.bbox if date_source else None)

    # ---- age / sex ----
    age_hits = hits_by_field.get("age_sex_raw", [])
    for hit in age_hits:
        parsed = parse_age_sex(hit.remainder)
        if parsed["age"] is not None or parsed["sex"]:
            add("age_sex_raw", _clean_text_value(hit.remainder), raw=hit.remainder,
                conf=0.8, anchor=hit.pattern, bbox=hit.token.bbox)
            add("age", parsed["age"], conf=0.8, anchor=hit.pattern)
            add("sex", parsed["sex"], conf=0.8, anchor=hit.pattern)
            break

    # ---- money ----
    for name in MONEY_FIELDS:
        if name in {"in_words", "currency"}:
            continue
        hits = hits_by_field.get(name, [])
        prefer_bottom = name in {"total", "sub_total", "balance"}
        chosen = _pick_number_hits(hits, all_lines, prefer_bottom=prefer_bottom)
        if not chosen:
            continue
        amount = parse_amount(chosen.remainder)
        if amount is None:
            continue
        add(name, amount, raw=chosen.remainder, conf=0.55 + 0.4 * chosen.score,
            anchor=chosen.pattern, bbox=chosen.token.bbox)

    # total fallback: the largest amount in the bottom third of the page
    if "total" not in result.fields and recognition.pages:
        page = recognition.pages[0]
        bottom_tokens = [
            t for t in page.tokens
            if t.y_center > (page.height or 0) * 0.6 and _NUMBER_RE.search(t.text)
        ]
        amounts = [a for a in (parse_amount(t.text) for t in bottom_tokens) if a]
        if amounts:
            biggest = max(amounts)
            add("total", biggest, raw=str(biggest), conf=0.35, layer="fallback",
                anchor="bottom-region-max")

    # ---- in words ----
    word_hits = hits_by_field.get("in_words", [])
    if word_hits:
        hit = word_hits[0]
        text = hit.remainder or next_line_text(hit)
        add("in_words", _clean_text_value(text, require_alpha=True), raw=text, conf=0.7,
            anchor=hit.pattern, bbox=hit.token.bbox)

    # ---- currency ----
    currency = _detect_currency(recognition.text)
    if currency:
        add("currency", currency, conf=0.85, layer="fallback", anchor="currency token")

    # ---- tables ----
    table_debug: dict[str, Any] = {}
    table_columns: dict[str, float] | None = None
    for page, lines in zip(recognition.pages, lines_by_page):
        items, debug = reconstruct_table(lines, page, table_columns)
        if debug.get("columns"):
            table_columns = debug["columns"]
        # Keep the first page that actually had a header as the debug sample;
        # continuation pages would otherwise overwrite it with an empty one.
        if debug.get("header_found") and not debug.get("continuation"):
            table_debug = {**debug, "page_no": page.page_no}
        if items:
            result.items.extend(items)
    result.debug = {
        "anchors": {
            name: [
                {"pattern": h.pattern, "line": h.line_index,
                 "remainder": h.remainder[:120]}
                for h in hits
            ]
            for name, hits in hits_by_field.items()
        },
        "table": table_debug,
        "lines": min(len(all_lines), 200),
        "engine": recognition.engine,
    }
    return result


def _detect_currency(text: str) -> str | None:
    if not text:
        return None
    if re.search(r"(?:nrs|npr|रू|रु)\b", text, re.IGNORECASE):
        return "NPR"
    if re.search(r"\brs\.?(?!\s*\d{0,2}\s*(?:usd|aud))", text, re.IGNORECASE):
        return "NPR"
    if re.search(r"\b(?:inr|₹)\b", text, re.IGNORECASE):
        return "INR"
    if re.search(r"\busd|\$", text, re.IGNORECASE):
        return "USD"
    return None
