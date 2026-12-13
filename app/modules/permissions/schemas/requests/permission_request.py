"""Permission Request Schemas - input validation for permission endpoints"""
from typing import Optional
from uuid import UUID

from pydantic import BaseModel, Field, field_validator


class PermissionCreateRequest(BaseModel):
    """Schema for creating a new permission - code is auto-generated, never sent by client"""

    action: str = Field(..., min_length=1, max_length=50, description="Unique action key, e.g. 'read', 'approve'")
    description: Optional[str] = Field(None, max_length=500, description="Permission description")
    is_active: bool = True
    tenant_service_id: Optional[UUID] = Field(
        None,
        description="Optional tenant_service scope; when null the permission belongs to the shared null scope",
    )

    @field_validator("action")
    def validate_action(cls, v: str) -> str:
        cleaned = v.strip().lower()
        if not cleaned:
            raise ValueError("Permission action cannot be empty")
        return cleaned

    @field_validator("description")
    def validate_description(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        cleaned = v.strip()
        return cleaned or None


class PermissionUpdateRequest(BaseModel):
    """Schema for updating an existing permission (code/internal_id are immutable)"""

    action: Optional[str] = Field(None, min_length=1, max_length=50)
    description: Optional[str] = Field(None, max_length=500)
    is_active: Optional[bool] = None
    tenant_service_id: Optional[UUID] = Field(
        None,
        description="May be reassigned to another valid service, kept as-is, or set to null",
    )

    @field_validator("action")
    def validate_action(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        cleaned = v.strip().lower()
        if not cleaned:
            raise ValueError("Permission action cannot be empty")
        return cleaned

    @field_validator("description")
    def validate_description(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        cleaned = v.strip()
        return cleaned or None


class BulkPermissionRequest(BaseModel):
    """Schema for bulk operations (delete, activate, deactivate)"""

    ids: list[UUID] = Field(..., min_length=1, description="Permission ids to operate on")
