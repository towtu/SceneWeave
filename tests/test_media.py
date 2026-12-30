import asyncio
import copy
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from PIL import Image

from media import (MediaError, VisualAsset, clean_html, fetch_visual, license_allowed,
                   search_commons, synthesize_narration, validate_asset_url, write_attributions)
from storyboard import load_storyboard


class MediaTests(unittest.TestCase):
    def setUp(self):
        self.scene = load_storyboard(Path("examples/solar-panels.json")).scenes[0]

    def test_rejects_untrusted_download_hosts_and_schemes(self):
        for url in ("http://upload.wikimedia.org/a.jpg", "https://localhost/a",
                    "https://upload.wikimedia.org.evil.test/a", "file:///etc/passwd",
                    "https://user:pass@upload.wikimedia.org/a.jpg"):
            with self.assertRaises(MediaError):
                validate_asset_url(url)
        validate_asset_url("https://upload.wikimedia.org/wikipedia/commons/a/ab/photo.jpg")
        validate_asset_url("https://thumb.wikimedia.org/wikipedia/commons/thumb/a/ab/photo.jpg/1280px-photo.jpg")

    def test_disabled_network_creates_valid_fallback_with_honest_source(self):
        with tempfile.TemporaryDirectory() as folder:
            asset = fetch_visual(self.scene, Path(folder), 1, "", set())
            self.assertEqual(asset.kind, "image")
            self.assertEqual(asset.source, "pillow-fallback")
            with Image.open(asset.path) as image:
                self.assertEqual(image.size, (1600, 900))

    def test_license_filter_rejects_unsupported_or_ambiguous_conditions(self):
        for name in ("CC BY-SA 4.0", "CC BY-NC 4.0", "CC BY-ND 4.0", "Unknown", ""):
            self.assertFalse(license_allowed(name, "https://creativecommons.org/licenses/by/4.0/"))
        self.assertTrue(license_allowed("CC BY 4.0", "https://creativecommons.org/licenses/by/4.0/"))
        self.assertFalse(license_allowed("CC BY 4.0", "https://example.com/licenses/by/4.0/"))
        self.assertTrue(license_allowed("Public domain", ""))
        self.assertEqual(clean_html('<a href="x">Alice &amp; Bob</a>'), "Alice & Bob")

    @patch("media.httpx.Client")
    def test_commons_contract_preserves_attribution_and_sends_user_agent(self, client):
        response = MagicMock()
        response.content = b"small fixture"
        response.json.return_value = {"query": {"pages": [{
            "title": "File:Solar farm.jpg", "index": 1, "imageinfo": [{
                "mime": "image/jpeg", "width": 2000, "height": 1200,
                "thumburl": "https://upload.wikimedia.org/wikipedia/commons/a/ab/solar.jpg",
                "descriptionurl": "https://commons.wikimedia.org/wiki/File:Solar_farm.jpg",
                "extmetadata": {
                    "Artist": {"value": "<b>Alice Photographer</b>"},
                    "LicenseShortName": {"value": "CC BY 4.0"},
                    "LicenseUrl": {"value": "https://creativecommons.org/licenses/by/4.0/"}
                }
            }]
        }]}}
        client.return_value.__enter__.return_value.get.return_value = response
        assets = search_commons("solar farm", "SceneWeaveTest/1.0")
        self.assertEqual(len(assets), 1)
        self.assertEqual(assets[0].author, "Alice Photographer")
        self.assertEqual(client.call_args.kwargs["headers"]["User-Agent"], "SceneWeaveTest/1.0")
        # Real Commons searches can rank graphics and scanned documents above photographs.
        photograph = response.json.return_value["query"]["pages"][0]
        unsuitable = []
        for title in ("File:Solar panel color icon.png", "File:Solar circuit diagram.jpg",
                      "File:Growatt inverter data sheet.jpg", "File:Solar installation map.png"):
            page = copy.deepcopy(photograph)
            page["title"] = title
            page["index"] = 0
            unsuitable.append(page)
        response.json.return_value["query"]["pages"] = unsuitable + [photograph]
        self.assertEqual([asset.title for asset in search_commons("solar farm", "SceneWeaveTest/1.0")],
                         ["File:Solar farm.jpg"])
        with tempfile.TemporaryDirectory() as folder:
            write_attributions(assets, Path(folder))
            text = (Path(folder) / "ATTRIBUTIONS.txt").read_text()
            for required in ("Alice Photographer", "CC BY 4.0", "creativecommons.org", "Solar_farm", "cropping"):
                self.assertIn(required, text)

    @patch("media.search_commons", side_effect=MediaError("HTTP 503"))
    def test_provider_failure_creates_fallback(self, search):
        with tempfile.TemporaryDirectory() as folder:
            asset = fetch_visual(self.scene, Path(folder), 1, "TestPrototype/0.1", set())
            self.assertEqual(asset.source, "pillow-fallback")

    def test_scene_context_selection_skips_high_ranked_but_wrong_subject(self):
        scene = self.scene.model_copy(update={
            "narration": "The sapling matures into a tall tree with a spreading canopy.",
            "caption": "A mature tree", "keywords": ["mature tree", "tree with seeds"],
            "visual_style": "Wide shot of a large mature tree",
        })
        wrong = VisualAsset(path=Path(), title="File:Tree peony seeds.jpg", download_url="https://upload.wikimedia.org/seeds.jpg")
        right = VisualAsset(path=Path(), title="File:Mature oak tree.jpg", download_url="https://upload.wikimedia.org/tree.jpg")
        with tempfile.TemporaryDirectory() as folder, \
             patch("media.search_commons", return_value=[wrong, right]), \
             patch("media.rank_image_candidates", return_value=[1], create=True), \
             patch("media.download_image") as download:
            asset = fetch_visual(scene, Path(folder), 3, "TestPrototype/0.1", set())
        self.assertEqual(asset.title, right.title)
        self.assertEqual(download.call_count, 1)

    def test_no_contextual_candidate_uses_illustration_instead_of_random_photo(self):
        unrelated = VisualAsset(path=Path(), title="File:A random building.jpg", download_url="https://upload.wikimedia.org/building.jpg")
        with tempfile.TemporaryDirectory() as folder, \
             patch("media.search_commons", return_value=[unrelated]), \
             patch("media.rank_image_candidates", return_value=[], create=True), \
             patch("media.download_image") as download:
            asset = fetch_visual(self.scene, Path(folder), 1, "TestPrototype/0.1", set())
            self.assertEqual(asset.source, "pillow-fallback")
        download.assert_not_called()


