"""RoleHasModule Repository - data access for role<->module assignments."""
from datetime import datetime, timezone
from typing import Sequence
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.roles.models.role import RoleHasModule


class RoleHasModuleRepository:
    def __init__(self, db: AsyncSession):
        self.db = db

    async def get_active_by_role(self, role_id: UUID) -> list[RoleHasModule]:
        """All currently-active module assignments for a role."""
        result = await self.db.execute(
            select(RoleHasModule).where(RoleHasModule.role_id == role_id)
        )
        return list(result.scalars().all())

    async def get_soft_deleted(
        self, role_id: UUID, module_id: UUID
    ) -> RoleHasModule | None:
        """Fetch a previously soft-deleted assignment (bypasses the global filter)."""
        result = await self.db.execute(
            select(RoleHasModule)
            .where(RoleHasModule.role_id == role_id)
            .where(RoleHasModule.module_id == module_id)
            .where(RoleHasModule.deleted_at.isnot(None)),
            execution_options={"include_deleted": True},
        )
        return result.scalar_one_or_none()

    async def create(
        self, role_id: UUID, module_id: UUID, created_by: UUID | None = None
    ) -> RoleHasModule:
        assignment = RoleHasModule(
            role_id=role_id,
            module_id=module_id,
            created_by=created_by,
            updated_by=created_by,
        )
        self.db.add(assignment)
        await self.db.commit()
        await self.db.refresh(assignment)
        return assignment

    async def restore(self, assignment_id: UUID, updated_by: UUID | None = None) -> RoleHasModule | None:
        """Re-activate a soft-deleted assignment (clears deleted_at/deleted_by)."""
        result = await self.db.execute(
            select(RoleHasModule).where(RoleHasModule.id == assignment_id),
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

    async def soft_delete_by_role_modules(
        self,
        role_id: UUID,
        module_ids: Sequence[UUID],
        deleted_by: UUID | None = None,
    ) -> int:
        """Bulk soft-delete active assignments for a role that are in module_ids."""
        now = datetime.now(timezone.utc)
        result = await self.db.execute(
            update(RoleHasModule)
            .where(RoleHasModule.role_id == role_id)
            .where(RoleHasModule.module_id.in_(module_ids))
            .where(RoleHasModule.deleted_at.is_(None))
            .values(deleted_at=now, deleted_by=deleted_by)
        )
        await self.db.commit()
        return result.rowcount or 0