"""ocr pipeline columns: artifacts, provenance, review, batch tracking

Revision ID: b7c41d9e2f10
Revises: a3ce35ec7b0f
Create Date: 2026-12-16 10:00:00.000000

Adds what the real pipeline needs on top of the initial OCR tables:

* ocr_results: file hash/path (idempotency + reprocess), pipeline metadata,
  validation flags, human review trail, and denormalised searchable columns
  for the fields people actually query (issuer, patient, bill no, total, date).
* ocr_jobs: batch grouping, document link, and a coarse pipeline stage.
* ocr_profiles: template shape (doc_type, anchors, required fields, version).
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "b7c41d9e2f10"
down_revision: Union[str, Sequence[str], None] = "a3ce35ec7b0f"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    # ---------------- ocr_results ----------------
    op.add_column("ocr_results", sa.Column("file_hash", sa.String(length=64), nullable=True))
    op.add_column("ocr_results", sa.Column("file_path", sa.String(length=500), nullable=True))
    op.add_column("ocr_results", sa.Column("doc_type", sa.String(length=100), nullable=True))
    op.add_column("ocr_results", sa.Column("issuer_key", sa.String(length=255), nullable=True))
    op.add_column("ocr_results", sa.Column("template_id", sa.UUID(), nullable=True))
    op.add_column("ocr_results", sa.Column("extraction_version", sa.String(length=50), nullable=True))
    op.add_column("ocr_results", sa.Column("page_count", sa.Integer(), nullable=True))
    op.add_column("ocr_results", sa.Column("extraction_meta", postgresql.JSONB(astext_type=sa.Text()), nullable=True))
    op.add_column("ocr_results", sa.Column("flags", postgresql.JSONB(astext_type=sa.Text()), nullable=True))
    op.add_column("ocr_results", sa.Column("reviewed_fields", postgresql.JSONB(astext_type=sa.Text()), nullable=True))
    op.add_column("ocr_results", sa.Column("review_note", sa.Text(), nullable=True))
    op.add_column("ocr_results", sa.Column("issuer_name", sa.String(length=500), nullable=True))
    op.add_column("ocr_results", sa.Column("issuer_pan", sa.String(length=20), nullable=True))
    op.add_column("ocr_results", sa.Column("patient_name", sa.String(length=500), nullable=True))
    op.add_column("ocr_results", sa.Column("patient_id", sa.String(length=100), nullable=True))
    op.add_column("ocr_results", sa.Column("bill_no", sa.String(length=100), nullable=True))
    op.add_column("ocr_results", sa.Column("bill_date_ad", sa.Date(), nullable=True))
    op.add_column("ocr_results", sa.Column("bill_date_bs", sa.String(length=10), nullable=True))
    op.add_column("ocr_results", sa.Column("total", sa.Float(), nullable=True))

    op.create_index("ix_ocr_results_file_hash", "ocr_results", ["file_hash"], unique=False)
    op.create_index("ix_ocr_results_issuer_key", "ocr_results", ["issuer_key"], unique=False)
    op.create_index("ix_ocr_results_issuer_name", "ocr_results", ["issuer_name"], unique=False)
    op.create_index("ix_ocr_results_issuer_pan", "ocr_results", ["issuer_pan"], unique=False)
    op.create_index("ix_ocr_results_patient_name", "ocr_results", ["patient_name"], unique=False)
    op.create_index("ix_ocr_results_patient_id", "ocr_results", ["patient_id"], unique=False)
    op.create_index("ix_ocr_results_bill_no", "ocr_results", ["bill_no"], unique=False)
    op.create_index("ix_ocr_results_total", "ocr_results", ["total"], unique=False)

    # ---------------- ocr_jobs ----------------
    op.add_column("ocr_jobs", sa.Column("batch_id", sa.UUID(), nullable=True))
    op.add_column("ocr_jobs", sa.Column("document_id", sa.String(length=255), nullable=True))
    op.add_column("ocr_jobs", sa.Column("stage", sa.String(length=50), nullable=True))
    op.create_index("ix_ocr_jobs_batch_id", "ocr_jobs", ["batch_id"], unique=False)
    op.create_index("ix_ocr_jobs_document_id", "ocr_jobs", ["document_id"], unique=False)

    # ---------------- ocr_profiles ----------------
    op.add_column("ocr_profiles", sa.Column("doc_type", sa.String(length=100), nullable=True))
    op.add_column("ocr_profiles", sa.Column("issuer_signature", postgresql.JSONB(astext_type=sa.Text()), nullable=True))
    op.add_column("ocr_profiles", sa.Column("anchors", postgresql.JSONB(astext_type=sa.Text()), nullable=True))
    op.add_column("ocr_profiles", sa.Column("table_header_tokens", postgresql.JSONB(astext_type=sa.Text()), nullable=True))
    op.add_column("ocr_profiles", sa.Column("required_fields", postgresql.ARRAY(sa.Text()), nullable=True))
    op.add_column("ocr_profiles", sa.Column("arithmetic_rules", postgresql.JSONB(astext_type=sa.Text()), nullable=True))
    op.add_column(
        "ocr_profiles",
        sa.Column("version", sa.Integer(), nullable=False, server_default=sa.text("1")),
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column("ocr_profiles", "version")
    op.drop_column("ocr_profiles", "arithmetic_rules")
    op.drop_column("ocr_profiles", "required_fields")
    op.drop_column("ocr_profiles", "table_header_tokens")
    op.drop_column("ocr_profiles", "anchors")
    op.drop_column("ocr_profiles", "issuer_signature")
    op.drop_column("ocr_profiles", "doc_type")

    op.drop_index("ix_ocr_jobs_document_id", table_name="ocr_jobs")
    op.drop_index("ix_ocr_jobs_batch_id", table_name="ocr_jobs")
    op.drop_column("ocr_jobs", "stage")
    op.drop_column("ocr_jobs", "document_id")
    op.drop_column("ocr_jobs", "batch_id")

    for index in (
        "ix_ocr_results_total",
        "ix_ocr_results_bill_no",
        "ix_ocr_results_patient_id",
        "ix_ocr_results_patient_name",
        "ix_ocr_results_issuer_pan",
        "ix_ocr_results_issuer_name",
        "ix_ocr_results_issuer_key",
        "ix_ocr_results_file_hash",
    ):
        op.drop_index(index, table_name="ocr_results")

    for column in (
        "total", "bill_date_bs", "bill_date_ad", "bill_no", "patient_id",
        "patient_name", "issuer_pan", "issuer_name", "review_note",
        "reviewed_fields", "flags", "extraction_meta", "page_count",
        "extraction_version", "template_id", "issuer_key", "doc_type",
        "file_path", "file_hash",
    ):
        op.drop_column("ocr_results", column)
