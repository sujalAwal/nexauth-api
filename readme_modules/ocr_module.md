# OCR Module Documentation

Hospital-bill OCR: upload a PDF or photo of a bill, get structured fields
(issuer, patient, dates, money, line items) with per-field provenance and a
confidence score, then review/correct what the machine was unsure about.

Follows the standard NexAuth API module pattern (`controller → service →
repository → model`) with the OCR-specific layers isolated in
`app/modules/ocr/services/`.

---

## 1. Design principles

**Recognize once, extract many.** OCR is the slow, lossy step; extraction is
fast and changes often. The full recognition artifact (every token, its box,
its confidence, page size, engine) is stored in `ocr_results.raw_ocr_data`, so
`POST /{result_id}/reprocess` re-runs *extraction only* — no image is decoded
again. Every result carries `extraction_version` so rows produced by older
rules are identifiable and can be reprocessed after a rule change.

**Anchor-first, never position-first.** A bill is not a fixed form. Fields are
found by the label that precedes them ("Patient Name:", "Bill No:", "PAN No:",
"Grand Total") using geometric pairing inside the same line / adjacent line.
Absolute coordinates are used only as tie-breakers, never as the primary rule.

**Layout-agnostic tables.** Line items are rebuilt from cluster positions, so a
5-column table and a 4-column table work with the same code. Column count,
order, and names come from the header row of *that* document.

**Numbers are never guessed.** Amounts, dates, PAN, bill numbers and IDs come
from OCR tokens or stay `null`. The LLM is never asked for a number and never
does arithmetic — all totals are checked against line items, and mismatches
become review flags instead of silent corrections.

**Everything machine-made is reviewable.** `validation_status` starts at
`needs_review` unless `OCR_AUTO_ACCEPT=true` *and* all required fields are
present *and* confidence clears the threshold. Humans fix values through
`PATCH /{result_id}/fields`, which records `reviewed_fields`
(original → corrected) and, optionally, appends the corrected bill to a golden
set fixture file.

---

## 2. Module structure

```
app/modules/ocr/
├── controllers/ocr_controller.py     # HTTP layer only
├── models/ocr_models.py              # OcrProfile, OcrResult, OcrJob
├── repositories/ocr_repository.py    # all DB access (scoped by tenant_service_id)
├── schemas/
│   ├── requests/ocr_request.py
│   └── response/ocr_response.py
└── services/
    ├── ocr_service.py     # orchestration: validate → store → recognize → extract → llm → validate → persist
    ├── recognize.py       # bytes → PageArtifact (PDF text layer, else rasterise + OCR)
    ├── extract.py         # PageArtifact → canonical fields + items (anchors, table, dates, words)
    ├── validate.py        # arithmetic/format checks, flags, composite confidence
    ├── llm_extract.py     # optional ollama pass for free-text gaps only
    └── storage.py         # DocumentStore protocol + LocalDocumentStore
```

Each file is independent so it can be tuned without touching the others:

| Change | File |
|---|---|
| New label/anchor, better normalisation | `extract.py` |
| New OCR engine or better rasterisation | `recognize.py` |
| New arithmetic/format check, confidence weights | `validate.py` |
| LLM prompt, allowed fields, grounding/guards | `llm_extract.py` |
| Ordering of steps, DB columns, background jobs | `ocr_service.py` |

---

## 3. Pipeline

