from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.responses import FileResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import current_user
from app.core.config import settings
from app.database.session import get_db
from app.models.project import Project
from app.models.render_job import RenderJob
from app.models.user import User
from app.schemas.render import RenderJobResponse, RenderRequest
from app.services.render.ffmpeg import RenderError
from app.services.render.jobs import render_path, required_asset_ids, resolve_cloud_assets, wake_event

router = APIRouter(tags=["renders"])


def owned_job(db: Session, job_id: str, user: User) -> RenderJob:
    job = db.scalar(select(RenderJob).where(RenderJob.id == job_id, RenderJob.owner_id == user.id))
    if not job:
        raise HTTPException(status_code=404, detail="Render job not found")
    return job


@router.post("/projects/{project_id}/renders", response_model=RenderJobResponse, status_code=status.HTTP_202_ACCEPTED)
def create_render(project_id: str, payload: RenderRequest, user: User = Depends(current_user), db: Session = Depends(get_db)):
    project = db.scalar(select(Project).where(Project.id == project_id, Project.owner_id == user.id))
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")
    document = dict(project.document or {})
    options = payload.options()
    try:
        resolve_cloud_assets(db, user.id, document, required_asset_ids(document, payload.kind, {**options, "format": payload.format}))
    except RenderError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    job = RenderJob(owner_id=user.id, project_id=project.id, project_revision=project.revision, kind=payload.kind,
                    output_format=payload.format, options=options, document=document, status="queued", progress=0)
    db.add(job)
    db.commit()
    db.refresh(job)
    if settings.render_worker == "embedded":
        wake_event.set()
    return job


@router.get("/renders", response_model=list[RenderJobResponse])
def list_renders(project_id: str | None = Query(default=None), user: User = Depends(current_user), db: Session = Depends(get_db)):
    query = select(RenderJob).where(RenderJob.owner_id == user.id)
    if project_id:
        query = query.where(RenderJob.project_id == project_id)
    return list(db.scalars(query.order_by(RenderJob.created_at.desc()).limit(50)))


@router.get("/renders/{job_id}", response_model=RenderJobResponse)
def get_render(job_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    return owned_job(db, job_id, user)


@router.post("/renders/{job_id}/cancel", response_model=RenderJobResponse)
def cancel_render(job_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    job = owned_job(db, job_id, user)
    if job.status == "queued":
        job.status = "cancelled"
    elif job.status == "running":
        job.cancel_requested = True
    db.commit()
    db.refresh(job)
    return job


@router.get("/renders/{job_id}/download")
def download_render(job_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    job = owned_job(db, job_id, user)
    if job.status != "completed" or not job.output_key:
        raise HTTPException(status_code=409, detail="This export is not finished yet")
    path = render_path(job.output_key)
    if not path.is_file():
        raise HTTPException(status_code=404, detail="The exported file is no longer available")
    return FileResponse(path, media_type=job.output_mime, filename=job.output_name)


@router.delete("/renders/{job_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_render(job_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)) -> None:
    job = owned_job(db, job_id, user)
    if job.status == "running":
        raise HTTPException(status_code=409, detail="Cancel the export before deleting it")
    if job.output_key:
        render_path(job.output_key).unlink(missing_ok=True)
    db.delete(job)
    db.commit()
