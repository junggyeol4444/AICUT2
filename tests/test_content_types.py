"""Game / vlog / ASMR / general for the default edit (C1)."""
import json
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.request import Request, urlopen

from backend import content_types
from backend.content_types import ContentTypeError, DEFAULT_RULES, evidence, requested_kind, resolve, style_for
from backend.database import Database
from backend.environment import content_type_options
from backend.local_ai import produce


def frames(text='게임 화면, 체력 바와 미니맵'):
    return [{'modality': 'VISION', 'kind': 'SAMPLED_VISIBLE_STATE', 'start_sec': time, 'end_sec': time + .01,
             'payload': {'source_time_sec': time, 'model': 'vision', 'visible': text, 'uncertain': '',
                         'coverage': 'single_frame_only'}} for time in (2.5, 7.5)]


class RulesTests(unittest.TestCase):
    def test_requested_kind_and_options(self):
        self.assertIsNone(requested_kind('auto'))
        self.assertEqual(requested_kind('asmr'), 'asmr')
        with self.assertRaises(ContentTypeError):
            requested_kind('cooking')
        self.assertEqual(content_type_options({}), {'content_type': 'auto'})
        with self.assertRaises(ValueError):
            content_type_options({'content_type': 'news'})

    def test_learned_style_rules_win_over_kind_defaults(self):
        game = {'kind': 'game', 'label': '게임', 'source': 'ai'}
        default = style_for(None, game)
        self.assertEqual(default['category'], '게임')
        self.assertEqual(default['rules'], DEFAULT_RULES['game'])
        learned = style_for({'name': '○○님', 'category': '게임', 'rules': {'연출': '확대를 자주 쓴다.'}}, game)
        self.assertEqual(learned['rules']['연출'], '확대를 자주 쓴다.')
        self.assertIn('살릴 장면', learned['rules'])
        self.assertIsNone(style_for(None, {'kind': 'general'}))
        self.assertIsNone(style_for(None, None))

    def test_evidence_summary(self):
        data = {'project': {'duration_sec': 100},
                'transcript': [{'start_sec': 0, 'end_sec': 10, 'text': '안녕하세요'}],
                'observations': frames() + [{'modality': 'AUDIO', 'kind': 'AUDIO_TEXT_SIMILARITY',
                                             'payload': {'ranked_descriptions': [{'description': 'video game audio',
                                                                                  'score': 3}]}}],
                'activity_leads': [{'kind': 'loudness'}, {'kind': 'scene_change'}]}
        summary = evidence(data)
        self.assertEqual(summary['speech']['speech_ratio'], 0.1)
        self.assertEqual(summary['sound_first_places'], [{'description': 'video game audio', 'share': 1.0}])
        self.assertEqual(len(summary['sampled_frames']), 2)
        self.assertEqual(summary['measured_activity']['leads'], 2)


class ResolveTests(unittest.TestCase):
    def test_choice_estimate_fallback_and_checkpoint(self):
        self.assertIsNone(resolve({}, 'text', None))
        self.assertEqual(resolve({'content_type': 'vlog'}, 'text', None)['source'], 'user')
        self.assertEqual(resolve({'content_type': 'auto'}, 'text', None)['source'], 'fallback')
        calls = []

        def chat(model, instruction, payload, schema=None, **_):
            calls.append(payload)
            return {'content_type': 'game', 'confidence': 0.8, 'reasons': ['화면에 체력 바와 미니맵이 보임']}
        data = {'content_type': 'auto', 'project': {'duration_sec': 10}, 'transcript': [], 'observations': frames()}
        with tempfile.TemporaryDirectory() as folder:
            checkpoint = Path(folder) / 'content.json'
            first = resolve(data, 'text', chat, checkpoint=checkpoint)
            second = resolve(data, 'text', chat, checkpoint=checkpoint)
        self.assertEqual((first['kind'], first['label'], first['source']), ('game', '게임', 'ai'))
        self.assertEqual(first, second)
        self.assertEqual(len(calls), 1)
        self.assertEqual(resolve(data, 'text', lambda *a, **k: {'content_type': 'cooking'})['source'], 'fallback')


