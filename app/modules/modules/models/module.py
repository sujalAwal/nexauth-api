"""Module model - sidebar navigation modules scoped to a tenant service."""
import uuid
from typing import Optional

from sqlalchemy import Boolean, ForeignKey, Index, String, func, literal_column, text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base
from app.utils.models.mixin.base_fields import BaseFieldsMixin
from app.utils.models.mixin.soft_delete import SoftDeleteMixin

# Sentinel used to collapse all rows with tenant_service_id = NULL into a single
# scope so slugs/names stay unique among them (PostgreSQL never compares NULLs).
NULL_SCOPE_UUID = "00000000-0000-0000-0000-000000000000"


class Module(Base, SoftDeleteMixin, BaseFieldsMixin):
    __tablename__ = "modules"

    __table_args__ = (
        Index(
            "uq_modules_active_name",
            func.coalesce(literal_column("tenant_service_id"), NULL_SCOPE_UUID),
            "name",
            unique=True,
            postgresql_where=text("deleted_at IS NULL"),
        ),
        Index(
            "uq_modules_active_slug",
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
    # Auto-generated from name by ModuleService; unique per active scope
    # (tenant_service_id + deleted_at IS NULL) via uq_modules_active_slug.
    slug: Mapped[str] = mapped_column(String(255), nullable=False)
    path: Mapped[Optional[str]] = mapped_column(
        String(255), nullable=True, comment="Frontend route path for the sidebar"
    )
    api_path: Mapped[Optional[str]] = mapped_column(
        String(255), nullable=True, comment="API base path consumed by this module"
    )
    fav_icon: Mapped[Optional[str]] = mapped_column(
        String(255), nullable=True, comment="Icon identifier for the sidebar"
    )
    config: Mapped[Optional[dict]] = mapped_column(
        JSONB, nullable=True, default=dict, comment="Arbitrary frontend configuration"
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, index=True
    )
    # Self-reference: parent for nested sidebar items. Soft-deleting a parent
    # leaves children untouched (cascade applies to hard deletes only).
    parent_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("modules.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )