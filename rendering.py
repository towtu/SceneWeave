"""Pillow overlays and bounded, shell-free FFmpeg processing."""
from __future__ import annotations

import json
import math
import os
import re
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING

from PIL import Image, ImageDraw, ImageFont

from storyboard import Scene

if TYPE_CHECKING:
    from media import VisualAsset

WIDTH, HEIGHT, FPS = 1280, 720, 30


class RenderError(RuntimeError):
    pass


def run_command(args: list[str], timeout: float = 180, capture_stderr: bool = False) -> str:
    try:
        result = subprocess.run(args, capture_output=True, text=True, timeout=timeout, check=False)
    except subprocess.TimeoutExpired as exc:
        raise RenderError(f"{args[0]} exceeded its {timeout:g}-second timeout") from exc
    except OSError as exc:
        raise RenderError(f"Cannot start {args[0]}: {exc}") from exc
    if result.returncode:
        raise RenderError(f"{args[0]} failed:\n{result.stderr[-3000:]}")
    return result.stderr if capture_stderr else result.stdout


def ffmpeg(args: list[str], timeout: float = 240) -> None:
    run_command(["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-y", *args], timeout)


def probe(path: Path) -> dict:
    return json.loads(run_command([
        "ffprobe", "-v", "error", "-show_format", "-show_streams", "-of", "json", str(path.resolve())
    ], 20))


def audio_duration(path: Path) -> float:
    metadata = probe(path)
    if not any(s.get("codec_type") == "audio" for s in metadata.get("streams", [])):
        raise RenderError(f"No audio stream in {path.name}")
    duration = float(metadata.get("format", {}).get("duration", 0))
    if not math.isfinite(duration) or not 0 < duration < 180:
        raise RenderError(f"Invalid narration duration in {path.name}: {duration}")
    return duration


def get_font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont:
    custom = os.getenv("CAPTION_FONT", "")
    candidates = [custom] if custom else []
    candidates += [
        f"/usr/share/fonts/noto/NotoSans-{'Bold' if bold else 'Regular'}.ttf",
        f"/usr/share/fonts/TTF/DejaVuSans{'-Bold' if bold else ''}.ttf",
        f"/usr/share/fonts/truetype/dejavu/DejaVuSans{'-Bold' if bold else ''}.ttf",
        "DejaVuSans.ttf",
    ]
    for font in candidates:
        try:
            return ImageFont.truetype(font, size)
        except OSError:
            continue
    return ImageFont.load_default(size=size)


def wrap_text(draw: ImageDraw.ImageDraw, text: str, font: ImageFont.ImageFont, max_width: int) -> list[str]:
    lines: list[str] = []
    current = ""
    # Split pathological long words too, rather than clipping outside the video.
    for word in text.split():
        chunks: list[str] = []
        chunk = ""
        for char in word:
            if chunk and draw.textlength(chunk + char, font=font) > max_width:
                chunks.append(chunk)
                chunk = ""
            chunk += char
        if chunk:
            chunks.append(chunk)
        for part in chunks:
            candidate = (current + " " + part).strip()
            if current and draw.textlength(candidate, font=font) > max_width:
                lines.append(current)
                current = part
            else:
                current = candidate
    if current:
        lines.append(current)
    return lines


