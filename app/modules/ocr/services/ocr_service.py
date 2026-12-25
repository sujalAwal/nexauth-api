"""OCR Service — pipeline orchestration.

    remote: upload -> preprocess -> remote_extract -> normalize/merge -> validate -> persist
    local:  upload -> recognize -> extract -> (llm) -> canonicalize -> validate -> persist

Recognition and remote field extraction are stored with the result, so
``/reprocess`` can re-normalise/validate without paying for OCR/remote again
whenever the artifact is available.

Layers live in sibling modules so each one can be reviewed and tuned alone:

* ``document_schema.py`` canonical document, entity registry, normalisation, merge
* ``preprocess.py``      safe decode, quality flags, orientation/crop/deskew, encode
* ``remote_extract.py``  async Qwen3-VL remote client (single + batch)
* ``recognize.py``       bytes -> page artifact (PyMuPDF text layer, else OCR)
* ``extract.py``         page artifact -> flat fields (local anchors + table)
* ``llm_extract.py``     optional ollama pass for free-text gaps (local engine)
* ``validate.py``        legacy + canonical arithmetic/format checks and confidence
* ``storage.py``         blob storage for the uploaded original
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from datetime import date, datetime, timezone
from typing import Any
from uuid import UUID

import anyio
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.database import AsyncSessionLocal
from app.modules.ocr.models.ocr_models import (
    OcrJobStatus,
    OcrProfile,
    OcrResult,
    ValidationStatus,
    generate_uuid7,
)
from app.modules.ocr.repositories.ocr_repository import (
    OcrJobRepository,
    OcrProfileRepository,
    OcrResultRepository,
)
from app.modules.ocr.schemas.requests.ocr_request import (
    OCRProfileCreateRequest,
    OCRProfileUpdateRequest,
    OCRSearchFilters,
)
from app.modules.ocr.schemas.response.ocr_response import (
    OCRBatchStatusResponse,
    OCRDebugResponse,
    OCRProfileResponse,
    OCRResultDetailResponse,
    OCRResultItem,
    OCRUploadSingleResponse,
)
from app.modules.ocr.services import llm_extract, remote_extract, validate
from app.modules.ocr.services.document_schema import (
    ENTITY_TYPES,
    KNOWN_ENTITY_TYPES,
    LIST_ITEM_FIELDS,
    flatten_document,
    from_legacy_extraction,
    get_path,
    is_valid_canonical_path,
    legacy_field_to_path,
    merge_documents,
    normalize_remote_fields,
    remote_request_schema,
    required_paths,
    set_path,
)
from app.modules.ocr.services.extract import (
    CANONICAL_FIELDS,
    FIELD_ANCHORS,
    REQUIRED_FIELDS,
    ExtractionResult,
    extract_fields,
)
from app.modules.ocr.services.preprocess import (
    PreprocessError,
    prepare_file_for_remote,
    prepare_raster_for_remote,
)
from app.modules.ocr.services.recognize import (
    RecognitionResult,
    plan_remote_pdf,
    recognize,
    sniff_kind,
)
from app.modules.ocr.services.storage import build_storage_key, get_document_store

logger = logging.getLogger(__name__)

# Bumped whenever extraction rules change so old rows are identifiable.
EXTRACTION_VERSION = "2.0.0"


# ---------------------------------------------------------------------------
# Default templates (seeded on first use; editable in DB later)
# ---------------------------------------------------------------------------

DEFAULT_PROFILES: dict[str, dict[str, Any]] = {
    "hospital_bill": {
        "doc_type": "hospital_bill",
        "active_fields": CANONICAL_FIELDS,
        "required_fields": REQUIRED_FIELDS,
        "field_patterns": FIELD_ANCHORS,
        "issuer_signature": ["hospital", "clinic", "pharmacy", "diagnostic", "lab"],
        "table_header_tokens": ["sn", "description", "particulars", "qty", "rate", "amount"],
        "arithmetic_rules": {
            "line_sum": "sum(items.amount) == sub_total",
            "total": "sub_total - discount + vat == total",
            "vat": "vat == taxable * 0.13",
        },
    },
    "prescription": {
        "doc_type": "prescription",
        "active_fields": [
            "patient_name",
            "patient_id",
            "bill_date_ad",
            "bill_date_bs",
            "bill_no",
            "doctor_name",
            "issuer_name",
        ],
        "required_fields": ["patient_name", "doctor_name"],
        "field_patterns": FIELD_ANCHORS,
        "issuer_signature": ["clinic", "hospital", "pharmacy", "medical"],
        "table_header_tokens": ["drug", "dosage", "frequency", "qty"],
        "arithmetic_rules": {},
    },
}


def _default_profile_seed(entity_type: str) -> dict[str, Any] | None:
    """Default profile values for an entity type (remote_schema included)."""
    if entity_type not in ENTITY_TYPES:
        return None
    base = DEFAULT_PROFILES.get(entity_type)
    if base is not None:
        seed = dict(base)
    else:
        seed = {
            "doc_type": entity_type,
            "active_fields": list(CANONICAL_FIELDS),
            "required_fields": required_paths(entity_type),
            "field_patterns": FIELD_ANCHORS,
            "issuer_signature": [],
            "table_header_tokens": [],
            "arithmetic_rules": {},
        }
    seed["remote_schema"] = remote_request_schema(entity_type)
    return seed


def _validate_entity_type(entity_type: str | None) -> str:
    value = (entity_type or "").strip().lower()
    if not value:
        raise ValueError("entity_type is required")
    if value not in ENTITY_TYPES:
        raise ValueError(
            f"Unknown entity_type '{entity_type}'. Allowed: {', '.join(KNOWN_ENTITY_TYPES)}"
        )
    return value


class OCRProcessingError(Exception):
    """A document-level failure that should be reported, not raised as a 500."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def _as_decoded(value: Any) -> Any:
    """JSONB/ARRAY columns are already python objects; decode only stray text."""
    if isinstance(value, (str, bytes, bytearray)):
        try:
            return json.loads(value)
        except (json.JSONDecodeError, TypeError):
            return value
    return value


def _slug(value: str | None) -> str | None:
    if not value:
        return None
    text = re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")
    return text or None


def _iso_date(value: Any) -> date | None:
    if not value:
        return None
    text = str(value).strip()
    for fmt in ("%Y-%m-%d", "%Y/%m/%d", "%d-%m-%Y", "%d/%m/%Y", "%Y.%m.%d"):
        try:
            return datetime.strptime(text[:10], fmt).date()
        except ValueError:
            continue
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# ---------------------------------------------------------------------------
# Profile (template) helpers
# ---------------------------------------------------------------------------

# Bumped when the seeded default templates change shape; existing seeds with a
# lower version are refreshed in place instead of being duplicated.
DEFAULT_PROFILE_VERSION = 3


