"""create modules table

Revision ID: a0b1c2d3e4f5
Revises: 9e8d7c6b5a4f
Create Date: 2026-08-17

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = 'a0b1c2d3e4f5'
down_revision: Union[str, Sequence[str], None] = '9e8d7c6b5a4f'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# Sentinel collapses all rows with tenant_service_id = NULL into a single scope
# (PostgreSQL never compares NULLs in unique indexes).
NULL_SCOPE_UUID = '00000000-0000-0000-0000-000000000000'


def upgrade() -> None:
    """Create the modules table."""
    op.create_table(
        'modules',
        sa.Column('id', sa.UUID(), nullable=False),
        sa.Column('name', sa.String(length=255), nullable=False),
        sa.Column('slug', sa.String(length=255), nullable=False),
        sa.Column('path', sa.String(length=255), nullable=True),
        sa.Column('api_path', sa.String(length=255), nullable=True),
        sa.Column('fav_icon', sa.String(length=255), nullable=True),
        sa.Column('config', postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column('is_active', sa.Boolean(), nullable=False),
        sa.Column('parent_id', sa.UUID(), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('created_by', sa.UUID(), nullable=True),
        sa.Column('updated_by', sa.UUID(), nullable=True),
        sa.Column('deleted_by', sa.UUID(), nullable=True),
        sa.Column('deleted_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('tenant_service_id', sa.UUID(), nullable=True),
        sa.ForeignKeyConstraint(['parent_id'], ['modules.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['tenant_service_id'], ['tenant_services.id']),
        sa.PrimaryKeyConstraint('id'),
    )

    op.create_index(op.f('ix_modules_deleted_at'), 'modules', ['deleted_at'], unique=False)
    op.create_index(op.f('ix_modules_is_active'), 'modules', ['is_active'], unique=False)
    op.create_index(op.f('ix_modules_parent_id'), 'modules', ['parent_id'], unique=False)
    op.create_index(
        op.f('ix_modules_tenant_service_id'), 'modules', ['tenant_service_id'], unique=False
    )

    # name/slug must be unique among ACTIVE rows within the same service scope.
    # Soft-deleted rows do not block reuse; different service scopes may repeat.
    op.create_index(
        'uq_modules_active_name',
        'modules',
        [sa.text(f"coalesce(tenant_service_id, '{NULL_SCOPE_UUID}')"), 'name'],
        unique=True,
        postgresql_where=sa.text('deleted_at IS NULL'),
    )
    op.create_index(
        'uq_modules_active_slug',
        'modules',
        [sa.text(f"coalesce(tenant_service_id, '{NULL_SCOPE_UUID}')"), 'slug'],
        unique=True,
        postgresql_where=sa.text('deleted_at IS NULL'),
    )


def downgrade() -> None:
    """Drop the modules table."""
    op.drop_index('uq_modules_active_slug', table_name='modules')
    op.drop_index('uq_modules_active_name', table_name='modules')
    op.drop_index(op.f('ix_modules_tenant_service_id'), table_name='modules')
    op.drop_index(op.f('ix_modules_parent_id'), table_name='modules')
    op.drop_index(op.f('ix_modules_is_active'), table_name='modules')
    op.drop_index(op.f('ix_modules_deleted_at'), table_name='modules')
    op.drop_table('modules')