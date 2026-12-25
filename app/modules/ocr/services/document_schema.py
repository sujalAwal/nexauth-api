"""Canonical document schema, entity registry and remote payload normalization.

This module is the single source of truth for the OCR output contract.  Every
entity type (hospital bill, pharmacy bill, discharge summary, prescription, ...)
is normalised into the same nested document shape; fields that are not present
on a given document are ``null`` (or an empty list).

Remote response contract (``POST /v1/extract``):

    {"fields": {"document_type": "...", "facility": {...}, ...}}

The remote service receives the same structure as a template where leaves are
short descriptions (``"string or null"`` etc.).
"""

from __future__ import annotations

import copy
import json
import re
from dataclasses import dataclass, field
from typing import Any

# ---------------------------------------------------------------------------
# Canonical nested schema
# ---------------------------------------------------------------------------

FACILITY_FIELDS = [
    "name",
    "address",
    "phone",
    "pan_vat_registration",
    "registration_no",
    "other_header_text",
    "type",
]

BILL_FIELDS = [
    "number",
    "date",
    "date_bs",
    "date_ad",
    "time",
    "encounter_or_patient_id",
    "claim_or_insurance_ref",
    "payment_mode",
]

PATIENT_FIELDS = [
    "name",
    "age",
    "sex",
    "age_sex_combined",
    "address",
    "contact",
    "other_ids",
    "patient_type",
    "scheme",
    "policy_no",
    "claim_no",
]

CLINICAL_FIELDS = [
    "department",
    "doctor_name",
    "doctor_qualification",
    "doctor_nmc_number",
    "doctor_signature_present",
    "doctor_stamp_present",
    "admission_date",
    "admission_time",
    "admission_mode",
    "discharge_date",
    "discharge_time",
    "total_days",
    "icu_days",
    "ward_bed",
    "room_bed",
    "discharge_status",
    "provisional_diagnosis",
    "final_diagnosis",
    "diagnosis",
    "chief_complaints",
    "history",
    "past_history",
    "allergies",
    "vitals",
    "examination",
    "findings",
    "investigations_summary",
    "treatment_course",
    "condition_at_discharge",
    "advice_followup",
    "pre_op_diagnosis",
    "post_op_diagnosis",
    "procedure_name",
    "procedure_type",
    "anaesthesia_type",
    "surgeon",
    "assistants",
    "anaesthetist",
    "procedure_steps",
    "implants",
    "complications",
    "blood_loss",
    "specimens",
    "post_op_instructions",
    "package",
]

FINANCIAL_FIELDS = [
    "subtotal",
    "discount",
    "vat_tax",
    "taxable",
    "insurance_amount",
    "patient_paid",
    "grand_total",
    "amount_in_words",
    "balance",
    "currency",
]

LINE_ITEM_FIELDS = [
    "sno",
    "hs_code",
    "description",
    "quantity",
    "rate",
    "amount",
    "batch",
    "expiry",
    "category_hint",
    "as_written",
]

MEDICATION_FIELDS = [
    "name",
    "strength_form",
    "dose",
    "route",
    "frequency",
    "duration_quantity",
    "instructions",
    "as_written",
]

PROCEDURE_FIELDS = [
    "name",
    "date",
    "surgeon",
    "type",
    "anaesthesia",
    "findings",
    "steps",
    "implants",
    "complications",
    "blood_loss",
    "specimens",
    "instructions",
    "as_written",
]

PROGRESS_NOTE_FIELDS = [
    "date_time",
    "findings",
    "assessment",
    "plan",
    "author",
    "as_written",
]

LIST_ITEM_FIELDS: dict[str, list[str]] = {
    "line_items": LINE_ITEM_FIELDS,
    "medications": MEDICATION_FIELDS,
    "procedures": PROCEDURE_FIELDS,
    "progress_notes": PROGRESS_NOTE_FIELDS,
}

MONEY_FIELDS = {
    "subtotal",
    "discount",
    "vat_tax",
    "taxable",
    "insurance_amount",
    "patient_paid",
    "grand_total",
    "balance",
}

