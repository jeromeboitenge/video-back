from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


BlendMode = Literal[
    "normal", "multiply", "screen", "overlay", "darken", "lighten", "color-dodge", "color-burn",
    "hard-light", "soft-light", "difference", "exclusion", "hue", "saturation", "color", "luminosity",
]


ShapeKind = Literal["rectangle", "rounded-rectangle", "ellipse", "triangle", "star", "polygon", "heart", "arrow", "bubble"]


class ShapeSpec(BaseModel):
    kind: ShapeKind
    width: float = Field(gt=0, le=20000)
    height: float = Field(gt=0, le=20000)
    fill: str = Field(max_length=32)
    stroke: str = Field(max_length=32)
    strokeWidth: float = Field(ge=0, le=200)


class TextSpec(BaseModel):
    model_config = ConfigDict(extra="allow")

    content: str = Field(max_length=2000)
    fontFamily: str = Field(min_length=1, max_length=64)
    fontSize: float = Field(ge=4, le=1000)
    color: str = Field(max_length=32)


class ImageLayer(BaseModel):
    # Unknown layer fields are kept in the stored document so newer editors don't lose data.
    model_config = ConfigDict(extra="allow")

    id: str = Field(min_length=1, max_length=100)
    # Empty for vector (shape/text) layers, which have no media asset.
    assetId: str = Field(default="", max_length=100)
    name: str = Field(min_length=1, max_length=255)
    visible: bool = True
    locked: bool = False
    opacity: float = Field(default=1, ge=0, le=1)
    blendMode: BlendMode = "normal"
    mask: Literal["none", "ellipse"] = "none"
    flipX: bool = False
    flipY: bool = False
    paint: bool = False
    shape: ShapeSpec | None = None
    text: TextSpec | None = None
    x: float = Field(default=0, ge=-100000, le=100000)
    y: float = Field(default=0, ge=-100000, le=100000)
    scale: float = Field(default=1, ge=0.1, le=5)
    rotation: float = Field(default=0, ge=-3600, le=3600)
    cropLeft: float = Field(default=0, ge=0, le=0.9)
    cropTop: float = Field(default=0, ge=0, le=0.9)
    cropRight: float = Field(default=0, ge=0, le=0.9)
    cropBottom: float = Field(default=0, ge=0, le=0.9)

    @model_validator(mode="after")
    def validate_crop_region(self):
        if self.cropLeft + self.cropRight >= 1 or self.cropTop + self.cropBottom >= 1:
            raise ValueError("Image layer crop must leave a visible area")
        if self.shape is not None and self.text is not None:
            raise ValueError("A layer can be a shape or a text layer, not both")
        if not self.is_vector and not self.assetId:
            raise ValueError("Image layers need an assetId unless they are shape or text layers")
        return self

    @property
    def is_vector(self) -> bool:
        return self.shape is not None or self.text is not None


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
    elements: list[dict] = Field(default_factory=list)
    settings: dict = Field(default_factory=dict)

    @model_validator(mode="after")
    def validate_image_layer_assets(self):
        image_asset_ids = {asset.get("id") for asset in self.assets if asset.get("kind") == "image"}
        if any(not layer.is_vector and layer.assetId not in image_asset_ids for layer in self.imageLayers):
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
    expected_revision: int | None = Field(default=None, ge=1)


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
