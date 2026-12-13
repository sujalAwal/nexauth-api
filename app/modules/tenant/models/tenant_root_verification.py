"""Tenant root email-verification model.

Holds one OTP challenge per root-email verification session. The raw OTP is
NEVER stored — only its SHA-256 hash (peppered with the app SECRET_KEY).

Security model: trust at tenant creation comes from the signed JWT issued by
`verify_code` (verifiable with SECRET_KEY alone), NOT from the `status` flag
here. This row is only a single-use replay guard: flipping `status` to
`verified` through any other path cannot mint a valid token.
"""
import enum
import uuid
from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import DateTime, Enum, Index, SmallInteger, Text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base
from app.utils.models.mixin.soft_delete import SoftDeleteMixin


class TenantRootVerificationStatus(str, enum.Enum):
    PENDING = "pending"
    VERIFIED = "verified"
    USED = "used"
    EXPIRED = "expired"


class TenantRootVerification(Base, SoftDeleteMixin):
    __tablename__ = "tenant_root_verifications"

    __table_args__ = (
        Index(
            "idx_verif_email_status",
            "email",
            "status",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
    )
    # Generated when the verification modal opens; bound into the signed token.
    session_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        nullable=False,
        unique=True,
        default=uuid.uuid4,
    )
    email: Mapped[str] = mapped_column(Text, nullable=False)
    # SHA-256 hex digest of f"{code}:{SECRET_KEY}" — never the raw code.
    code_hash: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[TenantRootVerificationStatus] = mapped_column(
        Enum(
            TenantRootVerificationStatus,
            name="tenant_root_verification_status",
            create_type=False,
            # Persist the lowercase *values* ('pending', ...) to match the DB
            # enum labels. Without this SQLAlchemy sends member NAMES
            # ('PENDING', ...) which PostgreSQL rejects.
            values_callable=lambda e: [m.value for m in e],
        ),
        nullable=False,
        default=TenantRootVerificationStatus.PENDING,
    )
    attempt_count: Mapped[int] = mapped_column(
        SmallInteger, nullable=False, default=0
    )
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    verified_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )
