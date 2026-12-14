import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from backend.local_ai import (dialogue_activity_context, dialogue_activity_samples, discover_chunk, produce,
                              refine_story, select_evidence)


def lead(peak, kind='scene_change', **extra):
    return {'start_sec': peak - .25, 'end_sec': peak + .25, 'peak_sec': peak, 'kind': kind, 'z': 6.0,
            'value': 20.0, 'baseline': 2.0, 'unit': 'mean_abs_grey_difference', **extra}


class DialogueActivityContextTest(unittest.TestCase):
    def test_window_takes_only_nearby_leads_with_measured_fields(self):
        leads = [lead(30), lead(9.5, screen="to_black"), lead(17.5), lead(4.5), lead(14.5, limitation='x', basis='y'),
                 {'peak_sec': float('nan')}, {'peak_sec': '12'}, 'lead']
        chosen = dialogue_activity_context(leads, 10, 12)
        self.assertEqual([item['peak_sec'] for item in chosen], [9.5, 14.5])
        self.assertEqual(chosen[0]['screen'], 'to_black')
        self.assertNotIn('limitation', chosen[1])
        self.assertNotIn('basis', chosen[1])
        self.assertEqual(dialogue_activity_context(None, 10, 12), [])

    def test_discovery_request_carries_leads_only_when_given(self):
        captured = []

        def chat(_model, instruction, payload, **_):
            captured.append((instruction, payload))
            return {'stories': []}
        with patch('backend.local_ai.chat', side_effect=chat):
            discover_chunk('m', 'events', [{'id': 0, 'text': '왜 꺼졌어', 'start': 10, 'end': 11}], [], 0,
                           activity_context=[lead(9.8)])
            discover_chunk('m', 'events', [{'id': 0, 'text': '왜 꺼졌어', 'start': 10, 'end': 11}], [], 0)
        (with_leads, payload), (without, plain) = captured
        self.assertEqual(payload['measured_activity_leads'][0]['peak_sec'], 9.8)
        self.assertIn('measured_activity_leads', with_leads)
        self.assertIn('never what happened', with_leads)
        self.assertNotIn('measured_activity_leads', plain)
        self.assertNotIn('measured_activity_leads', without)


class ProducerDialogueActivityTest(unittest.TestCase):
    rows = [{'start_sec': 0, 'end_sec': 2, 'text': '가' * 7000},
            {'start_sec': 100, 'end_sec': 102, 'text': '나' * 7000}]

    def run_producer(self, directory, leads, calls, identity=None):
        root = Path(directory)
        source, output = root / 'input.json', root / 'output.json'
        source.write_text(json.dumps({'production_mode': 'longform', 'transcript': self.rows,
                                      **({'activity_leads': leads} if leads is not None else {})}),
                          encoding='utf-8')
        args = SimpleNamespace(input=str(source), output=str(output), ollama_model='text')

        def discover(_model, _instruction, chunk, _examples, _keep, **kwargs):
            calls.append((chunk[0]['id'], [item['peak_sec'] for item in kwargs.get('activity_context', [])]))
            return {'stories': [{'summary': '사건', 'reason': '근거', 'context': '', 'independence_score': .5,
                                 'ranges': [{'first': chunk[0]['id'], 'last': chunk[0]['id']}]}]}
        with patch('backend.local_ai.get_local_model_digest', return_value=identity), \
             patch('backend.local_ai.discover_chunk', side_effect=discover), \
             patch('backend.local_ai.select_evidence', return_value=[]), \
             patch('backend.local_ai.build_manifest', side_effect=lambda *_: {
                 'events': [], 'candidates': [], 'episodes': []}), \
             patch('backend.local_ai.apply_editing_style'):
            produce(args)

    def test_each_window_gets_only_its_own_leads(self):
        calls = []
        with tempfile.TemporaryDirectory() as directory:
            self.run_producer(directory, [lead(50), lead(104, kind='loudness'), lead(1)], calls)
        self.assertEqual(calls, [(0, [1]), (1, [104])])

    def test_no_leads_means_no_activity_context(self):
        calls = []
        with tempfile.TemporaryDirectory() as directory:
            self.run_producer(directory, None, calls)
        self.assertEqual(calls, [(0, []), (1, [])])

    def test_changed_leads_reanalyse_only_their_window(self):
        calls = []
        with tempfile.TemporaryDirectory() as directory:
            self.run_producer(directory, [lead(104)], calls, identity='weights')
            self.run_producer(directory, [lead(104)], calls, identity='weights')
            self.run_producer(directory, [lead(104), lead(1)], calls, identity='weights')
            self.run_producer(directory, [lead(1)], calls, identity='weights')
        self.assertEqual(calls, [(0, []), (1, [104]), (0, [1]), (1, [])])

    def test_checkpoint_from_before_leads_keeps_windows_without_leads(self):
        calls = []
        with tempfile.TemporaryDirectory() as directory:
            self.run_producer(directory, None, calls, identity='weights')
            checkpoint = Path(directory) / 'output.proposals.json'
            saved = json.loads(checkpoint.read_text(encoding='utf-8'))
            saved.pop('activity_fingerprints')
            checkpoint.write_text(json.dumps(saved), encoding='utf-8')
            self.run_producer(directory, [lead(104)], calls, identity='weights')
        self.assertEqual(calls, [(0, []), (1, []), (1, [104])])


