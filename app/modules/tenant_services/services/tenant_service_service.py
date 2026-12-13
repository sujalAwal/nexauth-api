import base64
import secrets
from datetime import datetime, timezone
from uuid import UUID

from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.modules.modules.models.module import Module
from app.modules.tenant_services.models.tenant_service import TenantService
from app.modules.tenant_services.repositories.tenant_service_has_module_repository import (
    TenantServiceHasModuleRepository,
)
from app.modules.tenant_services.repositories.tenant_service_repository import TenantServiceRepository
from app.modules.tenant_services.schemas.requests.tenant_service_request import (
    GenerateKeyRequest,
    TenantServiceCreateRequest,
    TenantServiceUpdateRequest,
)
from app.modules.tenant_services.schemas.response.tenant_service_response import (
    TenantServiceCollectionResponse,
    TenantServiceDetailResponse,
    TenantServiceKeyDetailResponse,
    TenantServiceKeyResponse,
    TenantServiceModulesSyncResponse,
    TenantServiceResponse,
)
from app.schemas.pagination_response import PaginatedCollectionResponse
from app.schemas.request import ListRequestFilters
from app.utils.models.mixin.pagination_query_handler import PaginationQueryHandler


def _get_fernet() -> Fernet:
    """
    Derive a 32-byte Fernet key from the app SECRET_KEY.
    We take the first 32 bytes of the UTF-8 encoded secret and base64url-encode
    them — Fernet requires exactly 32 url-safe base64 bytes.
    """
    raw = settings.SECRET_KEY.encode()[:32].ljust(32, b"\x00")
    key = base64.urlsafe_b64encode(raw)
    return Fernet(key)


def _encrypt(plain: str) -> str:
    return _get_fernet().encrypt(plain.encode()).decode()


def _decrypt(token: str) -> str:
    try:
        return _get_fernet().decrypt(token.encode()).decode()
    except InvalidToken:
        raise ValueError("Key decryption failed: invalid or tampered token.")


