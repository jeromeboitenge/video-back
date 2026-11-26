from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


HEX_COLOR = r"^#[0-9a-fA-F]{6}([0-9a-fA-F]{2})?$"
TEXT_LAYER_FIELDS = ("text", "fontSize", "color", "fontFamily", "fontWeight", "italic", "align")
SHAPE_LAYER_FIELDS = ("shape", "fill", "stroke", "strokeWidth", "width", "height")


class ImageLayer(BaseModel):
    id: str = Field(min_length=1, max_length=100)
    type: Literal["image", "text", "shape"] = "image"
    assetId: str | None = Field(default=None, min_length=1, max_length=100)
    name: str = Field(min_length=1, max_length=255)
    visible: bool = True
    locked: bool = False
    opacity: float = Field(default=1, ge=0, le=1)
    blendMode: Literal["normal", "multiply", "screen", "overlay"] = "normal"
    mask: Literal["none", "ellipse"] = "none"
    x: float = Field(default=0, ge=-100000, le=100000)
    y: float = Field(default=0, ge=-100000, le=100000)
    scale: float = Field(default=1, ge=0.1, le=5)
    rotation: float = Field(default=0, ge=-3600, le=3600)
    cropLeft: float = Field(default=0, ge=0, le=0.9)
    cropTop: float = Field(default=0, ge=0, le=0.9)
    cropRight: float = Field(default=0, ge=0, le=0.9)
    cropBottom: float = Field(default=0, ge=0, le=0.9)
    # Text layer properties (canvas pixels for size).
    text: str | None = Field(default=None, max_length=2000)
    fontSize: float | None = Field(default=None, ge=8, le=1000)
    color: str | None = Field(default=None, pattern=HEX_COLOR)
    fontFamily: Literal["Manrope", "Arial", "Georgia"] | None = None
    fontWeight: Literal["normal", "bold"] | None = None
    italic: bool | None = None
    align: Literal["left", "center", "right"] | None = None
    # Shape layer properties (width/height are percentages of the canvas).
    shape: Literal["rectangle", "ellipse"] | None = None
    fill: str | None = Field(default=None, pattern=HEX_COLOR)
    stroke: str | None = Field(default=None, pattern=HEX_COLOR)
    strokeWidth: float | None = Field(default=None, ge=0, le=200)
    width: float | None = Field(default=None, ge=1, le=100)
    height: float | None = Field(default=None, ge=1, le=100)

    @model_validator(mode="after")
    def validate_layer(self):
        if self.cropLeft + self.cropRight >= 1 or self.cropTop + self.cropBottom >= 1:
            raise ValueError("Image layer crop must leave a visible area")
        if self.type == "image" and not self.assetId:
            raise ValueError("Image layers must reference an image asset")
        if self.type == "text" and not (self.text or "").strip():
            raise ValueError("Text layers must contain text")
        if self.type == "shape" and not self.shape:
            raise ValueError("Shape layers must declare a shape")
        return self

    def properties(self) -> dict:
        fields = TEXT_LAYER_FIELDS if self.type == "text" else SHAPE_LAYER_FIELDS if self.type == "shape" else ()
        return {field: getattr(self, field) for field in fields if getattr(self, field) is not None}


class ProjectDocument(BaseModel):
    model_config = ConfigDict(extra="allow")

    version: int = Field(ge=1)
    project: dict = Field(default_factory=dict)
    canvas: dict = Field(default_factory=dict)
    tracks: list[dict] = Field(default_factory=list)
    clips: list[dict] = Field(default_factory=list)
    assets: list[dict] = Field(default_factory=list)
    imageLayers: list[ImageLayer] = Field(default_factory=list)
    effects: list[dict] = Field(default_factory=list)
    textOverlays: list[dict] = Field(default_factory=list)
    settings: dict = Field(default_factory=dict)

    @model_validator(mode="after")
    def validate_image_layer_assets(self):
        image_asset_ids = {asset.get("id") for asset in self.assets if asset.get("kind") == "image"}
        if any(layer.type == "image" and layer.assetId not in image_asset_ids for layer in self.imageLayers):
            raise ValueError("Every image layer must reference an image asset in this project")
        return self


class ProjectCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    document: ProjectDocument


class ProjectSave(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    document: ProjectDocument
    expected_revision: int | None = Field(default=None, ge=1)


class ProjectRestore(BaseModel):
    expected_revision: int = Field(ge=1)


class ProjectResponse(BaseModel):
    id: str
    name: str
    document: dict
    created_at: datetime
    updated_at: datetime
    revision: int

    model_config = {"from_attributes": True}


class ProjectVersionResponse(BaseModel):
    id: str
    project_id: str
    version_number: int
    name: str
    created_at: datetime

    model_config = {"from_attributes": True}
