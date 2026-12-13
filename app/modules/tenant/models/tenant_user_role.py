"""TenantUserRole model - assigns roles to tenant users (junction).

Follows the same conventions as RoleHasModule: partial unique index on the
pair among active rows so an assignment can exist only once while active and
can be re-used (restored) after soft delete.
"""
import uuid

from sqlalchemy import ForeignKey, Index, text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base
from app.utils.models.mixin.base_fields import BaseFieldsMixin
from app.utils.models.mixin.soft_delete import SoftDeleteMixin


class TenantUserRole(Base, SoftDeleteMixin, BaseFieldsMixin):
    __tablename__ = "tenant_user_roles"

    __table_args__ = (
        Index(
            "uq_tenant_user_roles_active",
            "tenant_user_id",
            "role_id",
            unique=True,
            postgresql_where=text("deleted_at IS NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
    )
    tenant_user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("tenant_users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    role_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("roles.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )

    tenant_user = relationship("TenantUser")
    role = relationship("Role")
