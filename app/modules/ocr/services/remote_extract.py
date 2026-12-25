"""Async client for the remote Qwen3-VL field-extraction service.

Protocol (see ``readme_modules/ocr_module.md``):
  * ``POST {OCR_REMOTE_URL}/v1/extract``       multipart: ``file`` + ``fields`` (JSON string)
  * ``POST {OCR_REMOTE_URL}/v1/extract/batch`` multipart: ordered ``files`` + ``fields``
  * Header ``Authorization: Bearer {OCR_REMOTE_TOKEN}``
  * Response ``{"fields": {...}}`` / batch ``{"pages": [...]}``

We deliberately keep transport concerns here.  Image preprocessing lives in
``preprocess.py`` and canonical schema/normalisation in ``document_schema.py``.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

import httpx

from app.core.config import settings

logger = logging.getLogger(__name__)


class RemoteExtractionError(ValueError):
    def __init__(self, code: str, message: str, status_code: int | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


@dataclass
class RemotePage:
    page_no: int
    raw_fields: dict[str, Any] | None = None
    error: dict[str, Any] | None = None
    elapsed_ms: float = 0.0
    image_meta: dict[str, Any] = field(default_factory=dict)
    flags: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "page_no": self.page_no,
            "source": "remote",
            "raw_fields": self.raw_fields,
            "error": self.error,
            "elapsed_ms": round(float(self.elapsed_ms), 1),
            "image_meta": self.image_meta,
            "flags": self.flags,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "RemotePage":
        return cls(
            page_no=int(data.get("page_no") or 0),
            raw_fields=data.get("raw_fields"),
            error=data.get("error"),
            elapsed_ms=float(data.get("elapsed_ms") or 0.0),
            image_meta=data.get("image_meta") or {},
            flags=data.get("flags") or [],
        )


@dataclass
class RemoteExtractionResult:
    pages: list[RemotePage]
    elapsed_ms: dict[str, float] = field(default_factory=dict)
    page_count: int = 0
    truncated: bool = False

    @property
    def engine(self) -> str:
        return "remote"

    def to_dict(self) -> dict[str, Any]:
        return {
            "engine": self.engine,
            "page_count": self.page_count or len(self.pages),
            "truncated": self.truncated,
            "elapsed_ms": {k: round(v, 1) for k, v in self.elapsed_ms.items()},
            "pages": [p.to_dict() for p in self.pages],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "RemoteExtractionResult":
        pages = [RemotePage.from_dict(p) for p in data.get("pages", [])]
        return cls(
            pages=pages,
            elapsed_ms=data.get("elapsed_ms") or {},
            page_count=int(data.get("page_count") or len(pages)),
            truncated=bool(data.get("truncated", False)),
        )


def _base_url() -> str:
    url = (settings.OCR_REMOTE_URL or "").strip().rstrip("/")
    if not url:
        raise RemoteExtractionError(
            "remote_not_configured", "OCR_REMOTE_URL is not configured for the remote engine"
        )
    if not (url.startswith("http://") or url.startswith("https://")):
        raise RemoteExtractionError(
            "remote_not_configured", "OCR_REMOTE_URL must start with http:// or https://"
        )
    return url


def _headers() -> dict[str, str]:
    token = (settings.OCR_REMOTE_TOKEN or "").strip()
    if not token:
        raise RemoteExtractionError(
            "remote_not_configured", "OCR_REMOTE_TOKEN is not configured for the remote engine"
        )
    return {
        "Authorization": f"Bearer {token}",
        "Accept": "application/json",
        "X-Request-ID": str(uuid.uuid4()),
    }


def _timeout() -> httpx.Timeout:
    seconds = float(getattr(settings, "OCR_REMOTE_TIMEOUT_SECONDS", 180))
    return httpx.Timeout(connect=min(15.0, seconds), read=seconds, write=min(30.0, seconds), pool=10.0)


def _fields_json(fields: dict[str, Any]) -> str:
    return json.dumps(fields, ensure_ascii=False, separators=(",", ":"))


def _decode_error_body(response: httpx.Response) -> str:
    try:
        payload = response.json()
    except Exception:
        return f"HTTP {response.status_code}"
    if isinstance(payload, dict):
        detail = payload.get("detail") or payload.get("error") or payload.get("message")
        if isinstance(detail, dict):
            detail = detail.get("message") or detail.get("code") or detail
        if detail:
            text = str(detail)
            return text[:500]
    return f"HTTP {response.status_code}"


def _parse_fields(payload: Any, page_label: str) -> dict[str, Any]:
    if isinstance(payload, dict) and "fields" in payload:
        payload = payload.get("fields")
    if isinstance(payload, str):
        try:
            payload = json.loads(payload)
        except json.JSONDecodeError as exc:
            raise RemoteExtractionError(
                "invalid_remote_response", f"Remote {page_label} fields is not valid JSON"
            ) from exc
    if not isinstance(payload, dict):
        raise RemoteExtractionError(
            "invalid_remote_response", f"Remote {page_label} response has no fields object"
        )
    return payload


async def _post_with_retries(
    client: httpx.AsyncClient,
    url: str,
    *,
    data: dict[str, str],
    files: list[tuple[str, tuple[str, bytes, str]]] | dict[str, tuple[str, bytes, str]],
    page_label: str,
) -> dict[str, Any]:
    attempts = max(1, int(getattr(settings, "OCR_REMOTE_MAX_RETRIES", 2)) + 1)
    request_id = uuid.uuid4()
    headers = _headers()
    headers["X-Request-ID"] = str(request_id)
    last_exc: Exception | None = None
    for attempt in range(attempts):
        try:
            response = await client.post(
                url,
                headers=headers,
                data=data,
                files=files,
                timeout=_timeout(),
            )
            if response.status_code in (429,) or response.status_code >= 500:
                if attempt + 1 < attempts:
                    await asyncio.sleep(min(8.0, 1.0 * (2 ** attempt)))
                    continue
                raise RemoteExtractionError(
                    "remote_unavailable",
                    f"Remote service returned {response.status_code} for {page_label}: {_decode_error_body(response)}",
                    response.status_code,
                )
            if response.status_code >= 400:
                code = "remote_unauthorized" if response.status_code in (401, 403) else "remote_rejected"
                raise RemoteExtractionError(
                    code,
                    f"Remote service rejected {page_label} ({response.status_code}): {_decode_error_body(response)}",
                    response.status_code,
                )
            try:
                payload = response.json()
            except ValueError as exc:
                raise RemoteExtractionError(
                    "invalid_remote_response", f"Remote {page_label} response is not JSON"
                ) from exc
            if not isinstance(payload, dict):
                raise RemoteExtractionError(
                    "invalid_remote_response", f"Remote {page_label} response must be a JSON object"
                )
            return payload
        except RemoteExtractionError:
            raise
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            last_exc = exc
            if attempt + 1 < attempts:
                await asyncio.sleep(min(8.0, 1.0 * (2 ** attempt)))
                continue
            code = "remote_timeout" if isinstance(exc, httpx.TimeoutException) else "remote_unreachable"
            raise RemoteExtractionError(
                code, f"Remote service {('timed out' if code == 'remote_timeout' else 'is unreachable')} for {page_label}"
            ) from exc
    raise RemoteExtractionError(
        "remote_unreachable", f"Remote service failed for {page_label}: {last_exc}"
    )


async def extract_single(
    *,
    data: bytes,
    filename: str,
    mime_type: str,
    fields: dict[str, Any],
    page_no: int = 1,
    image_meta: dict[str, Any] | None = None,
    flags: list[dict[str, Any]] | None = None,
    lang: str | None = None,
    client: httpx.AsyncClient | None = None,
) -> RemotePage:
    """Call ``/v1/extract`` for one preprocessed image."""
    base = _base_url()
    _headers()
    form = {"fields": _fields_json(fields), "lang": lang or settings.OCR_LANG}
    files = {"file": (filename, data, mime_type)}
    started = time.perf_counter()
    owns_client = client is None
    if owns_client:
        client = httpx.AsyncClient()
    try:
        payload = await _post_with_retries(
            client, f"{base}/v1/extract", data=form, files=files, page_label=f"page {page_no}"
        )
    finally:
        if owns_client:
            await client.aclose()
    elapsed_ms = (time.perf_counter() - started) * 1000.0
    raw_fields = _parse_fields(payload, f"page {page_no}")
    return RemotePage(
        page_no=page_no,
        raw_fields=raw_fields,
        elapsed_ms=elapsed_ms,
        image_meta=image_meta or {},
        flags=flags or [],
    )


async def extract_batch(
    *,
    images: list[dict[str, Any]],
    fields: dict[str, Any],
    lang: str | None = None,
) -> RemoteExtractionResult:
    """Extract all preprocessed images, using the batch endpoint when available.

    Each item in ``images`` is ``{"data", "filename", "mime_type", "page_no",
    "image_meta", "flags"}``.  Falls back to sequential single calls if the
    server does not expose the batch endpoint.  Per-page failures are returned
    in ``RemotePage.error``; ordering is always preserved.
    """
    if not images:
        return RemoteExtractionResult(pages=[], page_count=0)
    base = _base_url()
    _headers()
    started = time.perf_counter()
    timeout = _timeout()
    form = {"fields": _fields_json(fields), "lang": lang or settings.OCR_LANG}

    if len(images) == 1:
        item = images[0]
        page = await extract_single(
            data=item["data"],
            filename=item.get("filename", "page.jpg"),
            mime_type=item.get("mime_type", "image/jpeg"),
            fields=fields,
            page_no=int(item.get("page_no", 1)),
            image_meta=item.get("image_meta"),
            flags=item.get("flags"),
            lang=lang,
        )
        return RemoteExtractionResult(
            pages=[page],
            elapsed_ms={"remote": page.elapsed_ms},
            page_count=1,
        )

    # Batch endpoint: one upload, server processes pages sequentially/limited.
    batch_files: list[tuple[str, tuple[str, bytes, str]]] = []
    for item in images:
        batch_files.append((
            "files",
            (
                item.get("filename", "page.jpg"),
                item["data"],
                item.get("mime_type", "image/jpeg"),
            ),
        ))
    batch_url = f"{base}/v1/extract/batch"
    async with httpx.AsyncClient(timeout=timeout) as client:
        try:
            payload = await _post_with_retries(
                client, batch_url, data=form, files=batch_files, page_label="batch"
            )
        except RemoteExtractionError as exc:
            if exc.status_code in (404, 405, 501):
                logger.info("Batch endpoint unavailable; falling back to per-page extraction")
                return await _extract_sequential(images, fields=fields, lang=lang)
            raise
        raw_pages = payload.get("pages")
        if not isinstance(raw_pages, list):
            if "fields" in payload:
                raw_pages = [{"index": 0, "page_no": 1, **payload}]
            else:
                raise RemoteExtractionError(
                    "invalid_remote_response", "Remote batch response has no pages list"
                )
        by_index: dict[int, dict[str, Any]] = {}
        for pos, raw in enumerate(raw_pages):
            if not isinstance(raw, dict):
                continue
            idx = raw.get("index")
            idx = int(idx) if isinstance(idx, int) or (isinstance(idx, str) and idx.isdigit()) else pos
            by_index[idx] = raw

        pages: list[RemotePage] = []
        for idx, item in enumerate(images):
            raw = by_index.get(idx, {})
            page_no = int(item.get("page_no", idx + 1))
            meta = item.get("image_meta") or {}
            flags = list(item.get("flags") or [])
            elapsed = float(raw.get("elapsed_ms") or 0.0)
            if raw.get("error"):
                error = raw.get("error")
                if not isinstance(error, dict):
                    error = {"code": "remote_page_failed", "message": str(error)}
                pages.append(RemotePage(
                    page_no=page_no, error=error, elapsed_ms=elapsed, image_meta=meta, flags=flags
                ))
                continue
            try:
                raw_fields = _parse_fields(raw, f"page {page_no}")
            except RemoteExtractionError as exc:
                pages.append(RemotePage(
                    page_no=page_no,
                    error={"code": exc.code, "message": exc.message},
                    elapsed_ms=elapsed,
                    image_meta=meta,
                    flags=flags,
                ))
                continue
            pages.append(RemotePage(
                page_no=page_no,
                raw_fields=raw_fields,
                elapsed_ms=elapsed,
                image_meta=meta,
                flags=flags,
            ))
        total_ms = (time.perf_counter() - started) * 1000.0
        if pages and all(p.error for p in pages):
            first = pages[0].error or {}
            raise RemoteExtractionError(
                first.get("code", "remote_page_failed"),
                first.get("message", "Remote service failed for every page"),
            )
        logger.info(
            "Remote batch extraction pages=%d elapsed_ms=%.1f",
            len(pages), total_ms,
        )
        return RemoteExtractionResult(
            pages=pages,
            elapsed_ms={"remote": total_ms},
            page_count=len(pages),
        )


async def _extract_sequential(
    images: list[dict[str, Any]],
    *,
    fields: dict[str, Any],
    lang: str | None = None,
) -> RemoteExtractionResult:
    async with httpx.AsyncClient() as client:
        pages: list[RemotePage] = []
        total_ms = 0.0
        for idx, item in enumerate(images):
            page_no = int(item.get("page_no", idx + 1))
            try:
                page = await extract_single(
                    data=item["data"],
                    filename=item.get("filename", "page.jpg"),
                    mime_type=item.get("mime_type", "image/jpeg"),
                    fields=fields,
                    page_no=page_no,
                    image_meta=item.get("image_meta"),
                    flags=item.get("flags"),
                    lang=lang,
                    client=client,
                )
            except RemoteExtractionError as exc:
                if len(images) == 1:
                    raise
                page = RemotePage(
                    page_no=page_no,
                    error={"code": exc.code, "message": exc.message},
                    image_meta=item.get("image_meta") or {},
                    flags=list(item.get("flags") or []),
                )
            total_ms += page.elapsed_ms
            pages.append(page)
        if pages and all(p.error for p in pages):
            first = pages[0].error or {}
            raise RemoteExtractionError(
                first.get("code", "remote_page_failed"),
                first.get("message", "Remote service failed for every page"),
            )
        return RemoteExtractionResult(
            pages=pages, elapsed_ms={"remote": total_ms}, page_count=len(pages)
        )
