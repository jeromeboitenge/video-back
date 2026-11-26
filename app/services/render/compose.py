"""Pillow compositing primitives shared by the image and video renderers."""
from __future__ import annotations

import math

import numpy as np
from PIL import Image, ImageDraw, ImageFilter

from app.services.render.color import apply_ops, effect_ops, vignette_overlay
from app.services.render.fonts import load_font

# The editor previews ellipse masks with `radial-gradient(ellipse, #000 69%, transparent 70%)`,
# whose farthest-corner ellipse reaches ~98% of the half box dimensions.
ELLIPSE_MASK_RATIO = 0.695 * math.sqrt(2)


def parse_color(value: str | None, default: tuple[int, int, int, int] = (0, 0, 0, 255)) -> tuple[int, int, int, int]:
    if not value or not isinstance(value, str) or not value.startswith("#"):
        return default
    raw = value[1:]
    if len(raw) == 3:
        raw = "".join(ch * 2 for ch in raw)
    try:
        if len(raw) == 6:
            return int(raw[0:2], 16), int(raw[2:4], 16), int(raw[4:6], 16), 255
        if len(raw) == 8:
            return int(raw[0:2], 16), int(raw[2:4], 16), int(raw[4:6], 16), int(raw[6:8], 16)
    except ValueError:
        pass
    return default


def _blend(backdrop: np.ndarray, source: np.ndarray, mode: str) -> np.ndarray:
    """Separable blend (W3C compositing spec) with source-over, on float RGBA in 0..1."""
    cb, ab = backdrop[..., :3], backdrop[..., 3:4]
    cs, as_ = source[..., :3], source[..., 3:4]
    if mode == "multiply":
        mixed = cb * cs
    elif mode == "screen":
        mixed = cb + cs - cb * cs
    elif mode == "overlay":
        mixed = np.where(cb <= 0.5, 2 * cb * cs, 1 - 2 * (1 - cb) * (1 - cs))
    else:
        mixed = cs
    cs_eff = (1 - ab) * cs + ab * mixed
    ao = as_ + ab * (1 - as_)
    co = (as_ * cs_eff + ab * cb * (1 - as_)) / np.maximum(ao, 1e-6)
    return np.concatenate([co, ao], axis=-1)


def composite(base: Image.Image, layer: Image.Image, left: int, top: int, blend: str = "normal") -> None:
    """Composite an RGBA layer onto an RGBA base at (left, top), clipping to the base bounds."""
    bw, bh = base.size
    lw, lh = layer.size
    x0, y0 = max(0, left), max(0, top)
    x1, y1 = min(bw, left + lw), min(bh, top + lh)
    if x0 >= x1 or y0 >= y1:
        return
    region = layer.crop((x0 - left, y0 - top, x1 - left, y1 - top))
    if blend == "normal":
        base.alpha_composite(region, (x0, y0))
        return
    back = np.asarray(base.crop((x0, y0, x1, y1)), dtype=np.float32) / 255
    src = np.asarray(region, dtype=np.float32) / 255
    out = _blend(back, src, blend)
    base.paste(Image.fromarray((np.clip(out, 0, 1) * 255 + 0.5).astype(np.uint8), "RGBA"), (x0, y0))


def with_opacity(image: Image.Image, opacity: float) -> Image.Image:
    if opacity >= 0.999:
        return image
    image = image.copy()
    alpha = np.asarray(image.getchannel("A"), dtype=np.float32) * max(0.0, opacity)
    image.putalpha(Image.fromarray(alpha.astype(np.uint8), "L"))
    return image