NUMERIC_ITEM_FIELDS = {"quantity", "rate", "amount"}
INTEGER_CLINICAL_FIELDS = {"total_days", "icu_days"}
DATE_FIELDS = {
    "date",
    "date_bs",
    "date_ad",
    "admission_date",
    "discharge_date",
    "admission_time",
    "discharge_time",
    "date_time",
    "expiry",
}


def default_document(document_type: str | None = None) -> dict[str, Any]:
    """Return a complete canonical document with every key present."""
    return {
        "document_type": document_type,
        "facility": {name: None for name in FACILITY_FIELDS},
        "bill": {name: None for name in BILL_FIELDS},
        "patient": {name: None for name in PATIENT_FIELDS},
        "clinical": {name: None for name in CLINICAL_FIELDS},
        "line_items": [],
        "medications": [],
        "procedures": [],
        "progress_notes": [],
        "financials": {name: None for name in FINANCIAL_FIELDS},
        "signatures_stamps": None,
        "handwritten_or_extra_text": None,
        "raw_notes": None,
    }


# ---------------------------------------------------------------------------
# Entity type registry
# ---------------------------------------------------------------------------

# Which canonical sections/keys each entity type asks the remote service for.
# ``auto`` asks for the full union so the remote model can detect the type.
_BASE_SECTIONS = {
    "document_type": True,
    "facility": ["name", "address", "phone", "pan_vat_registration", "other_header_text"],
    "bill": [
        "number",
        "date",
        "date_bs",
        "time",
        "encounter_or_patient_id",
        "claim_or_insurance_ref",
        "payment_mode",
    ],
    "patient": [
        "name",
        "age",
        "sex",
        "age_sex_combined",
        "address",
        "contact",
        "other_ids",
    ],
    "clinical": [
        "department",
        "doctor_name",
        "admission_date",
        "discharge_date",
        "room_bed",
        "diagnosis",
        "package",
    ],
    "line_items": True,
    "financials": [
        "subtotal",
        "discount",
        "vat_tax",
        "insurance_amount",
        "patient_paid",
        "grand_total",
        "amount_in_words",
        "balance",
    ],
    "signatures_stamps": True,
    "handwritten_or_extra_text": True,
    "raw_notes": True,
}

ENTITY_TYPES: dict[str, dict[str, Any]] = {
    "hospital_bill": {
        "label": "Hospital Bill",
        "sections": _BASE_SECTIONS,
        "required": [
            "facility.name",
            "patient.name",
            "bill.number",
            "financials.grand_total",
        ],
    },
    "pharmacy_bill": {
        "label": "Pharmacy Bill",
        "sections": _BASE_SECTIONS,
        "required": [
            "facility.name",
            "patient.name",
            "bill.number",
            "financials.grand_total",
        ],
    },
    "discharge_summary": {
        "label": "Discharge Summary",
        "sections": {
            "document_type": True,
            "facility": ["name", "address", "phone", "pan_vat_registration", "other_header_text"],
            "bill": [
                "number",
                "date",
                "date_bs",
                "encounter_or_patient_id",
                "claim_or_insurance_ref",
            ],
            "patient": PATIENT_FIELDS,
            "clinical": CLINICAL_FIELDS,
            "medications": True,
            "procedures": True,
            "financials": ["insurance_amount", "patient_paid", "grand_total", "balance"],
            "signatures_stamps": True,
            "handwritten_or_extra_text": True,
            "raw_notes": True,
        },
        "required": ["patient.name", "clinical.admission_date", "clinical.discharge_date"],
    },
    "admission_note": {
        "label": "Admission Note / Indoor Case Paper",
        "sections": {
            "document_type": True,
            "facility": ["name", "address", "phone"],
            "bill": ["number", "date", "date_bs", "time", "encounter_or_patient_id"],
            "patient": PATIENT_FIELDS,
            "clinical": CLINICAL_FIELDS,
            "line_items": True,
            "progress_notes": True,
            "signatures_stamps": True,
            "handwritten_or_extra_text": True,
            "raw_notes": True,
        },
        "required": ["patient.name", "clinical.admission_date", "clinical.chief_complaints"],
    },
    "progress_note": {
        "label": "Progress Note",
        "sections": {
            "document_type": True,
            "facility": ["name", "address"],
            "bill": ["number", "date", "date_bs", "time", "encounter_or_patient_id"],
            "patient": PATIENT_FIELDS,
            "clinical": CLINICAL_FIELDS,
            "progress_notes": True,
            "signatures_stamps": True,
            "handwritten_or_extra_text": True,
            "raw_notes": True,
        },
        "required": ["patient.name"],
    },
    "operation_note": {
        "label": "Operation Note",
        "sections": {
            "document_type": True,
            "facility": ["name", "address", "phone"],
            "bill": ["number", "date", "date_bs", "time", "encounter_or_patient_id", "claim_or_insurance_ref"],
            "patient": PATIENT_FIELDS,
            "clinical": CLINICAL_FIELDS,
            "procedures": True,
            "signatures_stamps": True,
            "handwritten_or_extra_text": True,
            "raw_notes": True,
        },
        "required": ["patient.name", "clinical.procedure_name"],
    },
    "prescription": {
        "label": "Prescription",
        "sections": {
            "document_type": True,
            "facility": ["name", "address", "phone", "registration_no"],
            "bill": ["number", "date", "date_bs", "time"],
            "patient": ["name", "age", "sex", "age_sex_combined", "address", "contact", "other_ids"],
            "clinical": [
                "doctor_name",
                "doctor_qualification",
                "doctor_nmc_number",
                "doctor_signature_present",
                "doctor_stamp_present",
                "diagnosis",
            ],
            "medications": True,
            "signatures_stamps": True,
            "handwritten_or_extra_text": True,
            "raw_notes": True,
        },
        "required": ["patient.name", "clinical.doctor_name"],
    },
    "auto": {
        "label": "Auto-detected medical document",
        "sections": {
            "document_type": True,
            "facility": FACILITY_FIELDS,
            "bill": BILL_FIELDS,
            "patient": PATIENT_FIELDS,
            "clinical": CLINICAL_FIELDS,
            "line_items": True,
            "medications": True,
            "procedures": True,
            "progress_notes": True,
            "financials": FINANCIAL_FIELDS,
            "signatures_stamps": True,
            "handwritten_or_extra_text": True,
            "raw_notes": True,
        },
        "required": ["document_type"],
    },
}

