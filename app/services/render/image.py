"""Image editor exports (layer compositions or a single edited image) with Pillow."""
from __future__ import annotations

from pathlib import Path
from typing import Callable

from PIL import Image, ImageOps

from app.services.render.color import apply_ops, effect_ops, vignette_overlay
from app.services.render.compose import compose_image_layers, parse_color
from app.services.render.ffmpeg import RenderError

IMAGE_FORMATS = {"png": "image/png", "jpeg": "image/jpeg", "webp": "image/webp"}
QUALITY = {"high": 95, "standard": 88, "draft": 75}


def required_image_assets(document: dict, options: dict) -> list[str]:
    layers = [layer for layer in document.get("imageLayers") or [] if layer.get("visible", True)]
    if document.get("imageLayers"):
        return sorted({layer["assetId"] for layer in layers if (layer.get("type") or "image") == "image" and layer.get("assetId")})
    if options.get("asset_id"):
        return [options["asset_id"]]
    raise RenderError("Add image layers or choose an image asset to export.")


def save_image(result: Image.Image, destination: Path, output_format: str, options: dict) -> None:
    quality = QUALITY.get(options.get("quality", "standard"), 88)
    if output_format == "jpeg":
        result.convert("RGB").save(destination, "JPEG", quality=quality, optimize=True)
    elif output_format == "webp":
        result.save(destination, "WEBP", quality=quality)
    else:
        result.save(destination, "PNG", optimize=False)


def render_image(document: dict, resolve_asset: Callable[[dict], Path], destination: Path, output_format: str, options: dict) -> None:
    if output_format not in IMAGE_FORMATS:
        raise RenderError(f"Unsupported image format: {output_format}")
    assets = {asset["id"]: asset for asset in document.get("assets") or []}
    resolution = float(options.get("resolution", 1.0))
    canvas = document.get("canvas") or {}
    loaded: dict[str, Image.Image] = {}

    def load(asset_id: str | None) -> Image.Image | None:
        if not asset_id or asset_id not in assets:
            return None
        if asset_id not in loaded:
            try:
                with Image.open(resolve_asset(assets[asset_id])) as opened:
                    loaded[asset_id] = ImageOps.exif_transpose(opened).convert("RGBA")
            except (OSError, Image.DecompressionBombError) as exc:
                raise RenderError(f'Could not decode "{assets[asset_id].get("name")}" for export.') from exc
        return loaded[asset_id]

    opaque = output_format == "jpeg" or options.get("background") == "canvas"
    background = parse_color(canvas.get("background"), (21, 22, 25, 255)) if opaque else None
    if document.get("imageLayers"):
        width = max(1, round(int(canvas.get("width") or 1080) * resolution))
        height = max(1, round(int(canvas.get("height") or 1080) * resolution))
        result = compose_image_layers(document, load, width, height, background)
    else:
        asset_id = options.get("asset_id")
        source = load(asset_id)
        if source is None or assets[asset_id].get("kind") != "image":
            raise RenderError("Choose an image asset to export.")
        if resolution != 1:
            source = source.resize((max(1, round(source.width * resolution)), max(1, round(source.height * resolution))), Image.Resampling.LANCZOS)
        ops, vignette = effect_ops(document.get("effects") or [], asset_id, (document.get("colorAdjustments") or {}).get(asset_id))
        result = apply_ops(source, ops, resolution)
        if vignette > 0:
            result.alpha_composite(vignette_overlay(result.width, result.height, round(vignette, 3)))
        if background:
            flat = Image.new("RGBA", result.size, background)
            flat.alpha_composite(result)
            result = flat
    save_image(result, destination, output_format, options)