def place(base: Image.Image, content: Image.Image, cx: float, cy: float, scale: float, rotation: float, opacity: float, blend: str = "normal") -> None:
    """Draw content centered at (cx, cy) after scaling and rotating it clockwise (CSS order: translate, rotate, scale)."""
    if opacity <= 0.001 or content.width == 0 or content.height == 0:
        return
    content = content.convert("RGBA") if content.mode != "RGBA" else content
    bw, bh = base.size
    if abs(rotation % 360) < 1e-6:
        # Fast path: only resize the part of the content that lands on the canvas.
        left = cx - content.width * scale / 2
        top = cy - content.height * scale / 2
        u0 = max(0.0, -left / scale)
        v0 = max(0.0, -top / scale)
        u1 = min(float(content.width), (bw - left) / scale)
        v1 = min(float(content.height), (bh - top) / scale)
        if u0 >= u1 or v0 >= v1:
            return
        iu0, iv0 = int(math.floor(u0)), int(math.floor(v0))
        iu1, iv1 = int(math.ceil(u1)), int(math.ceil(v1))
        piece = content.crop((iu0, iv0, iu1, iv1))
        if abs(scale - 1) > 1e-6:
            size = (max(1, round((iu1 - iu0) * scale)), max(1, round((iv1 - iv0) * scale)))
            piece = piece.resize(size, Image.Resampling.BILINEAR)
        composite(base, with_opacity(piece, opacity), round(left + iu0 * scale), round(top + iv0 * scale), blend)
        return
    if abs(scale - 1) > 1e-6:
        content = content.resize((max(1, round(content.width * scale)), max(1, round(content.height * scale))), Image.Resampling.BILINEAR)
    content = content.rotate(-rotation, resample=Image.Resampling.BILINEAR, expand=True)
    composite(base, with_opacity(content, opacity), round(cx - content.width / 2), round(cy - content.height / 2), blend)


def contain_size(sw: int, sh: int, width: int, height: int) -> tuple[int, int]:
    ratio = min(width / sw, height / sh)
    return max(1, round(sw * ratio)), max(1, round(sh * ratio))


def cover_size(sw: int, sh: int, width: int, height: int) -> tuple[int, int]:
    ratio = max(width / sw, height / sh)
    return max(1, round(sw * ratio)), max(1, round(sh * ratio))


def _wrap(draw: ImageDraw.ImageDraw, text: str, font, max_width: float) -> list[str]:
    wrapped: list[str] = []
    for line in text.split("\n"):
        current = ""
        for word in line.split():
            candidate = f"{current} {word}" if current else word
            if current and draw.textlength(candidate, font=font) > max_width:
                wrapped.append(current)
                current = word
            else:
                current = candidate
        if current:
            wrapped.append(current)
    return wrapped


def render_text_overlay(overlay: dict, width: int, height: int, design_width: int) -> Image.Image:
    """Full-canvas RGBA image for a timed title/caption, matching the browser exporter layout.

    `design_width` is the project canvas width; sizes scale with the output width the same way.
    """
    layer = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    unit = width / 1080
    font_size = max(1, round(float(overlay.get("fontSize", 48)) * unit))
    font = load_font(overlay.get("fontFamily") or "Manrope", (overlay.get("fontWeight") or "bold") == "bold", bool(overlay.get("italic")), font_size)
    draw = ImageDraw.Draw(layer)
    max_width = width * 0.88
    lines = _wrap(draw, str(overlay.get("text", "")), font, max_width)
    if not lines:
        return layer
    align = overlay.get("align") or "center"
    line_height = font_size * 1.2
    content_height = len(lines) * line_height
    position = overlay.get("position", "bottom")
    center_y = height * 0.14 + content_height / 2 if position == "top" else height * 0.86 - content_height / 2 if position == "bottom" else height / 2
    widest = max(draw.textlength(line, font=font) for line in lines)
    box_width = min(max_width, widest + font_size)
    box_left = width * 0.06 if align == "left" else width * 0.94 - box_width if align == "right" else (width - box_width) / 2
    is_caption = overlay.get("kind") == "caption"
    if is_caption:
        draw.rectangle([box_left, center_y - content_height / 2 - font_size * 0.2, box_left + box_width, center_y + content_height / 2 + font_size * 0.2], fill=(0, 0, 0, round(0.66 * 255)))
        text_x = box_left + font_size / 2 if align == "left" else box_left + box_width - font_size / 2 if align == "right" else box_left + box_width / 2
    else:
        text_x = width * 0.06 if align == "left" else width * 0.94 if align == "right" else width / 2
    anchor = {"left": "lm", "right": "rm"}.get(align, "mm")
    positions = [(text_x, center_y - content_height / 2 + line_height * (i + 0.5)) for i in range(len(lines))]
    if not is_caption:
        shadow = Image.new("RGBA", (width, height), (0, 0, 0, 0))
        shadow_draw = ImageDraw.Draw(shadow)
        for line, xy in zip(lines, positions):
            shadow_draw.text(xy, line, font=font, fill=(0, 0, 0, round(0.7 * 255)), anchor=anchor)
        shadow = shadow.filter(ImageFilter.GaussianBlur(max(2, font_size * 0.12) / 2))
        layer = Image.alpha_composite(shadow, layer)
        draw = ImageDraw.Draw(layer)
    stroke = round(float(overlay.get("outlineWidth") or 0) * unit)
    fill = parse_color(overlay.get("color"), (255, 255, 255, 255))
    stroke_fill = parse_color(overlay.get("outlineColor"), (17, 17, 17, 255))
    for line, xy in zip(lines, positions):
        draw.text(xy, line, font=font, fill=fill, anchor=anchor, stroke_width=stroke, stroke_fill=stroke_fill if stroke else None)
    return layer


