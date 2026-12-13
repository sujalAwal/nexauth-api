"""Module Repository - data access layer for module operations"""
from datetime import datetime, timezone
from typing import Optional, Sequence
from uuid import UUID

from sqlalchemy import cast, func, select, update
from sqlalchemy.dialects.postgresql import UUID as PgUUID
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.modules.models.module import NULL_SCOPE_UUID, Module

# Sentinel cast to UUID so COALESCE compares uuid-to-uuid (asyncpg otherwise
# binds the string literal as VARCHAR and PostgreSQL raises a datatype mismatch).
NULL_SCOPE = cast(NULL_SCOPE_UUID, PgUUID)


def _scope_expr():
    """COALESCE(tenant_service_id, sentinel) so NULL rows share one scope."""
    return func.coalesce(Module.tenant_service_id, NULL_SCOPE)


class ModuleRepository:
    def __init__(self, db: AsyncSession):
        self.db = db

    async def get_by_id(self, module_id: UUID) -> Module | None:
        result = await self.db.execute(select(Module).where(Module.id == module_id))
        return result.scalar_one_or_none()

    async def get_by_ids(self, ids: Sequence[UUID]) -> list[Module]:
        result = await self.db.execute(select(Module).where(Module.id.in_(ids)))
        return list(result.scalars().all())

    async def name_exists(
        self,
        name: str,
        tenant_service_id: UUID | None,
        exclude_id: UUID | None = None,
    ) -> bool:
        inner = (
            select(Module.id)
            .where(func.lower(Module.name) == name.lower())
            .where(Module.deleted_at.is_(None))
            .where(_scope_expr() == func.coalesce(tenant_service_id, NULL_SCOPE))
        )
        if exclude_id:
            inner = inner.where(Module.id != exclude_id)
        result = await self.db.execute(select(inner.exists()))
        return bool(result.scalar())

    async def slug_exists(
        self,
        slug: str,
        tenant_service_id: UUID | None,
        exclude_id: UUID | None = None,
    ) -> bool:
        inner = (
            select(Module.id)
            .where(func.lower(Module.slug) == slug.lower())
            .where(Module.deleted_at.is_(None))
            .where(_scope_expr() == func.coalesce(tenant_service_id, NULL_SCOPE))
        )
        if exclude_id:
            inner = inner.where(Module.id != exclude_id)
        result = await self.db.execute(select(inner.exists()))
        return bool(result.scalar())

    async def create(self, module_data: dict) -> Module:
        module = Module(**module_data)
        self.db.add(module)
        await self.db.commit()
        await self.db.refresh(module)
        return module

    async def update(self, module_id: UUID, module_data: dict) -> Module | None:
        module = await self.get_by_id(module_id)
        if not module:
            return None

        for key, value in module_data.items():
            if hasattr(module, key):
                setattr(module, key, value)

        self.db.add(module)
        await self.db.commit()
        await self.db.refresh(module)
        return module

    async def bulk_soft_delete(self, ids: Sequence[UUID], deleted_by: UUID | None = None) -> int:
        now = datetime.now(timezone.utc)
        result = await self.db.execute(
            update(Module)
            .where(Module.id.in_(ids))
            .where(Module.deleted_at.is_(None))
            .values(deleted_at=now, deleted_by=deleted_by)
        )
        await self.db.commit()
        return result.rowcount or 0

    async def bulk_update_status(
        self,
        ids: Sequence[UUID],
        is_active: bool,
        updated_by: UUID | None = None,
    ) -> int:
        result = await self.db.execute(
            update(Module)
            .where(Module.id.in_(ids))
            .where(Module.deleted_at.is_(None))
            .values(is_active=is_active, updated_by=updated_by)
        )
        await self.db.commit()
        return result.rowcount or 0