#!/usr/bin/env python3
"""Generate a narrated educational MP4 from one topic."""
from __future__ import annotations

import argparse
import asyncio
import logging
import os
import re
import shutil
import sys
from pathlib import Path

from dotenv import load_dotenv

from media import DEFAULT_USER_AGENT, MediaError
from pipeline import build_video, create_run
from rendering import RenderError, audio_duration
from storyboard import StoryboardError, generate_storyboard, load_storyboard, safe_error

PROJECT_ROOT = Path(__file__).resolve().parent


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Topic → DeepSeek storyboard → Commons photos → narrated HD MP4")
    parser.add_argument("--topic", help="Educational or informational video topic")
    parser.add_argument("--storyboard", type=Path,
                        help="Skip script generation; configured DeepSeek key still reviews photo relevance")
    parser.add_argument("--duration", type=int, default=45, choices=range(30, 61), metavar="30–60",
                        help="Target seconds, default 45; adjusts speech tempo without changing pitch")
    parser.add_argument("--voice", default=os.getenv("EDGE_TTS_VOICE") or "en-US-AriaNeural",
                        help="Edge TTS voice, default en-US-AriaNeural")
    parser.add_argument("--output-dir", type=Path, default=PROJECT_ROOT / "output")
    parser.add_argument("--fallback-visuals", action="store_true", help="Use local Pillow visuals; skip Commons requests")
    parser.add_argument("--storyboard-only", action="store_true", help="Generate/validate and save the storyboard, then exit")
    parser.add_argument("--audio-dir", type=Path, help="Reuse a run's Edge TTS audio folder; exact storyboard/voice required")
    args = parser.parse_args(argv)
    if not args.topic and not args.storyboard:
        parser.error("provide --topic, or explicitly use --storyboard for local testing")
    if args.topic is not None:
        args.topic = args.topic.strip()
        if not 1 <= len(args.topic) <= 300 or any(ord(c) < 32 for c in args.topic):
            parser.error("topic must contain 1–300 printable characters")
    if not re.fullmatch(r"[A-Za-z]{2,3}-[A-Za-z]{2}-[A-Za-z0-9]+Neural", args.voice):
        parser.error("voice must be an Edge neural voice name, e.g. en-US-AriaNeural")
    return args


def licensed_music() -> tuple[Path | None, Path | None]:
    track = os.getenv("BACKGROUND_MUSIC", "").strip()
    license_path = os.getenv("BACKGROUND_MUSIC_LICENSE", "").strip()
    if not track:
        return None, None
    music, license_file = Path(track).expanduser(), Path(license_path).expanduser()
    if not license_path or not music.is_file() or not license_file.is_file() or not license_file.read_text().strip():
        logging.warning("Music skipped: provide a local track and a nonempty license/permission file")
        return None, None
    audio_duration(music)
    return music, license_file


def main(argv: list[str] | None = None) -> int:
    load_dotenv(PROJECT_ROOT / ".env")
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
    # Provider libraries must not log request headers/credentials in ordinary runs.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("openai").setLevel(logging.WARNING)
    args = parse_args(argv)
    api_key = os.getenv("DEEPSEEK_API_KEY", "")
    try:
        if sys.version_info < (3, 12):
            raise RuntimeError("Python 3.12 or newer is required")
        if not args.storyboard_only:
            for binary in ("ffmpeg", "ffprobe"):
                if not shutil.which(binary):
                    raise RenderError(f"{binary} is not installed; on Arch run: sudo pacman -S ffmpeg")
        if args.storyboard:
            board = load_storyboard(args.storyboard)
            source = "saved-storyboard"
            logging.info("Using explicitly selected saved storyboard; no AI generation is claimed")
        else:
            logging.info("[Script] Generating structured storyboard with DeepSeek deepseek-flash")
            board = generate_storyboard(args.topic, api_key, args.duration)
            source = "deepseek"
        topic = args.topic or board.title
        if args.storyboard_only:
            run = create_run(args.output_dir, board, topic, source, args.voice, args.duration)
            logging.info("Validated storyboard saved to %s", run / "storyboard.json")
            return 0
        music, music_license = licensed_music()
        user_agent = "" if args.fallback_visuals else (os.getenv("WIKIMEDIA_USER_AGENT") or DEFAULT_USER_AGENT)
        video = asyncio.run(build_video(
            board, args.output_dir, topic, source, args.voice, args.duration, user_agent,
            music, music_license, args.audio_dir, relevance_api_key=api_key,
        ))
        print(f"Video ready: {video}")
        print(f"Image credits: {args.output_dir / 'ATTRIBUTIONS.txt'}")
        return 0
    except (StoryboardError, MediaError, RenderError, OSError, ValueError, RuntimeError) as exc:
        logging.error("%s", safe_error(exc, api_key))
        return 1
    except KeyboardInterrupt:
        logging.error("Generation interrupted; existing verified output is preserved")
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
