"""Real FFmpeg checks for raw-frame timestamp loss, without loading RIFE."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from backend.motion_worker import analyze, restore, frame_clock_filter, source_args


FFMPEG = os.environ.get('AICUT_TEST_FFMPEG') or shutil.which('ffmpeg')


@unittest.skipUnless(FFMPEG, 'Set AICUT_TEST_FFMPEG for real timestamp checks')
class MotionClockTest(unittest.TestCase):
    def test_cfr_fractional_and_variable_inputs_keep_timeline(self):
        for source_rate, target_rate, selection in [
                ('24', 60, None), ('30000/1001', 30, None),
                ('60', 60, "select='if(lt(t,1),1,not(mod(n,3)))'")]:
            with self.subTest(source_rate=source_rate, variable=bool(selection)), tempfile.TemporaryDirectory() as temp:
                root = Path(temp)
                source = root/'source.mkv'
                command = [FFMPEG, '-v', 'error', '-y', '-f', 'lavfi', '-i',
                           f'testsrc2=size=160x90:rate={source_rate}:duration=2']
                if selection:
                    command += ['-vf', selection]
                subprocess.run(command+['-fps_mode', 'passthrough', '-c:v', 'ffv1', str(source)], check=True)
                request = {'ffmpeg': FFMPEG, 'source': str(source), 'width': 160,
                           'height': 90, 'frame_rate': target_rate}
                cut = {'source_start_sec': 0, 'source_end_sec': 2}
                # Independent ordinary renderer sampling provides the reference.
                reference = subprocess.run(source_args(request, cut)+['-an', '-vf',
                    f'setpts=PTS-STARTPTS,fps={target_rate}:start_time=0', '-pix_fmt',
                    'gray', '-f', 'rawvideo', '-'], capture_output=True, check=True).stdout
                expected = len(reference)//(160*90)
                report = analyze(request, cut)
                self.assertEqual(report['frame_count'], expected)
                self.assertGreater(expected, 110 if target_rate == 60 else 55)
                report['spans'] = [[1, 3]]
                output = root/'restored.mp4'
                # Only interpolation is bypassed: actual decoder, encoder and clock run.
                with patch('backend.motion_worker.restore_batch', return_value={}):
                    restore(request, cut, report, output, lambda *args: None)
                probe = Path(FFMPEG).with_name('ffprobe.exe' if os.name == 'nt' else 'ffprobe')
                # ffmpeg and ffprobe are not always in the same folder (e.g. /usr/local/bin vs /usr/bin).
                probe = str(probe if probe.is_file() else shutil.which('ffprobe') or probe)
                media = json.loads(subprocess.run([probe, '-v', 'error', '-count_frames',
                    '-show_streams', '-of', 'json', str(output)], capture_output=True, check=True).stdout)
                stream = media['streams'][0]
                self.assertEqual(int(stream['nb_read_frames']), expected)
                self.assertAlmostEqual(float(stream['duration']), expected/target_rate, places=4)


class InvalidClockTest(unittest.TestCase):
    def test_invalid_rate_is_rejected(self):
        for value in (0, -1, float('nan'), float('inf')):
            with self.assertRaises((ValueError, OverflowError)):
                frame_clock_filter({'frame_rate': value})
