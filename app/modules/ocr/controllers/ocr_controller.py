"""OCR Controller - HTTP request handling for OCR endpoints.

Standard module conventions: controllers stay thin, business logic lives in
OcrService, every response is wrapped in ApiResponse.

Batch upload and single upload are the same endpoint: ``files`` accepts 1..N
documents and the service processes them one by one.
"""

import logging
from typing import Any, Optional
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, HTTPException, Query, UploadFile, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.database import get_db
from app.modules.ocr.schemas.requests.ocr_request import (
    OCRFieldCorrectionRequest,
    OCRProfileCreateRequest,
    OCRProfileUpdateRequest,
    OCRSearchFilters,
)
from app.modules.ocr.schemas.response.ocr_response import (
    OCRBatchStatusResponse,
    OCRBatchUploadResponse,
    OCRDebugResponse,
    OCRProfileResponse,
    OCRResultDetailResponse,
    OCRResultItem,
)
from app.modules.ocr.services.ocr_service import (
    OcrService,
    OCRProcessingError,
    process_job_in_background,
)
from app.schemas.pagination_response import PaginationResponse
from app.schemas.response import ApiResponse

logger = logging.getLogger(__name__)

ocr_router = APIRouter()


def _error(message: str, exc: Exception | None = None) -> HTTPException:
    if isinstance(exc, ValueError) and "not found" in str(exc).lower():
        return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=message)
    return HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=message)


async def _read_upload(file: UploadFile, max_bytes: int) -> bytes:
    """Read an upload in chunks so a huge file cannot exhaust memory."""
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = await file.read(1024 * 1024)
        if not chunk:
            break
        total += len(chunk)
        if total > max_bytes:
            raise OCRProcessingError(
                "too_large",
                f"'{file.filename}' exceeds the {settings.OCR_MAX_FILE_MB}MB limit",
            )
        chunks.append(chunk)
    return b"".join(chunks)


# ---------------------------------------------------------------------------
# Upload (single + batch)
# ---------------------------------------------------------------------------

@ocr_router.post(
    "",
    response_model=ApiResponse[OCRBatchUploadResponse],
    status_code=status.HTTP_201_CREATED,
    summary="Upload and process one or more documents",
)
async def upload_ocr_documents(
    background_tasks: BackgroundTasks,
    files: Optional[list[UploadFile]] = File(None, description="One or more PDF/image files"),
    file: Optional[UploadFile] = File(None, description="Single-file alias for `files`"),
    entity_type: str = Form(..., description="Document type, e.g. hospital_bill or auto"),
    sync: bool = Form(True),
    reprocess: bool = Form(False),
    tenant_service_id: Optional[UUID] = Form(None),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[OCRBatchUploadResponse]:
    """Upload documents and extract fields.

    - ``sync=true``: process immediately and return results (auto-degrades to a
      background batch above ``OCR_SYNC_MAX_FILES``).
    - ``sync=false``: queue background jobs, poll ``GET /ocr/batches/{batch_id}``.
    """
    uploads = [*(files or []), *([file] if file else [])]
    if not uploads:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="No files supplied: send one or more `files` (or `file`) parts",
        )
    if len(uploads) > settings.OCR_MAX_FILES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Too many files ({len(uploads)}); limit is {settings.OCR_MAX_FILES}",
        )

    max_bytes = settings.OCR_MAX_FILE_MB * 1024 * 1024
    documents: list[tuple[str, bytes]] = []
    read_errors: list[dict[str, Any]] = []
    for upload in uploads:
        try:
            documents.append((upload.filename or "unknown", await _read_upload(upload, max_bytes)))
        except OCRProcessingError as exc:
            read_errors.append(
                {"source_file": upload.filename or "unknown", "code": exc.code, "message": exc.message}
            )

    if not documents:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"message": "No readable files", "errors": read_errors},
        )

    # Sync is a request-level promise; a big batch would only time out.
    effective_sync = sync and len(documents) <= settings.OCR_SYNC_MAX_FILES

    service = OcrService(db)
    try:
        payload = await service.process_documents(
            documents,
            entity_type=entity_type,
            sync=effective_sync,
            tenant_service_id=tenant_service_id,
            reprocess=reprocess,
        )
    except ValueError as exc:
        raise _error(str(exc), exc) from exc
    except Exception as exc:  # noqa: BLE001 - report, never leak a stack trace
        logger.exception("OCR upload failed")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"OCR processing failed: {type(exc).__name__}: {exc}",
        ) from exc

    payload["results"].extend(
        [
            {
                "document_id": None,
                "result_id": None,
                "entity_type": entity_type,
                "source_file": err["source_file"],
                "job_id": None,
                "status": "rejected",
                "error": {"code": err["code"], "message": err["message"]},
                "extracted_fields": {},
                "overall_confidence": None,
                "validation_status": "pending",
                "flags": [{"code": err["code"], "detail": err["message"]}],
            }
            for err in read_errors
        ]
    )
    payload["total_files"] = len(payload["results"])
    payload["summary"]["rejected"] += len(read_errors)

    # Queue anything that was not processed inline.
    for outcome in payload["results"]:
        if outcome.get("status") != "pending":
            continue
        result_id = outcome.get("result_id")
        job_id = outcome.get("job_id")
        if result_id and job_id:
            background_tasks.add_task(
                process_job_in_background, UUID(job_id), UUID(result_id), entity_type
            )

    message = (
        "OCR processing completed"
        if not payload["summary"]["pending"]
        else "OCR upload accepted; processing in background"
    )
    return ApiResponse(success=True, message=message, data=OCRBatchUploadResponse(**payload))


