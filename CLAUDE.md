# Sentinel API development

## Run locally

From the repository root:

```sh
python3 -m pip install -r requirements.txt
python3 app.py
```

The local server listens on `127.0.0.1:5000` by default. Set `PORT` to change the
port. The health endpoint is `GET /api/health`.

## Test

```sh
python3 -m pytest -q
```

Tests mock the Supabase client and HTTP transport; they do not need a Supabase
project or credentials.

## Environment variables

- `CORS_ALLOWED_ORIGINS`: comma-separated, explicit HTTP(S) origins. It defaults
  to an empty allow-list. Wildcards are rejected.
- `SUPABASE_URL`: project URL used by the Supabase client.
- `SUPABASE_KEY`: Supabase service-role key used by server-side database calls.
  Keep it secret; never expose it to browser or Android clients.
- `CODE_NAME_WEB_PROXY_KEY`: shared secret required by web-only routes in
  production.
- `CODE_NAME_API_PROXY_KEY`: response proof sent to the trusted web proxy.
- `CORS_ALLOWED_ORIGINS`: explicit allow-list of browser origins. Do not use
  `*`; the local example allows the production web origin.
- `PORT`: optional local development port (default `5000`).

Supabase settings are loaded from `.env` for local development and are required
for database access, including `GET /api/health`.
The web proxy keys are loaded from `.env` locally. In Vercel, web-only routes
reject requests without the matching web proxy key.

## API rules

- Define HTTP routes in `app.py`; keep shared logic in `sentinel_api/`.
- Every response uses `{data, feedback: {opCode, message}}`. Register operation
  codes and their plain client-facing messages only in
  `sentinel_api/operation_codes.py`.
- Never return exception text to clients. Unexpected and database exceptions
  are logged server-side; do not log request bodies, IP addresses, or bearer
  tokens.
- Configure browser origins through `CORS_ALLOWED_ORIGINS`; do not use `*`.
- Session authentication is intentionally fail-closed until a verifier and
  sign-in contract are specified. A parsed bearer token alone is not a session.
- Use `get_supabase(require_server_key=True)` for server-side database calls.
  Client-scoped queries may override the Authorization header with a verified
  caller token; never expose the service-role key to clients.
- The database adapter allows one page of at most 100 rows or one batch of at
  most 100 rows per call. Supabase requests use HTTP/1.1 and share a process-wide
  limit of six concurrent requests. Vercel's function timeout is set to 10
  seconds; keep request work bounded below that limit.
- Batch writes use the schema's unique `uuid` with PostgREST merge-upsert. The
  same request can be replayed without inserting duplicate rows. Enforce
  ownership and workflow rules in database RLS and business logic before adding
  write routes.
- The schema source is `../sentinel-specs/development/migration/`; read
  `../sentinel-specs/analysis/business-logic-v1.1.md` for product behavior.
