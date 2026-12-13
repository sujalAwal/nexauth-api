"""Role Request Schemas - input validation for role endpoints"""
from typing import Optional
from uuid import UUID

from pydantic import BaseModel, Field, field_validator


class RoleCreateRequest(BaseModel):
    """Schema for creating a new role - slug is auto-generated from name"""
    name: str = Field(..., min_length=1, max_length=255, description="Unique role name")
    description: Optional[str] = Field(None, description="Role description")
    is_active: bool = True
    tenant_service_id: Optional[UUID] = Field(
        None,
        description="Optional tenant_service scope; when null the role belongs to the shared null scope",
    )

    @field_validator("name")
    def validate_name(cls, v: str) -> str:
        cleaned = v.strip()
        if not cleaned:
            raise ValueError("Role name cannot be empty")
        return cleaned

    @field_validator("description")
    def validate_description(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        cleaned = v.strip()
        return cleaned or None


class RoleUpdateRequest(BaseModel):
    """Schema for updating an existing role"""
    name: Optional[str] = Field(None, min_length=1, max_length=255)
    description: Optional[str] = None
    is_active: Optional[bool] = None
    tenant_service_id: Optional[UUID] = Field(
        None,
        description="May be reassigned to another valid service, kept as-is, or set to null",
    )

    @field_validator("name")
    def validate_name(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        cleaned = v.strip()
        if not cleaned:
            raise ValueError("Role name cannot be empty")
        return cleaned

    @field_validator("description")
    def validate_description(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        cleaned = v.strip()
        return cleaned or None


class BulkRoleRequest(BaseModel):
    """Schema for bulk operations (delete, activate, deactivate)"""
    ids: list[UUID] = Field(..., min_length=1, description="Role ids to operate on")


class RoleHasModulesRequest(BaseModel):
    """Schema for syncing module assignments to a role (empty list clears all)"""
    module_ids: list[UUID] = Field(
        default_factory=list,
        description="Module ids to assign to the role; empty clears all assignments",
    )