# Use Supabase service role in sentinel-api with Python RBAC

Status: accepted

`sentinel-api` connects to Supabase with `SUPABASE_SERVICE_ROLE_KEY` rather than `SUPABASE_ANON_KEY` + forwarded user tokens, while verifying Supabase JWTs locally and enforcing RBAC and Contributor Consent in Python. This aligns with `sentinel-specs/development/migration/v1.0.0.sql`, which revokes all client writes, blocks `anon` from reading `observation` directly (so `exact_location` is never reachable outside the API), restricts `authenticated` reads to own rows (preventing per-user trails), and grants privileged RPCs (`has_current_consent`, `report_observation_counts`, `run_retention_purge`, `erase_contributor`) exclusively to `service_role`.

## Consequences

- `sentinel-api` is the sole enforcement point for Reviewer/Administrator authorization, Contributor Consent gating, and public privacy projections; every route must authenticate and authorize before touching the database.
- `CLAUDE.md` must be updated to replace the earlier anon-key-only rule with strict service-role handling guidelines (never expose the key to clients or logs).
