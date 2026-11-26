"""Timeline video/audio renderer.

Interprets the editor's project document (same rules as the browser exporter in
frontend/src/studio/export.ts): visible clips on video tracks are drawn bottom-to-top
in track order with cover fit, transforms/keyframes, fades and effects; titles and
captions are drawn on top; audio from audio-track clips and video-track video clips
is mixed with per-clip volume, speed and fades.
"""
from __future__ import annotations

import math
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from PIL import Image, ImageOps

from app.services.render.color import apply_ops, effect_ops, vignette_overlay
from app.services.render.compose import composite, cover_size, parse_color, place, render_text_overlay, text_overlay_transform
from app.services.render.ffmpeg import MediaInfo, RenderError, display_size, ffmpeg_exe, probe, run_ffmpeg

MIN_SPEED, MAX_SPEED = 0.25, 4.0
VIDEO_FORMATS = {"mp4": "video/mp4", "webm": "video/webm", "gif": "image/gif"}
AUDIO_FORMATS = {"m4a": "audio/mp4", "wav": "audio/wav"}
QUALITY_CRF = {"mp4": {"high": 18, "standard": 23, "draft": 28}, "webm": {"high": 28, "standard": 33, "draft": 40}}


class RenderCancelled(Exception):
    pass


@dataclass
class PlanItem:
    clip: dict
    asset: dict
    track: dict
    track_index: int
    path: Path | None = None
    info: MediaInfo | None = None


@dataclass
class Plan:
    duration: float
    fps: float
    video: list[PlanItem] = field(default_factory=list)
    audio: list[PlanItem] = field(default_factory=list)


def _num(value, default: float = 0.0) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    return number if math.isfinite(number) else default


def build_plan(document: dict) -> Plan:
    tracks = {track["id"]: (track, index) for index, track in enumerate(document.get("tracks") or [])}
    assets = {asset["id"]: asset for asset in document.get("assets") or []}
    plan = Plan(duration=0, fps=_num((document.get("canvas") or {}).get("fps"), 30))
    for clip in document.get("clips") or []:
        asset = assets.get(clip.get("assetId"))
        entry = tracks.get(clip.get("trackId"))
        if not asset or not entry:
            raise RenderError("A timeline clip refers to missing media or a missing track.")
        start, duration = _num(clip.get("start"), -1), _num(clip.get("duration"), -1)
        speed = _num(clip.get("speed"), 1) if clip.get("speed") is not None else 1
        if start < 0 or duration <= 0 or _num(clip.get("sourceOffset"), -1) < 0 or not MIN_SPEED <= speed <= MAX_SPEED:
            raise RenderError(f'The clip "{asset.get("name")}" has invalid timing.')
        track, index = entry
        item = PlanItem(clip, asset, track, index)
        if track.get("kind") == "video" and asset.get("kind") != "audio" and not track.get("hidden"):
            plan.video.append(item)
        if track.get("kind") == "audio" and asset.get("kind") in {"audio", "video"}:
            plan.audio.append(item)
    overlays = document.get("textOverlays") or []
    plan.duration = max(
        max((_num(c.get("start")) + _num(c.get("duration")) for c in document.get("clips") or []), default=0),
        max((_num(o.get("start")) + _num(o.get("duration")) for o in overlays), default=0),
    )
    if plan.duration <= 0:
        raise RenderError("Add a timeline clip, title, or caption before exporting.")
    if not 1 <= plan.fps <= 120:
        raise RenderError("The project frame rate must be between 1 and 120 fps.")
    plan.video.sort(key=lambda i: (i.track_index, _num(i.clip.get("start"))))
    plan.audio.sort(key=lambda i: (i.track_index, _num(i.clip.get("start"))))
    if not plan.video and not plan.audio and not overlays:
        raise RenderError("Add a visible video/image clip, audio clip, title, or caption before exporting.")
    return plan


# ---- clip timing helpers (mirror frontend/src/studio/model.ts) ----

def clip_opacity_at(clip: dict, time: float) -> float:
    fade_in, fade_out = _num(clip.get("transitionIn")), _num(clip.get("transitionOut"))
    start, duration = _num(clip.get("start")), _num(clip.get("duration"))
    a = min(1, max(0, (time - start) / fade_in)) if fade_in > 0 else 1
    b = min(1, max(0, (start + duration - time) / fade_out)) if fade_out > 0 else 1
    return min(a, b)


