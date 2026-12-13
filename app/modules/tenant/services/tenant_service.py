"""Tenant Service - Business logic layer for tenant operations"""
import random
import re
import unicodedata
from datetime import datetime, timezone
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from uuid import UUID
from sqlalchemy.ext.asyncio import AsyncSession
from app.core.config import settings
from app.modules.roles.models.role import Role
from app.modules.tenant.models.tenant import Tenant
from app.modules.tenant.models.tenant_user_role import TenantUserRole
from app.modules.tenant.repositories.tenant_repository import TenantRepository
from app.modules.tenant.repositories.tenant_user_role_repository import (
    TenantUserRoleRepository,
)
from app.modules.tenant.schemas.requests.tenant_request import (
    TenantCreateRequest,
    TenantUpdateRequest,
)
from app.modules.tenant.schemas.response.tenant_response import (
    TenantCollectionResponse,
    TenantResponse,
    TenantDetailResponse,
    TenantCreateResponse,
    TenantRoleAssignmentResponse,
    TenantRootUserResponse,
)
from app.modules.tenant.services.tenant_root_verification_service import (
    TenantRootVerificationService,
)
from app.modules.users.models.users import TenantUser
from app.modules.users.services.user_service import UserService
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
    return ascii_text or "tenant"


class TenantService:
    """Handles business logic for tenant operations"""
    
    def __init__(self, db: AsyncSession):
        self.db = db
        self.repo = TenantRepository(db)
        self.query_handler = PaginationQueryHandler(self.db)

    async def _generate_unique_slug(
        self,
        name: str,
        exclude_id: UUID | None = None,
    ) -> str:
        """
        Build a unique slug from `name`.
        If the base slug is taken, append -2, -3, ... until free.
        """
        base = slugify(name)
        slug = base
        counter = 2
        while await self.repo.slug_exists(slug, exclude_id=exclude_id):
            slug = f"{base}-{counter}"
            counter += 1
            if counter > 1000:
                raise ValueError(
                    f"Unable to generate a unique slug for name '{name}'. "
                    "Please try a different name."
                )
        return slug

    async def _resolve_prominent_role(self) -> Role:
        """Fetch the global prominent role named by PROMINENT_TENANT_ROLE.

        Matched case-insensitively on slug (`lower()`) among ACTIVE global
        roles (`tenant_service_id IS NULL`) — a new tenant has no service
        scope yet, so only global roles are resolvable here.
        """
        slug = settings.PROMINENT_TENANT_ROLE.strip().lower()
        result = await self.db.execute(
            select(Role).where(
                func.lower(Role.slug) == slug,
                Role.tenant_service_id.is_(None),
                Role.is_active.is_(True),
            )
        )
        role = result.scalar_one_or_none()
        if role is None:
            raise ValueError(
                f"Prominent role '{settings.PROMINENT_TENANT_ROLE}' not found "
                "among active global roles. Tenant creation aborted."
            )
        return role

    async def create_tenant(self, request: TenantCreateRequest) -> TenantCreateResponse:
        """
        Create a tenant with its verified root user and prominent role,
        all in ONE database transaction.

        Steps: consume the signed verification token (trust comes from its
        JWT signature) -> create tenant -> create root TenantUser ->
        assign the prominent global role -> single commit.

        Any failure rolls everything back, leaving the verification token
        reusable for a retry.
        """
        # Validate unique name first (human-facing, so give a clear error)
        if await self.repo.name_exists(request.name):
            raise ValueError(f"Tenant name '{request.name}' already exists")

        root_email = request.root_user.email.strip().lower()

        existing_user = await self.db.execute(
            select(TenantUser.id).where(func.lower(TenantUser.email) == root_email)
        )
        if existing_user.scalar_one_or_none() is not None:
            raise ValueError(
                f"Email '{root_email}' is already registered as a tenant user"
            )

        prominent_role = await self._resolve_prominent_role()

        # Consume the signed token FIRST so an invalid/reused token fails
        # before any row is staged. Staged only (no commit) — the single
        # commit below makes the whole operation atomic.
        verification_service = TenantRootVerificationService(self.db)
        await verification_service.consume_token(
            request.verification_token, root_email
        )

        tenant_data = request.model_dump(
            exclude={"root_user", "verification_token"}
        )
        tenant_data["slug"] = await self._generate_unique_slug(request.name)
        # TODO: Set created_by, updated_by from auth context when implemented

        # Pick a free 4-digit code with cheap SELECT pre-checks; the UNIQUE
        # constraint + IntegrityError catch below is the final backstop.
        tenant_data["code"] = None
        for _ in range(10):
            candidate = random.randint(1000, 9999)
            if not await self.repo.code_exists(candidate):
                tenant_data["code"] = candidate
                break
        if tenant_data["code"] is None:
            await self.db.rollback()
            raise ValueError(
                "Unable to generate a unique tenant code. Please try again."
            )

        try:
            tenant = Tenant(**tenant_data)
            self.db.add(tenant)
            await self.db.flush()  # populates tenant.id for the FK below

            root = TenantUser(
                name=f"{request.root_user.first_name.strip()} "
                f"{request.root_user.last_name.strip()}".strip(),
                first_name=request.root_user.first_name.strip(),
                last_name=request.root_user.last_name.strip(),
                email=root_email,
                password=UserService.hash_password(request.root_user.password),
                country_code=request.root_user.country_code or "",
                phone_number=request.root_user.phone_number,
                is_active=True,
                tenant_id=tenant.id,
                tenant_service_id=None,
                email_verified_at=datetime.now(timezone.utc),
            )
            self.db.add(root)
            await self.db.flush()  # populates root.id for the assignment below

            TenantUserRoleRepository(self.db).add(
                TenantUserRole(
                    tenant_user_id=root.id,
                    role_id=prominent_role.id,
                )
            )
            await self.db.flush()

            await self.db.commit()
        except IntegrityError as exc:
            await self.db.rollback()
            raise ValueError(
                "Tenant creation hit a concurrent uniqueness conflict. "
                "Please try again."
            ) from exc

        await self.db.refresh(tenant)
        await self.db.refresh(root)
        return TenantCreateResponse(
            tenant=TenantDetailResponse.model_validate(tenant),
            root_user=TenantRootUserResponse.model_validate(root),
            role=TenantRoleAssignmentResponse.model_validate(prominent_role),
        )

    async def get_tenant_by_id(self, tenant_id: UUID) -> TenantDetailResponse | None:
        tenant = await self.repo.get_by_id(tenant_id)
        if tenant:
            return TenantDetailResponse.model_validate(tenant)
        return None
    
    async def get_tenant_by_name(self, name: str) -> TenantResponse | None:
        tenant = await self.repo.get_by_name(name)
        if tenant:
            return TenantResponse.model_validate(tenant)
        return None
    
    async def get_tenant_by_code(self, code: int) -> TenantResponse | None:
        tenant = await self.repo.get_by_code(code)
        if tenant:
            return TenantResponse.model_validate(tenant)
        return None

    async def get_tenant_by_slug(self, slug: str) -> TenantResponse | None:
        tenant = await self.repo.get_by_slug(slug)
        if tenant:
            return TenantResponse.model_validate(tenant)
        return None
    
    async def update_tenant(
        self, 
        tenant_id: UUID, 
        request: TenantUpdateRequest
    ) -> TenantDetailResponse:
        """
        Note:
            TODO: Audit trail field (updated_by) will be populated from auth context in future.
            `updated_at` is set automatically by the ORM's `onupdate` hook — no manual assignment needed.
            When name changes, slug is regenerated from the new name to stay unique.
        """
        tenant = await self.repo.get_by_id(tenant_id)
        if not tenant:
            raise ValueError(f"Tenant not found with ID: {tenant_id}")
        
        # Validate unique name if being changed
        if request.name and request.name != tenant.name:
            if await self.repo.name_exists(request.name, exclude_id=tenant_id):
                raise ValueError(f"Tenant name '{request.name}' already exists")
        
        tenant_data = request.model_dump(exclude_unset=True)

        # Regenerate slug whenever the name changes
        if "name" in tenant_data and tenant_data["name"] != tenant.name:
            tenant_data["slug"] = await self._generate_unique_slug(
                tenant_data["name"],
                exclude_id=tenant_id,
            )

        # NOTE: updated_at is intentionally NOT set here.
        # The model's onupdate=lambda: datetime.now(timezone.utc) fires automatically on flush.
        # TODO: Set updated_by from auth context when implemented
        
        updated_tenant = await self.repo.update(tenant_id, tenant_data)
        return TenantDetailResponse.model_validate(updated_tenant)
    
    async def delete_tenant(self, tenant_id: UUID) -> TenantDetailResponse:
        """
        Soft delete a tenant.

        Note:
            TODO: Audit trail field (deleted_by) will be populated from auth context in future.
        """
        tenant = await self.repo.get_by_id(tenant_id)
        if not tenant:
            raise ValueError(f"Tenant not found with ID: {tenant_id}")
        
        # TODO: Pass auth user ID when implemented
        deleted_tenant = await self.repo.delete(tenant_id, None)
        return TenantDetailResponse.model_validate(deleted_tenant)
    
    async def restore_tenant(self, tenant_id: UUID) -> TenantDetailResponse:
        """
        Restore a soft-deleted tenant.

        Raises:
            ValueError: If tenant not found or not currently soft-deleted.
        """
        tenant = await self.repo.get_by_id_soft_deleted(tenant_id)
        if not tenant:
            raise ValueError(f"Tenant not found with ID: {tenant_id}")
        
        restored_tenant = await self.repo.restore(tenant.id)
        return TenantDetailResponse.model_validate(restored_tenant)
    
    async def get_tenants_paginated(self, params: ListRequestFilters) -> PaginatedCollectionResponse[TenantCollectionResponse]:
        statement = select(Tenant)

        result = await self.query_handler.execute_paginated_query(
            query=statement,
            model=Tenant,
            params=params,
            searchable_fields=[
                Tenant.name,
                Tenant.slug,
                Tenant.industry,
                Tenant.contact_email,
                Tenant.domain,
            ],
            sortable_fields=[
                "created_at",
                "updated_at",
                "name",
                "slug",
                "code",
                "plan_tier",
            ],
        )
        return PaginatedCollectionResponse(
            data=result.data,
            pagination=result.pagination
        )

    async def get_active_tenants(self) -> list[TenantResponse]:
        """
        Get all active tenants.

        Returns:
            List of active TenantResponse objects
        """
        tenants = await self.repo.get_all_active()
        return [TenantResponse.model_validate(t) for t in tenants]
    
    async def toggle_tenant_status(self, tenant_id: UUID, is_active: bool) -> TenantDetailResponse:
        """
        Toggle tenant active/inactive status.

        Note:
            TODO: Audit trail field (updated_by) will be populated from auth context in future.
            `updated_at` is set automatically by the ORM's `onupdate` hook — no manual assignment needed.
        """
        tenant = await self.repo.get_by_id(tenant_id)
        if not tenant:
            raise ValueError(f"Tenant not found with ID: {tenant_id}")
        
        # NOTE: updated_at omitted intentionally — ORM onupdate handles it.
        # TODO: Set updated_by from auth context when implemented
        tenant_data = {"is_active": is_active}
        
        updated_tenant = await self.repo.update(tenant_id, tenant_data)
        return TenantDetailResponse.model_validate(updated_tenant)

