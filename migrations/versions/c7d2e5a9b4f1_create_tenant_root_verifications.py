"""create tenant_root_verifications table for root email OTP challenges

Revision ID: c7d2e5a9b4f1
Revises: chitchat_patterns
Create Date: 2026-09-11

Stores one OTP challenge per verification session. Only the SHA-256 hash of
the code is stored - never the raw code. Trust at tenant creation comes from
the signed JWT, not from the status flag; the row is a single-use replay guard.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'c7d2e5a9b4f1'
down_revision: Union[str, Sequence[str], None] = 'chitchat_patterns'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

status_enum = sa.Enum(
    'pending', 'verified', 'used', 'expired',
    name='tenant_root_verification_status',
)


def upgrade() -> None:
    # NOTE: no explicit status_enum.create() here — op.create_table() emits
    # CREATE TYPE automatically for the Enum column. Creating it explicitly
    # as well issues the statement twice and fails with DuplicateObjectError.
    op.create_table(
        'tenant_root_verifications',
        sa.Column('id', sa.UUID(), nullable=False),
        sa.Column('session_id', sa.UUID(), nullable=False),
        sa.Column('email', sa.Text(), nullable=False),
        sa.Column('code_hash', sa.Text(), nullable=False),
        sa.Column('status', status_enum, nullable=False, server_default='pending'),
        sa.Column('attempt_count', sa.SmallInteger(), nullable=False, server_default='0'),
        sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('verified_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text('now()')),
        sa.Column('deleted_at', sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('session_id'),
    )
    op.create_index(
        'idx_verif_email_status',
        'tenant_root_verifications', ['email', 'status'], unique=False,
    )


def downgrade() -> None:
    op.drop_index('idx_verif_email_status', table_name='tenant_root_verifications')
    op.drop_table('tenant_root_verifications')
    status_enum.drop(op.get_bind(), checkfirst=True)
