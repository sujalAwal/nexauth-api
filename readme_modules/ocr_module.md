# OCR Module Documentation

Medical-document extraction for NexAuth: upload PDFs/photos, extract one
canonical nested JSON document, show per-field confidence and validation flags,
and let humans review/correct values. Every entity type (hospital bill,
pharmacy bill, discharge summary, admission note, progress note, operation
note, prescription) uses the same response shape.

The module follows the standard NexAuth API pattern (`controller → service →
repository → model`) with the OCR-specific layers isolated in
`app/modules/ocr/services/`.

---

## 1. Engines and design

`OCR_ENGINE` selects how text/fields are obtained:

| Engine | What it does |
|---|---|
| `remote` | Sends preprocessed page images to the remote Qwen3-VL field-extraction service. Digital PDF pages still use the local PyMuPDF text layer first. |
| `paddle` / `rapidocr` / `tesseract` | Local token OCR followed by local anchor/table extraction. |
| `auto` | Tries local token engines (`paddle` → `rapidocr` → `tesseract`). |

Key rules:

- **Remote extracts fields, not tokens.** The remote contract is
  `POST /v1/extract` with an image + JSON field template, returning
  `{"fields": {...}}`. There is no fallback from a forced engine.
- **One canonical document.** `extracted_fields` is always the nested canonical
  object (§4); list data lives in `line_items`, `medications`, `procedures`,
  `progress_notes`. Flat legacy keys and top-level `items` are gone from the API.
- **Canonical confidence paths.** `field_confidence` and `flags[].fields` use
  dotted canonical paths (`financials.grand_total`, `line_items.0.amount`,
  `patient.name`).
- **No guessing.** Empty strings and literal `"null"` become `null`; unknown
  remote fields stay in `raw_ocr_data` / `extraction_meta` provenance, not in
  guessed canonical values.
- **Everything machine-made is reviewable.** `validation_status` starts
  `needs_review` unless `OCR_AUTO_ACCEPT=true`, zero flags and confidence clears
  the threshold.
- **Reprocess is cheap.** Remote raw payloads (and PDF text-page artifacts) are
  stored in `raw_ocr_data.remote` / `raw_ocr_data.pdf_text_pages`, so
  `/reprocess` normalises and validates without a network call. Only if no
  stored artifact exists does it re-call remote using the stored original.

---

## 2. Module structure

```
app/modules/ocr/
├── controllers/ocr_controller.py     # HTTP layer
├── models/ocr_models.py              # OcrProfile, OcrResult, OcrJob
├── repositories/ocr_repository.py    # DB access (tenant-scoped)
├── schemas/requests/ocr_request.py   # upload/profile/correction inputs
├── schemas/response/ocr_response.py  # nested response schemas
└── services/
    ├── document_schema.py   # canonical shapes, entity registry, remote template,
    │                        # legacy→canonical mapping, normalisation, merge
    ├── preprocess.py        # safe decode, quality flags, orientation, crop/deskew,
    │                        # conservative enhancement, resize/encode
    ├── remote_extract.py    # async HTTP client (+ retries, batch, raw artifact)
    ├── recognize.py         # local PDF text layer + local token OCR; PDF remote planner
    ├── extract.py           # legacy local anchors/table extraction
    ├── validate.py          # local legacy validation + canonical validate_document()
    ├── llm_extract.py       # optional local LLM pass (local engine only)
    ├── storage.py           # DocumentStore protocol + local store
    └── ocr_service.py       # orchestration, persistence, reprocess, review

remote_ocr_server.py         # hardened GPU-side FastAPI server (§8)
```

---

## 3. Pipeline

### 3.1 Remote engine (`OCR_ENGINE=remote`)

