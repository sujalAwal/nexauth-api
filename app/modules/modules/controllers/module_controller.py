"""Module Controller - HTTP request handling for module endpoints"""
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.modules.modules.schemas.requests.module_request import (
    BulkModuleRequest,
    ModuleCreateRequest,
    ModuleUpdateRequest,
)
from app.modules.modules.schemas.response.module_response import (
    BulkModuleResponse,
    ModuleCollectionResponse,
    ModuleDetailResponse,
    ModuleResponse,
)
from app.modules.modules.services.module_service import ModuleService
from app.schemas.request import ListRequestFilters
from app.schemas.response import ApiResponse
# TODO: Import authentication dependency when auth module is implemented


module_router = APIRouter()


@module_router.post("", response_model=ApiResponse[ModuleResponse], status_code=status.HTTP_201_CREATED)
async def create_module(
    request: ModuleCreateRequest,
    db: AsyncSession = Depends(get_db),
    # TODO: Add current_user parameter when auth dependency is available
) -> dict:
    """Create a new module"""
    try:
        service = ModuleService(db)
        # TODO: Pass current_user when auth is implemented
        module = await service.create_module(request, created_by=UUID(int=0))
        return ApiResponse(
            success=True,
            message="Module created successfully",
            data=module,
        )
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(e))


@module_router.get("", response_model=ApiResponse[ModuleCollectionResponse])
async def list_modules(
    request: ListRequestFilters = Depends(ListRequestFilters),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[ModuleCollectionResponse]:
    """Get paginated list of modules"""
    try:
        service = ModuleService(db)
        result = await service.get_modules_paginated(request)

        return ApiResponse(
            success=True,
            message="Modules retrieved successfully",
            data=ModuleCollectionResponse(data=result.data),
            paginations=result.pagination,
        )
    except Exception as e:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(e))


@module_router.get("/{module_id}", response_model=ApiResponse[ModuleDetailResponse])
async def get_module(
    module_id: UUID,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Get a specific module by ID"""
    try:
        service = ModuleService(db)
        module = await service.get_module_by_id(module_id)
        if not module:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Module not found")

        return ApiResponse(
            success=True,
            message="Module retrieved successfully",
            data=module,
        )
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(e))


@module_router.put("/{module_id}", response_model=ApiResponse[ModuleDetailResponse])
async def update_module(
    module_id: UUID,
    request: ModuleUpdateRequest,
    db: AsyncSession = Depends(get_db),
    # TODO: Add current_user parameter when auth dependency is available
) -> dict:
    """Update an existing module"""
    try:
        service = ModuleService(db)
        # TODO: Pass current_user when auth is implemented
        module = await service.update_module(module_id, request, updated_by=UUID(int=0))

        return ApiResponse(
            success=True,
            message="Module updated successfully",
            data=module,
        )
    except ValueError as e:
        if "not found" in str(e):
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(e))


@module_router.post("/bulk-delete", response_model=ApiResponse[BulkModuleResponse])
async def bulk_delete_modules(
    request: BulkModuleRequest,
    db: AsyncSession = Depends(get_db),
    # TODO: Add current_user parameter when auth dependency is available
) -> dict:
    """Soft delete multiple modules at once"""
    try:
        service = ModuleService(db)
        # TODO: Pass current_user when auth is implemented
        result = await service.bulk_delete_modules(request.ids, deleted_by=UUID(int=0))

        return ApiResponse(
            success=True,
            message=f"{result.count} module(s) deleted successfully",
            data=result,
        )
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(e))


@module_router.post("/bulk-active", response_model=ApiResponse[BulkModuleResponse])
async def bulk_activate_modules(
    request: BulkModuleRequest,
    db: AsyncSession = Depends(get_db),
    # TODO: Add current_user parameter when auth dependency is available
) -> dict:
    """Activate multiple modules at once"""
    try:
        service = ModuleService(db)
        # TODO: Pass current_user when auth is implemented
        result = await service.bulk_set_modules_active(request.ids, True, updated_by=UUID(int=0))

        return ApiResponse(
            success=True,
            message=f"{result.count} module(s) activated successfully",
            data=result,
        )
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(e))


@module_router.post("/bulk-inactive", response_model=ApiResponse[BulkModuleResponse])
async def bulk_deactivate_modules(
    request: BulkModuleRequest,
    db: AsyncSession = Depends(get_db),
    # TODO: Add current_user parameter when auth dependency is available
) -> dict:
    """Deactivate multiple modules at once"""
    try:
        service = ModuleService(db)
        # TODO: Pass current_user when auth is implemented
        result = await service.bulk_set_modules_active(request.ids, False, updated_by=UUID(int=0))

        return ApiResponse(
            success=True,
            message=f"{result.count} module(s) deactivated successfully",
            data=result,
        )
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(e))