```
upload bytes
   │
   ├─ validate: empty / size / magic bytes (PDF, PNG, JPEG, TIFF, BMP, WEBP)
   ├─ sha256 → duplicate check (unless reprocess=true)
   ├─ store original → DocumentStore
   ├─ row: ocr_results (status=pending) + ocr_jobs (batch_id, stage)
   │
   ├─ recognize()            stage=recognize  ~60% of time
   │    ├─ PDF with a real text layer → PyMuPDF words (confidence 1.0, exact)
   │    └─ otherwise → rasterise (300 DPI, max OCR_MAX_PAGES) → OCR engine
   │
   ├─ extract()              stage=extract
   │    ├─ line building from token boxes (y-clustering, x-sorting)
   │    ├─ anchor search (label + remainder on same line, or next line)
   │    ├─ geometric pairing (label left/right of value)
   │    ├─ table reconstruction (header row → column centres → cells)
   │    ├─ normalisers (amounts incl. lakh grouping, BS⇄AD dates, age/sex)
   │    └─ letterhead detection (issuer name + address, top 35–45% of page)
   │
   ├─ llm_extract()          optional, only when OCR_LLM_ENABLED
   │
   ├─ validate()             stage=validate
   │    ├─ required fields present
   │    ├─ sum(items.amount) ≈ sub_total
   │    ├─ sub_total − discount + vat ≈ total
   │    ├─ vat ≈ taxable × 13% (when taxable known)
   │    ├─ in_words matches total
   │    ├─ BS ⇄ AD round-trip, date range
   │    └─ PAN 9 digits, contact shape
   │
   └─ persist: extracted_data, field_confidence, flags, raw_ocr_data,
               extraction_meta, validation_status, overall_confidence,
               page_count + denormalised searchable columns
```

Status values: `pending` → `valid` (auto-accepted) or `needs_review`.
A document-level failure (bad upload, OCR crash) is reported per file as
`status: "rejected"` with `error: {code, message}` — it never fails the batch.

### Recognition artifact (`raw_ocr_data`)

```jsonc
{
  "recognition": {
    "engine": "pdf_text | rapidocr | paddle | tesseract",
    "kind": "pdf | image",
    "page_count": 1,
    "pages": [
      { "page_no": 0, "width": 595.0, "height": 842.0,
        "source": "pdf_text | ocr",
        "tokens": [{"text": "Grand Total", "bbox": [..], "confidence": 0.98}] }
    ]
  },
  "extraction_debug": { "anchors": {...}, "table": {...}, "normalisation": {...} },
  "llm": { "filled": ["patient_type"], "rejected": [...], "elapsed_ms": 14766 }
}
```

`GET /{result_id}/debug` returns this plus the per-field provenance
(`layer`, `anchor`, `bbox`, `raw`) and the validation outcome. This endpoint is
the primary tool for tuning: it shows *why* a field was or was not extracted.

---

## 4. Canonical schema

31 fields, grouped. Only fields listed in the active profile are targeted;
unknown extra fields a profile asks for are ignored.

| Group | Fields |
|---|---|
| Issuer (letterhead) | `issuer_name`, `issuer_pan`, `issuer_reg_no`, `issuer_address`, `issuer_phone`, `issuer_type` |
| Bill | `bill_no`, `bill_date_bs`, `bill_date_ad`, `bill_time` |
| Patient | `patient_name`, `patient_id`, `age`, `sex`, `age_sex_raw`, `contact`, `address`, `patient_type`, `scheme`, `policy_no`, `claim_no`, `doctor_name` |
| Money | `sub_total`, `discount`, `taxable`, `vat`, `total`, `amount_paid`, `balance`, `in_words`, `currency` |
| Items (table) | `sn`, `hs_code`, `description`, `qty`, `rate`, `amount` (per row, stored in `extraction_meta.items`) |

Notes:

- `bill_date_bs` is stored as `YYYY-MM-DD` (Bikram Sambat); `bill_date_ad` is a
  real `DATE` column. Whichever the bill prints, the other is derived through
  `nepali_datetime` (years 1975–2100 supported).
- BS vs AD heuristic for a bare 4-digit year: `>= 2035` ⇒ BS, otherwise AD.
- `age_sex_raw` always keeps the printed string ("45/M", "38 Yrs/F") so a human
  can re-derive `age`/`sex` if the split was wrong.
- `in_words` is kept verbatim; `validate.py` compares it to `total` and flags
  mismatches rather than rewriting it.
- There is intentionally **no** `claim_type` field yet.

---

## 5. API

All responses are wrapped in `ApiResponse` (`success`, `message`, `data`,
`paginations`, `errors`, `timestamp`). No auth is required **for now** — see
§12.