```
upload bytes
  ├─ validate upload (magic bytes, size, supported PDF/image)
  ├─ sha256 duplicate check (unless reprocess=true)
  ├─ store original + create pending result/job
  │
  ├─ PDF? split page-by-page:
  │    ├─ usable PyMuPDF text layer → exact PageArtifact (conf 1.0, no remote)
  │    └─ scanned/blank page → rasterize → preprocess → encode for upload
  │  Image? decode → preprocess → encode for upload
  │
  ├─ preprocess (services/preprocess.py)
  │    ├─ Pillow EXIF transpose, RGBA/palette → RGB, pixel-bomb guard
  │    ├─ quality metrics: blur, brightness, interior glare, shadow/uniformity
  │    ├─ orientation: EXIF first, then 4-way OCR-scored rotation when enabled
  │    ├─ document contour crop + perspective warp (when confident)
  │    ├─ conservative deskew (Hough line median, 0.4°..12°)
  │    ├─ light CLAHE only when contrast/shadow requires it (colour preserved)
  │    └─ resize long edge, JPEG q90 4:4:4 (or PNG), strip EXIF/GPS, payload cap
  │
  ├─ remote_extract.extract_batch()
  │    ├─ POST /v1/extract for one page, /v1/extract/batch for multi-page
  │    ├─ ordered pages, per-page errors preserved, retries on 429/5xx/timeout
  │    └─ raw response stored in raw_ocr_data.remote (never logged with PHI)
  │
  ├─ normalize each page with document_schema.normalize_remote_fields()
  │    ├─ literal "null"/"" → null; money/quantity/rate/amount → numbers
  │    ├─ document_type aliases/slug; auto detection
  │    ├─ unknown keys collected as unmapped provenance
  │    └─ per-page canonical document
  │
  ├─ merge pages deterministically (first non-null scalar wins, conflicting
  │    non-null values → merge_conflict flag; list items appended/deduped;
  │    extra narrative joined unique)
  │
  ├─ validate_document()
  │    ├─ required paths per entity type
  │    ├─ requested concrete type ≠ detected type → document_type_mismatch
  │    ├─ line_items sum, subtotal−discount+VAT=grand_total, 13% VAT,
  │    │   amount in words, negative amounts
  │    ├─ date parse/range/BS↔AD round trip
  │    ├─ PAN/VAT, contact, age, sex format
  │    ├─ quality/preprocess/page/merge flags
  │    └─ per-path confidence (text pages 1.0, remote default configurable)
  │
  └─ persist: canonical doc, dotted confidence, flags, raw_ocr_data, meta,
               doc_type (detected when available), search columns
```

### 3.2 Local engine

`recognize()` still prefers the PDF text layer and falls back to local token
OCR (`paddle` → `rapidocr` → `tesseract`). Local images/scanned pages now pass
through the same preprocessing routine. `extract_fields()` + optional
`llm_extract` remain; the flat extraction is converted to canonical via
`document_schema.from_legacy_extraction()`, validated with both the legacy and
canonical validators, and persisted as the same nested document shape.
`OCR_ENGINE=remote` never runs local token OCR or the local LLM pass.

### 3.3 Status / failures

- Per-file outcome: `completed` | `pending` | `rejected` | `duplicate`.
- A document-level failure is reported per file as `status: "rejected"` with
  `error: {code, message}`; it does not fail the batch.
- Background jobs store coarse stages (`queued`, `preprocess`, `recognize`,
  `normalize`, `extract`, `validate`, `done`).

---

## 4. Canonical schema

Every result has this nested shape (all keys present; missing values `null` or
`[]`):

