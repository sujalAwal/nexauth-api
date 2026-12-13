# Chatbot RAG Pipeline

Production-ready RAG built on SharePoint + pgvector. Full chunk text is NOT
stored in the vector DB — only embeddings + metadata + a 200-char preview.
Latest content is fetched from SharePoint on-demand at query time.

```
SharePoint Files → Graph API → Extract → Chunk → Embed → Vector DB
                                                          │
User Question → Embed → Vector search (metadata only) ────┤
                                                          ▼
                          Fetch latest content from SharePoint → LLM → Answer + citations
```

## Data model

- `sharepoints` — source of truth for indexed SharePoint files
  (`name`, `uuid`, `url`, `department`, `content_hash`, `last_synced_at`,
  `last_modified_at`, `data`).
- `documents` — per-file ingestion record (`source_type='sharepoint'`,
  `file_path` = sharepoint `url`, `content_hash`, `uuid`, `url`, `web_url`,
  `last_modified_at`).
- `document_chunks` — vector index. Stores `embedding`, `chunk_index`,
  `content_preview` (first 200 chars), `url`, `content_hash`, `chunk_metadata`
  (JSONB: page/sheet/slide, web_url, last_modified_at). **No `chunk_text`.**
  The column is `chunk_metadata`, not `metadata` — `metadata` is reserved by
  the SQLAlchemy Declarative API.

## Key flows

### 1. Index files (`POST /chatbot/sharepoint/index`)
`ChatService.sharepoint_index()` walks a department's SharePoint drives, stores
each file into `sharepoints`, and tracks `department`. If a file's
`last_modified_at`/url changes, `content_hash` is cleared to force a re-sync.

### 2. Sync/ingest (`POST /chatbot/sync` → background job)
`IngestionService.sync_all_documents()`:

- Queries `sharepoints` where `is_file = true`.
- Downloads each file via Microsoft Graph (streamed, in-memory, no disk).
- `content_hash` unchanged → skip (incremental sync).
- Extracts text in-memory (`FileLoader.extract_text_from_bytes`), chunks with
  the deterministic `TextChunker`, embeds in batches.
- Persists embedding + metadata + preview only. Upserts `Document` (keyed by
  `file_path` = url), replaces its chunks, updates `last_synced_at`/`content_hash`.

Parallelism: downloads run concurrently (10 at a time); DB writes commit
sequentially so one bad file never rolls back the others.

### 3. Chat (`POST /chatbot/chat` and `/chat/stream`)
`ChatService`:

1. `RetrievalService.search_with_fallback()` — vector search (cosine, dept
   filtered), relaxed-threshold fallback, then keyword fallback (matches
   `content_preview` + `source_file`). Returns **metadata only**.
2. `RetrievalService.fetch_chunk_contents()` — downloads each matched file from
   SharePoint (on-demand, latest content), re-extracts + re-chunks with the
   same parameters, pulls the chunk at `chunk_index` (clamps to nearest index
   if the file changed).
3. LLM generates with fetched context; citations = SharePoint source name.

## Graph client notes

- Content URLs are fully formed: `https://graph.microsoft.com/v1.0/{url}` and
  passed directly to `get_http_client()` **without** a base_url.
- Do NOT use `base_url=<full content url>` + `GET "/"` — httpx appends the
  request path to the base path, which drops/breaks the content endpoint.
- Auth via `get_graph_token()` (MSAL client credentials).
```

Then index + sync:

```bash
curl -X POST /chatbot/sharepoint/index -H 'Content-Type: application/json' -d '{"department": "it"}'
curl -X POST /chatbot/sync
curl /chatbot/sync/status
```

## Useful settings (`.env`)

- `CHUNK_SIZE=500`, `CHUNK_OVERLAP=50` — must stay identical between ingestion
  and on-demand re-chunking for `chunk_index` to line up.
- `EMBEDDING_MODEL` / `EMBEDDING_DIMENSIONS` — the `document_chunks.embedding`
  column is fixed at 1536.
- `AZURE_CLIENT_ID` / `AZURE_CLIENT_SECRET` / `AZURE_TENANT_ID` — SharePoint Graph auth.
