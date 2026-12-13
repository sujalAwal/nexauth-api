from datetime import datetime, timezone
from uuid import UUID
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from app.modules.tenant_services.models.tenant_service import TenantService, TenantServiceKey


class TenantServiceRepository:
    def __init__(self, db: AsyncSession):
        self.db = db

    # ── TenantService ──────────────────────────────────────────────────────

    async def get_by_id(self, service_id: UUID) -> TenantService | None:
        result = await self.db.execute(
            select(TenantService).where(TenantService.id == service_id)
        )
        return result.scalar_one_or_none()

    async def get_by_tenant(self, tenant_id: UUID) -> list[TenantService]:
        result = await self.db.execute(
            select(TenantService).where(TenantService.tenant_id == tenant_id)
        )
        return result.scalars().all()

    async def slug_exists(self, slug: str, tenant_id: UUID, exclude_id: UUID | None = None) -> bool:
        inner = select(TenantService.id).where(
            func.lower(TenantService.slug) == slug.lower(),
            TenantService.tenant_id == tenant_id,
        )
        if exclude_id:
            inner = inner.where(TenantService.id != exclude_id)
        result = await self.db.execute(select(inner.exists()))
        return bool(result.scalar())

    async def get_all_paginated(self, skip: int, limit: int) -> list[TenantService]:
        result = await self.db.execute(select(TenantService).offset(skip).limit(limit))
        return result.scalars().all()

    async def get_total_count(self) -> int:
        result = await self.db.execute(select(func.count(TenantService.id)))
        return result.scalar_one()

    async def create(self, data: dict) -> TenantService:
        obj = TenantService(**data)
        self.db.add(obj)
        await self.db.commit()
        await self.db.refresh(obj)
        return obj

    async def update(self, service_id: UUID, data: dict) -> TenantService | None:
        obj = await self.get_by_id(service_id)
        if not obj:
            return None
        for k, v in data.items():
            if v is not None and hasattr(obj, k):
                setattr(obj, k, v)
        self.db.add(obj)
        await self.db.commit()
        await self.db.refresh(obj)
        return obj

    async def soft_delete(self, service_id: UUID) -> TenantService | None:
        obj = await self.get_by_id(service_id)
        if not obj:
            return None
        obj.deleted_at = datetime.now(timezone.utc)
        self.db.add(obj)
        await self.db.commit()
        await self.db.refresh(obj)
        return obj

    # ── TenantServiceKey ───────────────────────────────────────────────────

    async def get_active_key(self, service_id: UUID, key_type: str) -> TenantServiceKey | None:
        result = await self.db.execute(
            select(TenantServiceKey).where(
                TenantServiceKey.service_id == service_id,
                TenantServiceKey.key_type == key_type,
                TenantServiceKey.revoked_at.is_(None),
                TenantServiceKey.deleted_at.is_(None),
            )
        )
        return result.scalar_one_or_none()

    async def get_key_by_id(self, key_id: UUID) -> TenantServiceKey | None:
        result = await self.db.execute(
            select(TenantServiceKey).where(TenantServiceKey.id == key_id)
        )
        return result.scalar_one_or_none()

    async def create_key(self, data: dict) -> TenantServiceKey:
        obj = TenantServiceKey(**data)
        self.db.add(obj)
        await self.db.commit()
        await self.db.refresh(obj)
        return obj

    async def revoke_key(self, service_id: UUID, key_type: str) -> TenantServiceKey | None:
        obj = await self.get_active_key(service_id, key_type)
        if not obj:
            return None
        obj.revoked_at = datetime.now(timezone.utc)
        self.db.add(obj)
        await self.db.commit()
        await self.db.refresh(obj)
        return obj

    async def list_keys(self, service_id: UUID) -> list[TenantServiceKey]:
        result = await self.db.execute(
            select(TenantServiceKey).where(TenantServiceKey.service_id == service_id)
        )
        return result.scalars().all()