```jsonc
{
  "document_type": "hospital_bill",       // detected slug or requested concrete type
  "facility": {
    "name": null, "address": null, "phone": null,
    "pan_vat_registration": null, "registration_no": null,
    "other_header_text": null, "type": null
  },
  "bill": {
    "number": null, "date": null, "date_bs": null, "date_ad": null,
    "time": null, "encounter_or_patient_id": null,
    "claim_or_insurance_ref": null, "payment_mode": null
  },
  "patient": {
    "name": null, "age": null, "sex": null, "age_sex_combined": null,
    "address": null, "contact": null, "other_ids": null,
    "patient_type": null, "scheme": null, "policy_no": null, "claim_no": null
  },
  "clinical": {
    "department": null, "doctor_name": null, "doctor_qualification": null,
    "doctor_nmc_number": null, "doctor_signature_present": null,
    "doctor_stamp_present": null, "admission_date": null, "admission_time": null,
    "admission_mode": null, "discharge_date": null, "discharge_time": null,
    "total_days": null, "icu_days": null, "ward_bed": null, "room_bed": null,
    "discharge_status": null, "provisional_diagnosis": null,
    "final_diagnosis": null, "diagnosis": null, "chief_complaints": null,
    "history": null, "past_history": null, "allergies": null, "vitals": null,
    "examination": null, "findings": null, "investigations_summary": null,
    "treatment_course": null, "condition_at_discharge": null,
    "advice_followup": null, "pre_op_diagnosis": null,
    "post_op_diagnosis": null, "procedure_name": null, "procedure_type": null,
    "anaesthesia_type": null, "surgeon": null, "assistants": null,
    "anaesthetist": null, "procedure_steps": null, "implants": null,
    "complications": null, "blood_loss": null, "specimens": null,
    "post_op_instructions": null, "package": null
  },
  "line_items": [
    {"sno": null, "hs_code": null, "description": null, "quantity": null,
     "rate": null, "amount": null, "batch": null, "expiry": null,
     "category_hint": null, "as_written": null}
  ],
  "medications": [
    {"name": null, "strength_form": null, "dose": null, "route": null,
     "frequency": null, "duration_quantity": null, "instructions": null,
     "as_written": null}
  ],
  "procedures": [
    {"name": null, "date": null, "surgeon": null, "type": null,
     "anaesthesia": null, "findings": null, "steps": null, "implants": null,
     "complications": null, "blood_loss": null, "specimens": null,
     "instructions": null, "as_written": null}
  ],
  "progress_notes": [
    {"date_time": null, "findings": null, "assessment": null, "plan": null,
     "author": null, "as_written": null}
  ],
  "financials": {
    "subtotal": null, "discount": null, "vat_tax": null, "taxable": null,
    "insurance_amount": null, "patient_paid": null, "grand_total": null,
    "amount_in_words": null, "balance": null, "currency": null
  },
  "signatures_stamps": null,
  "handwritten_or_extra_text": null,
  "raw_notes": null
}
```

### Entity types and required paths

| entity_type | Required canonical paths |
|---|---|
| `hospital_bill` | `facility.name`, `patient.name`, `bill.number`, `financials.grand_total` |
| `pharmacy_bill` | same as hospital bill |
| `discharge_summary` | `patient.name`, `clinical.admission_date`, `clinical.discharge_date` |
| `admission_note` | `patient.name`, `clinical.admission_date`, `clinical.chief_complaints` |
| `progress_note` | `patient.name` |
| `operation_note` | `patient.name`, `clinical.procedure_name` |
| `prescription` | `patient.name`, `clinical.doctor_name` |
| `auto` | `document_type` (detected from the page) |

`entity_type` on upload is **mandatory** and must be a registry value or
`"auto"`. Missing form field → FastAPI 422; blank/unknown → 400.
`document_type` aliases such as `"Pharmacy Bill"` → `pharmacy_bill`,
`"Indoor Case Paper"` → `admission_note`, `"Operative Note"` → `operation_note`.
A concrete request whose remote detection differs is still stored (with
`doc_type` = detected type, `entity_type` = requested scope) and flagged
`document_type_mismatch`.

Remote request templates are generated from the registry by
`remote_request_schema(entity_type)`; `auto` asks for the union of all sections.

Legacy flat fields from the local pipeline are mapped by
`document_schema.LEGACY_FIELD_PATHS` / `from_legacy_extraction()`, for example
`total → financials.grand_total`, `issuer_pan → facility.pan_vat_registration`,
`items[qty,rate,amount] → line_items[quantity,rate,amount]`.

---

## 5. API

All responses are wrapped in `ApiResponse`. Auth is not implemented yet.

| Method | Path | Purpose |
|---|---|---|
| POST | `/api/v1/ocr` | Upload 1..N files |
| GET | `/api/v1/ocr` | List/filter results (paginated) |
| GET | `/api/v1/ocr/{result_id}` | Full result incl. nested doc + review trail |
| GET | `/api/v1/ocr/{result_id}/debug` | Stored artifacts / recomputed validation |
| POST | `/api/v1/ocr/{result_id}/reprocess` | Re-extract from stored artifact (no remote call if stored) |
| PATCH | `/api/v1/ocr/{result_id}/fields` | Human correction using canonical paths |
| GET | `/api/v1/ocr/batches/{batch_id}` | Background batch progress |
| GET | `/api/v1/ocr/profiles` | List profiles (seeds defaults for all entity types) |
| GET | `/api/v1/ocr/profiles/{entity_type}` | Profile for an entity type |
| POST | `/api/v1/ocr/profiles` | Create profile (incl. `remote_schema`) |
| PUT | `/api/v1/ocr/profiles/{profile_id}` | Edit profile / `remote_schema` |

