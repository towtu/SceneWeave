import os
import subprocess
import sys
import unittest
from unittest.mock import patch

from ui_runner import (GENERATION_LOCK, GenerationError, generate_video,
                       progress_from_line, validate_request)


class UIRunnerTests(unittest.TestCase):
    def test_invalid_requests_never_start_a_generator(self):
        for topic, duration, voice in (("  ", 45, "en-US-AriaNeural"),
                                      ("x" * 301, 45, "en-US-AriaNeural"),
                                      ("Solar\x00panels", 45, "en-US-AriaNeural"),
                                      ("Solar panels", 10, "en-US-AriaNeural"),
                                      ("Solar panels", 45, "unrecognized-voice")):
            with self.subTest(topic=topic[:20], duration=duration, voice=voice), \
                 patch("ui_runner.subprocess.Popen") as spawn:
                with self.assertRaises(GenerationError):
                    generate_video(topic, duration, voice, lambda *_: None)
                spawn.assert_not_called()
        self.assertEqual(validate_request(" Solar panels ", 45, "en-US-AriaNeural"),
                         "Solar panels")

    def test_progress_tracks_real_scene_events_in_order(self):
        events = ("INFO: [Script] Generating", "INFO: [Speech 1/5] Intro",
                  "INFO: [Speech 5/5] Ending", "INFO: [Visual 1/5] Searching",
                  "INFO: [Visual 5/5] Searching", "INFO: [Render 1/5] Intro",
                  "INFO: [Render 5/5] Ending", "INFO: [Export] Combining",
                  "INFO: [Verify] Checking", "Video ready: output/output.mp4")
        progress = [progress_from_line(event) for event in events]
        self.assertTrue(all(event is not None for event in progress))
        values = [event[0] for event in progress]
        self.assertEqual(values, sorted(values))
        self.assertEqual(values[-1], 1.0)
        self.assertIn("1 of 5", progress[1][1])
        self.assertIsNone(progress_from_line("Narration duration: 9.46s"))

    def test_provider_error_is_redacted_and_lock_is_released(self):
        real_spawn = subprocess.Popen
        secret = "temporary-ui-test-key"

        def fail_instead_of_generate(command, **kwargs):
            return real_spawn([sys.executable, "-c",
                               f"print('ERROR: HTTP 401 invalid credential {secret}'); raise SystemExit(1)"],
                              **kwargs)

        with patch.dict(os.environ, {"DEEPSEEK_API_KEY": secret}), \
             patch("ui_runner.subprocess.Popen", side_effect=fail_instead_of_generate):
            with self.assertRaises(GenerationError) as error:
                generate_video("Solar panels", 45, "en-US-AriaNeural", lambda *_: None)
        self.assertIn("HTTP 401", str(error.exception))
        self.assertNotIn(secret, str(error.exception))
        self.assertFalse(GENERATION_LOCK.locked())

    def test_timeout_terminates_real_child_and_prevents_overlapping_jobs(self):
        real_spawn = subprocess.Popen
        processes = []

        def hang_instead_of_generate(command, **kwargs):
            process = real_spawn([sys.executable, "-c", "import time; time.sleep(30)"], **kwargs)
            processes.append(process)
            return process

        with patch("ui_runner.GENERATION_TIMEOUT", .2), \
             patch("ui_runner.subprocess.Popen", side_effect=hang_instead_of_generate):
            with self.assertRaisesRegex(GenerationError, "time limit"):
                generate_video("Solar panels", 45, "en-US-AriaNeural", lambda *_: None)
        self.assertTrue(all(process.poll() is not None for process in processes))
        self.assertFalse(GENERATION_LOCK.locked())
        GENERATION_LOCK.acquire()
        try:
            with self.assertRaisesRegex(GenerationError, "already being generated"):
                generate_video("Solar panels", 45, "en-US-AriaNeural", lambda *_: None)
        finally:
            GENERATION_LOCK.release()
