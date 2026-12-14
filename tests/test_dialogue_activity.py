import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from backend.local_ai import dialogue_activity_context, discover_chunk, produce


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


if __name__ == '__main__':
    unittest.main()
