import json
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace

from backend.database import Database
from backend.pipeline import PipelineManager


class EmptyDiscoveryFlowTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.database = Database(self.root / 'project.db')
        self.project = self.database.create_project({'file_path': '/media/live.mkv'})
        self.pid = self.project['project_id']
        self.media = {'duration_sec': 5000, 'width': 1920, 'height': 1080, 'audio_tracks': 0}
        self.fixture = json.loads((Path(__file__).parent / 'fixtures' / 'analysis-manifest.json').read_text(encoding='utf-8'))

    def manager(self, **workers):
        manager = PipelineManager(self.database,
            probe=lambda _: SimpleNamespace(to_dict=lambda: self.media),
            discover=lambda *_args: {'manifest': {'events': [], 'candidates': [], 'episodes': []}},
            **workers)
        self.addCleanup(manager.shutdown)
        return manager

    def test_no_candidates_is_normal_with_or_without_scene_search(self):
        def no_call(*_args):
            raise AssertionError('빈 후보로 검색이나 기획을 호출해서는 안 됩니다')
        manager = self.manager(retrieve=no_call, plan=no_call)
        for search in (False, True):
            with self.subTest(search=search):
                options = {'discovery_executable': ['discovery'], 'planner_executable': ['planner']}
                if search:
                    options['retrieval_executable'] = ['retriever']
                manager._run(self.pid, options, False, threading.Event())
                self.assertEqual(self.database.get_project(self.pid)['status'], 'NO_CONTENT')
                self.assertEqual(self.database.list_candidates(self.pid), [])
                self.assertEqual(self.database.list_episodes(self.pid), [])

    def test_independent_producer_still_discovers_content_after_empty_discovery(self):
        calls = []
        def producer(_command, data, *_args):
            calls.append(data)
            return {'manifest': self.fixture}
        def no_retrieval(*_args):
            raise AssertionError('검색할 후보가 없으므로 독립 제작 전에 검색을 건너뜁니다')
        manager = self.manager(produce=producer, retrieve=no_retrieval)
        options = {'discovery_executable': ['discovery'], 'retrieval_executable': ['retriever'],
                   'producer_executable': ['producer']}
        manager._run(self.pid, options, False, threading.Event())
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]['candidates'], [])
        self.assertEqual(len(self.database.list_episodes(self.pid)), 1)
        self.assertNotEqual(self.database.get_project(self.pid)['status'], 'NO_CONTENT')

    def test_independent_manifest_import_still_runs_after_empty_discovery(self):
        path = self.root / 'manifest.json'
        path.write_text(json.dumps(self.fixture, ensure_ascii=False), encoding='utf-8')
        def no_retrieval(*_args):
            raise AssertionError('후보가 없다면 매니페스트를 읽기 전에 빈 장면 검색을 실행하지 않습니다')
        manager = self.manager(retrieve=no_retrieval)
        manager._run(self.pid, {'discovery_executable': ['discovery'], 'retrieval_executable': ['retriever'],
                                'manifest_path': str(path)}, False, threading.Event())
        self.assertEqual(len(self.database.list_episodes(self.pid)), 1)
        self.assertNotEqual(self.database.get_project(self.pid)['status'], 'NO_CONTENT')

    def test_empty_discovery_preserves_existing_hold_candidate_and_reviewed_output(self):
        self.database.set_media_info(self.pid, self.media)
        self.database.import_analysis(self.pid, self.fixture)
        self.database.review_candidate('candidate-operation', 'HOLD', '사람 검토 필요')
        self.database.set_render_status('episode-operation', 'COMPLETE', '/output/reviewed.mp4')
        self.database.review_episode('episode-operation', True)
        calls = []
        def planner(_command, data, *_args):
            calls.append(data)
            return {'manifest': {'events': data['events'], 'candidates': data['candidates'], 'episodes': []},
                    'episodes': []}
        manager = self.manager(plan=planner)
        manager._run(self.pid, {'discovery_executable': ['discovery'],
                                'planner_executable': ['planner']}, False, threading.Event())
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]['candidates'][0]['decision'], 'HOLD')
        self.assertEqual(calls[0]['candidates'][0]['user_feedback'], '사람 검토 필요')
        self.assertEqual(self.database.get_episode('episode-operation')['output_mp4_path'], '/output/reviewed.mp4')
        self.assertEqual(self.database.get_episode('episode-operation')['review_status'], 'APPROVED')
        self.assertNotEqual(self.database.get_project(self.pid)['status'], 'NO_CONTENT')

    def test_events_without_candidates_are_preserved_for_review(self):
        self.database.set_media_info(self.pid, self.media)
        self.database.import_analysis(self.pid, {'events': self.fixture['events'],
                                                'candidates': [], 'episodes': []})
        def no_call(*_args):
            raise AssertionError('후보가 없는 이전 사건은 검색·기획 대신 검토해야 합니다')
        manager = self.manager(retrieve=no_call, plan=no_call)
        manager._run(self.pid, {'discovery_executable': ['discovery'],
                                'retrieval_executable': ['retriever'],
                                'planner_executable': ['planner']}, False, threading.Event())
        self.assertEqual(self.database.get_project(self.pid)['status'], 'EVALUATING')
        self.assertEqual(len(self.database.list_events(self.pid)), 1)
        self.assertEqual(self.database.list_candidates(self.pid), [])


if __name__ == '__main__':
    unittest.main()
