import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from backend.local_ai import produce
from backend.pipeline import _local_producer_model_cache_identity


class ModelCacheIdentityTest(unittest.TestCase):
    def test_pipeline_identity_changes_with_weights_or_unknown_lookup(self):
        command = ['python', 'backend/local_ai.py', 'produce', '--ollama-model', 'text',
                   '--vision-model', 'vision']
        with patch('backend.pipeline.get_local_model_digest', side_effect=['a', 'v', 'a', 'v', 'b', 'v', None, None]):
            first = _local_producer_model_cache_identity(command)
            self.assertEqual(first, _local_producer_model_cache_identity(command))
            self.assertNotEqual(first, _local_producer_model_cache_identity(command))
            self.assertNotEqual(_local_producer_model_cache_identity(command),
                                _local_producer_model_cache_identity(command))
        with patch('backend.pipeline.get_local_model_digest') as digest:
            self.assertNotEqual(_local_producer_model_cache_identity(['--ollama-model']),
                                _local_producer_model_cache_identity(['--ollama-model']))
            digest.assert_not_called()

    def test_producer_reuses_only_same_weights_and_disables_unknown_checkpoints(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, output = root / 'input.json', root / 'output.json'
            source.write_text(json.dumps({'production_mode': 'longform', 'transcript': [
                {'start_sec': 0, 'end_sec': 2, 'text': '대사'}]}), encoding='utf-8')
            args = SimpleNamespace(input=str(source), output=str(output), ollama_model='same-tag')
            story = {'summary': '사건', 'reason': '근거', 'context': '', 'independence_score': .8,
                     'ranges': [{'first': 0, 'last': 0}], 'edit_decisions': []}
            identities = iter(['a', 'a', 'b', None, None])
            with patch('backend.local_ai.get_local_model_digest', side_effect=lambda _: next(identities)), \
                 patch('backend.local_ai.discover_chunk', return_value={'stories': [story]}) as discover, \
                 patch('backend.local_ai.select_evidence', return_value=[story]) as select, \
                 patch('backend.local_ai.refine_story', side_effect=lambda _m, s, _r, **kw: dict(s)) as refine, \
                 patch('backend.local_ai.review_edited_story', return_value={
                     'decision': 'APPROVE', 'reason': '확인', 'kept_ranges': story['ranges'],
                     'removed_ranges': []}) as review, \
                 patch('backend.local_ai.build_manifest', side_effect=lambda *_: {
                     'events': [], 'candidates': [], 'episodes': []}), \
                 patch('backend.local_ai.apply_editing_style'):
                produce(args)
                first_transport = select.call_args.kwargs['transport_checkpoint']
                first_refine = refine.call_args.kwargs['checkpoint']
                first_review = review.call_args.kwargs['checkpoint']
                produce(args)
                self.assertEqual((discover.call_count, select.call_count, refine.call_count), (1, 1, 1))
                produce(args)
                self.assertEqual((discover.call_count, select.call_count, refine.call_count), (2, 2, 2))
                self.assertNotEqual(first_transport, select.call_args.kwargs['transport_checkpoint'])
                self.assertNotEqual(first_refine, refine.call_args.kwargs['checkpoint'])
                self.assertNotEqual(first_review, review.call_args.kwargs['checkpoint'])
                cached_files = {p.name: p.read_bytes() for p in root.glob('*.json') if p.name not in ('input.json', 'output.json', 'output.progress.json')}
                produce(args)
                self.assertIsNone(select.call_args.kwargs['transport_checkpoint'])
                self.assertIsNone(refine.call_args.kwargs['checkpoint'])
                self.assertIsNone(review.call_args.kwargs['checkpoint'])
                produce(args)
                self.assertEqual((discover.call_count, select.call_count, refine.call_count), (4, 4, 4))
                self.assertEqual(cached_files, {p.name: p.read_bytes() for p in root.glob('*.json') if p.name not in ('input.json', 'output.json', 'output.progress.json')})

    def test_changed_or_unknown_vision_weights_do_not_reuse_visual_dependent_results(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, output = root / 'input.json', root / 'output.json'
            source.write_text(json.dumps({'project': {'file_path': str(root / 'video.mkv')},
                'transcript': [{'start_sec': 0, 'end_sec': 2, 'text': '대사'}]}), encoding='utf-8')
            (root / 'video.mkv').touch()
            args = SimpleNamespace(input=str(source), output=str(output), ollama_model='text',
                                   vision_model='vision', ffmpeg='ffmpeg')
            story = {'summary': '사건', 'reason': '근거', 'context': '', 'independence_score': .8,
                     'ranges': [{'first': 0, 'last': 0}], 'edit_decisions': []}
            vision = ['v1']
            def identity(model):
                return 'text-v1' if model == 'text' else vision[0]
            with patch('backend.local_ai.get_local_model_digest', side_effect=identity), \
                 patch('backend.local_ai.discover_chunk', return_value={'stories': [story]}) as discover, \
                 patch('backend.local_ai.proposal_frame_evidence', return_value=[]) as evidence, \
                 patch('backend.local_ai.select_evidence', return_value=[story]) as select, \
                 patch('backend.local_ai.refine_story', side_effect=lambda _m, s, _r, **kw: dict(s)) as refine, \
                 patch('backend.local_ai.review_edited_story', return_value={
                     'decision': 'APPROVE', 'reason': '확인', 'kept_ranges': story['ranges'], 'removed_ranges': []}), \
                 patch('backend.local_ai.observe_story_frames', return_value=[]) as frames, \
                 patch('backend.local_ai.build_manifest', side_effect=lambda *_: {'events': [], 'candidates': [], 'episodes': []}), \
                 patch('backend.local_ai.apply_editing_style'):
                produce(args)
                previous_path = evidence.call_args.kwargs['cache_path']
                self.assertEqual(previous_path, frames.call_args.args[5])
                vision[0] = 'v2'
                produce(args)
                self.assertEqual(discover.call_count, 1)
                self.assertEqual((select.call_count, refine.call_count), (2, 2))
                self.assertNotEqual(previous_path, evidence.call_args.kwargs['cache_path'])
                vision[0] = None
                produce(args)
                self.assertIsNone(evidence.call_args.kwargs['cache_path'])
                self.assertIsNone(select.call_args.kwargs['transport_checkpoint'])
                self.assertIsNone(frames.call_args.args[5])
                produce(args)
                self.assertEqual((select.call_count, refine.call_count), (4, 4))


if __name__ == '__main__':
    unittest.main()
