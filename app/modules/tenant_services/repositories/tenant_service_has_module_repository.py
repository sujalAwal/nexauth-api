"""TenantServiceHasModule Repository - data access for service<->module assignments."""
from datetime import datetime, timezone
from typing import Sequence
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.tenant_services.models.tenant_service import TenantServiceHasModule


class TenantServiceHasModuleRepository:
    def __init__(self, db: AsyncSession):
        self.db = db

    async def get_active_by_service(self, service_id: UUID) -> list[TenantServiceHasModule]:
        """All currently-active module assignments for a tenant service."""
        result = await self.db.execute(
            select(TenantServiceHasModule).where(
                TenantServiceHasModule.tenant_service_id == service_id
            )
        )
        return list(result.scalars().all())

    async def get_soft_deleted(
        self, service_id: UUID, module_id: UUID
    ) -> TenantServiceHasModule | None:
        """Fetch a previously soft-deleted assignment (bypasses the global filter)."""
        result = await self.db.execute(
            select(TenantServiceHasModule)
            .where(TenantServiceHasModule.tenant_service_id == service_id)
            .where(TenantServiceHasModule.module_id == module_id)
            .where(TenantServiceHasModule.deleted_at.isnot(None)),
            execution_options={"include_deleted": True},
        )
        return result.scalar_one_or_none()

    async def create(
        self, service_id: UUID, module_id: UUID, created_by: UUID | None = None
    ) -> TenantServiceHasModule:
        assignment = TenantServiceHasModule(
            tenant_service_id=service_id,
            module_id=module_id,
            created_by=created_by,
            updated_by=created_by,
        )
        self.db.add(assignment)
        await self.db.commit()
        await self.db.refresh(assignment)
        return assignment

    async def restore(self, assignment_id: UUID, updated_by: UUID | None = None) -> TenantServiceHasModule | None:
        """Re-activate a soft-deleted assignment (clears deleted_at/deleted_by)."""
        result = await self.db.execute(
            select(TenantServiceHasModule).where(TenantServiceHasModule.id == assignment_id),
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

    async def soft_delete_by_service_modules(
        self,
        service_id: UUID,
        module_ids: Sequence[UUID],
        deleted_by: UUID | None = None,
    ) -> int:
        """Bulk soft-delete active assignments for a service that are in module_ids."""
        now = datetime.now(timezone.utc)
        result = await self.db.execute(
            update(TenantServiceHasModule)
            .where(TenantServiceHasModule.tenant_service_id == service_id)
            .where(TenantServiceHasModule.module_id.in_(module_ids))
            .where(TenantServiceHasModule.deleted_at.is_(None))
            .values(deleted_at=now, deleted_by=deleted_by)
        )
        await self.db.commit()
        return result.rowcount or 0