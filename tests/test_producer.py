import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from backend.producer import ProducerError, run_producer, validate_analysis_manifest


FIXTURE = Path(__file__).parent / "fixtures" / "analysis-manifest.json"


class ProducerTest(unittest.TestCase):
    def test_builtin_worker_omits_raw_style_analysis_but_keeps_reviewed_evidence(self):
        payload = json.loads(FIXTURE.read_text(encoding='utf-8'))
        analysis = {'editing_style': {'name':'내 편집법','rules':{'audio':'확인한 규칙'},
                    'render_settings':{'zoom_ratio':1.2},'evidence':{'analysis':{'observations':['미선택 관찰']}},
                    'reviewed_editing_examples':[{'unsanitized':'별도 검토 전 예시'}]},
                    'reviewed_editing_examples':[{'style_observations':[{'description':'선택한 관찰'}]}],
                    'observations':[{'modality':'video','payload':{'visible':'원본 화면'}}]}
        for command, retains_raw in ((['python','C:/app/backend/local_ai.py','produce'],False),
                                     (['custom-producer'],True)):
            with self.subTest(command=command), tempfile.TemporaryDirectory() as directory:
                def runner(argv, **_kwargs):
                    received=json.loads(Path(argv[argv.index('--input')+1]).read_text(encoding='utf-8'))
                    self.assertEqual('evidence' in received['editing_style'],retains_raw)
                    self.assertEqual('reviewed_editing_examples' in received['editing_style'],retains_raw)
                    self.assertEqual(received['editing_style']['rules'],analysis['editing_style']['rules'])
                    self.assertEqual(received['editing_style']['render_settings'],analysis['editing_style']['render_settings'])
                    self.assertEqual(received['reviewed_editing_examples'],analysis['reviewed_editing_examples'])
                    self.assertEqual(received['observations'],analysis['observations'])
                    Path(argv[argv.index('--output')+1]).write_text(json.dumps(payload),encoding='utf-8')
                    return SimpleNamespace(returncode=0,stderr='')
                run_producer(command,analysis,directory,5000,runner)
        self.assertIn('evidence',analysis['editing_style'])

    def test_user_facing_worker_errors_do_not_show_python_tracebacks(self):
        with tempfile.TemporaryDirectory() as directory:
            for error_name in ('ModelEvidenceUncertain', 'ModelInputTooLarge'):
                stderr = f'Traceback (most recent call last):\n  internal details\n{error_name}: 화면 분석이 필요합니다.\n'
                with self.subTest(error_name=error_name), self.assertRaises(ProducerError) as raised:
                    run_producer(['producer'], {}, directory, 5,
                                 lambda *a, **k: SimpleNamespace(returncode=1, stderr=stderr))
                self.assertEqual(str(raised.exception), '화면 분석이 필요합니다.')
            with self.assertRaisesRegex(ProducerError, 'Traceback'):
                run_producer(['producer'], {}, directory, 5,
                             lambda *a, **k: SimpleNamespace(returncode=1, stderr='Traceback\nRuntimeError: unexpected'))

    def test_nonfinite_model_timestamps_are_not_accepted_as_source_evidence(self):
        for value in (float('nan'), float('inf'), float('-inf')):
            payload = json.loads(FIXTURE.read_text(encoding='utf-8'))
            payload['episodes'][0]['timeline'][0]['source_start_sec'] = value
            with self.assertRaises(ProducerError):
                validate_analysis_manifest(payload, 5000)
    def test_missing_new_output_does_not_reuse_stale_manifest(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root/'producer-output.json').write_text(FIXTURE.read_text(encoding='utf-8'), encoding='utf-8')
            checkpoint = root/'producer-output.proposals.json'
            checkpoint.write_text('{}', encoding='utf-8')
            with self.assertRaisesRegex(ProducerError, '생성되지 않았습니다'):
                run_producer(['producer'], {}, root, 5000,
                             lambda *a, **k: SimpleNamespace(returncode=0, stderr=''))
            self.assertTrue(checkpoint.is_file())

    def test_fixture_contract_is_valid(self):
        payload = json.loads(FIXTURE.read_text(encoding="utf-8"))
        self.assertIs(validate_analysis_manifest(payload, 5000), payload)

    def test_invalid_references_and_source_ranges_are_rejected(self):
        payload = json.loads(FIXTURE.read_text(encoding="utf-8"))
        payload["candidates"][0]["event_ids"] = ["missing-event"]
        with self.assertRaisesRegex(ProducerError, "존재하지 않는 사건"):
            validate_analysis_manifest(payload, 5000)
        payload = json.loads(FIXTURE.read_text(encoding="utf-8"))
        payload["episodes"][0]["timeline"][0]["source_end_sec"] = 6000
        with self.assertRaisesRegex(ProducerError, "시간 범위"):
            validate_analysis_manifest(payload, 5000)

    def test_external_producer_uses_json_file_contract(self):
        payload = json.loads(FIXTURE.read_text(encoding="utf-8"))

        def runner(command, **_kwargs):
            output = Path(command[command.index("--output") + 1])
            output.write_text(json.dumps(payload), encoding="utf-8")
            return SimpleNamespace(returncode=0, stderr="")

        with tempfile.TemporaryDirectory() as directory:
            result = run_producer(["producer"], {"project": {"project_id": "p"}}, directory, 5000, runner)
        self.assertEqual(result["command"][0], "producer")
        self.assertEqual(result["manifest"]["events"][0]["event_id"], "event-operation")


if __name__ == "__main__":
    unittest.main()
