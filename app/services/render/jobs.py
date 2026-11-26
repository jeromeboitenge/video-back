"""Render job lifecycle: validation, claiming, processing and the worker loop."""
from __future__ import annotations

import logging
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from PIL import Image
from sqlalchemy import select, update
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import settings
from app.database.session import SessionLocal
from app.models.media_asset import MediaAsset
from app.models.render_job import RenderJob
from app.services.media_storage import media_path
from app.services.render.ffmpeg import RenderError, probe
from app.services.render.image import IMAGE_FORMATS, render_image, required_image_assets, save_image
from app.services.render.video import AUDIO_FORMATS, VIDEO_FORMATS, RenderCancelled, build_plan, render_frame, render_timeline

logger = logging.getLogger(__name__)
FORMATS = {"video": VIDEO_FORMATS, "image": IMAGE_FORMATS, "frame": IMAGE_FORMATS, "audio": AUDIO_FORMATS}
EXTENSIONS = {"gif": ".gif", "mp4": ".mp4", "webm": ".webm", "png": ".png", "jpeg": ".jpg", "webp": ".webp", "m4a": ".m4a", "wav": ".wav"}
STALE_AFTER = timedelta(seconds=300)
wake_event = threading.Event()


def now() -> datetime:
    return datetime.now(timezone.utc)


def render_path(output_key: str) -> Path:
    root = Path(settings.render_root).resolve()
    path = (root / output_key).resolve()
    if not path.is_relative_to(root):
        raise RenderError("Invalid render location")
    return path


def required_asset_ids(document: dict, kind: str, options: dict) -> list[str]:
    if kind == "image":
        return required_image_assets(document, options)
    plan = build_plan(document)
    if kind == "audio":
        items = [*plan.audio, *[i for i in plan.video if i.asset.get("kind") == "video"]]
    elif kind == "frame" or (kind == "video" and options.get("format") == "gif"):
        items = plan.video
    else:
        items = [*plan.video, *(plan.audio if options.get("include_audio", True) else [])]
    return sorted({item.asset["id"] for item in items})


def resolve_cloud_assets(db: Session, owner_id: str, document: dict, asset_ids: list[str]) -> dict[str, Path]:
    """Map project asset ids to uploaded files owned by the user; raise a clear error otherwise."""
    assets = {asset["id"]: asset for asset in document.get("assets") or []}
    missing: list[str] = []
    resolved: dict[str, Path] = {}
    for asset_id in asset_ids:
        asset = assets.get(asset_id)
        cloud_id = asset.get("cloudId") if asset else None
        row = db.scalar(select(MediaAsset).where(MediaAsset.id == cloud_id, MediaAsset.owner_id == owner_id)) if cloud_id else None
        path = media_path(row.storage_key) if row else None
        if not path or not path.is_file():
            missing.append(asset.get("name", asset_id) if asset else asset_id)
        else:
            resolved[asset_id] = path
    if missing:
        raise RenderError("Upload these media files to your account before rendering on the server: " + ", ".join(missing))
    return resolved


def claim_next_job(factory: sessionmaker) -> str | None:
    with factory() as db:
        candidates = list(db.scalars(select(RenderJob.id).where(RenderJob.status == "queued").order_by(RenderJob.created_at).limit(5)))
        for job_id in candidates:
            claimed = db.execute(
                update(RenderJob).where(RenderJob.id == job_id, RenderJob.status == "queued")
                .values(status="running", started_at=now(), heartbeat_at=now(), progress=0)
            )
            db.commit()
            if claimed.rowcount == 1:
                return job_id
    return None


def fail_stale_jobs(factory: sessionmaker) -> int:
    with factory() as db:
        cutoff = now() - STALE_AFTER
        result = db.execute(
            update(RenderJob).where(RenderJob.status == "running", RenderJob.heartbeat_at < cutoff)
            .values(status="failed", error="The render worker stopped before this export finished. Start a new export.", finished_at=now())
        )
        db.commit()
        return result.rowcount or 0


