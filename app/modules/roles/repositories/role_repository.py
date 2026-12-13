"""Role Repository - data access layer for role operations"""
from datetime import datetime, timezone
from typing import Optional, Sequence
from uuid import UUID

from sqlalchemy import cast, func, select, update
from sqlalchemy.dialects.postgresql import UUID as PgUUID
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.roles.models.role import NULL_SCOPE_UUID, Role

# Sentinel cast to UUID so COALESCE compares uuid-to-uuid (asyncpg otherwise
# binds the string literal as VARCHAR and PostgreSQL raises a datatype mismatch).
NULL_SCOPE = cast(NULL_SCOPE_UUID, PgUUID)


def _scope_expr():
    """COALESCE(tenant_service_id, sentinel) so NULL rows share one scope."""
    return func.coalesce(Role.tenant_service_id, NULL_SCOPE)


class RoleRepository:
    def __init__(self, db: AsyncSession):
        self.db = db

    async def get_by_id(self, role_id: UUID) -> Role | None:
        result = await self.db.execute(select(Role).where(Role.id == role_id))
        return result.scalar_one_or_none()

    async def get_by_ids(self, ids: Sequence[UUID]) -> list[Role]:
        result = await self.db.execute(select(Role).where(Role.id.in_(ids)))
        return list(result.scalars().all())

    async def name_exists(
        self,
        name: str,
        tenant_service_id: UUID | None,
        exclude_id: UUID | None = None,
    ) -> bool:
        inner = (
            select(Role.id)
            .where(func.lower(Role.name) == name.lower())
            .where(Role.deleted_at.is_(None))
            .where(_scope_expr() == func.coalesce(tenant_service_id, NULL_SCOPE))
        )
        if exclude_id:
            inner = inner.where(Role.id != exclude_id)
        result = await self.db.execute(select(inner.exists()))
        return bool(result.scalar())

    async def slug_exists(
        self,
        slug: str,
        tenant_service_id: UUID | None,
        exclude_id: UUID | None = None,
    ) -> bool:
        inner = (
            select(Role.id)
            .where(func.lower(Role.slug) == slug.lower())
            .where(Role.deleted_at.is_(None))
            .where(_scope_expr() == func.coalesce(tenant_service_id, NULL_SCOPE))
        )
        if exclude_id:
            inner = inner.where(Role.id != exclude_id)
        result = await self.db.execute(select(inner.exists()))
        return bool(result.scalar())

    async def create(self, role_data: dict) -> Role:
        role = Role(**role_data)
        self.db.add(role)
        await self.db.commit()
        await self.db.refresh(role)
        return role

    async def update(self, role_id: UUID, role_data: dict) -> Role | None:
        role = await self.get_by_id(role_id)
        if not role:
            return None

        for key, value in role_data.items():
            if hasattr(role, key):
                setattr(role, key, value)

        self.db.add(role)
        await self.db.commit()
        await self.db.refresh(role)
        return role

    async def bulk_soft_delete(self, ids: Sequence[UUID], deleted_by: UUID | None = None) -> int:
        now = datetime.now(timezone.utc)
        result = await self.db.execute(
            update(Role)
            .where(Role.id.in_(ids))
            .where(Role.deleted_at.is_(None))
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
            update(Role)
            .where(Role.id.in_(ids))
            .where(Role.deleted_at.is_(None))
            .values(is_active=is_active, updated_by=updated_by)
        )
        await self.db.commit()
        return result.rowcount or 0