KNOWN_ENTITY_TYPES = tuple(ENTITY_TYPES.keys())

DOCUMENT_TYPE_ALIASES = {
    "hospital bill": "hospital_bill",
    "hospital_bill": "hospital_bill",
    "pharmacy bill": "pharmacy_bill",
    "pharmacy_bill": "pharmacy_bill",
    "medical bill": "hospital_bill",
    "discharge summary": "discharge_summary",
    "discharge_summary": "discharge_summary",
    "admission note": "admission_note",
    "admission_note": "admission_note",
    "indoor case paper": "admission_note",
    "progress note": "progress_note",
    "progress_note": "progress_note",
    "operation note": "operation_note",
    "operation_note": "operation_note",
    "operative note": "operation_note",
    "prescription": "prescription",
}


def slugify_document_type(value: str | None) -> str | None:
    if not value:
        return None
    text = str(value).strip().lower()
    if not text or text == "null":
        return None
    if text in DOCUMENT_TYPE_ALIASES:
        return DOCUMENT_TYPE_ALIASES[text]
    slug = re.sub(r"[^a-z0-9]+", "_", text).strip("_")
    return DOCUMENT_TYPE_ALIASES.get(slug, slug or None)


def is_known_entity_type(entity_type: str | None) -> bool:
    return bool(entity_type) and entity_type in ENTITY_TYPES


def required_paths(entity_type: str) -> list[str]:
    return list(ENTITY_TYPES.get(entity_type, ENTITY_TYPES["auto"]).get("required", []))


def _placeholder(key: str) -> str:
    if key == "description":
        return "string as written"
    if key == "raw_notes":
        return "any additional observations without inventing data"
    if key == "signatures_stamps":
        return "string description or null"
    if key == "doctor_signature_present" or key == "doctor_stamp_present":
        return "true/false/null"
    if key in DATE_FIELDS:
        return "string as written or null"
    return "string or null"


