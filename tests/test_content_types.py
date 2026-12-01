"""Video categories for the default edit and learned editing styles (C1, C1-2)."""
import json
import sqlite3
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from backend.content_types import (BUILTIN_CATEGORIES, ContentTypeError, builtin_categories, evidence,
                                   requested_category, resolve, style_for, validate_category)
from backend.database import Database
from backend.editing_styles import list_styles, save_style
from backend.environment import content_type_options
from backend.local_ai import produce


def frames(text='게임 화면, 체력 바와 미니맵'):
    return [{'modality': 'VISION', 'kind': 'SAMPLED_VISIBLE_STATE', 'start_sec': time, 'end_sec': time + .01,
             'payload': {'source_time_sec': time, 'model': 'vision', 'visible': text, 'uncertain': '',
                         'coverage': 'single_frame_only'}} for time in (2.5, 7.5)]


class RulesTests(unittest.TestCase):
    def test_builtin_list_is_broad_and_rules_stay_minimal(self):
        names = [item['name'] for item in BUILTIN_CATEGORIES]
        self.assertGreaterEqual(len(names), 15)
        for name in ('일반', '게임', '브이로그', 'ASMR', '먹방', '요리', '강의·튜토리얼', '토크·인터뷰', '예능·상황극'):
            self.assertIn(name, names)
        self.assertEqual(len(set(names)), len(names))
        for item in BUILTIN_CATEGORIES:
            self.assertLessEqual(len(item['rules']), 1, item['name'])
            self.assertFalse(any(word in text for text in item['rules'].values()
                                 for word in ('확대', '효과음', '배경음악', '흑백')), item['name'])
            self.assertEqual(validate_category(item)['rules'], item['rules'])

    def test_requested_category_options_and_validation(self):
        self.assertIsNone(requested_category('auto'))
        self.assertEqual(requested_category('c-1a2b3c'), 'c-1a2b3c')
        with self.assertRaises(ContentTypeError):
            requested_category('../x')
        self.assertEqual(content_type_options({}), {'content_type': 'auto'})
        self.assertEqual(content_type_options({'content_type': 'cooking'}), {'content_type': 'cooking'})
        self.assertEqual(validate_category({'name': '  키즈  콘텐츠 ', 'rules': {' 안전 ': ' 위험한 장면은 뺀다. ', '': ''}}),
                         {'name': '키즈 콘텐츠', 'description': '', 'rules': {'안전': '위험한 장면은 뺀다.'}})
        for bad in ({'name': ''}, {'name': '가' * 41}, {'name': 'x', 'rules': {'항목': ''}},
                    {'name': 'x', 'rules': {str(i): 'a' for i in range(9)}}):
            with self.assertRaises(ContentTypeError):
                validate_category(bad)

    def test_learned_style_rules_win_over_minimal_rules(self):
        cooking = {'kind': 'cooking', 'label': '요리', 'source': 'ai', 'rules': {'조리 순서': '순서를 바꾸지 않는다.'}}
        default = style_for(None, cooking)
        self.assertEqual((default['category'], default['rules']), ('요리', {'조리 순서': '순서를 바꾸지 않는다.'}))
        learned = style_for({'name': '○○님', 'category': '요리', 'rules': {'조리 순서': '결과부터 보여 준다.', '연출': '확대'}},
                            cooking)
        self.assertEqual(learned['rules'], {'조리 순서': '결과부터 보여 준다.', '연출': '확대'})
        self.assertIsNone(style_for(None, {'kind': 'mukbang', 'label': '먹방', 'rules': {}}))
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
        chosen = resolve({'content_type': 'vlog'}, 'text', None)
        self.assertEqual((chosen['label'], chosen['source'], chosen['rules']), ('브이로그', 'user', {'순서': '시간 순서를 바꾸지 않는다.'}))
        with self.assertRaises(ContentTypeError):
            resolve({'content_type': 'c-gone', 'content_categories': builtin_categories()}, 'text', None)
        self.assertEqual(resolve({'content_type': 'auto'}, 'text', None)['source'], 'fallback')
        own = {'category_id': 'c-kids', 'name': '키즈', 'description': '아이들이 보는 놀이·장난감 영상', 'rules': {}}
        calls = []

        def chat(model, instruction, payload, schema=None, **_):
            calls.append((payload, schema))
            return {'category_id': 'c-kids', 'confidence': 0.8, 'reasons': ['장난감 놀이 화면']}
        data = {'content_type': 'auto', 'content_categories': [*builtin_categories(), own],
                'project': {'duration_sec': 10}, 'transcript': [], 'observations': frames('장난감 블록 놀이')}
        with tempfile.TemporaryDirectory() as folder:
            checkpoint = Path(folder) / 'content.json'
            first = resolve(data, 'text', chat, checkpoint=checkpoint)
            second = resolve(data, 'text', chat, checkpoint=checkpoint)
            renamed = resolve({**data, 'content_categories': [*builtin_categories(), {**own, 'name': '어린이'}]},
                              'text', chat, checkpoint=checkpoint)
        self.assertEqual((first['kind'], first['label'], first['source']), ('c-kids', '키즈', 'ai'))
        self.assertEqual(first, second)
        self.assertEqual(renamed['label'], '어린이')
        self.assertEqual(len(calls), 2)
        self.assertIn({'category_id': 'c-kids', 'name': '키즈', 'description': '아이들이 보는 놀이·장난감 영상'},
                      calls[0][0]['categories'])
        self.assertIn('c-kids', calls[0][1]['properties']['category_id']['enum'])
        lost = resolve({**data, 'content_categories': [own]}, 'text', lambda *a, **k: {'category_id': 'news'})
        self.assertEqual((lost['kind'], lost['source']), ('general', 'fallback'))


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

    def test_estimated_category_is_reported_and_its_minimal_rules_reach_planning(self):
        result, seen = self.run_produce({'content_type': 'auto', 'content_categories': builtin_categories()}, [
            {'category_id': 'game', 'confidence': .7, 'reasons': ['게임 화면']},
            {'candidates': [self.candidate]}, {'videos': []}])
        self.assertEqual(result['content_type']['kind'], 'game')
        self.assertIn('Classify which category', seen[0][0])
        self.assertIn('결정적 순간', json.dumps(seen[2][1], ensure_ascii=False))

    def test_requests_without_a_category_behave_as_before(self):
        result, seen = self.run_produce({}, [{'candidates': [self.candidate]}, {'videos': []}])
        self.assertNotIn('content_type', result)
        self.assertNotIn('결정적 순간', json.dumps([payload for _, payload in seen], ensure_ascii=False))


