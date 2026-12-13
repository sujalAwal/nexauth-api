"""create roles table

Revision ID: 9e8d7c6b5a4f
Revises: 76d4fe3f648a
Create Date: 2026-08-17

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision: str = '9e8d7c6b5a4f'
down_revision: Union[str, Sequence[str], None] = '76d4fe3f648a'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# Sentinel collapses all rows with tenant_service_id = NULL into a single scope
# (PostgreSQL never compares NULLs in unique indexes).
NULL_SCOPE_UUID = '00000000-0000-0000-0000-000000000000'


def upgrade() -> None:
    """Create the roles table."""
    op.create_table(
        'roles',
        sa.Column('id', sa.UUID(), nullable=False),
        sa.Column('name', sa.String(length=255), nullable=False),
        sa.Column('slug', sa.String(length=255), nullable=False),
        sa.Column('description', sa.Text(), nullable=True),
        sa.Column('is_active', sa.Boolean(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('created_by', sa.UUID(), nullable=True),
        sa.Column('updated_by', sa.UUID(), nullable=True),
        sa.Column('deleted_by', sa.UUID(), nullable=True),
        sa.Column('deleted_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('tenant_service_id', sa.UUID(), nullable=True),
        sa.ForeignKeyConstraint(['tenant_service_id'], ['tenant_services.id']),
        sa.PrimaryKeyConstraint('id'),
    )

    op.create_index(op.f('ix_roles_deleted_at'), 'roles', ['deleted_at'], unique=False)
    op.create_index(op.f('ix_roles_is_active'), 'roles', ['is_active'], unique=False)
    op.create_index(
        op.f('ix_roles_tenant_service_id'), 'roles', ['tenant_service_id'], unique=False
    )

    # name/slug must be unique among ACTIVE rows within the same service scope.
    # Soft-deleted rows do not block reuse; different service scopes may repeat.
    op.create_index(
        'uq_roles_active_name',
        'roles',
        [sa.text(f"coalesce(tenant_service_id, '{NULL_SCOPE_UUID}')"), 'name'],
        unique=True,
        postgresql_where=sa.text('deleted_at IS NULL'),
    )
    op.create_index(
        'uq_roles_active_slug',
        'roles',
        [sa.text(f"coalesce(tenant_service_id, '{NULL_SCOPE_UUID}')"), 'slug'],
        unique=True,
        postgresql_where=sa.text('deleted_at IS NULL'),
    )


def downgrade() -> None:
    """Drop the roles table."""
    op.drop_index('uq_roles_active_slug', table_name='roles')
    op.drop_index('uq_roles_active_name', table_name='roles')
    op.drop_index(op.f('ix_roles_tenant_service_id'), table_name='roles')
    op.drop_index(op.f('ix_roles_is_active'), table_name='roles')
    op.drop_index(op.f('ix_roles_deleted_at'), table_name='roles')
    op.drop_table('roles')