import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from backend.database import Database
from backend.local_ai import add_sound_dialogue_proposals, produce, stored_event_spans
from backend.producer import validate_analysis_manifest


class SoundDialogueProductionTest(unittest.TestCase):
    anchor = '주 회선이 끊겼어'
    context = '예비 회선으로 연결을 복구했어'
    role = {'role': '방송 회선의 상태를 설명한다', 'connection': '연결 복구 상황을 소개한다'}

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.rows = [
            {'start_sec': 10, 'end_sec': 11, 'track_index': 1, 'text': self.anchor},
            {'start_sec': 87, 'end_sec': 89, 'track_index': 1, 'text': '저녁 메뉴는 아직 몰라'},
            {'start_sec': 301, 'end_sec': 303, 'track_index': 1, 'text': self.context},
        ]
        self.sound = {'modality': 'AUDIO', 'kind': 'AUDIO_TEXT_SIMILARITY', 'start_sec': 9, 'end_sec': 15,
                      'track_index': 1, 'payload': {'ranked_descriptions': [{'description': 'alarm', 'score': .42}],
                                                   'score_is_probability': False}}

    def produce_dialogue(self, remove_anchor=False, initially_empty=False):
        source = self.root / 'source.json'
        output = self.root / 'draft.json'
        source.write_text(json.dumps({'project': {'duration_sec': 400}, 'transcript': self.rows,
                                      'observations': [self.sound]}), encoding='utf-8')
        self.chapter_reviews = []
        self.empty_reviews = []

        def answer(model, instruction, payload, *, schema, **kwargs):
            fields = schema['properties']
            if 'audio_observations' in payload:
                return {'candidates': [{'audio_ids': ['0'], 'summary': '경고음 가능성', 'reason': '소리 유사도 관찰',
                                        'uncertainty': '원인 미확인', 'independence_score': .4}]}
            if 'phase' in payload:
                hint = payload['hints'][0]['hint_id']
                target = 'u0' if payload['phase'] == 'anchor' else 'u2'
                return {'citations': [{'hint_id': hint, 'source_id': target, 'quote': item['text'],
                                       'reason': '같은 회선의 상태를 설명한다'} for item in payload['sources']
                                      if item['source_id'] == target]}
            if 'stories' in fields:
                return {'stories': []}
            if 'proposals' in payload:
                proposal, = payload['proposals']
                self.assertEqual([q['text'] for q in proposal['source_dialogue_quotes']], [self.anchor, self.context])
                if initially_empty:
                    if not payload['correction']:
                        return {'videos': []}
                    self.assertIn(self.context, payload['correction'])
                return {'videos': [{'summary': '방송 회선 복구', 'reason': '장애 해결 과정을 보여준다',
                                    'context': '문제가 생긴 회선을 복구한다', 'independence_score': .8,
                                    'chapters': [{'evidence_id': proposal['evidence_id'], **self.role}]}]}
            if 'source_events' in payload:
                event, = payload['source_events']
                self.empty_reviews.append(event['context'])
                return {'decision': 'SUPPORTED', 'reason': '회선을 복구했다는 후속 발언이 있다',
                        'evidence': [{'evidence_id': event['evidence_id'], 'quote': self.context}]}
            if 'chapter_claims' in payload:
                self.chapter_reviews.append(payload['chapter_claims'])
                chapter_checks = {key: {'source_quote': chapter['source_summary'].splitlines()[0],
                                        'reason': '회선 상태 대사를 확인했다', 'role_grounded': True,
                                        'explanation_specific': True, 'relevance': 'supported', 'connection': 'supported'}
                                  for key, chapter in payload['chapter_claims'].items()}
                return {'chapter_checks': chapter_checks, 'video_checks': {
                    '0': {'grounded': True, 'reason': '원본 회선 대사로 설명 가능', 'unsupported_claim': ''}}}
            if 'matches' in fields:
                return {'matches': []}
            if 'decisions' in fields:
                self.assertEqual([row['id'] for row in payload['transcript']], [0, 2])
                return {'decisions': [{'action': 'KEEP', 'first': row['id'], 'last': row['id'],
                                       'reason': '회선 상태 대사'} for row in payload['transcript']]}
            if 'selected_dialogue' in payload:
                cuts = [cut for cut in payload['selected_dialogue'] if not remove_anchor or cut['text'] != self.anchor]
                ids = [cut['cut'] for cut in cuts]
                return {'decision': 'APPROVE', 'reason': '복구 상황을 남긴다', 'keep_cut_ids': ids,
                        'anchor_cut_ids': ids, 'supported_summary': self.context}
            if 'retained_chapters' in payload:
                return {'decision': 'APPROVE', 'reason': '복구에 관한 대사가 이어진다',
                        'title': '방송 회선 복구', 'context': self.context,
                        'chapters': {c['evidence_id']: self.role for c in payload['retained_chapters']}}
            self.fail(f'Unexpected model request: {list(payload)} {list(fields)}')

        args = SimpleNamespace(input=str(source), output=str(output), ollama_model='fixture', vision_model=None)
        with patch('backend.local_ai.get_local_model_digest', return_value=None), patch('backend.local_ai.chat', side_effect=answer):
            produce(args)
        manifest = json.loads(output.read_text(encoding='utf-8'))
        validate_analysis_manifest(manifest, 400)
        return manifest

    def test_distant_dialogue_becomes_one_reviewed_episode_and_survives_import(self):
        manifest = self.produce_dialogue()
        episode, = manifest['episodes']
        candidate, = manifest['candidates']
        self.assertEqual(candidate['decision'], 'MAKE')
        self.assertEqual([(c['source_start_sec'], c['source_end_sec']) for c in episode['timeline']], [(10, 11), (301, 303)])
        db = Database(self.root / 'project.db')
        project_id = db.create_project({'file_path': 'source.mkv'})['project_id']
        db.import_analysis(project_id, manifest)
        record, = db.get_episode(episode['episode_id'])['metadata']['sound_grounding']
        self.assertEqual((record['candidate_id'], record['modality']), (candidate['candidate_id'], 'speech'))
        event_id, = record['related_event_ids']
        measurement, = [e for e in db.analysis_input(project_id)['events'] if e['event_id'] == event_id]
        self.assertEqual(measurement['evidence_basis'], 'sound_similarity_windows')
        self.assertEqual(stored_event_spans(measurement, self.rows), [])
        self.assertEqual(record['source_ranges'], [
            {'start_sec': 10, 'end_sec': 11, 'text': self.anchor},
            {'start_sec': 301, 'end_sec': 303, 'text': self.context}])
        db.apply_pacing_decisions(project_id, [{'episode_id': episode['episode_id'], 'sequence_order': 1,
                                                'pacing_mode': 'CUT', 'reason': '첫 장면 제외'}])
        self.assertNotIn('sound_grounding', db.get_episode(episode['episode_id'])['metadata'])
        self.assertIn(self.context, json.dumps(self.chapter_reviews[0], ensure_ascii=False))

    def test_review_can_keep_context_without_claiming_the_sound_anchor(self):
        manifest = self.produce_dialogue(remove_anchor=True)
        episode, = manifest['episodes']
        self.assertEqual([(c['source_start_sec'], c['source_end_sec']) for c in episode['timeline']], [(301, 303)])
        self.assertNotIn('sound_grounding', episode['metadata'])
        held, = [c for c in manifest['candidates'] if c['decision'] == 'HOLD']
        raw_event, = [e for e in manifest['events'] if e['event_id'] in held['event_ids']]
        self.assertEqual(raw_event['evidence_basis'], 'sound_similarity_windows')
        db = Database(self.root / 'project.db')
        project_id = db.create_project({'file_path': 'source.mkv'})['project_id']
        db.import_analysis(project_id, manifest)
        stored, = [e for e in db.analysis_input(project_id)['events'] if e['event_id'] == raw_event['event_id']]
        self.assertEqual(stored['evidence_basis'], raw_event['evidence_basis'])
        self.assertEqual(stored_event_spans(stored, self.rows), [])
        chapter, = episode['metadata']['chapter_plan']
        self.assertNotIn(self.anchor, [q['text'] for q in chapter.get('source_dialogue_quotes', [])])
        self.assertNotIn(self.anchor, chapter.get('retained_source_text', ''))
        self.assertEqual(chapter['source_ranges'], [{'start_sec': 301, 'end_sec': 303}])

    def test_empty_draft_can_be_reconsidered_from_quote_in_a_distant_scene(self):
        manifest = self.produce_dialogue(initially_empty=True)
        review, = self.empty_reviews
        self.assertIn(self.anchor, review)
        self.assertIn(self.context, review)
        self.assertNotIn(self.rows[1]['text'], review)
        episode, = manifest['episodes']
        self.assertEqual([c['source_start_sec'] for c in episode['timeline']], [10, 301])

    def test_distant_neighbouring_transcript_ids_do_not_confirm_a_continuous_scene(self):
        rows = [self.rows[0], self.rows[-1]]
        citations = [dict(source_id=f'u{i}', quote_offset=0, quote=row['text'], utterance_id=i,
                          modality='speech',role='context' if i else 'anchor',reason='방송 회선 복구')
                     for i,row in enumerate(rows)]
        citations[1].update(linked_anchor_source_id='u0',linked_anchor_quote_offset=0,linked_anchor_quote=self.anchor)
        proposed = [{'summary':'같은 사건으로 추정', 'ranges':[{'first':0,'last':1}]}]
        add_sound_dialogue_proposals(proposed, {'c':{'citations':citations,'uncertainty':'소리 미확정'}}, rows)
        wide, grounded = proposed
        self.assertNotIn('sound_lead_ids', wide)
        self.assertEqual([(s['first'],s['last']) for s in grounded['ranges']], [(0,0),(1,1)])