class StorageTests(unittest.TestCase):
    def test_new_database_lists_builtins_and_styles_bring_their_category(self):
        with tempfile.TemporaryDirectory() as folder:
            database = Database(Path(folder) / 'a.db')
            self.assertEqual([item['name'] for item in database.content_categories()],
                             [item['name'] for item in BUILTIN_CATEGORIES])
            save_style(database, {'name': '○○님', 'category': '마크 상황극', 'rules': {}})
            save_style(database, {'name': '△△님', 'category': '게임', 'rules': {}})
            names = [item['name'] for item in database.content_categories()]
            self.assertEqual(names[-1], '마크 상황극')
            self.assertEqual(names.count('게임'), 1)

    def test_upgrade_from_v3_keeps_style_categories(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'a.db'
            database = Database(path)
            save_style(database, {'name': '○○님', 'category': '마크 상황극', 'rules': {}})
            with sqlite3.connect(path) as connection:
                connection.execute('DROP TABLE content_categories')
                connection.execute('PRAGMA user_version = 3')
            upgraded = Database(path)
            names = [item['name'] for item in upgraded.content_categories()]
            self.assertIn('마크 상황극', names)
            self.assertIn('ASMR', names)
            self.assertTrue(upgraded.upgrade_backup)

    def test_rename_follows_into_styles_and_delete_is_guarded(self):
        with tempfile.TemporaryDirectory() as folder:
            database = Database(Path(folder) / 'a.db')
            save_style(database, {'name': '○○님', 'category': '게임', 'rules': {}})
            own = database.create_content_category({'name': '키즈', 'rules': {'안전': '위험한 장면은 뺀다.'}})
            with self.assertRaises(ContentTypeError):
                database.create_content_category({'name': '키즈'})
            with self.assertRaises(ContentTypeError):
                database.update_content_category(own['category_id'], {'name': '게임'})
            result = database.update_content_category('game', {'name': '게임 방송', 'rules': {}})
            self.assertEqual((result['renamed_styles'], result['category']['rules']), (1, {}))
            self.assertEqual(list_styles(database)[0]['category'], '게임 방송')
            library = json.loads((Path(folder) / 'editing-styles.json').read_text(encoding='utf-8'))
            self.assertEqual(library[0]['category'], '게임 방송')
            with self.assertRaises(ContentTypeError):
                database.delete_content_category('game')
            with self.assertRaises(ContentTypeError):
                database.delete_content_category('general')
            project = database.create_project({'file_path': str(Path(folder) / 's.mp4')})['project_id']
            database.run_options(project, {'content_type': own['category_id']})
            self.assertEqual(database.delete_content_category(own['category_id'])['reset_projects'], 1)
            self.assertEqual(database.run_options(project)['content_type'], 'auto')
            database.delete_content_category('asmr')
            self.assertEqual(database.restore_builtin_categories(), {'added': 1})
            self.assertEqual(database.content_category('asmr')['name'], 'ASMR')


class ApiTests(unittest.TestCase):
    def test_categories_and_project_choice_over_http(self):
        from backend.server import create_runtime, create_server
        with tempfile.TemporaryDirectory() as folder:
            runtime = create_runtime({'AICUT_DB': str(Path(folder) / 'a.db'), 'AICUT_API_KEY': 'k'})
            project = runtime.database.create_project({'file_path': str(Path(folder) / 's.mp4')})['project_id']
            runtime.database.save_content_type(project, {'kind': 'game', 'label': '게임', 'source': 'ai',
                                                         'reasons': ['게임 화면']})
            save_style(runtime.database, {'name': '○○님', 'category': '게임', 'rules': {}})
            server = create_server('127.0.0.1', 0, runtime)
            thread = threading.Thread(target=server.serve_forever)
            thread.start()

            def call(path, body=None):
                request = Request(f'http://127.0.0.1:{server.server_port}/api{path}',
                                  method='GET' if body is None else 'POST',
                                  data=json.dumps(body).encode() if body is not None else None,
                                  headers={'Content-Type': 'application/json', 'Authorization': 'Bearer k'})
                try:
                    with urlopen(request) as response:
                        return json.load(response)
                except HTTPError as error:
                    return {'status': error.code, **json.load(error)}
            try:
                first = call(f'/projects/{project}/content-type')
                self.assertEqual((first['requested'], first['resolved']['kind']), ('auto', 'game'))
                game = next(item for item in first['categories'] if item['category_id'] == 'game')
                self.assertEqual(game['style_count'], 1)
                own = call('/content-categories', {'name': '키즈', 'description': '아이용 놀이 영상'})
                self.assertFalse(own['builtin'])
                self.assertEqual(call(f'/projects/{project}/content-type', {'content_type': own['category_id']})['requested'],
                                 own['category_id'])
                self.assertEqual(runtime.database.run_options(project)['content_type'], own['category_id'])
                self.assertEqual(call(f'/projects/{project}/content-type', {'content_type': 'c-none'})['status'], 400)
                self.assertEqual(call(f"/content-categories/{own['category_id']}", {'rules': {'안전': '위험한 장면은 뺀다.'}})
                                 ['category']['rules'], {'안전': '위험한 장면은 뺀다.'})
                self.assertEqual(call(f"/content-categories/{own['category_id']}/delete", {})['reset_projects'], 1)
                self.assertEqual(call('/content-categories/game/delete', {})['status'], 400)
                self.assertEqual(len(call('/content-categories')['categories']), len(BUILTIN_CATEGORIES))
                self.assertEqual(call('/content-categories/restore', {}), {'added': 0})
            finally:
                server.shutdown()
                thread.join()
                server.server_close()
                runtime.shutdown()

    def test_pipeline_sends_categories_and_keeps_the_producers_choice(self):
        from backend.pipeline import PipelineManager
        with tempfile.TemporaryDirectory() as folder:
            database = Database(Path(folder) / 'a.db')
            project = database.create_project({'file_path': 'x.mp4'})['project_id']
            manager = PipelineManager(database)
            try:
                self.assertEqual(manager._content_type_input({}), {})
                every = manager._content_type_input({'content_type': 'auto'})
                self.assertEqual(len(every['content_categories']), len(BUILTIN_CATEGORIES))
                one = manager._content_type_input({'content_type': 'cooking'})
                self.assertEqual([item['name'] for item in one['content_categories']], ['요리'])
                with self.assertRaises(ValueError):
                    manager._content_type_input({'content_type': 'c-gone'})
                manifest = {'episodes': [], 'content_type': {'kind': 'vlog', 'label': '브이로그', 'source': 'user'}}
                manager._record_content_type(project, manifest)
            finally:
                manager.shutdown()
            self.assertNotIn('content_type', manifest)
            self.assertEqual(database.content_type(project)['kind'], 'vlog')


if __name__ == '__main__':
    unittest.main()
