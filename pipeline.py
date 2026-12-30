"""The minimum end-to-end storyboard → speech → moving captioned MP4 pipeline."""
from __future__ import annotations

import json
import logging
import shutil
from datetime import datetime
from pathlib import Path
from uuid import uuid4

from media import VisualAsset, fetch_visual, synthesize_narration, write_attributions
from rendering import (RenderError, assemble_video, create_overlay, prepare_audio,
                       render_scene, verify_video)
from storyboard import Storyboard

LOG = logging.getLogger(__name__)


def save_json(path: Path, data: object) -> None:
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")


def create_run(output: Path, board: Storyboard, topic: str, source: str,
               voice: str, duration: int) -> Path:
    output.mkdir(parents=True, exist_ok=True)
    run = output / "runs" / (datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid4().hex[:6])
    for name in ("assets", "audio", "scenes", "overlays"):
        (run / name).mkdir(parents=True, exist_ok=True)
    save_json(run / "storyboard.json", board.model_dump())
    save_json(run / "manifest.json", {
        "topic": topic, "script_source": source, "model": "deepseek-flash" if source == "deepseek" else None,
        "voice": voice, "target_duration_seconds": duration, "status": "started",
    })
    return run


async def build_video(board: Storyboard, output: Path, topic: str, source: str,
                      voice: str, target_duration: int, user_agent: str,
                      music: Path | None = None, music_license: Path | None = None,
                      audio_dir: Path | None = None, relevance_api_key: str = "") -> Path:
    run = create_run(output, board, topic, source, voice, target_duration)
    manifest_path = run / "manifest.json"
    manifest = json.loads(manifest_path.read_text())
    LOG.info("Saved %s storyboard: %s", source, run / "storyboard.json")
    LOG.info("Run assets and intermediate files: %s", run)
    raw_audio: list[Path] = []
    durations: list[float] = []
    assets: list[VisualAsset] = []
    try:
        if audio_dir:
            # Re-render only with exact text matches, never unrelated cached speech.
            previous = json.loads((audio_dir / "narration.json").read_text(encoding="utf-8"))
            expected = [scene.narration for scene in board.scenes]
            if previous.get("narrations") != expected or previous.get("voice") != voice:
                raise RenderError("Cached audio does not match this storyboard and voice")
        for index, scene in enumerate(board.scenes, 1):
            LOG.info("[Speech %d/%d] %s", index, len(board.scenes), scene.caption)
            path = run / "audio" / f"scene_{index:02d}.mp3"
            if audio_dir:
                from rendering import audio_duration
                shutil.copy2(audio_dir / path.name, path)
                duration = audio_duration(path)
            else:
                duration = await synthesize_narration(scene.narration, voice, path)
            raw_audio.append(path)
            durations.append(duration)
            LOG.info("Narration duration: %.2fs", duration)
        save_json(run / "audio" / "narration.json", {
            "voice": voice, "narrations": [scene.narration for scene in board.scenes],
            "source": "edge-tts", "raw_durations_seconds": durations,
        })
        # Measured speech controls each scene; a small uniform tempo correction meets the target.
        padding = .18
        speed = sum(durations) / (target_duration - padding * len(board.scenes))
        if not .65 <= speed <= 1.6:
            raise RenderError(
                f"Narration requires an unnatural {speed:.2f}x speech speed for {target_duration}s. "
                "Use a closer --duration or shorten/expand the storyboard."
            )
        LOG.info("Narration tempo %.2fx; target %ds (pitch preserved)", speed, target_duration)
        used_urls: set[str] = set()
        for index, scene in enumerate(board.scenes, 1):
            LOG.info("[Visual %d/%d] Searching Commons: %s", index, len(board.scenes), scene.keywords[0])
            assets.append(fetch_visual(scene, run / "assets", index, user_agent, used_urls, relevance_api_key))
            # Save attribution immediately, even if a later render fails.
            write_attributions(assets, run)
        rendered: list[Path] = []
        timings = []
        for index, (scene, asset, audio) in enumerate(zip(board.scenes, assets, raw_audio), 1):
            LOG.info("[Render %d/%d] %s", index, len(board.scenes), scene.caption)
            wav = run / "audio" / f"scene_{index:02d}.wav"
            duration = prepare_audio(audio, wav, speed) + padding
            overlay = run / "overlays" / f"scene_{index:02d}.png"
            short_author = asset.author if len(asset.author) <= 65 else asset.author[:62] + "..."
            credit = (f"Photo: {short_author}  |  {asset.license}  |  Wikimedia Commons"
                      if asset.source == "wikimedia-commons" else "Local Pillow illustration")
            create_overlay(board.title, scene, index, len(board.scenes), overlay, credit)
            segment = run / "scenes" / f"scene_{index:02d}.mp4"
            render_scene(asset, wav, overlay, duration, segment, index)
            rendered.append(segment)
            timings.append({"scene": index, "duration_seconds": round(duration, 4),
                            "narration": scene.narration, "visual_source": asset.source})
        if music and music_license:
            shutil.copy2(music_license, run / "MUSIC_LICENSE.txt")
        LOG.info("[Export] Combining %d scenes", len(rendered))
        candidate = run / "video.mp4"
        assemble_video(rendered, candidate, run, music)
        LOG.info("[Verify] Checking H.264/AAC, dimensions, duration, and full decoding")
        verification = verify_video(candidate)
        save_json(run / "verification.json", verification)
        manifest.update(status="complete", scene_timings=timings,
                        visual_sources=[asset.source for asset in assets],
                        music_included=bool(music), verification=verification,
                        narration_tempo=speed)
        save_json(manifest_path, manifest)
        # Never replace the last successful output until this run passes verification.
        temporary = output / "output.partial.mp4"
        shutil.copy2(candidate, temporary)
        temporary.replace(output / "output.mp4")
        for name in ("ATTRIBUTIONS.txt", "attributions.json", "verification.json"):
            shutil.copy2(run / name, output / name)
        shutil.copy2(run / "storyboard.json", output / "sample-storyboard.json")
        LOG.info("Verified MP4: %s (%.2fs, %.2f MiB)", output / "output.mp4",
                 verification["duration_seconds"], verification["size_bytes"] / 1048576)
        return output / "output.mp4"
    except Exception as exc:
        manifest.update(status="failed", error=str(exc))
        save_json(manifest_path, manifest)
        raise