def clip_transform_at(clip: dict, local: float) -> dict:
    base = {"x": _num(clip.get("x")), "y": _num(clip.get("y")), "scale": _num(clip.get("scale"), 1) or 1, "rotation": _num(clip.get("rotation")), "opacity": _num(clip.get("opacity"), 1) if clip.get("opacity") is not None else 1}
    frames = clip.get("keyframes") or []
    if not frames:
        return base
    if local <= frames[0]["time"]:
        return frames[0]
    if local >= frames[-1]["time"]:
        return frames[-1]
    for prev, nxt in zip(frames, frames[1:]):
        if nxt["time"] >= local:
            r = (local - prev["time"]) / (nxt["time"] - prev["time"])
            return {key: prev[key] + (nxt[key] - prev[key]) * r for key in ("x", "y", "scale", "rotation", "opacity")}
    return frames[-1]


def _even(value: float) -> int:
    return max(2, int(round(value / 2)) * 2)


# ---- frame sources ----

class VideoClipReader:
    """Streams a clip's frames from FFmpeg as RGB images at the output frame rate."""

    def __init__(self, item: PlanItem, fps: float, first_time: float, size: tuple[int, int], crop: tuple[int, int, int, int] | None):
        clip = item.clip
        speed = _num(clip.get("speed"), 1) or 1
        source_start = _num(clip.get("sourceOffset")) + max(0.0, first_time - _num(clip.get("start"))) * speed
        remaining = (_num(clip.get("start")) + _num(clip.get("duration")) - first_time) * speed + 1.0
        filters = [f"setpts=(PTS-STARTPTS)/{speed:.6f}", f"fps={fps:.6f}", f"scale={size[0]}:{size[1]}:flags=bilinear"]
        if crop:
            filters.append(f"crop={crop[2]}:{crop[3]}:{crop[0]}:{crop[1]}")
            self.size = (crop[2], crop[3])
        else:
            self.size = size
        filters.append("format=rgb24")
        self.frame_bytes = self.size[0] * self.size[1] * 3
        self.process = subprocess.Popen(
            [ffmpeg_exe(), "-hide_banner", "-loglevel", "error", "-ss", f"{source_start:.6f}", "-t", f"{remaining:.6f}", "-i", str(item.path),
             "-an", "-sn", "-vf", ",".join(filters), "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
        )
        self.index = -1
        self.current: Image.Image | None = None

    def frame(self, index: int) -> Image.Image | None:
        while self.index < index:
            data = self.process.stdout.read(self.frame_bytes) if self.process.stdout else b""
            if len(data) < self.frame_bytes:
                break  # source exhausted: hold the last decoded frame
            self.current = Image.frombytes("RGB", self.size, data)
            self.index += 1
        return self.current

    def close(self) -> None:
        if self.process.poll() is None:
            self.process.kill()
        if self.process.stdout:
            self.process.stdout.close()
        self.process.wait()


class ClipDrawer:
    def __init__(self, item: PlanItem, document: dict, width: int, height: int, px: float, fps: float):
        self.item, self.width, self.height, self.px, self.fps = item, width, height, px, fps
        clip = item.clip
        self.start, self.end = _num(clip.get("start")), _num(clip.get("start")) + _num(clip.get("duration"))
        self.ops, self.vignette = effect_ops(document.get("effects") or [], item.asset["id"], (document.get("colorAdjustments") or {}).get(item.asset["id"]))
        self.static = not clip.get("keyframes") and abs(_num(clip.get("rotation")) % 360) < 1e-6
        self.reader: VideoClipReader | None = None
        self.first_frame: int | None = None
        self.image: Image.Image | None = None
        self.placement: tuple[int, int] | None = None
        self.visible = True
        if item.asset.get("kind") == "image":
            with Image.open(item.path) as opened:
                source = ImageOps.exif_transpose(opened).convert("RGBA")
            cover = source.resize(cover_size(source.width, source.height, width, height), Image.Resampling.LANCZOS)
            self.image = apply_ops(cover, self.ops, px)
        else:
            if not item.info or not item.info.has_video:
                raise RenderError(f'"{item.asset.get("name")}" has no video stream.')
            sw, sh = display_size(item.info)
            if not sw or not sh:
                raise RenderError(f'Could not determine the frame size of "{item.asset.get("name")}".')
            self.cover = cover_size(sw, sh, width, height)

    def _static_geometry(self) -> tuple[tuple[int, int], tuple[int, int, int, int] | None, tuple[int, int]] | None:
        t = clip_transform_at(self.item.clip, 0)
        size = (_even(self.cover[0] * t["scale"]), _even(self.cover[1] * t["scale"]))
        left = round(self.width / 2 + t["x"] * self.px - size[0] / 2)
        top = round(self.height / 2 + t["y"] * self.px - size[1] / 2)
        x0, y0 = max(0, -left), max(0, -top)
        x1, y1 = min(size[0], self.width - left), min(size[1], self.height - top)
        if x0 >= x1 or y0 >= y1:
            return None
        return size, (x0, y0, x1 - x0, y1 - y0), (left + x0, top + y0)

    def draw(self, base: Image.Image, frame_index: int, time: float) -> None:
        if not self.visible:
            return
        clip = self.item.clip
        local = time - self.start
        transform = clip_transform_at(clip, local)
        opacity = clip_opacity_at(clip, time) * transform["opacity"]
        if self.image is not None:
            place(base, self.image, self.width / 2 + transform["x"] * self.px, self.height / 2 + transform["y"] * self.px, transform["scale"], transform["rotation"], opacity)
        else:
            if self.reader is None:
                self.first_frame = frame_index
                if self.static:
                    geometry = self._static_geometry()
                    if geometry is None:
                        self.visible = False
                        return
                    size, crop, self.placement = geometry
                    self.reader = VideoClipReader(self.item, self.fps, time, size, crop)
                else:
                    self.reader = VideoClipReader(self.item, self.fps, time, self.cover, None)
            frame = self.reader.frame(frame_index - (self.first_frame or 0))
            if frame is None:
                return
            frame = apply_ops(frame, self.ops, self.px)
            if self.placement is not None:
                rgba = frame.convert("RGBA")
                if opacity < 0.999:
                    rgba.putalpha(round(255 * max(0.0, opacity)))
                if opacity > 0.001:
                    composite(base, rgba, self.placement[0], self.placement[1])
            else:
                place(base, frame, self.width / 2 + transform["x"] * self.px, self.height / 2 + transform["y"] * self.px, transform["scale"], transform["rotation"], opacity)
        if self.vignette > 0:
            base.alpha_composite(vignette_overlay(self.width, self.height, round(self.vignette, 3)))

    def close(self) -> None:
        if self.reader:
            self.reader.close()
            self.reader = None


# ---- audio ----

def _atempo_chain(speed: float) -> list[str]:
    filters = []
    while speed > 2.0:
        filters.append("atempo=2.0")
        speed /= 2.0
    while speed < 0.5:
        filters.append("atempo=0.5")
        speed /= 0.5
    if abs(speed - 1) > 1e-6:
        filters.append(f"atempo={speed:.6f}")
    return filters


def render_audio_mix(plan: Plan, destination: Path) -> bool:
    """Write the mixed timeline audio to a WAV file. Returns False if nothing is audible."""
    items = [*plan.audio, *[i for i in plan.video if i.asset.get("kind") == "video"]]
    inputs: list[str] = []
    graphs: list[str] = []
    for item in items:
        gain = 0.0 if item.track.get("muted") else (_num(item.clip.get("volume"), 1) if item.clip.get("volume") is not None else 1.0)
        if gain <= 0 or not item.info or not item.info.has_audio:
            continue
        clip = item.clip
        speed = _num(clip.get("speed"), 1) or 1
        duration = _num(clip.get("duration"))
        index = len(inputs) // 6
        inputs += ["-ss", f"{_num(clip.get('sourceOffset')):.6f}", "-t", f"{duration * speed:.6f}", "-i", str(item.path)]
        chain = ["asetpts=PTS-STARTPTS", *_atempo_chain(speed), "aformat=sample_rates=48000:channel_layouts=stereo", f"volume={gain:.4f}"]
        fade_in, fade_out = _num(clip.get("transitionIn")), _num(clip.get("transitionOut"))
        if fade_in > 0:
            chain.append(f"afade=t=in:st=0:d={fade_in:.4f}")
        if fade_out > 0:
            chain.append(f"afade=t=out:st={max(0.0, duration - fade_out):.4f}:d={fade_out:.4f}")
        delay = round(_num(clip.get("start")) * 1000)
        chain.append(f"adelay={delay}:all=1")
        graphs.append(f"[{index}:a]{','.join(chain)}[a{index}]")
    if not graphs:
        return False
    count = len(graphs)
    labels = "".join(f"[a{i}]" for i in range(count))
    mix = f"{labels}amix=inputs={count}:normalize=0:duration=longest," if count > 1 else f"{labels}anull,"
    # apad=whole_dur pads short mixes to the timeline length; -t bounds the output.
    # (atrim directly after amix truncates incorrectly on some FFmpeg builds.)
    graphs.append(f"{mix}apad=whole_dur={plan.duration:.6f}[out]")
    run_ffmpeg([*inputs, "-filter_complex", ";".join(graphs), "-map", "[out]", "-t", f"{plan.duration:.6f}", "-c:a", "pcm_s16le", "-ar", "48000", str(destination)], timeout=600)
    return True


# ---- compositing ----

class TimelineCompositor:
    """Draws timeline frames (RGBA) at a fixed output size; shared by video, GIF and still-frame exports."""

    def __init__(self, document: dict, plan: Plan, width: int, height: int, fps: float):
        canvas = document.get("canvas") or {}
        design_w = int(canvas.get("width") or 1080)
        self.width, self.height, self.fps = width, height, fps
        px = width / design_w
        self.drawers = [ClipDrawer(item, document, width, height, px, fps) for item in plan.video]
        self.overlays = []
        for overlay in document.get("textOverlays") or []:
            image = render_text_overlay(overlay, width, height, design_w)
            bbox = image.getbbox()  # composite only the drawn region for static overlays
            self.overlays.append((overlay, image, image.crop(bbox) if bbox else None, bbox))
        self.background = parse_color(canvas.get("background"), (21, 22, 25, 255))

    def frame(self, frame_index: int) -> Image.Image:
        return self.frame_at(frame_index / self.fps, frame_index)

    def frame_at(self, time: float, frame_index: int) -> Image.Image:
        """Frame at `time`; `frame_index` counts output frames so video readers advance sequentially."""
        base = Image.new("RGBA", (self.width, self.height), self.background)
        for drawer in self.drawers:
            if drawer.start <= time < drawer.end:
                drawer.draw(base, frame_index, time)
            elif time >= drawer.end:
                drawer.close()
        for overlay, image, region, bbox in self.overlays:
            start = _num(overlay.get("start"))
            if region is not None and start <= time < start + _num(overlay.get("duration")):
                opacity, dy, scale = text_overlay_transform(overlay, time, self.height)
                if opacity >= 0.999 and dy == 0 and scale == 1:
                    base.alpha_composite(region, (bbox[0], bbox[1]))
                else:
                    place(base, image, self.width / 2, self.height / 2 + dy, scale, 0, opacity)
        return base

    def close(self) -> None:
        for drawer in self.drawers:
            drawer.close()


def _output_size(document: dict, options: dict) -> tuple[int, int]:
    canvas = document.get("canvas") or {}
    resolution = float(options.get("resolution", 1.0))
    return _even(int(canvas.get("width") or 1080) * resolution), _even(int(canvas.get("height") or 1920) * resolution)


def _resolve(plan: Plan, items: list[PlanItem], resolve_asset: Callable[[dict], Path]) -> None:
    for item in items:
        if item.path is None:
            item.path = resolve_asset(item.asset)
        if item.info is None and item.asset.get("kind") != "image":
            item.info = probe(item.path)


# ---- entry points ----

GIF_MAX_FPS = 15


def render_timeline(
    document: dict,
    resolve_asset: Callable[[dict], Path],
    destination: Path,
    output_format: str,
    options: dict,
    on_progress: Callable[[float], None],
    should_cancel: Callable[[], bool],
) -> None:
    plan = build_plan(document)
    width, height = _output_size(document, options)
    fps = float(options.get("fps") or plan.fps)
    if output_format == "gif":
        fps = min(fps, GIF_MAX_FPS)
    audio_only = output_format in AUDIO_FORMATS
    include_audio = audio_only or (output_format != "gif" and options.get("include_audio", True))
    audio_items = [*plan.audio, *[i for i in plan.video if i.asset.get("kind") == "video"]] if include_audio else []
    _resolve(plan, [*([] if audio_only else plan.video), *audio_items], resolve_asset)

    with tempfile.TemporaryDirectory(prefix="frameforge-render-") as tmp:
        audio_path = Path(tmp) / "mix.wav"
        has_audio = render_audio_mix(plan, audio_path) if include_audio else False
        on_progress(0.05)
        if audio_only:
            if not has_audio:
                raise RenderError("The timeline has no audible audio to export.")
            codec = ["-c:a", "aac", "-b:a", "192k"] if output_format == "m4a" else ["-c:a", "pcm_s16le"]
            run_ffmpeg(["-i", str(audio_path), *codec, str(destination)], timeout=600)
            on_progress(1.0)
            return
        if output_format not in VIDEO_FORMATS:
            raise RenderError(f"Unsupported video format: {output_format}")
        raw_input = ["-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{width}x{height}", "-r", f"{fps:.6f}", "-i", "-"]
        if output_format == "gif":
            # Encode an intermediate lossless-ish video, then build an optimised palette for the GIF.
            target = Path(tmp) / "frames.mkv"
            encode_args = [*raw_input, "-c:v", "libx264", "-preset", "ultrafast", "-crf", "12", "-pix_fmt", "yuv444p", str(target)]
        else:
            target = destination
            crf = QUALITY_CRF[output_format].get(options.get("quality", "standard"), QUALITY_CRF[output_format]["standard"])
            video_codec = (["-c:v", "libx264", "-preset", "medium", "-crf", str(crf), "-pix_fmt", "yuv420p", "-movflags", "+faststart"] if output_format == "mp4"
                           else ["-c:v", "libvpx-vp9", "-crf", str(crf), "-b:v", "0", "-deadline", "good", "-cpu-used", "4", "-row-mt", "1", "-pix_fmt", "yuv420p"])
            audio_codec = (["-c:a", "aac", "-b:a", "192k"] if output_format == "mp4" else ["-c:a", "libopus", "-b:a", "160k"]) if has_audio else []
            encode_args = [*raw_input, *(["-i", str(audio_path)] if has_audio else []), "-map", "0:v", *(["-map", "1:a"] if has_audio else []),
                           *video_codec, *audio_codec, "-t", f"{plan.duration:.6f}", str(destination)]
        total_frames = max(1, math.ceil(plan.duration * fps - 1e-9))
        log_path = Path(tmp) / "encoder.log"
        progress_share = 0.85 if output_format == "gif" else 0.93
        with open(log_path, "wb") as log:
            encoder = subprocess.Popen([ffmpeg_exe(), "-hide_banner", "-loglevel", "error", "-y", *encode_args], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=log)
            compositor = TimelineCompositor(document, plan, width, height, fps)
            try:
                for frame_index in range(total_frames):
                    if frame_index % 10 == 0 and should_cancel():
                        raise RenderCancelled()
                    try:
                        encoder.stdin.write(compositor.frame(frame_index).convert("RGB").tobytes())
                    except BrokenPipeError:
                        break
                    if frame_index % 5 == 0:
                        on_progress(0.05 + progress_share * (frame_index + 1) / total_frames)
            except BaseException:
                encoder.kill()
                raise
            finally:
                compositor.close()
                if encoder.stdin and not encoder.stdin.closed:
                    try:
                        encoder.stdin.close()
                    except BrokenPipeError:
                        pass
            code = encoder.wait(timeout=600)
        if code != 0:
            detail = log_path.read_text(errors="replace").strip().splitlines()[-3:]
            raise RenderError("Video encoding failed: " + " | ".join(detail))
        if output_format == "gif":
            colors = {"high": 256, "standard": 192, "draft": 96}.get(options.get("quality", "standard"), 192)
            run_ffmpeg(["-i", str(target), "-filter_complex",
                        f"[0:v]split[a][b];[a]palettegen=max_colors={colors}:stats_mode=diff[p];[b][p]paletteuse=dither=sierra2_4a:diff_mode=rectangle",
                        "-loop", "0", str(destination)], timeout=900)
        on_progress(0.99)


def render_frame(document: dict, resolve_asset: Callable[[dict], Path], options: dict) -> Image.Image:
    """Composite the timeline at `options["time"]` seconds into a single RGBA image."""
    plan = build_plan(document)
    width, height = _output_size(document, options)
    time = min(max(0.0, float(options.get("time") or 0)), max(0.0, plan.duration - 1e-3))
    fps = plan.fps
    _resolve(plan, plan.video, resolve_asset)
    compositor = TimelineCompositor(document, plan, width, height, fps)
    try:
        return compositor.frame_at(time, 0)  # readers start decoding at `time`
    finally:
        compositor.close()
