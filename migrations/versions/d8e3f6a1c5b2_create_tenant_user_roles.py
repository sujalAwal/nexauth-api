"""create tenant_user_roles junction table + seed prominent root role

Revision ID: d8e3f6a1c5b2
Revises: c7d2e5a9b4f1
Create Date: 2026-09-11

tenant_user_roles assigns roles to tenant users (tenant_user_id <-> role_id)
with a partial unique index so each pair exists only once among active rows.

Also seeds the global prominent role (name 'Root', slug 'root',
tenant_service_id IS NULL) that PROMINENT_TENANT_ROLE points at by default.
Tenant creation FAILS if the configured prominent role is missing, so this
seed keeps fresh databases working out of the box.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'd8e3f6a1c5b2'
down_revision: Union[str, Sequence[str], None] = 'c7d2e5a9b4f1'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'tenant_user_roles',
        sa.Column('id', sa.UUID(), nullable=False),
        sa.Column('tenant_user_id', sa.UUID(), nullable=False),
        sa.Column('role_id', sa.UUID(), nullable=False),
        sa.Column('tenant_service_id', sa.UUID(), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('created_by', sa.UUID(), nullable=True),
        sa.Column('updated_by', sa.UUID(), nullable=True),
        sa.Column('deleted_by', sa.UUID(), nullable=True),
        sa.Column('deleted_at', sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(['tenant_user_id'], ['tenant_users.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['role_id'], ['roles.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['tenant_service_id'], ['tenant_services.id']),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index(op.f('ix_tenant_user_roles_deleted_at'), 'tenant_user_roles', ['deleted_at'], unique=False)
    op.create_index(op.f('ix_tenant_user_roles_tenant_user_id'), 'tenant_user_roles', ['tenant_user_id'], unique=False)
    op.create_index(op.f('ix_tenant_user_roles_role_id'), 'tenant_user_roles', ['role_id'], unique=False)
    op.create_index(
        op.f('ix_tenant_user_roles_tenant_service_id'),
        'tenant_user_roles', ['tenant_service_id'], unique=False,
    )
    op.create_index(
        'uq_tenant_user_roles_active',
        'tenant_user_roles',
        ['tenant_user_id', 'role_id'],
        unique=True,
        postgresql_where=sa.text('deleted_at IS NULL'),
    )

    # Seed the default prominent global role (idempotent - skips if present).
    op.execute(
        sa.text(
            "INSERT INTO roles (id, name, slug, is_active, created_at, updated_at) "
            "SELECT gen_random_uuid(), 'Root', 'root', TRUE, now(), now() "
            "WHERE NOT EXISTS ("
            "  SELECT 1 FROM roles "
            "  WHERE slug = 'root' "
            "  AND tenant_service_id IS NULL "
            "  AND deleted_at IS NULL"
            ")"
        )
    )


def downgrade() -> None:
    op.execute(
        sa.text(
            "DELETE FROM roles "
            "WHERE slug = 'root' AND name = 'Root' "
            "AND tenant_service_id IS NULL"
        )
    )
    op.drop_index('uq_tenant_user_roles_active', table_name='tenant_user_roles')
    op.drop_index(op.f('ix_tenant_user_roles_tenant_service_id'), table_name='tenant_user_roles')
    op.drop_index(op.f('ix_tenant_user_roles_role_id'), table_name='tenant_user_roles')
    op.drop_index(op.f('ix_tenant_user_roles_tenant_user_id'), table_name='tenant_user_roles')
    op.drop_index(op.f('ix_tenant_user_roles_deleted_at'), table_name='tenant_user_roles')
    op.drop_table('tenant_user_roles')
