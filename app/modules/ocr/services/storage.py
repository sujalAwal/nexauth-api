"""Document storage for OCR originals.

The pipeline never touches the filesystem directly: it only ever sees bytes.
Swapping local disk for S3/MinIO later means adding one class here, nothing
else changes.

Key layout (relative to the store root):
    {yyyy}/{mm}/{document_id}/original.{ext}
"""

from __future__ import annotations

import logging
import os
import re
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Protocol

from app.core.config import settings

logger = logging.getLogger(__name__)

_SAFE_EXT = re.compile(r"^[a-z0-9]{1,5}$")


class DocumentStore(Protocol):
    """Minimal blob store contract used by the OCR pipeline."""

    def put(self, key: str, data: bytes) -> str: ...

    def get(self, key: str) -> bytes: ...

    def exists(self, key: str) -> bool: ...

    def delete(self, key: str) -> None: ...


def storage_root() -> Path:
    """Root directory for OCR blobs (local backend only)."""
    configured = (settings.OCR_STORAGE_PATH or "").strip()
    root = Path(configured) if configured else Path(settings.DOCUMENTS_PATH) / "ocr"
    root.mkdir(parents=True, exist_ok=True)
    return root


def _safe_ext(filename: str | None, default: str = "bin") -> str:
    if not filename or "." not in filename:
        return default
    ext = filename.rsplit(".", 1)[-1].lower()
    return ext if _SAFE_EXT.match(ext) else default


def build_storage_key(document_id: str, filename: str | None) -> str:
    """Deterministic, collision-free key for an uploaded original."""
    now = datetime.now(timezone.utc)
    ext = _safe_ext(filename)
    return f"{now:%Y}/{now:%m}/{document_id}/original.{ext}"


class LocalDocumentStore:
    """Filesystem-backed store rooted at ``settings.OCR_STORAGE_PATH``."""

    def __init__(self, root: Path | None = None) -> None:
        self.root = Path(root) if root else storage_root()
        self.root.mkdir(parents=True, exist_ok=True)

    # -- path safety -----------------------------------------------------
    def _resolve(self, key: str) -> Path:
        if not key or key.startswith(("/", "\\")) or ".." in Path(key).parts:
            raise ValueError(f"Unsafe storage key: {key!r}")
        path = (self.root / key).resolve()
        root = self.root.resolve()
        # Guard against symlink/relative escapes.
        if root != path and root not in path.parents:
            raise ValueError(f"Storage key escapes root: {key!r}")
        return path

    # -- API -------------------------------------------------------------
    def put(self, key: str, data: bytes) -> str:
        path = self._resolve(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".part")
        tmp.write_bytes(data)
        os.replace(tmp, path)  # atomic on POSIX
        return key

    def get(self, key: str) -> bytes:
        return self._resolve(key).read_bytes()

    def exists(self, key: str) -> bool:
        try:
            return self._resolve(key).is_file()
        except ValueError:
            return False

    def delete(self, key: str) -> None:
        path = self._resolve(key)
        if path.is_file():
            path.unlink()
            # Drop the (now empty) document directory too.
            try:
                path.parent.rmdir()
            except OSError:
                pass


_store: DocumentStore | None = None
_store_lock = threading.Lock()


def get_document_store() -> DocumentStore:
    """Lazy singleton so the root is resolved after settings load."""
    global _store
    if _store is None:
        with _store_lock:
            if _store is None:
                _store = LocalDocumentStore()
    return _store
