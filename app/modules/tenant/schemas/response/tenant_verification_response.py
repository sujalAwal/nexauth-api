"""Tenant root-verification response schemas."""
from pydantic import BaseModel
from uuid import UUID
from datetime import datetime


class RootVerificationRequestCodeResponse(BaseModel):
    """Returned after the OTP email is sent (the code itself is never returned)."""

    session_id: UUID
    email: str
    expires_in_minutes: int
    expires_at: datetime


class RootVerificationVerifyCodeResponse(BaseModel):
    """Carries the signed token the frontend attaches to create-tenant."""

    verification_token: str
    email: str

    class Config:
        from_attributes = True
