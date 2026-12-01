import copy
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from backend.database import Database
from backend.local_ai import (add_sound_dialogue_proposals, build_manifest,
                              compare_mixed_candidate_hypotheses, connect_mixed_visual_candidates)
from backend.mixed_sound_grounding import record_mixed_sound_context
from backend.sound_grounding import find_sound_support


class MixedSoundGroundingTest(unittest.TestCase):
    def source(self, *, visual_anchor=False, within_speech=False, review='APPROVE', cited_frame=0):
        rows = [{'start_sec':100, 'end_sec':103, 'text':'예비 회선으로 복구했어요'}]
        times = (101,102) if within_speech else (20,22)
        frames = [{'source_time_sec':t, 'visible':label, 'uncertain':'원인 미확인'}
                  for t,label in zip(times, ('회선 끊김 표시','연결 대기 표시'))]
        at = times[cited_frame] if visual_anchor else rows[0]['start_sec']
        raw = {'events':[{'event_id':'measure','summary':'경보 추정','evidence_basis':'sound_similarity_windows',
                          'mentions':[{'start_sec':at,'end_sec':at + 1,'role':'소리 관찰'}]}],
               'candidates':[{'candidate_id':'sound','summary':'경보 추정','event_ids':['measure'],
                              'decision':'HOLD','decision_reason':'유사 소리','independence_score':.3}]}
        visual = {'events':[{'event_id':'screen','summary':'연결 상태 표시','evidence_basis':'sampled_frame_instants',
                             'mentions':[{'start_sec':t,'end_sec':t+.001,'role':'관찰 화면'} for t in times]}],
                  'candidates':[{'candidate_id':'status','event_ids':['screen'],'summary':'연결 상태 표시',
                                 'independence_score':.6,'decision_reason':'화면 발견','decision':'HOLD'}]}
        def cite(instruction, payload, *, schema):
            use_frame = (payload['phase'] == 'anchor') == visual_anchor
            want = f'f{cited_frame}' if use_frame else 'u0'
            return {'citations':[{'hint_id':payload['hints'][0]['hint_id'], 'source_id':s['source_id'],
                                  'quote':s['text'],'reason':'공통으로 언급한 회선'}
                                 for s in payload['sources'] if s['source_id'] == want]}
        support = find_sound_support(raw, rows, frames, cite)
        self.assertIn('sound',support)
        proposed = [{'summary':'회선 복구','ranges':[{'first':0,'last':0,'reason':'복구 발언'}]}]
        add_sound_dialogue_proposals(proposed,support,rows)
        story = {**proposed[0],'reason':'연결 상태를 확인','context':'회선 복구','independence_score':.6,
                 'chapter_plan':[{'evidence_id':'e0','ranges':proposed[0]['ranges']}]}
        manifest = build_manifest([story], rows)
        for field in ('events','candidates'):
            manifest[field].extend(raw[field]+visual[field])
        with patch('backend.local_ai.chat', return_value={'links':[{
                'speech_id':'0','visual_id':'status','reason':'복구 상황'}]}):
            links = compare_mixed_candidate_hypotheses('model',proposed,rows,visual,frames)['links']
        proposed[0]['mixed_visual_hypotheses'] = links

        def choose(model,instruction,payload,**kwargs):
            if 'placements' in payload:
                return {'decision':review,'reason':'표시와 회선 발언을 비교'}
            return {'placements':[{'candidate_id':'status','start_frame':'0',
                                   'end_frame':'0' if within_speech else '1',
                                   'before_cut':0,'role':'연결 상태','connection':'후속 복구 발언'}]}
        with patch('backend.local_ai.chat',side_effect=choose):
            connect_mixed_visual_candidates('model',manifest,frames,rows,visual)
        return manifest,[story],proposed,support,rows

    def test_approved_insertion_and_speech_survive_recomposition_under_new_ids(self):
        args = self.source()
        manifest = args[0]
        self.assertEqual(record_mixed_sound_context(*args),{'sound'})
        episode, = manifest['episodes']
        record, = episode['metadata']['sound_grounding']
        self.assertEqual((record['frame_times'],record['related_event_ids']),([20],['measure']))
        self.assertEqual(record['source_ranges'],[{'start_sec':100,'end_sec':103,'text':'예비 회선으로 복구했어요'}])
        manifest['candidates'] = [c for c in manifest['candidates'] if c['candidate_id']!='sound']
        with tempfile.TemporaryDirectory() as directory:
            db = Database(Path(directory)/'project.db')
            project = db.create_project({'file_path':'broadcast.mkv'})['project_id']
            db.import_analysis(project,manifest)
            new = copy.deepcopy(manifest)
            new['episodes'][0]['episode_id'] = 'recomposed'
            db.import_analysis(project,new,append=True,remap_composed_conflicts=True)
            result = db.get_episode('recomposed')
            copied, = result['metadata']['sound_grounding']
            self.assertNotEqual(copied['candidate_id'],record['candidate_id'])
            self.assertIn(copied['candidate_id'],result['candidate_ids'])
            measurement, = copied['related_event_ids']
            self.assertNotEqual(measurement,'measure')
            source_event, = [e for e in db.analysis_input(project)['events'] if e['event_id']==measurement]
            self.assertEqual(source_event['evidence_basis'],'sound_similarity_windows')
            cut, _ = db.get_timeline('recomposed')
            db.apply_pacing_decisions(project,[{'episode_id':'recomposed','sequence_order':cut['sequence_order'],
                                                'pacing_mode':'CUT','reason':'근거 화면 삭제'}])
            self.assertNotIn('sound_grounding',db.get_episode('recomposed')['metadata'])
            self.assertEqual(db.get_episode(episode['episode_id'])['metadata']['sound_grounding'],[record])

    def test_visual_anchor_requires_same_compared_candidate_and_exclusive_frame(self):
        args = self.source(visual_anchor=True)
        manifest, _, proposed, _, _ = args
        prior = copy.deepcopy(proposed[0]['mixed_visual_hypotheses'])
        proposed[0]['mixed_visual_hypotheses'][0]['visual_id'] = 'other'
        self.assertFalse(record_mixed_sound_context(*args))
        proposed[0]['mixed_visual_hypotheses'] = prior
        self.assertEqual(record_mixed_sound_context(*args),{'sound'})
        self.assertEqual(manifest['episodes'][0]['metadata']['sound_grounding'][0]['anchor_frame_times'],[20])
        outside = self.source(visual_anchor=True,cited_frame=1)
        self.assertFalse(record_mixed_sound_context(*outside))
        self.assertNotIn('sound_grounding',outside[0]['episodes'][0]['metadata'])

    def test_support_inside_a_speech_cut_requires_its_own_independent_review(self):
        approved = self.source(within_speech=True)
        episode, = approved[0]['episodes']
        self.assertEqual(len(episode['timeline']),1)
        self.assertEqual(episode['metadata']['mixed_visual_support_review']['decision'],'APPROVE')
        self.assertEqual(record_mixed_sound_context(*approved),{'sound'})
        record, = episode['metadata']['sound_grounding']
        self.assertEqual(record['frame_times'],[101])
        self.assertEqual(record['candidate_id'],episode['candidate_ids'][0])
        for verdict in ('UNCERTAIN','REJECT'):
            with self.subTest(verdict=verdict):
                denied = self.source(within_speech=True,review=verdict)
                self.assertFalse(record_mixed_sound_context(*denied))

    def test_shared_time_does_not_override_wrong_wording_or_missing_selected_chapter(self):
        for alteration in ('link','uncertainty','chapter'):
            with self.subTest(alteration=alteration):
                args = self.source()
                _,story,_,support,_ = args
                citation, = [c for c in support['sound']['citations'] if c['role']=='context']
                if alteration == 'link':
                    citation['linked_anchor_quote'] = '다른 회선 발언'
                elif alteration == 'uncertainty':
                    citation['uncertain'] = '서로 다른 관찰'
                else:
                    story[0]['chapter_plan'][0]['evidence_id'] = 'e1'
                self.assertFalse(record_mixed_sound_context(*args))