# ---------------------------------------------------------------------------
# Profiles (templates) — declared before /{result_id} to win routing
# ---------------------------------------------------------------------------

@ocr_router.post(
    "/profiles",
    response_model=ApiResponse[OCRProfileResponse],
    status_code=status.HTTP_201_CREATED,
    summary="Create an extraction profile",
)
async def create_profile(
    request: OCRProfileCreateRequest,
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[OCRProfileResponse]:
    try:
        profile = await OcrService(db).create_profile(request)
    except Exception as exc:
        raise _error(f"Could not create profile: {exc}", exc) from exc
    return ApiResponse(success=True, message="Profile created", data=profile)


@ocr_router.get(
    "/profiles",
    response_model=ApiResponse[list[OCRProfileResponse]],
    summary="List extraction profiles",
)
async def list_profiles(
    entity_type: Optional[str] = Query(None),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[list[OCRProfileResponse]]:
    try:
        profiles = await OcrService(db).list_profiles(entity_type)
    except ValueError as exc:
        raise _error(str(exc), exc) from exc
    return ApiResponse(success=True, message="Profiles retrieved", data=profiles)


@ocr_router.get(
    "/profiles/{entity_type}",
    response_model=ApiResponse[OCRProfileResponse],
    summary="Get the active profile for an entity type",
)
async def get_profile(
    entity_type: str,
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[OCRProfileResponse]:
    try:
        profile = await OcrService(db).get_profile(entity_type)
    except ValueError as exc:
        raise _error(str(exc), exc) from exc
    if profile is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"No OCR profile for entity_type '{entity_type}'",
        )
    return ApiResponse(success=True, message="Profile retrieved", data=profile)


@ocr_router.put(
    "/profiles/{profile_id}",
    response_model=ApiResponse[OCRProfileResponse],
    summary="Update an extraction profile",
)
async def update_profile(
    profile_id: UUID,
    request: OCRProfileUpdateRequest,
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[OCRProfileResponse]:
    try:
        profile = await OcrService(db).update_profile(profile_id, request)
    except ValueError as exc:
        raise _error(str(exc), exc) from exc
    if profile is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Profile not found")
    return ApiResponse(success=True, message="Profile updated", data=profile)


# ---------------------------------------------------------------------------
# Batches
# ---------------------------------------------------------------------------

@ocr_router.get(
    "/batches/{batch_id}",
    response_model=ApiResponse[OCRBatchStatusResponse],
    summary="Progress of a background batch",
)
async def get_batch_status(
    batch_id: UUID,
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[OCRBatchStatusResponse]:
    batch = await OcrService(db).get_batch_status(batch_id)
    if batch is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Batch not found")
    return ApiResponse(success=True, message="Batch status retrieved", data=batch)


# ---------------------------------------------------------------------------
# Results
# ---------------------------------------------------------------------------

@ocr_router.get(
    "",
    response_model=ApiResponse[list[OCRResultItem]],
    summary="List processed documents",
)
async def list_ocr_results(
    filters: OCRSearchFilters = Depends(),
    skip: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=200),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[list[OCRResultItem]]:
    listing = await OcrService(db).list_results(filters, skip, limit)
    total = listing["total"]
    total_pages = (total + limit - 1) // limit if limit else 0
    return ApiResponse(
        success=True,
        message="OCR results retrieved",
        data=listing["items"],
        paginations=PaginationResponse(
            skip=skip,
            limit=limit,
            total=total,
            page=(skip // limit + 1) if limit else 1,
            has_more=skip + limit < total,
            total_pages=total_pages,
        ),
    )


@ocr_router.get(
    "/{result_id}",
    response_model=ApiResponse[OCRResultDetailResponse],
    summary="Get one processed document",
)
async def get_ocr_result(
    result_id: UUID,
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[OCRResultDetailResponse]:
    result = await OcrService(db).get_result(result_id)
    if result is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="OCR result not found")
    return ApiResponse(success=True, message="OCR result retrieved", data=result)


@ocr_router.get(
    "/{result_id}/debug",
    response_model=ApiResponse[OCRDebugResponse],
    summary="Intermediate pipeline state (recognition / anchors / table / checks)",
)
async def get_ocr_debug(
    result_id: UUID,
    recompute: bool = Query(False, description="Re-run extraction on the stored artifact"),
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[OCRDebugResponse]:
    debug = await OcrService(db).get_debug(result_id, recompute=recompute)
    if debug is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="OCR result not found")
    return ApiResponse(success=True, message="Debug state retrieved", data=debug)


@ocr_router.post(
    "/{result_id}/reprocess",
    response_model=ApiResponse[OCRResultDetailResponse],
    summary="Re-run extraction on the stored artifact (no OCR)",
)
async def reprocess_ocr(
    result_id: UUID,
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[OCRResultDetailResponse]:
    try:
        result = await OcrService(db).reprocess(result_id)
    except ValueError as exc:
        raise _error(str(exc), exc) from exc
    if result is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="OCR result not found")
    return ApiResponse(success=True, message="Reprocessed", data=result)


@ocr_router.patch(
    "/{result_id}/fields",
    response_model=ApiResponse[OCRResultDetailResponse],
    summary="Correct extracted fields (feeds the golden set)",
)
async def correct_ocr_fields(
    result_id: UUID,
    request: OCRFieldCorrectionRequest,
    db: AsyncSession = Depends(get_db),
) -> ApiResponse[OCRResultDetailResponse]:
    if not request.fields:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="No fields supplied"
        )
    try:
        result = await OcrService(db).update_fields(result_id, request.fields, request.note)
    except ValueError as exc:
        raise _error(str(exc), exc) from exc
    if result is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="OCR result not found")
    return ApiResponse(success=True, message="Fields updated", data=result)
