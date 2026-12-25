"""OCR Request Schemas - input validation for OCR endpoints."""
import json
from typing import Any, Optional
from uuid import UUID

from pydantic import BaseModel, Field

CANONICAL_FIELD_NAMES = [
    "issuer_name", "issuer_pan", "issuer_reg_no", "issuer_address", "issuer_phone",
    "issuer_type", "bill_no", "bill_date_bs", "bill_date_ad", "bill_time",
    "patient_name", "patient_id", "age", "sex", "age_sex_raw", "contact",
    "address", "patient_type", "scheme", "policy_no", "claim_no", "doctor_name",
    "sub_total", "discount", "taxable", "vat", "total", "amount_paid", "balance",
    "in_words", "currency",
]


def _json_ready(value: Any) -> Any:
    """Accept both real JSON values and JSON-encoded strings (legacy clients)."""
    if isinstance(value, (str, bytes, bytearray)):
        try:
            return json.loads(value)
        except (json.JSONDecodeError, TypeError, ValueError):
            return value
    return value


class OCRUploadRequest(BaseModel):
    """Non-multipart upload description (files are read from the request body)."""
    entity_type: str = Field(..., description="Entity type: hospital_bill, prescription, ...")
    sync: bool = Field(True, description="Process now (true) or queue a background job (false)")
    tenant_service_id: Optional[UUID] = Field(None, description="Optional tenant scope")


class OCRProfileCreateRequest(BaseModel):
    """Create an extraction profile (template) for an entity type."""
    name: str = Field(..., min_length=1, max_length=255)
    entity_type: str = Field(..., description="Entity type this profile applies to")
    doc_type: Optional[str] = Field(None, description="Document type, defaults to entity_type")
    active_fields: Any = Field(
        default_factory=list,
        description="List (or JSON string) of canonical field names to extract",
    )
    field_patterns: Any = Field(
        default_factory=dict,
        description="Anchor patterns per field: {\"total\": [\"grand\\\\s*total\"]}",
    )
    required_fields: Any = Field(
        default_factory=list, description="Fields that must be present to auto-accept"
    )
    issuer_signature: Any = Field(
        default_factory=list, description="Letterhead keywords identifying the issuer"
    )
    table_header_tokens: Any = Field(
        default_factory=list, description="Extra tokens that mark a table header row"
    )
    arithmetic_rules: Any = Field(
        default_factory=dict, description="Arithmetic checks for this document type"
    )
    remote_schema: Optional[Any] = Field(
        None,
        description="Optional canonical template for the remote extraction service; defaults to the entity schema",
    )
    tenant_service_id: Optional[UUID] = Field(
        None, description="Optional tenantServiceId scope (null = global scope)"
    )


class OCRProfileUpdateRequest(BaseModel):
    """Update an extraction profile."""
    name: Optional[str] = Field(None, min_length=1, max_length=255)
    doc_type: Optional[str] = None
    active_fields: Optional[Any] = None
    field_patterns: Optional[Any] = None
    required_fields: Optional[Any] = None
    issuer_signature: Optional[Any] = None
    table_header_tokens: Optional[Any] = None
    arithmetic_rules: Optional[Any] = None
    remote_schema: Optional[Any] = None
    is_active: Optional[bool] = None


class OCRSearchFilters(BaseModel):
    """OCR results list filtering."""
    entity_type: Optional[str] = Field(None, description="Filter by entity type")
    source_file: Optional[str] = Field(None, description="Filter by filename fragment")
    validation_status: Optional[str] = Field(
        None, description="pending | valid | invalid | needs_review"
    )
    issuer_name: Optional[str] = Field(None, description="Filter by issuing hospital/clinic")
    search: Optional[str] = Field(None, description="Search patient name, bill no, issuer")
    tenant_service_id: Optional[UUID] = Field(None, description="Optional tenant scope")


class OCRFieldCorrectionRequest(BaseModel):
    """Human correction of a processed document (feeds the golden set)."""
    fields: dict[str, Any] = Field(..., description="field name -> corrected value")
    note: Optional[str] = Field(None, description="Why the value was changed")


class OCRSyncStatusRequest(BaseModel):
    """Sync status check for a single job."""
    job_id: UUID = Field(..., description="OCR Job ID to check status for")
