"""Module Response Schemas - output format for module endpoints"""
from datetime import datetime
from typing import Optional
from uuid import UUID

from pydantic import BaseModel, ConfigDict


class ModuleResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    name: str
    slug: str
    path: Optional[str] = None
    api_path: Optional[str] = None
    fav_icon: Optional[str] = None
    config: Optional[dict] = None
    is_active: bool
    parent_id: Optional[UUID] = None
    tenant_service_id: Optional[UUID] = None
    created_at: datetime
    updated_at: datetime
    created_by: Optional[UUID] = None
    updated_by: Optional[UUID] = None


class ModuleDetailResponse(ModuleResponse):
    """Extended response with deletion info for detail endpoints"""
    deleted_at: Optional[datetime] = None
    deleted_by: Optional[UUID] = None


class ModuleCollectionResponse(BaseModel):
    """Schema for module collection response"""
    data: Optional[list[ModuleResponse]] = None


class BulkModuleResponse(BaseModel):
    """Schema for bulk operation results"""
    count: int
    ids: list[UUID]