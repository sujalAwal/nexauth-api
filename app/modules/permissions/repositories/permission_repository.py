"""Permission Repository - data access layer for permission operations"""
from datetime import datetime, timezone
from typing import Sequence
from uuid import UUID

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.permissions.models.permission import Permission


class PermissionRepository:
    def __init__(self, db: AsyncSession):
        self.db = db

    async def get_by_id(self, permission_id: UUID) -> Permission | None:
        result = await self.db.execute(select(Permission).where(Permission.id == permission_id))
        return result.scalar_one_or_none()

    async def get_by_ids(self, ids: Sequence[UUID]) -> list[Permission]:
        result = await self.db.execute(select(Permission).where(Permission.id.in_(ids)))
        return list(result.scalars().all())

    async def code_exists(self, code: str, exclude_id: UUID | None = None) -> bool:
        inner = (
            select(Permission.id)
            .where(Permission.code == code)
            .where(Permission.deleted_at.is_(None))
        )
        if exclude_id:
            inner = inner.where(Permission.id != exclude_id)
        result = await self.db.execute(select(inner.exists()))
        return bool(result.scalar())

    async def action_exists(self, action: str, exclude_id: UUID | None = None) -> bool:
        inner = (
            select(Permission.id)
            .where(func.lower(Permission.action) == action.lower())
            .where(Permission.deleted_at.is_(None))
        )
        if exclude_id:
            inner = inner.where(Permission.id != exclude_id)
        result = await self.db.execute(select(inner.exists()))
        return bool(result.scalar())

    async def create(self, permission_data: dict) -> Permission:
        permission = Permission(**permission_data)
        self.db.add(permission)
        await self.db.commit()
        await self.db.refresh(permission)
        return permission

    async def update(self, permission_id: UUID, permission_data: dict) -> Permission | None:
        permission = await self.get_by_id(permission_id)
        if not permission:
            return None

        for key, value in permission_data.items():
            if hasattr(permission, key):
                setattr(permission, key, value)

        self.db.add(permission)
        await self.db.commit()
        await self.db.refresh(permission)
        return permission

    async def bulk_soft_delete(self, ids: Sequence[UUID], deleted_by: UUID | None = None) -> int:
        now = datetime.now(timezone.utc)
        result = await self.db.execute(
            update(Permission)
            .where(Permission.id.in_(ids))
            .where(Permission.deleted_at.is_(None))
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
            update(Permission)
            .where(Permission.id.in_(ids))
            .where(Permission.deleted_at.is_(None))
            .values(is_active=is_active, updated_by=updated_by)
        )
        await self.db.commit()
        return result.rowcount or 0
