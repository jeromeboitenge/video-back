# Frameforge API

FastAPI service for accounts, projects, media storage and server-side rendering. Python 3.12+.

## Run locally

```bash
scripts/dev.sh                 # Windows: powershell -ExecutionPolicy Bypass -File scripts\dev.ps1
```

or manually:

```bash
python -m venv .venv && . .venv/bin/activate
pip install -e '.[dev,postgres]'
alembic upgrade head
uvicorn app.main:app --reload
```

API docs: `/docs`. Health: `/api/v1/health`. Tests: `pytest` (includes real FFmpeg/Pillow renders verified by probing the output).

## Configuration

Copy `.env.example` to `.env` (never commit it). Development defaults to SQLite; staging/production require PostgreSQL, a unique `JWT_SECRET` and explicit CORS origins. For PostgreSQL run `docker compose up -d db` and set `DATABASE_URL=postgresql+psycopg://frameforge:frameforge@localhost:5432/frameforge`. `alembic upgrade head` applies migrations for both databases; the app never changes the schema on startup.

Media uploads are stored under `MEDIA_ROOT` (default `./media`, limit `MEDIA_MAX_BYTES`, 500 MiB). Exports are stored under `RENDER_ROOT` (default `./renders`). Use persistent volumes for both in production.

## Rendering

`POST /api/v1/projects/{id}/renders` queues an export of the saved project (`mp4`, `webm`, `png`, `jpeg`, `webp`, `m4a`, `wav`). Jobs are rows in `render_jobs`, processed by:

- `RENDER_WORKER=embedded` (default): a worker thread inside the API process;
- `RENDER_WORKER=external`: separate `python -m app.worker` processes (recommended in production; several may run).

FFmpeg is located through `FFMPEG_PATH`, then `PATH`, then the static binary bundled with the `imageio-ffmpeg` dependency. Titles and text layers in the editor's default font use the bundled Manrope variable font (SIL Open Font License, `app/services/render/font_files/`). Arial and Georgia map to Arial/Georgia on Windows and Liberation Sans/Serif or DejaVu on Linux; `FONT_DIR` adds more fonts. Manrope has no italic face, so italic Manrope text uses the sans-serif italic fallback.

## Other notes

Project responses include an integer `revision`. Clients send it as `expected_revision` when saving or restoring; a stale save returns `409 project_conflict`.

Administrator access is a database role and is never granted through registration: `python -m app.cli create-admin admin@example.com`.

Deployment (Docker Compose with API + worker, or systemd + nginx) is described in the workspace guide `docs/setup.md`.
