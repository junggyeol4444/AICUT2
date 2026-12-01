import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from backend.database import Database
from backend.local_ai import produce, visual_sound_records
from backend.producer import validate_analysis_manifest


class SoundVisualProductionTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.frames = [(2, '연결 오류 표시'), (7, '복구 작업 창'), (40, '무관한 지도')]

    def produce_plan(self, window, *, accepted=True, duplicate=False, cited_frames=('f0', 'f1'),
                     visual_topic=None):
        sound = {'modality': 'AUDIO', 'kind': 'AUDIO_TEXT_SIMILARITY',
                 'start_sec': window[0], 'end_sec': window[1], 'track_index': 0,
                 'payload': {'ranked_descriptions': [{'description': 'alarm', 'score': 0.4}],
                             'score_is_probability': False}}
        observations = [sound] + [
            {'modality': 'VISION', 'payload': {'model': 'vision', 'coverage': 'single_frame_only',
             'source_time_sec': time, 'visible': visible, 'uncertain': '원인은 화면에 없음'}}
            for time, visible in self.frames]
        source, output = self.root/'source.json', self.root/'edit.json'
        source.write_text(json.dumps({'project': {'duration_sec': 60}, 'transcript': [],
                                      'observations': observations}), encoding='utf-8')
        reviewed = []

        def reply(model, instruction, payload, *, schema):
            if 'audio_observations' in payload:
                return {'candidates': [{'audio_ids': ['0'], 'summary': '경보 유사 소리',
                                        'reason': '모델 유사도', 'uncertainty': '소리 종류 불명',
                                        'independence_score': 0.4}]}
            if 'phase' in payload:
                hint, = payload['hints']
                return {'citations': [{'hint_id': hint['hint_id'], 'source_id': row['source_id'],
                                       'quote': row['text'], 'reason': '화면에 보이는 연결 상태'}
                                      for row in payload['sources'] if row['source_id'] in cited_frames]}
            if 'sampled_frames' in payload:
                return {'candidates': [{'summary':visual_topic,'reason':'화면으로 독립 판단',
                                        'unresolved':'원인 불명','independence_score':0.6,
                                        'frame_ids':['0','1']}] if visual_topic else []}
            if 'events' in payload:
                event, = payload['events']
                self.assertEqual(event['evidence_basis'], 'sampled_frame_instants')
                scene = {'event_id': event['event_id'], 'start_frame': '0', 'end_frame': '1',
                         'role': '연결 상태 확인', 'connection': '화면에 보이는 오류 표시'}
                video = {'title': '연결 장애', 'reason': '화면의 오류 문구', 'context': '원인 불명',
                         'cuts': [scene]}
                return {'videos': [video, video] if duplicate else [video]}
            self.assertIn('draft', payload)
            reviewed.append([row['source_time_sec'] for row in payload['observations'].values()])
            return {'decision': 'APPROVE' if accepted else 'REJECT', 'reason': '화면 인용 검토'}

        with patch('backend.local_ai.get_local_model_digest', return_value=None), \
                patch('backend.local_ai.chat', side_effect=reply):
            produce(SimpleNamespace(input=str(source), output=str(output),
                                    ollama_model='text', vision_model='vision'))
        result = json.loads(output.read_text(encoding='utf-8'))
        validate_analysis_manifest(result, 60)
        return result, reviewed

    def test_kept_frame_support_survives_import_until_its_cut_is_removed(self):
        manifest, reviewed = self.produce_plan((1, 3), duplicate=True)
        self.assertEqual(reviewed, [[2]])
        episode, = manifest['episodes']
        candidate, = manifest['candidates']
        self.assertEqual((candidate['decision'], episode['candidate_ids']), ('MAKE', [candidate['candidate_id']]))
        db = Database(self.root/'aicut.db')
        project = db.create_project({'file_path': 'sample.mkv'})['project_id']
        db.import_analysis(project, manifest)
        episode_id = episode['episode_id']
        cut, = db.get_timeline(episode_id)
        self.assertEqual((cut['source_start_sec'], cut['source_end_sec']), (2, 7))
        record, = db.get_episode(episode_id)['metadata']['sound_grounding']
        self.assertEqual(record['candidate_id'], candidate['candidate_id'])
        self.assertEqual(record['summary'], self.frames[0][1])
        self.assertEqual((record['frame_times'], record['anchor_frame_times']), ([2], [2]))
        self.assertEqual(record['source_ranges'], [{'start_sec': 2, 'end_sec': 7}])
        raw_event, = (e for e in db.analysis_input(project)['events'] if e['evidence_basis']=='sound_similarity_windows')
        self.assertEqual((record['sound_hypothesis'],record['related_event_ids']), ('경보 유사 소리',[raw_event['event_id']]))
        measurement, = raw_event['mentions']
        self.assertEqual((measurement['start_sec'], measurement['end_sec']), (1, 3))
        db.apply_pacing_decisions(project, [{'episode_id': episode_id, 'sequence_order': cut['sequence_order'],
                                             'pacing_mode': 'CUT', 'reason': '원본 화면 제외'}])
        self.assertEqual(db.get_timeline(episode_id)[0]['pacing_mode'], 'CUT')
        self.assertNotIn('sound_grounding', db.get_episode(episode_id)['metadata'])

    def test_anchor_at_exclusive_end_is_not_in_the_edit(self):
        manifest, reviewed = self.produce_plan((6, 8))
        self.assertEqual(reviewed, [])
        self.assertEqual(manifest['episodes'], [])
        candidate, = manifest['candidates']
        self.assertEqual(candidate['decision'], 'HOLD')
        measurement, = manifest['events']
        self.assertEqual((candidate['summary'], candidate['event_ids']), ('경보 유사 소리', [measurement['event_id']]))
        self.assertEqual(measurement['evidence_basis'], 'sound_similarity_windows')

    def test_independent_review_can_reject_a_grounded_draft(self):
        manifest, reviewed = self.produce_plan((1, 3), accepted=False)
        self.assertEqual(reviewed, [[2]])
        self.assertEqual(manifest['episodes'], [])
        candidate, = manifest['candidates']
        self.assertEqual(candidate['decision'], 'HOLD')
        self.assertIn('화면 인용 검토', candidate['decision_reason'])

    def test_independent_visual_topic_can_survive_without_confirming_its_sound_hypothesis(self):
        manifest, reviewed = self.produce_plan((6, 8), visual_topic='복구 작업 창')
        self.assertEqual(reviewed, [[2]])
        episode, = manifest['episodes']
        visual, raw = manifest['candidates']
        self.assertEqual((visual['decision'], raw['decision']), ('MAKE', 'HOLD'))
        self.assertEqual(episode['candidate_ids'], [visual['candidate_id']])
        self.assertNotIn('sound_grounding', episode['metadata'])
        self.assertNotIn(raw['event_ids'][0], visual['event_ids'])
        raw_event, = (e for e in manifest['events'] if e['event_id'] in raw['event_ids'])
        self.assertEqual(raw_event['evidence_basis'], 'sound_similarity_windows')

    def test_distant_citations_separated_by_an_uncited_observation_do_not_form_a_cut(self):
        manifest, reviewed = self.produce_plan((1, 3), cited_frames=('f0', 'f2'))
        self.assertEqual((reviewed, manifest['episodes']), ([], []))
        candidate, = manifest['candidates']
        self.assertEqual(candidate['decision'], 'HOLD')
        event, = manifest['events']
        self.assertEqual(candidate['event_ids'], [event['event_id']])
        self.assertEqual(event['evidence_basis'], 'sound_similarity_windows')
        window, = event['mentions']
        self.assertEqual((window['start_sec'], window['end_sec']), (1, 3))

    def test_context_for_an_excluded_anchor_cannot_support_another_selected_cut(self):
        def anchor(time, quote):
            return {'source_id': f'f{time}', 'source_time_sec': time, 'quote': quote,
                    'quote_offset': 0, 'reason': '표시 문구', 'role': 'anchor'}

        def context(time, source):
            return {'source_time_sec':time, 'role':'context', 'linked_anchor_source_id':source['source_id'],
                    'linked_anchor_quote_offset':source['quote_offset'], 'linked_anchor_quote':source['quote']}

        retained, omitted = anchor(2, '연결 장애'), anchor(40, '저장 장애')
        source = {'measurement':{'event_ids':['sound'],'summary':'경보 유사 소리'},
                  'citations':[retained,context(7,retained),omitted,context(50,omitted),
                               context(100,omitted),context(115,omitted)]}
        lead = {'sources':{'raw':source},'runs':[[2,7],[40,50],[100,115]]}
        cuts = [{'start_sec':2,'end_sec':7},{'start_sec':100,'end_sec':115}]
        record, = visual_sound_records('visual', lead, cuts)
        self.assertEqual((record['source_ranges'], record['frame_times']), ([cuts[0]], [2]))