def create_overlay(title: str, scene: Scene, index: int, count: int, path: Path,
                   credit: str = "") -> None:
    overlay = Image.new("RGBA", (WIDTH, HEIGHT), (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    # The dark scrim is part of the static overlay; text stays still over moving footage.
    for y in range(HEIGHT):
        top = max(0, 215 - y * .7)
        bottom = max(0, (y - 360) * .75)
        draw.line((0, y, WIDTH, y), fill=(8, 15, 25, min(215, int(max(top, bottom)))))
    draw.rectangle((48, 38, 54, 98), fill=(255, 200, 72, 255))
    draw.text((70, 35), "SCENEWEAVE  /  EXPLAINED", font=get_font(18, True), fill="white")
    title_font = get_font(26, True)
    title_lines = wrap_text(draw, title, title_font, 980)
    for line_no, line in enumerate(title_lines[:2]):
        draw.text((70, 64 + 32 * line_no), line, font=title_font, fill="white")
    draw.text((1170, 44), f"{index:02d}/{count:02d}", font=get_font(20, True), fill="white")
    caption_font = get_font(44, True)
    lines = wrap_text(draw, scene.caption, caption_font, 1120)
    while len(lines) > 2 and caption_font.size > 30:
        caption_font = get_font(caption_font.size - 2, True)
        lines = wrap_text(draw, scene.caption, caption_font, 1120)
    start_y = 609 - len(lines) * 55
    draw.rectangle((60, start_y - 18, 123, start_y - 12), fill=(255, 200, 72, 255))
    for line_no, line in enumerate(lines):
        draw.text((60, start_y + line_no * 55), line, font=caption_font, fill="white",
                  stroke_width=1, stroke_fill=(0, 0, 0, 120))
    if credit:
        credit_font = get_font(14)
        credit_lines = wrap_text(draw, credit, credit_font, 1150)
        for line_no, line in enumerate(credit_lines[:2]):
            draw.text((60, 654 + line_no * 18), line, font=credit_font, fill=(230, 233, 237, 255))
    overlay.save(path)


def prepare_audio(source: Path, destination: Path, speed: float = 1.0) -> float:
    ffmpeg(["-i", str(source.resolve()), "-vn", "-af",
            f"atempo={speed:.6f},loudnorm=I=-16:TP=-1.5:LRA=11",
            "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le", str(destination.resolve())], 45)
    return audio_duration(destination)


def render_scene(asset: VisualAsset, narration: Path, overlay: Path,
                 duration: float, destination: Path, index: int) -> None:
    frames = math.ceil(duration * FPS)
    zoom = "min(1.0+on*0.00045,1.14)" if index % 2 else f"max(1.14-on*{.14/frames:.9f},1.0)"
    visual_filter = (
        "scale=1600:900:force_original_aspect_ratio=increase,crop=1600:900,"
        f"zoompan=z='{zoom}':x='iw/2-iw/zoom/2':y='ih/2-ih/zoom/2':"
        f"d={frames}:s={WIDTH}x{HEIGHT}:fps={FPS},setsar=1"
    )
    filters = (
        f"[0:v]{visual_filter}[visual];"
        f"[visual][2:v]overlay=0:0:format=auto,"
        f"fade=t=in:st=0:d=0.2,fade=t=out:st={max(0,duration-.2):.3f}:d=0.2,"
        "format=yuv420p[out]"
    )
    ffmpeg([
        "-i", str(asset.path.resolve()), "-i", str(narration.resolve()),
        "-loop", "1", "-framerate", str(FPS), "-i", str(overlay.resolve()),
        "-filter_complex_threads", "1", "-filter_complex", filters,
        "-map", "[out]", "-map", "1:a:0", "-af", "apad",
        "-t", f"{duration:.6f}", "-r", str(FPS),
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "21", "-threads", "2",
        "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "160k", "-ar", "48000", "-ac", "2",
        "-movflags", "+faststart", str(destination.resolve()),
    ])


def assemble_video(scenes: list[Path], destination: Path, workdir: Path,
                   music: Path | None = None) -> None:
    # Rendered scene names are generated by us. Relative names avoid concat escaping hazards.
    concat_file = workdir / "concat.txt"
    concat_file.write_text("".join(f"file 'scenes/{scene.name}'\n" for scene in scenes), encoding="utf-8")
    args = ["-f", "concat", "-safe", "1", "-i", str(concat_file.resolve())]
    if music:
        args += ["-stream_loop", "-1", "-i", str(music.resolve()), "-filter_complex",
                 "[1:a]volume=0.06[bg];[0:a][bg]amix=inputs=2:duration=first:normalize=0,alimiter=limit=0.95[a]",
                 "-map", "0:v:0", "-map", "[a]", "-c:v", "copy", "-c:a", "aac", "-b:a", "160k"]
    else:
        args += ["-map", "0:v:0", "-map", "0:a:0", "-c", "copy"]
    ffmpeg([*args, "-movflags", "+faststart", str(destination.resolve())])


def verify_video(path: Path) -> dict:
    metadata = probe(path)
    videos = [s for s in metadata.get("streams", []) if s.get("codec_type") == "video"]
    audios = [s for s in metadata.get("streams", []) if s.get("codec_type") == "audio"]
    if not videos or not audios:
        raise RenderError("Final MP4 must contain both video and narration audio streams")
    video, audio = videos[0], audios[0]
    if (video.get("width"), video.get("height"), video.get("codec_name")) != (1280, 720, "h264"):
        raise RenderError("Final video is not 1280x720 H.264")
    if audio.get("codec_name") != "aac":
        raise RenderError("Final narration is not AAC")
    duration = float(metadata["format"]["duration"])
    if not 30 <= duration <= 60.5:
        raise RenderError(f"Final duration {duration:.2f}s is outside 30–60 seconds")
    # A codec header alone is insufficient: actually decode the entire movie.
    run_command(["ffmpeg", "-v", "error", "-xerror", "-nostdin", "-i", str(path.resolve()),
                 "-map", "0:v:0", "-map", "0:a:0", "-f", "null", "-"], 90)
    volume_report = run_command([
        "ffmpeg", "-hide_banner", "-nostdin", "-i", str(path.resolve()),
        "-vn", "-af", "volumedetect", "-f", "null", "-",
    ], 45, capture_stderr=True)
    match = re.search(r"mean_volume:\s*(-?[\d.]+|[-+]?inf)\s*dB", volume_report)
    if not match or not math.isfinite(float(match.group(1))) or float(match.group(1)) < -55:
        raise RenderError("Final narration is missing or effectively silent")
    return {"width": 1280, "height": 720, "video_codec": "h264", "audio_codec": "aac",
            "duration_seconds": round(duration, 3), "size_bytes": path.stat().st_size,
            "full_decode_passed": True, "mean_audio_volume_db": float(match.group(1)), "ffprobe": metadata}
