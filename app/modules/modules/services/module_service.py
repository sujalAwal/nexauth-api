"""Module Service - business logic layer for module operations"""
import re
import unicodedata
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.modules.models.module import Module
from app.modules.modules.repositories.module_repository import ModuleRepository
from app.modules.modules.schemas.requests.module_request import ModuleCreateRequest, ModuleUpdateRequest
from app.modules.modules.schemas.response.module_response import (
    BulkModuleResponse,
    ModuleCollectionResponse,
    ModuleDetailResponse,
    ModuleResponse,
)
from app.schemas.pagination_response import PaginatedCollectionResponse
from app.schemas.request import ListRequestFilters
from app.utils.models.mixin.pagination_query_handler import PaginationQueryHandler


def slugify(value: str) -> str:
    """Convert a name into a URL-safe slug (lowercase, hyphen-separated)."""
    normalized = unicodedata.normalize("NFKD", value)
    ascii_text = normalized.encode("ascii", "ignore").decode("ascii")
    ascii_text = ascii_text.lower().strip()
    ascii_text = re.sub(r"[^\w\s-]", "", ascii_text)
    ascii_text = re.sub(r"[-\s]+", "-", ascii_text).strip("-_")
    return ascii_text or "module"


class ModuleService:
    def __init__(self, db: AsyncSession):
        self.db = db
        self.repo = ModuleRepository(db)
        self.query_handler = PaginationQueryHandler(db)

    async def _generate_unique_slug(
        self,
        name: str,
        tenant_service_id: UUID | None,
        exclude_id: UUID | None = None,
    ) -> str:
        """
        Build a unique slug from `name` within the given service scope.
        If the base slug is taken, append -2, -3, ... until free.
        """
        base = slugify(name)
        slug = base
        counter = 2
        while await self.repo.slug_exists(slug, tenant_service_id, exclude_id=exclude_id):
            slug = f"{base}-{counter}"
            counter += 1
            if counter > 1000:
                raise ValueError(
                    f"Unable to generate a unique slug for name '{name}'. "
                    "Please try a different name."
                )
        return slug

    async def _validate_parent(self, parent_id: UUID | None, module_id: UUID | None = None) -> None:
        """Ensure the parent module exists (and is not the module itself)."""
        if parent_id is None:
            return
        if module_id is not None and parent_id == module_id:
            raise ValueError("A module cannot be its own parent")
        parent = await self.repo.get_by_id(parent_id)
        if not parent:
            raise ValueError(f"Parent module not found with ID: {parent_id}")

    async def create_module(
        self,
        request: ModuleCreateRequest,
        created_by: UUID | None = None,
    ) -> ModuleResponse:
        if await self.repo.name_exists(request.name, request.tenant_service_id):
            raise ValueError(f"Module name '{request.name}' already exists in this scope")

        await self._validate_parent(request.parent_id)

        module_data = request.model_dump()
        module_data["slug"] = await self._generate_unique_slug(
            request.name, request.tenant_service_id
        )
        module_data["created_by"] = created_by
        module_data["updated_by"] = created_by

        try:
            module = await self.repo.create(module_data)
        except IntegrityError as exc:
            raise ValueError(
                "Invalid tenant_service_id or the module name/slug already exists in this scope"
            ) from exc
        return ModuleResponse.model_validate(module)

    async def get_module_by_id(self, module_id: UUID) -> ModuleDetailResponse | None:
        module = await self.repo.get_by_id(module_id)
        if not module:
            return None
        return ModuleDetailResponse.model_validate(module)

    async def get_modules_paginated(
        self, params: ListRequestFilters
    ) -> PaginatedCollectionResponse[ModuleCollectionResponse]:
        statement = select(Module)
        result = await self.query_handler.execute_paginated_query(
            query=statement,
            model=Module,
            params=params,
            searchable_fields=[
                Module.name,
                Module.slug,
                Module.path,
                Module.api_path,
            ],
            sortable_fields=["created_at", "updated_at", "name", "slug", "is_active"],
        )
        return PaginatedCollectionResponse(data=result.data, pagination=result.pagination)

    async def update_module(
        self,
        module_id: UUID,
        request: ModuleUpdateRequest,
        updated_by: UUID | None = None,
    ) -> ModuleDetailResponse:
        module = await self.repo.get_by_id(module_id)
        if not module:
            raise ValueError(f"Module not found with ID: {module_id}")

        data = request.model_dump(exclude_unset=True)
        effective_scope = data.get("tenant_service_id", module.tenant_service_id)

        await self._validate_parent(data.get("parent_id"), module_id)

        name = data.get("name")
        if name is not None and name != module.name:
            if await self.repo.name_exists(name, effective_scope, exclude_id=module_id):
                raise ValueError(f"Module name '{name}' already exists in this scope")
            data["slug"] = await self._generate_unique_slug(
                name, effective_scope, exclude_id=module_id
            )
        elif effective_scope != module.tenant_service_id:
            # Scope is changing while name/slug stay: re-validate against the new scope.
            if await self.repo.name_exists(module.name, effective_scope, exclude_id=module_id):
                raise ValueError(f"Module name '{module.name}' already exists in this scope")
            if await self.repo.slug_exists(module.slug, effective_scope, exclude_id=module_id):
                raise ValueError(f"Module slug '{module.slug}' already exists in this scope")

        data["updated_by"] = updated_by

        try:
            updated = await self.repo.update(module_id, data)
        except IntegrityError as exc:
            raise ValueError("Invalid tenant_service_id or parent_id") from exc
        return ModuleDetailResponse.model_validate(updated)

    async def bulk_delete_modules(
        self, ids: list[UUID], deleted_by: UUID | None = None
    ) -> BulkModuleResponse:
        count = await self.repo.bulk_soft_delete(ids, deleted_by)
        return BulkModuleResponse(count=count, ids=ids)

    async def bulk_set_modules_active(
        self, ids: list[UUID], is_active: bool, updated_by: UUID | None = None
    ) -> BulkModuleResponse:
        count = await self.repo.bulk_update_status(ids, is_active, updated_by)
        return BulkModuleResponse(count=count, ids=ids)