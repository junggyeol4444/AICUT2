import json
import shutil
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
from PIL import Image

from backend.paired_fades import ProbeTooLarge, fade_observations, measure_fade_windows, probe_window
from backend.style_worker import analyze


class PairedFadeMeasurementTest(unittest.TestCase):
    def setUp(self):
        self.match = {'output_start_sec':0., 'output_end_sec':.44,
                      'source_start_sec':0., 'source_end_sec':.44}
        self.times = [0., .04, .16, .24, .40]
        self.texture = np.tile(np.array([[[192,100,32], [64,144,200]]], dtype=np.uint8), (36,32,1))
        self.original = [(t, self.texture) for t in self.times]

    def ramp(self, gains):
        return [(t, (self.texture * g).astype(np.uint8)) for t,g in zip(self.times, gains)]

    def test_hard_cuts_natural_darkening_and_incomplete_ramps_supply_no_duration(self):
        edited = self.ramp([0., .25, .5, .75, 1.])
        cases = [(self.ramp([0.,0.,1.,1.,1.]), self.original), (edited, edited),
                 (self.ramp([.25,.5,.75,1.,1.]), self.original),
                 (self.ramp([0.,.5,.25,.75,1.]), self.original)]
        for output, source in cases:
            with self.subTest():
                self.assertEqual(list(fade_observations(self.match, 0, .44, output, source)), [])

    def test_ambiguous_and_gapped_matches_are_not_joined(self):
        request = {'ffmpeg':'tool','source':'a','output':'b','matches':[self.match,dict(self.match)]}
        def decode(_, path, start, end):
            frames = self.original if path=='a' else self.ramp([0., .25, .5, .75, 1.])
            return [(t,value) for t,value in frames if start<=t<end]
        result, coverage = measure_fade_windows(request, [(0,.44)], decode)
        self.assertEqual(result, [])
        self.assertEqual(coverage['examined_windows'], 0)
        request['matches'] = [{**self.match,'word_alignment':[
            {**self.match,'output_end_sec':.12,'source_end_sec':.12},
            {**self.match,'output_start_sec':.24,'source_start_sec':.24}]}]
        result, coverage = measure_fade_windows(request, [(0,.44)], decode)
        self.assertEqual(result, [])
        self.assertEqual(coverage['examined_windows'], 2)

    def test_unavailable_or_oversized_window_keeps_other_observations(self):
        request = {'ffmpeg':'tool','source':'a','output':'b','matches':[self.match]}
        for failure, key in [(ProbeTooLarge(), 'oversized_windows'), (OSError(), 'unreadable_windows')]:
            with self.subTest(key=key):
                def unavailable(*_):
                    raise failure
                result, coverage = measure_fade_windows(request, [(0,.44)], unavailable)
                self.assertEqual(result, [])
                self.assertEqual(coverage[key], 1)
                self.assertEqual(coverage['examined_windows'], 0)
        start, end = probe_window(150., 120., 800., 60.)
        self.assertLess((end-start)*60, 192)

    @unittest.skipUnless(shutil.which('ffmpeg'), 'FFmpeg required for timestamped image decoding')
    def test_actual_variable_rate_frame_pair_reaches_style_review_from_black_sample(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            # ffconcat supplies actual variable display times to the ordinary
            # decoder. The fixture contains only stills, with no video encoding.
            def sequence(name, frames):
                parts=['ffconcat version 1.0']
                for i, ((time, data), end) in enumerate(zip(frames, [*self.times[1:], .44])):
                    file=f'{name}{i}.png'
                    Image.fromarray(data).save(root/file)
                    parts.extend([f"file '{file}'", f'duration {end-time:.3f}'])
                path=root/(name+'.ffconcat')
                path.write_text('\n'.join(parts)+'\n', encoding='utf8')
                return str(path)
            request = {'source':sequence('source', self.original),
                       'output':sequence('edited', self.ramp([0.,.5,1.,.25,0.])),
                       'ffmpeg':shutil.which('ffmpeg'), 'matches':[self.match],
                       'duration_sec':.44,'interval_sec':1.,'output_frame_rate':25.,
                       'has_audio':False,'vision_model':'test'}
            request_file, output_file = root/'request.json', root/'result.json'
            request_file.write_text(json.dumps(request), encoding='utf8')
            with patch('backend.style_worker.observe', return_value=[]), \
                 patch('backend.style_worker.infer_production_principles', return_value=[]):
                analyze(SimpleNamespace(request=request_file, output=output_file))
            report = json.loads(output_file.read_text(encoding='utf8'))
            measured = [item for item in report['observations'] if item.get('basis')=='paired_fade_samples']
            self.assertEqual([item['parameters']['transition_type'] for item in measured], ['fade_in','fade_out'])
            self.assertEqual([item['sample_times_sec'] for item in measured],
                             [[0.,.04,.16],[.16,.24,.40]])
            self.assertEqual(report['coverage']['paired_fades']['examined_windows'], 1)
            self.assertTrue(all(item['reviewed'] is False for item in measured))
            self.assertAlmostEqual(measured[1]['parameters']['duration_sec'], .24)
