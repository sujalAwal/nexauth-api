"""TenantUserRole Repository - data access for tenant-user <-> role assignments."""
from datetime import datetime, timezone
from typing import Sequence
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.tenant.models.tenant_user_role import TenantUserRole


class TenantUserRoleRepository:
    def __init__(self, db: AsyncSession):
        self.db = db

    async def get_active_by_user(
        self, tenant_user_id: UUID
    ) -> list[TenantUserRole]:
        """All currently-active role assignments for a tenant user."""
        result = await self.db.execute(
            select(TenantUserRole).where(
                TenantUserRole.tenant_user_id == tenant_user_id
            )
        )
        return list(result.scalars().all())

    async def get_soft_deleted(
        self, tenant_user_id: UUID, role_id: UUID
    ) -> TenantUserRole | None:
        """Fetch a previously soft-deleted assignment (bypasses global filter)."""
        result = await self.db.execute(
            select(TenantUserRole)
            .where(TenantUserRole.tenant_user_id == tenant_user_id)
            .where(TenantUserRole.role_id == role_id)
            .where(TenantUserRole.deleted_at.isnot(None)),
            execution_options={"include_deleted": True},
        )
        return result.scalar_one_or_none()

    def add(self, assignment: TenantUserRole) -> None:
        """Stage an INSERT; caller owns flush/commit (lets services batch)."""
        self.db.add(assignment)

    async def restore(
        self, assignment_id: UUID, updated_by: UUID | None = None
    ) -> TenantUserRole | None:
        """Re-activate a soft-deleted assignment (clears deleted_at/deleted_by)."""
        result = await self.db.execute(
            select(TenantUserRole).where(TenantUserRole.id == assignment_id),
            execution_options={"include_deleted": True},
        )
        assignment = result.scalar_one_or_none()
        if not assignment:
            return None
        assignment.deleted_at = None
        assignment.deleted_by = None
        assignment.updated_by = updated_by
        self.db.add(assignment)
        await self.db.commit()
        await self.db.refresh(assignment)
        return assignment

    async def soft_delete_by_user_roles(
        self,
        tenant_user_id: UUID,
        role_ids: Sequence[UUID],
        deleted_by: UUID | None = None,
    ) -> int:
        """Bulk soft-delete active assignments for a user that are in role_ids."""
        now = datetime.now(timezone.utc)
        result = await self.db.execute(
            update(TenantUserRole)
            .where(TenantUserRole.tenant_user_id == tenant_user_id)
            .where(TenantUserRole.role_id.in_(role_ids))
            .where(TenantUserRole.deleted_at.is_(None))
            .values(deleted_at=now, deleted_by=deleted_by)
        )
        await self.db.commit()
        return result.rowcount or 0