| Method | Path | Purpose |
|---|---|---|
| POST | `/api/v1/ocr` | Upload 1..N files (single upload is a batch of one) |
| GET | `/api/v1/ocr` | List/filter results (paginated) |
| GET | `/api/v1/ocr/{result_id}` | Full result incl. review trail |
| GET | `/api/v1/ocr/{result_id}/debug` | Raw intermediate state of every layer |
| POST | `/api/v1/ocr/{result_id}/reprocess` | Re-extract from the stored artifact (no OCR) |
| PATCH | `/api/v1/ocr/{result_id}/fields` | Human correction (feeds the golden set) |
| GET | `/api/v1/ocr/batches/{batch_id}` | Progress of a queued batch |
| GET | `/api/v1/ocr/profiles` | List templates |
| GET | `/api/v1/ocr/profiles/{entity_type}` | Template for a document type |
| POST | `/api/v1/ocr/profiles` | Create a template |
| PUT | `/api/v1/ocr/profiles/{profile_id}` | Edit a template (bumps `version`) |

### POST /api/v1/ocr

`multipart/form-data`:

| Field | Type | Default | Meaning |
|---|---|---|---|
| `files` | file[] | — | One or more documents |
| `file` | file | — | Alias, for single-file clients |
| `entity_type` | str | `hospital_bill` | Picks the profile |
| `sync` | bool | `true` | Process inline (auto-degrades to background above `OCR_SYNC_MAX_FILES`) |
| `reprocess` | bool | `false` | Skip the duplicate check |
| `tenant_service_id` | uuid | null | Tenant scope |

```bash
curl -X POST http://localhost:8010/api/v1/ocr \
  -F 'files=@bill.pdf' \
  -F 'entity_type=hospital_bill' \
  -F 'sync=true'
```

```jsonc
{
  "success": true,
  "message": "OCR processing completed",
  "data": {
    "batch_id": "06b22375-ac73-756c-8000-afee6a2d4fdd",
    "entity_type": "hospital_bill",
    "sync": true,
    "total_files": 2,
    "summary": {"completed": 1, "pending": 0, "rejected": 1, "duplicate": 0},
    "results": [
      {
        "document_id": "06b22375-ac92-72bf-8000-04f4a54aaf0f",
        "result_id": "06b22375-ac93-...",
        "source_file": "bill.pdf",
        "status": "completed",
        "validation_status": "needs_review",
        "overall_confidence": 0.928,
        "extracted_fields": {"patient_name": "...", "total": 2800.0, "...": "..."},
        "flags": [],
        "error": null
      },
      {
        "source_file": "junk.txt",
        "status": "rejected",
        "error": {"code": "unsupported_type", "message": "..."}
      }
    ]
  }
}
```

Per-file `status`: `completed` | `pending` | `rejected` | `duplicate`.
Batch and single upload share one code path — the service loops documents
sequentially on purpose (OCR is CPU-bound; parallelism only adds thrash).

### POST /{result_id}/reprocess

Re-runs `extract → (llm) → validate` against the stored artifact and overwrites
the result. Use after changing anchors/rules/validation. Legacy rows with no
artifact are re-OCR'd from the stored original, or return
`400 "Nothing to reprocess"` if neither exists.

### PATCH /{result_id}/fields

```bash
curl -X PATCH http://localhost:8010/api/v1/ocr/{result_id}/fields \
  -H 'Content-Type: application/json' \
  -d '{"fields": {"patient_name": "GITA THAPA", "total": 2486.0}, "note": "checked against paper copy"}'
```

- only canonical field names are accepted (others are ignored)
- records `reviewed_fields[field] = {original, corrected}` and `review_note`
- clears `flags`, sets `validation_status = valid`
- keeps the denormalised search columns in sync
- when `OCR_EXPORT_FIXTURES=true`, appends the correction to
  `documents/ocr/_fixtures/export.jsonl` — this is how the golden set is built
  without hand-labelling.

### GET /api/v1/ocr (filters)

`entity_type`, `source_file`, `validation_status`, `issuer_name`, `search`
(patient name / bill no / issuer), `tenant_service_id`, plus `skip` / `limit`.
The review queue is simply `?validation_status=needs_review`.

---

## 6. Configuration

All settings live in `app/core/config.py` and are overridable in `.env`:

