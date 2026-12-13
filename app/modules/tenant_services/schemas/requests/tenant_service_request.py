from pydantic import BaseModel, Field
from typing import Optional
from uuid import UUID
from app.utils.enums.service_key_type import ServiceKeyType


class TenantServiceCreateRequest(BaseModel):
    tenant_id: UUID
    name: str = Field(..., min_length=1, max_length=255)
    slug: str = Field(..., min_length=1, max_length=255)
    api_tier: str = Field(..., max_length=50)
    is_active: bool = False
    config: Optional[dict] = None
    description: Optional[str] = None


class TenantServiceUpdateRequest(BaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=255)
    slug: Optional[str] = Field(None, min_length=1, max_length=255)
    api_tier: Optional[str] = Field(None, max_length=50)
    is_active: Optional[bool] = None
    config: Optional[dict] = None
    description: Optional[str] = None


class GenerateKeyRequest(BaseModel):
    tenant_id: UUID
    tenant_service_id: UUID
    key_type: ServiceKeyType
    generated_by: UUID
    expires_at: Optional[str] = None


class RevokeKeyRequest(BaseModel):
    tenant_id: UUID
    tenant_service_id: UUID


class TenantServiceHasModulesRequest(BaseModel):
    """Schema for syncing module assignments to a tenant service (empty clears all)"""
    module_ids: list[UUID] = Field(
        default_factory=list,
        description="Module ids to assign to the service; empty clears all assignments",
    )
