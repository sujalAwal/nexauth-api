"""Permission Response Schemas - output format for permission endpoints.

NOTE: `internal_id` is intentionally NEVER exposed here.
"""
from datetime import datetime
from typing import Optional
from uuid import UUID

from pydantic import BaseModel, ConfigDict


class PermissionResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    code: str
    action: str
    description: Optional[str] = None
    is_active: bool
    tenant_service_id: Optional[UUID] = None
    created_at: datetime
    updated_at: datetime
    created_by: Optional[UUID] = None
    updated_by: Optional[UUID] = None


class PermissionDetailResponse(PermissionResponse):
    """Extended response with deletion info for detail endpoints"""

    deleted_at: Optional[datetime] = None
    deleted_by: Optional[UUID] = None


class PermissionCollectionResponse(BaseModel):
    """Schema for permission collection response"""

    data: Optional[list[PermissionResponse]] = None


class BulkPermissionResponse(BaseModel):
    """Schema for bulk operation results"""

    count: int
    ids: list[UUID]
