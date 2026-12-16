# Module Documentation Readme

This directory contains module-specific documentation files for the NexAuth API.

## Available Module Readmes

- [ocr_module.md](./ocr_module.md) - OCR processing module for entity-agnocument OCR extraction

## How to Use

1. Read the specific module's.md file for detailed implementation details
2. Follow the codebase conventions documented in [AGENTS.md](../AGENTS.md)
3. All modules follow the standard pattern: controllers → services → repositories → models
4. Each module ships the same endpoints, base columns, and API shape

## Adding a New Module

1. Create module directory: `app/modules/<new_module>/`
2. Follow the standard structure: controllers/, models/, repositories/, schemas/
3. Copy the pattern from existing modules (roles is the reference implementation)
4. Register the router in `app/routers/v1/api.py`
5. Add module-specific settings to `app/core/config.py` if needed
6. Add migration if new database tables are introduced
7. Add module readme here for documentation

## Module Pattern Reference

The [roles module](/home/midas-awal/app/midas/research-development/nexauth-api/app/modules/roles/) is the reference implementation. Every new module should follow its structure exactly for:
- Base columns (created_at, updated_at, deleted_at, tenant_service_id)
- Soft delete handling
- Scoped uniqueness (name/slug unique per tenant_service_id)
- Standard API surface (CRUD + bulk operations)
- API registration pattern
