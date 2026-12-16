"""OCR Repository - data access layer for OCR profiles, results, and jobs."""
from datetime import datetime, timezone
from typing import Any, Sequence
from uuid import UUID

from sqlalchemy import cast, func, select, update
from sqlalchemy.dialects.postgresql import UUID as PgUUID
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.ocr.models.ocr_models import (
    NULL_SCOPE_UUID,
    OcrJob,
    OcrProfile,
    OcrResult,
    ValidationStatus,
)


def _scoped(column, tenant_service_id: UUID | None):
    """NULL rows share one scope (plain NULLs never compare equal in Postgres)."""
    sentinel = cast(NULL_SCOPE_UUID, PgUUID)
    left = func.coalesce(column, sentinel)
    if tenant_service_id is None:
        return left == sentinel
    return left == cast(tenant_service_id, PgUUID)


class OcrProfileRepository:
    def __init__(self, db: AsyncSession):
        self.db = db

    async def get_by_entity_type(
        self, entity_type: str, tenant_service_id: UUID | None = None
    ) -> OcrProfile | None:
        stmt = select(OcrProfile).where(
            OcrProfile.entity_type == entity_type,
            OcrProfile.is_active == True,  # noqa: E712
            _scoped(OcrProfile.tenant_service_id, tenant_service_id),
        )
        result = await self.db.execute(stmt)
        return result.scalars().first()

    async def get_by_id(self, profile_id: UUID) -> OcrProfile | None:
        result = await self.db.execute(select(OcrProfile).where(OcrProfile.id == profile_id))
        return result.scalar_one_or_none()

    async def list_all(self, entity_type: str | None = None) -> Sequence[OcrProfile]:
        stmt = select(OcrProfile).where(OcrProfile.is_active == True)  # noqa: E712
        if entity_type:
            stmt = stmt.where(OcrProfile.entity_type == entity_type)
        result = await self.db.execute(stmt.order_by(OcrProfile.created_at.desc()))
        return result.scalars().all()

    async def create(
        self,
        name: str,
        entity_type: str,
        active_fields: list[str],
        field_patterns: dict,
        tenant_service_id: UUID | None = None,
        **extra: Any,
    ) -> OcrProfile:
        profile = OcrProfile(
            name=name,
            entity_type=entity_type,
            active_fields=active_fields,
            field_patterns=field_patterns,
            tenant_service_id=tenant_service_id,
            **{k: v for k, v in extra.items() if hasattr(OcrProfile, k)},
        )
        self.db.add(profile)
        await self.db.commit()
        await self.db.refresh(profile)
        return profile

    async def update(self, profile_id: UUID, data: dict) -> OcrProfile | None:
        stmt = (
            update(OcrProfile)
            .where(OcrProfile.id == profile_id)
            .values(**data)
            .returning(OcrProfile)
        )
        result = await self.db.execute(stmt)
        await self.db.commit()
        return result.scalar_one_or_none()