def _select_sections(entity_type: str, placeholders: bool) -> dict[str, Any]:
    cfg = ENTITY_TYPES.get(entity_type) or ENTITY_TYPES["auto"]
    sections = cfg["sections"]
    out: dict[str, Any] = {}
    for section, spec in sections.items():
        if spec is True:
            if section == "document_type":
                out[section] = "string or null" if placeholders else None
            elif section in LIST_ITEM_FIELDS:
                item: dict[str, Any] = {}
                for key in LIST_ITEM_FIELDS[section]:
                    item[key] = _placeholder(key) if placeholders else None
                out[section] = [item]
            else:
                out[section] = "string or null" if placeholders else None
            continue
        if spec:
            full_section = {
                "facility": FACILITY_FIELDS,
                "bill": BILL_FIELDS,
                "patient": PATIENT_FIELDS,
                "clinical": CLINICAL_FIELDS,
                "financials": FINANCIAL_FIELDS,
            }[section]
            out[section] = {
                key: (_placeholder(key) if placeholders else None)
                for key in full_section
                if key in spec
            }
    return out


def remote_request_schema(entity_type: str) -> dict[str, Any]:
    """Template sent to ``POST /v1/extract`` as the ``fields`` form value."""
    return _select_sections(entity_type, placeholders=True)


def entity_response_template(entity_type: str) -> dict[str, Any]:
    """Canonical shape for an entity type (all keys present, nullable)."""
    return _select_sections(entity_type, placeholders=False)


# ---------------------------------------------------------------------------
# Helpers: clean, coerce, flatten and path access
# ---------------------------------------------------------------------------

def _clean_value(value: Any) -> Any:
    """Recursively turn empty / literal ``"null"`` strings into ``None``."""
    if value is None:
        return None
    if isinstance(value, str):
        stripped = value.strip()
        if not stripped or stripped.lower() == "null":
            return None
        return stripped
    if isinstance(value, dict):
        return {k: _clean_value(v) for k, v in value.items()}
    if isinstance(value, list):
        cleaned = [_clean_value(v) for v in value]
        return [v for v in cleaned if v is not None]
    return value


_NUMBER_RE = re.compile(r"-?\d[\d,]*(?:\.\d+)?")


