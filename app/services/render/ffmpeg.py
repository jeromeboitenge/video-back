"""Locate FFmpeg binaries and probe media files."""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from app.core.config import settings


class RenderError(Exception):
    """A user-facing rendering failure."""


@lru_cache(maxsize=1)
def ffmpeg_exe() -> str:
    candidates = [settings.ffmpeg_path, shutil.which("ffmpeg")]
    for candidate in candidates:
        if candidate and Path(candidate).is_file():
            return candidate
    try:
        import imageio_ffmpeg

        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception as exc:  # pragma: no cover - depends on host installation
        raise RenderError("FFmpeg is not installed. Install ffmpeg or the imageio-ffmpeg package, or set FFMPEG_PATH.") from exc


@lru_cache(maxsize=1)
def ffprobe_exe() -> str | None:
    for candidate in (settings.ffprobe_path, shutil.which("ffprobe")):
        if candidate and Path(candidate).is_file():
            return candidate
    sibling = Path(ffmpeg_exe()).with_name("ffprobe")
    return str(sibling) if sibling.is_file() else None


@dataclass
class MediaInfo:
    duration: float
    width: int = 0
    height: int = 0
    has_video: bool = False
    has_audio: bool = False
    video_codec: str | None = None
    audio_codec: str | None = None
    format_name: str | None = None
    rotation: int = 0

    def as_dict(self) -> dict:
        return dict(self.__dict__)


def probe(path: Path) -> MediaInfo:
    probe_bin = ffprobe_exe()
    if probe_bin:
        result = subprocess.run(
            [probe_bin, "-v", "error", "-show_format", "-show_streams", "-of", "json", str(path)],
            capture_output=True, text=True, timeout=60,
        )
        if result.returncode != 0:
            raise RenderError(f"Could not read media file {path.name}")
        data = json.loads(result.stdout or "{}")
        video = next((s for s in data.get("streams", []) if s.get("codec_type") == "video"), None)
        audio = next((s for s in data.get("streams", []) if s.get("codec_type") == "audio"), None)
        rotation = 0
        if video:
            rotation = int(float(video.get("tags", {}).get("rotate", 0) or 0))
            for side in video.get("side_data_list", []) or []:
                if "rotation" in side:
                    rotation = int(float(side["rotation"]))
        return MediaInfo(
            rotation=rotation,
            duration=float(data.get("format", {}).get("duration") or 0),
            width=int(video.get("width", 0)) if video else 0,
            height=int(video.get("height", 0)) if video else 0,
            has_video=video is not None,
            has_audio=audio is not None,
            video_codec=video.get("codec_name") if video else None,
            audio_codec=audio.get("codec_name") if audio else None,
            format_name=data.get("format", {}).get("format_name"),
        )
    # Fallback: parse the stream summary that `ffmpeg -i` prints to stderr.
    result = subprocess.run([ffmpeg_exe(), "-hide_banner", "-i", str(path)], capture_output=True, text=True, timeout=60)
    text = result.stderr
    if "Invalid data found" in text or "No such file" in text:
        raise RenderError(f"Could not read media file {path.name}")
    info = MediaInfo(duration=0)
    if match := re.search(r"Duration: (\d+):(\d+):(\d+(?:\.\d+)?)", text):
        h, m, s = match.groups()
        info.duration = int(h) * 3600 + int(m) * 60 + float(s)
    if match := re.search(r"Input #0, ([^,\s]+(?:,[^,\s]+)*), from", text):
        info.format_name = match.group(1)
    for line in text.splitlines():
        if "Stream #" not in line:
            continue
        if ": Video:" in line and not info.has_video and "attached pic" not in line:
            info.has_video = True
            info.video_codec = line.split(": Video:", 1)[1].strip().split()[0].rstrip(",")
            if dims := re.search(r"[ ,](\d{2,5})x(\d{2,5})[ ,\[]", line):
                info.width, info.height = int(dims.group(1)), int(dims.group(2))
        elif ": Audio:" in line and not info.has_audio:
            info.has_audio = True
            info.audio_codec = line.split(": Audio:", 1)[1].strip().split()[0].rstrip(",")
    if match := re.search(r"rotation of (-?\d+(?:\.\d+)?)", text):
        info.rotation = int(float(match.group(1)))
    return info


def display_size(info: MediaInfo) -> tuple[int, int]:
    """Frame size after FFmpeg applies rotation metadata (autorotate is on by default)."""
    if abs(info.rotation) % 180 == 90:
        return info.height, info.width
    return info.width, info.height


def run_ffmpeg(args: list[str], timeout: float | None = None) -> None:
    result = subprocess.run([ffmpeg_exe(), "-hide_banner", "-loglevel", "error", "-y", *args], capture_output=True, text=True, timeout=timeout)
    if result.returncode != 0:
        detail = (result.stderr or "").strip().splitlines()[-3:]
        raise RenderError("FFmpeg failed: " + " | ".join(detail))
