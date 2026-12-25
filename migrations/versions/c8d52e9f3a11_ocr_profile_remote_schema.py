"""ocr_profiles.remote_schema

Revision ID: c8d52e9f3a11
Revises: b7c41d9e2f10
Create Date: 2026-12-25 10:00:00.000000

Adds the per-entity remote extraction template sent to the Qwen3-VL service.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "c8d52e9f3a11"
down_revision: Union[str, Sequence[str], None] = "b7c41d9e2f10"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "ocr_profiles",
        sa.Column("remote_schema", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("ocr_profiles", "remote_schema")
