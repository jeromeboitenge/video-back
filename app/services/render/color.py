"""Numpy emulation of the CSS filter chain produced by the editor's effect registry.

Mirrors `effectStyle` in the frontend (src/studio/effects.ts) using the W3C Filter
Effects matrices, so server renders match the browser preview.
"""
from __future__ import annotations

import math
from functools import lru_cache

import numpy as np
from PIL import Image, ImageFilter

Op = tuple[str, float]


def effect_ops(effects: list[dict], asset_id: str, adjustment: dict | None) -> tuple[list[Op], float]:
    adj = {"exposure": 0, "contrast": 0, "saturation": 0, "temperature": 0, "tint": 0, **(adjustment or {})}
    ops: list[Op] = []
    vignette = 0.0
    if adj["exposure"]:
        ops.append(("brightness", 1 + adj["exposure"] / 100))
    if adj["contrast"]:
        ops.append(("contrast", 1 + adj["contrast"] / 100))
    if adj["saturation"]:
        ops.append(("saturate", 1 + adj["saturation"] / 100))
    if adj["temperature"] > 0:
        ops.append(("sepia", adj["temperature"] / 200))
    if adj["temperature"] < 0:
        ops.append(("hue-rotate", adj["temperature"] * 0.6))
    if adj["tint"]:
        ops.append(("hue-rotate", adj["tint"] * 0.45))
    for effect in effects or []:
        if effect.get("assetId") != asset_id or not effect.get("enabled"):
            continue
        s = min(100.0, max(0.0, float(effect.get("strength", 0)))) / 100
        kind = effect.get("type")
        if kind == "vivid":
            ops.append(("saturate", 1 + s * 0.8))
        elif kind == "monochrome":
            ops.append(("grayscale", s))
        elif kind == "vintage":
            ops += [("sepia", s * 0.55), ("contrast", 1 + s * 0.12)]
        elif kind == "soft-focus":
            ops.append(("blur", s * 3))
        elif kind == "warm-glow":
            ops += [("sepia", s * 0.3), ("brightness", 1 + s * 0.08)]
        elif kind == "cool-tone":
            ops += [("hue-rotate", -s * 24), ("saturate", 1 + s * 0.15)]
        elif kind == "vignette":
            vignette = max(vignette, s)
    return ops, vignette


def _matrix(name: str, a: float) -> tuple[np.ndarray, np.ndarray]:
    m = np.eye(3, dtype=np.float32)
    off = np.zeros(3, dtype=np.float32)
    if name == "brightness":
        m *= a
    elif name == "contrast":
        m *= a
        off[:] = 0.5 - 0.5 * a
    elif name == "saturate":
        m = np.array([
            [0.213 + 0.787 * a, 0.715 - 0.715 * a, 0.072 - 0.072 * a],
            [0.213 - 0.213 * a, 0.715 + 0.285 * a, 0.072 - 0.072 * a],
            [0.213 - 0.213 * a, 0.715 - 0.715 * a, 0.072 + 0.928 * a],
        ], dtype=np.float32)
    elif name == "grayscale":
        b = 1 - min(1.0, max(0.0, a))
        m = np.array([
            [0.2126 + 0.7874 * b, 0.7152 - 0.7152 * b, 0.0722 - 0.0722 * b],
            [0.2126 - 0.2126 * b, 0.7152 + 0.2848 * b, 0.0722 - 0.0722 * b],
            [0.2126 - 0.2126 * b, 0.7152 - 0.7152 * b, 0.0722 + 0.9278 * b],
        ], dtype=np.float32)
    elif name == "sepia":
        b = 1 - min(1.0, max(0.0, a))
        m = np.array([
            [0.393 + 0.607 * b, 0.769 - 0.769 * b, 0.189 - 0.189 * b],
            [0.349 - 0.349 * b, 0.686 + 0.314 * b, 0.168 - 0.168 * b],
            [0.272 - 0.272 * b, 0.534 - 0.534 * b, 0.131 + 0.869 * b],
        ], dtype=np.float32)
    elif name == "hue-rotate":
        c, s = math.cos(math.radians(a)), math.sin(math.radians(a))
        m = np.array([
            [0.213 + c * 0.787 - s * 0.213, 0.715 - c * 0.715 - s * 0.715, 0.072 - c * 0.072 + s * 0.928],
            [0.213 - c * 0.213 + s * 0.143, 0.715 + c * 0.285 + s * 0.140, 0.072 - c * 0.072 - s * 0.283],
            [0.213 - c * 0.213 - s * 0.787, 0.715 - c * 0.715 + s * 0.715, 0.072 + c * 0.928 + s * 0.072],
        ], dtype=np.float32)
    return m, off


def _apply_affine(image: Image.Image, m: np.ndarray, off: np.ndarray) -> Image.Image:
    """Apply out = m @ rgb + off (0..1 units) with Pillow's C color-matrix conversion, which clamps to 0..255."""
    matrix = tuple(float(v) for row in range(3) for v in (*m[row], off[row] * 255.0))
    return image.convert("RGB", matrix)


def apply_ops(image: Image.Image, ops: list[Op], pixel_scale: float = 1.0) -> Image.Image:
    """Apply a filter op list to an RGB or RGBA image. Blur radii are scaled by pixel_scale."""
    if not ops:
        return image
    alpha = image.getchannel("A") if image.mode == "RGBA" else None
    rgb_image = image.convert("RGB")
    pending_m = np.eye(3, dtype=np.float32)
    pending_off = np.zeros(3, dtype=np.float32)
    dirty = False

    def flush(img: Image.Image) -> Image.Image:
        nonlocal pending_m, pending_off, dirty
        if not dirty:
            return img
        result = _apply_affine(img, pending_m, pending_off)
        pending_m, pending_off, dirty = np.eye(3, dtype=np.float32), np.zeros(3, dtype=np.float32), False
        return result

    for name, amount in ops:
        if name == "blur":
            rgb_image = flush(rgb_image)
            radius = amount * pixel_scale
            if radius > 0.05:
                rgb_image = rgb_image.filter(ImageFilter.GaussianBlur(radius))
                if alpha is not None:
                    alpha = alpha.filter(ImageFilter.GaussianBlur(radius))
            continue
        m, off = _matrix(name, amount)
        pending_m = m @ pending_m
        pending_off = m @ pending_off + off
        dirty = True
    rgb_image = flush(rgb_image)
    if alpha is not None:
        rgb_image.putalpha(alpha)
    return rgb_image


@lru_cache(maxsize=16)
def vignette_overlay(width: int, height: int, strength: float) -> Image.Image:
    """RGBA overlay matching the canvas radial gradient used by the browser exporter."""
    y, x = np.ogrid[:height, :width]
    distance = np.sqrt((x - width / 2) ** 2 + (y - height / 2) ** 2)
    inner, outer = height * 0.16, height * 0.72
    t = np.clip((distance - inner) / (outer - inner), 0, 1)
    alpha = (t * strength * 0.78 * 255).astype(np.uint8)
    overlay = np.zeros((height, width, 4), dtype=np.uint8)
    overlay[..., 3] = alpha
    return Image.fromarray(overlay, "RGBA")
