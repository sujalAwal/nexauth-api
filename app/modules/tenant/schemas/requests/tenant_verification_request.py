"""Tenant root-verification request schemas - OTP challenge I/O."""
from pydantic import BaseModel, EmailStr, Field
from uuid import UUID


class RootVerificationRequestCodeRequest(BaseModel):
    """Start (or restart) an OTP challenge for a prospective root email."""

    email: EmailStr = Field(description="Prospective root user email address")
    tenant_name: str | None = Field(
        None, max_length=255, description="Draft tenant name (email template only)"
    )
    plan_tier: str | None = Field(
        None, max_length=100, description="Draft plan tier (email template only)"
    )


class RootVerificationVerifyCodeRequest(BaseModel):
    """Submit the OTP the user received by email."""

    session_id: UUID = Field(description="Session id returned by request-code")
    email: EmailStr = Field(description="Prospective root user email address")
    code: str = Field(
        ..., min_length=4, max_length=10, description="OTP code from the email"
    )
