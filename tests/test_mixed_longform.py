import copy
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from backend.local_ai import ModelInputTooLarge, connect_mixed_visual_candidates, plan_mixed_sequence, produce
from backend.producer import validate_analysis_manifest
from backend.subtitles import build_output_cues


def example():
    frames=[{'source_time_sec':time,'visible':f'{time}초 화면','uncertain':'동작 미확인'}
            for time in (1,3,7,9)]
    events=[{'event_id':'v1','summary':'첫 화면','mentions':[{'start_sec':t,'end_sec':t+0.01,'role':'샘플'} for t in (1,3)]},
            {'event_id':'v2','summary':'두 번째 화면','mentions':[{'start_sec':t,'end_sec':t+0.01,'role':'샘플'} for t in (7,9)]}]
    candidates=[{'candidate_id':f'c{i}','event_ids':[f'v{i}'],'summary':f'화면 {i}',
                 'independence_score':.5,'decision':'HOLD','decision_reason':'검토 대기',
                 'required_context':'움직임 미확인'} for i in (1,2)]
    speech={'source_start_sec':4,'source_end_sec':6,'pacing_mode':'KEEP','scene_role':'대사 맥락'}
    episode={'episode_id':'episode','candidate_ids':[],'target_type':'LONG','timeline':[speech],
             'planned_duration_sec':2,'metadata':{'title':'주제','required_context':'맥락','edit_report':[]}}
    manifest={'events':copy.deepcopy(events),'candidates':copy.deepcopy(candidates),'episodes':[episode]}
    transcript=[{'start_sec':4,'end_sec':6,'text':'실제 대사','words':[]}]
    return manifest, frames, transcript, {'events':events,'candidates':candidates}