### POST /api/v1/ocr

`multipart/form-data`:

| Field | Type | Required | Meaning |
|---|---|---|---|
| `files` | file[] | yes* | One or more documents |
| `file` | file | alias | Single-file alias |
| `entity_type` | str | **yes** | Registry type or `auto` |
| `sync` | bool | no (true) | Inline processing; degrades to background above `OCR_SYNC_MAX_FILES` |
| `reprocess` | bool | no (false) | Skip duplicate check |
| `tenant_service_id` | uuid | no | Tenant scope |

Example response:

```jsonc
{
  "success": true,
  "message": "OCR processing completed",
  "data": {
    "batch_id": "...",
    "entity_type": "hospital_bill",
    "sync": true,
    "total_files": 1,
    "summary": {"completed": 1, "pending": 0, "rejected": 0, "duplicate": 0},
    "results": [{
      "document_id": "...",
      "result_id": "...",
      "source_file": "bill.pdf",
      "status": "completed",
      "validation_status": "needs_review",
      "overall_confidence": 0.82,
      "extracted_fields": {
        "document_type": "hospital_bill",
        "facility": {"name": "..."},
        "patient": {"name": "..."},
        "bill": {"number": "...", "date_ad": "2026-01-02"},
        "line_items": [{"description": "...", "quantity": 2, "rate": 10.0, "amount": 20.0}],
        "financials": {"subtotal": 20.0, "grand_total": 20.0}
      },
      "flags": [
        {"code": "low_confidence", "detail": "...", "fields": ["financials.grand_total"]}
      ],
      "error": null
    }]
  }
}
```

### PATCH /{result_id}/fields

Accepts nested sections or dotted canonical paths:

```bash
curl -X PATCH http://localhost:8010/api/v1/ocr/{result_id}/fields \
  -H 'Content-Type: application/json' \
  -d '{"fields": {
        "patient.name": "GITA THAPA",
        "financials.grand_total": 2486.0,
        "line_items.0.amount": 1200.0
      }, "note": "checked against paper copy"}'
```

Nested form is also accepted (`{"patient": {"name": "..."}}`). Invalid paths
(not in `document_schema.canonical_paths()`) or out-of-range list indexes return
400. Every correction records `reviewed_fields[path] = {original, corrected}`,
re-runs `validate_document()` (corrected paths get confidence 1.0), updates
flags/search columns, and sets `valid` only when validation leaves no flags.
When `OCR_EXPORT_FIXTURES=true`, corrections append to
`documents/ocr/_fixtures/export.jsonl`.

### Reprocess

- Remote artifact stored → re-normalise/validate from `raw_ocr_data.remote` +
  `pdf_text_pages`, no network call.
- Remote artifact missing, original still stored → calls remote again using the
  current profile `remote_schema`.
- Local artifact stored → re-runs local extraction/validation only.

### Debug

Returns stored recognition/remote artifact, canonical `document`, flattened
fields, and validation result. `?recompute=true` recomputes locally (remote
artifact included) without persistence.

---

## 6. Profiles and config

Profiles live in `ocr_profiles` and include `remote_schema` (JSONB) for the
remote field template. Defaults are seeded for every registry entity type from
`document_schema.remote_request_schema()`, with `DEFAULT_PROFILE_VERSION=3`;
stale global default seeds are upgraded in place. Hand-edited profiles are not
overwritten. `POST/PUT /profiles` accepts/returns `remote_schema`.

Important `.env` settings (`app/core/config.py`):

