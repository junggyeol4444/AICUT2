"""Packet timestamps, not just decoded samples, must survive normalization."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from backend.render import LoudnessMeasurement, RenderPlan, render


class ActualAudioClockTest(unittest.TestCase):
    def test_normalized_aac_has_regular_packet_timing(self):
        ffmpeg = os.environ.get('AICUT_TEST_FFMPEG') or shutil.which('ffmpeg')
        if not ffmpeg:
            self.skipTest('Set AICUT_TEST_FFMPEG to run the real media regression')
        probe = Path(ffmpeg).with_name('ffprobe.exe' if os.name == 'nt' else 'ffprobe')
        # ffmpeg and ffprobe are not always in the same folder (e.g. /usr/local/bin vs /usr/bin).
        probe = str(probe if probe.is_file() else shutil.which('ffprobe') or probe)
        with tempfile.TemporaryDirectory() as folder:
            source, output = Path(folder)/'source.mkv', Path(folder)/'output.mp4'
            subprocess.run([ffmpeg, '-v', 'error', '-f', 'lavfi', '-i', 'color=s=320x180:r=30:d=7',
                            '-f', 'lavfi', '-i', 'sine=frequency=440:sample_rate=48000:duration=7',
                            '-af', "volume=if(lt(t\\,3)\\,0.01\\,1):eval=frame",
                            '-c:v', 'libx264', '-preset', 'ultrafast', '-c:a', 'aac', str(source)],
                           check=True, capture_output=True)
            plan = RenderPlan(str(source), str(output),
                              ({'source_start_sec': .56, 'source_end_sec': 6.56},),
                              width=320, height=180, frame_rate=30)
            # Exercise loudnorm's dynamic branch: a range above target and a
            # true peak near the ceiling prevent linear normalization. These
            # measured values are from the recording that exposed this bug;
            # a steady synthetic tone alone only exercises the linear branch.
            measurement = LoudnessMeasurement(-17.13, -.34, 12.9, -29.65, -.11)
            with patch('backend.render.find_tool', side_effect=lambda name: ffmpeg if name == 'ffmpeg' else probe), \
                 patch('backend.render.parse_loudness_measurement', return_value=measurement):
                render(plan)
            data = json.loads(subprocess.run([probe, '-v', 'error', '-select_streams', 'a:0',
                '-show_packets', '-show_entries', 'packet=pts,duration:stream=sample_rate',
                '-of', 'json', str(output)], capture_output=True, check=True).stdout)
            self.assertEqual(data['streams'][0]['sample_rate'], '48000')
            packets = data['packets']
            self.assertGreater(len(packets), 1)
            # AAC-LC packets contain 1024 samples; only the final packet may be shorter.
            for current, following in zip(packets, packets[1:]):
                self.assertEqual(following['pts']-current['pts'], 1024)
                self.assertEqual(current['duration'], 1024)
