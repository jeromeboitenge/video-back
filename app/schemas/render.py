from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, model_validator

RENDER_FORMATS = {"video": {"mp4", "webm", "gif"}, "image": {"png", "jpeg", "webp"}, "frame": {"png", "jpeg", "webp"}, "audio": {"m4a", "wav"}}


class RenderRequest(BaseModel):
    kind: Literal["video", "image", "frame", "audio"]
    format: Literal["mp4", "webm", "gif", "png", "jpeg", "webp", "m4a", "wav"]
    resolution: float = Field(default=1.0, ge=0.25, le=1.0, description="Fraction of the project canvas size")
    quality: Literal["high", "standard", "draft"] = "standard"
    fps: float | None = Field(default=None, ge=1, le=120, description="Override the project frame rate")
    include_audio: bool = True
    asset_id: str | None = Field(default=None, max_length=100, description="Image asset to export when the project has no image layers")
    background: Literal["transparent", "canvas"] = "transparent"
    time: float | None = Field(default=None, ge=0, le=86400, description="Timeline time in seconds for frame exports")

    @model_validator(mode="after")
    def validate_format(self):
        if self.format not in RENDER_FORMATS[self.kind]:
            raise ValueError(f"{self.format} is not a valid {self.kind} export format")
        return self

    def options(self) -> dict:
        return self.model_dump(exclude={"kind", "format"}, exclude_none=True)


class RenderJobResponse(BaseModel):
    id: str
    project_id: str
    project_revision: int
    kind: str
    output_format: str
    options: dict
    status: Literal["queued", "running", "completed", "failed", "cancelled"]
    progress: float
    error: str | None
    output_size: int | None
    output_mime: str | None
    output_name: str | None
    output_info: dict | None
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None

    model_config = {"from_attributes": True}