async def get_profile_for_entity(
    repo: OcrProfileRepository,
    entity_type: str,
    tenant_service_id: UUID | None = None,
) -> OcrProfile:
    """Return the active profile for an entity type, seeding defaults if absent."""
    profile = await repo.get_by_entity_type(entity_type, tenant_service_id)
    seed = _default_profile_seed(entity_type)

    if profile is not None:
        # Legacy seed rows (created before the template shape existed) are
        # upgraded in place so the API never reports a stale field list.
        if (
            seed is not None
            and profile.name == f"{entity_type}_default"
            and profile.tenant_service_id is None
            and (profile.version or 1) < DEFAULT_PROFILE_VERSION
        ):
            refreshed = await repo.update(
                profile.id,
                {
                    "active_fields": list(seed["active_fields"]),
                    "field_patterns": seed["field_patterns"],
                    "doc_type": seed.get("doc_type"),
                    "required_fields": seed.get("required_fields"),
                    "issuer_signature": seed.get("issuer_signature"),
                    "table_header_tokens": seed.get("table_header_tokens"),
                    "arithmetic_rules": seed.get("arithmetic_rules"),
                    "remote_schema": seed.get("remote_schema"),
                    "version": DEFAULT_PROFILE_VERSION,
                },
            )
            if refreshed is not None:
                return refreshed
        return profile

    if seed is None:
        seed = {
            "doc_type": entity_type,
            "active_fields": list(CANONICAL_FIELDS),
            "required_fields": REQUIRED_FIELDS,
            "field_patterns": FIELD_ANCHORS,
            "issuer_signature": [],
            "table_header_tokens": [],
            "arithmetic_rules": {},
            "remote_schema": None,
        }
    return await repo.create(
        name=f"{entity_type}_default",
        entity_type=entity_type,
        active_fields=list(seed["active_fields"]),
        field_patterns=seed["field_patterns"],
        tenant_service_id=tenant_service_id,
        doc_type=seed.get("doc_type"),
        required_fields=seed.get("required_fields"),
        issuer_signature=seed.get("issuer_signature"),
        table_header_tokens=seed.get("table_header_tokens"),
        arithmetic_rules=seed.get("arithmetic_rules"),
        remote_schema=seed.get("remote_schema"),
        version=DEFAULT_PROFILE_VERSION if entity_type in ENTITY_TYPES else 1,
    )


def _profile_response(profile: OcrProfile) -> OCRProfileResponse:
    return OCRProfileResponse(
        id=profile.id,
        name=profile.name,
        entity_type=profile.entity_type,
        doc_type=profile.doc_type,
        active_fields=_as_decoded(profile.active_fields) or [],
        field_patterns=_as_decoded(profile.field_patterns) or {},
        required_fields=_as_decoded(profile.required_fields) or [],
        remote_schema=_as_decoded(profile.remote_schema),
        version=profile.version,
        tenant_service_id=profile.tenant_service_id,
        is_active=profile.is_active,
        created_at=str(profile.created_at) if profile.created_at else None,
    )


# ---------------------------------------------------------------------------
# Upload validation
# ---------------------------------------------------------------------------

def _validate_upload(filename: str, data: bytes) -> str:
    """Reject bad uploads early. Returns the sniffed kind."""
    max_bytes = settings.OCR_MAX_FILE_MB * 1024 * 1024
    if not data:
        raise OCRProcessingError("empty_file", "File is empty")
    if len(data) > max_bytes:
        raise OCRProcessingError(
            "too_large", f"File exceeds {settings.OCR_MAX_FILE_MB}MB limit"
        )
    kind = sniff_kind(data)
    if kind is None:
        raise OCRProcessingError(
            "unsupported_type",
            f"Unsupported file for '{filename}': only PDF and image files are accepted",
        )
    return kind


# ---------------------------------------------------------------------------
# Service
# ---------------------------------------------------------------------------

