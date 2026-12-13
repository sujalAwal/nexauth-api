"""Module Request Schemas - input validation for module endpoints"""
from typing import Optional
from uuid import UUID

from pydantic import BaseModel, Field, field_validator


class ModuleCreateRequest(BaseModel):
    """Schema for creating a new module - slug is auto-generated from name"""
    name: str = Field(..., min_length=1, max_length=255, description="Unique module name")
    path: Optional[str] = Field(None, max_length=255, description="Frontend route path")
    api_path: Optional[str] = Field(None, max_length=255, description="API base path")
    fav_icon: Optional[str] = Field(None, max_length=255, description="Sidebar icon identifier")
    config: Optional[dict] = Field(default_factory=dict, description="Arbitrary frontend config")
    is_active: bool = True
    parent_id: Optional[UUID] = Field(
        None, description="Parent module id for nested sidebar items"
    )
    tenant_service_id: Optional[UUID] = Field(
        None,
        description="Optional tenant_service scope; when null the module belongs to the shared null scope",
    )

    @field_validator("name")
    def validate_name(cls, v: str) -> str:
        cleaned = v.strip()
        if not cleaned:
            raise ValueError("Module name cannot be empty")
        return cleaned

    @field_validator("path", "api_path", "fav_icon")
    def validate_optional_text(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        cleaned = v.strip()
        return cleaned or None


class ModuleUpdateRequest(BaseModel):
    """Schema for updating an existing module"""
    name: Optional[str] = Field(None, min_length=1, max_length=255)
    path: Optional[str] = Field(None, max_length=255)
    api_path: Optional[str] = Field(None, max_length=255)
    fav_icon: Optional[str] = Field(None, max_length=255)
    config: Optional[dict] = None
    is_active: Optional[bool] = None
    parent_id: Optional[UUID] = Field(
        None, description="May be reassigned to another valid parent or set to null"
    )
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
            raise ValueError("Module name cannot be empty")
        return cleaned

    @field_validator("path", "api_path", "fav_icon")
    def validate_optional_text(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        cleaned = v.strip()
        return cleaned or None


class BulkModuleRequest(BaseModel):
    """Schema for bulk operations (delete, activate, deactivate)"""
    ids: list[UUID] = Field(..., min_length=1, description="Module ids to operate on")