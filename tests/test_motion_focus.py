"""Focus from where the picture moves, for cuts with no detected person (B1)."""
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from backend.motion_focus import (HEIGHT, WIDTH, choose_motion_focus, measure_motion_focus, motion_focus_request,
                                  movement)
from backend.render import RenderPlan, build_filter_graph


def clip(path, video_filter, source='color=c=0x305070:s=640x360:r=30:d=4'):
    subprocess.run(['ffmpeg', '-v', 'error', '-y', '-f', 'lavfi', '-i', source, '-vf', video_filter,
                    '-c:v', 'libx264', '-preset', 'ultrafast', '-pix_fmt', 'yuv420p', str(path)], check=True)


class MotionRulesTests(unittest.TestCase):
    def test_concentrated_spread_and_still_movement(self):
        still = bytes([80]) * (WIDTH * HEIGHT)
        moved = bytearray(still)
        for y in range(10, 20):
            for x in range(50, 58):
                moved[y * WIDTH + x] = 200
        point, concentration = choose_motion_focus(*movement([still, bytes(moved), still]))
        self.assertGreater(concentration, 2.5)
        self.assertAlmostEqual(point['x'], 54 / WIDTH, delta=0.03)
        self.assertAlmostEqual(point['y'], 15 / HEIGHT, delta=0.05)
        self.assertEqual(point['basis'], 'motion_activity')
        everywhere = bytes([200]) * (WIDTH * HEIGHT)
        self.assertIsNone(choose_motion_focus(*movement([still, everywhere, still]))[0])
        self.assertIsNone(choose_motion_focus(*movement([still, still, still]))[0])
        # Movement inside the user's facecam region is ignored.
        facecam = {'x': 0.75, 'y': 0.2, 'width': 0.25, 'height': 0.4}
        self.assertIsNone(choose_motion_focus(*movement([still, bytes(moved), still], facecam))[0])

    def test_request_covers_zoomed_cuts_and_cropped_portrait_cuts_without_focus(self):
        timeline = [{'source_start_sec': 0, 'source_end_sec': 2, 'visual_effect': {'type': 'zoom', 'ratio': 1.2}},
                    {'source_start_sec': 2, 'source_end_sec': 4},
                    {'source_start_sec': 4, 'source_end_sec': 6, 'visual_effect': {'type': 'zoom', 'ratio': 1.2,
                                                                                   'focus': {'x': .3, 'y': .3}}},
                    {'source_start_sec': 6, 'source_end_sec': 8, 'pacing_mode': 'CUT',
                     'visual_effect': {'type': 'zoom', 'ratio': 1.2}}]
        self.assertEqual([item['index'] for item in motion_focus_request(timeline)], [0])
        self.assertEqual([item['index'] for item in motion_focus_request(timeline, portrait_crop=True)], [0, 1])

    def test_auto_portrait_mode_crops_only_around_a_person(self):
        def graph(focus):
            cut = {'source_start_sec': 0, 'source_end_sec': 2, 'visual_effect': {'type': 'none', 'focus': focus}}
            return build_filter_graph(RenderPlan('/s.mp4', '/o.mp4', (cut,), width=1080, height=1920, frame_rate=30,
                                                 vertical_mode='auto'))[0]
        self.assertNotIn('gblur', graph({'x': 0.8, 'y': 0.5, 'basis': 'person_detection'}))
        self.assertIn('gblur', graph({'x': 0.8, 'y': 0.5, 'basis': 'motion_activity'}))


@unittest.skipUnless(shutil.which('ffmpeg'), 'FFmpeg is missing')
class RealClipTests(unittest.TestCase):
    def test_moving_object_pan_and_still_picture(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            # A small moving pattern on the right of a still picture (a game character, a car).
            clip(root / 'object.mp4', 'null', 'color=c=0x305070:s=640x360:r=30:d=4[bg];'
                 'testsrc2=s=90x90:r=30:d=4[fg];[bg][fg]overlay=x=470:y=\'40+mod(t*60,200)\'')
            # The whole picture slides sideways (a camera pan / first-person turn).
            clip(root / 'pan.mp4', "crop=640:360:x='t*120':y=0", 'testsrc2=s=1280x360:r=30:d=4')
            clip(root / 'still.mp4', 'drawbox=x=100:y=100:w=80:h=80:color=white:t=fill')
            cuts = [{'index': 0, 'start_sec': 0.2, 'end_sec': 3.8}]
            results = {name: measure_motion_focus('ffmpeg', root / f'{name}.mp4', cuts)
                       for name in ('object', 'pan', 'still')}
        point = results['object']['focus']['0']
        self.assertAlmostEqual(point['x'], (470 + 45) / 640, delta=0.06)
        self.assertEqual(results['pan']['focus'], {})
        self.assertLess(results['pan']['cuts'][0]['concentration'], 1.6)
        self.assertEqual(results['still']['focus'], {})
        self.assertGreater(results['object']['cuts'][0]['sampled_frames'], 10)


if __name__ == '__main__':
    unittest.main()
