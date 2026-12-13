# AGENTS.md — NexAuth API

Guide for AI agents and developers working in this repository. Read this first
before touching code — it explains the architecture, conventions, and the
standard "basic feature module" pattern that every new module MUST follow.

## Stack

- **FastAPI** (async) + **SQLAlchemy 2.0** (async, `Mapped`/`mapped_column` style)
- **PostgreSQL** (asyncpg) or **MSSQL** (pyodbc) — chosen by `DB_CONNECTIVITY` env var
- **Alembic** for migrations (script location: `migrations/`)
- Pydantic v2 schemas

## Repository layout

```
app/
├── main.py                        # FastAPI app, mounts /api/v1 (api) and /api/v1/public
├── database.py                    # Base, engine, get_db; registers global soft-delete listener
├── core/config.py                 # settings
├── routers/v1/api.py              # ALL private API routers registered here
├── schemas/                       # shared: response.py (ApiResponse), request.py (ListRequestFilters), pagination_response.py
├── utils/
│   ├── enums/                     # shared enums (plan_tier, industry, service_key_type...)
│   ├── models/mixin/
│   │   ├── base_fields.py         # BaseFieldsMixin — STANDARD columns for every model
│   │   ├── soft_delete.py         # SoftDeleteMixin — adds deleted_at
│   │   ├── audit.py               # AuditMixin — created_by/updated_by/deleted_by (deprecated: use BaseFieldsMixin)
│   │   └── pagination_query_handler.py  # reusable pagination/search/sort engine
│   └── soft_delete.py             # GLOBAL event listener auto-excluding deleted rows
└── modules/
    ├── <feature>/                 # e.g. tenant, roles, department, products ...
    │   ├── controllers/           # FastAPI routers (HTTP layer)
    │   ├── models/                # SQLAlchemy models
    │   ├── repositories/          # data access layer
    │   ├── schemas/
    │   │   ├── requests/          # Pydantic input models
    │   │   └── response/          # Pydantic output models
    │   └── services/              # business logic
```

## THE standard module pattern (read this first)

`app/modules/roles/` is the **reference implementation** of the standard basic
feature module. When creating any new feature module, copy that structure
exactly. Every module ships the SAME endpoints, base columns, and API shape.

### Standard base columns (every model, via `BaseFieldsMixin`)

Every model must inherit `Base, SoftDeleteMixin, BaseFieldsMixin` (see
`app/utils/models/mixin/base_fields.py`). That gives you, automatically:

| Column | Type | Notes |
|---|---|---|
| `created_at` | timestamptz | auto-set, `datetime.now(timezone.utc)` |
| `updated_at` | timestamptz | auto-set + `onupdate` |
| `created_by` / `updated_by` / `deleted_by` | uuid (nullable) | **no FK** — user ids live in several user tables |
| `deleted_at` | timestamptz (nullable) | from `SoftDeleteMixin` |
| `tenant_service_id` | uuid (nullable) | **FK → `tenant_services.id`**, `index=True` — scopes rows to a tenant service |

`tenant_service_id` is OPTIONAL (nullable) but every row is still scoped: rows
with `NULL` belong to one shared "null scope". A row may be created with a null
service id and later reassigned to another valid service id (or set back to null).

### Soft delete

- Every model is soft-deleted via `deleted_at` — records are NEVER hard-deleted.
- A **global listener** (`app/utils/soft_delete.py`, registered in
  `app/database.py`) automatically appends `deleted_at IS NULL` to every SELECT.
- To bypass (e.g. a restore endpoint): `execution_options={"include_deleted": True}`.
- Bulk DELETE = `UPDATE ... SET deleted_at=now WHERE deleted_at IS NULL`.
- There is **no restore endpoint** in the standard module (unnecessary).

### Scoped uniqueness (name/slug)

Names and slugs are **NOT** globally unique. Uniqueness is scoped to
`(tenant_service_id, deleted_at IS NULL)`:

- unique only among ACTIVE rows (soft-deleted rows free the name/slug for reuse)
- the same name/slug may exist under DIFFERENT `tenant_service_id`s
- `NULL` service rows share one scope (PostgreSQL never compares NULLs, so the
  index uses a `COALESCE(tenant_service_id, '00000000-0000-0000-0000-000000000000')`
  sentinel)

Implemented as partial unique indexes in `__table_args__` (see
`app/modules/roles/models/role.py`):

```python
Index(
    "uq_roles_active_name",
    func.coalesce(literal_column("tenant_service_id"), NULL_SCOPE_UUID),
    "name",
    unique=True,
    postgresql_where=text("deleted_at IS NULL"),
),
```

- `literal_column(...)` is REQUIRED — passing a plain string renders it quoted as
  a string literal instead of a column reference.
- In repository queries the sentinel MUST be cast to UUID:
  `cast(NULL_SCOPE_UUID, PgUUID)` inside `func.coalesce(...)`, otherwise asyncpg
  binds it as VARCHAR and PostgreSQL raises a datatype mismatch.
- The service pre-checks `name_exists` / `slug_exists` with the same
  scope logic before insert/update; the DB index is the final backstop.

### Slug generation

Slugs are **auto-generated from `name`** by the service (`slugify` helper:
lowercase, ASCII-folded, hyphen-separated). If the base slug is taken in the
active scope, append `-2`, `-3`, ... until free. Do NOT require a slug in
create requests; regenerate it whenever the name changes.

