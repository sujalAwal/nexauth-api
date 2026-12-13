from pydantic import BaseModel
from typing import Optional
from uuid import UUID
from datetime import datetime
from app.utils.enums.service_key_type import ServiceKeyType


class TenantServiceResponse(BaseModel):
    id: UUID
    tenant_id: UUID
    name: str
    slug: str
    api_tier: str
    is_active: bool
    config: Optional[dict] = None
    description: Optional[str] = None
    created_at: datetime
    updated_at: datetime

    class Config:
        from_attributes = True


class TenantServiceDetailResponse(TenantServiceResponse):
    deleted_at: Optional[datetime] = None


class TenantServiceCollectionResponse(BaseModel):
    data: Optional[list[TenantServiceResponse]] = None


class TenantServiceKeyResponse(BaseModel):
    id: UUID
    service_id: UUID
    key_type: ServiceKeyType
    secret_value: str
    expires_at: Optional[datetime] = None
    created_at: datetime
    generated_by: UUID

    class Config:
        from_attributes = True


class TenantServiceKeyDetailResponse(BaseModel):
    id: UUID
    service_id: UUID
    key_type: ServiceKeyType
    expires_at: Optional[datetime] = None
    revoked_at: Optional[datetime] = None
    created_at: datetime
    generated_by: UUID

    class Config:
        from_attributes = True


class TenantServiceModulesSyncResponse(BaseModel):
    """Schema for the service<->module assignment sync result"""
    tenant_service_id: UUID
    module_ids: list[UUID]
    count: int
