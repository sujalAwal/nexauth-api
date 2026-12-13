"""Role model - roles scoped to a tenant service with soft delete."""
import uuid
from typing import Optional

from sqlalchemy import Boolean, ForeignKey, Index, String, Text, func, literal_column, text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base
from app.utils.models.mixin.base_fields import BaseFieldsMixin
from app.utils.models.mixin.soft_delete import SoftDeleteMixin

# Sentinel used to collapse all rows with tenant_service_id = NULL into a single
# scope so slugs/names stay unique among them (PostgreSQL never compares NULLs).
NULL_SCOPE_UUID = "00000000-0000-0000-0000-000000000000"


class Role(Base, SoftDeleteMixin, BaseFieldsMixin):
    __tablename__ = "roles"

    __table_args__ = (
        Index(
            "uq_roles_active_name",
            func.coalesce(literal_column("tenant_service_id"), NULL_SCOPE_UUID),
            "name",
            unique=True,
            postgresql_where=text("deleted_at IS NULL"),
        ),
        Index(
            "uq_roles_active_slug",
            func.coalesce(literal_column("tenant_service_id"), NULL_SCOPE_UUID),
            "slug",
            unique=True,
            postgresql_where=text("deleted_at IS NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
    )
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    # Auto-generated from name by RoleService; unique per active scope
    # (tenant_service_id + deleted_at IS NULL) via uq_roles_active_slug.
    slug: Mapped[str] = mapped_column(String(255), nullable=False)
    description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, index=True
    )


class RoleHasModule(Base, SoftDeleteMixin, BaseFieldsMixin):
    """
    Junction between a role and a module (sidebar navigation).

    Assignments are REPLACED wholesale by the sync endpoint: rows no longer in
    the requested set are soft-deleted, requested rows that were previously
    soft-deleted are restored (deleted_at -> NULL), and brand-new rows created.
    """

    __tablename__ = "role_has_modules"

    __table_args__ = (
        Index(
            "uq_role_has_modules_active",
            "role_id",
            "module_id",
            unique=True,
            postgresql_where=text("deleted_at IS NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
    )
    role_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("roles.id"),
        nullable=False,
        index=True,
    )
    module_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("modules.id"),
        nullable=False,
        index=True,
    )