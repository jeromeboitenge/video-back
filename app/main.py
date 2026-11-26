import threading
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.v1.router import router as v1_router
from app.api.v1.admin import router as admin_router
from app.api.v1.renders import router as renders_router
from app.core.config import settings
from app.models import Project, User  # noqa: F401 ensures model metadata is registered


@asynccontextmanager
async def lifespan(_: FastAPI):
    stop = threading.Event()
    worker = None
    if settings.render_worker == "embedded":
        from app.services.render.jobs import run_worker, wake_event

        worker = threading.Thread(target=run_worker, args=(stop,), name="render-worker", daemon=True)
        worker.start()
    try:
        yield
    finally:
        if worker:
            stop.set()
            wake_event.set()
            worker.join(timeout=10)


app = FastAPI(title=settings.app_name, version="0.1.0", description="Versioned API for the Frameforge creative editor.", lifespan=lifespan)
app.add_middleware(CORSMiddleware, allow_origins=settings.allowed_origins, allow_credentials=True, allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"], allow_headers=["Authorization", "Content-Type"], expose_headers=["Content-Disposition"])
app.include_router(v1_router, prefix="/api/v1")
app.include_router(admin_router, prefix="/api/v1")
app.include_router(renders_router, prefix="/api/v1")


@app.get("/api/v1/health", tags=["health"])
def health():
    return {"status": "ok", "service": "frameforge-api"}