def text_overlay_transform(overlay: dict, time: float, height: int) -> tuple[float, float, float]:
    """(opacity, y offset in px, scale) for an overlay's entrance/exit animation at `time`."""
    animation = overlay.get("animation") or "none"
    if animation == "none":
        return 1.0, 0.0, 1.0
    length = min(0.5, float(overlay.get("duration", 1)) / 3)
    local = time - float(overlay.get("start", 0))
    remaining = float(overlay.get("duration", 1)) - local
    progress = max(0.0, min(1.0, min(local, remaining) / length)) if length > 0 else 1.0
    eased = 1 - (1 - progress) ** 3
    if animation == "fade":
        return eased, 0.0, 1.0
    if animation == "slide-up":
        return eased, (1 - eased) * height * 0.06, 1.0
    if animation == "zoom":
        return eased, 0.0, 0.6 + 0.4 * eased
    return 1.0, 0.0, 1.0


def render_box_text(layer: dict, width: int, height: int) -> Image.Image:
    """Text layer content in its canvas-sized local box (image editor)."""
    box = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(box)
    size = max(1, round(float(layer.get("fontSize") or 96)))
    font = load_font(layer.get("fontFamily") or "Manrope", (layer.get("fontWeight") or "bold") == "bold", bool(layer.get("italic")), size)
    lines = str(layer.get("text") or "").split("\n")
    align = layer.get("align") or "center"
    x = width * 0.06 if align == "left" else width * 0.94 if align == "right" else width / 2
    anchor = {"left": "lm", "right": "rm"}.get(align, "mm")
    line_height = size * 1.2
    top = height / 2 - len(lines) * line_height / 2
    fill = parse_color(layer.get("color"), (255, 255, 255, 255))
    for index, line in enumerate(lines):
        draw.text((x, top + line_height * (index + 0.5)), line, font=font, fill=fill, anchor=anchor)
    return box


def render_box_shape(layer: dict, width: int, height: int) -> Image.Image:
    box = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(box)
    sw = width * float(layer.get("width") or 50) / 100
    sh = height * float(layer.get("height") or 30) / 100
    bounds = [width / 2 - sw / 2, height / 2 - sh / 2, width / 2 + sw / 2, height / 2 + sh / 2]
    fill = parse_color(layer.get("fill"), (173, 125, 255, 255))
    stroke_width = round(float(layer.get("strokeWidth") or 0))
    outline = parse_color(layer.get("stroke"), (255, 255, 255, 255)) if stroke_width > 0 else None
    shape = draw.ellipse if layer.get("shape") == "ellipse" else draw.rectangle
    shape(bounds, fill=fill)
    if outline:
        # Canvas and SVG center strokes on the edge; Pillow draws them inside the bounds.
        half = stroke_width / 2
        shape([bounds[0] - half, bounds[1] - half, bounds[2] + half, bounds[3] + half], outline=outline, width=stroke_width)
    return box


