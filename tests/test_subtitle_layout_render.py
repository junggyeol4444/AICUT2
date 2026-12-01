"""Check what libass actually draws, not only the generated ASS tags."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
import numpy as np
from backend.subtitles import default_subtitle_style, write_ass_subtitles

FFMPEG = os.environ.get('AICUT_TEST_FFMPEG') or shutil.which('ffmpeg')


@unittest.skipUnless(FFMPEG, 'Set AICUT_TEST_FFMPEG for subtitle raster checks')
class SubtitleLayoutRenderTest(unittest.TestCase):
    def test_fractional_word_boundary_does_not_flash_blank_frame(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            write_ass_subtitles([
                {'start_sec': 0, 'end_sec': .035, 'text': '앞', 'layout_text': '앞 다음'},
                {'start_sec': .035, 'end_sec': .1, 'text': '앞 다음', 'layout_text': '앞 다음'},
            ], default_subtitle_style(360), root/'layout.ass', .1, width=640, height=360)
            raw = subprocess.run([FFMPEG, '-v', 'error', '-f', 'lavfi', '-i',
                                  'color=black:size=640x360:rate=60:duration=0.1',
                                  '-vf', 'subtitles=layout.ass', '-frames:v', '6',
                                  '-pix_fmt', 'gray', '-f', 'rawvideo', '-'],
                                 cwd=root, capture_output=True, check=True).stdout
            frames = np.frombuffer(raw, np.uint8).reshape(6,360,640)
        # 33ms is before the second onset. Keep the first word, never reveal
        # the future word early or insert a blank frame at ASS's 10ms boundary.
        self.assertTrue(np.any(frames[0]))
        np.testing.assert_array_equal(frames[2], frames[0])
        self.assertGreater(np.count_nonzero(frames[3]), np.count_nonzero(frames[0]))

    def test_existing_word_stays_put_and_future_word_is_invisible(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            write_ass_subtitles([
                {'start_sec': 0, 'end_sec': 1, 'text': '앞', 'layout_text': '앞 다음'},
                {'start_sec': 1, 'end_sec': 2, 'text': '앞 다음', 'layout_text': '앞 다음'},
            ], default_subtitle_style(360), root/'layout.ass', 2, width=640, height=360)
            raw = subprocess.run([FFMPEG, '-v', 'error', '-f', 'lavfi', '-i',
                                  'color=black:size=640x360:rate=1:duration=2',
                                  '-vf', 'subtitles=layout.ass', '-frames:v', '2',
                                  '-pix_fmt', 'gray', '-f', 'rawvideo', '-'],
                                 cwd=root, capture_output=True, check=True).stdout
            first, complete = np.frombuffer(raw, np.uint8).reshape(2,360,640)
        # Black background makes every nonblack pixel a drawn glyph/outline.
        y1,x1 = np.nonzero(first)
        y2,x2 = np.nonzero(complete)
        self.assertGreater(len(x1), 0)
        self.assertEqual(int(x1.min()), int(x2.min()))
        self.assertLess(int(x1.max()), int(x2.max()))
        np.testing.assert_array_equal(first[:, :x1.max()+1], complete[:, :x1.max()+1])
        self.assertTrue(np.all(first[:, x1.max()+1:] == 0))
