"""Read finished renders from the existing local pipeline, without touching drafts."""
from __future__ import annotations

import filecmp
import json
from dataclasses import dataclass
from pathlib import Path


def read_json(path: Path) -> dict:
    try:
        if path.is_symlink() or path.stat().st_size > 1_000_000:
            return {}
        content = json.loads(path.read_text(encoding="utf-8"))
        return content if isinstance(content, dict) else {}
    except (OSError, ValueError, RecursionError):
        return {}


@dataclass(frozen=True)
class Render:
    video: Path
    board: dict
    verification: dict
    deepseek: bool = False

    @property
    def title(self) -> str:
        title = self.board.get("title")
        return title.strip() if isinstance(title, str) and title.strip() else "Untitled video"

    @property
    def credits(self) -> Path:
        return self.video.parent / "ATTRIBUTIONS.txt"


def library(output: Path) -> dict[str, Render]:
    """Keep the published MP4 first, and load only completed, verified run folders."""
    result: dict[str, Render] = {}
    latest = output / "output.mp4"
    if output.is_symlink():
        return result
    if latest.is_file() and not latest.is_symlink():
        item = Render(latest, read_json(output / "sample-storyboard.json"),
                      read_json(output / "verification.json"))
        result[item.title] = item
    runs = output / "runs"
    if not runs.is_dir() or runs.is_symlink():
        return result
    for folder in sorted(runs.iterdir(), reverse=True):
        if folder.is_symlink() or not folder.is_dir():
            continue
        video = folder / "video.mp4"
        manifest = read_json(folder / "manifest.json")
        if manifest.get("status") != "complete" or video.is_symlink() or not video.is_file():
            continue
        verification = read_json(folder / "verification.json")
        try:
            if (verification.get("full_decode_passed") is not True
                    or verification.get("size_bytes") != video.stat().st_size):
                continue
            item = Render(video, read_json(folder / "storyboard.json"), verification,
                          manifest.get("script_source") == "deepseek")
            if item.title in result and filecmp.cmp(result[item.title].video, video, shallow=False):
                # Keep the primary export's credits and title, with verified script provenance.
                original = result[item.title]
                if original.video == latest and original.board == item.board:
                    result[item.title] = Render(latest, original.board, original.verification, item.deepseek)
                continue
        except OSError:
            # An incomplete or removed run must not hide the rest of the library.
            continue
        name = item.title
        version = 1
        while name in result:
            version += 1
            name = f"{item.title} (earlier {version - 1})"
        result[name] = item
    return result
