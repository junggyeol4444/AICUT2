"""Subject framing, push-in zoom and portrait (Shorts) layouts rendered with real FFmpeg.

The 320x180 source is dark grey with a white 20x20 square centred at
(x=0.8, y=0.5) and a red facecam box in the top-left corner, so every layout
can be checked by where those two marks land in the output.
"""
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import numpy as np

from backend.render import RenderError, RenderPlan, build_filter_graph, render

FPS = 30


def make_source(path):
    subprocess.run(['ffmpeg', '-v', 'error', '-y', '-f', 'lavfi', '-i', f'color=c=0x303030:s=320x180:r={FPS}:d=4',
                    '-f', 'lavfi', '-i', 'sine=d=4',
                    '-vf', 'drawbox=x=246:y=80:w=20:h=20:color=white:t=fill,drawbox=x=0:y=0:w=80:h=45:color=red:t=fill',
                    '-c:v', 'libx264', '-preset', 'ultrafast', '-pix_fmt', 'yuv420p', '-c:a', 'aac', str(path)],
                   check=True)


def frames(path, width, height):
    raw = subprocess.run(['ffmpeg', '-v', 'error', '-i', str(path), '-f', 'rawvideo', '-pix_fmt', 'rgb24', '-'],
                         capture_output=True, check=True).stdout
    return np.frombuffer(raw, dtype=np.uint8).reshape(-1, height, width, 3).astype(float)


def white_center(frame):
    mask = frame.min(axis=2) > 200
    ys, xs = np.nonzero(mask)
    return (xs.mean() / frame.shape[1], ys.mean() / frame.shape[0], mask.sum()) if len(xs) else None


@unittest.skipUnless(shutil.which('ffmpeg') and shutil.which('ffprobe'), 'FFmpeg가 필요합니다.')
class FramingRenderTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.source = self.root / 'source.mp4'
        make_source(self.source)

    def run_plan(self, name, width, height, effect=None, **options):
        output = self.root / f'{name}.mp4'
        cut = {'source_start_sec': 0.5, 'source_end_sec': 2.5, **({'visual_effect': effect} if effect else {})}
        render(RenderPlan(str(self.source), str(output), (cut,), width=width, height=height, frame_rate=FPS, **options))
        return frames(output, width, height)

    def test_zoom_centres_on_the_measured_subject(self):
        focus = {'x': 0.8, 'y': 0.5}
        centred = self.run_plan('center', 320, 180, {'type': 'zoom', 'ratio': 1.5})
        subject = self.run_plan('subject', 320, 180, {'type': 'zoom', 'ratio': 1.5, 'focus': focus})
        # A centre zoom pushes the right-hand square towards the edge; a subject zoom keeps it inside.
        self.assertGreater(white_center(centred[30])[0], 0.9)
        x, y, _ = white_center(subject[30])
        self.assertAlmostEqual(y, 0.5, delta=0.05)
        self.assertLess(x, 0.9)

    def test_push_in_grows_over_the_cut(self):
        moving = self.run_plan('push', 320, 180, {'type': 'zoom', 'ratio': 1.5, 'zoom_motion': 'push_in',
                                                   'focus': {'x': 0.8, 'y': 0.5}})
        self.assertEqual(len(moving), 60)
        first, last = white_center(moving[0])[2], white_center(moving[-1])[2]
        # Area grows with the square of the zoom: about 1.5² by the end.
        self.assertAlmostEqual(last / first, 2.25, delta=0.35)
        middle = white_center(moving[30])[2]
        self.assertTrue(first < middle < last)

    def test_portrait_subject_crop_blur_fill_and_facecam_split(self):
        crop = self.run_plan('crop', 90, 160, {'type': 'none', 'focus': {'x': 0.8, 'y': 0.5}}, vertical_mode='auto')
        x, _, _ = white_center(crop[30])
        self.assertAlmostEqual(x, 0.5, delta=0.1)
        filled = self.run_plan('fill', 90, 160, vertical_mode='auto')
        # Without a subject the whole picture stays visible in the middle band,
        # and the bands above and below are a blurred copy, not black.
        self.assertIsNotNone(white_center(filled[30][55:105]))
        self.assertGreater(filled[30][:40].mean(), 20)
        split = self.run_plan('split', 90, 160, {'type': 'none', 'focus': {'x': 0.8, 'y': 0.5}},
                              vertical_mode='split_facecam',
                              facecam_region={'x': 0, 'y': 0, 'width': 0.25, 'height': 0.25})
        top, bottom = split[30][:64], split[30][64:]
        self.assertGreater(top[..., 0].mean() - top[..., 2].mean(), 120)
        self.assertIsNotNone(white_center(bottom))

    def test_split_needs_a_valid_facecam_region(self):
        cut = ({'source_start_sec': 0, 'source_end_sec': 1},)
        for region in (None, {'x': 0.9, 'y': 0, 'width': 0.5, 'height': 0.2}):
            with self.assertRaises(RenderError):
                build_filter_graph(RenderPlan('/s.mp4', '/o.mp4', cut, width=1080, height=1920,
                                              vertical_mode='split_facecam', facecam_region=region))


if __name__ == '__main__':
    unittest.main()
