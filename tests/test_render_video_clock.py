"""Verify encoded MP4 timing with real FFmpeg, without source-video rescans."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from backend.render import RenderError, RenderPlan, verify_rendered_media

FFMPEG = os.environ.get('AICUT_TEST_FFMPEG') or shutil.which('ffmpeg')
FFPROBE = str(Path(FFMPEG).with_name('ffprobe.exe' if os.name == 'nt' else 'ffprobe')) if FFMPEG else None


@unittest.skipUnless(FFMPEG and Path(FFPROBE).is_file(), 'FFmpeg/ffprobe required')
class RenderVideoClockTest(unittest.TestCase):
    def test_real_mp4_matches_plan_and_wrong_length_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            for fps in ('24', '60', '30000/1001'):
                with self.subTest(fps=fps):
                    from fractions import Fraction
                    rate = Fraction(fps)
                    frames = round(rate)
                    duration = float(frames/rate)
                    output = Path(directory)/'clock.mp4'
                    subprocess.run([FFMPEG, '-v', 'error', '-y', '-f', 'lavfi', '-i',
                                    f'testsrc2=size=64x64:rate={fps}:duration={duration}',
                                    '-f', 'lavfi', '-i', f'sine=frequency=440:sample_rate=48000:duration={duration}',
                                    '-frames:v', str(frames), '-c:v', 'libx264', '-c:a', 'aac', str(output)],
                                   capture_output=True, check=True)
                    def plan(end):
                        return RenderPlan('unused', str(output),
                            ({'source_start_sec': 0, 'source_end_sec': end},), frame_rate=float(rate))
                    with patch('backend.render.find_tool', return_value=FFPROBE):
                        checked = verify_rendered_media(plan(duration), subprocess.run)
                        self.assertEqual(checked['video_clock']['frames'], frames)
                        with self.assertRaisesRegex(RenderError, '영상 프레임'):
                            verify_rendered_media(plan(duration*2), subprocess.run)
