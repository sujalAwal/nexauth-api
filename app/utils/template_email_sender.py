"""General template-driven email sender.

Loads a dynamic template from the `email_templates` table by `name` and sends
it. Every template carries two sections:

- user section  (`subject` / `body` / `cc`)  rendered from payload["default"]
- admin section (`admin_subject` / `admin_body` / `admin_cc`)
  rendered from payload["admin"] — sent only when the admin subject/body are
  non-empty AND admin_cc has at least one recipient.

Placeholders use {{key}} syntax. Any placeholder left unrendered raises
ValueError so template/payload mismatches fail loudly instead of sending a
broken email.

Usage:
    sender = TemplateEmailSender()
    await sender.send_by_template(
        db,
        name="tenant_root_email_verification",
        to=["root@example.com"],
        payload={"default": {"verification_code": "123456", ...}, "admin": {}},
    )
"""
import re
from typing import Sequence

from fastapi_mail import ConnectionConfig, FastMail, MessageSchema
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.modules.email_templates.models.email_template import EmailTemplate
from app.modules.email_templates.repositories.email_template_repository import (
    EmailTemplateRepository,
)

_PLACEHOLDER_RE = re.compile(r"\{\{\s*([A-Za-z0-9_]+)\s*\}\}")


def render_template_string(template: str, values: dict) -> str:
    """Replace {{key}} placeholders; fail loudly on missing values."""

    def _replace(match: re.Match) -> str:
        key = match.group(1)
        if key not in values:
            raise ValueError(
                f"Missing value for email template placeholder '{{{{{key}}}}}'"
            )
        return str(values[key])

    return _PLACEHOLDER_RE.sub(_replace, template)


def _parse_cc(cc: str | None) -> list[str]:
    if not cc:
        return []
    return [addr.strip() for addr in cc.split(",") if addr.strip()]


class TemplateEmailSender:
    """Sends emails rendered from `email_templates` rows."""

    def __init__(self) -> None:
        self._config = ConnectionConfig(
            MAIL_USERNAME=settings.MAIL_USERNAME,
            MAIL_PASSWORD=settings.MAIL_PASSWORD,
            MAIL_FROM=settings.MAIL_FROM,
            MAIL_FROM_NAME=settings.MAIL_FROM_NAME,
            MAIL_PORT=settings.MAIL_PORT,
            MAIL_SERVER=settings.MAIL_SERVER,
            MAIL_STARTTLS=settings.MAIL_STARTTLS,
            MAIL_SSL_TLS=settings.MAIL_SSL_TLS,
        )

    async def send_by_template(
        self,
        db: AsyncSession,
        *,
        name: str,
        to: Sequence[str],
        payload: dict,
    ) -> EmailTemplate:
        """
        Render template `name` with `payload` and send it.

        payload shape: {"default": {...}, "admin": {...}} — either section may
        be an empty dict when unused.
        """
        template = await EmailTemplateRepository(db).get_by_name(name)
        if not template or not template.is_active:
            raise ValueError(
                f"Email template '{name}' not found or inactive"
            )

        default_values = payload.get("default") or {}
        admin_values = payload.get("admin") or {}

        subject = render_template_string(template.subject, default_values)
        body = render_template_string(template.body, default_values)

        mailer = FastMail(self._config)
        await mailer.send_message(
            MessageSchema(
                subject=subject,
                recipients=list(to),
                body=body,
                subtype="html",
                cc=_parse_cc(template.cc),
            )
        )

        if template.admin_subject.strip() and template.admin_body.strip():
            admin_to = _parse_cc(template.admin_cc)
            if admin_to:
                admin_subject = render_template_string(
                    template.admin_subject, admin_values
                )
                admin_body = render_template_string(
                    template.admin_body, admin_values
                )
                await mailer.send_message(
                    MessageSchema(
                        subject=admin_subject,
                        recipients=admin_to,
                        body=admin_body,
                        subtype="html",
                    )
                )

        return template
