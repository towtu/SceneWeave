import json
from pathlib import Path
import tempfile
import unittest

from video_library import library, read_json


class LibraryTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.output = self.root / "output"
        self.output.mkdir()

    def make_run(self, name="01", title="Seed", content=b"render"):
        folder = self.output / "runs" / name
        folder.mkdir(parents=True)
        (folder / "video.mp4").write_bytes(content)
        (folder / "storyboard.json").write_text(json.dumps({"title": title}))
        (folder / "manifest.json").write_text('{"status":"complete","script_source":"deepseek"}')
        (folder / "verification.json").write_text(json.dumps({
            "full_decode_passed": True, "size_bytes": len(content), "duration_seconds": 45,
        }))
        (folder / "ATTRIBUTIONS.txt").write_text(f"credits for {name}")
        return folder

    def test_unfinished_missing_and_changed_renders_are_not_presented(self):
        self.assertEqual(library(self.output), {})
        (self.make_run("a") / "manifest.json").write_text('{"status":"failed"}')
        (self.make_run("b") / "video.mp4").write_bytes(b"cut")
        (self.make_run("c") / "verification.json").write_text("[]")
        (self.make_run("d") / "manifest.json").write_text("truncated")
        (self.make_run("e") / "verification.json").write_text('{"full_decode_passed":false}')
        (self.make_run("f") / "video.mp4").unlink()
        self.assertEqual(library(self.output), {})

    def test_same_title_keeps_distinct_videos_and_matching_credits(self):
        self.make_run("01", content=b"first")
        self.make_run("02", content=b"later")
        items = list(library(self.output).values())
        self.assertEqual([entry.video.read_bytes() for entry in items], [b"later", b"first"])
        self.assertEqual([entry.credits.read_text() for entry in items], ["credits for 02", "credits for 01"])

    def test_latest_export_is_not_listed_twice_or_assigned_unrelated_provenance(self):
        self.make_run()
        (self.output / "output.mp4").write_bytes(b"render")
        (self.output / "sample-storyboard.json").write_text('{"title":"Seed"}')
        [latest] = library(self.output).values()
        self.assertTrue(latest.deepseek)
        self.assertEqual(latest.video, self.output / "output.mp4")
        (self.output / "sample-storyboard.json").write_text('{"title":"Seed","scenes":[]}')
        self.assertFalse(library(self.output)["Seed"].deepseek)

    def test_symlinks_do_not_bring_other_files_into_library(self):
        other = self.root / "other"
        other.write_bytes(b"render")
        run = self.make_run()
        (run / "video.mp4").unlink()
        try:
            (run / "video.mp4").symlink_to(other)
            (self.output / "output.mp4").symlink_to(other)
            (self.output / "metadata.json").symlink_to(other)
        except OSError:
            self.skipTest("Symlinks unavailable")
        self.assertFalse(library(self.output))
        self.assertEqual(read_json(self.output / "metadata.json"), {})
