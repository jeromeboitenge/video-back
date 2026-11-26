# Backend development status

Status reflects implemented code and verification evidence from 2026-11-26.

| Feature | Backend | Database | Verification | Status |
|---|---|---|---|---|
| Authentication | Password hashing, JWT access tokens, owner/admin dependencies | Users, admin role | HTTP API tests; browser E2E (wrong password rejected, registration) | Implemented |
| Projects | Owner-scoped create/list/fetch/update/delete, revision-checked saves (`409` on conflict), version snapshots/restore; deleting a project removes its layers, versions, render jobs and export files | Project JSON, `project_image_layers`, `project_versions`, revisions | API tests; browser E2E save → refresh → reopen → delete | Implemented |
| Image-editor layers | Typed validation of image, text and shape layers; relational mirror with type-specific JSON properties | Migrations `0006`, `0009`, `0010` | API tests (round trip, validation errors), E2E | Implemented |
| Media | Authenticated upload (type allowlist, signature checks, size limit), list, content, delete | Metadata rows; bytes on disk under `MEDIA_ROOT` | API tests; E2E uploads of real MP4/PNG/WAV | Implemented |
| Server rendering | Render jobs for MP4 (H.264/AAC), WebM (VP9/Opus), PNG/JPEG/WebP, M4A/WAV; timeline compositing (tracks, trims, speed, transforms, keyframes, fades, effects, titles/captions with animation), audio mixing (volume, speed with pitch preserved, fades, mute), image-layer composition (blend modes, crop, ellipse mask, text, shapes); progress, cancellation, timeouts, failure messages, download | `render_jobs` (migration `0011`); files under `RENDER_ROOT` | pytest renders real media and probes codecs/duration/dimensions/audio and checks pixels; E2E downloads and inspects MP4 (grayscale effect, audio level), PNG (layer pixel), WAV | Implemented |
| Background worker | Embedded thread or `python -m app.worker`; atomic job claiming; stale-job detection via heartbeat; graceful SIGTERM | Uses `render_jobs` | E2E run with the embedded worker (SQLite) and the external worker (PostgreSQL 16) | Implemented |
| PostgreSQL | psycopg URL support | All migrations | `alembic upgrade`/`downgrade`/`upgrade` and the full browser E2E on a local PostgreSQL 16 | Implemented |
| Administration | Admin-protected reports, organizations, support, audit, settings | SQLAlchemy records | Existing API tests | Implemented (no full RBAC) |
| Object storage (S3) | Not implemented; local/mounted disk only | — | — | Planned |

## Verification commands

```bash
.venv/bin/python -m pytest                  # 19 tests, including real renders
.venv/bin/alembic upgrade head
```

## Known limitations

- Rendering is CPU-bound Python compositing: about 5 s of processing per output second at 1080×1920 on an 8-core machine. Long timelines need patience or reduced resolution.
- Manrope (the editor default) is bundled, so default titles match the editor; Arial/Georgia rely on host fonts (metric-compatible Liberation fonts on Linux). Italic Manrope uses a sans-serif italic fallback, while browsers synthesize an oblique. Line wrapping can differ by a word in edge cases.
- No reverse playback, speed ramps, transition library beyond fades, LUTs, or chroma key in the renderer (the editor does not offer them either).
- Media files must be uploaded to the account before server rendering (the editor does this automatically).
- Docker images and the Compose `app` profile were not built in this environment (no Docker daemon access); the Windows PowerShell scripts were not executed (no Windows host).

## Next backend work

1. Object storage adapter (S3-compatible) for media and exports, with signed download URLs.
2. Faster renderer path (FFmpeg filter graphs for static layouts, or GPU compositing) and export presets.
3. Refresh tokens and rate limiting for uploads and render requests.
4. Retention policy for old exports and orphaned media.
