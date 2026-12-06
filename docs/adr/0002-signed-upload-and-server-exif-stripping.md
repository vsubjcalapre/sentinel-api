# Direct signed photo uploads with server-side EXIF stripping on attach

Status: accepted

`POST /v1/uploads` issues a short-lived signed upload URL so clients upload photos (up to 10 MB) directly to the private Supabase Storage bucket, avoiding Vercel's 4.5 MB serverless request body limit. When the photo is finalized or attached to an Observation, `sentinel-api` downloads the object, strips EXIF/GPS metadata on the server, overwrites the stored object, and stamps `observation_media.exif_stripped_at`. Signed read URLs are never issued for media whose `exif_stripped_at` is `NULL`.

## Consequences

- Photos up to the schema's 10 MB cap work on Vercel without introducing a separate media proxy server.
- Unattached uploads are never readable via signed URLs and are removed by the 24-hour Retention Purge.
