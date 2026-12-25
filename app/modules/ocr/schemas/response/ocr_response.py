"""OCR Response Schemas - output validation for OCR endpoints."""
from typing import Any, Dict, List, Optional
from uuid import UUID

from pydantic import BaseModel, Field


class OCRFieldResult(BaseModel):
    """Single field extraction result with provenance."""
    field_name: str = Field(..., description="Canonical field name")
    field_value: Optional[Any] = Field(None, description="Extracted value")
    field_confidence: Optional[float] = Field(None, description="Composite confidence 0-1")
    source_layer: Optional[str] = Field(None, description="rules | table | llm | fallback | review")
    anchor: Optional[str] = Field(None, description="Label/anchor that produced the value")
    bbox: Optional[List[float]] = Field(None, description="[x0, y0, x1, y1] on the page")
    validation_status: Optional[str] = Field(None, description="pending/valid/invalid")


class OCRFlag(BaseModel):
    """A validation problem worth a human look."""
    code: str
    detail: str
    fields: List[str] = Field(default_factory=list)


class OCRResultItem(BaseModel):
    """One processed document (list view)."""
    id: str
    document_id: str
    entity_type: str
    doc_type: Optional[str] = None
    source_file: str
    issuer_name: Optional[str] = None
    patient_name: Optional[str] = None
    bill_no: Optional[str] = None
    total: Optional[float] = None
    bill_date_ad: Optional[str] = None
    bill_date_bs: Optional[str] = None
    overall_confidence: Optional[float] = None
    validation_status: str
    flags: List[Any] = Field(default_factory=list)
    processed_at: Optional[str] = None


class OCRResultDetailResponse(OCRResultItem):
    """Full detail for one document, including the review trail."""
    extracted_fields: Dict[str, Any] = Field(
        default_factory=dict,
        description="Nested canonical document; list data lives in line_items/medications/procedures/progress_notes",
    )
    field_confidence: Dict[str, float] = Field(default_factory=dict)
    reviewed_fields: Dict[str, Any] = Field(default_factory=dict)
    review_note: Optional[str] = None
    extraction_version: Optional[str] = None
    page_count: Optional[int] = None
    can_reprocess: bool = False


class OCRUploadSingleResponse(BaseModel):
    """Per-file upload outcome."""
    document_id: Optional[str] = Field(None, description="Document ID (null if rejected)")
    result_id: Optional[str] = Field(None, description="OCR result ID, use it for detail/debug/review")
    entity_type: Optional[str] = None
    source_file: str
    job_id: Optional[UUID] = None
    status: str = Field(..., description="completed | pending | rejected | duplicate")
    error: Optional[Any] = Field(None, description="{code, message} when status=rejected")
    extracted_fields: Dict[str, Any] = Field(default_factory=dict)
    overall_confidence: Optional[float] = None
    validation_status: str = "pending"
    flags: List[Any] = Field(default_factory=list)


class OCRBatchSummary(BaseModel):
    completed: int = 0
    pending: int = 0
    rejected: int = 0
    duplicate: int = 0


class OCRBatchUploadResponse(BaseModel):
    """Result of a multi-file upload (also used for single-file uploads)."""
    batch_id: str
    entity_type: str
    sync: bool
    total_files: int
    results: List[OCRUploadSingleResponse] = Field(default_factory=list)
    summary: OCRBatchSummary = Field(default_factory=OCRBatchSummary)


class OCRBatchStatusResponse(BaseModel):
    """Progress of a background batch."""
    batch_id: str
    total: int
    completed: int = 0
    failed: int = 0
    pending: int = 0
    progress: int = 0
    jobs: List[Dict[str, Any]] = Field(default_factory=list)


class OCRDebugResponse(BaseModel):
    """Intermediate state of every pipeline layer (for tuning, not for clients)."""
    document_id: str
    result_id: str
    recognition: Optional[Dict[str, Any]] = None
    extraction: Optional[Dict[str, Any]] = None
    validation: Optional[Dict[str, Any]] = None
    recomputed: bool = False


class OCRProfileResponse(BaseModel):
    """Extraction profile / template."""
    id: UUID
    name: str
    entity_type: str
    doc_type: Optional[str] = None
    active_fields: List[str] = Field(default_factory=list)
    field_patterns: Dict[str, Any] = Field(default_factory=dict)
    required_fields: List[str] = Field(default_factory=list)
    remote_schema: Optional[Dict[str, Any]] = None
    version: int = 1
    tenant_service_id: Optional[UUID] = None
    is_active: bool = True
    created_at: Optional[str] = None


class OCRSyncJob(BaseModel):
    """Background job status."""
    job_id: UUID
    status: str
    progress: int = 0
    stage: Optional[str] = None
    error: Optional[str] = None
    created_at: Optional[str] = None
    completed_at: Optional[str] = None