class OcrService:
    """Main OCR service handling business logic."""

    def __init__(self, db: AsyncSession):
        self.db = db
        self.profile_repo = OcrProfileRepository(db)
        self.result_repo = OcrResultRepository(db)
        self.job_repo = OcrJobRepository(db)

    # ------------------------------------------------------------------
    # Profiles
    # ------------------------------------------------------------------
    async def create_profile(self, request: OCRProfileCreateRequest) -> OCRProfileResponse:
        entity_type = _validate_entity_type(request.entity_type)
        remote_schema = _as_decoded(request.remote_schema)
        if request.remote_schema is not None and not isinstance(remote_schema, dict):
            raise ValueError("remote_schema must be a JSON object")
        if remote_schema is None:
            remote_schema = remote_request_schema(entity_type)
        profile = await self.profile_repo.create(
            name=request.name,
            entity_type=entity_type,
            active_fields=_as_decoded(request.active_fields) or [],
            field_patterns=_as_decoded(request.field_patterns) or {},
            tenant_service_id=request.tenant_service_id,
            doc_type=request.doc_type or entity_type,
            required_fields=_as_decoded(request.required_fields),
            issuer_signature=_as_decoded(request.issuer_signature),
            table_header_tokens=_as_decoded(request.table_header_tokens),
            arithmetic_rules=_as_decoded(request.arithmetic_rules),
            remote_schema=remote_schema,
        )
        return _profile_response(profile)

    async def get_profile(self, entity_type: str) -> OCRProfileResponse | None:
        # Seeding/upgrading lives in one place so a GET can never report a
        # stale template shape that processing would not actually use.
        entity_type = _validate_entity_type(entity_type)
        profile = await get_profile_for_entity(self.profile_repo, entity_type)
        return _profile_response(profile) if profile else None

    async def list_profiles(self, entity_type: str | None = None) -> list[OCRProfileResponse]:
        if entity_type:
            entity_type = _validate_entity_type(entity_type)
            await get_profile_for_entity(self.profile_repo, entity_type)
        else:
            for known in KNOWN_ENTITY_TYPES:
                await get_profile_for_entity(self.profile_repo, known)
        profiles = await self.profile_repo.list_all(entity_type)
        return [_profile_response(p) for p in profiles]

    async def update_profile(
        self, profile_id: UUID, request: OCRProfileUpdateRequest
    ) -> OCRProfileResponse | None:
        data: dict[str, Any] = {}
        for name in (
            "name",
            "doc_type",
            "active_fields",
            "field_patterns",
            "required_fields",
            "issuer_signature",
            "table_header_tokens",
            "arithmetic_rules",
            "remote_schema",
        ):
            value = getattr(request, name, None)
            if value is not None:
                decoded = _as_decoded(value)
                if name == "remote_schema" and not isinstance(decoded, dict):
                    raise ValueError("remote_schema must be a JSON object")
                data[name] = decoded
        if request.is_active is not None:
            data["is_active"] = request.is_active
        if not data:
            return self.get_profile_by_id(profile_id)
        data["version"] = OcrProfile.version + 1
        profile = await self.profile_repo.update(profile_id, data)
        return _profile_response(profile) if profile else None

    async def get_profile_by_id(self, profile_id: UUID) -> OCRProfileResponse | None:
        profile = await self.profile_repo.get_by_id(profile_id)
        return _profile_response(profile) if profile else None

    # ------------------------------------------------------------------
    # Batch / single upload (identical code path: batch is a loop)
    # ------------------------------------------------------------------
    async def process_documents(
        self,
        documents: list[tuple[str, bytes]],
        *,
        entity_type: str,
        sync: bool = True,
        tenant_service_id: UUID | None = None,
        reprocess: bool = False,
    ) -> dict[str, Any]:
        entity_type = _validate_entity_type(entity_type)
        batch_id = generate_uuid7()
        profile = await get_profile_for_entity(self.profile_repo, entity_type, tenant_service_id)

        # Sequential on purpose: OCR is CPU-bound, parallelism only adds thrash.
        results = []
        for filename, data in documents:
            results.append(
                await self._process_document(
                    filename=filename,
                    data=data,
                    entity_type=entity_type,
                    profile=profile,
                    batch_id=batch_id,
                    sync=sync,
                    tenant_service_id=tenant_service_id,
                    reprocess=reprocess,
                )
            )

        return {
            "batch_id": str(batch_id),
            "entity_type": entity_type,
            "sync": sync,
            "total_files": len(documents),
            "results": results,
            "summary": {
                "completed": sum(1 for r in results if r["status"] == "completed"),
                "pending": sum(1 for r in results if r["status"] == "pending"),
                "rejected": sum(1 for r in results if r["status"] == "rejected"),
                "duplicate": sum(1 for r in results if r["status"] == "duplicate"),
            },
        }

    async def _process_document(
        self,
        *,
        filename: str,
        data: bytes,
        entity_type: str,
        profile: OcrProfile,
        batch_id: UUID,
        sync: bool,
        tenant_service_id: UUID | None,
        reprocess: bool,
    ) -> dict[str, Any]:
        document_id = str(generate_uuid7())

        # ---- validate + dedupe -------------------------------------------
        try:
            _validate_upload(filename, data)
        except OCRProcessingError as exc:
            return self._rejected(filename, exc.code, exc.message)

        file_hash = _sha256(data)
        if not reprocess:
            existing = await self.result_repo.get_by_hash(file_hash, entity_type, tenant_service_id)
            if existing is not None:
                return self._outcome_from_result(existing, status="duplicate", source_file=filename)

        # ---- persist original --------------------------------------------
        storage_key = build_storage_key(document_id, filename)
        try:
            get_document_store().put(storage_key, data)
        except Exception as exc:  # storage failure must not 500 the batch
            logger.exception("Failed to store upload %s", filename)
            return self._rejected(filename, "storage_error", f"Could not store file: {exc}")

        result = await self.result_repo.create(
            document_id=document_id,
            entity_type=entity_type,
            tenant_service_id=tenant_service_id,
            source_file=filename,
            file_hash=file_hash,
            file_path=storage_key,
            doc_type=profile.doc_type or entity_type,
            template_id=profile.id,
            extraction_version=EXTRACTION_VERSION,
            validation_status=ValidationStatus.PENDING,
            extracted_data={},
            field_confidence={},
        )
        job = await self.job_repo.create(
            source_file=filename,
            entity_type=entity_type,
            tenant_service_id=tenant_service_id,
            batch_id=batch_id,
            document_id=document_id,
        )

        # ---- sync path ----------------------------------------------------
        if sync:
            try:
                await self._run_pipeline(
                    job_id=job.id,
                    result_id=result.id,
                    data=data,
                    profile=profile,
                    entity_type=entity_type,
                )
            except OCRProcessingError as exc:
                await self.job_repo.update_status(
                    job.id, OcrJobStatus.FAILED.value, 0, error_message=exc.message
                )
                refreshed = await self.result_repo.get_by_id(result.id)
                return self._rejected(filename, exc.code, exc.message, result=refreshed)
            refreshed = await self.result_repo.get_by_id(result.id)
            return self._outcome_from_result(
                refreshed or result, status="completed", source_file=filename, job_id=job.id
            )

        # ---- background path ---------------------------------------------
        await self.job_repo.update_status(job.id, OcrJobStatus.PENDING.value, 0, stage="queued")
        return {
            "document_id": document_id,
            "result_id": str(result.id),
            "source_file": filename,
            "entity_type": entity_type,
            "job_id": str(job.id),
            "status": "pending",
            "error": None,
            "extracted_fields": {},
            "overall_confidence": None,
            "validation_status": ValidationStatus.PENDING.value,
            "flags": [],
        }

    # ------------------------------------------------------------------
    # Pipeline
    # ------------------------------------------------------------------
    async def _run_pipeline(
        self,
        *,
        job_id: UUID,
        result_id: UUID,
        data: bytes,
        profile: OcrProfile,
        entity_type: str,
    ) -> None:
        engine = (settings.OCR_ENGINE or "auto").strip().lower()
        if engine == "remote":
            await self.job_repo.update_status(job_id, OcrJobStatus.RUNNING.value, 10, stage="preprocess")
            artifact = await self._extract_remote_artifact(data, entity_type, profile)
            await self.job_repo.update_status(job_id, OcrJobStatus.RUNNING.value, 75, stage="normalize")
            result = self._canonicalize_remote_artifact(artifact, entity_type)
            if result.get("unmapped"):
                artifact["unmapped"] = result["unmapped"]
            await self.job_repo.update_status(job_id, OcrJobStatus.RUNNING.value, 90, stage="validate")
            await self._persist_canonical(
                result_id=result_id,
                profile=profile,
                entity_type=entity_type,
                doc=result["doc"],
                outcome=result["outcome"],
                raw_ocr_data=artifact,
                page_count=result["page_count"],
                detected_type=result["detected_type"],
                extra_meta={"engine": "remote", "unmapped": result.get("unmapped", {})},
            )
            await self.job_repo.update_status(
                job_id, OcrJobStatus.COMPLETED.value, 100, stage="done", result_id=result_id
            )
            return

        await self.job_repo.update_status(job_id, OcrJobStatus.RUNNING.value, 5, stage="recognize")

        # Recognition may be CPU-bound; keep it off the event loop.
        try:
            recognition = await anyio.to_thread.run_sync(recognize, data)
        except ValueError as exc:
            raise OCRProcessingError("ocr_failed", str(exc)) from exc

        await self.job_repo.update_status(job_id, OcrJobStatus.RUNNING.value, 60, stage="extract")
        extraction = extract_fields(recognition)

        # Optional local-LLM pass (free-text fields only, grounded).
        llm_result = await llm_extract.fill_missing_fields(recognition, extraction)
        if llm_result.values:
            for name, value in llm_result.values.items():
                field_obj = extraction.fields.get(name)
                if field_obj is None:
                    extraction.fields[name] = llm_extract_field(name, value, recognition)
                else:
                    field_obj.value = value
                    field_obj.raw = value
                    field_obj.layer = "llm"

        await self.job_repo.update_status(job_id, OcrJobStatus.RUNNING.value, 80, stage="validate")
        legacy_outcome = validate.validate(extraction, recognition, llm_agreement=llm_result.agreement)
        doc = from_legacy_extraction(extraction, entity_type)
        field_conf = {
            legacy_field_to_path(name): conf
            for name, conf in legacy_outcome.field_confidence.items()
            if conf and legacy_field_to_path(name)
        }
        for idx, item in enumerate(doc.get("line_items") or []):
            for key, value in item.items():
                if value not in (None, "", []):
                    field_conf.setdefault(f"line_items.{idx}.{key}", 0.7)
        outcome = validate.validate_document(
            doc,
            entity_type=entity_type,
            field_confidence=field_conf,
            default_confidence=0.5,
            requested_entity_type=entity_type,
        )
        self._merge_legacy_validation(outcome, legacy_outcome)

        await self._persist_canonical(
            result_id=result_id,
            profile=profile,
            entity_type=entity_type,
            doc=doc,
            outcome=outcome,
            raw_ocr_data={
                "recognition": recognition.to_dict(),
                "extraction_debug": extraction.debug,
                "llm": llm_result.to_dict(),
            },
            page_count=recognition.page_count,
            detected_type=doc.get("document_type") or entity_type,
            extra_meta={
                "engine": recognition.engine,
                "fields": {name: f.to_dict() for name, f in extraction.fields.items()},
                "items": extraction.items,
            },
        )
        await self.job_repo.update_status(
            job_id, OcrJobStatus.COMPLETED.value, 100, stage="done", result_id=result_id
        )

    @staticmethod
    def _merge_legacy_validation(
        outcome: validate.ValidationOutcome,
        legacy: validate.ValidationOutcome,
    ) -> None:
        existing = {(f.get("code"), tuple(f.get("fields") or [])) for f in outcome.flags}
        hard_codes = {"missing_fields", "low_confidence"}
        for flag in legacy.flags:
            mapped_fields = [
                legacy_field_to_path(str(f)) if str(f) != "bill_date_ad|bill_date_bs"
                else "bill.date_ad|bill.date_bs"
                for f in (flag.get("fields") or [])
            ]
            key = (flag.get("code"), tuple(mapped_fields))
            if key in existing or (flag.get("code"), tuple(flag.get("fields") or [])) in existing:
                continue
            outcome.flags.append({
                "code": flag.get("code") or "validation_flag",
                "detail": flag.get("detail") or "",
                "fields": mapped_fields,
            })
            existing.add(key)
            if flag.get("code") not in hard_codes:
                outcome.is_valid = False
            outcome.needs_review = True
        if not outcome.checks and legacy.checks:
            outcome.checks = legacy.checks
        if outcome.overall_confidence is None:
            outcome.overall_confidence = legacy.overall_confidence

    def _remote_template(self, profile: OcrProfile | None, entity_type: str) -> dict[str, Any]:
        schema = _as_decoded(profile.remote_schema) if profile is not None else None
        if isinstance(schema, dict) and schema:
            return schema
        return remote_request_schema(entity_type)

    async def _extract_remote_artifact(
        self,
        data: bytes,
        entity_type: str,
        profile: OcrProfile | None,
    ) -> dict[str, Any]:
        """Preprocess + call the remote extraction service; returns persisted raw artifact."""
        template = self._remote_template(profile, entity_type)
        try:
            kind = sniff_kind(data)
        except Exception:
            kind = None
        if kind is None:
            raise OCRProcessingError(
                "unsupported_type", "Unsupported file: only PDF and image files are accepted"
            )

        text_pages: list[dict[str, Any]] = []
        images: list[dict[str, Any]] = []
        preprocess_errors: list[dict[str, Any]] = []
        page_count = 0
        truncated = False

        if kind == "pdf":
            try:
                plan = await anyio.to_thread.run_sync(plan_remote_pdf, data)
            except ValueError as exc:
                raise OCRProcessingError("ocr_failed", str(exc)) from exc
            text_pages = [p.to_dict() for p in plan.text_pages]
            page_count = len(plan.text_pages) + len(plan.raster_pages)
            truncated = plan.truncated
            for page_no, img, width, height in plan.raster_pages:
                try:
                    prepared, encoded, filename, mime = await anyio.to_thread.run_sync(
                        prepare_raster_for_remote, img
                    )
                except PreprocessError as exc:
                    preprocess_errors.append({
                        "page_no": page_no,
                        "code": exc.code,
                        "message": exc.message,
                    })
                    continue
                except Exception as exc:
                    preprocess_errors.append({
                        "page_no": page_no,
                        "code": "preprocess_failed",
                        "message": f"Could not preprocess page: {type(exc).__name__}",
                    })
                    continue
                images.append({
                    "page_no": page_no,
                    "data": encoded,
                    "filename": filename,
                    "mime_type": mime,
                    "image_meta": prepared.to_dict(),
                    "flags": prepared.flags,
                })
        else:
            page_count = 1
            try:
                prepared, encoded, filename, mime = await anyio.to_thread.run_sync(
                    prepare_file_for_remote, data
                )
            except PreprocessError as exc:
                raise OCRProcessingError(exc.code, exc.message) from exc
            except Exception as exc:
                raise OCRProcessingError(
                    "preprocess_failed", f"Could not preprocess image: {type(exc).__name__}"
                ) from exc
            images.append({
                "page_no": 0,
                "data": encoded,
                "filename": filename,
                "mime_type": mime,
                "image_meta": prepared.to_dict(),
                "flags": prepared.flags,
            })

        if not images and not text_pages:
            first = preprocess_errors[0] if preprocess_errors else {}
            raise OCRProcessingError(
                first.get("code", "preprocess_failed"),
                first.get("message", "No processable pages in document"),
            )

        remote_result = None
        if images:
            try:
                remote_result = await remote_extract.extract_batch(
                    images=images,
                    fields=template,
                    lang=settings.OCR_LANG,
                )
            except remote_extract.RemoteExtractionError as exc:
                raise OCRProcessingError(exc.code, exc.message) from exc

        artifact: dict[str, Any] = {
            "engine": "remote",
            "remote": remote_result.to_dict() if remote_result else None,
            "pdf_text_pages": text_pages,
            "remote_schema": template,
            "preprocess_errors": preprocess_errors,
            "page_count": page_count,
            "truncated": truncated,
        }
        if remote_result is not None:
            artifact["elapsed_ms"] = remote_result.elapsed_ms
        return artifact

    def _canonicalize_remote_artifact(
        self,
        artifact: dict[str, Any],
        entity_type: str,
    ) -> dict[str, Any]:
        """Normalise persisted remote + text-page artifacts into one canonical document."""
        remote_payload = _as_decoded(artifact.get("remote"))
        remote_result = (
            remote_extract.RemoteExtractionResult.from_dict(remote_payload)
            if isinstance(remote_payload, dict)
            else remote_extract.RemoteExtractionResult(pages=[])
        )
        text_payload = artifact.get("pdf_text_pages") or []
        text_recognition = RecognitionResult.from_dict({
            "pages": text_payload,
            "engine": "pdf_text",
            "elapsed_ms": {},
            "page_count": len(text_payload),
            "truncated": bool(artifact.get("truncated", False)),
        })

        page_docs: dict[int, dict[str, Any]] = {}
        page_flags: list[dict[str, Any]] = []
        unmapped: dict[str, Any] = {}
        remote_page_count = 0

        for rp in remote_result.pages:
            for flag in rp.flags or []:
                if isinstance(flag, dict):
                    page_flags.append({
                        "code": flag.get("code", "image_quality"),
                        "detail": flag.get("detail", ""),
                        "fields": flag.get("fields") or [],
                    })
            if rp.error:
                page_flags.append({
                    "code": rp.error.get("code", "remote_page_failed"),
                    "detail": rp.error.get("message", f"Remote extraction failed for page {rp.page_no}"),
                    "fields": [],
                })
                continue
            norm = normalize_remote_fields(rp.raw_fields or {}, requested_entity_type=entity_type)
            page_docs[rp.page_no] = norm.doc
            remote_page_count += 1
            for path, value in norm.unmapped.items():
                unmapped[f"page_{rp.page_no}.{path}"] = value

        for err in artifact.get("preprocess_errors") or []:
            if isinstance(err, dict) and err.get("page_no") is not None:
                page_flags.append({
                    "code": err.get("code", "preprocess_failed"),
                    "detail": err.get("message", "Image preprocessing failed"),
                    "fields": [],
                })

        # Digital PDF text pages are extracted locally (exact text, confidence 1.0).
        text_docs: list[dict[str, Any]] = []
        for page_artifact in text_recognition.pages:
            page_recog = RecognitionResult(
                pages=[page_artifact],
                engine="pdf_text",
                elapsed_ms={},
                page_count=1,
            )
            extraction = extract_fields(page_recog)
            page_doc = from_legacy_extraction(extraction, entity_type)
            page_doc["document_type"] = None if entity_type == "auto" else entity_type
            page_docs[page_artifact.page_no] = page_doc
            text_docs.append(page_doc)

        if not page_docs:
            raise OCRProcessingError(
                "remote_extraction_failed", "Remote extraction produced no usable pages"
            )

        ordered_docs = [page_docs[no] for no in sorted(page_docs)]
        merged, conflicts = merge_documents(ordered_docs)
        if not merged.get("document_type") and entity_type != "auto":
            merged["document_type"] = entity_type
        for conflict in conflicts:
            path = conflict.get("path") or "document"
            page_flags.append({
                "code": "merge_conflict",
                "detail": f"{path} differs across pages: {conflict.get('values')}",
                "fields": [path],
            })

        remote_conf = float(getattr(settings, "OCR_REMOTE_FIELD_CONFIDENCE", 0.8))
        default_conf = remote_conf if remote_page_count > 0 else 1.0
        # Text-layer fields keep confidence 1.0 even when merged with remote pages.
        text_scalar_paths: set[str] = set()
        text_list_items: set[tuple[str, str]] = set()
        for tdoc in text_docs:
            for path, value in flatten_document(tdoc).items():
                if value in (None, "", []):
                    continue
                parts = path.split(".")
                if parts[0] in LIST_ITEM_FIELDS and len(parts) >= 3 and parts[1].isdigit():
                    items = tdoc.get(parts[0]) or []
                    idx = int(parts[1])
                    if idx < len(items) and isinstance(items[idx], dict):
                        text_list_items.add((
                            parts[0],
                            json.dumps(items[idx], sort_keys=True, ensure_ascii=False, default=str),
                        ))
                elif parts[0] not in LIST_ITEM_FIELDS:
                    text_scalar_paths.add(path)
        conf_map: dict[str, float] = {}
        for path, value in flatten_document(merged).items():
            if value in (None, "", []):
                continue
            parts = path.split(".")
            if parts[0] in LIST_ITEM_FIELDS and len(parts) >= 3 and parts[1].isdigit():
                items = merged.get(parts[0]) or []
                idx = int(parts[1])
                is_text_item = False
                if idx < len(items) and isinstance(items[idx], dict):
                    is_text_item = (
                        parts[0],
                        json.dumps(items[idx], sort_keys=True, ensure_ascii=False, default=str),
                    ) in text_list_items
                conf_map[path] = 1.0 if is_text_item else default_conf
            elif path in text_scalar_paths:
                conf_map[path] = 1.0
            else:
                conf_map[path] = default_conf
        outcome = validate.validate_document(
            merged,
            entity_type=entity_type,
            field_confidence=conf_map,
            default_confidence=default_conf,
            page_flags=page_flags,
            requested_entity_type=entity_type,
        )
        detected = merged.get("document_type")
        if not detected and entity_type != "auto":
            detected = entity_type
        return {
            "doc": merged,
            "outcome": outcome,
            "page_count": int(artifact.get("page_count") or len(page_docs)),
            "detected_type": detected,
            "unmapped": unmapped,
        }

    async def _persist_canonical(
        self,
        *,
        result_id: UUID,
        profile: OcrProfile,
        entity_type: str,
        doc: dict[str, Any],
        outcome: validate.ValidationOutcome,
        raw_ocr_data: dict[str, Any],
        page_count: int,
        detected_type: str | None,
        extra_meta: dict[str, Any] | None = None,
    ) -> None:
        meta = self._search_values(doc)
        extraction_meta = {
            "version": EXTRACTION_VERSION,
            "document": doc,
            "fields": flatten_document(doc),
            "validation": outcome.to_dict(),
        }
        if extra_meta:
            extraction_meta.update(extra_meta)
        doc_type = (
            detected_type
            or doc.get("document_type")
            or profile.doc_type
            or profile.entity_type
            or entity_type
        )
        await self.result_repo.update(
            result_id,
            {
                "extracted_data": doc,
                "field_confidence": outcome.field_confidence,
                "flags": outcome.flags,
                "raw_ocr_data": raw_ocr_data,
                "extraction_meta": extraction_meta,
                "validation_status": (
                    ValidationStatus.NEEDS_REVIEW if outcome.needs_review else ValidationStatus.VALID
                ),
                "overall_confidence": outcome.overall_confidence,
                "page_count": page_count,
                "doc_type": doc_type,
                "issuer_name": meta["issuer_name"],
                "issuer_pan": meta["issuer_pan"],
                "patient_name": meta["patient_name"],
                "patient_id": meta["patient_id"],
                "bill_no": meta["bill_no"],
                "bill_date_ad": _iso_date(meta["bill_date_ad"]),
                "bill_date_bs": meta["bill_date_bs"],
                "total": meta["total"],
                "issuer_key": _slug(meta["issuer_name"]),
                "processed_at": datetime.now(timezone.utc),
            },
        )

    @staticmethod
    def _search_values(doc: dict[str, Any]) -> dict[str, Any]:
        from app.modules.ocr.services.document_schema import parse_number

        def _text(value: Any) -> str | None:
            if value in (None, "") or isinstance(value, (dict, list)):
                return None
            text = str(value).strip()
            return text or None

        facility = doc.get("facility") or {}
        bill = doc.get("bill") or {}
        patient = doc.get("patient") or {}
        financials = doc.get("financials") or {}
        issuer_name = _text(facility.get("name"))
        bill_date_ad = _text(bill.get("date_ad") or bill.get("date"))
        total = parse_number(financials.get("grand_total"))
        return {
            "issuer_name": issuer_name,
            "issuer_pan": _text(facility.get("pan_vat_registration")),
            "patient_name": _text(patient.get("name")),
            "patient_id": _text(bill.get("encounter_or_patient_id") or patient.get("other_ids")),
            "bill_no": _text(bill.get("number")),
            "bill_date_ad": bill_date_ad,
            "bill_date_bs": _text(bill.get("date_bs")),
            "total": total,
        }

    # ------------------------------------------------------------------
    # Reprocess (recognition artifact reused — no OCR)
    # ------------------------------------------------------------------
    async def reprocess(self, result_id: UUID) -> OCRResultDetailResponse | None:
        result = await self.result_repo.get_by_id(result_id)
        if result is None:
            return None

        raw = _as_decoded(result.raw_ocr_data) or {}
        profile = (
            await self.profile_repo.get_by_id(result.template_id)
            if result.template_id
            else None
        ) or await get_profile_for_entity(self.profile_repo, result.entity_type)

        # ---- remote artifact path (no network when raw payload is stored) ----
        is_remote_artifact = raw.get("engine") == "remote" or raw.get("remote") is not None
        if is_remote_artifact:
            artifact = dict(raw)
            if artifact.get("remote") is None and not artifact.get("pdf_text_pages") and result.file_path:
                data = get_document_store().get(result.file_path)
                artifact = await self._extract_remote_artifact(data, result.entity_type, profile)
            elif artifact.get("remote") is None and not artifact.get("pdf_text_pages"):
                raise ValueError("Nothing to reprocess: no stored remote artifact and no file")
            canonical = self._canonicalize_remote_artifact(artifact, result.entity_type)
            if canonical.get("unmapped"):
                artifact["unmapped"] = canonical["unmapped"]
            await self._persist_canonical(
                result_id=result.id,
                profile=profile,
                entity_type=result.entity_type,
                doc=canonical["doc"],
                outcome=canonical["outcome"],
                raw_ocr_data=artifact,
                page_count=canonical["page_count"],
                detected_type=canonical["detected_type"],
                extra_meta={"engine": "remote", "unmapped": canonical.get("unmapped", {})},
            )
            refreshed = await self.result_repo.get_by_id(result.id)
            return self._detail_from_result(refreshed) if refreshed else None

        # ---- local recognition artifact path ---------------------------------
        recognition_payload = raw.get("recognition")
        if not recognition_payload and result.file_path:
            data = get_document_store().get(result.file_path)
            engine = (settings.OCR_ENGINE or "auto").strip().lower()
            if engine == "remote":
                artifact = await self._extract_remote_artifact(data, result.entity_type, profile)
                canonical = self._canonicalize_remote_artifact(artifact, result.entity_type)
                if canonical.get("unmapped"):
                    artifact["unmapped"] = canonical["unmapped"]
                await self._persist_canonical(
                    result_id=result.id,
                    profile=profile,
                    entity_type=result.entity_type,
                    doc=canonical["doc"],
                    outcome=canonical["outcome"],
                    raw_ocr_data=artifact,
                    page_count=canonical["page_count"],
                    detected_type=canonical["detected_type"],
                    extra_meta={"engine": "remote", "unmapped": canonical.get("unmapped", {})},
                )
                refreshed = await self.result_repo.get_by_id(result.id)
                return self._detail_from_result(refreshed) if refreshed else None
            recognition = await anyio.to_thread.run_sync(recognize, data)
        elif recognition_payload:
            recognition = RecognitionResult.from_dict(recognition_payload)
        else:
            raise ValueError("Nothing to reprocess: no stored artifact and no file")

        extraction = extract_fields(recognition)
        llm_result = await llm_extract.fill_missing_fields(recognition, extraction)
        if llm_result.values:
            for name, value in llm_result.values.items():
                extraction.fields[name] = llm_extract_field(name, value, recognition)
        legacy_outcome = validate.validate(extraction, recognition, llm_agreement=llm_result.agreement)
        doc = from_legacy_extraction(extraction, result.entity_type)
        field_conf = {
            legacy_field_to_path(name): conf
            for name, conf in legacy_outcome.field_confidence.items()
            if conf and legacy_field_to_path(name)
        }
        for idx, item in enumerate(doc.get("line_items") or []):
            for key, value in item.items():
                if value not in (None, "", []):
                    field_conf.setdefault(f"line_items.{idx}.{key}", 0.7)
        outcome = validate.validate_document(
            doc,
            entity_type=result.entity_type,
            field_confidence=field_conf,
            default_confidence=0.5,
            requested_entity_type=result.entity_type,
        )
        self._merge_legacy_validation(outcome, legacy_outcome)
        await self._persist_canonical(
            result_id=result.id,
            profile=profile,
            entity_type=result.entity_type,
            doc=doc,
            outcome=outcome,
            raw_ocr_data={
                "recognition": recognition.to_dict(),
                "extraction_debug": extraction.debug,
                "llm": llm_result.to_dict(),
            },
            page_count=recognition.page_count,
            detected_type=doc.get("document_type") or result.entity_type,
            extra_meta={
                "engine": recognition.engine,
                "fields": {name: f.to_dict() for name, f in extraction.fields.items()},
                "items": extraction.items,
            },
        )
        refreshed = await self.result_repo.get_by_id(result.id)
        return self._detail_from_result(refreshed) if refreshed else None

    # ------------------------------------------------------------------
    # Reads
    # ------------------------------------------------------------------
    async def get_result(self, result_id: UUID) -> OCRResultDetailResponse | None:
        result = await self.result_repo.get_by_id(result_id)
        return self._detail_from_result(result) if result else None

    async def get_result_by_document(
        self, document_id: str, entity_type: str
    ) -> OCRResultDetailResponse | None:
        result = await self.result_repo.get_by_document(document_id, entity_type)
        return self._detail_from_result(result) if result else None

    async def get_debug(self, result_id: UUID, recompute: bool = False) -> OCRDebugResponse | None:
        result = await self.result_repo.get_by_id(result_id)
        if result is None:
            return None
        raw = _as_decoded(result.raw_ocr_data) or {}
        meta = _as_decoded(result.extraction_meta) or {}
        is_remote = raw.get("engine") == "remote" or raw.get("remote") is not None

        if recompute:
            if is_remote:
                try:
                    canonical = self._canonicalize_remote_artifact(raw, result.entity_type)
                except OCRProcessingError as exc:
                    raise ValueError(exc.message) from exc
                return OCRDebugResponse(
                    document_id=result.document_id,
                    result_id=str(result.id),
                    recognition={"engine": "remote", "remote": raw.get("remote")},
                    extraction={
                        "document": canonical["doc"],
                        "fields": flatten_document(canonical["doc"]),
                        "items": [],
                    },
                    validation=canonical["outcome"].to_dict(),
                    recomputed=True,
                )
            recognition_payload = raw.get("recognition")
            if recognition_payload:
                recognition = RecognitionResult.from_dict(recognition_payload)
                extraction = extract_fields(recognition)
                doc = from_legacy_extraction(extraction, result.entity_type)
                outcome = validate.validate_document(
                    doc, entity_type=result.entity_type, default_confidence=0.5
                )
                return OCRDebugResponse(
                    document_id=result.document_id,
                    result_id=str(result.id),
                    recognition=recognition.to_dict(),
                    extraction={
                        "document": doc,
                        "fields": flatten_document(doc),
                        "items": extraction.items,
                    },
                    validation=outcome.to_dict(),
                    recomputed=True,
                )

        return OCRDebugResponse(
            document_id=result.document_id,
            result_id=str(result.id),
            recognition=(
                raw.get("recognition")
                if not is_remote
                else {"engine": "remote", "remote": raw.get("remote")}
            ),
            extraction={
                "document": meta.get("document"),
                "fields": meta.get("fields", {}),
                "items": [],
                "debug": raw.get("extraction_debug", {}),
            },
            validation=meta.get("validation", {}),
            recomputed=False,
        )

    async def list_results(
        self, filters: OCRSearchFilters, skip: int = 0, limit: int = 100
    ) -> dict[str, Any]:
        rows, total = await self.result_repo.list(
            entity_type=filters.entity_type,
            source_file=filters.source_file,
            validation_status=filters.validation_status,
            issuer_name=getattr(filters, "issuer_name", None),
            tenant_service_id=filters.tenant_service_id,
            search=getattr(filters, "search", None),
            skip=skip,
            limit=limit,
        )
        return {
            "items": [self._item_from_result(row) for row in rows],
            "total": total,
            "skip": skip,
            "limit": limit,
        }

    async def get_batch_status(self, batch_id: UUID) -> OCRBatchStatusResponse | None:
        jobs = await self.job_repo.list_by_batch(batch_id)
        if not jobs:
            return None
        counts: dict[str, int] = {}
        for job in jobs:
            status = job.status.value if hasattr(job.status, "value") else str(job.status)
            counts[status] = counts.get(status, 0) + 1
        done = counts.get("completed", 0) + counts.get("failed", 0)
        return OCRBatchStatusResponse(
            batch_id=str(batch_id),
            total=len(jobs),
            completed=counts.get("completed", 0),
            failed=counts.get("failed", 0),
            pending=counts.get("pending", 0) + counts.get("running", 0) + counts.get("processing", 0),
            progress=int(done / len(jobs) * 100) if jobs else 0,
            jobs=[
                {
                    "job_id": str(job.id),
                    "document_id": job.document_id,
                    "source_file": job.source_file,
                    "status": job.status.value if hasattr(job.status, "value") else str(job.status),
                    "stage": job.stage,
                    "progress": job.progress,
                    "error": job.error_message,
                }
                for job in jobs
            ],
        )

    # ------------------------------------------------------------------
    # Human review (feedback loop)
    # ------------------------------------------------------------------
    @staticmethod
    def _expanded_corrections(fields: dict[str, Any]) -> list[tuple[str, Any]]:
        out: list[tuple[str, Any]] = []
        for key, value in (fields or {}).items():
            if not isinstance(key, str):
                raise ValueError("Field paths must be strings")
            if "." in key:
                out.append((key, value))
            elif isinstance(value, dict):
                nested = flatten_document(value)
                for sub_path, sub_value in nested.items():
                    out.append((f"{key}.{sub_path}", sub_value))
            else:
                out.append((key, value))
        return out

    async def update_fields(
        self,
        result_id: UUID,
        fields: dict[str, Any],
        note: str | None = None,
    ) -> OCRResultDetailResponse | None:
        result = await self.result_repo.get_by_id(result_id)
        if result is None:
            return None

        current = _as_decoded(result.extracted_data) or {}
        if not isinstance(current, dict):
            current = {}
        review_trail = _as_decoded(result.reviewed_fields) or {}
        corrections = self._expanded_corrections(fields)
        if not corrections:
            raise ValueError("No canonical field paths supplied")

        corrected_paths: list[str] = []
        for path, value in corrections:
            if not is_valid_canonical_path(path):
                raise ValueError(
                    f"Unknown canonical field path '{path}'. "
                    "Use dotted canonical paths such as 'financials.grand_total' or 'line_items.0.amount'"
                )
            parts = path.split(".")
            if len(parts) == 3 and parts[0] in LIST_ITEM_FIELDS:
                idx = int(parts[1])
                items = current.get(parts[0]) or []
                if idx < 0 or idx >= len(items):
                    raise ValueError(f"Index out of range for {parts[0]}: {idx}")
            original = get_path(current, path)
            review_trail[path] = {"original": original, "corrected": value}
            if path in LIST_ITEM_FIELDS and isinstance(value, list):
                normalized = normalize_remote_fields(
                    {path: value}, requested_entity_type=result.entity_type
                )
                current[path] = normalized.doc[path]
            else:
                set_path(current, path, value)
            corrected_paths.append(path)

        confidence = dict(_as_decoded(result.field_confidence) or {})
        for path in corrected_paths:
            if path in LIST_ITEM_FIELDS and isinstance(current.get(path), list):
                for idx, item in enumerate(current.get(path) or []):
                    if isinstance(item, dict):
                        for key in item:
                            confidence[f"{path}.{idx}.{key}"] = 1.0
                confidence[path] = 1.0
            else:
                confidence[path] = 1.0

        outcome = validate.validate_document(
            current,
            entity_type=result.entity_type,
            field_confidence=confidence,
            default_confidence=float(getattr(settings, "OCR_REMOTE_FIELD_CONFIDENCE", 0.8)),
            requested_entity_type=result.entity_type,
        )
        outcome.needs_review = bool(outcome.flags)
        status = ValidationStatus.NEEDS_REVIEW if outcome.flags else ValidationStatus.VALID
        meta = _as_decoded(result.extraction_meta) or {}
        meta.update({
            "document": current,
            "fields": flatten_document(current),
            "validation": outcome.to_dict(),
        })
        search = self._search_values(current)
        await self.result_repo.update(
            result_id,
            {
                "extracted_data": current,
                "field_confidence": outcome.field_confidence,
                "reviewed_fields": review_trail,
                "review_note": note,
                "flags": outcome.flags,
                "extraction_meta": meta,
                "validation_status": status,
                "overall_confidence": outcome.overall_confidence,
                # keep the denormalised copies in sync so search stays correct
                "issuer_name": search["issuer_name"],
                "issuer_pan": search["issuer_pan"],
                "patient_name": search["patient_name"],
                "patient_id": search["patient_id"],
                "bill_no": search["bill_no"],
                "bill_date_ad": _iso_date(search["bill_date_ad"]),
                "bill_date_bs": search["bill_date_bs"],
                "total": search["total"],
                "issuer_key": _slug(search["issuer_name"]),
            },
        )
        if settings.OCR_EXPORT_FIXTURES:
            self._export_fixture(result, current, fields)

        refreshed = await self.result_repo.get_by_id(result_id)
        return self._detail_from_result(refreshed) if refreshed else None

    def _export_fixture(self, result: OcrResult, values: dict[str, Any], corrected: dict[str, Any]) -> None:
        """Append the corrected bill to the golden-set export (grows the test set)."""
        try:
            root = get_document_store().root  # type: ignore[attr-defined]
            path = root / "_fixtures" / "export.jsonl"
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as handle:
                handle.write(
                    json.dumps(
                        {
                            "document_id": result.document_id,
                            "file_hash": result.file_hash,
                            "source_file": result.source_file,
                            "file_path": result.file_path,
                            "corrected_fields": corrected,
                            "expected": values,
                        },
                        ensure_ascii=False,
                    )
                    + "\n"
                )
        except Exception:  # never fail a review save because of the export
            logger.exception("Could not export OCR fixture")

    # ------------------------------------------------------------------
    # Serialisation helpers
    # ------------------------------------------------------------------
    def _item_from_result(self, result: OcrResult) -> OCRResultItem:
        return OCRResultItem(
            id=str(result.id),
            document_id=result.document_id,
            entity_type=result.entity_type,
            doc_type=result.doc_type,
            source_file=result.source_file,
            issuer_name=result.issuer_name,
            patient_name=result.patient_name,
            bill_no=result.bill_no,
            total=result.total,
            bill_date_ad=result.bill_date_ad.isoformat() if result.bill_date_ad else None,
            bill_date_bs=result.bill_date_bs,
            overall_confidence=result.overall_confidence,
            validation_status=result.validation_status.value
            if hasattr(result.validation_status, "value")
            else str(result.validation_status),
            flags=_as_decoded(result.flags) or [],
            processed_at=result.processed_at.isoformat() if result.processed_at else None,
        )

    def _detail_from_result(self, result: OcrResult) -> OCRResultDetailResponse:
        return OCRResultDetailResponse(
            **self._item_from_result(result).model_dump(),
            extracted_fields=_as_decoded(result.extracted_data) or {},
            field_confidence=_as_decoded(result.field_confidence) or {},
            review_note=result.review_note,
            reviewed_fields=_as_decoded(result.reviewed_fields) or {},
            extraction_version=result.extraction_version,
            page_count=result.page_count,
            can_reprocess=bool(result.raw_ocr_data or result.file_path),
        )

    def _outcome_from_result(
        self, result: OcrResult, *, status: str, source_file: str, job_id: UUID | None = None
    ) -> dict[str, Any]:
        detail = self._detail_from_result(result)
        return {
            "document_id": result.document_id,
            "result_id": str(result.id),
            "source_file": source_file,
            "entity_type": result.entity_type,
            "job_id": str(job_id) if job_id else None,
            "status": status,
            "error": None,
            "extracted_fields": detail.extracted_fields,
            "overall_confidence": detail.overall_confidence,
            "validation_status": detail.validation_status,
            "flags": detail.flags,
        }

    @staticmethod
    def _rejected(
        filename: str, code: str, message: str, result: OcrResult | None = None
    ) -> dict[str, Any]:
        return {
            "document_id": result.document_id if result else None,
            "result_id": str(result.id) if result else None,
            "source_file": filename,
            "entity_type": None,
            "job_id": None,
            "status": "rejected",
            "error": {"code": code, "message": message},
            "extracted_fields": {},
            "overall_confidence": None,
            "validation_status": ValidationStatus.PENDING.value,
            "flags": [{"code": code, "detail": message}],
        }


