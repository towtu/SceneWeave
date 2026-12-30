"""Simple local interface. Start with: python -m streamlit run app.py"""
from __future__ import annotations

import os
from base64 import b64encode
from html import escape
from io import BytesIO
from pathlib import Path

import dotenv
import streamlit as st
from PIL import Image, ImageOps

from preview_frames import extract_preview_frames
from video_library import library
from ui_runner import PROJECT_ROOT, VOICES, GenerationError, generate_video, validate_request

OUTPUT = PROJECT_ROOT / "output"
st.set_page_config(page_title="Sceneweave Video Studio", layout="wide", initial_sidebar_state="collapsed")
st.html(f"<style>{(PROJECT_ROOT / 'studio.css').read_text(encoding='utf-8')}</style>")


def queue_generation() -> None:
    st.session_state.error = ""
    st.session_state.success = False
    st.session_state.form_defaults = {name: st.session_state[name]
                                      for name in ("topic", "duration", "voice")}
    try:
        topic = validate_request(st.session_state.topic, st.session_state.duration,
                                 VOICES[st.session_state.voice])
        configured = (os.getenv("DEEPSEEK_API_KEY")
                      or dotenv.dotenv_values(PROJECT_ROOT / ".env").get("DEEPSEEK_API_KEY"))
        if not configured:
            raise GenerationError("Add DEEPSEEK_API_KEY to the project's .env file, then try again.")
        st.session_state.pending_job = (topic, st.session_state.duration, VOICES[st.session_state.voice])
    except GenerationError as exc:
        st.session_state.error = str(exc)


for key, default in {"pending_job": None, "error": "", "success": False,
                     "form_defaults": {"topic": "", "duration": 45, "voice": next(iter(VOICES))}}.items():
    if key not in st.session_state:
        st.session_state[key] = default
running = st.session_state.pending_job is not None
defaults = st.session_state.form_defaults
# Disabled widgets can lose their browser values across the running/completed rerun.
# Restore the submitted settings before creating widgets; keep durable values separate.
for name, value in defaults.items():
    st.session_state[name] = value


@st.cache_data(show_spinner=False, max_entries=3)
def preview_markup(path: Path, modified_ns: int, size: int, duration: float) -> str:
    # mtime and size invalidate the cache even though the export path is fixed.
    frames = extract_preview_frames(path, duration)
    if not frames:
        return ""

    def photo(data: bytes, width: int) -> str:
        # Crop only the small contact images. Captions and credits stay in the video.
        with Image.open(BytesIO(data)) as image:
            w, h = image.size
            image = image.crop((0, int(h * .14), w, int(h * .75)))
            image = ImageOps.fit(image, (width, round(width * 9 / 16)), Image.Resampling.LANCZOS)
            stream = BytesIO()
            image.save(stream, "JPEG", quality=86)
            return "data:image/jpeg;base64," + b64encode(stream.getvalue()).decode("ascii")

    # Show the conclusion of the explainer. Skip a fade if a sample is near black.
    for _, data in reversed(frames):
        with Image.open(BytesIO(data)) as sample:
            if sample.convert("L").resize((1, 1)).getpixel((0, 0)) >= 36:
                break
    poster = photo(data, 980)
    buttons = []
    for time, frame in frames:
        minutes, seconds = divmod(int(time), 60)
        stamp = f"{minutes}:{seconds:02}"
        buttons.append(f'<button type="button" aria-label="Jump to {stamp}" data-at="{time:.3f}">'
                       f'<img src="{photo(frame, 240)}" alt=""><span>{stamp}</span></button>')
    return (f'<div class="filmstrip" role="group" aria-label="Video timeline" hidden '
            f'data-poster="{poster}">{"".join(buttons)}</div>')


