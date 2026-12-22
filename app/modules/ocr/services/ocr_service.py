"""OCR Service — pipeline orchestration.

    controller -> service -> [recognize -> extract -> (llm) -> validate] -> repository

Recognition is the only expensive step and it is stored with the result, so
re-processing a document (``/reprocess``) re-runs extraction only.

Layers live in sibling modules so each one can be reviewed and tuned alone:

* ``recognize.py``   bytes -> page artifact (PyMuPDF text layer, else OCR)
* ``extract.py``     page artifact -> canonical fields (anchors + table)
* ``llm_extract.py`` optional ollama pass for free-text gaps
* ``validate.py``    arithmetic checks, flags, composite confidence
* ``storage.py``     blob storage for the uploaded original
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import uuid
from datetime import date, datetime, timezone
from typing import Any, Iterable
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
from app.modules.ocr.services import llm_extract, validate
from app.modules.ocr.services.extract import (
    CANONICAL_FIELDS,
    FIELD_ANCHORS,
    REQUIRED_FIELDS,
    ExtractionResult,
    extract_fields,
)
from app.modules.ocr.services.recognize import (
    RecognitionResult,
    recognize,
    sniff_kind,
)
from app.modules.ocr.services.storage import build_storage_key, get_document_store

logger = logging.getLogger(__name__)

# Bumped whenever extraction rules change so old rows are identifiable.
EXTRACTION_VERSION = "1.1.0"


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
    try:
        return date.fromisoformat(str(value))
    except ValueError:
        return None


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# ---------------------------------------------------------------------------
# Profile (template) helpers
# ---------------------------------------------------------------------------

# Bumped when the seeded default templates change shape; existing seeds with a
# lower version are refreshed in place instead of being duplicated.
DEFAULT_PROFILE_VERSION = 2


async def get_profile_for_entity(
    repo: OcrProfileRepository,
    entity_type: str,
    tenant_service_id: UUID | None = None,
) -> OcrProfile:
    """Return the active profile for an entity type, seeding defaults if absent."""
    profile = await repo.get_by_entity_type(entity_type, tenant_service_id)
    seed = DEFAULT_PROFILES.get(entity_type)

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
                    "version": DEFAULT_PROFILE_VERSION,
                },
            )
            if refreshed is not None:
                return refreshed
        return profile


    if seed is None:
        seed = {
            "doc_type": entity_type,
            "active_fields": CANONICAL_FIELDS,
            "required_fields": REQUIRED_FIELDS,
            "field_patterns": FIELD_ANCHORS,
            "issuer_signature": [],
            "table_header_tokens": [],
            "arithmetic_rules": {},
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
        version=DEFAULT_PROFILE_VERSION if entity_type in DEFAULT_PROFILES else 1,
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
        profile = await self.profile_repo.create(
            name=request.name,
            entity_type=request.entity_type,
            active_fields=_as_decoded(request.active_fields) or [],
            field_patterns=_as_decoded(request.field_patterns) or {},
            tenant_service_id=request.tenant_service_id,
            doc_type=request.doc_type or request.entity_type,
            required_fields=_as_decoded(request.required_fields),
            issuer_signature=_as_decoded(request.issuer_signature),
            table_header_tokens=_as_decoded(request.table_header_tokens),
            arithmetic_rules=_as_decoded(request.arithmetic_rules),
        )
        return _profile_response(profile)

    async def get_profile(self, entity_type: str) -> OCRProfileResponse | None:
        # Seeding/upgrading lives in one place so a GET can never report a
        # stale template shape that processing would not actually use.
        profile = await get_profile_for_entity(self.profile_repo, entity_type)
        return _profile_response(profile) if profile else None

    async def list_profiles(self, entity_type: str | None = None) -> list[OCRProfileResponse]:
        if entity_type:
            await get_profile_for_entity(self.profile_repo, entity_type)
        else:
            for known in DEFAULT_PROFILES:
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
        ):
            value = getattr(request, name, None)
            if value is not None:
                data[name] = _as_decoded(value)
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
        await self.job_repo.update_status(job_id, OcrJobStatus.RUNNING.value, 5, stage="recognize")

        # Recognition may be CPU-bound or perform remote I/O; keep it off the event loop.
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
        outcome = validate.validate(extraction, recognition, llm_agreement=llm_result.agreement)

        await self._persist(
            result_id=result_id,
            profile=profile,
            recognition=recognition,
            extraction=extraction,
            outcome=outcome,
            llm_result=llm_result,
        )
        await self.job_repo.update_status(
            job_id, OcrJobStatus.COMPLETED.value, 100, stage="done", result_id=result_id
        )

    async def _persist(
        self,
        *,
        result_id: UUID,
        profile: OcrProfile,
        recognition: RecognitionResult,
        extraction: ExtractionResult,
        outcome: validate.ValidationOutcome,
        llm_result: llm_extract.LlmFillResult,
    ) -> None:
        values = extraction.values()
        issuer_name = values.get("issuer_name")

        await self.result_repo.update(
            result_id,
            {
                "extracted_data": values,
                "field_confidence": outcome.field_confidence,
                "flags": outcome.flags,
                "raw_ocr_data": {
                    "recognition": recognition.to_dict(),
                    "extraction_debug": extraction.debug,
                    "llm": llm_result.to_dict(),
                },
                "extraction_meta": {
                    "version": EXTRACTION_VERSION,
                    "fields": {name: f.to_dict() for name, f in extraction.fields.items()},
                    "items": extraction.items,
                    "validation": outcome.to_dict(),
                },
                "validation_status": (
                    ValidationStatus.NEEDS_REVIEW if outcome.needs_review else ValidationStatus.VALID
                ),
                "overall_confidence": outcome.overall_confidence,
                "page_count": recognition.page_count,
                "doc_type": profile.doc_type or profile.entity_type,
                # searchable copies
                "issuer_name": issuer_name,
                "issuer_pan": values.get("issuer_pan"),
                "patient_name": values.get("patient_name"),
                "patient_id": values.get("patient_id"),
                "bill_no": values.get("bill_no"),
                "bill_date_ad": _iso_date(values.get("bill_date_ad")),
                "bill_date_bs": values.get("bill_date_bs"),
                "total": values.get("total"),
                "issuer_key": _slug(issuer_name),
                "processed_at": datetime.now(timezone.utc),
            },
        )

    # ------------------------------------------------------------------
    # Reprocess (recognition artifact reused — no OCR)
    # ------------------------------------------------------------------
    async def reprocess(self, result_id: UUID) -> OCRResultDetailResponse | None:
        result = await self.result_repo.get_by_id(result_id)
        if result is None:
            return None

        raw = _as_decoded(result.raw_ocr_data) or {}
        recognition_payload = raw.get("recognition")
        if not recognition_payload and result.file_path:
            data = get_document_store().get(result.file_path)
            recognition = await anyio.to_thread.run_sync(recognize, data)
        elif recognition_payload:
            recognition = RecognitionResult.from_dict(recognition_payload)
        else:
            raise ValueError("Nothing to reprocess: no stored artifact and no file")

        profile = (
            await self.profile_repo.get_by_id(result.template_id)
            if result.template_id
            else None
        ) or await get_profile_for_entity(self.profile_repo, result.entity_type)

        extraction = extract_fields(recognition)
        llm_result = await llm_extract.fill_missing_fields(recognition, extraction)
        if llm_result.values:
            for name, value in llm_result.values.items():
                extraction.fields[name] = llm_extract_field(name, value, recognition)
        outcome = validate.validate(extraction, recognition, llm_agreement=llm_result.agreement)
        await self._persist(
            result_id=result.id,
            profile=profile,
            recognition=recognition,
            extraction=extraction,
            outcome=outcome,
            llm_result=llm_result,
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

        if recompute:
            recognition_payload = raw.get("recognition")
            if recognition_payload:
                recognition = RecognitionResult.from_dict(recognition_payload)
                extraction = extract_fields(recognition)
                outcome = validate.validate(extraction, recognition)
                return OCRDebugResponse(
                    document_id=result.document_id,
                    result_id=str(result.id),
                    recognition=recognition.to_dict(),
                    extraction=extraction.to_dict(),
                    validation=outcome.to_dict(),
                    recomputed=True,
                )

        return OCRDebugResponse(
            document_id=result.document_id,
            result_id=str(result.id),
            recognition=raw.get("recognition"),
            extraction={
                "fields": meta.get("fields", {}),
                "items": meta.get("items", []),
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
        review_trail = _as_decoded(result.reviewed_fields) or {}
        for name, value in fields.items():
            if name not in CANONICAL_FIELDS:
                continue
            review_trail[name] = {"original": current.get(name), "corrected": value}
            current[name] = value

        await self.result_repo.update(
            result_id,
            {
                "extracted_data": current,
                "reviewed_fields": review_trail,
                "review_note": note,
                # A human looked at it: the old flags described values that no
                # longer exist, so they must not survive the correction.
                "flags": [],
                "validation_status": ValidationStatus.VALID,
                # keep the denormalised copies in sync so search stays correct
                "issuer_name": current.get("issuer_name"),
                "issuer_pan": current.get("issuer_pan"),
                "patient_name": current.get("patient_name"),
                "patient_id": current.get("patient_id"),
                "bill_no": current.get("bill_no"),
                "bill_date_ad": _iso_date(current.get("bill_date_ad")),
                "bill_date_bs": current.get("bill_date_bs"),
                "total": current.get("total"),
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
        meta = _as_decoded(result.extraction_meta) or {}
        return OCRResultDetailResponse(
            **self._item_from_result(result).model_dump(),
            extracted_fields=_as_decoded(result.extracted_data) or {},
            field_confidence=_as_decoded(result.field_confidence) or {},
            items=meta.get("items", []),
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