| Setting | Default | Purpose |
|---|---|---|
| `OCR_ENGINE` | `auto` | `auto` \| `paddle` \| `rapidocr` \| `tesseract` \| `remote` |
| `OCR_LANG` | `en` | `en` now; `ne`/`hi` once Devanagari is enabled |
| `OCR_REMOTE_URL` | `""` | Remote OCR service base URL; required for `OCR_ENGINE=remote` |
| `OCR_REMOTE_TOKEN` | `""` | Bearer token shared with the remote OCR service |
| `OCR_REMOTE_TIMEOUT_SECONDS` | `180` | HTTP timeout for upload and remote inference |
| `OCR_DPI` | `300` | Rasterisation DPI |
| `OCR_MAX_PAGES` | `10` | Pages OCR'd per PDF |
| `OCR_MAX_FILES` | `20` | Files per request |
| `OCR_MAX_FILE_MB` | `25` | Per-file size cap |
| `OCR_SYNC_MAX_FILES` | `5` | Above this, `sync=true` degrades to background |
| `OCR_NORMALIZE_DEVANAGARI` | `false` | Map Devanagari digits to ASCII |
| `OCR_CONFIDENCE_THRESHOLD` | `0.70` | Auto-accept confidence floor |
| `OCR_AUTO_ACCEPT` | `false` | Never auto-accept until the golden set exists |
| `OCR_EXPORT_FIXTURES` | `false` | Write corrections to the golden-set file |
| `OCR_LLM_ENABLED` | `false` | Enable the ollama pass |
| `OCR_LLM_MIN_CONFIDENCE` | `0.60` | Below this, a free-text field is an LLM target |
| `OLLAMA_BASE_URL` | `http://host.docker.internal:11434` | Ollama endpoint |
| `OLLAMA_MODEL` | `qwen2.5:3b` | Structuring model |
| `OLLAMA_TIMEOUT_SECONDS` | `60` | Per-call timeout |

Storage:

| Setting | Default | Purpose |
|---|---|---|
| `OCR_STORAGE_PATH` | `""` | Empty ⇒ `$DOCUMENTS_PATH/ocr` (i.e. `documents/ocr`) |

For remote PaddleOCR, set `OCR_ENGINE=remote`, `OCR_REMOTE_URL` to the public
base URL exposed by the Kaggle service, and `OCR_REMOTE_TOKEN` to the same
secret configured in Kaggle. The app sends one PNG per scanned page (or image)
to `POST /v1/ocr` with `lang` and expects `{"tokens": [{"text", "bbox", "conf"}]}`.
Bounding boxes must be in pixels relative to the submitted image. Digital PDF
text extraction and the remaining extraction/validation pipeline stay local;
PDF pages are rasterized locally before being sent to Kaggle.

Key layout: `{root}/{yyyy}/{mm}/{document_id}/original.{ext}`.
`LocalDocumentStore` rejects keys escaping the root (path-traversal guard) and
uses atomic writes. Swapping to MinIO/S3 means implementing `DocumentStore`
(`put`/`get`/`exists`/`delete`) and pointing `get_document_store()` at it —
no pipeline code changes.

### Enabling the local LLM

```bash
# 1. Ollama must listen on all interfaces, not just loopback:
#    systemd:  sudo systemctl edit ollama
#              [Service]
#              Environment="OLLAMA_HOST=0.0.0.0:11434"
#    (check: ss -ltnp | grep 11434  →  0.0.0.0:11434)
# 2. Pull the model
ollama pull qwen2.5:3b
# 3. Point the container at the host and turn it on
docker compose up -d          # api service now has host.docker.internal:host-gateway
# .env: OCR_LLM_ENABLED=true
```

The container already has an `extra_hosts: host.docker.internal:host-gateway`
entry so `OLLAMA_BASE_URL` works out of the box. Ollama itself is **not** part
of `docker-compose.yml` by design — it runs on the host.

---

## 7. Extraction layers in detail

### Anchors (`extract.py`)

`FIELD_ANCHORS` maps a canonical field to an ordered regex list; earlier
patterns win. A hit captures the text *after* the label on the same line; if
nothing follows, the next line is used (skipped if it looks like another label
or a table header).

Design rules for adding an anchor:

1. Put the most specific pattern first (`patient\s*contact` before `contact`).
2. Tolerate OCR splits in the label itself (`patie\s*nt`).
3. Never let a label match the start of a longer label — the bare `patient`
   pattern has a negative lookahead for `type|id|no|code|category|name|sex|...`.
