"""Tenant root email-verification service (OTP + signed-token flow).

Flow:
  1. request_code()  — stores an OTP *hash*, emails the raw code via the
     `tenant_root_email_verification` template, returns a session_id.
  2. verify_code()   — validates the OTP, issues a signed JWT (HS256 with
     SECRET_KEY) binding {session_id, email}. The frontend carries it.
  3. consume_token() — called inside create-tenant: verifies the JWT
     signature/expiry, checks the bound session is still `verified` and the
     email matches the request, then marks it `used` (staged — the caller
     commits together with the tenant + root-user inserts).

Trust lives in the JWT signature, which only this backend can produce. The
DB row is purely a single-use replay guard.
"""
import hashlib
import hmac
import secrets
from datetime import datetime, timedelta, timezone
from uuid import UUID

import jwt
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.modules.tenant.models.tenant_root_verification import (
    TenantRootVerification,
    TenantRootVerificationStatus,
)
from app.modules.tenant.repositories.tenant_root_verification_repository import (
    TenantRootVerificationRepository,
)
from app.modules.users.models.users import TenantUser
from app.utils.template_email_sender import TemplateEmailSender

TOKEN_TYPE = "tenant_root_verification"
VERIFICATION_TEMPLATE = "tenant_root_email_verification"
OTP_LENGTH = 6


class TenantRootVerificationService:
    def __init__(self, db: AsyncSession):
        self.db = db
        self.repo = TenantRootVerificationRepository(db)
        self.mailer = TemplateEmailSender()

    # ── helpers ──────────────────────────────────────────────────────────
    @staticmethod
    def _hash_code(code: str) -> str:
        return hashlib.sha256(
            f"{code}:{settings.SECRET_KEY}".encode("utf-8")
        ).hexdigest()

    @staticmethod
    def _utcnow() -> datetime:
        return datetime.now(timezone.utc)

    def _issue_token(self, verification: TenantRootVerification) -> str:
        now = self._utcnow()
        payload = {
            "type": TOKEN_TYPE,
            "sid": str(verification.session_id),
            "email": verification.email,
            "iat": now,
            "exp": now
            + timedelta(
                minutes=settings.ROOT_VERIFICATION_TOKEN_EXPIRE_MINUTES
            ),
        }
        return jwt.encode(payload, settings.SECRET_KEY, algorithm="HS256")

    # ── step 1: request an OTP ───────────────────────────────────────────
    async def request_code(
        self,
        email: str,
        tenant_name: str | None = None,
        plan_tier: str | None = None,
    ) -> TenantRootVerification:
        email = email.strip().lower()

        existing = await self.db.execute(
            select(TenantUser.id).where(
                func.lower(TenantUser.email) == email
            )
        )
        if existing.scalar_one_or_none() is not None:
            raise ValueError(
                f"Email '{email}' is already registered as a tenant user"
            )

        await self.repo.expire_pending_for_email(email)

        code = f"{secrets.randbelow(10**OTP_LENGTH):0{OTP_LENGTH}d}"
        now = self._utcnow()
        verification = TenantRootVerification(
            email=email,
            code_hash=self._hash_code(code),
            status=TenantRootVerificationStatus.PENDING,
            attempt_count=0,
            expires_at=now
            + timedelta(minutes=settings.ROOT_VERIFICATION_OTP_EXPIRE_MINUTES),
        )
        self.repo.add(verification)
        await self.repo.flush()

        try:
            await self.mailer.send_by_template(
                self.db,
                name=VERIFICATION_TEMPLATE,
                to=[email],
                payload={
                    "default": {
                        "tenant_name": tenant_name or "",
                        "plan_tier": plan_tier or "",
                        "verification_code": code,
                        "expiry_minutes": settings.ROOT_VERIFICATION_OTP_EXPIRE_MINUTES,
                    },
                    "admin": {},
                },
            )
        except Exception:
            await self.db.rollback()
            raise

        await self.db.commit()
        await self.db.refresh(verification)
        return verification

    # ── step 2: verify OTP, issue signed token ───────────────────────────
    async def verify_code(
        self, session_id: UUID, email: str, code: str
    ) -> str:
        verification = await self.repo.get_by_session_id(session_id)
        if verification is None or (
            verification.email.lower() != email.strip().lower()
        ):
            raise ValueError(
                "Invalid verification session. Please request a new code."
            )

        if verification.status == TenantRootVerificationStatus.USED:
            raise ValueError(
                "This verification has already been used."
            )
        if verification.status == TenantRootVerificationStatus.EXPIRED:
            raise ValueError(
                "Verification code has expired. Please request a new code."
            )

        now = self._utcnow()
        if verification.expires_at <= now:
            verification.status = TenantRootVerificationStatus.EXPIRED
            await self.db.commit()
            raise ValueError(
                "Verification code has expired. Please request a new code."
            )

        if (
            verification.attempt_count
            >= settings.ROOT_VERIFICATION_MAX_ATTEMPTS
        ):
            verification.status = TenantRootVerificationStatus.EXPIRED
            await self.db.commit()
            raise ValueError(
                "Too many incorrect attempts. Please request a new code."
            )

        if not hmac.compare_digest(
            verification.code_hash, self._hash_code(code.strip())
        ):
            verification.attempt_count += 1
            if (
                verification.attempt_count
                >= settings.ROOT_VERIFICATION_MAX_ATTEMPTS
            ):
                verification.status = TenantRootVerificationStatus.EXPIRED
            await self.db.commit()
            raise ValueError("Invalid verification code.")

        verification.status = TenantRootVerificationStatus.VERIFIED
        verification.verified_at = now
        await self.db.commit()
        return self._issue_token(verification)

    # ── step 3: consume token inside create-tenant (no commit here) ──────
    async def consume_token(
        self, token: str, expected_email: str
    ) -> TenantRootVerification:
        """Validate the signed token and mark its session `used` (staged).

        The caller MUST commit (or roll back) the transaction — the mark is
        staged so a failed tenant creation leaves the token reusable.
        """
        try:
            payload = jwt.decode(
                token, settings.SECRET_KEY, algorithms=["HS256"]
            )
        except jwt.ExpiredSignatureError as exc:
            raise ValueError(
                "Verification token has expired. Please verify the email again."
            ) from exc
        except jwt.InvalidTokenError as exc:
            raise ValueError("Invalid verification token.") from exc

        if payload.get("type") != TOKEN_TYPE:
            raise ValueError("Invalid verification token.")

        try:
            session_id = UUID(str(payload.get("sid")))
        except (ValueError, AttributeError, TypeError) as exc:
            raise ValueError("Invalid verification token.") from exc

        verification = await self.repo.get_by_session_id(session_id)
        if (
            verification is None
            or verification.status != TenantRootVerificationStatus.VERIFIED
            or verification.email.lower() != expected_email.strip().lower()
            or str(verification.email).lower()
            != str(payload.get("email", "")).lower()
        ):
            # NOTE: trust comes from the JWT signature above; the row is only
            # a single-use replay guard. A row flipped to `verified` through
            # any other path still cannot mint a token without SECRET_KEY.
            raise ValueError(
                "Email verification is invalid or has already been used. "
                "Please verify the email again."
            )

        verification.status = TenantRootVerificationStatus.USED
        self.db.add(verification)
        await self.db.flush()
        return verification
