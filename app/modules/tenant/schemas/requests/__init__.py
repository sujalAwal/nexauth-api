"""Request schemas for tenant module"""
from .tenant_request import (
    RootUserCreateRequest,
    TenantCreateRequest,
    TenantUpdateRequest,
)
from .tenant_verification_request import (
    RootVerificationRequestCodeRequest,
    RootVerificationVerifyCodeRequest,
)

__all__ = [
    "RootUserCreateRequest",
    "TenantCreateRequest",
    "TenantUpdateRequest",
    "RootVerificationRequestCodeRequest",
    "RootVerificationVerifyCodeRequest",
]
