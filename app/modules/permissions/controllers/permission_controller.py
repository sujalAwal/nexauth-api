"""Permission Controller - HTTP request handling for permission endpoints"""
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.modules.permissions.schemas.requests.permission_request import (
    BulkPermissionRequest,
    PermissionCreateRequest,
    PermissionUpdateRequest,
)
from app.modules.permissions.schemas.response.permission_response import (
    BulkPermissionResponse,
    PermissionCollectionResponse,
    PermissionDetailResponse,
    PermissionResponse,
)
from app.modules.permissions.services.permission_service import PermissionService
from app.schemas.request import ListRequestFilters
from app.schemas.response import ApiResponse
# TODO: Import authentication dependency when auth module is implemented


permission_router = APIRouter()


@permission_router.post("", response_model=ApiResponse[PermissionResponse], status_code=status.HTTP_201_CREATED)
async def create_permission(
    request: PermissionCreateRequest,
    db: AsyncSession = Depends(get_db),
    # TODO: Add current_user parameter when auth dependency is available
) -> dict:
    """Create a new permission (code is auto-generated)"""
    try:
        service = PermissionService(db)
        # TODO: Pass current_user when auth is implemented
        permission = await service.create_permission(request, created_by=UUID(int=0))
        return ApiResponse(
            success=True,
            message="Permission created successfully",
            data=permission,
        )
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(e))


@permission_router.get("", response_model=ApiResponse[PermissionCollectionResponse])
async def list_permissions(
    request: ListRequestFilters = Depends(ListRequestFilters),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[PermissionCollectionResponse]:
    """Get paginated list of permissions"""
    try:
        service = PermissionService(db)
        result = await service.get_permissions_paginated(request)

        return ApiResponse(
            success=True,
            message="Permissions retrieved successfully",
            data=PermissionCollectionResponse(data=result.data),
            paginations=result.pagination,
        )
    except Exception as e:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(e))


@permission_router.get("/{permission_id}", response_model=ApiResponse[PermissionDetailResponse])
async def get_permission(
    permission_id: UUID,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Get a specific permission by ID"""
    try:
        service = PermissionService(db)
        permission = await service.get_permission_by_id(permission_id)
        if not permission:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Permission not found")

        return ApiResponse(
            success=True,
            message="Permission retrieved successfully",
            data=permission,
        )
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(e))


@permission_router.put("/{permission_id}", response_model=ApiResponse[PermissionDetailResponse])
async def update_permission(
    permission_id: UUID,
    request: PermissionUpdateRequest,
    db: AsyncSession = Depends(get_db),
    # TODO: Add current_user parameter when auth dependency is available
) -> dict:
    """Update an existing permission (code/internal_id are immutable)"""
    try:
        service = PermissionService(db)
        # TODO: Pass current_user when auth is implemented
        permission = await service.update_permission(permission_id, request, updated_by=UUID(int=0))

        return ApiResponse(
            success=True,
            message="Permission updated successfully",
            data=permission,
        )
    except ValueError as e:
        if "not found" in str(e):
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(e))


@permission_router.post("/bulk-delete", response_model=ApiResponse[BulkPermissionResponse])
async def bulk_delete_permissions(
    request: BulkPermissionRequest,
    db: AsyncSession = Depends(get_db),
    # TODO: Add current_user parameter when auth dependency is available
) -> dict:
    """Soft delete multiple permissions at once"""
    try:
        service = PermissionService(db)
        # TODO: Pass current_user when auth is implemented
        result = await service.bulk_delete_permissions(request.ids, deleted_by=UUID(int=0))

        return ApiResponse(
            success=True,
            message=f"{result.count} permission(s) deleted successfully",
            data=result,
        )
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(e))


@permission_router.post("/bulk-active", response_model=ApiResponse[BulkPermissionResponse])
async def bulk_activate_permissions(
    request: BulkPermissionRequest,
    db: AsyncSession = Depends(get_db),
    # TODO: Add current_user parameter when auth dependency is available
) -> dict:
    """Activate multiple permissions at once"""
    try:
        service = PermissionService(db)
        # TODO: Pass current_user when auth is implemented
        result = await service.bulk_set_permissions_active(request.ids, True, updated_by=UUID(int=0))

        return ApiResponse(
            success=True,
            message=f"{result.count} permission(s) activated successfully",
            data=result,
        )
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(e))


@permission_router.post("/bulk-inactive", response_model=ApiResponse[BulkPermissionResponse])
async def bulk_deactivate_permissions(
    request: BulkPermissionRequest,
    db: AsyncSession = Depends(get_db),
    # TODO: Add current_user parameter when auth dependency is available
) -> dict:
    """Deactivate multiple permissions at once"""
    try:
        service = PermissionService(db)
        # TODO: Pass current_user when auth is implemented
        result = await service.bulk_set_permissions_active(request.ids, False, updated_by=UUID(int=0))

        return ApiResponse(
            success=True,
            message=f"{result.count} permission(s) deactivated successfully",
            data=result,
        )
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(e))
