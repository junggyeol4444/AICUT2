import tempfile
import unittest
import uuid
from pathlib import Path

from backend.database import Database
from backend.discovery_state import digest, graph_hash
from backend.local_ai import stored_event_spans


class SoundGroundingDatabaseTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.db = Database(self.root / 'project.db')
        self.project = self.db.create_project({'file_path': '방송.mkv'})['project_id']
        self.speech = {'candidate_id': 'topic', 'modality': 'speech', 'summary': '연결 복구',
                       'reason': '복구 상황 설명', 'source_ranges': [{'start_sec': 2, 'end_sec': 5}],
                       'frame_times': []}
        self.visual = {'candidate_id': 'topic', 'modality': 'visual', 'summary': '화면의 연결 상태',
                       'reason': '상태 표시', 'source_ranges': [{'start_sec': 25, 'end_sec': 30}],
                       'frame_times': [25, 28], 'anchor_frame_times': [25]}
        self.timeline = [{'source_start_sec': start, 'source_end_sec': end, 'pacing_mode': 'KEEP',
                          'scene_role': '선택한 장면'} for start, end in [(2, 3), (3, 5), (25, 30)]]
        self.episode = {'episode_id': 'edit', 'target_type': 'LONG', 'candidate_ids': ['topic'],
                        'timeline': self.timeline, 'planned_duration_sec': 8,
                        'metadata': {'sound_grounding': [self.speech, self.visual]}}
        self.candidate = {'candidate_id': 'topic', 'summary': '연결 복구', 'independence_score': .7,
                          'decision': 'MAKE', 'decision_reason': '주제 근거 확인'}

    def records(self, episode_id='edit'):
        return self.db.get_episode(episode_id)['metadata'].get('sound_grounding', [])

    def test_pacing_removes_cut_observations_without_changing_earlier_version(self):
        self.db.import_analysis(self.project, {'episodes': [self.episode], 'candidates': [self.candidate]})
        stale = self.db.get_episode('edit')['metadata']
        original_version = self.db.create_episode_version('edit', str(uuid.uuid4()), None, str(self.root))
        self.db.apply_pacing_decisions(self.project, [{'episode_id': 'edit', 'sequence_order': 2,
                                                      'pacing_mode': 'CUT', 'reason': '발화 뒷부분 제외'}])
        self.assertEqual(self.records(), [self.visual])
        self.assertEqual(self.records(original_version['episode_id']), [self.speech, self.visual])
        self.db.update_episode_metadata('edit', {**stale, 'title': '새 제목'})
        self.db.set_episode_package('edit', {**stale, 'description': '연결 복구 과정'})
        current = self.db.create_episode_version('edit', str(uuid.uuid4()), None, str(self.root))
        self.assertEqual(self.records(current['episode_id']), [self.visual])

    def test_import_checks_anchor_candidate_ownership_and_exclusive_outpoint(self):
        invalid = [{**self.visual, 'frame_times': [25, 30]}, {**self.visual, 'anchor_frame_times': [31]},
                   {**self.visual, 'frame_times': [2, 25]}, {**self.speech, 'candidate_id': 'unrelated'},
                   {key: value for key, value in self.speech.items() if key != 'candidate_id'}]
        self.episode['metadata']['sound_grounding'].extend(invalid)
        self.db.import_analysis(self.project, {'episodes': [self.episode], 'candidates': [self.candidate]})
        self.assertEqual(self.records(), [self.speech, self.visual])
        self.db.import_analysis(self.project, {'episodes': [{**self.episode, 'episode_id': 'recomposed'}],
                                              'candidates': [self.candidate]},
                                append=True, remap_composed_conflicts=True)
        owner, = self.db.get_episode('recomposed')['candidate_ids']
        self.assertNotEqual(owner, 'topic')
        self.assertEqual(self.records('recomposed'), [dict(record, candidate_id=owner)
                                                       for record in (self.speech, self.visual)])
        self.db.replace_episode_edit('recomposed', {**self.episode, 'metadata': {}})
        self.assertEqual(self.records('recomposed'), [])
        self.assertEqual(self.records(), [self.speech, self.visual])

    def test_migration_preserves_previous_graph_and_raw_windows_never_become_speech_cuts(self):
        mention = {'start_sec': 1, 'end_sec': 9, 'role': '발견한 사건'}
        event = {'event_id': 'ordinary', 'summary': '연결 복구', 'mentions': [mention]}
        self.db.import_analysis(self.project, {'events': [event]})
        with self.db.connect() as connection:
            connection.execute('ALTER TABLE events DROP COLUMN evidence_basis')
            old_hash = digest([[tuple(row) for row in connection.execute(query)] for query in (
                'SELECT * FROM events', 'SELECT * FROM event_mentions', 'SELECT * FROM content_candidates')])
        self.db = Database(self.root / 'project.db')
        with self.db.connect() as connection:
            self.assertEqual(graph_hash(connection, self.project), old_hash)
        automatic = [{**event, 'event_id': basis, 'evidence_basis': basis}
                     for basis in ('sound_similarity_windows', 'sampled_frame_instants')]
        self.db.import_analysis(self.project, {'events': automatic}, append=True)
        events = {row['event_id']: row for row in self.db.analysis_input(self.project)['events']}
        rows = [{'start_sec': 2, 'end_sec': 5, 'text': '연결 복구'}]
        self.assertNotIn('evidence_basis', events['ordinary'])
        self.assertEqual(stored_event_spans(events['ordinary'], rows), [{'first': 0, 'last': 0, 'reason': '발견한 사건'}])
        for event in automatic:
            saved = events[event['event_id']]
            self.assertEqual(saved['evidence_basis'], event['evidence_basis'])
            self.assertEqual(stored_event_spans(saved, rows), [])
