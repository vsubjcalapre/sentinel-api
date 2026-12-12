# BioMap Leyte API (`sentinel-api`) development

## Run locally

From the repository root:

```sh
python3 -m pip install -r requirements.txt
python3 app.py
```

The local server listens on `127.0.0.1:5000` by default. Set `PORT` to change the
port. The health endpoint is `GET /v1/health` (with `GET /api/health` kept as a
backwards-compatible alias) and the OpenAPI 3.1 contract is served at
`GET /v1/openapi.json`; both work without Supabase or Gemini credentials
configured.

## Test

```sh
python3 -m pytest -q
```

Tests mock external clients and HTTP transports; they do not need a Supabase
project or credentials. `Settings.from_environment()` does not load `.env`
automatically so tests stay isolated from local environment files; `.env` is
loaded only when running `python3 app.py` directly.

## Environment variables

All runtime configuration is parsed in `sentinel_api/config.py` (`Settings`).
`Settings.from_environment()` validates the format of any provided variables
while allowing unset integration credentials so health-only startup succeeds.
Adapters validate their required variables at construction time via
`Settings.require_supabase()`, `require_jwt_verification()`,
`require_storage()`, `require_gemini()`, and `require_cron()`.

- `CORS_ALLOWED_ORIGINS`: comma-separated, explicit HTTP(S) origins. Defaults
  to an empty allow-list. Wildcards are rejected.
- `SUPABASE_URL`: Supabase project base URL (`http` or `https`, no path).
- `SUPABASE_SERVICE_ROLE_KEY`: Supabase `service_role` key (`sb_secret_*` or
  `service_role` JWT) used for all server-side database and storage calls
  (`SUPABASE_KEY` is accepted only as a deprecated fallback when
  `SUPABASE_SERVICE_ROLE_KEY` is unset).
- `SUPABASE_JWKS_URL`: optional explicit HTTP(S) JWKS endpoint for local
  Supabase JWT verification. When unset, defaults to
  `{SUPABASE_URL}/auth/v1/.well-known/jwks.json` if `SUPABASE_URL` is set.
- `SUPABASE_JWT_SECRET`: optional legacy HS256 signing secret fallback for local
  Supabase JWT verification.
- `SUPABASE_JWT_AUDIENCE`: optional expected JWT `aud` claim (defaults to
  `authenticated`).
- `STORAGE_BUCKET`: private Supabase Storage bucket name for Observation media.
- `GEMINI_API_KEY`: Gemini API key used for server-side **AI Analysis**.
- `CRON_SECRET`: shared secret authenticating scheduled **Retention Purge**
  requests.
- `PUBLIC_WEB_BASE_URL`: optional HTTP(S) base URL of the public web app (no
  path). When set, `GET /v1/privacy-notice` turns a stored relative notice
  `url` (such as `/privacy`) into an absolute URL; when unset, the `url` is
  returned as stored.
- `PORT`: optional local development port (default `5000`).

## Service-role & secret handling (ADR-0001)

- `sentinel-api` connects to Supabase exclusively with
  `SUPABASE_SERVICE_ROLE_KEY` — via `get_supabase()` for database/RPC calls
  (`SupabaseDatabase`) and via `SupabaseStorage` over the shared gated HTTP
  client (`build_gated_http_client()`), both validated through
  `Settings.require_supabase()`. Non-service-role keys (such as `anon` or
  `sb_publishable_*` keys) are rejected.
- Because `service_role` bypasses PostgreSQL RLS, `sentinel-api` is the sole
  enforcement point for local Supabase JWT verification, **Reviewer** and
  **Administrator** RBAC, **Contributor Consent** gating, and **Public Visitor**
  privacy projections (**Exact Location** and **AI Analysis** must never be
  exposed publicly). Every protected route must authenticate and authorize
  before touching the database.
- Never expose `SUPABASE_SERVICE_ROLE_KEY`, `SUPABASE_JWT_SECRET`,
  `GEMINI_API_KEY`, or `CRON_SECRET` to browser or Android clients, HTTP
  responses, or logs. Secret fields on `Settings` and adapter configs use
  `repr=False` to prevent accidental leakage.

## Photo uploads & EXIF stripping (ADR-0002)

- Photos (up to 10 MB) are uploaded directly by clients to the private Supabase
  Storage bucket via short-lived signed upload URLs issued by `POST /v1/uploads`
  (`SupabaseStorage.create_signed_upload_url`), avoiding Vercel's 4.5 MB
  serverless request body limit.