class TenantServiceService:
    def __init__(self, db: AsyncSession):
        self.db = db
        self.repo = TenantServiceRepository(db)
        self.query_handler = PaginationQueryHandler(db)

    # ── TenantService CRUD ─────────────────────────────────────────────────

    async def create(self, request: TenantServiceCreateRequest) -> TenantServiceResponse:
        if await self.repo.slug_exists(request.slug, request.tenant_id):
            raise ValueError(f"Slug '{request.slug}' already exists for this tenant.")
        obj = await self.repo.create(request.model_dump())
        return TenantServiceResponse.model_validate(obj)

    async def get_by_id(self, service_id: UUID) -> TenantServiceDetailResponse:
        obj = await self.repo.get_by_id(service_id)
        if not obj:
            raise ValueError(f"TenantService not found: {service_id}")
        return TenantServiceDetailResponse.model_validate(obj)

    async def list_paginated(
        self, params: ListRequestFilters
    ) -> PaginatedCollectionResponse[TenantServiceCollectionResponse]:
        statement = select(TenantService)
        result = await self.query_handler.execute_paginated_query(
            query=statement,
            model=TenantService,
            params=params,
            searchable_fields=[TenantService.name, TenantService.slug],
            sortable_fields=["created_at", "updated_at", "name", "slug", "api_tier"],
        )
        return PaginatedCollectionResponse(data=result.data, pagination=result.pagination)

    async def update(
        self, service_id: UUID, request: TenantServiceUpdateRequest
    ) -> TenantServiceDetailResponse:
        obj = await self.repo.get_by_id(service_id)
        if not obj:
            raise ValueError(f"TenantService not found: {service_id}")

        data = request.model_dump(exclude_unset=True)
        if "slug" in data and data["slug"] != obj.slug:
            if await self.repo.slug_exists(data["slug"], obj.tenant_id, exclude_id=service_id):
                raise ValueError(f"Slug '{data['slug']}' already exists for this tenant.")

        updated = await self.repo.update(service_id, data)
        return TenantServiceDetailResponse.model_validate(updated)

    async def delete(self, service_id: UUID) -> TenantServiceDetailResponse:
        obj = await self.repo.get_by_id(service_id)
        if not obj:
            raise ValueError(f"TenantService not found: {service_id}")
        deleted = await self.repo.soft_delete(service_id)
        return TenantServiceDetailResponse.model_validate(deleted)

    # ── Key operations ─────────────────────────────────────────────────────

    async def generate_key(self, request: GenerateKeyRequest) -> TenantServiceKeyResponse:
        """
        Validate tenant_id matches the service, then generate and encrypt a key.
        The plain-text value is returned ONCE and never stored.
        """
        service = await self.repo.get_by_id(request.tenant_service_id)
        if not service:
            raise ValueError("TenantService not found.")
        if service.tenant_id != request.tenant_id:
            raise ValueError("tenant_id does not match the requested service.")

        # Revoke any existing active key of the same type before issuing a new one
        await self.repo.revoke_key(service.id, request.key_type)

        plain_key = secrets.token_urlsafe(48)
        encrypted = _encrypt(plain_key)

        expires_at = None
        if request.expires_at:
            expires_at = datetime.fromisoformat(request.expires_at).replace(tzinfo=timezone.utc)

        key_obj = await self.repo.create_key(
            {
                "service_id": service.id,
                "key_type": request.key_type,
                "secret_value": encrypted,
                "expires_at": expires_at,
                "generated_by": request.generated_by,
            }
        )

        # Return the plain key in the response — caller must store it securely
        return TenantServiceKeyResponse(
            id=key_obj.id,
            service_id=key_obj.service_id,
            key_type=key_obj.key_type,
            secret_value=plain_key,
            expires_at=key_obj.expires_at,
            created_at=key_obj.created_at,
            generated_by=key_obj.generated_by,
        )

    async def revoke_key(self, service_id: UUID, tenant_id: UUID, key_type: str) -> TenantServiceKeyDetailResponse:
        service = await self.repo.get_by_id(service_id)
        if not service:
            raise ValueError("TenantService not found.")
        if service.tenant_id != tenant_id:
            raise ValueError("tenant_id does not match the requested service.")

        key_obj = await self.repo.revoke_key(service_id, key_type)
        if not key_obj:
            raise ValueError(f"No active '{key_type}' key found for this service.")
        return TenantServiceKeyDetailResponse.model_validate(key_obj)

    async def list_keys(self, service_id: UUID) -> list[TenantServiceKeyDetailResponse]:
        keys = await self.repo.list_keys(service_id)
        return [TenantServiceKeyDetailResponse.model_validate(k) for k in keys]

    # ── Module assignments ─────────────────────────────────────────────────

    async def sync_modules(
        self, service_id: UUID, module_ids: list[UUID], updated_by: UUID | None = None
    ) -> TenantServiceModulesSyncResponse:
        """
        Replace the tenant service's module assignments in one call.

        - Soft-deletes active assignments no longer in `module_ids`.
        - For requested modules, restores the previous soft-deleted row
          (deleted_at -> NULL) if one exists, otherwise creates a new row.
        - An empty `module_ids` clears all assignments.
        """
        service = await self.repo.get_by_id(service_id)
        if not service:
            raise ValueError(f"TenantService not found: {service_id}")

        unique_ids = list(dict.fromkeys(module_ids))

        if unique_ids:
            result = await self.db.execute(
                select(Module.id).where(Module.id.in_(unique_ids))
            )
            found = {str(mid) for mid in result.scalars().all()}
            missing = [str(mid) for mid in unique_ids if str(mid) not in found]
            if missing:
                raise ValueError(f"Module(s) not found: {', '.join(missing)}")

        assignment_repo = TenantServiceHasModuleRepository(self.db)
        active = await assignment_repo.get_active_by_service(service_id)
        active_map = {a.module_id: a for a in active}
        requested = set(unique_ids)

        to_remove = [mid for mid in active_map if mid not in requested]
        if to_remove:
            await assignment_repo.soft_delete_by_service_modules(
                service_id, to_remove, deleted_by=updated_by
            )

        for mid in unique_ids:
            if mid in active_map:
                continue
            soft = await assignment_repo.get_soft_deleted(service_id, mid)
            if soft:
                await assignment_repo.restore(soft.id, updated_by=updated_by)
            else:
                await assignment_repo.create(service_id, mid, created_by=updated_by)

        final_active = await assignment_repo.get_active_by_service(service_id)
        final_ids = [a.module_id for a in final_active]
        return TenantServiceModulesSyncResponse(
            tenant_service_id=service_id, module_ids=final_ids, count=len(final_ids)
        )
