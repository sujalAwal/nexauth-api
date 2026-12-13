from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.modules.tenant_services.schemas.requests.tenant_service_request import (
    GenerateKeyRequest,
    RevokeKeyRequest,
    TenantServiceCreateRequest,
    TenantServiceHasModulesRequest,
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
from app.modules.tenant_services.services.tenant_service_service import TenantServiceService
from app.schemas.request import ListRequestFilters
from app.schemas.response import ApiResponse
from app.utils.enums.service_key_type import ServiceKeyType

tenant_service_router = APIRouter()


def _svc(db: AsyncSession = Depends(get_db)) -> TenantServiceService:
    return TenantServiceService(db)


# ── CRUD ───────────────────────────────────────────────────────────────────

@tenant_service_router.post(
    "", response_model=ApiResponse[TenantServiceResponse], status_code=status.HTTP_201_CREATED
)
async def create_tenant_service(
    request: TenantServiceCreateRequest,
    svc: TenantServiceService = Depends(_svc),
):
    try:
        data = await svc.create(request)
        return ApiResponse(success=True, message="TenantService created successfully.", data=data)
    except ValueError as e:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail=str(e))
    except Exception as e:
        raise HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(e))


@tenant_service_router.get(
    "", response_model=ApiResponse[TenantServiceCollectionResponse]
)
async def list_tenant_services(
    params: ListRequestFilters = Depends(ListRequestFilters),
    svc: TenantServiceService = Depends(_svc),
):
    try:
        result = await svc.list_paginated(params)
        return ApiResponse(
            success=True,
            message="TenantServices retrieved successfully.",
            data=TenantServiceCollectionResponse(data=result.data),
            paginations=result.pagination,
        )
    except Exception as e:
        raise HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(e))


@tenant_service_router.get(
    "/{service_id}", response_model=ApiResponse[TenantServiceDetailResponse]
)
async def get_tenant_service(
    service_id: UUID,
    svc: TenantServiceService = Depends(_svc),
):
    try:
        data = await svc.get_by_id(service_id)
        return ApiResponse(success=True, message="TenantService retrieved successfully.", data=data)
    except ValueError as e:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail=str(e))
    except Exception as e:
        raise HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(e))


@tenant_service_router.put(
    "/{service_id}", response_model=ApiResponse[TenantServiceDetailResponse]
)
async def update_tenant_service(
    service_id: UUID,
    request: TenantServiceUpdateRequest,
    svc: TenantServiceService = Depends(_svc),
):
    try:
        data = await svc.update(service_id, request)
        return ApiResponse(success=True, message="TenantService updated successfully.", data=data)
    except ValueError as e:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail=str(e))
    except Exception as e:
        raise HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(e))


@tenant_service_router.delete(
    "/{service_id}", response_model=ApiResponse[TenantServiceDetailResponse]
)
async def delete_tenant_service(
    service_id: UUID,
    svc: TenantServiceService = Depends(_svc),
):
    try:
        data = await svc.delete(service_id)
        return ApiResponse(success=True, message="TenantService deleted successfully.", data=data)
    except ValueError as e:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail=str(e))
    except Exception as e:
        raise HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(e))


# ── Key management ─────────────────────────────────────────────────────────

@tenant_service_router.post(
    "/keys/generate",
    response_model=ApiResponse[TenantServiceKeyResponse],
    status_code=status.HTTP_201_CREATED,
)
async def generate_key(
    request: GenerateKeyRequest,
    svc: TenantServiceService = Depends(_svc),
):
    """
    Generate a public or private key for a TenantService.
    The plain-text key is returned **once** — store it securely.
    Any previously active key of the same type is automatically revoked.
    """
    try:
        data = await svc.generate_key(request)
        return ApiResponse(
            success=True,
            message="Key generated successfully. Store the secret_value securely — it will not be shown again.",
            data=data,
        )
    except ValueError as e:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail=str(e))
    except Exception as e:
        raise HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(e))


@tenant_service_router.post(
    "/keys/revoke",
    response_model=ApiResponse[TenantServiceKeyDetailResponse],
)
async def revoke_key(
    request: RevokeKeyRequest,
    key_type: ServiceKeyType = Query(...),
    svc: TenantServiceService = Depends(_svc),
):
    try:
        data = await svc.revoke_key(request.tenant_service_id, request.tenant_id, key_type)
        return ApiResponse(success=True, message="Key revoked successfully.", data=data)
    except ValueError as e:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail=str(e))
    except Exception as e:
        raise HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(e))


@tenant_service_router.get(
    "/{service_id}/keys",
    response_model=ApiResponse[list[TenantServiceKeyDetailResponse]],
)
async def list_keys(
    service_id: UUID,
    svc: TenantServiceService = Depends(_svc),
):
    try:
        data = await svc.list_keys(service_id)
        return ApiResponse(success=True, message="Keys retrieved successfully.", data=data)
    except ValueError as e:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail=str(e))
    except Exception as e:
        raise HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(e))


@tenant_service_router.post(
    "/{service_id}/modules",
    response_model=ApiResponse[TenantServiceModulesSyncResponse],
)
async def sync_service_modules(
    service_id: UUID,
    request: TenantServiceHasModulesRequest,
    svc: TenantServiceService = Depends(_svc),
):
    """Replace all module assignments for a tenant service (restore-or-create semantics)"""
    try:
        data = await svc.sync_modules(service_id, request.module_ids)
        return ApiResponse(
            success=True,
            message=f"{data.count} module(s) assigned to service successfully.",
            data=data,
        )
    except ValueError as e:
        if "not found" in str(e):
            raise HTTPException(status.HTTP_404_NOT_FOUND, detail=str(e))
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail=str(e))
    except Exception as e:
        raise HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(e))
