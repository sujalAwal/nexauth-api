"""Role Service - business logic layer for role operations"""
import re
import unicodedata
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.modules.models.module import Module
from app.modules.roles.models.role import Role, RoleHasModule
from app.modules.roles.repositories.role_has_module_repository import RoleHasModuleRepository
from app.modules.roles.repositories.role_repository import RoleRepository
from app.modules.roles.schemas.requests.role_request import RoleCreateRequest, RoleUpdateRequest
from app.modules.roles.schemas.response.role_response import (
    BulkRoleResponse,
    RoleCollectionResponse,
    RoleDetailResponse,
    RoleModulesSyncResponse,
    RoleResponse,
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
    return ascii_text or "role"


class RoleService:
    def __init__(self, db: AsyncSession):
        self.db = db
        self.repo = RoleRepository(db)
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

    async def create_role(
        self,
        request: RoleCreateRequest,
        created_by: UUID | None = None,
    ) -> RoleResponse:
        if await self.repo.name_exists(request.name, request.tenant_service_id):
            raise ValueError(f"Role name '{request.name}' already exists in this scope")

        role_data = request.model_dump()
        role_data["slug"] = await self._generate_unique_slug(
            request.name, request.tenant_service_id
        )
        role_data["created_by"] = created_by
        role_data["updated_by"] = created_by

        try:
            role = await self.repo.create(role_data)
        except IntegrityError as exc:
            raise ValueError(
                "Invalid tenant_service_id or the role name/slug already exists in this scope"
            ) from exc
        return RoleResponse.model_validate(role)

    async def get_role_by_id(self, role_id: UUID) -> RoleDetailResponse | None:
        role = await self.repo.get_by_id(role_id)
        if not role:
            return None
        return RoleDetailResponse.model_validate(role)

    async def get_roles_paginated(
        self, params: ListRequestFilters
    ) -> PaginatedCollectionResponse[RoleCollectionResponse]:
        statement = select(Role)
        result = await self.query_handler.execute_paginated_query(
            query=statement,
            model=Role,
            params=params,
            searchable_fields=[Role.name, Role.slug, Role.description],
            sortable_fields=["created_at", "updated_at", "name", "slug", "is_active"],
        )
        return PaginatedCollectionResponse(data=result.data, pagination=result.pagination)

    async def update_role(
        self,
        role_id: UUID,
        request: RoleUpdateRequest,
        updated_by: UUID | None = None,
    ) -> RoleDetailResponse:
        role = await self.repo.get_by_id(role_id)
        if not role:
            raise ValueError(f"Role not found with ID: {role_id}")

        data = request.model_dump(exclude_unset=True)
        effective_scope = data.get("tenant_service_id", role.tenant_service_id)

        name = data.get("name")
        if name is not None and name != role.name:
            if await self.repo.name_exists(name, effective_scope, exclude_id=role_id):
                raise ValueError(f"Role name '{name}' already exists in this scope")
            data["slug"] = await self._generate_unique_slug(
                name, effective_scope, exclude_id=role_id
            )
        elif effective_scope != role.tenant_service_id:
            # Scope is changing while name/slug stay: re-validate against the new scope.
            if await self.repo.name_exists(role.name, effective_scope, exclude_id=role_id):
                raise ValueError(f"Role name '{role.name}' already exists in this scope")
            if await self.repo.slug_exists(role.slug, effective_scope, exclude_id=role_id):
                raise ValueError(f"Role slug '{role.slug}' already exists in this scope")

        data["updated_by"] = updated_by

        try:
            updated = await self.repo.update(role_id, data)
        except IntegrityError as exc:
            raise ValueError("Invalid tenant_service_id") from exc
        return RoleDetailResponse.model_validate(updated)

    async def bulk_delete_roles(
        self, ids: list[UUID], deleted_by: UUID | None = None
    ) -> BulkRoleResponse:
        count = await self.repo.bulk_soft_delete(ids, deleted_by)
        return BulkRoleResponse(count=count, ids=ids)

    async def bulk_set_roles_active(
        self, ids: list[UUID], is_active: bool, updated_by: UUID | None = None
    ) -> BulkRoleResponse:
        count = await self.repo.bulk_update_status(ids, is_active, updated_by)
        return BulkRoleResponse(count=count, ids=ids)

    async def sync_modules(
        self, role_id: UUID, module_ids: list[UUID], updated_by: UUID | None = None
    ) -> RoleModulesSyncResponse:
        """
        Replace the role's module assignments in one call.

        - Soft-deletes active assignments no longer in `module_ids`.
        - For requested modules, restores the previous soft-deleted row
          (deleted_at -> NULL) if one exists, otherwise creates a new row.
        - An empty `module_ids` clears all assignments.
        """
        role = await self.repo.get_by_id(role_id)
        if not role:
            raise ValueError(f"Role not found with ID: {role_id}")

        unique_ids = list(dict.fromkeys(module_ids))

        if unique_ids:
            result = await self.db.execute(
                select(Module.id).where(Module.id.in_(unique_ids))
            )
            found = {str(mid) for mid in result.scalars().all()}
            missing = [str(mid) for mid in unique_ids if str(mid) not in found]
            if missing:
                raise ValueError(f"Module(s) not found: {', '.join(missing)}")

        assignment_repo = RoleHasModuleRepository(self.db)
        active = await assignment_repo.get_active_by_role(role_id)
        active_map = {a.module_id: a for a in active}
        requested = set(unique_ids)

        to_remove = [mid for mid in active_map if mid not in requested]
        if to_remove:
            await assignment_repo.soft_delete_by_role_modules(
                role_id, to_remove, deleted_by=updated_by
            )

        for mid in unique_ids:
            if mid in active_map:
                continue
            soft = await assignment_repo.get_soft_deleted(role_id, mid)
            if soft:
                await assignment_repo.restore(soft.id, updated_by=updated_by)
            else:
                await assignment_repo.create(role_id, mid, created_by=updated_by)

        final_active = await assignment_repo.get_active_by_role(role_id)
        final_ids = [a.module_id for a in final_active]
        return RoleModulesSyncResponse(
            role_id=role_id, module_ids=final_ids, count=len(final_ids)
        )