4. Numeric fields (`contact`, `*_no`, `*_pan`, `issuer_phone`) are
   digit-extracted from the remainder instead of taking the whole string.

Before matching, a small repair pass rewrites the most common label misreads:
"PAN **Na**:", "Bill **N0**:" → "PAN **No**:", "Bill **No**:" (label-adjacent
only, so values are never rewritten). Numeric fields also tolerate letter
lookalikes when the token already contains a digit — "6O/M" is age 60, while
"Hospital" is left alone.

Issuer fields are restricted to the top 35% of the page so a "Phone:" in the
patient block never lands in `issuer_phone`.

### Table reconstruction (`extract.py`)

1. Find the header row: a line with ≥2 known header words
   (`sn`, `description`, `particulars`, `qty`, `rate`, `amount`, ...), tolerating
   merged cells ("SN Description" is split into two columns).
2. Cluster the x-centres of header tokens into columns; order left→right.
3. For each body row, assign every token to its nearest column centre.
4. Text tokens that fall into a numeric column are moved to the nearest text
   column ("3 X-Ray Chest" stays a description even if it starts with `3`).
5. Rows that OCR merged into a single token are **dropped and counted**
   (`unparsed_rows`), not guessed — a wrong amount is worse than a missing row.
6. A table that runs onto the next page without repeating its header keeps the
   previous page's column map (`continuation` in the debug payload), so items
   are accumulated across pages instead of being lost.

### Dates

`bill_date_bs` / `bill_date_ad` are derived from whichever was found; a failed
round-trip (invalid BS date) is dropped and flagged, never stored.

### Validation and confidence (`validate.py`)

`overall_confidence` = mean of the per-field composite scores. Each composite is
`0.45 × token_confidence + 0.25 × anchor_quality + 0.20 × checks_passed +
0.10 × llm_agreement`, where `token_confidence` is the **minimum** OCR
confidence of the tokens under the field's bbox (a single misread digit ruins an
amount), and `llm_agreement` is neutral (0.7) unless the LLM was consulted
(1.0 for agreement, 0.2 for disagreement).

Flags:

| Flag | Meaning |
|---|---|
| `missing_fields` | A required field (`REQUIRED_FIELDS` or any date) is null |
| `sum_mismatch` | `sum(items.amount) ≠ sub_total` |
| `total_mismatch` | `sub_total − discount + vat ≠ total` |
| `vat_mismatch` | `vat ≠ taxable × 13%` (tolerance 2% or ₹2) |
| `words_mismatch` | `in_words` parsed ≠ `total` |
| `date_parse_error` / `date_out_of_range` | Unparseable date; AD date outside −6y..+370d, BS year outside 1975–2100 |
| `date_calendar_mismatch` | BS → AD round-trip disagrees with `bill_date_ad` |
| `pan_format` | `issuer_pan` not 9 digits |
| `contact_format` | `contact` not phone-like |
| `age_out_of_range` | `age` outside 0–120 |
| `negative_amount` | A money field is below zero |
| `low_confidence` | A required field scores below `OCR_CONFIDENCE_THRESHOLD` |

Auto-accept requires `OCR_AUTO_ACCEPT=true`, **zero** flags (any flag sets
`needs_review`), and `overall_confidence >= OCR_CONFIDENCE_THRESHOLD`. Default
is **everything needs review**.

### LLM layer (`llm_extract.py`)

- Never asked for amounts, dates, IDs, or bill numbers.
- Free-text fields only: `issuer_name`, `issuer_address`, `issuer_type`,
  `patient_name`, `address`, `patient_type`, `scheme`, `doctor_name`,
  `in_words`.
- Called only for fields that are missing or below `OCR_LLM_MIN_CONFIDENCE`.
- Uses ollama's native `/api/chat` with `format` = a JSON schema, so the reply
  is parseable without regex herding.
- Three gates, in order: **grounding** (the value must occur in the OCR text),
  **field guards** (domain vocabulary, e.g. `patient_type` must be
  General/OPD/IPD/..., `doctor_name` must carry a Dr./Doctor title and must not
  equal the issuer name, `address` must not equal the issuer address), then
  acceptance as `layer="llm"`, confidence 0.55 — which alone forces review.