### Standard API surface (every basic module)

Follow `app/modules/roles/controllers/role_controller.py`. Endpoints:

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/v1/<plural-resource>` | paginated list (`ListRequestFilters` as `Depends`) |
| GET | `/api/v1/<plural-resource>/{id}` | get one (404 if missing) |
| POST | `/api/v1/<plural-resource>` | create (201) |
| PUT | `/api/v1/<plural-resource>/{id}` | update |
| POST | `/api/v1/<plural-resource>/bulk-delete` | bulk soft delete (body: `{"ids": [...]}`) |
| POST | `/api/v1/<plural-resource>/bulk-active` | bulk activate |
| POST | `/api/v1/<plural-resource>/bulk-inactive` | bulk deactivate |

Rules:
- Bulk operations live on action-style subpaths (`/bulk-delete`, `/bulk-active`,
  `/bulk-inactive`) because the single-resource paths don't support bulk.
- Register the router in `app/routers/v1/api.py`:
  `api.include_router(<name>_router, prefix="/<resource>", tags=["<resource>"])`
  (kebab-case prefix, e.g. `/master-data`, `/tenant-services`, `/email-templates`).
- **No** single delete, **no** restore, **no** single status-toggle endpoint in
  the standard surface.

### HTTP conventions

- Every response is wrapped in `ApiResponse` from `app/schemas/response.py`
  (`success`, `message`, `data`, `paginations`, `errors`, `timestamp`).
- List endpoints return `ApiResponse[CollectionResponse]` with
  `paginations=result.pagination`.
- Errors: `ValueError` → 400 (or 404 when message contains "not found");
  unexpected `Exception` → 500. Wrap handler bodies in `try/except`.
- Pagination/search/sort via `ListRequestFilters`
  (`skip`, `limit`, `search`, `order_by`, `sort_order`, `status`) and
  `PaginationQueryHandler.execute_paginated_query(...)` with explicit
  `searchable_fields` / `sortable_fields`.
- Auth is NOT implemented yet. User-tracking params (`created_by`, `updated_by`,
  `deleted_by`) are passed from controllers as `UUID(int=0)` placeholders with a
  `# TODO: Add current_user ...` comment.

### Data flow

`controller → service → repository → model`. Controllers never touch the DB
directly; repositories never raise HTTP exceptions; services raise `ValueError`
for business-rule failures.

## Junction / assignment sync endpoints (replace-all semantics)

Junction tables (e.g. `role_has_modules`, `tenant_service_has_modules`) use a
**replace-all sync** endpoint rather than incremental add/remove. Each call
replaces the whole assignment set for the parent:

- `POST /api/v1/roles/{role_id}/modules` body `{"module_ids": [...]}`
- `POST /api/v1/tenant-services/{service_id}/modules` body `{"module_ids": [...]}`

Semantics (see `RoleService.sync_modules` / `TenantServiceService.sync_modules`):
1. Active rows not in `module_ids` are soft-deleted.
2. Requested rows that are already active are left untouched.
3. Requested rows that were previously soft-deleted are **restored**
   (`deleted_at -> NULL`) — never re-inserted, so row count stays stable.
4. Brand-new rows are created.
5. An empty `module_ids` clears all assignments.

Junction models: `RoleHasModule`, `TenantServiceHasModule`. Both inherit
`Base, SoftDeleteMixin, BaseFieldsMixin` and carry a partial unique index
`(fk1, fk2) WHERE deleted_at IS NULL` so each pair can exist only once among
active rows and can be re-used after soft delete. `TenantServiceHasModule`
overrides the mixin's `tenant_service_id` to be the (non-nullable) FK.
Requests/validation: parent must exist (404), module ids must exist (400),
duplicate ids are deduplicated. See `RoleHasModuleRepository` /
`TenantServiceHasModuleRepository` for the restore/soft-delete primitives.

## Migrations

- Scripts live in `migrations/versions/`. Active config: `alembic.ini` →
  `script_location = migrations`.
- **Always** add new model imports to `migrations/env.py` (it builds
  `target_metadata` from explicit imports) or autogenerate won't see them.
- New migration's `down_revision` = current alembic head (check with
  `alembic heads`). Use `sa.text()` for functional/partial index expressions and
  `op.execute()` for raw DDL.
- Run with: `alembic upgrade head` (inside the `chatbot-api` container works:
  `docker exec chatbot-api sh -c 'cd /app && alembic upgrade head'`).

## Local dev / verification

- The stack runs in Docker: `docker compose up -d` (postgres :5433, redis, api :8010).
- `docker exec chatbot-api` is a working Python env with all deps installed —
  use it to import-check code (`python -c "..."`) since host has no venv.
- Host `python3 -m py_compile <file>` catches syntax errors without deps.
- No test suite / linter config exists yet.

## Known pre-existing issues (do not "fix" blindly)

- `app/modules/brands/` list endpoint is broken: `brand_service.py:79` builds a
  `SimpleNamespace` without a `status` attr that `PaginationQueryHandler`
  requires. Unrelated to soft-delete.
- Several older modules don't yet follow the standard base-column / scoped
  uniqueness conventions — migrate them only when explicitly asked.