def process_job(job_id: str, factory: sessionmaker = SessionLocal) -> None:
    with factory() as db:
        job = db.get(RenderJob, job_id)
        if job is None:
            return
        document, kind, fmt, options, owner_id = job.document, job.kind, job.output_format, dict(job.options or {}), job.owner_id
        project_name = (document.get("project") or {}).get("name") or "export"

    output_key = f"{owner_id}/{job_id}{EXTENSIONS[fmt]}"
    destination = render_path(output_key)
    destination.parent.mkdir(parents=True, exist_ok=True)
    partial = destination.with_name(f".{destination.stem}.partial{destination.suffix}")
    last_write = [0.0]
    deadline = time.monotonic() + settings.render_max_seconds

    def on_progress(value: float) -> None:
        if time.monotonic() - last_write[0] < 0.5 and value < 1:
            return
        last_write[0] = time.monotonic()
        with factory() as session:
            session.execute(update(RenderJob).where(RenderJob.id == job_id).values(progress=round(min(1.0, max(0.0, value)), 4), heartbeat_at=now()))
            session.commit()

    def should_cancel() -> bool:
        if time.monotonic() > deadline:
            raise RenderError(f"The export exceeded the {settings.render_max_seconds}s render time limit.")
        with factory() as session:
            return bool(session.scalar(select(RenderJob.cancel_requested).where(RenderJob.id == job_id)))

    try:
        with factory() as db:
            paths = resolve_cloud_assets(db, owner_id, document, required_asset_ids(document, kind, {**options, "format": fmt}))

        def resolve(asset: dict) -> Path:
            if asset["id"] not in paths:
                raise RenderError(f'"{asset.get("name")}" is not available on the server.')
            return paths[asset["id"]]

        if kind in {"image", "frame"}:
            if kind == "frame":
                save_image(render_frame(document, resolve, options), partial, fmt, options)
            else:
                render_image(document, resolve, partial, fmt, options)
            with Image.open(partial) as check:
                check.verify()
            with Image.open(partial) as check:
                info = {"width": check.width, "height": check.height, "format": check.format, "mode": check.mode}
        else:
            render_timeline(document, resolve, partial, fmt, options, on_progress, should_cancel)
            info = probe(partial).as_dict()
            if kind == "video" and fmt != "gif" and not info.get("has_video"):
                raise RenderError("The encoder produced a file without a video stream.")
        partial.replace(destination)
        safe_name = "".join(ch for ch in project_name if ch.isalnum() or ch in " -_").strip() or "export"
        with factory() as db:
            db.execute(update(RenderJob).where(RenderJob.id == job_id).values(
                status="completed", progress=1, finished_at=now(), heartbeat_at=now(), output_key=output_key,
                output_size=destination.stat().st_size, output_mime=FORMATS[kind][fmt],
                output_name=f"{safe_name}{EXTENSIONS[fmt]}", output_info=info, error=None,
            ))
            db.commit()
    except RenderCancelled:
        partial.unlink(missing_ok=True)
        with factory() as db:
            db.execute(update(RenderJob).where(RenderJob.id == job_id).values(status="cancelled", finished_at=now()))
            db.commit()
    except Exception as exc:  # report every failure on the job instead of crashing the worker
        partial.unlink(missing_ok=True)
        message = str(exc) if isinstance(exc, RenderError) else "The export failed unexpectedly. Check the server logs for details."
        if not isinstance(exc, RenderError):
            logger.exception("Render job %s failed", job_id)
        with factory() as db:
            db.execute(update(RenderJob).where(RenderJob.id == job_id).values(status="failed", error=message[:2000], finished_at=now()))
            db.commit()


def run_worker(stop: threading.Event, factory: sessionmaker = SessionLocal) -> None:
    logger.info("Render worker started")
    last_stale_check = 0.0
    while not stop.is_set():
        try:
            if time.monotonic() - last_stale_check > 30:
                fail_stale_jobs(factory)
                last_stale_check = time.monotonic()
            job_id = claim_next_job(factory)
            if job_id:
                process_job(job_id, factory)
                continue
        except Exception:
            logger.exception("Render worker iteration failed")
        wake_event.wait(settings.render_poll_seconds)
        wake_event.clear()
    logger.info("Render worker stopped")
