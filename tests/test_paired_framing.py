"""Zoom/crop and speech playback rate measured back from reference pairs."""
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from backend.local_ai import learned_render_defaults, learning_effect_catalog, learning_effect_kinds
from backend.paired_framing import measure_speech_rate, measure_zoom, word_rate
from backend.render import RenderPlan, render
from backend.speech_correspondence import Span


def words(rate, count=8, start_out=1.0, start_src=10.0, jump_after=None):
    result, out, src = [], start_out, start_src
    for index in range(count):
        result.append({'output_start_sec': out, 'output_end_sec': out + 0.3,
                       'source_start_sec': src, 'source_end_sec': src + 0.3 * rate})
        out += 0.4
        src += 0.4 * rate + (2.0 if jump_after == index else 0)
    return {'output_start_sec': result[0]['output_start_sec'], 'output_end_sec': result[-1]['output_end_sec'],
            'source_start_sec': result[0]['source_start_sec'], 'source_end_sec': result[-1]['source_end_sec'],
            'word_alignment': result}


class SpeechRateTest(unittest.TestCase):
    def test_slowed_sentences_are_measured_and_normal_or_jump_cut_ones_are_not(self):
        found = measure_speech_rate({'matches': [words(0.5), words(1.0), words(1.0, jump_after=3)]})
        self.assertEqual([item['parameters']['playback_rate'] for item in found], [0.5])
        self.assertEqual(found[0]['basis'], 'paired_speech_rate')
        self.assertIsNone(word_rate([Span(0, 1, 0, 1), Span(1, 2, 1, 2)]))


@unittest.skipUnless(shutil.which('ffmpeg'), 'FFmpeg가 필요합니다.')
class ZoomMeasureTest(unittest.TestCase):
    def test_measures_zoom_ratio_and_crop_centre_from_real_renders(self):
        with tempfile.TemporaryDirectory() as root:
            root = Path(root)
            source = root / 'source.mp4'
            subprocess.run(['ffmpeg', '-v', 'error', '-y', '-f', 'lavfi', '-i', 'testsrc2=s=640x360:r=30:d=6',
                            '-f', 'lavfi', '-i', 'sine=d=6', '-shortest', '-c:v', 'libx264', '-preset', 'ultrafast',
                            '-pix_fmt', 'yuv420p', '-c:a', 'aac', str(source)], check=True)
            match = {'output_start_sec': 0.5, 'output_end_sec': 2.5, 'source_start_sec': 1.5, 'source_end_sec': 3.5}
            results = {}
            for name, effect in (('plain', None), ('zoom', {'type': 'zoom', 'ratio': 1.5, 'focus': {'x': .25, 'y': .7}})):
                output = root / f'{name}.mp4'
                cut = {'source_start_sec': 1.0, 'source_end_sec': 4.0, **({'visual_effect': effect} if effect else {})}
                render(RenderPlan(str(source), str(output), (cut,), width=640, height=360, frame_rate=30))
                results[name], _ = measure_zoom({'ffmpeg': shutil.which('ffmpeg'), 'output': str(output),
                                                 'source': str(source), 'matches': [match]})
            self.assertEqual(results['plain'], [])
            measured = results['zoom'][0]['parameters']
            self.assertEqual(measured['zoom_ratio'], 1.5)
            # The 1.5x window around (0.25, 0.7) is clamped to the picture: centre (1/3, 2/3).
            self.assertAlmostEqual(measured['center_x'], 1 / 3, delta=0.02)
            self.assertAlmostEqual(measured['center_y'], 2 / 3, delta=0.02)


class LearnedDefaultsTest(unittest.TestCase):
    def test_only_reviewed_measurements_fill_empty_settings(self):
        def observation(basis, kind, reviewed, **parameters):
            return {'kind': kind, 'basis': basis, 'reviewed': reviewed, 'parameters': parameters}
        examples = [{'pair_id': 'p1', 'human_reviewed': True, 'style_observations': [
            observation('paired_crop_samples', 'framing', True, zoom_ratio=1.3),
            observation('paired_crop_samples', 'framing', True, zoom_ratio=1.2),
            observation('paired_crop_samples', 'framing', False, zoom_ratio=1.5),
            observation('paired_speech_rate', 'pacing', True, playback_rate=0.5)]},
            {'pair_id': 'p2', 'enabled': False, 'style_observations': [
                observation('paired_speech_rate', 'pacing', True, playback_rate=0.8)]}]
        catalog = learning_effect_catalog(examples)
        self.assertEqual(learned_render_defaults(catalog), {'zoom_ratio': 1.25, 'playback_rate': 0.5})
        kinds = {learning_effect_kinds(reference) for reference in catalog.values()}
        self.assertEqual(kinds, {('zoom_cuts',), ('slow_motion_cuts',)})


if __name__ == '__main__':
    unittest.main()