- Any failure (timeout, bad JSON, model missing) is logged and ignored; the
  document still completes.

A 3B model is useful but opinionated: expect it to propose the hospital name as
the doctor, or a table header as an address. The guards exist because of that;
if you upgrade the model, re-check `llm.rejected` in `/debug` before relaxing
them.

---

## 8. Profiles (templates)

Profiles are seeded on first use and stored in `ocr_profiles`:

| entity_type | Fields | Required |
|---|---|---|
| `hospital_bill` | all 31 canonical fields | `issuer_name`, `patient_name`, `bill_no`, `total` |
| `prescription` | 7 (patient, doctor, dates, issuer) | `patient_name`, `doctor_name` |

Seeded defaults are versioned (`DEFAULT_PROFILE_VERSION` in `ocr_service.py`).
A GET or an upload upgrades a stale default row **in place** instead of creating
a duplicate; hand-edited profiles (different `name`, or scoped to a
`tenant_service_id`) are never touched.

To support a new document type:

1. Add an entry to `DEFAULT_PROFILES` in `ocr_service.py` (`active_fields`,
   `required_fields`, `issuer_signature`, `table_header_tokens`,
   `arithmetic_rules`).
2. Bump `DEFAULT_PROFILE_VERSION` if existing seeds should be refreshed.
3. Or create a profile through `POST /api/v1/ocr/profiles` and skip step 1.

To add a new **field**:

1. Add the canonical name to `CANONICAL_FIELDS` (`extract.py`) and to
   `CANONICAL_FIELD_NAMES` (`schemas/requests/ocr_request.py`).
2. Add anchors in `FIELD_ANCHORS`, any normalisation in the field loop of
   `extract_fields`, and a validation rule in `validate.py` if it is numeric.
3. If it should be searchable, add a column (model + migration) and set it in
   `OcrService._persist` / `update_fields`.
4. Bump `EXTRACTION_VERSION` and `DEFAULT_PROFILE_VERSION`, then reprocess.

---

## 9. Database

### ocr_results

Identity/provenance: `document_id`, `entity_type`, `source_file`, `file_hash`,
`file_path`, `doc_type`, `template_id`, `extraction_version`, `page_count`.

Pipeline output: `extracted_data` (JSONB, canonical values), `field_confidence`
(JSONB), `extraction_meta` (JSONB: per-field provenance, `items`, validation),
`raw_ocr_data` (JSONB: recognition artifact), `flags` (JSONB),
`overall_confidence`, `validation_status`, `processed_at`.

Review: `reviewed_fields` (JSONB), `review_note`.

Search copies: `issuer_name`, `issuer_key`, `issuer_pan`, `patient_name`,
`patient_id`, `bill_no`, `bill_date_ad`, `bill_date_bs`, `total`.

Constraints: unique `(entity_type, COALESCE(tenant_service_id, 0-uuid),
document_id) WHERE deleted_at IS NULL`; index on `file_hash` for dedupe.

### ocr_jobs

`status` (pending/running/completed/failed), `progress` 0–100, `stage`
(`queued|recognize|extract|validate|done`), `batch_id`, `document_id`,
`source_file`, `entity_type`, `result_id`, `error_message`.

### ocr_profiles

`name`, `entity_type`, `doc_type`, `active_fields`, `field_patterns`,
`required_fields`, `issuer_signature`, `table_header_tokens`,
`arithmetic_rules`, `version`, `is_active`.

All three inherit `Base, SoftDeleteMixin, BaseFieldsMixin`, so they get
`created_at`/`updated_at`/`created_by`/`updated_by`/`deleted_by`/`deleted_at`/
`tenant_service_id`, soft delete, the global `deleted_at IS NULL` filter, and
scoped uniqueness via the `COALESCE(tenant_service_id, NULL_SCOPE_UUID)` sentinel.

### Migrations

- `a3ce35ec7b0f_ocr_model.py` — initial tables.
- `b7c41d9e2f10_ocr_pipeline_columns.py` — everything above that the real
  pipeline needs (hash/path, artifact, flags, review trail, search columns,
  job batch/stage, profile template columns).

```bash
docker exec chatbot-api sh -c 'cd /app && alembic upgrade head'
```

---