class OcrResultRepository:
    def __init__(self, db: AsyncSession):
        self.db = db

    async def create(self, **fields: Any) -> OcrResult:
        result = OcrResult(**fields)
        self.db.add(result)
        await self.db.commit()
        await self.db.refresh(result)
        return result

    async def get_by_id(self, result_id: UUID) -> OcrResult | None:
        res = await self.db.execute(select(OcrResult).where(OcrResult.id == result_id))
        return res.scalar_one_or_none()

    async def get_by_document(
        self, document_id: str, entity_type: str, tenant_service_id: UUID | None = None
    ) -> OcrResult | None:
        stmt = select(OcrResult).where(
            OcrResult.document_id == document_id,
            OcrResult.entity_type == entity_type,
            _scoped(OcrResult.tenant_service_id, tenant_service_id),
        )
        res = await self.db.execute(stmt)
        return res.scalars().first()

    async def get_by_hash(
        self, file_hash: str, entity_type: str, tenant_service_id: UUID | None = None
    ) -> OcrResult | None:
        stmt = select(OcrResult).where(
            OcrResult.file_hash == file_hash,
            OcrResult.entity_type == entity_type,
            _scoped(OcrResult.tenant_service_id, tenant_service_id),
        )
        res = await self.db.execute(stmt.order_by(OcrResult.created_at.desc()))
        return res.scalars().first()

    async def update(self, result_id: UUID, data: dict) -> OcrResult | None:
        stmt = (
            update(OcrResult)
            .where(OcrResult.id == result_id)
            .values(**data)
            .returning(OcrResult)
        )
        res = await self.db.execute(stmt)
        await self.db.commit()
        return res.scalar_one_or_none()

    async def list(
        self,
        *,
        entity_type: str | None = None,
        source_file: str | None = None,
        validation_status: str | None = None,
        issuer_name: str | None = None,
        tenant_service_id: UUID | None = None,
        search: str | None = None,
        skip: int = 0,
        limit: int = 100,
    ) -> tuple[list[OcrResult], int]:
        stmt = select(OcrResult)
        if entity_type:
            stmt = stmt.where(OcrResult.entity_type == entity_type)
        if source_file:
            stmt = stmt.where(OcrResult.source_file.ilike(f"%{source_file}%"))
        if validation_status:
            stmt = stmt.where(OcrResult.validation_status == validation_status)
        if issuer_name:
            stmt = stmt.where(OcrResult.issuer_name.ilike(f"%{issuer_name}%"))
        if tenant_service_id is not None:
            stmt = stmt.where(_scoped(OcrResult.tenant_service_id, tenant_service_id))
        if search:
            like = f"%{search}%"
            stmt = stmt.where(
                OcrResult.patient_name.ilike(like)
                | OcrResult.bill_no.ilike(like)
                | OcrResult.issuer_name.ilike(like)
            )

        count_stmt = select(func.count()).select_from(stmt.subquery())
        total = (await self.db.execute(count_stmt)).scalar() or 0

        stmt = stmt.order_by(OcrResult.created_at.desc()).offset(skip).limit(limit)
        rows = (await self.db.execute(stmt)).scalars().all()
        return list(rows), int(total)


class OcrJobRepository:
    def __init__(self, db: AsyncSession):
        self.db = db

    async def create(
        self,
        source_file: str,
        entity_type: str,
        tenant_service_id: UUID | None = None,
        batch_id: UUID | None = None,
        document_id: str | None = None,
    ) -> OcrJob:
        job = OcrJob(
            source_file=source_file,
            entity_type=entity_type,
            tenant_service_id=tenant_service_id,
            batch_id=batch_id,
            document_id=document_id,
        )
        self.db.add(job)
        await self.db.commit()
        await self.db.refresh(job)
        return job

    async def get_by_id(self, job_id: UUID) -> OcrJob | None:
        result = await self.db.execute(select(OcrJob).where(OcrJob.id == job_id))
        return result.scalar_one_or_none()

    async def update_status(
        self,
        job_id: UUID,
        status: str,
        progress: int | None = None,
        *,
        stage: str | None = None,
        error_message: str | None = None,
        result_id: UUID | None = None,
    ) -> OcrJob | None:
        values: dict[str, Any] = {"status": status}
        if progress is not None:
            values["progress"] = progress
        if stage is not None:
            values["stage"] = stage
        if error_message is not None:
            values["error_message"] = error_message
        if result_id is not None:
            values["result_id"] = result_id
        if status == "running":
            values["started_at"] = datetime.now(timezone.utc)
        if status in {"completed", "failed"}:
            values["completed_at"] = datetime.now(timezone.utc)

        stmt = update(OcrJob).where(OcrJob.id == job_id).values(**values).returning(OcrJob)
        result = await self.db.execute(stmt)
        await self.db.commit()
        return result.scalar_one_or_none()

    async def list_by_batch(self, batch_id: UUID) -> list[OcrJob]:
        result = await self.db.execute(
            select(OcrJob).where(OcrJob.batch_id == batch_id).order_by(OcrJob.created_at)
        )
        return list(result.scalars().all())
