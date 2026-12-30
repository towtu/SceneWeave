import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from preview_frames import extract_preview_frames


class PreviewFrameTests(unittest.TestCase):
    def test_samples_one_local_video_in_one_bounded_process(self):
        jpeg = b'\xff\xd8test\xff\xd9'
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'video.mp4'
            path.touch()
            with patch('preview_frames.subprocess.run', return_value=subprocess.CompletedProcess([], 0, jpeg * 5)) as run:
                frames = extract_preview_frames(path, 50)
        self.assertEqual([t for t, _ in frames], [5, 15, 25, 35, 45])
        self.assertEqual([frame for _, frame in frames], [jpeg] * 5)
        self.assertEqual(run.call_count, 1)
        self.assertEqual(run.call_args.kwargs['timeout'], 30)
        self.assertIn('file,pipe', run.call_args.args[0])

    def test_bad_input_and_decoder_failures_return_empty(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'video.mp4'
            path.touch()
            for duration in (float('nan'), float('inf'), 0, 181, None):
                self.assertEqual(extract_preview_frames(path, duration), [])
            with patch('preview_frames.subprocess.run', side_effect=subprocess.TimeoutExpired('ffmpeg', 30)):
                self.assertEqual(extract_preview_frames(path, 45), [])
            with patch('preview_frames.subprocess.run', return_value=subprocess.CompletedProcess([], 0, b'bad')):
                self.assertEqual(extract_preview_frames(path, 45), [])
        self.assertEqual(extract_preview_frames(path, 45), [])


if __name__ == '__main__':
    unittest.main()
