import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from backend.alignment_benchmark import (AlignmentBenchmarkError, alignment_request, best_alignment,
                                         boundary_errors, validate_reference)
from backend.environment import SettingsStore
from backend.model_selection import ModelSelection

REFERENCE = {'words': [{'text': '안녕하세요', 'start_sec': 0.4, 'end_sec': 1.0},
                       {'text': '여러분', 'start_sec': 1.1, 'end_sec': 1.5}]}


class BoundaryErrorTest(unittest.TestCase):
    def test_reference_must_be_ordered_human_marks(self):
        self.assertEqual(validate_reference(REFERENCE)['start_sec'], .4)
        for bad in [{'words': []}, {'words': [{'text': '두 단어', 'start_sec': 0, 'end_sec': 1}]},
                    {'words': [{'text': 'a', 'start_sec': 1, 'end_sec': 1}]},
                    {'words': [{'text': 'a', 'start_sec': 0, 'end_sec': 1}, {'text': 'b', 'start_sec': .5, 'end_sec': 2}]},
                    {**REFERENCE, 'start_sec': .5}]:
            with self.subTest(bad=bad), self.assertRaises(AlignmentBenchmarkError):
                validate_reference(bad)

    def test_errors_are_measured_per_word_and_fallback_is_not_scored(self):
        reference = validate_reference(REFERENCE)
        aligned = {'timing_basis': 'offline_ctc_alignment', 'words': [
            {'word': '안녕하세요', 'start_sec': .45, 'end_sec': .98}, {'word': '여러분,', 'start_sec': 1.2, 'end_sec': 1.5}]}
        result = boundary_errors(reference, aligned)
        self.assertEqual((result['compared_word_count'], result['unaligned_word_count']), (2, 0))
        self.assertAlmostEqual(result['mean_start_error_ms'], 75)
        self.assertAlmostEqual(result['mean_boundary_error_ms'], 42.5)
        self.assertAlmostEqual(result['max_boundary_error_ms'], 100)
        partial = boundary_errors(reference, {'timing_basis': 'partial_ctc_alignment', 'words': [
            {'word': '안녕하세요', 'start_sec': .4, 'end_sec': 1, 'timing_basis': 'ctc_onset_alignment'},
            {'word': '여러분', 'start_sec': 1.1, 'end_sec': 1.5}]})
        self.assertEqual((partial['compared_word_count'], partial['unaligned_word_count']), (1, 1))
        self.assertEqual(boundary_errors(reference, {'start_sec': 0})['compared_word_count'], 0)
        mismatch = boundary_errors(reference, {'timing_basis': 'offline_ctc_alignment', 'words': [
            {'word': '다른말', 'start_sec': .4, 'end_sec': 1}, {'word': '여러분', 'start_sec': 1.1, 'end_sec': 1.5}]})
        self.assertIn('error', mismatch)

    def test_only_complete_alignments_compete_and_lowest_error_wins(self):
        rows = [{'model': 'fast-partial', 'role': 'alignment', 'compared_word_count': 1, 'word_count': 2,
                 'mean_boundary_error_ms': 1, 'seconds': 1},
                {'model': 'accurate', 'role': 'alignment', 'compared_word_count': 2, 'word_count': 2,
                 'mean_boundary_error_ms': 30, 'seconds': 9},
                {'model': 'loose', 'role': 'alignment', 'compared_word_count': 2, 'word_count': 2,
                 'mean_boundary_error_ms': 80, 'seconds': 1},
                {'model': 'broken', 'role': 'alignment', 'error': 'x'}]
        self.assertEqual(best_alignment(rows)['model'], 'accurate')
        self.assertIsNone(best_alignment(rows[:1]))

    def test_request_matches_the_subtitle_alignment_contract(self):
        request = alignment_request(validate_reference(REFERENCE), '/models/a', '/clip.wav', 'ffmpeg', 'cpu', 1)
        self.assertEqual(request['segments'][0]['text'], '안녕하세요 여러분')
        self.assertEqual(request['segments'][0]['track_index'], 1)
        self.assertEqual(request['contexts'], [request['segments']])


class AlignmentComparisonTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = SettingsStore(Path(self.temp.name) / 'settings.json')
        self.store.save({'ollama_model': 'manual', 'vision_model': 'manual-vision',
                         'subtitle_alignment_model': '/models/old'})
        self.manager = ModelSelection(self.store)
        self.addCleanup(self.manager.shutdown)
        self.audio = Path(self.temp.name) / 'clip.wav'
        self.audio.write_bytes(b'RIFF')

    def test_word_boundaries_select_and_apply_the_most_accurate_alignment_model(self):
        models = {'models': [{'id': '/models/old', 'roles': ['alignment']}, {'id': '/models/new', 'roles': ['alignment']}]}
        samples = []
        def worker(role, model, *args, **kwargs):
            sample = json.loads(Path(args[args.index('--sample') + 1]).read_text(encoding='utf-8'))
            samples.append(sample)
            error = {'/models/old': 90, '/models/new': 25}[model]
            return {'compared_word_count': 2, 'word_count': 2, 'mean_boundary_error_ms': error, 'seconds': 2}
        with patch.object(self.manager, 'inventory', return_value=models), \
                patch.object(self.manager, 'worker', side_effect=worker), \
                patch('backend.model_selection.shutil.which', return_value='/usr/bin/ffmpeg'):
            self.manager.start('compare', {'alignment_audio': str(self.audio), 'alignment_reference': REFERENCE})
            self.manager.thread.join()
        self.assertEqual(self.manager.status()['status'], 'COMPLETE')
        self.assertEqual(self.store.load()['subtitle_alignment_model'], '/models/new')
        self.assertEqual(samples[0]['alignment_reference']['words'][1]['text'], '여러분')
        self.assertEqual(samples[0]['ffmpeg'], '/usr/bin/ffmpeg')
        self.assertFalse((self.manager.root / 'alignment-sample.json').exists())

    def test_without_reference_alignment_models_are_left_unchanged(self):
        models = {'models': [{'id': '/models/new', 'roles': ['alignment']}]}
        with patch.object(self.manager, 'inventory', return_value=models), \
                patch.object(self.manager, 'worker', side_effect=AssertionError):
            self.manager._run('compare', {})
        self.assertEqual(self.store.load()['subtitle_alignment_model'], '/models/old')
        with self.assertRaises(ValueError):
            self.manager.start('compare', {'alignment_audio': str(self.audio), 'alignment_reference': {'words': []}})

    def test_worker_aligns_and_scores_through_the_real_pipeline_entry(self):
        from backend import model_worker
        sample = Path(self.temp.name) / 'sample.json'
        sample.write_text(json.dumps({'audio': str(self.audio), 'ffmpeg': 'ffmpeg',
                                      'alignment_reference': REFERENCE}), encoding='utf-8')
        aligned = {'segments': [{'timing_basis': 'offline_ctc_alignment', 'words': [
            {'word': '안녕하세요', 'start_sec': .4, 'end_sec': 1.0}, {'word': '여러분', 'start_sec': 1.1, 'end_sec': 1.6}]}],
            'device': 'cpu'}
        printed = []
        fake = SimpleNamespace(run_alignment=lambda request, checkpoint: aligned)
        import backend.alignment_benchmark as benchmark
        with patch.dict(sys.modules, {'alignment_worker': fake, 'alignment_benchmark': benchmark}), \
                patch.object(sys, 'argv', ['worker', 'alignment', '/models/new', '--sample', str(sample)]), \
                patch('builtins.print', side_effect=lambda value, **kwargs: printed.append(value)):
            model_worker.main()
        result = json.loads(printed[-1])
        self.assertEqual(result['compared_word_count'], 2)
        self.assertAlmostEqual(result['max_boundary_error_ms'], 100)


if __name__ == '__main__':
    unittest.main()