class LaterPlanningActivityTest(unittest.TestCase):
    rows = [{'start_sec': 10, 'end_sec': 12, 'text': '어 화면 왜 이래'},
            {'start_sec': 40, 'end_sec': 41, 'text': '다시 됐다'},
            {'start_sec': 90, 'end_sec': 92, 'text': '끝'}]
    def setUp(self):
        self.story = {'summary': '화면 문제', 'context': '맥락', 'reason': '근거', 'independence_score': .5,
                      'ranges': [{'first': 0, 'last': 1, 'reason': '대사'}]}

    def test_samples_follow_each_utterance_not_the_whole_span(self):
        leads = [lead(6), lead(4), lead(25), lead(45.5), lead(46.5), lead(91)]
        self.assertEqual([item['peak_sec'] for item in dialogue_activity_samples(leads, self.rows, [0, 1])],
                         [6, 45.5])
        self.assertEqual(dialogue_activity_samples(leads, self.rows, []), [])

    def test_line_editing_sees_only_leads_near_its_lines(self):
        captured = []

        def chat(_model, instruction, payload, **_):
            captured.append((instruction, payload))
            return {'decisions': [{'first': 0, 'last': 1, 'action': 'KEEP', 'reason': '반응'}]}
        with patch('backend.local_ai.chat', side_effect=chat):
            refine_story('m', {**self.story, 'dialogue_activity_context': [lead(9), lead(91)]}, self.rows)
            refine_story('m', self.story, self.rows)
        (with_leads, payload), (without, plain) = captured
        self.assertEqual([item['peak_sec'] for item in payload['measured_activity_leads']], [9])
        self.assertIn('measured_activity_leads', with_leads)
        self.assertNotIn('measured_activity_leads', plain)
        self.assertNotIn('measured_activity_leads', without)

    def test_batches_get_their_own_leads_and_a_far_change_keeps_other_batches(self):
        rows = [{'start_sec': 1, 'end_sec': 2, 'text': '가' * 3100}, {'start_sec': 50, 'end_sec': 51, 'text': '나' * 3100}]
        story = {**self.story, 'composition_mode': 'longform', 'ranges': [{'first': 0, 'last': 1}]}
        calls = []

        def chat(_model, _instruction, payload, **_):
            identity = payload['transcript'][0]['id']
            calls.append((identity, [item['peak_sec'] for item in payload.get('measured_activity_leads', [])]))
            return {'decisions': [{'first': identity, 'last': identity, 'action': 'KEEP', 'reason': '대사'}]}
        with tempfile.TemporaryDirectory() as directory, patch('backend.local_ai.chat', side_effect=chat):
            checkpoint = Path(directory) / 'batches.json'
            refine_story('m', {**story, 'dialogue_activity_context': [lead(3), lead(52)]}, rows, checkpoint=checkpoint)
            refine_story('m', {**story, 'dialogue_activity_context': [lead(3), lead(53)]}, rows, checkpoint=checkpoint)
        self.assertEqual(calls, [(0, [3]), (1, [52]), (1, [53])])

    def test_topic_planning_sees_leads_on_their_proposal(self):
        captured = []

        def chat(_model, instruction, payload, **_):
            captured.append((instruction, payload))
            return {'stories': [{**self.story, 'evidence_ids': ['e0']}]}
        with patch('backend.local_ai.chat', side_effect=chat):
            select_evidence('m', [{**self.story, 'measured_activity_leads': [lead(9)]}], [])
            select_evidence('m', [self.story], [])
        (with_leads, payload), (without, plain) = captured
        self.assertEqual(payload['proposals'][0]['measured_activity_leads'][0]['peak_sec'], 9)
        self.assertIn('measured_activity_leads', with_leads)
        self.assertNotIn('measured_activity_leads', plain['proposals'][0])
        self.assertNotIn('measured_activity_leads', without)

    def test_producer_hands_leads_to_topic_planning_and_line_editing(self):
        with tempfile.TemporaryDirectory() as directory:
            source, output = Path(directory) / 'input.json', Path(directory) / 'output.json'
            source.write_text(json.dumps({'project': {}, 'transcript': self.rows,
                                          'activity_leads': [lead(9), lead(60), lead(42)]}), encoding='utf-8')
            args = SimpleNamespace(input=str(source), output=str(output), ollama_model='m', vision_model=None)
            selected, refined = [], []

            def select(_model, proposed, _examples, **_):
                selected.extend(proposed)
                return [self.story]

            def refine(_model, story, _rows, **_):
                refined.append(story)
                return {**story, 'edit_decisions': []}
            with patch('backend.local_ai.get_local_model_digest', return_value=None), \
                 patch('backend.local_ai.discover_chunk', side_effect=lambda *_a, **_k: {'stories': [dict(self.story)]}), \
                 patch('backend.local_ai.select_evidence', side_effect=select), \
                 patch('backend.local_ai.refine_story', side_effect=refine), \
                 patch('backend.local_ai.review_edited_story', return_value={
                     'decision': 'APPROVE', 'kept_ranges': self.story['ranges'], 'removed_ranges': []}):
                produce(args)
        self.assertEqual([item['peak_sec'] for item in selected[0]['measured_activity_leads']], [9, 42])
        self.assertEqual([item['peak_sec'] for item in refined[0]['dialogue_activity_context']], [9, 42])


if __name__ == '__main__':
    unittest.main()
