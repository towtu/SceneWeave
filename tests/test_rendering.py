import tempfile
import unittest
from pathlib import Path

from PIL import Image, ImageDraw

from rendering import create_overlay, wrap_text
from storyboard import load_storyboard


class RenderingTests(unittest.TestCase):
    def test_overlay_is_hd_rgba_and_fits_long_title_and_caption(self):
        board = load_storyboard(Path("examples/solar-panels.json"))
        board.title = "Understanding photovoltaic electricity: a clear explanation for everyone"
        board.scenes[0].caption = "Photovoltaic cells transform incoming sunlight into electrical energy for your home"
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "overlay.png"
            create_overlay(board.title, board.scenes[0], 1, 4, path)
            with Image.open(path) as image:
                self.assertEqual(image.size, (1280, 720))
                self.assertEqual(image.mode, "RGBA")

    def test_wrap_text_splits_long_words_to_stay_inside_caption_bounds(self):
        from rendering import get_font
        font = get_font(40)
        draw = ImageDraw.Draw(Image.new("RGB", (1280, 720)))
        lines = wrap_text(draw, "A " + "x" * 100, font, 600)
        self.assertTrue(all(draw.textlength(line, font=font) <= 600 for line in lines))


if __name__ == "__main__":
    unittest.main()
