"""OCR Models - entity-agnostic OCR result storage."""
import enum
import uuid
from datetime import datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Enum,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base
from uuid_extensions import uuid7  # pip package: "uuid7" (declare in requirements)

from app.utils.models.mixin.soft_delete import SoftDeleteMixin


NULL_SCOPE_UUID = "00000000-0000-0000-0000-000000000000"

# Expression used so rows with tenant_service_id IS NULL still collide with each
# other in the unique indexes (plain NULLs are considered distinct by Postgres).
_TENANT_SCOPE_EXPR = text(
    f"coalesce(tenant_service_id, '{NULL_SCOPE_UUID}'::uuid)"
)


def generate_uuid7() -> uuid.UUID:
    """Generate a uuidv7 (time-sorted UUID)."""
    return uuid.UUID(str(uuid7()))


def _enum_values(enum_cls: type[enum.Enum]) -> list[str]:
    return [member.value for member in enum_cls]


class ValidationStatus(str, enum.Enum):
    PENDING = "pending"
    VALID = "valid"
    INVALID = "invalid"
    NEEDS_REVIEW = "needs_review"


class OcrJobStatus(str, enum.Enum):
    PENDING = "pending"
    RUNNING = "running"
    PROCESSING = "processing"
    COMPLETED = "completed"
    FAILED = "failed"


# ---------------------------------------------------------------------------
# OcrProfile - defines which of the 14 fields are relevant for a given entity
# type and the label-extraction rules (regex patterns, order, etc.).
# ---------------------------------------------------------------------------
class OcrProfile(Base, SoftDeleteMixin):
    __tablename__ = "ocr_profiles"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=generate_uuid7
    )
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    entity_type: Mapped[str] = mapped_column(String(100), nullable=False, index=True)
    active_fields: Mapped[list[str]] = mapped_column(ARRAY(Text), nullable=False)
    field_patterns: Mapped[dict] = mapped_column(JSONB, nullable=False)
    # --- template shape (P5): enough to onboard a hospital without a deploy ---
    doc_type: Mapped[str | None] = mapped_column(String(100), nullable=True)
    issuer_signature: Mapped[list | None] = mapped_column(JSONB, nullable=True)
    anchors: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    table_header_tokens: Mapped[list | None] = mapped_column(JSONB, nullable=True)
    required_fields: Mapped[list[str] | None] = mapped_column(ARRAY(Text), nullable=True)
    arithmetic_rules: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    # Per-entity remote extraction template (see services/document_schema.py).
    remote_schema: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    # TODO: add ForeignKey("<tenant_services_table>.id") once the table name is known.
    tenant_service_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), nullable=True, index=True
    )
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
    )
    deleted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


# Defined after the class so the expression/columns exist.
Index(
    "uq_ocr_profiles_entity_name_active",
    OcrProfile.entity_type,
    _TENANT_SCOPE_EXPR,
    OcrProfile.name,
    unique=True,
    postgresql_where=text("deleted_at IS NULL"),
)


# ---------------------------------------------------------------------------
# OcrResult - stores the extracted data from one OCR run on one document.
# ---------------------------------------------------------------------------
class OcrResult(Base, SoftDeleteMixin):
    __tablename__ = "ocr_results"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=generate_uuid7
    )
    document_id: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    entity_type: Mapped[str] = mapped_column(String(100), nullable=False, index=True)
    # TODO: add ForeignKey("<tenant_services_table>.id") once the table name is known.
    tenant_service_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), nullable=True, index=True
    )
    source_file: Mapped[str] = mapped_column(String(500), nullable=False)
    # --- pipeline bookkeeping ---
    file_hash: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    file_path: Mapped[str | None] = mapped_column(String(500), nullable=True)
    doc_type: Mapped[str | None] = mapped_column(String(100), nullable=True)
    issuer_key: Mapped[str | None] = mapped_column(String(255), nullable=True, index=True)
    template_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    extraction_version: Mapped[str | None] = mapped_column(String(50), nullable=True)
    page_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    raw_ocr_data: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    extracted_data: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    field_confidence: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    # provenance / evidence / flags / review trail
    extraction_meta: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    flags: Mapped[list | None] = mapped_column(JSONB, nullable=True)
    reviewed_fields: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    review_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    # --- denormalised, indexable copies of the fields people search on ---
    issuer_name: Mapped[str | None] = mapped_column(String(500), nullable=True, index=True)
    issuer_pan: Mapped[str | None] = mapped_column(String(20), nullable=True, index=True)
    patient_name: Mapped[str | None] = mapped_column(String(500), nullable=True, index=True)
    patient_id: Mapped[str | None] = mapped_column(String(100), nullable=True, index=True)
    bill_no: Mapped[str | None] = mapped_column(String(100), nullable=True, index=True)
    bill_date_ad: Mapped[datetime | None] = mapped_column(Date(), nullable=True)
    bill_date_bs: Mapped[str | None] = mapped_column(String(10), nullable=True)
    total: Mapped[float | None] = mapped_column(Float, nullable=True, index=True)
    validation_status: Mapped[ValidationStatus] = mapped_column(
        Enum(
            ValidationStatus,
            name="ocr_validation_status",
            native_enum=False,
            length=50,
            create_constraint=True,
            values_callable=_enum_values,
        ),
        nullable=False,
        default=ValidationStatus.PENDING,
    )
    overall_confidence: Mapped[float | None] = mapped_column(Float, nullable=True)
    processed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
    )
    deleted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    __table_args__ = (
        CheckConstraint(
            "overall_confidence IS NULL OR (overall_confidence >= 0 AND overall_confidence <= 1)",
            name="ck_ocr_results_confidence_range",
        ),
    )


Index(
    "uq_ocr_results_entity_doc_active",
    OcrResult.entity_type,
    _TENANT_SCOPE_EXPR,
    OcrResult.document_id,
    unique=True,
    postgresql_where=text("deleted_at IS NULL"),
)


# ---------------------------------------------------------------------------
# OcrJob - tracks asynchronous OCR processing jobs.
# ---------------------------------------------------------------------------
class OcrJob(Base, SoftDeleteMixin):
    __tablename__ = "ocr_jobs"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=generate_uuid7
    )
    source_file: Mapped[str] = mapped_column(String(500), nullable=False)
    entity_type: Mapped[str] = mapped_column(String(100), nullable=False, index=True)
    # Groups the jobs created by one multi-file upload.
    batch_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), nullable=True, index=True
    )
    document_id: Mapped[str | None] = mapped_column(String(255), nullable=True, index=True)
    stage: Mapped[str | None] = mapped_column(String(50), nullable=True)
    # TODO: add ForeignKey("<tenant_services_table>.id") once the table name is known.
    tenant_service_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), nullable=True, index=True
    )
    status: Mapped[OcrJobStatus] = mapped_column(
        Enum(
            OcrJobStatus,
            name="ocr_job_status",
            native_enum=False,
            length=50,
            create_constraint=True,
            values_callable=_enum_values,
        ),
        nullable=False,
        default=OcrJobStatus.PENDING,
        index=True,
    )
    progress: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    result_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("ocr_results.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    started_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
    )
    completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    deleted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    __table_args__ = (
        CheckConstraint(
            "progress >= 0 AND progress <= 100", name="ck_ocr_jobs_progress_range"
        ),
    )