def llm_extract_field(name: str, value: str, recognition: RecognitionResult):
    """Wrap an LLM value in the field container (kept out of extract.py on purpose)."""
    from app.modules.ocr.services.extract import ExtractedField

    return ExtractedField(
        name=name,
        value=value,
        raw=value,
        confidence=0.55,
        layer="llm",
        anchor="llm",
    )


# ---------------------------------------------------------------------------
# Background processing entry point
# ---------------------------------------------------------------------------

async def process_job_in_background(job_id: UUID, result_id: UUID, entity_type: str) -> None:
    """Run a queued job with its own session (request session is already closed)."""
    async with AsyncSessionLocal() as session:
        service = OcrService(session)
        job = await service.job_repo.get_by_id(job_id)
        if job is None:
            return
        result = await service.result_repo.get_by_id(result_id)
        if result is None or not result.file_path:
            await service.job_repo.update_status(
                job_id, OcrJobStatus.FAILED.value, 0, error_message="Stored file missing"
            )
            return
        try:
            data = get_document_store().get(result.file_path)
            profile = (
                await service.profile_repo.get_by_id(result.template_id)
                if result.template_id
                else None
            ) or await get_profile_for_entity(service.profile_repo, entity_type)
            await service._run_pipeline(
                job_id=job_id,
                result_id=result_id,
                data=data,
                profile=profile,
                entity_type=entity_type,
            )
        except OCRProcessingError as exc:
            await service.job_repo.update_status(
                job_id, OcrJobStatus.FAILED.value, 0, error_message=exc.message
            )
        except Exception as exc:  # never leave a job stuck in "running"
            logger.exception("Background OCR job %s failed", job_id)
            await service.job_repo.update_status(
                job_id, OcrJobStatus.FAILED.value, 0, error_message=f"{type(exc).__name__}: {exc}"
            )
