"""Run the existing CLI safely while reporting progress to a local browser UI."""
from __future__ import annotations

import os
import queue
import re
import signal
import subprocess
import sys
import threading
import time
from collections import deque
from collections.abc import Callable
from pathlib import Path

from dotenv import dotenv_values

from storyboard import safe_error

PROJECT_ROOT = Path(__file__).resolve().parent
GENERATION_LOCK = threading.Lock()
GENERATION_TIMEOUT = 15 * 60
VOICES = {
    "Aria · US English": "en-US-AriaNeural",
    "Guy · US English": "en-US-GuyNeural",
    "Sonia · British English": "en-GB-SoniaNeural",
}


class GenerationError(RuntimeError):
    pass


def validate_request(topic: str, duration: int, voice: str) -> str:
    topic = topic.strip()
    if not 1 <= len(topic) <= 300 or any(ord(char) < 32 for char in topic):
        raise GenerationError("Enter a topic with 1–300 printable characters.")
    if not isinstance(duration, int) or not 30 <= duration <= 60:
        raise GenerationError("Choose a duration between 30 and 60 seconds.")
    if voice not in VOICES.values():
        raise GenerationError("Choose one of the available narration voices.")
    return topic


def progress_from_line(line: str) -> tuple[float, str] | None:
    if "[Script]" in line:
        return .05, "Writing your script"
    scene = re.search(r"\[(Speech|Visual|Render) (\d+)/(\d+)\]", line)
    if scene:
        stage, index, count = scene.group(1), int(scene.group(2)), int(scene.group(3))
        start, span, label = {
            "Speech": (.10, .25, "Recording narration"),
            "Visual": (.35, .25, "Finding images"),
            "Render": (.60, .30, "Building your video"),
        }[stage]
        return start + span * min(index / max(1, count), 1), f"{label} · scene {index} of {count}"
    for marker, value, label in (("[Export]", .92, "Combining the scenes"),
                                 ("[Verify]", .96, "Checking video and audio playback"),
                                 ("Video ready:", 1., "Your video is ready")):
        if marker in line:
            return value, label
    return None


def generate_video(topic: str, duration: int, voice: str,
                   on_progress: Callable[[float, str], None]) -> Path:
    topic = validate_request(topic, duration, voice)
    if not GENERATION_LOCK.acquire(blocking=False):
        raise GenerationError("A video is already being generated. Wait for it to finish, then try again.")
    process: subprocess.Popen | None = None
    reader: threading.Thread | None = None
    messages: queue.Queue[str | None] = queue.Queue()
    recent: deque[str] = deque(maxlen=10)
    errors: deque[str] = deque(maxlen=3)
    secret = ""
    try:
        secret = (os.getenv("DEEPSEEK_API_KEY")
                  or dotenv_values(PROJECT_ROOT / ".env").get("DEEPSEEK_API_KEY") or "")
        # Separate process preserves CLI behavior and keeps provider work out of Streamlit.
        process = subprocess.Popen(
            [sys.executable, "-u", str(PROJECT_ROOT / "main.py"), "--topic", topic,
             "--duration", str(duration), "--voice", voice],
            cwd=PROJECT_ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding="utf-8", errors="replace", bufsize=1,
            start_new_session=True,
        )

        def collect_output() -> None:
            assert process is not None and process.stdout is not None
            try:
                for line in process.stdout:
                    messages.put(safe_error(line.strip(), secret))
            finally:
                messages.put(None)

        reader = threading.Thread(target=collect_output, daemon=True)
        reader.start()
        deadline = time.monotonic() + GENERATION_TIMEOUT
        while True:
            if time.monotonic() >= deadline:
                raise GenerationError("Generation reached its time limit. Try again with a shorter topic.")
            try:
                line = messages.get(timeout=.2)
            except queue.Empty:
                continue
            if line is None:
                break
            recent.append(line)
            if line.startswith("ERROR:"):
                errors.append(line.removeprefix("ERROR:").strip())
            event = progress_from_line(line)
            if event:
                on_progress(*event)
        if process.wait(timeout=3):
            raise GenerationError(errors[-1] if errors else "\n".join(recent)[-1500:])
        video = PROJECT_ROOT / "output" / "output.mp4"
        if not video.is_file():
            raise GenerationError("The generator finished without an MP4. Try again and check the terminal log.")
        return video
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise GenerationError(safe_error(exc, secret)) from exc
    finally:
        if process is not None:
            if process.poll() is None:
                # Terminate the whole job, including a current Edge TTS or FFmpeg child.
                try:
                    os.killpg(process.pid, signal.SIGTERM)
                    process.wait(timeout=3)
                except ProcessLookupError:
                    pass
                except subprocess.TimeoutExpired:
                    os.killpg(process.pid, signal.SIGKILL)
                    process.wait(timeout=3)
            if reader:
                reader.join(timeout=1)
            if process.stdout:
                process.stdout.close()
        GENERATION_LOCK.release()
