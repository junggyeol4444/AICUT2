import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from backend.discovery import DiscoveryError, run_content_discovery


class ContentDiscoveryTest(unittest.TestCase):
    def test_event_candidates_are_validated_without_edit_episodes(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory)

            def runner(command, **_kwargs):
                Path(command[command.index('--output')+1]).write_text(json.dumps({
                    "events": [{"event_id": "event-1", "summary": "challenge",
                                "mentions": [{"start_sec": 1, "end_sec": 2, "role": "origin"}]}],
                    "candidates": [{"candidate_id": "candidate-1", "summary": "complete challenge",
                                    "event_ids": ["event-1"], "independence_score": .9,
                                    "decision": "MAKE", "decision_reason": "complete event"}],
                }), encoding="utf-8")
                return SimpleNamespace(returncode=0, stdout="", stderr="")

            result = run_content_discovery(["model"], {"timeline": []}, output, 10, runner=runner)
            self.assertEqual(result["manifest"]["candidates"][0]["decision"], "MAKE")
            self.assertEqual(result["manifest"]["episodes"], [])

    def test_discovery_cannot_bypass_planning_by_returning_episodes(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory)
            def runner(command, **_kwargs):
                Path(command[command.index('--output')+1]).write_text(json.dumps({"events": [], "candidates": [], "episodes": [{}]}))
                return SimpleNamespace(returncode=0, stdout="", stderr="")
            with self.assertRaises(DiscoveryError):
                run_content_discovery(["model"], {}, output, 10, runner=runner)

    def test_success_without_new_output_cannot_reuse_previous_result(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory)
            previous = output / 'discovery-output.json'
            previous.write_text('{"events": [], "candidates": []}', encoding='utf-8')
            original = output / 'discovery-input.json'
            original.write_text('{"old": true}', encoding='utf-8')
            with self.assertRaisesRegex(DiscoveryError, '생성되지 않았습니다'):
                run_content_discovery(['model'], {}, output, 10,
                    runner=lambda *_args, **_kwargs: SimpleNamespace(returncode=0, stderr=''))
            self.assertEqual(previous.read_text(encoding='utf-8'), '{"events": [], "candidates": []}')
            self.assertEqual(original.read_text(encoding='utf-8'), '{"old": true}')
            self.assertFalse(list(output.glob('*.pending.json')))

    def test_missing_or_invalid_collections_never_become_no_content(self):
        invalid = [{}, {'events': []}, {'candidates': []},
                   {'events': None, 'candidates': []}, {'events': [], 'candidates': {}}, []]
        with tempfile.TemporaryDirectory() as directory:
            output=Path(directory)
            previous=output/'discovery-output.json'
            previous.write_text('{"events": [], "candidates": []}',encoding='utf-8')
            for value in invalid:
                with self.subTest(value=value):
                    def runner(command,**_kwargs):
                        Path(command[command.index('--output')+1]).write_text(json.dumps(value),encoding='utf-8')
                        return SimpleNamespace(returncode=0,stderr='')
                    with self.assertRaises(DiscoveryError):
                        run_content_discovery(['model'],{},output,10,runner)
                    self.assertEqual(previous.read_text(encoding='utf-8'),'{"events": [], "candidates": []}')
                    self.assertFalse(list(output.glob('*.pending.json')))

    def test_overlapping_runs_keep_their_own_discovery_input(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory)
            def write_result(command, summary):
                Path(command[command.index('--output')+1]).write_text(json.dumps({
                    'events':[{'event_id':'event','summary':summary}],'candidates':[]}), encoding='utf-8')
                return SimpleNamespace(returncode=0, stderr='')
            def inner(command, **_kwargs):
                request=json.loads(Path(command[command.index('--input')+1]).read_text(encoding='utf-8'))
                self.assertEqual(request['request'],'second')
                return write_result(command,'second')
            def outer(command, **_kwargs):
                path=Path(command[command.index('--input')+1])
                second=run_content_discovery(['model'],{'request':'second'},output,10,inner)
                self.assertEqual(second['manifest']['events'][0]['summary'],'second')
                request=json.loads(path.read_text(encoding='utf-8'))
                return write_result(command,request['request'])
            result=run_content_discovery(['model'],{'request':'first'},output,10,outer)
            self.assertEqual(result['manifest']['events'][0]['summary'],'first')
            self.assertFalse(list(output.glob('*.pending.json')))


if __name__ == "__main__":
    unittest.main()