class NarrationTimeoutTests(unittest.IsolatedAsyncioTestCase):
    async def test_hung_speech_process_is_killed_and_retry_is_bounded(self):
        real_spawn = asyncio.create_subprocess_exec
        real_wait = asyncio.wait_for
        processes = []

        async def bounded_wait(awaitable, timeout):
            return await real_wait(awaitable, min(timeout, .05))

        async def stuck_library_call(*args, **kwargs):
            await asyncio.sleep(30)

        async def hang_instead_of_tts(*args, **kwargs):
            process = await real_spawn(sys.executable, "-c", "import time; time.sleep(30)",
                                       stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
            processes.append(process)
            return process

        started = time.monotonic()
        with tempfile.TemporaryDirectory() as folder, \
             patch("media.EDGE_TTS_TIMEOUT", .05, create=True), \
             patch("edge_tts.Communicate") as old_client, \
             patch("media.asyncio.wait_for", side_effect=bounded_wait), \
             patch("media.asyncio.create_subprocess_exec", side_effect=hang_instead_of_tts):
            old_client.return_value.save.side_effect = stuck_library_call
            with self.assertRaisesRegex(MediaError, "after 2 attempts"):
                await synthesize_narration("Solar panels turn sunlight into electricity.",
                                           "en-US-AriaNeural", Path(folder) / "speech.mp3")
        self.assertLess(time.monotonic() - started, 4)
        self.assertEqual(len(processes), 2)
        self.assertTrue(all(process.returncode is not None for process in processes))


if __name__ == "__main__":
    unittest.main()
