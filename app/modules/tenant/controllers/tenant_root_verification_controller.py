"""Tenant Root Verification Controller - OTP challenge endpoints (public)."""
from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.database import get_db
from app.modules.tenant.schemas.requests.tenant_verification_request import (
    RootVerificationRequestCodeRequest,
    RootVerificationVerifyCodeRequest,
)
from app.modules.tenant.schemas.response.tenant_verification_response import (
    RootVerificationRequestCodeResponse,
    RootVerificationVerifyCodeResponse,
)
from app.modules.tenant.services.tenant_root_verification_service import (
    TenantRootVerificationService,
)
from app.schemas.response import ApiResponse


root_verification_router = APIRouter()


@root_verification_router.post(
    "/request-code",
    response_model=ApiResponse[RootVerificationRequestCodeResponse],
    status_code=status.HTTP_200_OK,
)
async def request_verification_code(
    request: RootVerificationRequestCodeRequest,
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[RootVerificationRequestCodeResponse]:
    """Start an OTP challenge: store the code hash, email the code."""
    try:
        service = TenantRootVerificationService(db)
        verification = await service.request_code(
            email=request.email,
            tenant_name=request.tenant_name,
            plan_tier=request.plan_tier,
        )
        return ApiResponse(
            success=True,
            message="Verification code sent to email",
            data=RootVerificationRequestCodeResponse(
                session_id=verification.session_id,
                email=verification.email,
                expires_in_minutes=settings.ROOT_VERIFICATION_OTP_EXPIRE_MINUTES,
                expires_at=verification.expires_at,
            ),
        )
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(e)
        )


@root_verification_router.post(
    "/verify-code",
    response_model=ApiResponse[RootVerificationVerifyCodeResponse],
    status_code=status.HTTP_200_OK,
)
async def verify_verification_code(
    request: RootVerificationVerifyCodeRequest,
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[RootVerificationVerifyCodeResponse]:
    """Validate the OTP; returns the signed token for create-tenant."""
    try:
        service = TenantRootVerificationService(db)
        token = await service.verify_code(
            session_id=request.session_id,
            email=request.email,
            code=request.code,
        )
        return ApiResponse(
            success=True,
            message="Email verified successfully",
            data=RootVerificationVerifyCodeResponse(
                verification_token=token,
                email=request.email,
            ),
        )
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(e)
        )