def parse_number(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip()
    if not text or text.lower() == "null":
        return None
    match = _NUMBER_RE.search(text.replace(" ", ""))
    if not match:
        return None
    try:
        return float(match.group(0).replace(",", ""))
    except ValueError:
        return None


def parse_bool(value: Any) -> bool | None:
    if value is None or isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    if text in {"true", "yes", "present", "1"}:
        return True
    if text in {"false", "no", "absent", "0"}:
        return False
    return None


def get_path(doc: dict[str, Any], path: str, default: Any = None) -> Any:
    cur: Any = doc
    for part in path.split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        elif isinstance(cur, list) and part.isdigit() and int(part) < len(cur):
            cur = cur[int(part)]
        else:
            return default
    return cur


def set_path(doc: dict[str, Any], path: str, value: Any) -> None:
    parts = path.split(".")
    cur: Any = doc
    for part in parts[:-1]:
        if isinstance(cur, list) and part.isdigit():
            cur = cur[int(part)]
        else:
            if part not in cur or not isinstance(cur[part], (dict, list)):
                cur[part] = {} if not part.isdigit() else []
            cur = cur[part]
    last = parts[-1]
    if isinstance(cur, list) and last.isdigit():
        cur[int(last)] = value
    else:
        cur[last] = value


def flatten_document(doc: Any, prefix: str = "") -> dict[str, Any]:
    out: dict[str, Any] = {}
    if isinstance(doc, dict):
        for key, value in doc.items():
            path = f"{prefix}.{key}" if prefix else key
            if isinstance(value, dict):
                out.update(flatten_document(value, path))
            elif isinstance(value, list):
                if not value:
                    out[path] = []
                else:
                    for idx, item in enumerate(value):
                        if isinstance(item, dict):
                            out.update(flatten_document(item, f"{path}.{idx}"))
                        else:
                            out[f"{path}.{idx}"] = item
            else:
                out[path] = value
    return out


def _all_scalar_paths(node: Any, prefix: str = "") -> set[str]:
    paths: set[str] = set()
    if isinstance(node, dict):
        for key, value in node.items():
            path = f"{prefix}.{key}" if prefix else key
            if isinstance(value, dict):
                paths.update(_all_scalar_paths(value, path))
            elif isinstance(value, list):
                paths.add(path)
            else:
                paths.add(path)
    return paths


_CANONICAL_TEMPLATE = default_document()
_CANONICAL_SCALAR_PATHS = _all_scalar_paths(_CANONICAL_TEMPLATE)
_CANONICAL_LIST_FIELDS = set(LIST_ITEM_FIELDS)


def is_valid_canonical_path(path: str) -> bool:
    """Whether a dotted path can be corrected through the review API."""
    if not path:
        return False
    if path in _CANONICAL_SCALAR_PATHS or path in _CANONICAL_LIST_FIELDS:
        return True
    parts = path.split(".")
    if len(parts) == 3 and parts[0] in _CANONICAL_LIST_FIELDS and parts[1].isdigit():
        return parts[2] in LIST_ITEM_FIELDS.get(parts[0], [])
    return False


def canonical_paths() -> list[str]:
    paths = set(_CANONICAL_SCALAR_PATHS) | set(_CANONICAL_LIST_FIELDS)
    for list_name, keys in LIST_ITEM_FIELDS.items():
        for key in keys:
            paths.add(f"{list_name}.<index>.{key}")
    return sorted(paths)


# ---------------------------------------------------------------------------
# Legacy flat extraction -> canonical document
# ---------------------------------------------------------------------------

LEGACY_FIELD_PATHS: dict[str, str] = {
    "issuer_name": "facility.name",
    "issuer_pan": "facility.pan_vat_registration",
    "issuer_reg_no": "facility.registration_no",
    "issuer_address": "facility.address",
    "issuer_phone": "facility.phone",
    "issuer_type": "facility.type",
    "bill_no": "bill.number",
    "bill_date_bs": "bill.date_bs",
    "bill_date_ad": "bill.date_ad",
    "bill_time": "bill.time",
    "patient_name": "patient.name",
    "patient_id": "patient.other_ids",
    "age": "patient.age",
    "sex": "patient.sex",
    "age_sex_raw": "patient.age_sex_combined",
    "contact": "patient.contact",
    "address": "patient.address",
    "patient_type": "patient.patient_type",
    "scheme": "patient.scheme",
    "policy_no": "patient.policy_no",
    "claim_no": "patient.claim_no",
    "doctor_name": "clinical.doctor_name",
    "sub_total": "financials.subtotal",
    "discount": "financials.discount",
    "taxable": "financials.taxable",
    "vat": "financials.vat_tax",
    "total": "financials.grand_total",
    "amount_paid": "financials.patient_paid",
    "balance": "financials.balance",
    "in_words": "financials.amount_in_words",
    "currency": "financials.currency",
}


def legacy_field_to_path(name: str) -> str:
    return LEGACY_FIELD_PATHS.get(name, name)


def legacy_item_to_canonical(item: dict[str, Any]) -> dict[str, Any]:
    out = {key: None for key in LINE_ITEM_FIELDS}
    out["sno"] = str(item["sn"]) if item.get("sn") is not None else None
    out["hs_code"] = item.get("hs_code")
    out["description"] = item.get("description")
    out["quantity"] = parse_number(item.get("qty") if "qty" in item else item.get("quantity"))
    out["rate"] = parse_number(item.get("rate"))
    out["amount"] = parse_number(item.get("amount"))
    out["batch"] = item.get("batch")
    out["expiry"] = item.get("expiry")
    out["category_hint"] = item.get("category_hint")
    return out


def from_legacy_extraction(extraction: Any, entity_type: str | None = None) -> dict[str, Any]:
    """Convert ``extract.ExtractionResult`` into the canonical nested document."""
    doc = default_document(entity_type if entity_type else None)
    for name, field_obj in (getattr(extraction, "fields", {}) or {}).items():
        path = legacy_field_to_path(name)
        value = field_obj.value
        if value in (None, "", []):
            continue
        if entity_type in {"hospital_bill", "pharmacy_bill"}:
            if path == "financials.vat_tax":
                value = parse_number(value)
            elif name in {"bill_date_ad", "bill_date_bs"}:
                value = str(value)
            elif path in {
                "financials.subtotal",
                "financials.discount",
                "financials.taxable",
                "financials.grand_total",
                "financials.patient_paid",
                "financials.balance",
            }:
                value = parse_number(value)
        set_path(doc, path, value)
    items = []
    for item in getattr(extraction, "items", []) or []:
        if isinstance(item, dict):
            items.append(legacy_item_to_canonical(item))
    doc["line_items"] = items
    return doc


# ---------------------------------------------------------------------------
# Remote payload normalization
# ---------------------------------------------------------------------------

@dataclass
class NormalizedRemote:
    doc: dict[str, Any]
    detected_document_type: str | None = None
    document_type_raw: str | None = None
    unmapped: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "document_type": self.detected_document_type,
            "document_type_raw": self.document_type_raw,
            "unmapped": self.unmapped,
        }


