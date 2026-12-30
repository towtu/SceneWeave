# SceneWeave

SceneWeave turns a topic into a 30–60 second narrated explainer. Review the script scene by scene, jump to a frame in the player, then download the MP4 and the image credits for that project. The Python application runs on your computer.

![SceneWeave with a saved solar explainer in the player and a separate draft on the left](docs/studio.png)

The screenshot shows a saved render. A fresh checkout starts with an empty library. [Image credits](docs/visual-credits.txt)

## Try a saved storyboard

Use Python 3.12 or later and install FFmpeg with ffprobe, libx264 and AAC support. The following commands run from the repository root in a Unix shell.

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements-ui.txt
python main.py --storyboard examples/solar-panels.json --fallback-visuals
python -m streamlit run app.py
```

Open [the studio](http://127.0.0.1:8501). The example uses a handwritten script and locally drawn illustrations. It requires internet access for Edge TTS narration but no API key. For the command line alone, install `requirements.txt`.

## Generate a new video

Copy `.env.example` to `.env` and set `DEEPSEEK_API_KEY` there. Keep that file private. Pick a topic, duration and voice in the studio, or use the CLI.

```bash
python main.py --topic "How solar panels work" --duration 50 --voice en-US-GuyNeural
```

DeepSeek generates a structured storyboard. Pydantic checks the scene count, narration, captions and image keywords. The app searches Wikimedia Commons, keeps attribution metadata and can draw a fallback illustration when it cannot find a suitable photo. FFmpeg combines the visuals and narration. The verifier checks the streams, duration, audio levels and full decode before promoting a render to the latest export.

The latest video is `output/output.mp4`. Keep `output/ATTRIBUTIONS.txt` with it when sharing. Completed runs live under `output/runs/`. Switching saved projects leaves the current topic in the form. A failed render leaves the previous verified export available.

### Data and costs

- Topic generation sends the prompt to DeepSeek. When a key is configured, photo relevance checks can also use DeepSeek, including with a saved script. API charges may apply.
- Narration text goes to Edge TTS. Photo searches send keywords to Wikimedia Commons. Use `--fallback-visuals` to skip the photo search.
- For a local re-render, supply `--storyboard`, matching audio from a previous run via `--audio-dir`, and `--fallback-visuals`. Omit the API key. Use only content you have permission to share.

## Run the tests

```bash
python -m unittest discover -s tests
RUN_FFMPEG_TESTS=1 python -m unittest discover -s tests
```

The second command includes a real FFmpeg render and a silent-audio rejection check. Tests use fixtures for external services. The lock files record the package versions used for verification.
