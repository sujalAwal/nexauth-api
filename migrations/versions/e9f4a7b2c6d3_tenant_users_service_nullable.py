"""align tenant_users.tenant_service_id nullability with the model

Revision ID: e9f4a7b2c6d3
Revises: d8e3f6a1c5b2
Create Date: 2026-09-11

The TenantUser model declares tenant_service_id as nullable (a user may
belong to a tenant without being attached to a specific service), but
migration 49663dc2ea7a created the column NOT NULL. A tenant root user is
created before any tenant service exists, so the column must accept NULL.
No data migration needed - the table carries no rows that depend on this.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'e9f4a7b2c6d3'
down_revision: Union[str, Sequence[str], None] = 'd8e3f6a1c5b2'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.alter_column(
        'tenant_users', 'tenant_service_id',
        existing_type=sa.UUID(),
        nullable=True,
    )


def downgrade() -> None:
    op.alter_column(
        'tenant_users', 'tenant_service_id',
        existing_type=sa.UUID(),
        nullable=False,
    )
