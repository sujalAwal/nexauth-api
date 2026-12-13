"""TenantRootVerification Repository - data access for OTP challenges."""
from datetime import datetime, timezone
from uuid import UUID

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.tenant.models.tenant_root_verification import (
    TenantRootVerification,
    TenantRootVerificationStatus,
)


class TenantRootVerificationRepository:
    def __init__(self, db: AsyncSession):
        self.db = db

    async def get_by_session_id(
        self, session_id: UUID
    ) -> TenantRootVerification | None:
        result = await self.db.execute(
            select(TenantRootVerification).where(
                TenantRootVerification.session_id == session_id
            )
        )
        return result.scalar_one_or_none()

    async def expire_pending_for_email(self, email: str) -> int:
        """Invalidate older pending challenges for an email (single live code)."""
        now = datetime.now(timezone.utc)
        result = await self.db.execute(
            update(TenantRootVerification)
            .where(func.lower(TenantRootVerification.email) == email.lower())
            .where(
                TenantRootVerification.status
                == TenantRootVerificationStatus.PENDING
            )
            .values(status=TenantRootVerificationStatus.EXPIRED)
        )
        return result.rowcount or 0

    def add(self, verification: TenantRootVerification) -> None:
        """Stage an INSERT; caller owns flush/commit (lets services batch)."""
        self.db.add(verification)

    async def flush(self) -> None:
        await self.db.flush()