def apply_crop_and_mask(box: Image.Image, layer: dict) -> Image.Image:
    width, height = box.size
    mask = Image.new("L", (width, height), 0)
    mdraw = ImageDraw.Draw(mask)
    left = width * float(layer.get("cropLeft") or 0)
    top = height * float(layer.get("cropTop") or 0)
    right = width * (1 - float(layer.get("cropRight") or 0))
    bottom = height * (1 - float(layer.get("cropBottom") or 0))
    mdraw.rectangle([left, top, right - 1, bottom - 1], fill=255)
    if layer.get("mask") == "ellipse":
        ellipse = Image.new("L", (width, height), 0)
        rx, ry = width / 2 * ELLIPSE_MASK_RATIO, height / 2 * ELLIPSE_MASK_RATIO
        ImageDraw.Draw(ellipse).ellipse([width / 2 - rx, height / 2 - ry, width / 2 + rx, height / 2 + ry], fill=255)
        mask = Image.fromarray(np.minimum(np.asarray(mask), np.asarray(ellipse)), "L")
    alpha = np.minimum(np.asarray(box.getchannel("A")), np.asarray(mask))
    box = box.copy()
    box.putalpha(Image.fromarray(alpha, "L"))
    return box


def compose_image_layers(document: dict, load_asset_image, width: int, height: int, background: tuple[int, int, int, int] | None) -> Image.Image:
    """Render the image editor composition.

    Layer positions (x/y) are percentages of the canvas; text sizes, stroke widths and blur radii
    are in project canvas pixels and are scaled when the output size differs.
    """
    canvas = document.get("canvas") or {}
    design_w = int(canvas.get("width") or width)
    pixel_scale = width / design_w
    base = Image.new("RGBA", (width, height), background or (0, 0, 0, 0))
    effects = document.get("effects") or []
    adjustments = document.get("colorAdjustments") or {}
    for layer in document.get("imageLayers") or []:
        if not layer.get("visible", True):
            continue
        kind = layer.get("type") or "image"
        vignette = 0.0
        if kind == "image":
            source = load_asset_image(layer.get("assetId"))
            if source is None:
                continue
            ops, vignette = effect_ops(effects, layer["assetId"], adjustments.get(layer["assetId"]))
            fit = source.convert("RGBA").resize(contain_size(source.width, source.height, width, height), Image.Resampling.LANCZOS)
            fit = apply_ops(fit, ops, pixel_scale)
            box = Image.new("RGBA", (width, height), (0, 0, 0, 0))
            box.alpha_composite(fit, ((width - fit.width) // 2, (height - fit.height) // 2))
        elif kind == "text":
            scaled = {**layer, "fontSize": float(layer.get("fontSize") or 96) * pixel_scale}
            box = render_box_text(scaled, width, height)
        else:
            scaled = {**layer, "strokeWidth": float(layer.get("strokeWidth") or 0) * pixel_scale}
            box = render_box_shape(scaled, width, height)
        box = apply_crop_and_mask(box, layer)
        place(
            base, box,
            width / 2 + float(layer.get("x") or 0) * width / 100,
            height / 2 + float(layer.get("y") or 0) * height / 100,
            float(layer.get("scale") or 1), float(layer.get("rotation") or 0),
            float(layer.get("opacity", 1)), layer.get("blendMode") or "normal",
        )
        if vignette > 0:
            base.alpha_composite(vignette_overlay(width, height, round(vignette, 3)))
    return base
