import copy
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from backend.local_ai import compare_mixed_candidate_hypotheses, ModelInputTooLarge, produce, select_evidence


class MixedCandidateComparisonTest(unittest.TestCase):
    def setUp(self):
        self.rows=[{'start_sec':1,'end_sec':3,'text':'준비'},
                   {'start_sec':90,'end_sec':93,'text':'해결'}]
        self.proposed=[{'summary':'준비','ranges':[{'first':0,'last':0}]},
                       {'summary':'해결','ranges':[{'first':1,'last':1}]}]
        self.frames=[{'source_time_sec':45,'visible':'준비한 물건','uncertain':'동작 미확인'},
                     {'source_time_sec':120,'visible':'완성된 화면','uncertain':'원인 미확인'}]
        self.visual={'events':[{'event_id':'v1','mentions':[{'start_sec':45}]},
                               {'event_id':'v2','mentions':[{'start_sec':120}]}],
                     'candidates':[{'candidate_id':'c1','event_ids':['v1'],'summary':'물건'},
                                   {'candidate_id':'c2','event_ids':['v2'],'summary':'완성'}]}

    def test_distant_relationship_is_hypothesis_without_invented_cut(self):
        original=copy.deepcopy((self.proposed,self.rows,self.visual,self.frames))
        response={'links':[{'speech_id':'0','visual_id':'c2','reason':'준비한 것의 결과일 가능성'}]}
        with patch('backend.local_ai.chat',return_value=response) as call:
            comparison=compare_mixed_candidate_hypotheses('model',self.proposed,self.rows,self.visual,self.frames)
        self.assertEqual(comparison['scope'],'complete')
        link=comparison['links'][0]
        self.assertEqual(link['visual_candidate']['frames'][0]['source_time_sec'],120)
        self.assertNotIn('timeline',link)
        self.assertIn('not approved footage',call.call_args.args[1])
        self.assertEqual(original,(self.proposed,self.rows,self.visual,self.frames))

    def test_comparison_preserves_actual_speaker_track_and_confidence(self):
        self.rows[0].update(speaker_tag='화자 A',track_index=1,confidence=.7)
        with patch('backend.local_ai.chat',return_value={'links':[]}) as call:
            compare_mixed_candidate_hypotheses('model',self.proposed,self.rows,self.visual,self.frames)
        first=call.call_args.args[2]['speech_candidates'][0]['transcript'][0]
        self.assertEqual((first['speaker_tag'],first['track_index'],first['confidence']),('화자 A',1,.7))
        second=call.call_args.args[2]['speech_candidates'][1]['transcript'][0]
        self.assertNotIn('speaker_tag',second)
        self.assertNotIn('track_index',second)

    def test_split_checks_every_pair_and_resumes_saved_batches(self):
        calls=[];fail=[True]
        def model(_model,_instruction,data,**_kwargs):
            speech=data['speech_candidates'];visual=data['visual_candidates']
            if len(speech)>1 or len(visual)>1:raise ModelInputTooLarge('large')
            pair=(speech[0]['speech_id'],visual[0]['visual_id']);calls.append(pair)
            if pair==('0','c2') and fail[0]:fail[0]=False;raise OSError('interrupted')
            return {'links':[{'speech_id':pair[0],'visual_id':pair[1],'reason':'가능한 관련성'}]}
        with tempfile.TemporaryDirectory() as directory,patch('backend.local_ai.chat',side_effect=model):
            checkpoint=Path(directory)/'comparison.json'
            with self.assertRaises(OSError):
                compare_mixed_candidate_hypotheses('model',self.proposed,self.rows,self.visual,self.frames,checkpoint=checkpoint)
            calls.clear()
            result=compare_mixed_candidate_hypotheses('model',self.proposed,self.rows,self.visual,self.frames,checkpoint=checkpoint)
        self.assertEqual(result['scope'],'partial')
        self.assertNotIn(('0','c1'),calls)
        self.assertEqual({(link['speech_id'],link['visual_id']) for link in result['links']},
                         {('0','c1'),('0','c2'),('1','c1'),('1','c2')})

    def test_oversized_single_candidate_splits_utterances_and_frames_without_fabricating_ranges(self):
        proposal={'summary':'준비와 결과','ranges':[{'first':0,'last':1}]}
        visual={'events':[{'event_id':'v','mentions':[{'start_sec':45},{'start_sec':120}]}],
                'candidates':[{'candidate_id':'c','event_ids':['v'],'summary':'화면 후보'}]}
        seen=[]
        def model(_model,_instruction,data,**_kwargs):
            speech=data['speech_candidates'][0];frames=data['visual_candidates'][0]['frames']
            if len(speech['transcript'])>1 or len(frames)>1:raise ModelInputTooLarge('large')
            seen.append((speech['transcript'][0]['transcript_id'],frames[0]['source_time_sec']))
            return {'links':[{'speech_id':speech['speech_id'],'visual_id':'c','reason':'가능한 관련성'}]}
        with patch('backend.local_ai.chat',side_effect=model):
            result=compare_mixed_candidate_hypotheses('model',[proposal],self.rows,visual,self.frames)
        self.assertEqual(set(seen),{(0,45),(0,120),(1,45),(1,120)})
        self.assertEqual(result['scope'],'partial')
        self.assertEqual(len(result['links']),1)
        self.assertNotIn('timeline',result['links'][0])

    def test_unknown_candidate_is_not_accepted(self):
        for bad in ('not-supplied',[]):
            with self.subTest(bad=bad),patch('backend.local_ai.chat',return_value={
                    'links':[{'speech_id':'0','visual_id':bad,'reason':'가능성'}]}):
                with self.assertRaises(ValueError):
                    compare_mixed_candidate_hypotheses('model',self.proposed,self.rows,self.visual,self.frames)

    def test_visual_hypotheses_guide_topic_selection_but_are_not_chapter_evidence(self):
        proposal={**self.proposed[0],'reason':'대사','context':'준비','independence_score':.5,
                  'mixed_visual_hypotheses':[{'visual_id':'c2','relationship_hypothesis':'관련 가능성',
                    'visual_candidate':{'summary':'나중 화면','frames':[self.frames[1]]}}]}
        answer={'videos':[{'summary':'준비 이야기','context':'준비','reason':'대사에 근거',
            'independence_score':.5,'chapters':[{'evidence_id':'e0','role':'준비 설명','connection':'시작'}]}]}
        with patch('backend.local_ai.chat',return_value=answer) as model, \
             patch('backend.local_ai.review_longform_plan',return_value={'approved':True,'reason':'근거 확인'}) as review:
            result=select_evidence('model',[proposal],[],longform=True,rows=self.rows)
        self.assertIn('mixed_visual_hypotheses',model.call_args.args[2]['proposals'][0])
        self.assertIn('NOT part of this speech-only draft',model.call_args.args[1])
        self.assertNotIn('mixed_visual_hypotheses',result[0]['chapter_plan'][0])
        self.assertNotIn('mixed_visual_hypotheses',review.call_args.args[2][0]['chapter_plan'][0])
        self.assertEqual(result[0]['ranges'],proposal['ranges'])

    def test_producer_compares_before_topic_selection_without_adding_an_unreviewed_cut(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);source=root/'source.mkv';source.touch()
            request=root/'input.json';output=root/'output.json'
            rows=[{'start_sec':4,'end_sec':6,'text':'준비한 물건','words':[]}]
            observations=[{'modality':'VISION','payload':{'source_time_sec':time,'model':'vision',
                'visible':'물건 화면','uncertain':'동작 미확인','coverage':'single_frame_only'}} for time in (1,3)]
            request.write_text(json.dumps({'project':{'file_path':str(source),'duration_sec':10},
                'transcript':rows,'observations':observations}),encoding='utf-8')
            story={'summary':'물건 준비','context':'준비 과정','reason':'주제',
                   'independence_score':.5,'ranges':[{'first':0,'last':0,'reason':'준비'}]}
            args=SimpleNamespace(input=str(request),output=str(output),ollama_model='model',
                                 vision_model='vision',ffmpeg='ffmpeg')
            order=[]
            def model(_name,_instruction,data,**_kwargs):
                if 'sampled_frames' in data:
                    order.append('visual')
                    return {'candidates':[{'summary':'물건 화면','reason':'화면 관찰',
                        'unresolved':'동작 미확인','independence_score':.5,'frame_ids':['0','1']}]}
                if 'proposed_selection' in data:
                    order.append('joint_review')
                    return {'decision':'APPROVE','reason':'대사만 유지한 선택 확인'}
                if 'previous_speech_decisions' in data:
                    # Joint speech/visual selection runs after topic selection.
                    order.append('joint')
                    return {'speech':[{'id':item['id'],'action':'KEEP','reason':'주제 대사'}
                                      for item in data['speech_candidates']],
                            'visual':[{'id':item['candidate_id'],'action':'REMOVE','reason':'동작 미확인'}
                                      for item in data['visual_candidates']]}
                if 'speech_candidates' in data:
                    order.append('compare')
                    return {'links':[{'speech_id':'0','visual_id':data['visual_candidates'][0]['visual_id'],
                                      'reason':'같은 물건일 가능성'}]}
                if 'visual_candidates' in data:return {'placements':[]}
                raise AssertionError('unexpected model request')
            def select(_model,proposed,_examples,**_kwargs):
                order.append('select')
                self.assertEqual(proposed[0]['mixed_visual_hypotheses'][0]['relationship_hypothesis'],
                                 '같은 물건일 가능성')
                return [story]
            with patch('backend.local_ai.get_local_model_digest',return_value=None), \
                 patch('backend.local_ai.discover_chunk',return_value={'stories':[story]}), \
                 patch('backend.local_ai.proposal_frame_evidence',return_value=[]), \
                 patch('backend.local_ai.select_evidence',side_effect=select), \
                 patch('backend.local_ai.refine_story',return_value={**story,'edit_decisions':[]}), \
                 patch('backend.local_ai.review_edited_story',return_value={
                     'decision':'APPROVE','kept_ranges':story['ranges'],'removed_ranges':[]}), \
                 patch('backend.local_ai.observe_story_frames',return_value=[]), \
                 patch('backend.local_ai.chat',side_effect=model):
                produce(args)
            self.assertEqual(order,['visual','compare','select','joint','joint_review'])
            result=json.loads(output.read_text(encoding='utf-8'))
            self.assertEqual([(cut['source_start_sec'],cut['source_end_sec'])
                              for cut in result['episodes'][0]['timeline']],[(4,6)])
            self.assertEqual(result['episodes'][0]['metadata']['mixed_candidate_comparison_scope'],'complete')
            self.assertTrue(any(c['decision']=='HOLD' for c in result['candidates']))

    def test_failed_comparison_keeps_speech_edit_and_explains_held_visual(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);source=root/'source.mkv';source.touch()
            request=root/'input.json';output=root/'output.json'
            rows=[{'start_sec':4,'end_sec':6,'text':'준비','words':[]}]
            observations=[{'modality':'VISION','payload':{'source_time_sec':time,'model':'vision',
                'visible':'화면','uncertain':'동작 미확인','coverage':'single_frame_only'}} for time in (1,3)]
            request.write_text(json.dumps({'project':{'file_path':str(source),'duration_sec':10},
                'transcript':rows,'observations':observations}),encoding='utf-8')
            story={'summary':'준비','context':'준비','reason':'설명','independence_score':.5,
                   'ranges':[{'first':0,'last':0,'reason':'준비'}]}
            args=SimpleNamespace(input=str(request),output=str(output),ollama_model='model',
                                 vision_model='vision',ffmpeg='ffmpeg')
            def model(_name,_instruction,data,**_kwargs):
                if 'sampled_frames' in data:
                    return {'candidates':[{'summary':'화면','reason':'관찰','unresolved':'확인 필요',
                                           'independence_score':.5,'frame_ids':['0','1']}]}
                if 'visual_candidates' in data:return {'placements':[]}
                raise AssertionError('unexpected request')
            with patch('backend.local_ai.get_local_model_digest',return_value=None), \
                 patch('backend.local_ai.discover_chunk',return_value={'stories':[story]}), \
                 patch('backend.local_ai.proposal_frame_evidence',return_value=[]), \
                 patch('backend.local_ai.compare_mixed_candidate_hypotheses',side_effect=ModelInputTooLarge('입력 한도')), \
                 patch('backend.local_ai.select_evidence',return_value=[story]) as selection, \
                 patch('backend.local_ai.refine_story',return_value={**story,'edit_decisions':[]}), \
                 patch('backend.local_ai.review_edited_story',return_value={
                     'decision':'APPROVE','kept_ranges':story['ranges'],'removed_ranges':[]}), \
                 patch('backend.local_ai.observe_story_frames',return_value=[]), \
                 patch('backend.local_ai.chat',side_effect=model):
                produce(args)
            self.assertNotIn('mixed_visual_hypotheses',selection.call_args.args[1][0])
            result=json.loads(output.read_text(encoding='utf-8'))
            episode=result['episodes'][0]
            self.assertIn('입력 한도',episode['metadata']['mixed_candidate_comparison_error'])
            self.assertEqual([(cut['source_start_sec'],cut['source_end_sec']) for cut in episode['timeline']],[(4,6)])
            held=[candidate for candidate in result['candidates'] if candidate['decision']=='HOLD']
            self.assertIn('함께 비교하지 못했습니다',held[0]['decision_reason'])
