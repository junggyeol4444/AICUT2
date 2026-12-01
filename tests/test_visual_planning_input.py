import json
import hashlib
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from backend.local_ai import build_manifest, produce, select_evidence, proposal_frame_evidence, discover_chunk, sampled_visual_context


class VisualPlanningInputTest(unittest.TestCase):
    def test_audio_context_is_timed_source_evidence_not_speech(self):
        chunk=[{'id':0,'start':1,'end':3,'text':'대사'}]
        audio=[{'kind':'audio_event','start_sec':1.5,'end_sec':2.5,'track_index':1,
                'confidence':.7,'payload':{'label':'laughter','uncertainty':'후보'}}]
        with patch('backend.local_ai.chat',return_value={'stories':[]}) as model:
            discover_chunk('model','지시',chunk,[],'5m',audio_context=audio)
        self.assertEqual(model.call_args.args[2]['audio_context'],audio)
        self.assertEqual(model.call_args.args[2]['transcript'],chunk)
        self.assertIn('not dialogue',model.call_args.args[1])
        self.assertIn('cannot authorize transcript IDs',model.call_args.args[1])

    def test_audio_context_rechecks_only_affected_discovery_chunks(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory); request=root/'input.json'; output=root/'output.json'
            rows=[{'start_sec':0,'end_sec':2,'text':'a'*7000},
                  {'start_sec':20,'end_sec':22,'text':'b'*7000}]
            data={'project':{},'transcript':rows,'observations':[]}
            args=SimpleNamespace(input=str(request),output=str(output),ollama_model='model',vision_model=None)
            audio={'modality':'AUDIO','kind':'audio_event','start_sec':20,'end_sec':21,
                   'track_index':1,'confidence':.7,'payload':{'label':'laugh'}}
            def write():request.write_text(json.dumps(data,ensure_ascii=False),encoding='utf-8')
            with patch('backend.local_ai.get_local_model_digest',return_value='digest'), \
                 patch('backend.local_ai.discover_chunk',return_value={'stories':[]}) as discover:
                write();produce(args)
                self.assertEqual(discover.call_count,2)
                discover.reset_mock();data['observations']=[audio];write();produce(args)
                self.assertEqual(discover.call_count,1)
                self.assertEqual(discover.call_args.kwargs['audio_context'][0]['payload'],{'label':'laugh'})
                discover.reset_mock();audio['payload']={'label':'cheer'};write();produce(args)
                self.assertEqual(discover.call_count,1)
                self.assertEqual(discover.call_args.kwargs['audio_context'][0]['payload'],{'label':'cheer'})
                discover.reset_mock();data['observations']=[];write();produce(args)
                self.assertEqual(discover.call_count,1)
                self.assertNotIn('audio_context',discover.call_args.kwargs)

    def test_memory_uses_current_audio_instead_of_all_saved_audio(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);request=root/'input.json';output=root/'output.json'
            old={'modality':'AUDIO','kind':'SIGNAL_WINDOW','start_sec':0,'end_sec':1,'payload':{'id':'old'}}
            current={'modality':'AUDIO','kind':'SIGNAL_WINDOW','start_sec':1,'end_sec':2,'payload':{'id':'new'}}
            vision={'modality':'VISION','kind':'OTHER','start_sec':0,'end_sec':1,'payload':{}}
            request.write_text(json.dumps({'project':{},'transcript':[{'start_sec':0,'end_sec':2,'text':'대사'}],
                'observations':[old,current,vision],'audio_discovery_observations':[current],
                'production_mode':'longform'}),encoding='utf-8')
            args=SimpleNamespace(input=str(request),output=str(output),ollama_model='model',vision_model=None)
            with patch('backend.local_ai.get_local_model_digest',return_value=None), \
                 patch('backend.local_ai.discover_chunk',return_value={'stories':[]}), \
                 patch('backend.local_ai.memory_event_proposals',return_value=[]) as memory:
                produce(args)
            self.assertEqual(memory.call_args.args[3],[vision,current])

    def test_speechless_visual_discovery_receives_current_audio_separately(self):
        from backend.local_ai import ModelEvidenceUncertain
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);request=root/'input.json';output=root/'output.json'
            frame={'modality':'VISION','payload':{'source_time_sec':1,'model':'vision','visible':'화면',
                'uncertain':'움직임 미확인','coverage':'single_frame_only'}}
            sound={'modality':'AUDIO','kind':'AUDIO_TEXT_SIMILARITY','start_sec':0,'end_sec':2,
                   'payload':{'ranked_descriptions':[{'description':'laughter','score':.5}]}}
            data={'project':{'duration_sec':3},'transcript':[],'observations':[frame,sound],
                  'audio_discovery_observations':[sound]}
            args=SimpleNamespace(input=str(request),output=str(output),ollama_model='model',vision_model='vision')
            def write():request.write_text(json.dumps(data,ensure_ascii=False),encoding='utf-8')
            candidate={'events':[],'candidates':[{'candidate_id':'candidate','event_ids':[],
                'summary':'화면','decision':'HOLD','independence_score':.5,'decision_reason':'추가 검토'}],'episodes':[]}
            with patch('backend.local_ai.get_local_model_digest',return_value=None), \
                 patch('backend.local_ai.discover_visual_candidates',return_value=candidate) as discover, \
                 patch('backend.local_ai.plan_visual_candidates',return_value=candidate), \
                 patch('backend.local_ai.discover_audio_candidates',return_value=None) as audio_discovery:
                write();produce(args)
                self.assertEqual(discover.call_args.kwargs['audio_observations'],[sound])
                discover.return_value={'events':[],'candidates':[],'episodes':[]}
                with self.assertRaisesRegex(ModelEvidenceUncertain,'콘텐츠 없음으로 확정하지 않습니다'):
                    produce(args)
                data['observations']=[sound];write()
                audio_discovery.return_value=candidate
                produce(args)
                self.assertEqual(audio_discovery.call_args.args[1],[sound])

    def test_oversized_audio_context_is_split_without_losing_observations(self):
        from backend.local_ai import ModelInputTooLarge, ModelEvidenceUncertain
        chunk=[{'id':0,'start':0,'end':1,'text':'말'}]
        sounds=[{'kind':'signal','start_sec':i,'end_sec':i+1,'payload':{'id':i}} for i in range(4)]
        seen=[]
        story={'summary':'대화','reason':'대사 근거','context':'상황','independence_score':.5,
               'ranges':[{'first':0,'last':0,'reason':'발화'}]}
        def model(_model,instruction,data,**_kwargs):
            subset=data['audio_context']
            if len(subset)>1:raise ModelInputTooLarge('입력 한도')
            self.assertIn('only part of the audio observations',instruction)
            seen.append(subset[0]['payload']['id'])
            return {'stories':[story]}
        with patch('backend.local_ai.chat',side_effect=model):
            result=discover_chunk('model','지시',chunk,[],'5m',audio_context=sounds)
        self.assertEqual(seen,[0,1,2,3])
        self.assertEqual(len(result['stories']),1)
        self.assertEqual(result['stories'][0]['audio_context_scope'],'partial')
        def empty(_model,_instruction,data,**_kwargs):
            if len(data['audio_context'])>1:raise ModelInputTooLarge('입력 한도')
            return {'stories':[]}
        with patch('backend.local_ai.chat',side_effect=empty),self.assertRaises(ModelEvidenceUncertain):
            discover_chunk('model','지시',chunk,[],'5m',audio_context=sounds)

    def test_audio_split_resume_reuses_validated_batches_after_failure(self):
        from backend.local_ai import ModelInputTooLarge
        chunk=[{'id':0,'start':0,'end':1,'text':'대사'}]
        sounds=[{'kind':'signal','start_sec':i,'end_sec':i+1,'payload':{'id':i}} for i in range(3)]
        story={'summary':'대화','reason':'대사 근거','context':'상황','independence_score':.5,
               'ranges':[{'first':0,'last':0,'reason':'발화'}]}
        calls=[];fail=[True]
        def model(_model,_instruction,data,**_kwargs):
            subset=data['audio_context'];calls.append(tuple(item['payload']['id'] for item in subset))
            if len(subset)>1:raise ModelInputTooLarge('입력 한도')
            if subset[0]['payload']['id']==1 and fail[0]:
                fail[0]=False;raise OSError('중단')
            return {'stories':[story]}
        with tempfile.TemporaryDirectory() as directory,patch('backend.local_ai.chat',side_effect=model):
            checkpoint=Path(directory)/'audio.json'
            with self.assertRaisesRegex(OSError,'중단'):
                discover_chunk('model','지시',chunk,[],'5m',audio_context=sounds,audio_checkpoint=checkpoint)
            self.assertIn((0,),calls);calls.clear()
            result=discover_chunk('model','지시',chunk,[],'5m',audio_context=sounds,audio_checkpoint=checkpoint)
        self.assertNotIn((0,),calls)
        self.assertNotIn((0,1,2),calls)
        self.assertEqual(result['stories'][0]['audio_context_scope'],'partial')

    def test_damaged_audio_checkpoint_retries_only_its_batch(self):
        chunk=[{'id':0,'start':0,'end':1,'text':'대사'}]
        sounds=[{'kind':'signal','start_sec':0,'end_sec':1,'payload':{'id':0}}]
        story={'summary':'대화','reason':'대사 근거','context':'상황','independence_score':.5,
               'ranges':[{'first':0,'last':0,'reason':'발화'}]}
        with tempfile.TemporaryDirectory() as directory:
            checkpoint=Path(directory)/'audio.json'
            with patch('backend.local_ai.chat',return_value={'stories':[story]}):
                discover_chunk('model','지시',chunk,[],'5m',audio_context=sounds,audio_checkpoint=checkpoint)
            saved=json.loads(checkpoint.read_text(encoding='utf-8'))
            saved[next(iter(saved))]={'stories':[{'ranges':[{}]}]}
            checkpoint.write_text(json.dumps(saved),encoding='utf-8')
            with patch('backend.local_ai.chat',return_value={'stories':[story]}) as model:
                result=discover_chunk('model','지시',chunk,[],'5m',audio_context=sounds,audio_checkpoint=checkpoint)
            self.assertEqual(result['stories'],[story])
            model.assert_called_once()

    def test_malformed_discovery_does_not_become_no_content(self):
        chunk=[{'id':0,'start':0,'end':1,'text':'대사'}]
        with patch('backend.local_ai.chat',return_value={'stories':[{'ranges':[{}]}]}) as model:
            with self.assertRaisesRegex(ValueError,'완료된 구간'):
                discover_chunk('model','지시',chunk,[],'5m')
        self.assertEqual(model.call_count,2)

    def test_mixed_source_keeps_visual_candidates_without_fabricating_dialogue_or_cuts(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory); request=root/'input.json'; output=root/'output.json'
            rows=[{'start_sec':2,'end_sec':4,'text':'시작'},
                  {'start_sec':8,'end_sec':10,'text':'마무리'}]
            def sample(time):
                return {'modality':'VISION','payload':{'source_time_sec':time,'model':'vision',
                    'visible':f'{time}초 화면','uncertain':'움직임 미확인','coverage':'single_frame_only'}}
            request.write_text(json.dumps({'project':{'duration_sec':12},'transcript':rows,
                'observations':[sample(t) for t in (0,3,6,9,11)]}),encoding='utf-8')
            args=SimpleNamespace(input=str(request),output=str(output),ollama_model='model',vision_model='vision')
            answer={'candidates':[{'summary':'화면 사건','reason':'화면 관찰','unresolved':'동작 미확인',
                                  'independence_score':.5,'frame_ids':['0','2','4']}]}
            with patch('backend.local_ai.get_local_model_digest',return_value=None), \
                 patch('backend.local_ai.discover_chunk',return_value={'stories':[]}), \
                 patch('backend.local_ai.chat',return_value=answer) as chat:
                produce(args)
            supplied=chat.call_args.args[2]['sampled_frames']
            self.assertEqual([f['source_time_sec'] for f in supplied],[0,3,6,9,11])
            self.assertIn('including during these sampled frames',chat.call_args.args[1])
            manifest=json.loads(output.read_text(encoding='utf-8'))
            self.assertEqual(manifest['episodes'],[])
            self.assertEqual(manifest['candidates'][0]['decision'],'HOLD')
            self.assertIn('연결과 편집 순서는 아직 기획되지 않았습니다',manifest['candidates'][0]['decision_reason'])
            self.assertEqual([m['start_sec'] for m in manifest['events'][0]['mentions']],[0,6,11])
            from backend.database import Database
            db=Database(root/'workspace.db')
            project=db.create_project({'file_path':str(root/'source.mkv')})['project_id']
            db.set_media_info(project,{'duration_sec':12,'audio_tracks':1})
            db.import_analysis(project,manifest)
            stored=db.analysis_input(project)
            self.assertEqual(stored['candidates'][0]['decision'],'HOLD')
            self.assertEqual([m['start_sec'] for m in stored['events'][0]['mentions']],[0,6,11])

    def test_late_frame_for_overlapping_dialogue_is_available_with_no_context_windows(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory); request=root/'input.json'; output=root/'output.json'
            rows=[{'start_sec':0,'end_sec':10,'text':'긴 발화'},
                  {'start_sec':2,'end_sec':3,'text':'짧은 발화'}]
            sample={'modality':'VISION','payload':{'source_time_sec':8,'model':'vision',
                'visible':'후반 화면','uncertain':'동작 미확인','coverage':'single_frame_only'}}
            request.write_text(json.dumps({'project':{},'transcript':rows,'observations':[sample]}),encoding='utf-8')
            args=SimpleNamespace(input=str(request),output=str(output),ollama_model='model',vision_model='vision')
            with patch('backend.local_ai.get_local_model_digest',return_value='digest'), \
                 patch('backend.local_ai.discover_visual_candidates',return_value={'events':[],'candidates':[],'episodes':[]}), \
                 patch('backend.local_ai.discover_chunk',return_value={'stories':[]}) as discover:
                produce(args)
                self.assertEqual([f['source_time_sec'] for f in discover.call_args.kwargs['visual_context']],[8])
                produce(args)
                self.assertEqual(discover.call_count,1)

    def test_overlapping_dialogue_keeps_late_context_and_migrates_only_affected_chunk(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            rows=[{'start_sec':0,'end_sec':10,'text':'a'*5000},
                  {'start_sec':2,'end_sec':3,'text':'b'*2000},
                  {'start_sec':20,'end_sec':24,'text':'c'*6000}]
            windows=[{'start_sec':8,'end_sec':9,'summary':'긴 발화 후반의 상황'},
                     {'start_sec':20,'end_sec':24,'summary':'다른 묶음의 상황'}]
            request=root/'input.json'; output=root/'output.json'
            request.write_text(json.dumps({'project':{},'transcript':rows,'understanding_windows':windows}),encoding='utf-8')
            args=SimpleNamespace(input=str(request),output=str(output),ollama_model='model',vision_model=None)
            with patch('backend.local_ai.get_local_model_digest',return_value='digest'), \
                 patch('backend.local_ai.discover_chunk',return_value={'stories':[]}) as discover:
                produce(args)
                self.assertEqual(discover.call_count,2)
                self.assertEqual(discover.call_args_list[0].kwargs['broadcast_context'],[windows[0]])
                instruction=discover.call_args_list[0].args[1]
                suffix='\nConsider the user-reviewed editing examples as style preferences; do not copy their content or timings. Keep summaries concise; ranges carry the evidence.'
                self.assertTrue(instruction.endswith(suffix))
                original_instruction=instruction[:-len(suffix)]
                old_signature=hashlib.sha256(json.dumps(['discovery-v2-visual-context',rows,[],None,windows,[],
                    'model','digest',original_instruction],sort_keys=True,ensure_ascii=False).encode()).hexdigest()
                checkpoint=output.with_suffix('.proposals.json')
                cache=json.loads(checkpoint.read_text(encoding='utf-8'))
                cache['signature']=old_signature
                checkpoint.write_text(json.dumps(cache,ensure_ascii=False),encoding='utf-8')
                discover.reset_mock()
                produce(args)
                self.assertEqual(discover.call_count,1)
                self.assertEqual(discover.call_args.kwargs['broadcast_context'],[windows[0]])
                updated=json.loads(checkpoint.read_text(encoding='utf-8'))
                self.assertNotEqual(updated['signature'],old_signature)
                self.assertEqual(updated['chunks'],[[],[]])

    def test_overlapping_speech_preserves_full_cut_and_its_visual_observations(self):
        rows=[{'start_sec':0,'end_sec':10,'text':'긴 발화'},
              {'start_sec':2,'end_sec':3,'text':'겹치는 짧은 발화'}]
        story={'summary':'대화','reason':'맥락','independence_score':0.5,
               'ranges':[{'first':0,'last':1}]}
        result=build_manifest([story],rows)
        self.assertEqual(result['episodes'][0]['timeline'][0]['source_end_sec'],10)
        observations=[{'modality':'VISION','payload':{'source_time_sec':8,'model':'selected',
            'visible':'대화 중 화면','uncertain':'행동 미확인','coverage':'single_frame_only'}}]
        with patch('backend.local_ai.observe_story_frames') as observe:
            frames=proposal_frame_evidence('selected','ffmpeg','source',story,rows,observations)
        observe.assert_not_called()
        self.assertEqual([frame['source_time_sec'] for frame in frames],[8])

    def test_overlapping_forward_dialogue_does_not_duplicate_video_and_reverse_order_is_kept(self):
        rows=[{'start_sec':0,'end_sec':10,'text':'긴 발화'},
              {'start_sec':2,'end_sec':3,'text':'겹친 답변'},
              {'start_sec':8,'end_sec':12,'text':'이어지는 대화'}]
        story={'summary':'대화','reason':'맥락','independence_score':0.5,
               'ranges':[{'first':0,'last':0},{'first':1,'last':1},{'first':2,'last':2}],
               'chapter_plan':[{'ranges':[{'first':0,'last':2}]}]}
        forward=build_manifest([story],rows)['episodes'][0]['timeline']
        self.assertEqual([(cut['source_start_sec'],cut['source_end_sec']) for cut in forward],[(0,12)])
        story['ranges']=[{'first':2,'last':2},{'first':0,'last':0}]
        reverse=build_manifest([story],rows)['episodes'][0]['timeline']
        self.assertEqual([(cut['source_start_sec'],cut['source_end_sec']) for cut in reverse],[(8,12),(0,10)])
        story['ranges']=[{'first':0,'last':0},{'first':1,'last':1}]
        story['chapter_plan']=[{'ranges':[{'first':0,'last':0}]},{'ranges':[{'first':1,'last':1}]}]
        separate=build_manifest([story],rows)['episodes'][0]['timeline']
        self.assertEqual([(cut['source_start_sec'],cut['source_end_sec']) for cut in separate],[(0,10),(2,3)])
        del story['chapter_plan']
        ambiguous=build_manifest([story],rows)['episodes'][0]['timeline']
        self.assertEqual([(cut['source_start_sec'],cut['source_end_sec']) for cut in ambiguous],[(0,10),(2,3)])

    def test_discovery_receives_timed_frames_separately_from_spoken_evidence(self):
        chunk=[{'id':7,'start':10,'end':12,'text':'이게 아직 안 됐네'}]
        frames=[{'source_time_sec':11,'visible':'설정 화면','uncertain':'성공 여부 불명'}]
        with patch('backend.local_ai.chat',return_value={'stories':[]}) as call:
            discover_chunk('model','instruction',chunk,[],0,visual_context=frames)
        data=call.call_args.args[2]
        self.assertEqual(data['transcript'],chunk)
        self.assertEqual(data['sampled_visual_context'],frames)
        self.assertEqual(call.call_args.kwargs['schema']['properties']['stories']['items']
                         ['properties']['ranges']['items']['properties']['first']['enum'],[7])

    def test_visual_context_is_filtered_by_model_range_and_finite_timestamp(self):
        def frame(time,model='selected'):
            return {'modality':'VISION','payload':{'source_time_sec':time,'model':model,
                'visible':'상태','uncertain':'결과 미확인','coverage':'single_frame_only'}}
        observations=[frame(12),frame(10),frame(10),frame(20),frame(float('nan')),frame(11,'other')]
        result=sampled_visual_context(observations,'selected',10,20)
        self.assertEqual([f['source_time_sec'] for f in result],[10,12])
        self.assertEqual(sampled_visual_context(observations,None,10,20),[])

    def test_source_observation_precedes_global_selection(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);source=root/'source.mkv';source.touch()
            request=root/'input.json'
            request.write_text(json.dumps({'project':{'file_path':str(source)},
                'transcript':[{'start_sec':0,'end_sec':2,'text':'아직 준비 중입니다'}]}),encoding='utf-8')
            args=SimpleNamespace(input=str(request),output=str(root/'output.json'),
                ollama_model='text',vision_model='vision',ffmpeg='ffmpeg')
            story={'summary':'준비 중','context':'완료 여부 미확인','reason':'과정',
                   'independence_score':.5,'ranges':[{'first':0,'last':0,'reason':'준비'}]}
            observations=[{'source_time_sec':1,'range_index':0,'visible':'설정 화면','uncertain':'실행 결과 알 수 없음'}]
            order=[]
            def observe(*args,**kwargs):
                order.append('observe');return observations
            def select(model,proposed,examples,**kwargs):
                order.append('select');self.assertEqual(proposed[0]['visual_evidence'],observations);return []
            with patch('backend.local_ai.discover_chunk',return_value={'stories':[story]}),patch(
                    'backend.local_ai.observe_story_frames',side_effect=observe),patch(
                    'backend.local_ai.select_evidence',side_effect=select):
                produce(args)
            self.assertEqual(order,['observe','select'])

    def test_visual_uncertainty_reaches_planner_without_changing_ranges(self):
        proposed=[{'summary':'준비','ranges':[{'first':0,'last':0}],
                   'visual_evidence':[{'visible':'설정 화면','uncertain':'진행 결과는 확인 불가'}]}]
        with patch('backend.local_ai.chat',return_value={'stories':[]}) as call:
            self.assertEqual(select_evidence('model',proposed,[]),[])
        self.assertEqual(call.call_args.args[2]['proposals'][0]['sampled_visual_evidence'],proposed[0]['visual_evidence'])
        self.assertEqual(proposed[0]['ranges'],[{'first':0,'last':0}])

    def test_reuses_selected_model_frames_only_inside_each_source_cut(self):
        rows=[{'start_sec':0,'end_sec':2},{'start_sec':8,'end_sec':10}]
        story={'ranges':[{'first':0,'last':0},{'first':1,'last':1}]}
        def sample(time,model='selected'):
            return {'modality':'VISION','payload':{'source_time_sec':time,'model':model,
                'visible':'관찰','uncertain':'결과 불명','coverage':'single_frame_only'}}
        observations=[sample(1),sample(1),sample(5),sample(9,'old-model')]
        with patch('backend.local_ai.observe_story_frames',return_value=[{
                'source_time_sec':9,'range_index':0,'visible':'새 관찰','uncertain':'결과 불명'}]) as call:
            result=proposal_frame_evidence('selected','ffmpeg','source',story,rows,observations)
        self.assertEqual(call.call_args.args[3]['ranges'],[story['ranges'][1]])
        self.assertEqual([(r['range_index'],r['source_time_sec']) for r in result],[(0,1),(1,9)])
        self.assertEqual(result[1]['visible'],'새 관찰')
