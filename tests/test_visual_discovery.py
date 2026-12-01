import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from backend.local_ai import discover_visual_candidates, produce, plan_visual_candidates, visual_review_batches, review_visual_draft, draft_visual_plan, editing_style_signature
from backend.episode_edit_worker import edit_candidate
from backend.database import Database
from backend.pipeline import PipelineManager
from backend.producer import validate_analysis_manifest


class VisualDiscoveryTest(unittest.TestCase):
    def test_fragmented_frame_packets_are_not_misreported_as_no_content(self):
        # The same event has two distinct observed times, but neither frame fits
        # alongside another after fragmentation. No model has judged the topic.
        frames={'0':{'source_time_sec':0,'visible':'가'*500,'uncertain':''},
                '1':{'source_time_sec':10,'visible':'나'*500,'uncertain':''}}
        payload={'frames':frames,'events':[{'event_id':'event',
                 'mentions':[{'start_sec':0},{'start_sec':10}]}],
                 'candidates':[{'event_ids':['event']}], 'editing_examples':[]}
        schema={'properties':{'videos':{'items':{'properties':{'cuts':{'items':{}}}}}}}
        batches=visual_review_batches(frames,[{'source_start_sec':0,'source_end_sec':10}],300,overlap=True)
        self.assertTrue(all(len(batch)==1 for batch in batches))
        self.assertEqual({key for batch in batches for key in batch},{'0','1'})
        with patch('backend.local_ai.chat',side_effect=AssertionError('must not invent a judgment')) as model:
            with self.assertRaises(ValueError):
                draft_visual_plan('model','instruction',payload,schema,input_characters=300)
        model.assert_not_called()

    def test_packet_scenes_are_reassembled_across_distant_source_times(self):
        frames={str(i):{'source_time_sec':time,'visible':'관찰된 장면 '*20,'uncertain':'원인 미확인'}
                for i,time in enumerate([2,7,700,707])}
        events=[{'event_id':str(i),'summary':'같은 대상의 상태','mentions':[{'start_sec':frames[k]['source_time_sec']} for k in keys]}
                for i,keys in enumerate([['0','1'],['2','3']])]
        payload={'frames':frames,'events':events,'candidates':[],'editing_examples':[]}
        schema={'properties':{'videos':{'items':{'properties':{'cuts':{'items':{'properties':{
            'event_id':{},'start_frame':{},'end_frame':{}}}}}}}}}
        def scene(eid,start,end):
            return {'title':'상태 비교','reason':'관찰','context':'인과는 알 수 없음',
                    'cuts':[{'span_id':'0','role':'상태','connection':'비교'}]}
        answers=[{'videos':[scene('0','0','1')]},{'videos':[scene('1','2','3')]},
                 {'videos':[{'title':'시간에 따른 상태 비교','reason':'동일 대상','context':'원인 미확인',
                             'cuts':[{'proposal_id':'1','role':'후반 상태','connection':'결과부터 관찰'},
                                     {'proposal_id':'0','role':'이전 상태','connection':'앞선 시점과 비교'}]}]}]
        limit=len(json.dumps({k:frames[k] for k in ['0','1']},ensure_ascii=False))+4
        with patch('backend.local_ai.chat',side_effect=json.loads(json.dumps(answers))) as model:
            result=draft_visual_plan('model','instruction',payload,schema,input_characters=limit)
        self.assertEqual(model.call_count,3)
        self.assertEqual(len(result['videos']),1)
        self.assertEqual([c['start_frame'] for c in result['videos'][0]['cuts']],['2','0'])
        self.assertNotIn('frames',model.call_args.args[2])
        self.assertEqual(len(model.call_args.args[2]['proposals']),2)
        packet_schema=model.call_args_list[0].kwargs['schema']['properties']['videos']
        self.assertEqual(packet_schema['maxItems'],1)
        self.assertEqual(packet_schema['items']['properties']['cuts']['items']['properties']['connection']['maxLength'],600)
        # Failure after a completed packet must not repeat successful inference.
        with tempfile.TemporaryDirectory() as directory:
            checkpoint=Path(directory)/'packets.json'
            with patch('backend.local_ai.chat',side_effect=[answers[0],RuntimeError('interrupted')]),self.assertRaises(RuntimeError):
                draft_visual_plan('model','instruction',payload,schema,input_characters=limit,checkpoint=checkpoint)
            with patch('backend.local_ai.chat',side_effect=answers[1:]) as resumed:
                recovered=draft_visual_plan('model','instruction',payload,schema,input_characters=limit,checkpoint=checkpoint)
            self.assertEqual(resumed.call_count,2)
            self.assertEqual(recovered,result)

    def test_review_packets_preserve_long_observations_and_skip_unused_source(self):
        frames={'0':{'source_time_sec':2,'visible':'관찰'*600,'uncertain':'알 수 없음'},
                '1':{'source_time_sec':7,'visible':'결과','uncertain':'원인 불명'},
                '2':{'source_time_sec':100,'visible':'별도 사건','uncertain':'불명'}}
        batches=visual_review_batches(frames,[{'source_start_sec':2,'source_end_sec':7}],500)
        self.assertTrue(all(len(json.dumps(b,ensure_ascii=False))<=500 for b in batches))
        self.assertFalse(any('2' in b for b in batches))
        pieces=[b['0']['record_fragment']['serialized_text'] for b in batches if '0' in b]
        self.assertEqual(json.loads(''.join(pieces)),frames['0'])
        self.assertTrue(any('1' in b for b in batches))

    def test_planning_packets_keep_shared_boundary_evidence(self):
        frames={str(i):{'source_time_sec':i,'visible':'같은 장면 '*20,'uncertain':'동작 미확인'} for i in range(4)}
        limit=len(json.dumps({k:frames[k] for k in ['0','1']},ensure_ascii=False))
        batches=visual_review_batches(frames,[{'source_start_sec':0,'source_end_sec':3}],limit,overlap=True)
        self.assertEqual([list(b) for b in batches],[['0','1'],['1','2'],['2','3']])
        self.assertTrue(all(len(json.dumps(b,ensure_ascii=False))<=limit for b in batches))

    def test_global_review_cannot_override_source_contradiction(self):
        frames={'0':{'source_time_sec':2,'visible':'문이 닫혀 있음'*30},
                '1':{'source_time_sec':700,'visible':'문이 열려 있음'*30}}
        timeline=[{'source_start_sec':2,'source_end_sec':700}]
        batches=visual_review_batches(frames,timeline,400)
        answers=[{'supported':[],'uncertainties':['동작은 알 수 없음'],
                  'contradictions':['닫힌 화면을 열린 상태라고 설명함'] if i==0 else []} for i in range(len(batches))]
        with patch('backend.local_ai.chat',side_effect=answers+[{'decision':'APPROVE','reason':'연결 가능'}]) as model:
            result=review_visual_draft('model',{'title':'상태 비교','cuts':[]},frames,timeline,input_characters=400)
        self.assertEqual(result['decision'],'REJECT')
        self.assertEqual(model.call_count,len(batches)+1)
        self.assertEqual(len(model.call_args.args[2]['source_checks']),len(batches))

    def setUp(self):
        self.frames=[{'source_time_sec':2,'visible':'닫힌 문','uncertain':'문 뒤는 알 수 없음'},
                     {'source_time_sec':7,'visible':'열린 문','uncertain':'연 과정은 확인 못함'}]
        self.candidate={'summary':'문 상태 변화','reason':'두 화면에서 문 상태가 다름',
            'unresolved':'실제 여는 과정과 원인은 추가 확인 필요','independence_score':.6,'frame_ids':['0','1']}

    def test_visual_hypothesis_does_not_become_fabricated_speech_or_finished_video(self):
        with patch('backend.local_ai.chat',return_value={'candidates':[self.candidate]}):
            result=discover_visual_candidates('selected',self.frames)
        validate_analysis_manifest(result,10)
        self.assertEqual(result['episodes'],[])
        self.assertEqual(result['candidates'][0]['decision'],'HOLD')
        self.assertEqual([m['start_sec'] for m in result['events'][0]['mentions']],[2,7])
        self.assertTrue(all(m['end_sec']-m['start_sec']<1e-10 for m in result['events'][0]['mentions']))

    def test_shared_frames_preserve_distinct_hypotheses_and_resume_ids(self):
        other={**self.candidate,'summary':'다른 화면 요소의 변화','reason':'같은 화면의 다른 단서'}
        with tempfile.TemporaryDirectory() as directory:
            checkpoint=Path(directory)/'discovery.json'
            with patch('backend.local_ai.chat',return_value={'candidates':[self.candidate,other,self.candidate]}):
                result=discover_visual_candidates('selected',self.frames,checkpoint=checkpoint)
            validate_analysis_manifest(result,10)
            self.assertEqual([c['summary'] for c in result['candidates']],
                             [self.candidate['summary'],other['summary']])
            self.assertEqual(len({e['event_id'] for e in result['events']}),2)
            with patch('backend.local_ai.chat',side_effect=AssertionError('saved batch must be reused')):
                resumed=discover_visual_candidates('selected',self.frames,checkpoint=checkpoint)
            self.assertEqual(resumed,result)

    def test_visual_discovery_rechecks_only_batches_with_changed_matching_audio(self):
        audio={'modality':'AUDIO','kind':'AUDIO_TEXT_SIMILARITY','start_sec':1,'end_sec':3,
               'track_index':0,'confidence':None,'payload':{'ranked_descriptions':[{'description':'laughter','score':.4}]}}
        with tempfile.TemporaryDirectory() as directory:
            checkpoint=Path(directory)/'discovery.json'
            with patch('backend.local_ai.chat',return_value={'candidates':[]}) as model:
                discover_visual_candidates('selected',self.frames,input_characters=1,checkpoint=checkpoint)
                self.assertEqual(model.call_count,2);model.reset_mock()
                discover_visual_candidates('selected',self.frames,input_characters=1,checkpoint=checkpoint,
                                           audio_observations=[audio])
                model.assert_called_once()
                self.assertEqual(model.call_args.args[2]['sampled_audio_context'][0]['track_index'],0)
                self.assertIn('fallible measurements',model.call_args.args[1]);model.reset_mock()
                audio['payload']['ranked_descriptions'][0]['score']=.7
                discover_visual_candidates('selected',self.frames,input_characters=1,checkpoint=checkpoint,
                                           audio_observations=[audio])
                model.assert_called_once();model.reset_mock()
                discover_visual_candidates('selected',self.frames,input_characters=1,checkpoint=checkpoint)
                model.assert_called_once()

    def test_audio_change_preserves_unrelated_visual_candidate_identity(self):
        audio={'modality':'AUDIO','kind':'AUDIO_TEXT_SIMILARITY','start_sec':1,'end_sec':3,
               'track_index':0,'payload':{'score':.4}}
        def model(_name,_instruction,data,**_kwargs):
            frame=data['sampled_frames'][0]
            return {'candidates':[{**self.candidate,'frame_ids':[frame['frame_id']]}]}
        with tempfile.TemporaryDirectory() as directory,patch('backend.local_ai.chat',side_effect=model):
            checkpoint=Path(directory)/'discovery.json'
            first=discover_visual_candidates('selected',self.frames,input_characters=1,checkpoint=checkpoint,
                                              audio_observations=[audio])
            audio['payload']['score']=.8
            second=discover_visual_candidates('selected',self.frames,input_characters=1,checkpoint=checkpoint,
                                               audio_observations=[audio])
        self.assertNotEqual(first['events'][0]['event_id'],second['events'][0]['event_id'])
        self.assertEqual(first['events'][1]['event_id'],second['events'][1]['event_id'])

    def test_unknown_duplicate_and_invalid_confidence_are_rejected(self):
        for changed in ({'frame_ids':['outside']},{'frame_ids':['0','0']},
                        {'independence_score':float('nan')},{'unresolved':''}):
            with patch('backend.local_ai.chat',return_value={'candidates':[{**self.candidate,**changed}]}),self.assertRaises(ValueError):
                discover_visual_candidates('selected',self.frames)

    def test_empty_transcript_uses_visual_observations_instead_of_early_no_content(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);request=root/'request.json';output=root/'output.json'
            request.write_text(json.dumps({'project':{'duration_sec':10},'transcript':[],
                'observations':[{'modality':'VISION','payload':{**f,'model':'vision',
                                  'coverage':'single_frame_only'}} for f in self.frames]}),encoding='utf-8')
            with patch('backend.local_ai.chat',side_effect=[{'candidates':[self.candidate]},{'videos':[]}]):
                produce(SimpleNamespace(input=str(request),output=str(output),ollama_model='text',vision_model='vision'))
            self.assertEqual(json.loads(output.read_text(encoding='utf-8'))['candidates'][0]['decision'],'HOLD')

    def test_no_visual_subject_is_valid_no_content(self):
        with patch('backend.local_ai.chat',return_value={'candidates':[]}):
            self.assertEqual(discover_visual_candidates('selected',self.frames),{'events':[],'candidates':[],'episodes':[]})

    def test_interrupted_visual_discovery_reuses_only_completed_batches(self):
        with tempfile.TemporaryDirectory() as directory:
            checkpoint=Path(directory)/'discovery.json'
            first={'candidates':[{**self.candidate,'frame_ids':['0']}]}
            second={'candidates':[{**self.candidate,'frame_ids':['1']}]}
            with patch('backend.local_ai.chat',side_effect=[first,RuntimeError('interrupted')]),self.assertRaises(RuntimeError):
                discover_visual_candidates('selected',self.frames,input_characters=1,checkpoint=checkpoint)
            self.assertEqual(len(json.loads(checkpoint.read_text(encoding='utf-8'))['batches']),1)
            with patch('backend.local_ai.chat',return_value=second) as model:
                result=discover_visual_candidates('selected',self.frames,input_characters=1,checkpoint=checkpoint)
            self.assertEqual(model.call_count,1)
            self.assertEqual(len(result['events']),2)
            self.assertEqual([e['mentions'][0]['start_sec'] for e in result['events']],[2,7])
            with patch('backend.local_ai.chat',side_effect=AssertionError('must reuse')):
                self.assertEqual(len(discover_visual_candidates('selected',self.frames,input_characters=1,
                    checkpoint=checkpoint)['events']),2)
            for model_name,frames in [('different',self.frames),('selected',[{**self.frames[0],'visible':'다른 화면'},self.frames[1]])]:
                with patch('backend.local_ai.chat',return_value={'candidates':[]}) as model:
                    discover_visual_candidates(model_name,frames,input_characters=1,checkpoint=checkpoint)
                self.assertEqual(model.call_count,2)

    def test_invalid_later_draft_does_not_trap_resume_on_saved_bad_plan(self):
        with tempfile.TemporaryDirectory() as directory:
            checkpoint=Path(directory)/'plan.json'
            with patch('backend.local_ai.chat',return_value={'candidates':[self.candidate]}):
                manifest=discover_visual_candidates('model',self.frames)
            draft={'title':'상태 관찰','reason':'비교','context':'관찰된 범위',
                'cuts':[{'event_id':manifest['events'][0]['event_id'],'role':'전개','connection':'관찰 비교',
                    'start_frame':'0','end_frame':'1'}]}
            with patch('backend.local_ai.chat',side_effect=[{'videos':[draft,{}]},
                    {'decision':'APPROVE','reason':'관찰 근거'}]),self.assertRaises(ValueError):
                plan_visual_candidates('model',self.frames,manifest,checkpoint=checkpoint)
            self.assertFalse(checkpoint.exists())
            self.assertEqual(manifest['episodes'],[])
            with patch('backend.local_ai.chat',return_value={'videos':[]}) as model:
                result=plan_visual_candidates('model',self.frames,manifest,checkpoint=checkpoint)
            self.assertEqual(model.call_count,1)
            self.assertEqual(result['episodes'],[])

    def test_invalid_visual_response_is_not_checkpointed(self):
        with tempfile.TemporaryDirectory() as directory:
            checkpoint=Path(directory)/'discovery.json'
            with patch('backend.local_ai.chat',return_value={'candidates':[{**self.candidate,'frame_ids':['missing']}]}),self.assertRaises(ValueError):
                discover_visual_candidates('selected',self.frames,checkpoint=checkpoint)
            self.assertFalse(checkpoint.exists())
            checkpoint.write_text('{broken',encoding='utf-8')
            with patch('backend.local_ai.chat',return_value={'candidates':[]}) as model:
                discover_visual_candidates('selected',self.frames,checkpoint=checkpoint)
            self.assertEqual(model.call_count,1)

    def test_visual_plan_creates_source_anchored_episode_without_transcript(self):
        with patch('backend.local_ai.chat',return_value={'candidates':[self.candidate]}):
            manifest=discover_visual_candidates('model',self.frames)
        eid=manifest['events'][0]['event_id']
        draft={'title':'문 상태 변화 관찰','reason':'관찰된 상태 비교','context':'동작 과정은 샘플로만 확인',
               'cuts':[{'event_id':eid,'start_frame':'0','end_frame':'1','role':'상태 전개','connection':'앞뒤 상태를 비교하는 도입'}]}
        with patch('backend.local_ai.chat',side_effect=[{'videos':[draft]},{'decision':'APPROVE','reason':'관찰 상태에 한정한 초안'}]):
            result=plan_visual_candidates('model',self.frames,manifest)
        validate_analysis_manifest(result,10)
        episode=result['episodes'][0]
        self.assertEqual(episode['timeline'][0]['source_start_sec'],2)
        self.assertEqual(episode['timeline'][0]['source_end_sec'],7)
        self.assertEqual(episode['metadata']['analysis_modality'],'visual_only')
        self.assertTrue(episode['metadata']['human_review_required'])
        self.assertNotIn('transcript',episode)
        episode['metadata']['style_edit_plan']={'music_cues':[{'path':'old'}]}
        restyled=edit_candidate({'visual_episode':episode},'model')['episode']
        self.assertNotIn('style_edit_plan',restyled['metadata'])
        self.assertEqual(restyled['timeline'],episode['timeline'])

    def test_visual_cut_cannot_use_foreign_event_boundary_or_overlap(self):
        for cut in ({'start_frame':'0','end_frame':'unknown'}, {'start_frame':'1','end_frame':'0'}):
            with patch('backend.local_ai.chat',return_value={'candidates':[self.candidate]}):
                manifest=discover_visual_candidates('model',self.frames)
            draft={'title':'상태 관찰','reason':'비교','context':'관찰된 범위',
                'cuts':[{'event_id':manifest['events'][0]['event_id'],'role':'전개','connection':'관찰 비교',**cut}]}
            with patch('backend.local_ai.chat',return_value={'videos':[draft]}),self.assertRaises(ValueError):
                plan_visual_candidates('model',self.frames,manifest)

    def test_visual_review_resumes_without_replanning_or_mutating_input(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            with patch('backend.local_ai.chat',return_value={'candidates':[self.candidate]}):
                manifest=discover_visual_candidates('model',self.frames,checkpoint=root/'discovery.json')
            eid=manifest['events'][0]['event_id']
            draft={'title':'상태 관찰','reason':'비교','context':'관찰된 범위',
                'cuts':[{'event_id':eid,'role':'전개','connection':'관찰 비교','start_frame':'0','end_frame':'1'}]}
            approved={'decision':'APPROVE','reason':'관찰에 근거한 초안'}
            checkpoint=root/'plan.json'
            with patch('backend.local_ai.chat',side_effect=[{'videos':[draft,{**draft,'title':'다른 구성'}]},approved,
                    RuntimeError('interrupted')]),self.assertRaises(RuntimeError):
                plan_visual_candidates('model',self.frames,manifest,checkpoint=checkpoint)
            self.assertEqual(manifest['episodes'],[])
            self.assertEqual(manifest['candidates'][0]['decision'],'HOLD')
            with patch('backend.local_ai.chat',side_effect=AssertionError('discovery must reuse')):
                resumed=discover_visual_candidates('model',self.frames,checkpoint=root/'discovery.json')
            self.assertEqual(resumed,manifest)
            with patch('backend.local_ai.chat',return_value={'decision':'REJECT','reason':'중복 구성'}) as model:
                result=plan_visual_candidates('model',self.frames,resumed,checkpoint=checkpoint)
            self.assertEqual(model.call_count,1)
            self.assertEqual(len(result['episodes']),1)
            self.assertEqual(result['candidates'][0]['decision'],'MAKE')
            with patch('backend.local_ai.chat',return_value={'videos':[]}) as model:
                plan_visual_candidates('model',self.frames,manifest,examples=[{'name':'새 편집법'}],checkpoint=checkpoint)
            self.assertEqual(model.call_count,1)

    def test_visual_episode_reaches_render_plan_without_generated_subtitles(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);db=Database(root/'project.db')
            project=db.create_project({'file_path':'source.mp4'})
            manifest={'events':[],'candidates':[],'episodes':[{'episode_id':'visual','candidate_ids':[],
                'target_type':'LONG','timeline':[{'source_start_sec':2,'source_end_sec':7,
                    'pacing_mode':'KEEP','scene_role':'화면 상태 비교'}],
                'metadata':{'analysis_modality':'visual_only','basic_edit_version':4,
                    'editorial_review':{'decision':'APPROVE','reason':'시각 초안'},
                    'edit_decisions':[{'action':'KEEP','reason':'관찰된 상태'}],
                    'editing_style_signature':editing_style_signature(None),
                    'style_edit_plan':{'music_cues':[{'path':'music.wav','start_sec':0,'end_sec':5,'gain_db':-8}],
                                       'sound_effect_cues':[{'path':'effect.wav','start_sec':1,'end_sec':2,'gain_db':0,'cut_index':0}]}}}]}
            plans=[]
            def render(plan,**kwargs):
                plans.append(plan)
                return {'output_path':plan.output_path}
            manager=PipelineManager(db,probe=lambda _:SimpleNamespace(to_dict=lambda:{
                'duration_sec':10,'width':1920,'height':1080,'audio_tracks':0}),
                produce=lambda *args,**kwargs:{'manifest':manifest},render_episode=render)
            try:
                manager.run_sync(project['project_id'],options={'producer_executable':['test-producer'],
                    'render':True,'output_directory':str(root/'artifacts'),'render_output_directory':str(root/'chosen')})
                self.assertEqual(db.get_project(project['project_id'])['status'],'REVIEW_PENDING')
                self.assertEqual(len(plans),1)
                self.assertIsNone(plans[0].subtitle_path)
                self.assertEqual(Path(plans[0].output_path).parent,root/'chosen')
                self.assertEqual([cue['clock_basis'] for cue in plans[0].music_cues],
                                 ['retained_source_cuts','retained_source_cuts'])
            finally:manager.shutdown()
