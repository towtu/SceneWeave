"""Extract representative frames from a locally rendered video for UI previews."""
from __future__ import annotations

import math
import subprocess
from pathlib import Path


def extract_preview_frames(video: Path, duration_seconds: float) -> list[tuple[float, bytes]]:
    """Return five approximate midpoint timestamps and JPEGs, or [] if unavailable.

    Timestamps describe evenly spaced samples, not scene boundaries. Callers should
    cache by file path, size, modification time and duration to avoid re-decoding.
    """
    try:
        duration = float(duration_seconds)
        path = Path(video).resolve(strict=True)
        if not path.is_file() or not math.isfinite(duration) or not 1 <= duration <= 180:
            return []
        interval = duration / 5
        first = interval / 2
        # Concat can change color metadata between scenes. Resetting the filter
        # there also resets its counter and selects several near-black fade frames.
        selection = f"gte(t,{first:.6f}+selected_n*{interval:.6f})"
        result = subprocess.run(
            ["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin",
             "-protocol_whitelist", "file,pipe", "-reinit_filter", "0",
             "-threads", "2", "-i", str(path), "-an", "-sn", "-dn",
             "-vf", f"select='{selection}',scale=1280:720:force_original_aspect_ratio=decrease",
             "-threads", "2", "-fps_mode", "vfr", "-frames:v", "5", "-q:v", "2", "-f", "image2pipe",
             "-vcodec", "mjpeg", "pipe:1"],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=30, check=True,
        )
        frames = []
        data = result.stdout
        while data:
            if not data.startswith(b"\xff\xd8"):
                return []
            end = data.find(b"\xff\xd9", 2)
            if end < 0:
                return []
            frames.append(data[:end + 2])
            data = data[end + 2:]
        if len(frames) != 5:
            return []
        return [(first + index * interval, frame) for index, frame in enumerate(frames)]
    except (OSError, ValueError, TypeError, subprocess.SubprocessError):
        return []