class ProducerTests(unittest.TestCase):
    candidate = {'title': '보스전', 'summary': '보스와 싸움', 'reason': '결정적 장면', 'frame_ids': ['0'],
                 'independence_score': .8, 'unresolved': '없음'}

    def run_produce(self, extra, responses):
        with tempfile.TemporaryDirectory() as folder:
            request, output = Path(folder) / 'request.json', Path(folder) / 'output.json'
            request.write_text(json.dumps({'project': {'duration_sec': 10}, 'transcript': [],
                                           'observations': frames(), **extra}), encoding='utf-8')
            seen = []

            def chat(model, instruction, payload, schema=None, **_):
                seen.append((instruction, payload))
                return responses.pop(0)
            with patch('backend.local_ai.chat', side_effect=chat):
                produce(SimpleNamespace(input=str(request), output=str(output), ollama_model='text',
                                        vision_model='vision'))
            return json.loads(output.read_text(encoding='utf-8')), seen

    def test_estimated_kind_is_reported_and_its_rules_reach_planning(self):
        result, seen = self.run_produce({'content_type': 'auto'}, [
            {'content_type': 'game', 'confidence': .7, 'reasons': ['게임 화면']},
            {'candidates': [self.candidate]}, {'videos': []}])
        self.assertEqual(result['content_type']['kind'], 'game')
        self.assertIn('Classify what kind of video', seen[0][0])
        self.assertIn('살릴 장면', json.dumps(seen[2][1], ensure_ascii=False))

    def test_requests_without_a_kind_behave_as_before(self):
        result, seen = self.run_produce({}, [{'candidates': [self.candidate]}, {'videos': []}])
        self.assertNotIn('content_type', result)
        self.assertNotIn('살릴 장면', json.dumps([payload for _, payload in seen], ensure_ascii=False))


class StorageApiTests(unittest.TestCase):
    def test_kind_is_stored_and_can_be_changed_for_the_next_run(self):
        from backend.server import create_runtime, create_server
        with tempfile.TemporaryDirectory() as folder:
            runtime = create_runtime({'AICUT_DB': str(Path(folder) / 'a.db'), 'AICUT_API_KEY': 'k'})
            project = runtime.database.create_project({'file_path': str(Path(folder) / 's.mp4')})['project_id']
            runtime.database.save_content_type(project, {'kind': 'game', 'label': '게임', 'source': 'ai',
                                                         'reasons': ['게임 화면']})
            server = create_server('127.0.0.1', 0, runtime)
            thread = threading.Thread(target=server.serve_forever)
            thread.start()

            def call(method, body=None):
                request = Request(f'http://127.0.0.1:{server.server_port}/api/projects/{project}/content-type',
                                  method=method, data=json.dumps(body).encode() if body is not None else None,
                                  headers={'Content-Type': 'application/json', 'Authorization': 'Bearer k'})
                with urlopen(request) as response:
                    return json.load(response)
            try:
                first = call('GET')
                self.assertEqual((first['requested'], first['resolved']['kind']), ('auto', 'game'))
                self.assertEqual([item['label'] for item in first['kinds']], ['게임', '브이로그', 'ASMR', '일반'])
                self.assertEqual(call('POST', {'content_type': 'asmr'})['requested'], 'asmr')
                self.assertEqual(runtime.database.run_options(project)['content_type'], 'asmr')
                self.assertEqual(call('POST', {'content_type': 'auto'})['requested'], 'auto')
            finally:
                server.shutdown()
                thread.join()
                server.server_close()
                runtime.shutdown()

    def test_pipeline_keeps_the_producers_kind(self):
        from backend.pipeline import PipelineManager
        with tempfile.TemporaryDirectory() as folder:
            database = Database(Path(folder) / 'a.db')
            project = database.create_project({'file_path': 'x.mp4'})['project_id']
            manager = PipelineManager(database)
            try:
                manifest = {'episodes': [], 'content_type': {'kind': 'vlog', 'label': '브이로그', 'source': 'user'}}
                manager._record_content_type(project, manifest)
            finally:
                manager.shutdown()
            self.assertNotIn('content_type', manifest)
            self.assertEqual(database.content_type(project)['kind'], 'vlog')


if __name__ == '__main__':
    unittest.main()