class MixedLongformTest(unittest.TestCase):
    def test_one_large_visual_candidate_is_split_without_losing_frames(self):
        manifest,_,transcript,visual=example()
        frames=[{'source_time_sec':time,'visible':f'{time}초 화면','uncertain':'동작 미확인'}
                for time in (1,2,3,7,9)]
        visual['events']=visual['events'][:1]
        visual['events'][0]['mentions']=[{'start_sec':frame['source_time_sec']} for frame in frames]
        visual['candidates']=visual['candidates'][:1]
        seen=[];reviews=[]
        def request(_model,_instruction,data,**_kwargs):
            if 'placements' in data:
                reviews.append(data['placements'])
                # The full candidate has five frames, but only four belong to
                # the selected intervals. The final review must not overflow
                # merely because unrelated samples are resent.
                self.assertEqual([frame['frame_id'] for frame in data['visual_candidates'][0]['frames']],
                                 ['0','1','3','4'])
                self.assertEqual(data['visual_candidates'][0]['outside_selected_samples_omitted'],1)
                return {'decision':'APPROVE','reason':'두 구간과 전체 주제 검토'}
            candidate=data['visual_candidates'][0]
            ids=[frame['frame_id'] for frame in candidate['frames']]
            if len(ids)>3:raise ModelInputTooLarge('입력 한도')
            seen.append(ids)
            first,last,before=('0','1',0) if ids[0]=='0' else ('3','4',1)
            return {'placements':[{'candidate_id':'c1','start_frame':first,'end_frame':last,
                                   'before_cut':before,'role':'화면','connection':'주제와 연결'}]}
        with tempfile.TemporaryDirectory() as directory:
            checkpoint=Path(directory)/'mixed.json'; fresh=copy.deepcopy(manifest)
            with patch('backend.local_ai.chat',side_effect=request):
                connect_mixed_visual_candidates('model',manifest,frames,transcript,visual,checkpoint=checkpoint)
            self.assertEqual(seen,[['0','1','2'],['2','3','4']])
            self.assertEqual(len(reviews),1)
            self.assertEqual(len(reviews[0]),2)
            episode=manifest['episodes'][0]
            self.assertEqual([(cut['source_start_sec'],cut['source_end_sec']) for cut in episode['timeline']],
                             [(1,2),(4,6),(7,9)])
            self.assertEqual(episode['metadata']['mixed_visual_comparison_scope'],'partial')
            self.assertEqual(episode['metadata']['mixed_visual_review']['outside_selected_samples_omitted'],1)
            with patch('backend.local_ai.chat',side_effect=AssertionError('검토 결과 재사용')):
                connect_mixed_visual_candidates('model',fresh,frames,transcript,visual,checkpoint=checkpoint)
            self.assertEqual(fresh['episodes'][0]['timeline'],episode['timeline'])

    def test_final_review_keeps_every_sample_inside_selected_clip(self):
        manifest,_,transcript,visual=example()
        frames=[{'source_time_sec':time,'visible':f'{time}초','uncertain':'미확인'} for time in (1,2,3,7,9)]
        visual['events']=visual['events'][:1]
        visual['events'][0]['mentions']=[{'start_sec':frame['source_time_sec']} for frame in frames]
        visual['candidates']=visual['candidates'][:1]
        def request(_model,instruction,data,**_kwargs):
            if 'placements' in data:
                choice=data['visual_candidates'][0]
                self.assertEqual([frame['source_time_sec'] for frame in choice['frames']],[1,2,3])
                self.assertEqual(choice['outside_selected_samples_omitted'],2)
                self.assertIn('do not exist',instruction)
                return {'decision':'APPROVE','reason':'선택 구간 검토'}
            return {'placements':[{'candidate_id':'c1','start_frame':'0','end_frame':'2',
                                   'before_cut':0,'role':'화면','connection':'주제'}]}
        with patch('backend.local_ai.chat',side_effect=request):
            connect_mixed_visual_candidates('model',manifest,frames,transcript,visual)
        self.assertEqual(manifest['episodes'][0]['metadata']['mixed_visual_review']['outside_selected_samples_omitted'],2)

    def test_review_includes_other_candidates_sample_inside_selected_clip(self):
        manifest,_,transcript,visual=example()
        frames=[{'source_time_sec':time,'visible':f'{time}초','uncertain':'미확인'} for time in (1,2,2.5,3,7,9)]
        visual['events'][0]['mentions']=[{'start_sec':time} for time in (1,2,3,7,9)]
        visual['events'][1]['mentions']=[{'start_sec':2.5}]
        def request(_model,instruction,data,**_kwargs):
            if 'placements' in data:
                self.assertEqual([frame['source_time_sec'] for frame in data['visual_candidates'][0]['frames']],[1,2,3])
                self.assertEqual([frame['source_time_sec'] for frame in data['retained_source_frames']],[1,2,2.5,3])
                self.assertIn('including observations associated with other candidates',instruction)
                return {'decision':'APPROVE','reason':'실제 구간의 관찰 전부 확인'}
            return {'placements':[{'candidate_id':'c1','start_frame':'0','end_frame':'3',
                                   'before_cut':0,'role':'화면','connection':'주제'}]}
        with patch('backend.local_ai.chat',side_effect=request):
            connect_mixed_visual_candidates('model',manifest,frames,transcript,visual)
        episode=manifest['episodes'][0]
        self.assertEqual(episode['metadata']['mixed_visual_review']['outside_selected_samples_omitted'],2)
        self.assertEqual([frame['source_time_sec'] for frame in episode['metadata']['visual_evidence']],[1,2,2.5,3])

    def test_new_uncited_sample_invalidates_cached_independent_review_only(self):
        manifest,frames,transcript,visual=example()
        fresh=copy.deepcopy(manifest);extra=copy.deepcopy(manifest)
        plan={'placements':[{'candidate_id':'c1','start_frame':'0','end_frame':'1',
                             'before_cut':0,'role':'화면','connection':'관련'}]}
        with tempfile.TemporaryDirectory() as directory:
            checkpoint=Path(directory)/'mixed.json'
            with patch('backend.local_ai.chat',side_effect=[plan,{'decision':'APPROVE','reason':'기존 검토'}]):
                connect_mixed_visual_candidates('model',manifest,frames,transcript,visual,checkpoint=checkpoint)
            # A legacy review covered every cited frame; it remains reusable
            # when there is no additional observation inside the source cut.
            cache=json.loads(checkpoint.read_text(encoding='utf-8'))
            for value in cache.values():
                if isinstance(value,dict) and 'review_signature' in value:value.pop('review_signature')
            checkpoint.write_text(json.dumps(cache,ensure_ascii=False),encoding='utf-8')
            with patch('backend.local_ai.chat',side_effect=AssertionError('같은 기존 검토 재사용')):
                connect_mixed_visual_candidates('model',fresh,frames,transcript,visual,checkpoint=checkpoint)
            extended=frames+[{'source_time_sec':2,'visible':'새로운 화면','uncertain':''}]
            def reviewer(_model,_instruction,data,**_kwargs):
                self.assertIn('placements',data)  # Reuse the proposal, not its now-stale review.
                self.assertEqual([f['source_time_sec'] for f in data['retained_source_frames']],[1,2,3])
                return {'decision':'REJECT','reason':'새 화면과의 연결 불확실'}
            with patch('backend.local_ai.chat',side_effect=reviewer) as chat:
                connect_mixed_visual_candidates('model',extra,extended,transcript,visual,checkpoint=checkpoint)
            self.assertEqual(chat.call_count,1)
            self.assertEqual(extra['episodes'][0]['metadata']['mixed_visual_review']['decision'],'REJECT')
            self.assertEqual(len(extra['episodes'][0]['timeline']),1)

    def test_split_candidate_cannot_cite_a_frame_outside_its_batch(self):
        manifest,_,transcript,visual=example()
        frames=[{'source_time_sec':time,'visible':'화면','uncertain':''} for time in (1,2,3,7,9)]
        visual['events']=visual['events'][:1]
        visual['events'][0]['mentions']=[{'start_sec':frame['source_time_sec']} for frame in frames]
        visual['candidates']=visual['candidates'][:1]
        def request(_model,_instruction,data,**_kwargs):
            ids=[frame['frame_id'] for frame in data['visual_candidates'][0]['frames']]
            if len(ids)>3:raise ModelInputTooLarge('입력 한도')
            return {'placements':[{'candidate_id':'c1','start_frame':'0','end_frame':'4',
                                   'before_cut':0,'role':'화면','connection':'주제'}]}
        with patch('backend.local_ai.chat',side_effect=request):
            connect_mixed_visual_candidates('model',manifest,frames,transcript,visual)
        episode=manifest['episodes'][0]
        self.assertEqual([(cut['source_start_sec'],cut['source_end_sec']) for cut in episode['timeline']],[(4,6)])
        self.assertEqual(episode['metadata']['mixed_visual_review']['decision'],'UNCERTAIN')

    def test_producer_connects_visual_event_to_actual_speech_episode(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory); source=root/'source.mkv';source.touch()
            request=root/'input.json';output=root/'output.json'
            rows=[{'start_sec':4,'end_sec':6,'text':'실제 대사','words':[]}]
            def sample(time):
                return {'modality':'VISION','payload':{'source_time_sec':time,'model':'vision',
                    'visible':f'{time}초 화면','uncertain':'움직임 미확인','coverage':'single_frame_only'}}
            sound={'modality':'AUDIO','kind':'SIGNAL_WINDOW','start_sec':4,'end_sec':5,
                   'track_index':0,'payload':{'rms_dbfs':-20}}
            request.write_text(json.dumps({'project':{'file_path':str(source),'duration_sec':10},
                'transcript':rows,'observations':[sample(1),sample(3),sound],
                'editing_style':{'name':'선택 스타일','rules':{'rhythm':'대화 흐름'}},
                'reviewed_editing_examples':[{'pair_id':'reviewed-example'}]}),encoding='utf-8')
            args=SimpleNamespace(input=str(request),output=str(output),ollama_model='model',vision_model='vision',ffmpeg='ffmpeg')
            story={'summary':'주제','context':'맥락','reason':'필요','independence_score':.5,
                   'ranges':[{'first':0,'last':0,'reason':'대사'}]}
            refined={**story,'edit_decisions':[]}
            discovery={'candidates':[{'summary':'화면 사건','reason':'화면 근거','unresolved':'움직임 미확인',
                                      'independence_score':.5,'frame_ids':['0','1']}]}
            placement={'placements':[{'candidate_id':'resolved-in-mock','start_frame':'0','end_frame':'1',
                'before_cut':0,'role':'시각 도입','connection':'주제 연결'}]}
            received_joint_audio=[]
            def joint(_model,_story,edited,_rows,_visual,_frames,**kwargs):
                received_joint_audio.extend(kwargs.get('audio_observations',[]))
                return edited
            def model(_name,_instruction,data,**_kwargs):
                if 'sampled_frames' in data:return discovery
                self.assertEqual(data['editing_context']['editing_style']['name'],'선택 스타일')
                self.assertEqual(data['editing_context']['reviewed_editing_examples'],[{'pair_id':'reviewed-example'}])
                if 'retained_source_cuts' in data:
                    if 'proposed_order' in data:return {'decision':'APPROVE','reason':'전체 순서 확인'}
                    return {'order':[{'cut_id':'1','role':'대사','connection':'도입'},
                                     {'cut_id':'0','role':'화면','connection':'대사 뒤 화면'}]}
                if 'placements' in data:return {'decision':'APPROVE','reason':'관련 검토'}
                placement['placements'][0]['candidate_id']=data['visual_candidates'][0]['candidate_id']
                return placement
            with patch('backend.local_ai.get_local_model_digest',return_value=None), \
                 patch('backend.local_ai.discover_chunk',return_value={'stories':[story]}), \
                 patch('backend.local_ai.select_evidence',return_value=[story]), \
                 patch('backend.local_ai.proposal_frame_evidence',return_value=[]), \
                 patch('backend.local_ai.refine_story',return_value=refined), \
                 patch('backend.local_ai.select_joint_dialogue_and_visual',side_effect=joint), \
                 patch('backend.local_ai.review_edited_story',return_value={
                     'decision':'APPROVE','kept_ranges':story['ranges'],'removed_ranges':[]}), \
                 patch('backend.local_ai.observe_story_frames',return_value=[]), \
                 patch('backend.local_ai.chat',side_effect=model):
                produce(args)
            manifest=json.loads(output.read_text(encoding='utf-8'))
            validate_analysis_manifest(manifest,10)
            self.assertEqual([(c['source_start_sec'],c['source_end_sec']) for c in manifest['episodes'][0]['timeline']],[(4,6),(1,3)])
            self.assertEqual(manifest['episodes'][0]['metadata']['mixed_visual_review']['decision'],'APPROVE')
            self.assertEqual(manifest['episodes'][0]['metadata']['mixed_sequence_review']['decision'],'APPROVE')
            self.assertEqual([(item['kind'],item['start_sec'],item['track_index']) for item in received_joint_audio],
                             [('SIGNAL_WINDOW',4,0)])

    def test_reviewed_visual_insertions_preserve_order_evidence_and_subtitle_mapping(self):
        manifest,frames,transcript,visual=example()
        plan={'placements':[
            {'candidate_id':'c2','start_frame':'2','end_frame':'3','before_cut':0,'role':'도입','connection':'상황 제시'},
            {'candidate_id':'c1','start_frame':'0','end_frame':'1','before_cut':1,'role':'마무리','connection':'대사 뒤 화면'}]}
        with patch('backend.local_ai.chat',side_effect=[plan,{'decision':'APPROVE','reason':'근거 확인'}]):
            connect_mixed_visual_candidates('model',manifest,frames,transcript,visual)
        episode=manifest['episodes'][0]
        self.assertEqual([(cut['source_start_sec'],cut['source_end_sec']) for cut in episode['timeline']],
                         [(7,9),(4,6),(1,3)])
        self.assertEqual([item['kind'] for item in episode['metadata']['mixed_timeline']],['visual','speech','visual'])
        self.assertEqual(episode['planned_duration_sec'],6)
        self.assertEqual([c['decision'] for c in manifest['candidates']],['MAKE','MAKE'])
        self.assertEqual(len(episode['metadata']['edit_report']),2)
        validate_analysis_manifest(manifest,10)
        cuts=[{**cut,'sequence_order':i} for i,cut in enumerate(episode['timeline'])]
        cues,_=build_output_cues(cuts,transcript)
        self.assertEqual([(cue['text'],cue['start_sec'],cue['end_sec']) for cue in cues],[('실제 대사',2,4)])

    def test_visual_evidence_inside_a_speech_cut_is_selected_without_replaying_footage(self):
        manifest,frames,transcript,visual=example()
        frames[0]['source_time_sec']=4.5;frames[1]['source_time_sec']=5.5
        visual['events'][0]['mentions']=[{'start_sec':4.5},{'start_sec':5.5}]
        placement={'placements':[{'candidate_id':'c1','start_frame':'0','end_frame':'1',
                                   'before_cut':0,'role':'대화 중 화면','connection':'대사와 화면의 같은 물건'}]}
        def model(_name,instruction,data,**_kwargs):
            if 'placements' not in data:return placement
            self.assertEqual(data['placements'][0]['placement_kind'],'existing_cut_evidence')
            self.assertEqual(data['existing_speech_cuts'][0]['transcript'][0]['text'],'실제 대사')
            self.assertIn('not an additional interval',instruction)
            return {'decision':'APPROVE','reason':'대사와 화면이 같은 컷에서 확인됨'}
        with patch('backend.local_ai.chat',side_effect=model):
            connect_mixed_visual_candidates('model',manifest,frames,transcript,visual)
        episode=manifest['episodes'][0]
        self.assertEqual([(cut['source_start_sec'],cut['source_end_sec']) for cut in episode['timeline']],[(4,6)])
        self.assertNotIn('mixed_visual_insertions',episode['metadata'])
        self.assertEqual(episode['metadata']['mixed_visual_support'][0]['candidate_id'],'c1')
        self.assertEqual(episode['metadata']['mixed_visual_support_review']['decision'],'APPROVE')
        self.assertEqual([f['source_time_sec'] for f in episode['metadata']['visual_evidence']],[4.5,5.5])
        self.assertEqual(manifest['candidates'][0]['decision'],'HOLD')
        validate_analysis_manifest(manifest,10)

    def test_split_visual_planning_only_receives_search_leads_for_its_frames(self):
        manifest,frames,transcript,visual=example()
        manifest['episodes'][0]['metadata']['source_retrieval']={'visual':[
            {'source':{'source_time_sec':1},'reason':'앞 화면'},
            {'source':{'source_time_sec':7},'reason':'다른 화면'}]}
        seen=[]
        def model(_name,_instruction,data,**_kwargs):
            if 'placements' in data:
                self.assertEqual([x['source']['source_time_sec'] for x in data['retrieved_visual_hypotheses']],[1])
                return {'decision':'APPROVE','reason':'근거 확인'}
            choices=data['visual_candidates']
            if len(choices)>1:raise ModelInputTooLarge('입력 한도')
            times=[x['source']['source_time_sec'] for x in data.get('retrieved_visual_hypotheses',[])]
            seen.append(times)
            if choices[0]['candidate_id']=='c1':
                return {'placements':[{'candidate_id':'c1','start_frame':'0','end_frame':'1',
                                       'before_cut':0,'role':'화면','connection':'주제'}]}
            return {'placements':[]}
        with patch('backend.local_ai.chat',side_effect=model):
            connect_mixed_visual_candidates('model',manifest,frames,transcript,visual)
        self.assertEqual(seen,[[1],[7]])
        self.assertEqual(manifest['episodes'][0]['metadata']['mixed_visual_review']['decision'],'APPROVE')

    def test_rejected_support_does_not_change_the_original_speech_cut(self):
        manifest,frames,transcript,visual=example()
        frames[0]['source_time_sec']=4.5;frames[1]['source_time_sec']=5.5
        visual['events'][0]['mentions']=[{'start_sec':4.5},{'start_sec':5.5}]
        placement={'placements':[{'candidate_id':'c1','start_frame':'0','end_frame':'1',
                                   'before_cut':0,'role':'화면','connection':'같은 상황'}]}
        with patch('backend.local_ai.chat',side_effect=[placement,{'decision':'REJECT','reason':'관계 불명'}]):
            connect_mixed_visual_candidates('model',manifest,frames,transcript,visual)
        episode=manifest['episodes'][0]
        self.assertEqual([(cut['source_start_sec'],cut['source_end_sec']) for cut in episode['timeline']],[(4,6)])
        self.assertNotIn('mixed_visual_support',episode['metadata'])

    def test_support_cut_end_sample_is_boundary_not_included_footage(self):
        manifest,frames,transcript,visual=example()
        frames[0]['source_time_sec']=4.5;frames[1]['source_time_sec']=6
        visual['events'][0]['mentions']=[{'start_sec':4.5},{'start_sec':6}]
        placement={'placements':[{'candidate_id':'c1','start_frame':'0','end_frame':'1',
                                   'before_cut':0,'role':'화면','connection':'같은 상황'}]}
        with patch('backend.local_ai.chat',side_effect=[placement,{'decision':'APPROVE','reason':'화면 확인'}]) as model:
            connect_mixed_visual_candidates('model',manifest,frames,transcript,visual)
        self.assertTrue(model.call_args.args[2]['retained_source_frames'][-1]['boundary_only'])
        metadata=manifest['episodes'][0]['metadata']
        self.assertEqual([f['boundary_only'] for f in metadata['mixed_visual_support'][0]['frames']],[False,True])
        self.assertEqual([f['source_time_sec'] for f in metadata['visual_evidence']],[4.5])

    def test_one_frame_can_support_existing_speech_but_cannot_create_a_new_cut(self):
        manifest,frames,transcript,visual=example()
        frames[0]['source_time_sec']=5
        visual['events'][0]['mentions']=[{'start_sec':5}]
        visual['candidates']=visual['candidates'][:1]
        placement={'placements':[{'candidate_id':'c1','start_frame':'0','end_frame':'0',
                                   'before_cut':0,'role':'같은 화면','connection':'말과 화면의 주제'}]}
        with patch('backend.local_ai.chat',side_effect=[placement,{'decision':'APPROVE','reason':'동시 관찰'}]):
            connect_mixed_visual_candidates('model',manifest,frames,transcript,visual)
        episode=manifest['episodes'][0]
        self.assertEqual([(c['source_start_sec'],c['source_end_sec']) for c in episode['timeline']],[(4,6)])
        support=episode['metadata']['mixed_visual_support'][0]
        self.assertEqual((support['start_sec'],support['end_sec']),(5,5))
        self.assertEqual(support['frames'][0]['source_time_sec'],5)
        outside,frames,transcript,visual=example()
        visual['events'][0]['mentions']=[{'start_sec':1}]
        visual['candidates']=visual['candidates'][:1]
        with patch('backend.local_ai.chat',return_value=placement):
            connect_mixed_visual_candidates('model',outside,frames,transcript,visual)
        self.assertNotIn('mixed_visual_support',outside['episodes'][0]['metadata'])
        self.assertEqual(outside['episodes'][0]['metadata']['mixed_visual_review']['decision'],'UNCERTAIN')

    def test_support_stays_attached_to_its_speech_cut_when_cuts_are_reordered(self):
        manifest,frames,transcript,visual=example()
        frames[0]['source_time_sec']=4.5;frames[1]['source_time_sec']=5.5
        visual['events'][0]['mentions']=[{'start_sec':4.5},{'start_sec':5.5}]
        placement={'placements':[{'candidate_id':'c1','start_frame':'0','end_frame':'1',
                                  'before_cut':0,'role':'대화 중 화면','connection':'대사와 연결'},
                                 {'candidate_id':'c2','start_frame':'2','end_frame':'3',
                                  'before_cut':0,'role':'앞 장면','connection':'주제 도입'}]}
        with patch('backend.local_ai.chat',side_effect=[placement,{'decision':'APPROVE','reason':'함께 확인'}]):
            connect_mixed_visual_candidates('model',manifest,frames,transcript,visual)
        episode=manifest['episodes'][0]
        self.assertEqual(episode['metadata']['mixed_visual_support'][0]['existing_cut_index'],1)
        order={'order':[{'cut_id':'1','role':'대사','connection':'도입'},
                        {'cut_id':'0','role':'화면','connection':'화면 연결'}]}
        def reorder(_model,instruction,data,**_kwargs):
            self.assertEqual(data['retained_source_cuts'][1]['supporting_visual_evidence'][0]['candidate_id'],'c1')
            return {'decision':'APPROVE','reason':'순서 확인'} if 'proposed_order' in data else order
        with patch('backend.local_ai.chat',side_effect=reorder):
            plan_mixed_sequence('model',manifest,transcript)
        support=episode['metadata']['mixed_visual_support'][0]
        self.assertEqual(support['existing_cut_index'],0)
        actual=episode['timeline'][support['existing_cut_index']]
        self.assertEqual((actual['source_start_sec'],actual['source_end_sec']),
                         (support['source_cut_start_sec'],support['source_cut_end_sec']))

    def test_visual_discovery_failure_preserves_and_marks_speech_episode(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory); source=root/'source.mkv';source.touch()
            request=root/'input.json';output=root/'output.json'
            rows=[{'start_sec':4,'end_sec':6,'text':'실제 대사','words':[]}]
            sample={'modality':'VISION','payload':{'source_time_sec':1,'model':'vision',
                'visible':'화면','uncertain':'미확인','coverage':'single_frame_only'}}
            request.write_text(json.dumps({'project':{'file_path':str(source),'duration_sec':10},
                'transcript':rows,'observations':[sample]}),encoding='utf-8')
            args=SimpleNamespace(input=str(request),output=str(output),ollama_model='model',vision_model='vision',ffmpeg='ffmpeg')
            story={'summary':'주제','context':'맥락','reason':'필요','independence_score':.5,
                   'ranges':[{'first':0,'last':0,'reason':'대사'}]}
            with patch('backend.local_ai.get_local_model_digest',return_value=None), \
                 patch('backend.local_ai.discover_chunk',return_value={'stories':[story]}), \
                 patch('backend.local_ai.select_evidence',return_value=[story]), \
                 patch('backend.local_ai.proposal_frame_evidence',return_value=[]), \
                 patch('backend.local_ai.refine_story',return_value={**story,'edit_decisions':[]}), \
                 patch('backend.local_ai.review_edited_story',return_value={
                     'decision':'APPROVE','kept_ranges':story['ranges'],'removed_ranges':[]}), \
                 patch('backend.local_ai.observe_story_frames',return_value=[]), \
                 patch('backend.local_ai.discover_visual_candidates',side_effect=ModelInputTooLarge('입력 한도')):
                produce(args)
            episode=json.loads(output.read_text(encoding='utf-8'))['episodes'][0]
            self.assertEqual([(c['source_start_sec'],c['source_end_sec']) for c in episode['timeline']],[(4,6)])
            self.assertEqual(episode['metadata']['mixed_visual_review']['decision'],'UNCERTAIN')
            self.assertIn('입력 한도',episode['metadata']['mixed_visual_review']['reason'])

    def test_overlap_unreviewed_speech_and_review_rejection_keep_original_edit(self):
        for decision in ('overlap','unreviewed','REJECT','UNCERTAIN'):
            with self.subTest(decision=decision):
                manifest,frames,transcript,visual=example()
                if decision=='overlap':
                    frames[1]['source_time_sec']=5
                    visual['events'][0]['mentions'][1]['start_sec']=5
                if decision=='unreviewed':transcript.append({'start_sec':2,'end_sec':2.5,'text':'제외된 대사'})
                plan={'placements':[{'candidate_id':'c1','start_frame':'0','end_frame':'1',
                    'before_cut':0,'role':'화면','connection':'관련'}]}
                answers=[plan,{'decision':decision,'reason':'판단 보류'}] if decision in ('REJECT','UNCERTAIN') else [plan]
                with patch('backend.local_ai.chat',side_effect=answers):
                    connect_mixed_visual_candidates('model',manifest,frames,transcript,visual)
                episode=manifest['episodes'][0]
                self.assertEqual([(c['source_start_sec'],c['source_end_sec']) for c in episode['timeline']],[(4,6)])
                self.assertEqual(manifest['candidates'][0]['decision'],'HOLD')
                self.assertIn(episode['metadata']['mixed_visual_review']['decision'],('REJECT','UNCERTAIN'))

    def test_too_large_model_input_holds_visual_without_losing_speech(self):
        manifest,frames,transcript,visual=example()
        with patch('backend.local_ai.chat',side_effect=ModelInputTooLarge('자료가 입력 한도를 넘었습니다.')):
            connect_mixed_visual_candidates('model',manifest,frames,transcript,visual)
        episode=manifest['episodes'][0]
        self.assertEqual(len(episode['timeline']),1)
        self.assertEqual(episode['metadata']['mixed_visual_review']['decision'],'UNCERTAIN')
        self.assertIn('입력 한도',episode['metadata']['mixed_visual_review']['reason'])

    def test_missing_output_candidate_does_not_partially_apply_an_approved_plan(self):
        manifest,frames,transcript,visual=example()
        manifest['candidates']=[manifest['candidates'][1]]
        plan={'placements':[{'candidate_id':'c1','start_frame':'0','end_frame':'1',
            'before_cut':0,'role':'화면','connection':'관련'}]}
        with patch('backend.local_ai.chat',side_effect=[plan,{'decision':'APPROVE','reason':'검토'}]):
            connect_mixed_visual_candidates('model',manifest,frames,transcript,visual)
        episode=manifest['episodes'][0]
        self.assertEqual([(c['source_start_sec'],c['source_end_sec']) for c in episode['timeline']],[(4,6)])
        self.assertEqual(episode['planned_duration_sec'],2)
        self.assertEqual(episode['candidate_ids'],[])
        self.assertNotIn('mixed_visual_insertions',episode['metadata'])
        self.assertEqual(episode['metadata']['mixed_visual_review']['decision'],'UNCERTAIN')

    def test_approved_placement_resumes_only_for_same_topic_and_evidence(self):
        manifest,frames,transcript,visual=example()
        fresh=copy.deepcopy(manifest)
        changed=copy.deepcopy(manifest)
        changed['episodes'][0]['metadata']['title']='변경된 주제'
        plan={'placements':[{'candidate_id':'c1','start_frame':'0','end_frame':'1',
            'before_cut':0,'role':'화면','connection':'관련'}]}
        with tempfile.TemporaryDirectory() as directory:
            checkpoint=Path(directory)/'mixed.json'
            with patch('backend.local_ai.chat',side_effect=[plan,{'decision':'APPROVE','reason':'검토'}]) as chat:
                connect_mixed_visual_candidates('model',manifest,frames,transcript,visual,checkpoint=checkpoint)
                self.assertEqual(chat.call_count,2)
            with patch('backend.local_ai.chat',side_effect=AssertionError('완료한 검토를 재사용해야 함')):
                connect_mixed_visual_candidates('model',fresh,frames,transcript,visual,checkpoint=checkpoint)
            self.assertEqual(fresh['episodes'][0]['timeline'],manifest['episodes'][0]['timeline'])
            with patch('backend.local_ai.chat',side_effect=[plan,{'decision':'APPROVE','reason':'새 주제 검토'}]) as chat:
                connect_mixed_visual_candidates('model',changed,frames,transcript,visual,checkpoint=checkpoint)
                self.assertEqual(chat.call_count,2)

    def test_retry_reconsiders_previously_empty_inconclusive_placements(self):
        manifest,frames,transcript,visual=example()
        fresh=copy.deepcopy(manifest)
        plan={'placements':[{'candidate_id':'c1','start_frame':'0','end_frame':'1',
            'before_cut':0,'role':'화면','connection':'관련'}]}
        with tempfile.TemporaryDirectory() as directory:
            checkpoint=Path(directory)/'mixed.json'
            with patch('backend.local_ai.chat',return_value={'placements':[]}) as chat:
                connect_mixed_visual_candidates('model',manifest,frames,transcript,visual,checkpoint=checkpoint)
                self.assertEqual(chat.call_count,1)
            self.assertEqual(manifest['episodes'][0]['metadata']['mixed_visual_review']['decision'],'UNCERTAIN')
            self.assertEqual(len(manifest['episodes'][0]['timeline']),1)
            with patch('backend.local_ai.chat',side_effect=[plan,{'decision':'APPROVE','reason':'검토'}]) as chat:
                connect_mixed_visual_candidates('model',fresh,frames,transcript,visual,checkpoint=checkpoint)
                self.assertEqual(chat.call_count,2)
            self.assertEqual(fresh['episodes'][0]['metadata']['mixed_visual_review']['decision'],'APPROVE')
            self.assertEqual(len(fresh['episodes'][0]['timeline']),2)

    def test_style_and_reviewed_examples_reach_both_models_and_change_cache_identity(self):
        manifest,frames,transcript,visual=example()
        same=copy.deepcopy(manifest);changed=copy.deepcopy(manifest);new_example=copy.deepcopy(manifest)
        style={'name':'편집법','category':'방송','rules':{'rhythm':'대화 흐름을 살리기'},
               'evidence':{'unreviewed':'전달 금지'},'render_settings':{'bgm_path':'private-media'}}
        context={'editing_style':style,'reviewed_editing_examples':[{'pair_id':'reviewed-1'}]}
        plan={'placements':[{'candidate_id':'c1','start_frame':'0','end_frame':'1',
            'before_cut':0,'role':'화면','connection':'관련'}]}
        with tempfile.TemporaryDirectory() as directory:
            checkpoint=Path(directory)/'mixed.json'
            with patch('backend.local_ai.chat',side_effect=[plan,{'decision':'APPROVE','reason':'검토'}]) as chat:
                connect_mixed_visual_candidates('model',manifest,frames,transcript,visual,
                                                checkpoint=checkpoint,editing_context=context)
            for call in chat.call_args_list:
                sent=call.args[2]['editing_context']
                self.assertEqual(sent['editing_style']['rules'],{'rhythm':'대화 흐름을 살리기'})
                self.assertEqual(sent['reviewed_editing_examples'],[{'pair_id':'reviewed-1'}])
                self.assertNotIn('evidence',sent['editing_style'])
                self.assertNotIn('render_settings',sent['editing_style'])
                self.assertIn('never as evidence about this source',call.args[1])
            equivalent={'editing_style':{**style,'evidence':{'other':'unreviewed'}},
                        'reviewed_editing_examples':[{'pair_id':'reviewed-1'}]}
            with patch('backend.local_ai.chat',side_effect=AssertionError('같은 검토 재사용')):
                connect_mixed_visual_candidates('model',same,frames,transcript,visual,
                                                checkpoint=checkpoint,editing_context=equivalent)
            changed_context={'editing_style':{**style,'rules':{'rhythm':'느긋하게'}},
                             'reviewed_editing_examples':[{'pair_id':'reviewed-1'}]}
            with patch('backend.local_ai.chat',side_effect=[plan,{'decision':'APPROVE','reason':'새 규칙'}]) as chat:
                connect_mixed_visual_candidates('model',changed,frames,transcript,visual,
                                                checkpoint=checkpoint,editing_context=changed_context)
                self.assertEqual(chat.call_count,2)
            changed_examples={'editing_style':style,'reviewed_editing_examples':[{'pair_id':'reviewed-2'}]}
            with patch('backend.local_ai.chat',side_effect=[plan,{'decision':'APPROVE','reason':'새 예시'}]) as chat:
                connect_mixed_visual_candidates('model',new_example,frames,transcript,visual,
                                                checkpoint=checkpoint,editing_context=changed_examples)
                self.assertEqual(chat.call_count,2)

    def test_checkpoint_write_failure_preserves_approved_edit_and_approval(self):
        manifest,frames,transcript,visual=example()
        plan={'placements':[{'candidate_id':'c1','start_frame':'0','end_frame':'1',
            'before_cut':0,'role':'화면','connection':'관련'}]}
        with tempfile.TemporaryDirectory() as directory:
            with patch('backend.local_ai.chat',side_effect=[plan,{'decision':'APPROVE','reason':'검토'}]), \
                 patch('backend.local_ai.os.replace',side_effect=OSError('체크포인트 저장 실패')):
                connect_mixed_visual_candidates('model',manifest,frames,transcript,visual,
                                                checkpoint=Path(directory)/'mixed.json')
        episode=manifest['episodes'][0]
        self.assertEqual([(c['source_start_sec'],c['source_end_sec']) for c in episode['timeline']],[(1,3),(4,6)])
        self.assertEqual(episode['metadata']['mixed_visual_review']['decision'],'APPROVE')
        self.assertEqual(manifest['candidates'][0]['decision'],'MAKE')

    def test_actual_context_overflow_splits_all_candidates_then_reviews_selected_together(self):
        manifest,frames,transcript,visual=example()
        calls=[]
        def request(_model,_instruction,data,**_kwargs):
            if 'placements' in data:
                calls.append(('review',[p['candidate_id'] for p in data['placements']]))
                return {'decision':'APPROVE','reason':'함께 검토'}
            ids=[item['candidate_id'] for item in data['visual_candidates']]
            calls.append(('plan',ids))
            if len(ids)>1:raise ModelInputTooLarge('입력 한도')
            cid=ids[0];first,last,before=('0','1',1) if cid=='c1' else ('2','3',0)
            return {'placements':[{'candidate_id':cid,'start_frame':first,'end_frame':last,
                                   'before_cut':before,'role':'화면','connection':'주제'}]}
        with patch('backend.local_ai.chat',side_effect=request):
            connect_mixed_visual_candidates('model',manifest,frames,transcript,visual)
        self.assertEqual(calls,[('plan',['c1','c2']),('plan',['c1']),('plan',['c2']),('review',['c1','c2'])])
        episode=manifest['episodes'][0]
        self.assertEqual([(c['source_start_sec'],c['source_end_sec']) for c in episode['timeline']],[(7,9),(4,6),(1,3)])
        self.assertEqual(episode['metadata']['mixed_visual_comparison_scope'],'partial')

    def test_failed_later_batch_reuses_completed_batch_without_retrying_oversized_parent(self):
        manifest,frames,transcript,visual=example()
        fresh=copy.deepcopy(manifest); calls=[]
        def interrupted(_model,_instruction,data,**_kwargs):
            ids=[item['candidate_id'] for item in data['visual_candidates']]
            calls.append(ids)
            if len(ids)>1:raise ModelInputTooLarge('입력 한도')
            if ids==['c2']:raise OSError('두 번째 묶음 중단')
            return {'placements':[{'candidate_id':'c1','start_frame':'0','end_frame':'1',
                                   'before_cut':1,'role':'화면','connection':'주제'}]}
        def resumed(_model,_instruction,data,**_kwargs):
            if 'placements' in data:
                calls.append('review');return {'decision':'APPROVE','reason':'전체 검토'}
            ids=[item['candidate_id'] for item in data['visual_candidates']]
            calls.append(ids)
            self.assertEqual(ids,['c2'])
            return {'placements':[{'candidate_id':'c2','start_frame':'2','end_frame':'3',
                                   'before_cut':0,'role':'화면','connection':'주제'}]}
        with tempfile.TemporaryDirectory() as directory:
            checkpoint=Path(directory)/'mixed.json'
            with patch('backend.local_ai.chat',side_effect=interrupted):
                connect_mixed_visual_candidates('model',manifest,frames,transcript,visual,checkpoint=checkpoint)
            self.assertEqual(manifest['episodes'][0]['metadata']['mixed_visual_review']['decision'],'UNCERTAIN')
            self.assertEqual(len(manifest['episodes'][0]['timeline']),1)
            with patch('backend.local_ai.chat',side_effect=resumed):
                connect_mixed_visual_candidates('model',fresh,frames,transcript,visual,checkpoint=checkpoint)
        self.assertEqual(calls,[['c1','c2'],['c1'],['c2'],['c2'],'review'])
        self.assertEqual(len(fresh['episodes'][0]['timeline']),3)

    def test_oversized_combined_review_never_partially_applies_batches(self):
        manifest,frames,transcript,visual=example()
        def request(_model,_instruction,data,**_kwargs):
            if 'placements' in data:raise ModelInputTooLarge('종합 검토 입력 한도')
            ids=[item['candidate_id'] for item in data['visual_candidates']]
            if len(ids)>1:raise ModelInputTooLarge('입력 한도')
            cid=ids[0];first,last=('0','1') if cid=='c1' else ('2','3')
            return {'placements':[{'candidate_id':cid,'start_frame':first,'end_frame':last,
                                   'before_cut':0,'role':'화면','connection':'주제'}]}
        with patch('backend.local_ai.chat',side_effect=request):
            connect_mixed_visual_candidates('model',manifest,frames,transcript,visual)
        self.assertEqual(len(manifest['episodes'][0]['timeline']),1)
        self.assertEqual(manifest['episodes'][0]['metadata']['mixed_visual_review']['decision'],'UNCERTAIN')
        self.assertTrue(all(item['decision']=='HOLD' for item in manifest['candidates']))

    def test_incompatible_batches_are_not_reused_forever_after_combined_validation_fails(self):
        manifest,frames,transcript,visual=example()
        frames[2]['source_time_sec']=2;frames[3]['source_time_sec']=3.5
        visual['events'][1]['mentions'][0]['start_sec']=2
        visual['events'][1]['mentions'][1]['start_sec']=3.5
        fresh=copy.deepcopy(manifest);calls=[]
        def model(_model,_instruction,data,**_kwargs):
            if 'placements' in data:
                calls.append('review');return {'decision':'APPROVE','reason':'검토'}
            ids=[item['candidate_id'] for item in data['visual_candidates']];calls.append(ids)
            if len(ids)>1:raise ModelInputTooLarge('입력 한도')
            if ids==['c2'] and calls.count(['c2'])>1:return {'placements':[]}
            cid=ids[0];first,last=('0','1') if cid=='c1' else ('2','3')
            return {'placements':[{'candidate_id':cid,'start_frame':first,'end_frame':last,
                                   'before_cut':0,'role':'화면','connection':'주제'}]}
        with tempfile.TemporaryDirectory() as directory:
            checkpoint=Path(directory)/'mixed.json'
            with patch('backend.local_ai.chat',side_effect=model):
                connect_mixed_visual_candidates('model',manifest,frames,transcript,visual,checkpoint=checkpoint)
                self.assertEqual(manifest['episodes'][0]['metadata']['mixed_visual_review']['decision'],'UNCERTAIN')
                connect_mixed_visual_candidates('model',fresh,frames,transcript,visual,checkpoint=checkpoint)
        self.assertEqual(calls,[['c1','c2'],['c1'],['c2'],['c1'],['c2'],'review'])
        self.assertEqual(len(fresh['episodes'][0]['timeline']),2)


if __name__=='__main__':
    unittest.main()
