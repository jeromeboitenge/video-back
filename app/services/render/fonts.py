"""Resolve the editor's font families to TrueType files available on the host."""
from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path

from PIL import ImageFont

from app.core.config import settings

# Manrope (the editor's default font, SIL Open Font License) ships with the API as a variable font.
BUNDLED_DIR = Path(__file__).parent / "font_files"
BUNDLED_MANROPE = BUNDLED_DIR / "Manrope-Variable.ttf"
SEARCH_DIRS = ["/usr/share/fonts", "/usr/local/share/fonts", str(Path.home() / ".fonts"), str(Path.home() / ".local/share/fonts"), "C:/Windows/Fonts", "/Library/Fonts", "/System/Library/Fonts", "/System/Library/Fonts/Supplemental"]

# (regular, bold, italic, bold-italic) file names in preference order.
SANS = [
    ("Manrope-Regular.ttf", "Manrope-Bold.ttf", "Manrope-Regular.ttf", "Manrope-Bold.ttf"),
    ("LiberationSans-Regular.ttf", "LiberationSans-Bold.ttf", "LiberationSans-Italic.ttf", "LiberationSans-BoldItalic.ttf"),
    ("arial.ttf", "arialbd.ttf", "ariali.ttf", "arialbi.ttf"),
    ("Arial.ttf", "Arial Bold.ttf", "Arial Italic.ttf", "Arial Bold Italic.ttf"),
    ("DejaVuSans.ttf", "DejaVuSans-Bold.ttf", "DejaVuSans-Oblique.ttf", "DejaVuSans-BoldOblique.ttf"),
]
ARIAL = SANS[1:]
SERIF = [
    ("georgia.ttf", "georgiab.ttf", "georgiai.ttf", "georgiaz.ttf"),
    ("Georgia.ttf", "Georgia Bold.ttf", "Georgia Italic.ttf", "Georgia Bold Italic.ttf"),
    ("LiberationSerif-Regular.ttf", "LiberationSerif-Bold.ttf", "LiberationSerif-Italic.ttf", "LiberationSerif-BoldItalic.ttf"),
    ("DejaVuSerif.ttf", "DejaVuSerif-Bold.ttf", "DejaVuSerif-Italic.ttf", "DejaVuSerif-BoldItalic.ttf"),
]


@lru_cache(maxsize=1)
def _font_index() -> dict[str, str]:
    index: dict[str, str] = {}
    dirs = ([settings.font_dir] if settings.font_dir else []) + [str(BUNDLED_DIR)] + SEARCH_DIRS
    for directory in dirs:
        if not directory or not os.path.isdir(directory):
            continue
        for root, _, files in os.walk(directory):
            for name in files:
                if name.lower().endswith((".ttf", ".otf")):
                    index.setdefault(name.lower(), os.path.join(root, name))
    return index


def font_path(family: str | None, bold: bool, italic: bool) -> str | None:
    table = SERIF if family == "Georgia" else ARIAL if family == "Arial" else SANS
    slot = (2 if italic else 0) + (1 if bold else 0)
    index = _font_index()
    for row in table:
        if path := index.get(row[slot].lower()):
            return path
    for row in table:  # fall back to the regular face of the family
        if path := index.get(row[0].lower()):
            return path
    return None


@lru_cache(maxsize=64)
def load_font(family: str | None, bold: bool, italic: bool, size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    size = max(1, int(size))
    index = _font_index()
    # Manrope has no italic face (browsers synthesize one), so italic text uses the italic fallback chain.
    if family in (None, "Manrope") and not italic and "manrope-regular.ttf" not in index and BUNDLED_MANROPE.is_file():
        font = ImageFont.truetype(str(BUNDLED_MANROPE), size)
        try:
            font.set_variation_by_name("Bold" if bold else "Regular")
        except (OSError, ValueError):
            pass
        return font
    path = font_path(family, bold, italic)
    if path:
        return ImageFont.truetype(path, size)
    return ImageFont.load_default(size)
