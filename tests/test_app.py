import importlib.util
import unittest
from pathlib import Path
from unittest.mock import patch

from ui_runner import GenerationError


@unittest.skipUnless(importlib.util.find_spec("streamlit"), "Optional Streamlit UI is not installed")
class AppTests(unittest.TestCase):
    def setUp(self):
        from streamlit.testing.v1 import AppTest
        self.app = AppTest.from_file(str(Path(__file__).resolve().parents[1] / "app.py")).run(timeout=15)

    def test_blank_topic_shows_validation_without_request(self):
        with patch("ui_runner.generate_video") as generate:
            self.app.button[0].click().run(timeout=15)
        generate.assert_not_called()
        self.assertFalse(self.app.exception)
        self.assertIn("Enter a topic", self.app.error[0].value)

    def test_successful_submit_passes_options_and_enables_controls_again(self):
        with patch("dotenv.dotenv_values", return_value={"DEEPSEEK_API_KEY": "fake-test-key"}), \
             patch("ui_runner.generate_video", return_value=Path("output/output.mp4")) as generate:
            self.app.text_area[0].set_value("How solar panels work")
            self.app.slider[0].set_value(50)
            self.app.selectbox[0].set_value("Guy · US English")
            self.app.button[0].click().run(timeout=15)
        self.assertFalse(self.app.exception)
        self.assertEqual(generate.call_args.args[:3], ("How solar panels work", 50, "en-US-GuyNeural"))
        self.assertTrue(self.app.success)
        self.assertFalse(self.app.button[0].disabled)
        self.assertIsNone(self.app.session_state.pending_job)
        self.assertEqual(self.app.text_area[0].value, "How solar panels work")
        self.assertEqual(self.app.slider[0].value, 50)
        self.assertEqual(self.app.selectbox[0].value, "Guy · US English")

    def test_generation_error_remains_visible_and_allows_retry(self):
        with patch("dotenv.dotenv_values", return_value={"DEEPSEEK_API_KEY": "fake-test-key"}), \
             patch("ui_runner.generate_video", side_effect=GenerationError("DeepSeek HTTP 401: check the key")):
            self.app.text_area[0].set_value("Solar panels")
            self.app.button[0].click().run(timeout=15)
        self.assertFalse(self.app.exception)
        self.assertIn("HTTP 401", self.app.error[0].value)
        self.assertFalse(self.app.button[0].disabled)
        self.assertIsNone(self.app.session_state.pending_job)
        self.assertEqual(self.app.text_area[0].value, "Solar panels")