- The `observation-media` bucket must be configured separately in Supabase as
  private, with a 10 MB (`10485760` byte) file size limit and allowed MIME types
  `image/jpeg`, `image/png`, and `image/webp`. `STORAGE_BUCKET` selects the
  bucket; setting it does not create or configure the bucket.
- `POST /v1/uploads` (`{fileType, fileSize}` → 201 `{mediaId, uploadUrl,
  storagePath, expiresAt}`) inserts the unattached `observation_media` row
  *before* signing, uses `storage_path = observations/<media uuid>` (never the
  account ID), and never enables upsert on the signed upload URL, so a reused
  token cannot overwrite an existing object. `expiresAt` is read from the
  upload token's `exp` claim, falling back to issue time + 2 hours only when the
  claim is absent.
- `POST /v1/uploads/{uuid}/complete` (uploader only, idempotent) runs
  `process_uploaded_media` in `sentinel_api/media.py`: it downloads the
  object, checks its real type and size from the bytes, re-encodes it with
  Pillow without any metadata (EXIF, GPS, XMP, ICC, PNG text), bakes in EXIF
  orientation, shrinks the long edge to at most 4096 px (never enlarges),
  overwrites the object (`SupabaseStorage.overwrite_object`), and
  only then stamps `observation_media.exif_stripped_at` and the real
  `file_size`. Refused files (413/415) are deleted from Storage. Observation
  attach reuses the same function.
- Never issue signed read URLs (`SupabaseStorage.create_signed_read_url`) for
  media whose `exif_stripped_at` is `NULL`. Unattached uploads are never
  readable via signed URLs and are removed by the 24-hour **Retention Purge**.

## Contributor Consent & profile (issue #6)

- `GET /v1/privacy-notice` is public. `GET /v1/me`, `PATCH /v1/me`, and
  `POST /v1/me/consent` need a session but never current **Contributor
  Consent**, so a user can always read their profile, give or renew Consent,
  and correct their display name or **Attribution Preference**.
- Every other write route (submit, sync, uploads, AI retry) must use
  `@require_current_consent`.
- `POST /v1/me/consent` saves the notice, consent time, and license time in one
  `UPDATE` of the caller's `profile` row (`profile_consent_complete_chk`). The
  server sets both times; clients never send them.
- Missing or outdated Consent is always 403 `CONSENT_REQUIRED`, which clients
  must not retry. The database consent trigger (SQLSTATE 42501 with its
  Consent message) surfaces as `ConsentRejectedByDatabaseError`, which maps to
  the same 403; any other 42501 stays a 503.

## API rules

- Define HTTP routes in `app.py` (under the `/v1` Blueprint); keep shared logic
  in `sentinel_api/`.
- Every JSON API response uses `{data, feedback: {opCode, message}}`, with the
  explicit exception of raw contract/export documents (`GET /v1/openapi.json`
  and CSV report exports). Register operation codes and their plain
  client-facing messages only in `sentinel_api/operation_codes.py`.
- Record security-relevant actions exclusively through `sentinel_api/audit.py`
  (`record_audit_event`) using closed `AuditAction` and `AuditEntityType` enums
  and canonical UUIDs — never write **Observation** content or PII to the
  **Audit Log**.
- Never return exception text to clients. Unexpected and database exceptions
  are logged server-side; do not log request bodies, IP addresses, bearer
  tokens, or secret environment variables.
- Configure browser origins through `CORS_ALLOWED_ORIGINS`; do not use `*`.
- Session authentication is intentionally fail-closed until the local JWT
  verifier is configured. A parsed bearer token alone is not a session.
- The database adapter allows one page of at most 100 rows or one batch of at
  most 100 rows per call. Supabase requests use HTTP/1.1 and share a process-wide
  limit of six concurrent requests. Vercel's function timeout is set to 10
  seconds; keep request work bounded below that limit.
- Batch writes use the schema's unique `uuid` with PostgREST merge-upsert so
  offline **Draft** sync requests can be replayed without inserting duplicate
  rows.
- Use canonical domain terminology from `GLOSSARY.md`. Architectural decisions
  live in `docs/adr/`. The schema source is
  `../sentinel-specs/development/migration/`; read
  `../sentinel-specs/analysis/business-logic-v1.1.md` for product behavior.
