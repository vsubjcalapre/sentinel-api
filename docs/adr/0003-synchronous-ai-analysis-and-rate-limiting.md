# Synchronous Gemini AI Analysis with DB-backed rate limiting

Status: accepted

Vercel serverless functions enforce a 10-second `maxDuration` and terminate background threads once a response is returned, so `sentinel-api` executes Gemini 2.5 Flash **AI Analysis** synchronously over `httpx` under a bounded 4.5-second timeout rather than introducing an external queue or worker. Both initial **Observation** submission/edit calls and `POST /v1/me/observations/{uuid}/ai/retry` upsert the single `ai_analysis` row keyed by `(observation_uuid, analysis_type)`, enforce the server-side `"AI-assisted suggestion — not verified"` disclaimer, and cap abuse through DB-backed rate limits over `ai_analysis` and `audit_log` (60-second per-Observation cooldown, 5 retries per Contributor per hour, and 10 global Gemini requests per minute) without requiring Redis.

## Consequences

- AI failures (timeout, HTTP error, malformed output, missing `GEMINI_API_KEY`, insufficient input, or rate limits on submission/edit) record `status = 'failed'` with a closed sanitized server-side error code and never block **Observation** submission, editing, or review.
- `POST /v1/me/observations/{uuid}/ai/retry` returns `200 OK` with `AI_ANALYSIS_COMPLETED` or `AI_ANALYSIS_UNAVAILABLE` (replacing the queued async code), or `429 RATE_LIMITED` with a `Retry-After` header before touching Gemini or the **Audit Log**.
- Only non-PII text fields and at most one EXIF-stripped photo (`exif_stripped_at IS NOT NULL`) are sent to Gemini; **Exact Location**, **Public Location**, Contributor identity, and unstripped media never leave the backend, and **AI Analysis** is never exposed on public endpoints.
