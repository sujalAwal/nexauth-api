"""Permission Service - business logic layer for permission operations"""
import secrets
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.permissions.models.permission import Permission
from app.modules.permissions.repositories.permission_repository import PermissionRepository
from app.modules.permissions.schemas.requests.permission_request import (
    PermissionCreateRequest,
    PermissionUpdateRequest,
)
from app.modules.permissions.schemas.response.permission_response import (
    BulkPermissionResponse,
    PermissionCollectionResponse,
    PermissionDetailResponse,
    PermissionResponse,
)
from app.schemas.pagination_response import PaginatedCollectionResponse
from app.schemas.request import ListRequestFilters
from app.utils.models.mixin.pagination_query_handler import PaginationQueryHandler

_BASE62_ALPHABET = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"
_CODE_LENGTH = 12
_MAX_CODE_ATTEMPTS = 100


def generate_code(length: int = _CODE_LENGTH) -> str:
    """Generate a random base62 code of the given length."""
    return "".join(secrets.choice(_BASE62_ALPHABET) for _ in range(length))


class PermissionService:
    def __init__(self, db: AsyncSession):
        self.db = db
        self.repo = PermissionRepository(db)
        self.query_handler = PaginationQueryHandler(db)

    async def _generate_unique_code(self) -> str:
        for _ in range(_MAX_CODE_ATTEMPTS):
            code = generate_code()
            if not await self.repo.code_exists(code):
                return code
        raise ValueError("Unable to generate a unique permission code. Please try again.")

    async def create_permission(
        self,
        request: PermissionCreateRequest,
        created_by: UUID | None = None,
    ) -> PermissionResponse:
        if await self.repo.action_exists(request.action):
            raise ValueError(f"Permission action '{request.action}' already exists")

        permission_data = request.model_dump()
        permission_data["code"] = await self._generate_unique_code()
        permission_data["created_by"] = created_by
        permission_data["updated_by"] = created_by

        try:
            permission = await self.repo.create(permission_data)
        except IntegrityError as exc:
            raise ValueError(
                "Invalid tenant_service_id or the permission action/code already exists"
            ) from exc
        return PermissionResponse.model_validate(permission)

    async def get_permission_by_id(self, permission_id: UUID) -> PermissionDetailResponse | None:
        permission = await self.repo.get_by_id(permission_id)
        if not permission:
            return None
        return PermissionDetailResponse.model_validate(permission)

    async def get_permissions_paginated(
        self, params: ListRequestFilters
    ) -> PaginatedCollectionResponse[PermissionCollectionResponse]:
        statement = select(Permission)
        result = await self.query_handler.execute_paginated_query(
            query=statement,
            model=Permission,
            params=params,
            searchable_fields=[Permission.action, Permission.code, Permission.description],
            sortable_fields=["created_at", "updated_at", "action", "code", "is_active", "internal_id"],
        )
        return PaginatedCollectionResponse(data=result.data, pagination=result.pagination)

    async def update_permission(
        self,
        permission_id: UUID,
        request: PermissionUpdateRequest,
        updated_by: UUID | None = None,
    ) -> PermissionDetailResponse:
        permission = await self.repo.get_by_id(permission_id)
        if not permission:
            raise ValueError(f"Permission not found with ID: {permission_id}")

        data = request.model_dump(exclude_unset=True)
        # code and internal_id are immutable and never part of the request schema,
        # but guard against them explicitly.
        data.pop("code", None)
        data.pop("internal_id", None)
        data.pop("id", None)

        action = data.get("action")
        if action is not None and action.lower() != permission.action.lower():
            if await self.repo.action_exists(action, exclude_id=permission_id):
                raise ValueError(f"Permission action '{action}' already exists")

        data["updated_by"] = updated_by

        try:
            updated = await self.repo.update(permission_id, data)
        except IntegrityError as exc:
            raise ValueError("Invalid tenant_service_id") from exc
        return PermissionDetailResponse.model_validate(updated)

    async def bulk_delete_permissions(
        self, ids: list[UUID], deleted_by: UUID | None = None
    ) -> BulkPermissionResponse:
        count = await self.repo.bulk_soft_delete(ids, deleted_by)
        return BulkPermissionResponse(count=count, ids=ids)

    async def bulk_set_permissions_active(
        self, ids: list[UUID], is_active: bool, updated_by: UUID | None = None
    ) -> BulkPermissionResponse:
        count = await self.repo.bulk_update_status(ids, is_active, updated_by)
        return BulkPermissionResponse(count=count, ids=ids)
