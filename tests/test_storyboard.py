"""Provider and input contracts; no API keys or network needed."""
import copy
import json
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import httpx
from openai import AuthenticationError
from pydantic import ValidationError

from storyboard import (Scene, Storyboard, StoryboardError, generate_storyboard,
                        load_storyboard, rank_image_candidates, safe_error)

SAMPLE = Path(__file__).resolve().parents[1] / "examples/solar-panels.json"


def completion(content):
    return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=content))])


class StoryboardTests(unittest.TestCase):
    def setUp(self):
        self.data = json.loads(SAMPLE.read_text())

    def test_sample_has_four_valid_scenes(self):
        board = load_storyboard(SAMPLE)
        self.assertEqual(len(board.scenes), 4)
        self.assertEqual(board.title, "How Solar Panels Work")

    def test_rejects_missing_caption_and_unknown_fields(self):
        del self.data["scenes"][0]["caption"]
        with self.assertRaises(ValidationError):
            Storyboard.model_validate(self.data)
        self.data = json.loads(SAMPLE.read_text())
        self.data["shell_command"] = "should never be accepted"
        with self.assertRaises(ValidationError):
            Storyboard.model_validate(self.data)

    def test_rejects_scene_count_and_bad_keyword_types(self):
        for count in (0, 3, 6):
            bad = copy.deepcopy(self.data)
            bad["scenes"] = (bad["scenes"] * 2)[:count]
            with self.assertRaises(ValidationError):
                Storyboard.model_validate(bad)
        self.data["scenes"][0]["keywords"] = "solar panels"
        with self.assertRaises(ValidationError):
            Storyboard.model_validate(self.data)

    def test_rejects_empty_or_unbounded_narration(self):
        for text in ("   ", "x" * 1600):
            self.data["scenes"][0]["narration"] = text
            with self.assertRaises(ValidationError):
                Storyboard.model_validate(self.data)

    @patch("storyboard.OpenAI")
    def test_retries_malformed_response_then_accepts_valid_json(self, sdk):
        create = sdk.return_value.__enter__.return_value.chat.completions.create
        create.side_effect = [completion("not json"), completion(json.dumps(self.data))]
        board = generate_storyboard("How solar panels work", "test-secret", 45)
        self.assertEqual(board.title, self.data["title"])
        self.assertEqual(create.call_count, 2)
        self.assertEqual(create.call_args.kwargs["model"], "deepseek-flash")
        self.assertEqual(create.call_args.kwargs["response_format"], {"type": "json_object"})
        self.assertEqual(sdk.call_args.kwargs["base_url"], "https://api.deepseek.com")

    @patch("storyboard.OpenAI")
    def test_retry_count_is_bounded(self, sdk):
        create = sdk.return_value.__enter__.return_value.chat.completions.create
        create.return_value = completion("")
        with self.assertRaisesRegex(StoryboardError, "3 attempts"):
            generate_storyboard("solar panels", "test-secret", 45)
        self.assertEqual(create.call_count, 3)

    @patch("storyboard.time.sleep")
    @patch("storyboard.OpenAI")
    def test_retries_short_narration_before_accepting_a_45_second_script(self, sdk, _sleep):
        short = copy.deepcopy(self.data)
        for scene in short["scenes"]:
            scene["narration"] = " ".join(scene["narration"].split()[:17])
        # Valid JSON and 68 words used to pass even though Guy reads it in about 26s.
        self.assertEqual(sum(len(s.narration.split()) for s in Storyboard.model_validate(short).scenes), 68)
        create = sdk.return_value.__enter__.return_value.chat.completions.create
        create.side_effect = [completion(json.dumps(short)), completion(json.dumps(self.data))]
        board = generate_storyboard("tree life cycle", "test-secret", 45)
        self.assertEqual(board.model_dump(), self.data)
        self.assertEqual(create.call_count, 2)

    @patch("storyboard.time.sleep")
    @patch("storyboard.OpenAI")
    def test_duration_validation_accepts_short_script_for_30_seconds_but_retries_long_script(self, sdk, _sleep):
        short = copy.deepcopy(self.data)
        for scene in short["scenes"]:
            scene["narration"] = " ".join(scene["narration"].split()[:17])
        create = sdk.return_value.__enter__.return_value.chat.completions.create
        create.side_effect = [completion(json.dumps(self.data)), completion(json.dumps(short))]
        board = generate_storyboard("tree life cycle", "test-secret", 30)
        self.assertEqual(sum(len(s.narration.split()) for s in board.scenes), 68)
        self.assertEqual(create.call_count, 2)

    @patch("storyboard.time.sleep")
    @patch("storyboard.OpenAI")
    def test_duration_mismatch_retries_remain_bounded(self, sdk, _sleep):
        create = sdk.return_value.__enter__.return_value.chat.completions.create
        create.return_value = completion(json.dumps(self.data))
        # 110 words is valid generally, but too short for the 60-second budget.
        with self.assertRaisesRegex(StoryboardError, "3 attempts"):
            generate_storyboard("tree life cycle", "test-secret", 60)
        self.assertEqual(create.call_count, 3)

    def test_missing_key_is_actionable(self):
        with self.assertRaisesRegex(StoryboardError, "DEEPSEEK_API_KEY"):
            generate_storyboard("solar panels", "", 45)

    @patch("storyboard.OpenAI")
    def test_authentication_error_is_reported_without_retries_or_key_leak(self, sdk):
        create = sdk.return_value.__enter__.return_value.chat.completions.create
        response = httpx.Response(401, request=httpx.Request("POST", "https://api.deepseek.com/chat/completions"))
        create.side_effect = AuthenticationError("Invalid key fake-secret", response=response, body=None)
        with self.assertRaises(StoryboardError) as caught:
            generate_storyboard("solar panels", "fake-secret", 45)
        self.assertIn("HTTP 401", str(caught.exception))
        self.assertNotIn("fake-secret", str(caught.exception))
        self.assertEqual(create.call_count, 1)

    def test_connection_diagnostic_preserves_underlying_error(self):
        error = RuntimeError("Connection error")
        error.__cause__ = OSError("DNS resolution failed")
        self.assertIn("DNS resolution failed", safe_error(error))

    @patch("storyboard.OpenAI")
    def test_image_review_receives_scene_context_and_returns_only_candidate_ids(self, sdk):
        create = sdk.return_value.__enter__.return_value.chat.completions.create
        create.return_value = completion('{"ids": [1]}')
        scene = Scene.model_validate(self.data["scenes"][0])
        candidates = [{"title": "Unrelated building", "description": "A city"},
                      {"title": "Solar panels", "description": "Photovoltaic cells in sunlight"}]
        self.assertEqual(rank_image_candidates(scene, candidates, "test-secret"), [1])
        request = create.call_args.kwargs
        payload = json.loads(request["messages"][1]["content"])
        self.assertEqual(payload["scene"]["narration"], scene.narration)
        self.assertEqual(payload["photos"][1]["description"], candidates[1]["description"])
        self.assertNotIn("test-secret", json.dumps(payload))
        self.assertEqual(request["model"], "deepseek-flash")

    @patch("storyboard.OpenAI")
    def test_image_review_rejects_invalid_and_duplicate_candidate_ids(self, sdk):
        create = sdk.return_value.__enter__.return_value.chat.completions.create
        scene = Scene.model_validate(self.data["scenes"][0])
        for ids in ([-1], [99], [0, 0], [True], ["0"]):
            with self.subTest(ids=ids):
                create.return_value = completion(json.dumps({"ids": ids}))
                with self.assertRaises(StoryboardError):
                    rank_image_candidates(scene, [{"title": "Solar panels"}], "test-secret")

    @patch("storyboard.OpenAI")
    def test_no_key_uses_strict_primary_subject_matching_without_llm(self, sdk):
        scene = Scene.model_validate(self.data["scenes"][0]).model_copy(update={"keywords": ["mature tree"]})
        candidates = [{"title": "Tree peony seeds", "description": "A close-up of seeds"},
                      {"title": "Mature oak tree", "description": "A large oak"}]
        self.assertEqual(rank_image_candidates(scene, candidates, ""), [1])
        sdk.assert_not_called()


if __name__ == "__main__":
    unittest.main()
