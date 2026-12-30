"""Opt-in real rendering check; the test tone is never a submission voiceover."""
import os
import shutil
import tempfile
import unittest
from pathlib import Path

from media import VisualAsset, create_fallback
from rendering import (RenderError, assemble_video, create_overlay, ffmpeg,
                       render_scene, verify_video)
from storyboard import load_storyboard


@unittest.skipUnless(os.getenv("RUN_FFMPEG_TESTS") == "1", "set RUN_FFMPEG_TESTS=1 for real FFmpeg checks")
class FFmpegIntegrationTests(unittest.TestCase):
    def test_motion_render_concatenation_audio_and_silence_rejection(self):
        with tempfile.TemporaryDirectory() as folder:
            work = Path(folder)
            (work / "scenes").mkdir()
            board = load_storyboard(Path("examples/solar-panels.json"))
            create_fallback(board.scenes[0], work / "visual.png", 1)
            create_overlay(board.title, board.scenes[0], 1, 4, work / "overlay.png")
            ffmpeg(["-f", "lavfi", "-i", "sine=frequency=440:duration=7.5",
                    "-ar", "48000", "-ac", "2", str(work / "test-tone.wav")])
            scene = work / "scenes" / "scene_01.mp4"
            render_scene(VisualAsset(path=work / "visual.png", source="pillow-fallback"),
                         work / "test-tone.wav", work / "overlay.png", 7.7, scene, 1)
            scenes = [scene]
            for index in range(2, 5):
                target = scene.with_name(f"scene_{index:02d}.mp4")
                shutil.copy2(scene, target)
                scenes.append(target)
            output = work / "combined.mp4"
            assemble_video(scenes, output, work)
            result = verify_video(output)
            self.assertTrue(result["full_decode_passed"])
            self.assertGreater(result["mean_audio_volume_db"], -55)
            self.assertAlmostEqual(result["duration_seconds"], 30.8, delta=.3)
            self.assertEqual(result["video_codec"], "h264")
            self.assertEqual(result["audio_codec"], "aac")
            silent = work / "silent.mp4"
            ffmpeg(["-i", str(output), "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo",
                    "-map", "0:v:0", "-map", "1:a:0", "-c:v", "copy", "-c:a", "aac",
                    "-t", "30.8", str(silent)])
            with self.assertRaisesRegex(RenderError, "silent"):
                verify_video(silent)


if __name__ == "__main__":
    unittest.main()