def _coerce_section_value(section: str, key: str, value: Any) -> Any:
    if value is None:
        return None
    if section == "financials" and key in MONEY_FIELDS:
        return parse_number(value)
    if section == "clinical":
        if key in INTEGER_CLINICAL_FIELDS:
            num = parse_number(value)
            if num is None:
                return None
            return int(num) if float(num).is_integer() else num
        if key in {"doctor_signature_present", "doctor_stamp_present"}:
            return parse_bool(value)
    if section == "bill" and key in {"date_ad", "date_bs", "date"}:
        return str(value).strip()
    return value


def _normalize_list(section: str, raw_items: Any, unmapped: dict[str, Any]) -> list[dict[str, Any]]:
    keys = LIST_ITEM_FIELDS[section]
    out: list[dict[str, Any]] = []
    if not isinstance(raw_items, list):
        return out
    for idx, raw_item in enumerate(raw_items):
        if not isinstance(raw_item, dict):
            continue
        clean = _clean_value(raw_item)
        item = {key: clean.get(key) for key in keys}
        for key in ("quantity", "rate", "amount"):
            if key in keys:
                item[key] = parse_number(clean.get(key))
        # ignore empty rows
        if not any(v not in (None, "", []) for v in item.values()):
            continue
        for key, value in clean.items():
            if key not in keys and value is not None:
                unmapped[f"{section}.{idx}.{key}"] = value
        out.append(item)
    return out


def normalize_remote_fields(
    raw_fields: Any,
    *,
    requested_entity_type: str,
) -> NormalizedRemote:
    """Map a remote ``fields`` object onto the canonical document shape."""
    requested = requested_entity_type if requested_entity_type in ENTITY_TYPES else "auto"
    template = entity_response_template(requested) if requested != "auto" else default_document()
    if not isinstance(raw_fields, dict):
        raw_fields = {}
    clean = _clean_value(raw_fields)
    unmapped: dict[str, Any] = {}

    raw_doc_type = clean.get("document_type") if isinstance(clean, dict) else None
    detected = slugify_document_type(raw_doc_type)
    if detected is None and requested != "auto":
        detected = requested

    doc = default_document(detected)
    template_for_detected = (
        entity_response_template(detected)
        if detected and detected in ENTITY_TYPES and detected != "auto"
        else None
    )
    # Use the union of requested and detected templates so auto-detected types
    # can still carry sections the concrete requested profile did not list.
    base_template = copy.deepcopy(template)
    if template_for_detected:
        base_template = _deep_union_template(base_template, template_for_detected)

    known_sections = {
        "facility": FACILITY_FIELDS,
        "bill": BILL_FIELDS,
        "patient": PATIENT_FIELDS,
        "clinical": CLINICAL_FIELDS,
        "financials": FINANCIAL_FIELDS,
    }
    for section, fields in known_sections.items():
        source = clean.get(section)
        if not isinstance(source, dict):
            if source is not None and source != "":
                unmapped[section] = source
            continue
        target = doc[section]
        for key in fields:
            if key in source:
                target[key] = _coerce_section_value(section, key, source.get(key))
            elif key in base_template.get(section, {}):
                target[key] = None
        for key, value in source.items():
            if key not in fields and value is not None:
                unmapped[f"{section}.{key}"] = value

    for list_name in LIST_ITEM_FIELDS:
        if list_name in clean:
            doc[list_name] = _normalize_list(list_name, clean.get(list_name), unmapped)
        else:
            doc[list_name] = []

    for scalar in ("signatures_stamps", "handwritten_or_extra_text", "raw_notes"):
        if scalar in clean:
            doc[scalar] = clean.get(scalar)

    for key, value in clean.items():
        if key != "document_type" and key not in known_sections and key not in LIST_ITEM_FIELDS and key not in {
            "signatures_stamps",
            "handwritten_or_extra_text",
            "raw_notes",
        }:
            if value is not None:
                unmapped[key] = value

    return NormalizedRemote(
        doc=doc,
        detected_document_type=detected,
        document_type_raw=raw_doc_type if isinstance(raw_doc_type, str) else None,
        unmapped=unmapped,
    )


