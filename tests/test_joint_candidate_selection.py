import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from backend.local_ai import (ModelInputTooLarge, connect_mixed_visual_candidates,
                              select_joint_dialogue_and_visual, joint_source_audio,
                              _AudioContextIndex, _chapter_playback_spans, sampled_audio_context,
                              review_edited_story)
from tests.test_mixed_longform import example


class JointCandidateSelectionTest(unittest.TestCase):
    def setUp(self):
        self.manifest, self.frames, _, self.visual = example()
        self.rows = [{'start_sec': 4, 'end_sec': 5, 'text': '상황 설명'},
                     {'start_sec': 5, 'end_sec': 6, 'text': '후속 반응'}]
        self.story = {'summary': '주제', 'context': '맥락', 'ranges': [{'first': 0, 'last': 1}],
                      'chapter_plan': [{'evidence_id': 'e0', 'summary': '전개',
                                        'ranges': [{'first': 0, 'last': 1}]}]}
        self.edited = {**self.story, 'ranges': [{'first': 0, 'last': 0}],
                       'edit_decisions': [{'first': 0, 'last': 0, 'action': 'KEEP', 'reason': '설명'},
                                          {'first': 1, 'last': 1, 'action': 'REMOVE', 'reason': '초안'}]}
        self.proposal = {'speech': [{'id': '0', 'action': 'KEEP', 'reason': '설명'},
                                    {'id': '1', 'action': 'KEEP', 'reason': '화면과 반응의 맥락'}],
                         'visual': [{'id': 'c1', 'action': 'REMOVE', 'reason': '주제와 관계 불명'},
                                    {'id': 'c2', 'action': 'KEEP', 'reason': '주제 상황 관찰'}]}

    def test_joint_review_can_restore_speech_and_select_visual_hypotheses(self):
        self.rows[0].update(speaker_tag='SPEAKER_1',track_index=2,confidence=.7)
        def model(_model, _instruction, data, **_kwargs):
            if 'proposed_selection' in data:
                self.assertEqual(data['proposed_selection'], self.proposal)
                return {'decision': 'APPROVE', 'reason': '두 근거의 관계 검토'}
            self.assertEqual([x['id'] for x in data['speech_candidates']], ['0', '1'])
            self.assertEqual(data['speech_candidates'][0]['speaker_tag'],'SPEAKER_1')
            self.assertEqual(data['speech_candidates'][0]['track_index'],2)
            self.assertNotIn('speaker_tag',data['speech_candidates'][1])
            self.assertEqual([x['candidate_id'] for x in data['visual_candidates']], ['c1', 'c2'])
            return self.proposal
        with patch('backend.local_ai.chat', side_effect=model):
            result = select_joint_dialogue_and_visual('model', self.story, self.edited, self.rows,
                                                      self.visual, self.frames)
        self.assertEqual([(x['first'], x['last']) for x in result['ranges']], [(0, 1)])
        self.assertEqual(result['joint_candidate_selection']['visual_candidate_ids'], ['c2'])
        self.assertEqual(result['chapter_plan'][0]['ranges'][0]['last'], 1)

    def test_sound_is_scoped_to_each_speech_and_visual_sample_and_sent_to_both_reviews(self):
        audio=[{'modality':'AUDIO','kind':'AUDIO_TEXT_SIMILARITY','start_sec':4.2,'end_sec':4.8,
                'track_index':2,'payload':{'description':'가능한 웃음','score':.1}},
               {'modality':'AUDIO','kind':'AUDIO_COVERAGE_GAP','start_sec':1,'end_sec':2,
                'track_index':1,'payload':{'reason':'분석 누락'}},
               {'modality':'AUDIO','kind':'AUDIO_TEXT_SIMILARITY','start_sec':50,'end_sec':51,
                'track_index':0,'payload':{'description':'다른 시간'}}]
        relevant=joint_source_audio(self.story,self.rows,self.visual,self.frames,audio)
        self.assertEqual([(item['start_sec'],item['track_index']) for item in relevant],[(1,1),(4.2,2)])
        calls=[]
        def model(_model,instruction,data,**_kwargs):
            calls.append(data)
            self.assertIn('silence',instruction.lower())
            self.assertEqual(data['speech_candidates'][0]['audio_observations'][0]['track_index'],2)
            self.assertNotIn('audio_observations',data['speech_candidates'][1])
            frame=data['visual_candidates'][0]['sampled_frames'][0]
            self.assertEqual(frame['audio_observations'][0]['kind'],'AUDIO_COVERAGE_GAP')
            self.assertNotIn('audio_observations',data['visual_candidates'][1]['sampled_frames'][0])
            self.assertNotIn('다른 시간',json.dumps(data,ensure_ascii=False))
            return ({'decision':'APPROVE','reason':'검토'} if 'proposed_selection' in data else self.proposal)
        with patch('backend.local_ai.chat',side_effect=model):
            result=select_joint_dialogue_and_visual('model',self.story,self.edited,self.rows,
                self.visual,self.frames,audio_observations=audio)
        self.assertEqual(len(calls),2)
        self.assertTrue(result['joint_candidate_selection']['audio_context_used'])

    def test_many_audio_observations_split_without_losing_any_source_window(self):
        story={**self.story,'ranges':[{'first':0,'last':0}],
               'chapter_plan':[{'evidence_id':'e0','summary':'전개','ranges':[{'first':0,'last':0}]}]}
        visual={'events':self.visual['events'][:1],'candidates':self.visual['candidates'][:1]}
        visual['events'][0]['mentions']=visual['events'][0]['mentions'][:1]
        audio=[{'modality':'AUDIO','kind':'AUDIO_TEXT_SIMILARITY','start_sec':4,'end_sec':5,
                'track_index':track,'payload':{'label':str(track)}} for track in range(3)]
        seen=[]
        def model(_model,_instruction,data,**_kwargs):
            if 'proposed_selection' in data:return {'decision':'APPROVE','reason':'검토'}
            observations=data['speech_candidates'][0].get('audio_observations',[])
            if len(observations)>1:raise ModelInputTooLarge('한도 초과')
            seen.extend(item['track_index'] for item in observations)
            return {'speech':[{'id':'0','action':'KEEP','reason':'대사'}],
                    'visual':[{'id':'c1','action':'KEEP','reason':'화면'}]}
        with patch('backend.local_ai.chat',side_effect=model):
            result=select_joint_dialogue_and_visual('model',story,self.edited,self.rows,visual,self.frames,
                                                     audio_observations=audio)
        self.assertEqual(seen,[0,1,2])
        self.assertEqual(result['joint_candidate_selection']['scope'],'partial')
        self.assertTrue(result['joint_candidate_selection']['audio_context_used'])

    def test_audio_interval_index_matches_source_overlap_including_long_windows(self):
        audio=[{'modality':'AUDIO','kind':'SIGNAL_WINDOW','start_sec':start,'end_sec':end,
                'track_index':index,'payload':{}} for index,(start,end) in enumerate(
                    [(10,12),(0,50),(1,2),(4,5),(5,6),(100,101)])]
        index=_AudioContextIndex(audio)
        for start,end in ((0,1),(1,2),(2,4),(4,5),(5,6),(11,12),(50,100),(100,101)):
            expected=sampled_audio_context(audio,start,end)
            self.assertEqual(sorted(item['track_index'] for item in index.overlapping(start,end)),
                             sorted(item['track_index'] for item in expected))

    def test_one_sound_per_modality_can_be_split_without_discarding_either(self):
        story={**self.story,'ranges':[{'first':0,'last':0}],
               'chapter_plan':[{'evidence_id':'e0','summary':'전개','ranges':[{'first':0,'last':0}]}]}
        visual=copy.deepcopy(self.visual);visual['events']=visual['events'][:1]
        visual['events'][0]['mentions']=visual['events'][0]['mentions'][:1]
        visual['candidates']=visual['candidates'][:1]
        audio=[{'modality':'AUDIO','kind':'SIGNAL_WINDOW','start_sec':start,'end_sec':end,
                'track_index':track,'payload':{}} for start,end,track in [(1,2,1),(4,5,2)]]
        seen=[]
        def model(_model,_instruction,data,**_kwargs):
            if 'proposed_selection' in data:return {'decision':'APPROVE','reason':'검토'}
            spoken=data['speech_candidates'][0].get('audio_observations',[])
            shown=data['visual_candidates'][0]['sampled_frames'][0].get('audio_observations',[])
            if spoken and shown:raise ModelInputTooLarge('한도 초과')
            seen.extend(item['track_index'] for item in spoken+shown)
            return {'speech':[{'id':'0','action':'KEEP','reason':'대사'}],
                    'visual':[{'id':'c1','action':'KEEP','reason':'화면'}]}
        with patch('backend.local_ai.chat',side_effect=model):
            result=select_joint_dialogue_and_visual('model',story,self.edited,self.rows,visual,self.frames,
                                                     audio_observations=audio)
        self.assertEqual(sorted(seen),[1,2])
        self.assertEqual(result['joint_candidate_selection']['scope'],'partial')

    def test_sound_change_rechecks_joint_batch_without_reusing_old_result(self):
        def sound(label):return [{'modality':'AUDIO','kind':'AUDIO_TEXT_SIMILARITY','start_sec':4,'end_sec':5,
                                  'track_index':0,'payload':{'label':label}}]
        def model(_model,_instruction,data,**_kwargs):
            return ({'decision':'APPROVE','reason':'검토'} if 'proposed_selection' in data else self.proposal)
        with tempfile.TemporaryDirectory() as directory,patch('backend.local_ai.chat',side_effect=model) as chat:
            checkpoint=Path(directory)/'joint.json'
            for label in ('첫 소리','첫 소리','다른 소리'):
                result=select_joint_dialogue_and_visual('model',self.story,self.edited,self.rows,self.visual,self.frames,
                    audio_observations=sound(label),checkpoint=checkpoint)
                self.assertEqual(result['joint_candidate_selection']['decision'],'APPROVE')
        self.assertEqual(chat.call_count,4)

    def test_rejection_and_input_limit_preserve_previous_edit(self):
        for replies in ([self.proposal, {'decision': 'REJECT', 'reason': '맥락 누락'}],
                        ModelInputTooLarge('한도 초과')):
            with self.subTest(replies=replies), patch('backend.local_ai.chat', side_effect=replies):
                result = select_joint_dialogue_and_visual('model', self.story, self.edited, self.rows,
                                                          self.visual, self.frames)
            self.assertEqual(result['ranges'], self.edited['ranges'])
            self.assertNotIn('visual_candidate_ids', result['joint_candidate_selection'])

    def test_model_limit_splits_joint_comparison_and_retains_conflicting_evidence(self):
        calls=[]
        def model(_model,_instruction,data,**_kwargs):
            if 'proposed_selection' in data:
                return {'decision':'APPROVE','reason':'이 묶음의 근거 검토'}
            speech=data['speech_candidates'];visual=data['visual_candidates']
            if len(speech)>1 or len(visual)>1:raise ModelInputTooLarge('한도 초과')
            calls.append((speech[0]['id'],visual[0]['candidate_id']))
            return {'speech':[{'id':speech[0]['id'],'action':'KEEP','reason':'문맥'}],
                    'visual':[{'id':visual[0]['candidate_id'],
                        'action':'KEEP' if speech[0]['id']=='0' else 'REMOVE','reason':'부분 판단'}]}
        with patch('backend.local_ai.chat',side_effect=model):
            result=select_joint_dialogue_and_visual('model',self.story,self.edited,self.rows,self.visual,self.frames)
        self.assertEqual(set(calls),{('0','c1'),('0','c2'),('1','c1'),('1','c2')})
        self.assertEqual(result['joint_candidate_selection']['scope'],'partial')
        self.assertEqual(set(result['joint_candidate_selection']['visual_candidate_ids']),{'c1','c2'})
        self.assertTrue(all(item['action']=='KEEP' for item in result['joint_candidate_selection']['visual']))

    def test_a_rejected_split_keeps_the_original_edit_and_visual_candidates(self):
        def model(_model,_instruction,data,**_kwargs):
            if 'proposed_selection' in data:
                return {'decision':'REJECT','reason':'일부 맥락을 확인할 수 없음'}
            speech=data['speech_candidates'];visual=data['visual_candidates']
            if len(speech)>1:raise ValueError('모델 응답이 길이 한도에서 잘렸습니다.')
            return {'speech':[{'id':speech[0]['id'],'action':'REMOVE','reason':'판단'}],
                    'visual':[{'id':x['candidate_id'],'action':'REMOVE','reason':'판단'} for x in visual]}
        with patch('backend.local_ai.chat',side_effect=model):
            result=select_joint_dialogue_and_visual('model',self.story,self.edited,self.rows,self.visual,self.frames)
        self.assertEqual(result['ranges'],self.edited['ranges'])
        self.assertEqual(result['joint_candidate_selection']['scope'],'partial')
        self.assertEqual(result['joint_candidate_selection']['decision'],'REJECT')
        self.assertNotIn('visual_candidate_ids',result['joint_candidate_selection'])

    def test_approved_split_batches_are_reused_after_a_later_failure(self):
        calls=[]; fail=[True]; progress=[]
        def model(_model,_instruction,data,**_kwargs):
            if 'proposed_selection' in data:return {'decision':'APPROVE','reason':'근거 검토'}
            speech=data['speech_candidates'];visual=data['visual_candidates']
            if len(speech)>1 or len(visual)>1:raise ModelInputTooLarge('한도 초과')
            pair=(speech[0]['id'],visual[0]['candidate_id']);calls.append(pair)
            if pair==('1','c1') and fail[0]:
                fail[0]=False;raise OSError('일시 오류')
            return {'speech':[{'id':pair[0],'action':'KEEP','reason':'대사'}],
                    'visual':[{'id':pair[1],'action':'KEEP','reason':'화면'}]}
        with tempfile.TemporaryDirectory() as directory,patch('backend.local_ai.chat',side_effect=model):
            checkpoint=Path(directory)/'joint.json'
            first=select_joint_dialogue_and_visual('model',self.story,self.edited,self.rows,self.visual,self.frames,
                                                   checkpoint=checkpoint)
            second=select_joint_dialogue_and_visual('model',self.story,self.edited,self.rows,self.visual,self.frames,
                                                    checkpoint=checkpoint,progress=lambda count,reused:progress.append((count,reused)))
        self.assertEqual(first['joint_candidate_selection']['decision'],'UNCERTAIN')
        self.assertEqual(second['joint_candidate_selection']['decision'],'APPROVE')
        self.assertEqual(calls.count(('0','c1')),1)
        self.assertEqual(calls.count(('0','c2')),1)
        self.assertEqual(calls.count(('1','c1')),2)
        self.assertEqual(progress[0],(1,True))
        self.assertEqual(progress[-1][0],4)

    def test_single_large_visual_candidate_splits_its_frames_without_changing_id(self):
        visual={'events':self.visual['events'][:1],'candidates':self.visual['candidates'][:1]}
        story={**self.story,'ranges':[{'first':0,'last':0}],
               'chapter_plan':[{'evidence_id':'e0','summary':'전개','ranges':[{'first':0,'last':0}]}]}
        edited={**self.edited,'ranges':[{'first':0,'last':0}]}
        seen=[]
        def model(_model,_instruction,data,**_kwargs):
            if 'proposed_selection' in data:return {'decision':'APPROVE','reason':'검토'}
            candidate=data['visual_candidates'][0]
            if len(candidate['sampled_frames'])>1:raise ModelInputTooLarge('한도 초과')
            seen.append((candidate['candidate_id'],candidate['sampled_frames'][0]['source_time_sec']))
            return {'speech':[{'id':'0','action':'KEEP','reason':'대사'}],
                    'visual':[{'id':'c1','action':'KEEP','reason':'화면'}]}
        with patch('backend.local_ai.chat',side_effect=model):
            result=select_joint_dialogue_and_visual('model',story,edited,self.rows,visual,self.frames)
        self.assertEqual(seen,[('c1',1),('c1',3)])
        self.assertEqual(result['joint_candidate_selection']['visual_candidate_ids'],['c1'])
        self.assertEqual(result['joint_candidate_selection']['scope'],'partial')

    def test_joint_selection_preserves_intentional_replay_and_chapter_occurrences(self):
        spans=[{'first':0,'last':0},{'first':1,'last':1},{'first':0,'last':0}]
        story={**self.story,'ranges':spans,'chapter_plan':[
            {'evidence_id':str(i),'summary':'장','ranges':[span]} for i,span in enumerate(spans)]}
        proposal={**self.proposal,'speech':[{'id':item,'action':'KEEP','reason':'등장'}
                                            for item in ('0@0','1','0@1')]}
        def model(_model,_instruction,data,**_kwargs):
            return ({'decision':'APPROVE','reason':'검토'} if 'proposed_selection' in data else proposal)
        with patch('backend.local_ai.chat',side_effect=model):
            result=select_joint_dialogue_and_visual('model',story,self.edited,self.rows,self.visual,self.frames)
        self.assertEqual([(item['first'],item['last']) for item in result['ranges']],[(0,0),(1,1),(0,0)])
        self.assertEqual([len(ch['ranges']) for ch in result['chapter_plan']],[1,1,1])
        self.assertEqual([ch['ranges'][0]['first'] for ch in result['chapter_plan']],[0,1,0])

    def test_joint_selection_can_remove_only_one_replay_without_changing_other_occurrences(self):
        spans=[{'first':0,'last':0},{'first':1,'last':1},{'first':0,'last':0}]
        story={**self.story,'ranges':spans,'chapter_plan':[
            {'evidence_id':str(i),'summary':'장','ranges':[span]} for i,span in enumerate(spans)]}
        proposal={**self.proposal,'speech':[{'id':'0@0','action':'KEEP','reason':'처음 등장'},
            {'id':'1','action':'KEEP','reason':'후속'}, {'id':'0@1','action':'REMOVE','reason':'반복 불필요'}]}
        seen=[]
        def model(_model,_instruction,data,**_kwargs):
            if 'proposed_selection' in data:return {'decision':'APPROVE','reason':'함께 검토'}
            seen.extend((item['id'],item['source_id'],item['playback_position'])
                        for item in data['speech_candidates'])
            return proposal
        with patch('backend.local_ai.chat',side_effect=model):
            result=select_joint_dialogue_and_visual('model',story,self.edited,self.rows,self.visual,self.frames)
        self.assertEqual(seen,[('0@0',0,1),('1',1,2),('0@1',0,3)])
        self.assertEqual([(span['first'],span['last']) for span in result['ranges']],[(0,0),(1,1)])
        self.assertEqual([item['evidence_id'] for item in result['chapter_plan']],['0','1'])
        self.assertEqual(result['joint_candidate_selection']['visual_candidate_ids'],['c2'])
        self.assertEqual(result['edit_decisions'][0]['action'],'KEEP')
        self.assertEqual([[(s['first'],s['last']) for s in chapter] for chapter in
                          _chapter_playback_spans(result['chapter_plan'],result['ranges'])],
                         [[(0,0)],[(1,1)]])
        def final_model(_model,_instruction,data,**_kwargs):
            if 'selected_dialogue' in data:
                return {'decision':'APPROVE','reason':'확인','keep_cut_ids':[0],
                        'anchor_cut_ids':[0],'supported_summary':data['selected_dialogue'][0]['text']}
            return {'decision':'APPROVE','reason':'연결','title':'주제','context':'맥락',
                    'chapters':{str(i):{'role':'장','connection':'연결'} for i in range(2)}}
        with patch('backend.local_ai.chat',side_effect=final_model), \
             patch('backend.local_ai.review_longform_plan',return_value={'approved':True,'reason':'확인'}):
            reviewed=review_edited_story('model',{**result,'composition_mode':'longform'},self.rows)
        self.assertEqual([(span['first'],span['last']) for span in reviewed['kept_ranges']],[(0,0),(1,1)])

    def test_joint_selection_holds_ambiguous_chapter_replay_without_model_calls(self):
        story={**self.story,'ranges':[{'first':0,'last':0},{'first':0,'last':0}],
            'chapter_plan':[{'evidence_id':'e0','summary':'장','ranges':[{'first':0,'last':0}]}]}
        with patch('backend.local_ai.chat') as model:
            result=select_joint_dialogue_and_visual('model',story,self.edited,self.rows,self.visual,self.frames)
        self.assertEqual(result['ranges'],self.edited['ranges'])
        self.assertEqual(result['joint_candidate_selection']['decision'],'UNCERTAIN')
        model.assert_not_called()

    def test_split_joint_selection_preserves_replay_audio_and_per_occurrence_decisions(self):
        spans=[{'first':0,'last':0},{'first':1,'last':1},{'first':0,'last':0}]
        story={**self.story,'ranges':spans,'chapter_plan':[
            {'evidence_id':str(i),'summary':'장','ranges':[span]} for i,span in enumerate(spans)]}
        visual=copy.deepcopy(self.visual);visual['events']=visual['events'][:1]
        visual['events'][0]['mentions']=visual['events'][0]['mentions'][:1]
        visual['candidates']=visual['candidates'][:1]
        audio=[{'modality':'AUDIO','kind':'AUDIO_COVERAGE_GAP','start_sec':4,'end_sec':5,
                'track_index':3,'payload':{'reason':'분석 누락'}}]
        seen=[]
        def model(_model,_instruction,data,**_kwargs):
            if 'proposed_selection' in data:return {'decision':'APPROVE','reason':'검토'}
            candidates=data['speech_candidates']
            if len(candidates)>1:raise ModelInputTooLarge('한도')
            item=candidates[0];seen.append((item['id'],item['source_id'],
                [a['track_index'] for a in item.get('audio_observations',[])]))
            return {'speech':[{'id':item['id'],'action':'REMOVE' if item['id']=='0@1' else 'KEEP',
                               'reason':'등장별 선택'}],
                    'visual':[{'id':'c1','action':'KEEP','reason':'화면'}]}
        with patch('backend.local_ai.chat',side_effect=model):
            result=select_joint_dialogue_and_visual('model',story,self.edited,self.rows,visual,self.frames,
                                                     audio_observations=audio)
        self.assertEqual(seen,[('0@0',0,[3]),('1',1,[]),('0@1',0,[3])])
        self.assertEqual([(span['first'],span['last']) for span in result['ranges']],[(0,0),(1,1)])
        self.assertEqual(result['joint_candidate_selection']['scope'],'partial')

    def test_omitted_candidate_cannot_be_accepted(self):
        proposal = copy.deepcopy(self.proposal)
        proposal['visual'].pop()
        with patch('backend.local_ai.chat', return_value=proposal):
            result = select_joint_dialogue_and_visual('model', self.story, self.edited, self.rows,
                                                      self.visual, self.frames)
        self.assertEqual(result['joint_candidate_selection']['decision'], 'UNCERTAIN')
        self.assertEqual(result['ranges'], self.edited['ranges'])

    def test_only_joint_selected_visual_candidates_reach_insertion_review(self):
        episode = self.manifest['episodes'][0]
        episode['metadata']['joint_candidate_selection'] = {
            'decision': 'APPROVE', 'visual_candidate_ids': ['c2']}
        def model(_model, _instruction, data, **_kwargs):
            self.assertEqual([x['candidate_id'] for x in data['visual_candidates']], ['c2'])
            if 'placements' in data:
                return {'decision': 'APPROVE', 'reason': '화면 관계 검토'}
            return {'placements': [{'candidate_id': 'c2', 'start_frame': '2', 'end_frame': '3',
                                    'before_cut': 1, 'role': '화면', 'connection': '주제'}]}
        with patch('backend.local_ai.chat', side_effect=model):
            connect_mixed_visual_candidates('model', self.manifest, self.frames, self.rows, self.visual)
        self.assertEqual(episode['candidate_ids'], ['c2'])


if __name__ == '__main__':
    unittest.main()
