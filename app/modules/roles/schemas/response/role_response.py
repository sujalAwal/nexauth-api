"""Role Response Schemas - output format for role endpoints"""
from datetime import datetime
from typing import Optional
from uuid import UUID

from pydantic import BaseModel, ConfigDict


class RoleResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    name: str
    slug: str
    description: Optional[str] = None
    is_active: bool
    tenant_service_id: Optional[UUID] = None
    created_at: datetime
    updated_at: datetime
    created_by: Optional[UUID] = None
    updated_by: Optional[UUID] = None


class RoleDetailResponse(RoleResponse):
    """Extended response with deletion info for detail endpoints"""
    deleted_at: Optional[datetime] = None
    deleted_by: Optional[UUID] = None


class RoleCollectionResponse(BaseModel):
    """Schema for role collection response"""
    data: Optional[list[RoleResponse]] = None


class BulkRoleResponse(BaseModel):
    """Schema for bulk operation results"""
    count: int
    ids: list[UUID]


class RoleModulesSyncResponse(BaseModel):
    """Schema for the role<->module assignment sync result"""
    role_id: UUID
    module_ids: list[UUID]
    count: int