def _deep_union_template(a: dict[str, Any], b: dict[str, Any]) -> dict[str, Any]:
    out = copy.deepcopy(a)
    for key, value in b.items():
        if key not in out:
            out[key] = copy.deepcopy(value)
        elif isinstance(out[key], dict) and isinstance(value, dict):
            for subkey, subval in value.items():
                out[key].setdefault(subkey, subval)
        elif isinstance(out[key], list) and out[key] and isinstance(value, list) and value:
            if isinstance(out[key][0], dict) and isinstance(value[0], dict):
                for subkey, subval in value[0].items():
                    out[key][0].setdefault(subkey, subval)
    return out


# ---------------------------------------------------------------------------
# Multi-page merge
# ---------------------------------------------------------------------------

def document_type_conflicts(docs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    conflicts = []
    seen = {}
    for idx, doc in enumerate(docs):
        dtype = doc.get("document_type")
        if dtype:
            seen.setdefault(dtype, idx)
    if len(seen) > 1:
        conflicts.append({
            "path": "document_type",
            "values": list(seen.keys()),
            "pages": list(seen.values()),
        })
    return conflicts


def merge_documents(docs: list[dict[str, Any]]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Merge per-page canonical documents in page order.

    - scalars: first non-null wins; differing later non-null values -> conflict
    - lists: append, exact duplicates skipped
    - extra narrative: join unique non-empty values with newlines
    """
    if not docs:
        return default_document(), []
    merged = default_document(docs[0].get("document_type"))
    conflicts: list[dict[str, Any]] = []
    conflicts.extend(document_type_conflicts(docs))

    list_names = set(LIST_ITEM_FIELDS)
    scalar_sections = {
        "facility": FACILITY_FIELDS,
        "bill": BILL_FIELDS,
        "patient": PATIENT_FIELDS,
        "clinical": CLINICAL_FIELDS,
        "financials": FINANCIAL_FIELDS,
    }

    first_pages: dict[str, int] = {}
    for idx, doc in enumerate(docs):
        dtype = doc.get("document_type")
        if merged.get("document_type") is None and dtype:
            merged["document_type"] = dtype
        for section, keys in scalar_sections.items():
            for key in keys:
                value = (doc.get(section) or {}).get(key)
                if value in (None, "", []):
                    continue
                path = f"{section}.{key}"
                current = merged[section].get(key)
                if current in (None, "", []):
                    merged[section][key] = value
                    first_pages[path] = idx
                elif current != value:
                    conflicts.append({
                        "path": path,
                        "values": [current, value],
                        "pages": [first_pages.get(path, 0), idx],
                    })

    for list_name in list_names:
        items: list[dict[str, Any]] = []
        seen: set[str] = set()
        for doc in docs:
            for item in doc.get(list_name) or []:
                key = json.dumps(item, sort_keys=True, ensure_ascii=False, default=str)
                if key not in seen:
                    seen.add(key)
                    items.append(copy.deepcopy(item))
        merged[list_name] = items

    for scalar in ("signatures_stamps", "handwritten_or_extra_text", "raw_notes"):
        values: list[str] = []
        for doc in docs:
            value = doc.get(scalar)
            if value in (None, ""):
                continue
            if scalar == "signatures_stamps":
                if not merged.get(scalar):
                    merged[scalar] = value
                elif str(value) != str(merged.get(scalar)):
                    conflicts.append({"path": scalar, "values": [merged.get(scalar), value], "pages": []})
                continue
            text = str(value)
            if text not in values:
                values.append(text)
        if scalar != "signatures_stamps" and values:
            merged[scalar] = "\n".join(values)

    return merged, conflicts


def document_flat_values(doc: dict[str, Any]) -> dict[str, Any]:
    return flatten_document(doc)
