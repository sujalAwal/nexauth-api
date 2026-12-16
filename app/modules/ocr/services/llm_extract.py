"""Local LLM layer (ollama) — structuring only, never arithmetic.

Used *only* to fill/clean fields that the rule layer could not resolve, split by
field type:

* amounts, dates, IDs, bill numbers -> **LLM is never asked**. Those must come
  from an OCR token or stay null.
* names, addresses, schemes, free text -> the LLM may propose a value, but it is
  accepted only if it appears (fuzzily) in the OCR text.

That grounding check, not ``temperature=0``, is what actually stops
hallucinated values from reaching the database.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from typing import Any

import httpx

from app.core.config import settings
from app.modules.ocr.services.extract import ExtractionResult, normalize_text
from app.modules.ocr.services.recognize import RecognitionResult

logger = logging.getLogger(__name__)

# Free-text fields the LLM is allowed to touch. Everything numeric is excluded
# on purpose — see module docstring.
LLM_ALLOWED_FIELDS = {
    "issuer_name",
    "issuer_address",
    "issuer_type",
    "patient_name",
    "address",
    "patient_type",
    "scheme",
    "doctor_name",
    "in_words",
}

PROMPT = """You extract fields from a hospital bill that has already been OCR'd.

Rules:
- Return only values that appear in the OCR text. Never guess.
- Use null when a field is not present.
- Never calculate, add, or correct numbers. Copy text exactly as printed.
- Keep names as printed (do not translate, do not title-case).
- Answer with JSON only, matching the given schema."""

# One line per field: a 3B model needs the field's meaning spelled out, not just
# its name, otherwise it happily reuses the hospital name as the doctor's.
FIELD_HINTS = {
    "issuer_name": "the hospital/clinic/pharmacy on the letterhead",
    "issuer_address": "the address printed in the letterhead (not the patient's)",
    "issuer_type": "one of: hospital, clinic, diagnostic, pharmacy, lab",
    "patient_name": "the person the bill is for",
    "address": "the patient's home address (not the hospital's)",
    "patient_type": "one of: General, OPD, IPD, Emergency, Cash, Credit, Camp",
    "scheme": "insurance / claim scheme name printed on the bill",
    "doctor_name": "the treating doctor, written after Dr. / Doctor",
    "in_words": "the bill total written in words, exactly as printed",
}

_PATIENT_TYPES = ("general", "opd", "ipd", "emergency", "cash", "credit", "camp", "insurance")
_DOCTOR_TITLE_RE = re.compile(r"\b(?:dr|doctor|prof|consultant)\b\.?", re.IGNORECASE)
_ISSUER_TYPES = {"hospital", "clinic", "diagnostic", "pharmacy", "lab", "laboratory"}
_IN_WORDS_RE = re.compile(
    r"(thousand|hundred|lakh|crore|million|only|रुपैयाँ|हजार|लाख|करोड)", re.IGNORECASE
)

# Values that are just the label (or a placeholder) rather than its content.
_LABEL_NOISE = {
    "dr", "dr.", "dr./doctor", "doctor", "doctor name", "name", "patient",
    "patient name", "address", "hospital", "clinic", "n/a", "na", "none",
    "null", "nil", "-", "—", "notavailable",
}


def _guard_field(name: str, value: str, extraction: ExtractionResult) -> str | None:
    """Deterministic per-field sanity checks on an LLM proposal.

    Grounding only proves the text exists somewhere on the page — a small model
    still picks the wrong line (e.g. the hospital name as the doctor). These
    checks are domain vocabulary, so they stay cheap and predictable.
    """
    squashed = re.sub(r"\s+", "", normalize_text(value)).lower()
    existing = extraction.values()

    # The model sometimes echoes the label it was asked for ("Dr. / Doctor",
    # "Name", "N/A"). Grounding cannot catch that: those words are on the page.
    if squashed in _LABEL_NOISE:
        return "value is a label, not content"

    if name == "patient_type":
        if not any(squashed.startswith(kind) for kind in _PATIENT_TYPES):
            return "not a known patient type"
    elif name == "issuer_type":
        if squashed not in _ISSUER_TYPES:
            return "not a known issuer type"
    elif name == "doctor_name":
        if not _DOCTOR_TITLE_RE.search(value):
            return "no doctor title (Dr./Doctor) in the value"
        issuer = existing.get("issuer_name")
        if issuer and re.sub(r"[^a-z0-9]", "", str(issuer).lower()) == re.sub(
            r"[^a-z0-9]", "", value.lower()
        ):
            return "equals the issuer name"
    elif name == "address":
        issuer_address = existing.get("issuer_address")
        if issuer_address and re.sub(r"[^a-z0-9]", "", str(issuer_address).lower()) == re.sub(
            r"[^a-z0-9]", "", value.lower()
        ):
            return "equals the issuer address"
    elif name in {"patient_name", "doctor_name", "issuer_name"}:
        if re.search(r"\d{3,}", value):
            return "name contains a number"
    elif name == "in_words":
        if not _IN_WORDS_RE.search(value) or len(squashed) < 6:
            return "not an amount in words"

    return None


@dataclass
class LlmFillResult:
    values: dict[str, Any] = field(default_factory=dict)
    agreement: dict[str, bool] = field(default_factory=dict)
    rejected: list[dict[str, str]] = field(default_factory=list)
    raw_response: str | None = None
    error: str | None = None
    elapsed_ms: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "filled": list(self.values.keys()),
            "rejected": self.rejected,
            "error": self.error,
            "elapsed_ms": round(self.elapsed_ms, 1),
        }


def _snippet(recognition: RecognitionResult, max_chars: int = 7000) -> str:
    """Send the informative bands, not a 3-page wall of text.

    A 3B model is far more reliable on ~40 relevant lines than on 200, and the
    latency drops accordingly.
    """
    text = recognition.text
    if len(text) <= max_chars:
        return text
    lines = [line for line in text.split("\n") if line.strip()]
    head = lines[:45]
    tail = lines[-30:] if len(lines) > 45 else []
    body = "\n".join(head + ["..."] + tail if tail else head)
    return body[:max_chars]


def _schema(fields: list[str]) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": {name: {"type": ["string", "null"]} for name in fields},
        "required": fields,
        "additionalProperties": False,
    }


def _grounded(value: str, ocr_text: str) -> bool:
    """Does ``value`` actually occur in the OCR text?"""
    candidate = re.sub(r"[^a-z0-9]", "", value.lower())
    if not candidate:
        return False
    haystack = re.sub(r"[^a-z0-9]", "", ocr_text.lower())
    if candidate in haystack:
        return True
    # Numbers often appear with different separators ("1,25,000" vs "125000").
    digits = re.sub(r"\D", "", value)
    if digits and len(digits) >= 3:
        return digits in re.sub(r"\D", "", ocr_text)
    return False


async def fill_missing_fields(
    recognition: RecognitionResult,
    extraction: ExtractionResult,
    *,
    min_confidence: float | None = None,
) -> LlmFillResult:
    """Ask the local model to fill low-confidence free-text fields."""
    result = LlmFillResult()
    if not settings.OCR_LLM_ENABLED:
        return result

    threshold = min_confidence if min_confidence is not None else settings.OCR_LLM_MIN_CONFIDENCE
    targets = [
        name
        for name in LLM_ALLOWED_FIELDS
        if extraction.fields.get(name) is None
        or float(extraction.fields[name].confidence) < threshold
    ]
    if not targets:
        return result

    ocr_text = recognition.text
    if not ocr_text.strip():
        return result

    hints = "\n".join(f"- {name}: {FIELD_HINTS[name]}" for name in sorted(targets) if name in FIELD_HINTS)
    payload = {
        "model": settings.OLLAMA_MODEL,
        "stream": False,
        "options": {"temperature": 0, "num_predict": 512, "top_p": 0.1},
        "format": _schema(sorted(targets)),
        "messages": [
            {"role": "system", "content": PROMPT},
            {
                "role": "user",
                "content": (
                    f"Fields to extract:\n{hints}\n\nOCR TEXT:\n{_snippet(recognition)}"
                ),
            },
        ],
    }

    import time as _time

    started = _time.perf_counter()
    try:
        async with httpx.AsyncClient(timeout=settings.OLLAMA_TIMEOUT_SECONDS) as client:
            response = await client.post(f"{settings.OLLAMA_BASE_URL.rstrip('/')}/api/chat", json=payload)
            response.raise_for_status()
            body = response.json()
    except Exception as exc:  # never let the optional layer break a document
        logger.warning("Ollama call failed: %s", exc)
        result.error = f"{type(exc).__name__}: {exc}"
        result.elapsed_ms = (_time.perf_counter() - started) * 1000
        return result

    result.elapsed_ms = (_time.perf_counter() - started) * 1000
    content = (body.get("message") or {}).get("content") or ""
    result.raw_response = content
    try:
        parsed = json.loads(content)
    except json.JSONDecodeError:
        result.error = "invalid JSON from model"
        return result

    for name in targets:
        value = parsed.get(name)
        if value is None or str(value).strip() == "":
            continue
        text_value = str(value).strip()
        if not _grounded(text_value, ocr_text):
            result.rejected.append({"field": name, "value": text_value, "reason": "not found in OCR text"})
            continue
        guard = _guard_field(name, text_value, extraction)
        if guard:
            result.rejected.append({"field": name, "value": text_value, "reason": guard})
            continue
        existing = extraction.fields.get(name)
        if existing and existing.value:
            same = normalize_text(str(existing.value)).lower() == normalize_text(text_value).lower()
            result.agreement[name] = same
            if same:
                continue  # rule layer already had it; agreement boosts confidence
        result.values[name] = text_value
        result.agreement.setdefault(name, True)

    return result