## 10. Setup and dependencies

`requirements.txt`:

```
pymupdf>=1.24            # text layer + rasterisation
pillow>=10.0
rapidocr-onnxruntime    # PP-OCR models on ONNX, CPU-only, ~50MB
nepali-datetime         # BS ⇄ AD
opencv-python-headless  # (already present) headless only — no libGL in slim images
```

`rapidocr-onnxruntime` depends on `opencv-python`, which needs `libGL`; the
Dockerfile installs the requirements and then `pip uninstall -y opencv-python`
so the headless build is the only OpenCV in the image. Do not install
`opencv-python` by hand.

PaddleOCR is optional. `recognize.py` prefers a Paddle engine when
`OCR_ENGINE=paddle` (or `auto` and Paddle is importable), supporting both the
2.x (`ocr(..., cls=True)`) and 3.x (`predict`) APIs, and silently falls back to
RapidOCR. Uncommenting `paddlepaddle`/`paddleocr` in `requirements.txt` is all
that is needed — but it adds ~500MB, which is why RapidOCR is the runtime
default.

Engines:

| Engine | Notes |
|---|---|
| `pdf_text` | Not OCR: PyMuPDF words from a digital PDF. Exact text, confidence 1.0. Always preferred. |
| `rapidocr` | Default. PP-OCR v4 models via ONNX Runtime, CPU. |
| `paddle` | Best accuracy when installed; heavyweight. |
| `tesseract` | Last resort, needs the system binary. |

---

## 11. Working on accuracy

1. `POST /api/v1/ocr` the failing bill with `sync=true`.
2. `GET /api/v1/ocr/{result_id}/debug` — read `recognition.pages[0].tokens`:
   is the text wrong (recognition problem) or the rules wrong (extraction)?
3. If recognition: check `engine`, DPI, page rotation. A digital PDF that falls
   to OCR usually means an unusual font/encoding.
4. If extraction: `extraction.debug.anchors` shows which pattern matched and
   what remainder it captured; fix the anchor list.
5. Re-run `POST /{result_id}/reprocess` in a loop — no OCR cost.
6. When it looks right, `PATCH /fields` to record the correction, then bump
   `EXTRACTION_VERSION`.

Rules of thumb learned from real bills:

- Never take "the nearest number" — always require a label.
- Prefer the letterhead band for issuer data; the patient block reuses the same
  words ("Phone", "Address").
- A table header is a strong signal: stop anchor `next-line` fallback there.
- Merged cells are the main table failure; report them, do not guess.
- Keep `age_sex_raw` so a wrong split can be re-derived later.

---

## 12. Known limitations / next steps

- **No auth yet.** OCR endpoints are open. Every result is scoped by
  `tenant_service_id`, so wiring the current user is a controller-level change,
  but until then treat the service as internal-only.
- **English only.** Devanagari OCR needs `OCR_LANG=ne` plus a Paddle/`dev` model
  set; `OCR_NORMALIZE_DEVANAGARI` already maps Devanagari digits.
- **No golden set yet.** `OCR_EXPORT_FIXTURES=true` during review builds one;
  then `OCR_AUTO_ACCEPT` can be turned on with a measured threshold instead of a
  guessed one.
- **Merged table rows** are dropped instead of guessed; they are reported as
  `extraction.debug.table.unparsed_rows` (no flag yet — see §11). A splitter
  using intra-token gaps is the next improvement.
- **Multi-column / two-up invoices** (two logical pages side by side) are not
  segmented; they produce one mixed line stream.
- **Storage is local.** `DocumentStore` is the seam for MinIO/S3; the stored
  original is also what makes `/reprocess` work for legacy rows.
- **Background jobs** use FastAPI `BackgroundTasks`, i.e. same process. A real
  queue (Celery/RQ) is only needed when uploads outgrow one worker.
- **Vision LLMs** (`qwen2.5vl:3b` is already pulled on the host) could replace
  the OCR step for hard scans, but they are far more expensive and harder to
  ground; keep the deterministic pipeline as the baseline.

---

## 13. Related modules

Follows the same conventions as `app/modules/roles/` (the reference module):
base columns, soft delete, scoped uniqueness, `ApiResponse`, and
`controller → service → repository → model`.