@st.fragment
def video_workspace() -> None:
    renders = library(OUTPUT)
    if not renders:
        st.html("""
        <div class="empty-screen">
          <div class="empty-mark" aria-hidden="true"></div>
          <h2>Video preview</h2>
          <p>Your video and script will appear here after the first render.</p>
        </div>""")
        return
    latest = next(iter(renders))
    with st.container(key="title"):
        heading = st.empty()
        if len(renders) > 1:
            # A new successful export starts at the latest item, even if it reuses a title.
            selected = st.selectbox("Saved videos", list(renders), label_visibility="collapsed",
                                    key=f"library_{renders[latest].video.stat().st_mtime_ns}",
                                    disabled=running, filter_mode=None)
            # The native selector is single-line. Let the visible heading wrap
            # while the underlying control keeps its keyboard and touch behavior.
            st.html(f'<h2 class="chosen-video">{escape(selected or latest)}</h2>')
        else:
            selected = latest
            st.html(f'<h2 class="render-title">{escape(latest)}</h2>')
    item = renders.get(selected, renders[latest])
    video, board, verified = item.video, item.board, item.verification
    duration = verified.get("duration_seconds")
    size = video.stat()
    if (not isinstance(duration, (int, float)) or not 0 < duration <= 180
            or verified.get("size_bytes", size.st_size) != size.st_size):
        duration = 0
    details = [f"{duration:.1f} s"] if duration else []
    if duration and verified.get("height") in (720, 1080):
        details.append(f'{verified["height"]}p')
    details.append(f"{size.st_size/1_000_000:.1f} MB")
    label = "Latest render" if selected == latest and not running else "Saved render"
    if item.deepseek:
        label += ' <span class="source">· DeepSeek script</span>'
    heading.html(f'<div class="render-info"><span>{label}</span>'
                 f'<span>{"  ·  ".join(details)}</span></div>')
    with st.container(key="screen"):
        content = video.read_bytes()
        st.video(content, format="video/mp4", alt=f"Narrated video — {item.title}")
        try:
            markup = preview_markup(video, size.st_mtime_ns, size.st_size, duration) if duration else ""
        except (OSError, ValueError):
            # A broken thumbnail should not prevent playback or downloading.
            markup = ""
        if markup:
            # Only the bundled script, numeric timestamps and local JPEGs enter this block.
            player = (PROJECT_ROOT / "studio_player.js").read_text(encoding="utf-8")
            st.html(markup + f"<script>{player}</script>", unsafe_allow_javascript=True)
    credits = item.credits
    has_credits = credits.is_file() and not credits.is_symlink()
    with st.container(key="exports"):
        left, right = st.columns(2, gap="small")
        left.download_button("Download MP4", content, file_name="output.mp4", icon=":material/download:",
                             mime="video/mp4", width="stretch", on_click="ignore")
        if has_credits:
            right.download_button("Download image credits", credits.read_text(encoding="utf-8"),
                                  file_name="ATTRIBUTIONS.txt", mime="text/plain",
                                  icon=":material/description:", width="stretch", on_click="ignore")
        else:
            right.caption("Image credits missing. Check the render folder before sharing.")
    scenes = board.get("scenes")
    if isinstance(scenes, list) and scenes:
        with st.expander("View the script", icon=":material/subject:"):
            for index, scene in enumerate(scenes, 1):
                if not isinstance(scene, dict):
                    continue
                caption = escape(str(scene.get("caption", "")))
                narration = escape(str(scene.get("narration", "")))
                st.html(f'<div class="line"><span>{index:02d}</span><div><b>{caption}</b>'
                        f'<p>{narration}</p></div></div>')
    if has_credits:
        st.caption("Include the image credits when you share this video.")


st.html("""
<div class="studio-header">
  <div class="studio-brand">
    <span class="mark" aria-hidden="true"></span><strong>Sceneweave</strong><span>Video Studio</span>
  </div>
  <div class="local">
    <i aria-hidden="true"></i>Local workspace
  </div>
</div>
""")

create_column, preview_column = st.columns([1, 1.85], gap="large")
with create_column, st.container(key="composer"):
    st.html('<h1>New video</h1><p class="intro">Choose a topic, length and voice.</p>')
    with st.form("generate", border=False):
        st.text_area("Topic", key="topic", height=128, max_chars=300,
                     placeholder="How do solar panels turn sunlight into electricity?", disabled=running)
        st.slider("Duration (seconds)", min_value=30, max_value=60, step=5,
                  key="duration", disabled=running)
        st.selectbox("Narration voice", list(VOICES), key="voice", disabled=running)
        st.form_submit_button("Generating…" if running else "Generate video", type="primary",
                              icon=":material/movie:", width="stretch", disabled=running,
                              on_click=queue_generation)
    outcome = st.empty()
    progress_area = st.empty()
    if st.session_state.error:
        outcome.error(st.session_state.error)
    elif st.session_state.success:
        outcome.success("Your video is ready to review.")
    if not running:
        st.html('<div class="note">Allow a few minutes for rendering. Keep this tab open until your video is ready.</div>')
with preview_column:
    video_workspace()

if running:
    with progress_area.container():
        status = st.status("Starting your video", expanded=True)
        progress = st.progress(0., text="Preparing your topic")

        def update_progress(value: float, label: str) -> None:
            status.update(label=label)
            progress.progress(value, text=label)

        try:
            generate_video(*st.session_state.pending_job, update_progress)
            st.session_state.success = True
            status.update(label="Your video is ready", state="complete", expanded=False)
        except GenerationError as exc:
            st.session_state.error = str(exc)
            status.update(label="Could not create this video", state="error", expanded=False)
        finally:
            st.session_state.pending_job = None
    st.rerun()
