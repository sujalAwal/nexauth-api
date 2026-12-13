"""chitchat patterns table

Revision ID: 20260903_chitchat_patterns
Revises: f2a1b3c4d5e6
Create Date: 2026-09-03 12:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy import String, Boolean, DateTime
from sqlalchemy.dialects.postgresql import UUID

# revision identifiers, used by Alembic.
revision: str = 'chitchat_patterns'
down_revision: Union[str, Sequence[str], None] = '49663dc2ea7a'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'chitchat_patterns',
        sa.Column('id', UUID(as_uuid=True), nullable=False),
        sa.Column('pattern_type', String(50), nullable=False),
        sa.Column('pattern_text', String(500), nullable=False),
        sa.Column('is_regex', Boolean, nullable=False, server_default=sa.false()),
        sa.Column('is_active', Boolean, nullable=False, server_default=sa.true()),
        sa.Column('created_at', DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column('updated_at', DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column('deleted_at', DateTime(timezone=True), nullable=True, index=True),
        sa.PrimaryKeyConstraint('id'),
    )


def downgrade() -> None:
    op.drop_index(op.f('ix_chitchat_patterns_deleted_at'), table_name='chitchat_patterns')
    op.drop_table('chitchat_patterns')