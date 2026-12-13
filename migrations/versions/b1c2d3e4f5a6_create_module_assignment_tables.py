"""create role_has_modules and tenant_service_has_modules junction tables

Revision ID: b1c2d3e4f5a6
Revises: a0b1c2d3e4f5
Create Date: 2026-08-17

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision: str = 'b1c2d3e4f5a6'
down_revision: Union[str, Sequence[str], None] = 'a0b1c2d3e4f5'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Create both junction tables."""
    op.create_table(
        'role_has_modules',
        sa.Column('id', sa.UUID(), nullable=False),
        sa.Column('role_id', sa.UUID(), nullable=False),
        sa.Column('module_id', sa.UUID(), nullable=False),
        sa.Column('tenant_service_id', sa.UUID(), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('created_by', sa.UUID(), nullable=True),
        sa.Column('updated_by', sa.UUID(), nullable=True),
        sa.Column('deleted_by', sa.UUID(), nullable=True),
        sa.Column('deleted_at', sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(['module_id'], ['modules.id']),
        sa.ForeignKeyConstraint(['role_id'], ['roles.id']),
        sa.ForeignKeyConstraint(['tenant_service_id'], ['tenant_services.id']),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index(op.f('ix_role_has_modules_deleted_at'), 'role_has_modules', ['deleted_at'], unique=False)
    op.create_index(op.f('ix_role_has_modules_module_id'), 'role_has_modules', ['module_id'], unique=False)
    op.create_index(op.f('ix_role_has_modules_role_id'), 'role_has_modules', ['role_id'], unique=False)
    op.create_index(
        op.f('ix_role_has_modules_tenant_service_id'),
        'role_has_modules', ['tenant_service_id'], unique=False,
    )
    op.create_index(
        'uq_role_has_modules_active',
        'role_has_modules',
        ['role_id', 'module_id'],
        unique=True,
        postgresql_where=sa.text('deleted_at IS NULL'),
    )

    op.create_table(
        'tenant_service_has_modules',
        sa.Column('id', sa.UUID(), nullable=False),
        sa.Column('tenant_service_id', sa.UUID(), nullable=False),
        sa.Column('module_id', sa.UUID(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('created_by', sa.UUID(), nullable=True),
        sa.Column('updated_by', sa.UUID(), nullable=True),
        sa.Column('deleted_by', sa.UUID(), nullable=True),
        sa.Column('deleted_at', sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(['module_id'], ['modules.id']),
        sa.ForeignKeyConstraint(['tenant_service_id'], ['tenant_services.id']),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index(
        op.f('ix_tenant_service_has_modules_deleted_at'),
        'tenant_service_has_modules', ['deleted_at'], unique=False,
    )
    op.create_index(
        op.f('ix_tenant_service_has_modules_module_id'),
        'tenant_service_has_modules', ['module_id'], unique=False,
    )
    op.create_index(
        op.f('ix_tenant_service_has_modules_tenant_service_id'),
        'tenant_service_has_modules', ['tenant_service_id'], unique=False,
    )
    op.create_index(
        'uq_tenant_service_has_modules_active',
        'tenant_service_has_modules',
        ['tenant_service_id', 'module_id'],
        unique=True,
        postgresql_where=sa.text('deleted_at IS NULL'),
    )


def downgrade() -> None:
    """Drop both junction tables."""
    op.drop_index('uq_tenant_service_has_modules_active', table_name='tenant_service_has_modules')
    op.drop_index(
        op.f('ix_tenant_service_has_modules_tenant_service_id'),
        table_name='tenant_service_has_modules',
    )
    op.drop_index(
        op.f('ix_tenant_service_has_modules_module_id'),
        table_name='tenant_service_has_modules',
    )
    op.drop_index(
        op.f('ix_tenant_service_has_modules_deleted_at'),
        table_name='tenant_service_has_modules',
    )
    op.drop_table('tenant_service_has_modules')

    op.drop_index('uq_role_has_modules_active', table_name='role_has_modules')
    op.drop_index(op.f('ix_role_has_modules_tenant_service_id'), table_name='role_has_modules')
    op.drop_index(op.f('ix_role_has_modules_role_id'), table_name='role_has_modules')
    op.drop_index(op.f('ix_role_has_modules_module_id'), table_name='role_has_modules')
    op.drop_index(op.f('ix_role_has_modules_deleted_at'), table_name='role_has_modules')
    op.drop_table('role_has_modules')