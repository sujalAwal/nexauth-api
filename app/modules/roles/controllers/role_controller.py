"""Role Controller - HTTP request handling for role endpoints"""
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.modules.roles.schemas.requests.role_request import (
    BulkRoleRequest,
    RoleCreateRequest,
    RoleHasModulesRequest,
    RoleUpdateRequest,
)
from app.modules.roles.schemas.response.role_response import (
    BulkRoleResponse,
    RoleCollectionResponse,
    RoleDetailResponse,
    RoleModulesSyncResponse,
    RoleResponse,
)
from app.modules.roles.services.role_service import RoleService
from app.schemas.request import ListRequestFilters
from app.schemas.response import ApiResponse
# TODO: Import authentication dependency when auth module is implemented


role_router = APIRouter()


@role_router.post("", response_model=ApiResponse[RoleResponse], status_code=status.HTTP_201_CREATED)
async def create_role(
    request: RoleCreateRequest,
    db: AsyncSession = Depends(get_db),
    # TODO: Add current_user parameter when auth dependency is available
) -> dict:
    """Create a new role"""
    try:
        service = RoleService(db)
        # TODO: Pass current_user when auth is implemented
        role = await service.create_role(request, created_by=UUID(int=0))
        return ApiResponse(
            success=True,
            message="Role created successfully",
            data=role,
        )
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(e))


@role_router.get("", response_model=ApiResponse[RoleCollectionResponse])
async def list_roles(
    request: ListRequestFilters = Depends(ListRequestFilters),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[RoleCollectionResponse]:
    """Get paginated list of roles"""
    try:
        service = RoleService(db)
        result = await service.get_roles_paginated(request)

        return ApiResponse(
            success=True,
            message="Roles retrieved successfully",
            data=RoleCollectionResponse(data=result.data),
            paginations=result.pagination,
        )
    except Exception as e:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(e))


@role_router.get("/{role_id}", response_model=ApiResponse[RoleDetailResponse])
async def get_role(
    role_id: UUID,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Get a specific role by ID"""
    try:
        service = RoleService(db)
        role = await service.get_role_by_id(role_id)
        if not role:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Role not found")

        return ApiResponse(
            success=True,
            message="Role retrieved successfully",
            data=role,
        )
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(e))


@role_router.put("/{role_id}", response_model=ApiResponse[RoleDetailResponse])
async def update_role(
    role_id: UUID,
    request: RoleUpdateRequest,
    db: AsyncSession = Depends(get_db),
    # TODO: Add current_user parameter when auth dependency is available
) -> dict:
    """Update an existing role"""
    try:
        service = RoleService(db)
        # TODO: Pass current_user when auth is implemented
        role = await service.update_role(role_id, request, updated_by=UUID(int=0))

        return ApiResponse(
            success=True,
            message="Role updated successfully",
            data=role,
        )
    except ValueError as e:
        if "not found" in str(e):
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(e))


@role_router.post("/{role_id}/modules", response_model=ApiResponse[RoleModulesSyncResponse])
async def sync_role_modules(
    role_id: UUID,
    request: RoleHasModulesRequest,
    db: AsyncSession = Depends(get_db),
    # TODO: Add current_user parameter when auth dependency is available
) -> dict:
    """Replace all module assignments for a role (restore-or-create semantics)"""
    try:
        service = RoleService(db)
        # TODO: Pass current_user when auth is implemented
        result = await service.sync_modules(role_id, request.module_ids, updated_by=UUID(int=0))

        return ApiResponse(
            success=True,
            message=f"{result.count} module(s) assigned to role successfully",
            data=result,
        )
    except ValueError as e:
        if "not found" in str(e):
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(e))


@role_router.post("/bulk-delete", response_model=ApiResponse[BulkRoleResponse])
async def bulk_delete_roles(
    request: BulkRoleRequest,
    db: AsyncSession = Depends(get_db),
    # TODO: Add current_user parameter when auth dependency is available
) -> dict:
    """Soft delete multiple roles at once"""
    try:
        service = RoleService(db)
        # TODO: Pass current_user when auth is implemented
        result = await service.bulk_delete_roles(request.ids, deleted_by=UUID(int=0))

        return ApiResponse(
            success=True,
            message=f"{result.count} role(s) deleted successfully",
            data=result,
        )
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(e))


@role_router.post("/bulk-active", response_model=ApiResponse[BulkRoleResponse])
async def bulk_activate_roles(
    request: BulkRoleRequest,
    db: AsyncSession = Depends(get_db),
    # TODO: Add current_user parameter when auth dependency is available
) -> dict:
    """Activate multiple roles at once"""
    try:
        service = RoleService(db)
        # TODO: Pass current_user when auth is implemented
        result = await service.bulk_set_roles_active(request.ids, True, updated_by=UUID(int=0))

        return ApiResponse(
            success=True,
            message=f"{result.count} role(s) activated successfully",
            data=result,
        )
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(e))


@role_router.post("/bulk-inactive", response_model=ApiResponse[BulkRoleResponse])
async def bulk_deactivate_roles(
    request: BulkRoleRequest,
    db: AsyncSession = Depends(get_db),
    # TODO: Add current_user parameter when auth dependency is available
) -> dict:
    """Deactivate multiple roles at once"""
    try:
        service = RoleService(db)
        # TODO: Pass current_user when auth is implemented
        result = await service.bulk_set_roles_active(request.ids, False, updated_by=UUID(int=0))

        return ApiResponse(
            success=True,
            message=f"{result.count} role(s) deactivated successfully",
            data=result,
        )
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(e))