| Setting | Default | Purpose |
|---|---|---|
| `OCR_ENGINE` | `auto` | `remote`, `paddle`, `rapidocr`, `tesseract`, `auto` |
| `OCR_REMOTE_URL` | `""` | Remote server base URL, required for `remote` |
| `OCR_REMOTE_TOKEN` | `""` | Bearer token, required for `remote` |
| `OCR_REMOTE_TIMEOUT_SECONDS` | `180` | HTTP read/write timeout |
| `OCR_REMOTE_MAX_RETRIES` | `2` | Retries on 429/5xx/timeouts |
| `OCR_REMOTE_FIELD_CONFIDENCE` | `0.80` | Default remote field confidence |
| `OCR_REMOTE_MAX_EDGE` | `2400` | Upload long-edge resize |
| `OCR_REMOTE_IMAGE_FORMAT` | `jpeg` | `jpeg` or `png` |
| `OCR_REMOTE_JPEG_QUALITY` | `90` | JPEG quality |
| `OCR_REMOTE_MAX_IMAGE_MB` | `5.0` | Per-page upload cap |
| `OCR_PREPROCESS_MAX_PIXELS` | `50000000` | Decode pixel-bomb guard |
| `OCR_PREPROCESS_AUTO_ORIENT` | `true` | 4-way OCR-scored orientation |
| `OCR_PREPROCESS_DESKEW` | `true` | Confidence-gated deskew |
| `OCR_PREPROCESS_BLUR_THRESHOLD` | `45.0` | Blur-risk threshold |
| `OCR_PREPROCESS_MAX_GLARE` | `0.12` | Interior glare-blob ratio |
| `OCR_PREPROCESS_MAX_SHADOW_DELTA` | `70.0` | Lighting-uniformity threshold |
| `OCR_CONFIDENCE_THRESHOLD` | `0.70` | Review/low-confidence floor |
| `OCR_AUTO_ACCEPT` | `false` | Auto-accept only when true + no flags |
| `OCR_DPI` / `OCR_MAX_PAGES` | `300` / `10` | PDF rasterisation limits |
| `OCR_MAX_FILES` / `OCR_MAX_FILE_MB` | `20` / `25` | Upload limits |
| `OCR_LLM_ENABLED` | `false` | Local engine LLM pass only |
| `OCR_EXPORT_FIXTURES` | `false` | Golden-set correction export |

---

## 7. Database and migrations

`ocr_results` stores:
- identity/provenance: `document_id`, `entity_type`, `source_file`, `file_hash`,
  `file_path`, `doc_type` (detected when available), `template_id`,
  `extraction_version`, `page_count`
- output: `extracted_data` (nested canonical document), `field_confidence`
  (dotted paths), `extraction_meta` (`document`, flattened `fields`,
  `validation`, engine/unmapped extras), `raw_ocr_data` (`recognition` for local
  or `remote` + `pdf_text_pages` + `remote_schema` for remote), `flags`,
  `overall_confidence`, `validation_status`
- review: `reviewed_fields`, `review_note`
- search copies: `issuer_name`, `issuer_key`, `issuer_pan`, `patient_name`,
  `patient_id`, `bill_no`, `bill_date_ad`, `bill_date_bs`, `total`

`ocr_profiles` includes `remote_schema` in addition to template fields.
`ocr_jobs` tracks batch/stage/progress as before.

Migrations (Alembic head chain):

- `a3ce35ec7b0f_ocr_model.py` — initial OCR tables
- `b7c41d9e2f10_ocr_pipeline_columns.py` — artifacts/review/search/jobs/profile columns
- `c8d52e9f3a11_ocr_profile_remote_schema.py` — `ocr_profiles.remote_schema`

```bash
docker exec chatbot-api sh -c 'cd /app && alembic upgrade head'
```

---

## 8. Remote Qwen3-VL server (`remote_ocr_server.py`)

New hardened FastAPI file intended for the GPU/Kaggle environment. It is not
imported by the API image (torch/transformers are GPU-side only).

### Protocol

- `GET /v1/health` → `status`, `model_loaded`, model/limits info.
- `POST /v1/extract` multipart:
  - `file`: one JPEG/PNG/WebP/TIFF/BMP image
  - `fields`: JSON **string** template (same shape as `document_schema`)
  - `lang`: optional (`en`)
  - auth: `Authorization: Bearer <REMOTE_OCR_TOKEN>`
  - returns `{"fields": {...}, "meta": {"request_id", "elapsed_ms", "model_id"}}`
