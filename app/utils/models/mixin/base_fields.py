"""Base fields mixin - standard columns shared by every model."""
import uuid
from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import DateTime, ForeignKey
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column


class BaseFieldsMixin:
    """
    Standard base columns every model must carry.

    Columns:
        created_at / updated_at : timezone-aware timestamps, auto-managed by the ORM
        created_by / updated_by / deleted_by : UUID of the acting user (no FK —
            user ids may live in several user tables), nullable
        tenant_service_id : FK to tenant_services.id, nullable — scopes rows to a
            tenant service. When null the row belongs to a shared "null scope".

    Usage:
        class Foo(Base, SoftDeleteMixin, BaseFieldsMixin):
            __tablename__ = "foos"
            ...
    """

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
    )
    created_by: Mapped[Optional[uuid.UUID]] = mapped_column(UUID(as_uuid=True), nullable=True)
    updated_by: Mapped[Optional[uuid.UUID]] = mapped_column(UUID(as_uuid=True), nullable=True)
    deleted_by: Mapped[Optional[uuid.UUID]] = mapped_column(UUID(as_uuid=True), nullable=True)
    tenant_service_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("tenant_services.id"),
        nullable=True,
        index=True,
    )