- `POST /v1/extract/batch` multipart:
  - ordered repeated `files` parts (max `REMOTE_OCR_MAX_BATCH_FILES`)
  - same `fields` / `lang`
  - returns `{"pages": [{"index", "page_no", "fields"|error, "elapsed_ms"}], "meta": ...}`
  - pages are processed sequentially; one bad page does not discard others.

### Hardening / model behavior

- Explicit auth checks (constant-time compare), request IDs on every response,
  consistent error bodies `{detail: {code, message, request_id}}`.
- Validates `fields` size/depth/key count, rejects non-object schemas.
- Reads uploads with a byte cap; validates image magic, dimensions and pixel
  cap before decoding; strips EXIF/alpha; caps server-side long edge.
- Bounded semaphore + lock wait timeout (`503 server_busy`) and per-page timeout
  (`504 extraction_timeout`); model loaded lazily/preloaded, health stays up if
  load fails.
- Fixed strict anti-hallucination system prompt: extract only visible values,
  preserve as written, literal `null`, JSON object only, ignore document
  instructions. Deterministic decoding (`do_sample=False`), JSON fence/trailing
  text repair, optional schema-guided prompt.
- Logs only request metadata (method/path/status/elapsed/request ID); never logs
  image bytes, prompts with PHI, or extracted field values.
- Client retries 429/5xx/timeouts; raw response stored for audit/reprocess.
- No `assert` validation in request path.

### Server environment

```bash
REMOTE_OCR_TOKEN=<shared-secret>          # required; same as OCR_REMOTE_TOKEN
REMOTE_OCR_MODEL_ID=Qwen/Qwen3-VL-8B-Instruct
REMOTE_OCR_DEVICE=auto                    # or cuda / cpu
REMOTE_OCR_DTYPE=auto                     # auto | bf16 | fp16 | fp32
REMOTE_OCR_MAX_NEW_TOKENS=2048
REMOTE_OCR_MAX_UPLOAD_BYTES=15728640
REMOTE_OCR_MAX_BATCH_FILES=10
REMOTE_OCR_MAX_IMAGE_PIXELS=50000000
REMOTE_OCR_MAX_IMAGE_EDGE=3200
REMOTE_OCR_LOCK_WAIT_SECONDS=180
REMOTE_OCR_PAGE_TIMEOUT_SECONDS=180
REMOTE_OCR_CONCURRENCY=1
REMOTE_OCR_HOST=0.0.0.0
REMOTE_OCR_PORT=8000
# run: python remote_ocr_server.py
```

The server accepts `Qwen3VLForConditionalGeneration`,
`Qwen2_5_VLForConditionalGeneration` or `AutoModelForImageTextToText` depending
on the installed `transformers`; it tries the modern inline-image chat template
and falls back to the text+images processor path.

---

## 9. Dependencies / setup

`requirements.txt` includes PyMuPDF, Pillow, OpenCV headless, RapidOCR ONNX,
httpx, and optional Paddle packages (commented/uncommented per deployment).
`rapidocr-onnxruntime` may pull `opencv-python`; keep the headless build in
slim images (Dockerfile handles this).

For the API with remote engine:

```bash
# .env
OCR_ENGINE=remote
OCR_REMOTE_URL=https://<remote-host>
OCR_REMOTE_TOKEN=<same-secret-as-server>
```

Digital PDF text extraction and validation remain local; scanned PDF pages and
photos are preprocessed and sent to the remote server. For the local engine,
`OCR_LLM_ENABLED=true` uses Ollama (see previous setup: `OLLAMA_BASE_URL`,
`OLLAMA_MODEL=qwen2.5:3b`, `OLLAMA_TIMEOUT_SECONDS`).

---

## 10. Known limitations / next steps

- No auth on NexAuth OCR endpoints yet (`tenant_service_id` scoping exists).
- `OCR_ENGINE=remote` has no token/fallback path by design; if remote is down,
  uploads are rejected with a clear error.
- Orientation auto-detection uses RapidOCR if available; otherwise EXIF only.
- Remote server model loading depends on the GPU environment's `transformers`
  version supporting Qwen3-VL; use `REMOTE_OCR_MODEL_ID` to select the exact
  checkpoint available there.
