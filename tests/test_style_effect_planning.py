import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from backend.local_ai import apply_editing_style, editing_style_signature, produce, refine_story, source_frame_rate
from backend.render import RenderPlan, build_filter_graph, build_measurement_command, build_render_command, LoudnessTarget, RenderError


class StyleEffectPlanningTest(unittest.TestCase):
    def test_sound_asset_uses_frame_rounded_output_end_without_premature_truncation(self):
        cuts=[{'source_start_sec':10,'source_end_sec':11.04,'pacing_mode':'KEEP'},
              {'source_start_sec':10,'source_end_sec':11.04,'pacing_mode':'KEEP'}]
        episode={'timeline':cuts,'metadata':{}}
        style={'render_settings':{'sound_effects':[{'name':'반응음','description':'반응',
                 'path':'my-sound.wav','gain_db':-6,'duration_sec':2.0}]}}
        answer={'music_ranges':[],'fade_in_cuts':[],'fade_out_cuts':[],'zoom_cuts':[],
                'sound_effects':[{'asset_index':0,'cut_index':1,'anchor_index':0,'reason':'반응'}]}
        with patch('backend.local_ai.chat',return_value=answer):
            apply_editing_style('model',{'episodes':[episode]},
                [{'start_sec':10,'end_sec':10.2,'text':'반응'}],style,frame_rate=10)
        cue=episode['metadata']['style_edit_plan']['sound_effect_cues'][0]
        self.assertEqual(cue['path'],'my-sound.wav')
        self.assertEqual(cue['asset_duration_sec'],2.0)
        self.assertAlmostEqual(cue['start_sec'],1.04)
        self.assertAlmostEqual(cue['end_sec'],2.08)
        plan=RenderPlan('source','output',tuple(cuts),frame_rate=10,
                        music_cues=({**cue,'clock_basis':'retained_source_cuts'},))
        graph,_,_=build_filter_graph(plan)
        self.assertIn('atrim=duration=1.1',graph)
        self.assertIn('adelay=1000:all=1',graph)
        from backend.render import _learned_cue_clock, frame_clock
        self.assertEqual(_learned_cue_clock(plan.music_cues[0],cuts,frame_clock(plan)),(1.0,2.1))
        legacy=dict(plan.music_cues[0]);legacy.pop('asset_duration_sec')
        self.assertAlmostEqual(_learned_cue_clock(legacy,cuts,frame_clock(plan))[1],2.04)

    def test_effect_planning_uses_same_cumulative_frame_clock_as_render(self):
        cuts=[{'source_start_sec':10,'source_end_sec':11.04,'pacing_mode':'KEEP'},
              {'source_start_sec':20,'source_end_sec':28,'pacing_mode':'CUT'},
              {'source_start_sec':10,'source_end_sec':11.04,'pacing_mode':'KEEP'}]
        episode={'timeline':cuts,'metadata':{}}
        settings={'bgm_path':'selected.wav','bgm_gain_db':-8,'bgm_fade_in_sec':.5,
                  'bgm_fade_out_sec':.52,'transition_sec':.51}
        answer={'music_ranges':[{'first_cut':1,'last_cut':1,'reason':'두 번째 등장'}],
                'fade_in_cuts':[],'fade_out_cuts':[1],'zoom_cuts':[]}
        with patch('backend.local_ai.chat',return_value=answer) as model:
            apply_editing_style('model',{'episodes':[episode]},[],{'render_settings':settings},frame_rate=10)
        self.assertEqual([c['output_duration_sec'] for c in model.call_args.args[2]['cuts']],[1.0,1.1])
        self.assertEqual(model.call_args.kwargs['schema']['properties']['fade_out_cuts']['items']['enum'],[1])
        style_plan=episode['metadata']['style_edit_plan']
        graph,_,_=build_filter_graph(RenderPlan('source','out',tuple(cuts),frame_rate=10,
            transitions=tuple(style_plan['transitions']),music_cues=tuple(
                {**cue,'clock_basis':'retained_source_cuts'} for cue in style_plan['music_cues'])))
        self.assertIn('adelay=1000:all=1',graph)
        self.assertIn('fade=t=out:st=0.5900000000000001:d=0.51',graph)
        self.assertLess(graph.index('fps=fps=10:start_time=0'),graph.index('fade=t=out:'))
        invalid={**answer,'music_ranges':[{'first_cut':0,'last_cut':0,'reason':'너무 짧음'}]}
        with patch('backend.local_ai.chat',return_value=invalid),self.assertRaisesRegex(ValueError,'BGM 페이드'):
            apply_editing_style('model',{'episodes':[{'timeline':cuts,'metadata':{}}]},[],
                                {'render_settings':settings},frame_rate=10)
        first={**answer,'music_ranges':[{'first_cut':0,'last_cut':0,'reason':'첫 등장'}],
               'fade_out_cuts':[0]}
        with patch('backend.local_ai.chat',return_value=first) as model:
            apply_editing_style('model',{'episodes':[{'timeline':cuts,'metadata':{}}]},[],
                                {'render_settings':settings},frame_rate=30)
        self.assertAlmostEqual(model.call_args.args[2]['cuts'][0]['output_duration_sec'],31/30)
        self.assertEqual(model.call_args.kwargs['schema']['properties']['fade_out_cuts']['items']['enum'],[0,1])
        self.assertNotEqual(editing_style_signature({'render_settings':settings},frame_rate=10),
                            editing_style_signature({'render_settings':settings},frame_rate=30))
        self.assertEqual(source_frame_rate({'project':{'media_info':{'frame_rate':30}}}),30)
        self.assertIsNone(source_frame_rate({'project':{'media_info':{'frame_rate':None}}}))

    def test_missing_frame_rate_keeps_source_time_planning(self):
        cuts=[{'source_start_sec':10,'source_end_sec':11.04,'pacing_mode':'KEEP'}]
        episode={'timeline':cuts,'metadata':{}}
        settings={'bgm_path':'selected.wav','bgm_gain_db':-8,'bgm_fade_in_sec':.5,
                  'bgm_fade_out_sec':.52,'transition_sec':.51}
        answer={'music_ranges':[{'first_cut':0,'last_cut':0,'reason':'설명'}],
                'fade_in_cuts':[],'fade_out_cuts':[0],'zoom_cuts':[]}
        with patch('backend.local_ai.chat',return_value=answer) as model:
            apply_editing_style('model',{'episodes':[episode]},[],{'render_settings':settings})
        self.assertAlmostEqual(model.call_args.args[2]['cuts'][0]['output_duration_sec'],1.04)
        plan=episode['metadata']['style_edit_plan']
        graph,_,_=build_filter_graph(RenderPlan('source','out',tuple(cuts),
            transitions=tuple(plan['transitions']),music_cues=tuple(
                {**cue,'clock_basis':'retained_source_cuts'} for cue in plan['music_cues'])))
        self.assertIn('fade=t=out:',graph)
        self.assertNotIn('fps=fps=',graph)

    def test_reediting_passes_frame_rate_to_effect_planner(self):
        from backend.episode_edit_worker import edit_candidate
        episode={'timeline':[{'source_start_sec':0,'source_end_sec':1,'pacing_mode':'KEEP'}],
                 'metadata':{'analysis_modality':'visual_only','editorial_review':{'decision':'APPROVE'}}}
        with patch('backend.episode_edit_worker.apply_editing_style') as planner:
            edit_candidate({'visual_episode':episode,'frame_rate':29.97,'editing_style':{}},'model')
        self.assertEqual(planner.call_args.args[-1],29.97)

    def test_effects_follow_retained_playback_order_with_repeated_cuts(self):
        cuts=[{'source_start_sec':10,'source_end_sec':12,'pacing_mode':'KEEP','marker':'첫 등장'},
              {'source_start_sec':20,'source_end_sec':28,'pacing_mode':'CUT','visual_effect':{'type':'old'}},
              {'source_start_sec':10,'source_end_sec':13,'pacing_mode':'KEEP','marker':'두 번째 등장'}]
        episode={'timeline':cuts,'metadata':{'title':'반복 장면', 'visual_evidence':[
            {'source_time_sec':21,'visible':'제외된 화면'}, {'source_time_sec':11,'visible':'유지한 화면'}]}}
        style={'render_settings':{'bgm_path':'selected-music.wav','bgm_gain_db':-9,
               'bgm_fade_in_sec':0,'bgm_fade_out_sec':0,'transition_sec':.2,'zoom_ratio':1.2,
               'sound_effects':[{'name':'선택한 효과음','description':'반응 강조',
                                  'path':'selected-sound.wav','gain_db':-6,'duration_sec':.5}]}}
        answer={'music_ranges':[{'first_cut':1,'last_cut':1,'reason':'두 번째 등장'}],
                'fade_in_cuts':[1],'fade_out_cuts':[],'zoom_cuts':[1],
                'sound_effects':[{'asset_index':0,'cut_index':1,'anchor_index':0,'reason':'반응'}]}
        rows=[{'start_sec':10,'end_sec':11,'text':'반응'}]
        with patch('backend.local_ai.chat',return_value=answer) as model:
            apply_editing_style('model',{'episodes':[episode]},rows,style,frame_rate=10)
        supplied=model.call_args.args[2]['cuts']
        self.assertEqual([(c['source_start_sec'],c['source_end_sec']) for c in supplied],[(10,12),(10,13)])
        self.assertEqual([c['cut_index'] for c in supplied],[0,1])
        self.assertEqual(episode['metadata']['visual_evidence'],[{'source_time_sec':11,'visible':'유지한 화면'}])
        self.assertEqual(cuts[1]['visual_effect'],{'type':'old'})
        self.assertEqual(cuts[2]['visual_effect'],{'type':'zoom','ratio':1.2})
        self.assertEqual([c['marker'] for c in (cuts[0],cuts[2])],['첫 등장','두 번째 등장'])
        plan=episode['metadata']['style_edit_plan']
        music=plan['music_cues'][0]; sound=plan['sound_effect_cues'][0]
        self.assertEqual((music['path'],music['start_sec'],music['end_sec']),('selected-music.wav',2,5))
        self.assertEqual((sound['path'],sound['start_sec'],sound['end_sec']),('selected-sound.wav',2,2.5))
        self.assertEqual(plan['transitions'],[{'cut_index':1,'type':'fade_in','duration_sec':.2}])
        graph,_,_=build_filter_graph(RenderPlan('source.mp4','output.mp4',tuple(cuts),frame_rate=10,
            music_cues=tuple({**cue,'clock_basis':'retained_source_cuts'} for cue in (music,sound)),
            transitions=tuple(plan['transitions'])))
        self.assertIn('adelay=2000:all=1',graph)
        self.assertIn('fade=t=in:st=0:d=0.2',graph)

    def test_all_discarded_cuts_do_not_create_an_effect_plan(self):
        episode={'timeline':[{'source_start_sec':2,'source_end_sec':4,'pacing_mode':'CUT'}],
                 'metadata':{'visual_evidence':[{'source_time_sec':3,'visible':'제외 화면'}]}}
        style={'render_settings':{'zoom_ratio':1.2}}
        examples=[{'style_observations':[{'kind':'framing','description':'확대'}]}]
        with patch('backend.local_ai.chat') as model:
            apply_editing_style('model',{'episodes':[episode]},[],style,examples,frame_rate=30)
        model.assert_not_called()
        self.assertEqual(episode['metadata']['style_edit_plan'],{'music_cues':[],'transitions':[]})
        self.assertEqual(episode['metadata']['visual_evidence'],[])
        self.assertEqual(episode['metadata']['learning_effect_application'][0]['action'],'UNAVAILABLE')
        self.assertNotIn('visual_effect',episode['timeline'][0])

    def test_planner_knows_music_is_available_without_receiving_its_path(self):
        manifest={'episodes':[{'timeline':[{'source_start_sec':2,'source_end_sec':8}],
                               'metadata':{'title':'설명'}}]}
        style={'render_settings':{'bgm_path':'private/path/music.wav','bgm_gain_db':-8,
                 'bgm_fade_in_sec':0,'bgm_fade_out_sec':0}}
        answer={'music_ranges':[{'first_cut':0,'last_cut':0,'reason':'설명을 뒷받침'}],
                'fade_in_cuts':[],'fade_out_cuts':[],'zoom_cuts':[]}
        with patch('backend.local_ai.chat',return_value=answer) as model:
            apply_editing_style('model',manifest,[],style)
        available=model.call_args.args[2]['available_settings']
        self.assertIs(available['bgm_available'],True)
        self.assertNotIn('bgm_path',available)
        self.assertNotIn('private/path/music.wav',json.dumps(model.call_args.args[2]))
        self.assertEqual(manifest['episodes'][0]['metadata']['style_edit_plan']['music_cues'][0]['path'],
                         'private/path/music.wav')

    def test_planner_knows_music_is_unavailable_and_cannot_select_it(self):
        manifest={'episodes':[{'timeline':[{'source_start_sec':2,'source_end_sec':8}],
                               'metadata':{'title':'설명'}}]}
        style={'render_settings':{'transition_sec':.2}}
        answer={'music_ranges':[],'fade_in_cuts':[],'fade_out_cuts':[],'zoom_cuts':[]}
        with patch('backend.local_ai.chat',return_value=answer) as model:
            apply_editing_style('model',manifest,[],style)
        self.assertIs(model.call_args.args[2]['available_settings']['bgm_available'],False)
        self.assertEqual(model.call_args.kwargs['schema']['properties']['music_ranges']['maxItems'],0)
        invalid={**answer,'music_ranges':[{'first_cut':0,'last_cut':0,'reason':'음악'}]}
        with patch('backend.local_ai.chat',return_value=invalid),self.assertRaisesRegex(ValueError,'BGM 파일 없이'):
            apply_editing_style('model',manifest,[],style)

    def test_pacing_rules_reach_dialogue_edit_decision(self):
        rules = {'pacing': '결말을 이해하는 데 필요한 준비 과정 유지'}
        examples=[{'instruction':'상황 설명을 남긴 뒤 반응 연결'}]
        story = {'summary':'사건','ranges':[{'first':0,'last':0}], 'selected_editing_rules':rules,
                 'reviewed_editing_examples':examples}
        with patch('backend.local_ai.chat', return_value={'decisions':[
                {'first':0,'last':0,'action':'KEEP','reason':'필요한 맥락'}]}) as call:
            refine_story('model', story, [{'start_sec':0,'end_sec':2,'text':'준비하자'}])
        self.assertEqual(call.call_args.args[2]['selected_editing_rules'], rules)
        self.assertEqual(call.call_args.args[2]['reviewed_editing_examples'], examples)

    @patch('backend.local_ai.get_local_model_digest', return_value='test-model-digest')
    def test_learned_rules_plan_music_in_new_output_time(self, _digest):
        story={'summary':'사건','reason':'반응 연결','independence_score':.8,
               'ranges':[{'first':1,'last':1},{'first':0,'last':0}]}
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            payload={'production_mode':'highlights','project':{'media_info':{'frame_rate':30}},
                     'transcript':[{'start_sec':2,'end_sec':5,'text':'배경'}, {'start_sec':50,'end_sec':62,'text':'반응'}],
                     'reviewed_editing_examples':[{'instruction':'설명에서 음악 시작',
                         'style_observations':[{'kind':'audio','start_sec':120,'end_sec':130,
                             'description':'설명 중 음악 등장','reviewed':True,'basis':'clap_audio_similarity'}],
                         'observation_limitations':['정확한 음악 시작 시각은 미확정']}],
                     'editing_style':{'name':'사람 A','rules':{'audio':'상황 설명에서 음악 시작'},
                                      'render_settings':{'bgm_path':'user-music.wav','bgm_gain_db':-8,'bgm_fade_in_sec':.2,'bgm_fade_out_sec':.3,'transition_sec':.2,'zoom_ratio':1.2}}}
            (root/'input.json').write_text(json.dumps(payload),encoding='utf-8')
            args=SimpleNamespace(input=str(root/'input.json'),output=str(root/'output.json'),ollama_model='test')
            decisions={'music_ranges':[{'first_cut':1,'last_cut':1,'reason':'배경 설명'}],'fade_in_cuts':[1],'zoom_cuts':[0]}
            decisions['learning_decisions']={'0:0':{'action':'PLANNED','reason':'새 영상의 배경 설명에 음악을 사용',
                'effects':[{'kind':'music_ranges','index':0}]}}
            with patch('backend.local_ai.chat',side_effect=[{'stories':[story]},{'stories':[{**story,'evidence_ids':['e0']}]},{'decisions':[{'first':1,'last':1,'action':'KEEP','reason':'반응'},{'first':0,'last':0,'action':'KEEP','reason':'배경'}]},{'decision':'APPROVE','reason':'맥락 있음','keep_cut_ids':[0,1]},decisions]) as call:
                produce(args)
            evidence = call.call_args.args[2]['cuts']
            self.assertEqual(call.call_args.args[2]['reviewed_editing_examples'],
                             payload['reviewed_editing_examples'])
            self.assertEqual([cut['dialogue'] for cut in evidence], [['반응'], ['배경']])
            self.assertIn('schema', call.call_args.kwargs)
            episode=json.loads((root/'output.json').read_text(encoding='utf-8'))['episodes'][0]
            self.assertEqual(episode['metadata']['editing_style_signature'],
                             editing_style_signature(payload['editing_style'],payload['reviewed_editing_examples'],30))
            cue=episode['metadata']['style_edit_plan']['music_cues'][0]
            self.assertEqual((cue['start_sec'],cue['end_sec']),(12,15))
            application=episode['metadata']['learning_effect_application'][0]
            self.assertEqual(application['effects'][0]['placement']['first_cut'],1)
            self.assertEqual(application['reference']['observation']['start_sec'],120)
            self.assertEqual(episode['timeline'][0]['visual_effect']['ratio'],1.2)
            decisions['music_ranges'][0]['last_cut']=99
            with patch('backend.local_ai.chat',return_value=decisions),self.assertRaises(ValueError):produce(args)
            for invalid in [
                {'zoom_cuts': [0, 0]},
                {'fade_in_cuts': [True]},
                {'music_ranges': [{'first_cut': 0, 'last_cut': 1}, {'first_cut': 1, 'last_cut': 1}]},
            ]:
                with self.subTest(invalid=invalid), patch('backend.local_ai.chat', return_value=invalid), self.assertRaises(ValueError):
                    produce(args)

    def test_measurement_and_render_both_include_bgm_and_reject_invalid_timing(self):
        with tempfile.TemporaryDirectory() as directory:
            audio=Path(directory)/'music.wav';audio.touch()
            cuts=({'source_start_sec':0,'source_end_sec':4},)
            cue={'path':str(audio),'start_sec':1,'end_sec':3,'gain_db':-6,'fade_in_sec':.2,'fade_out_sec':.3}
            plan=RenderPlan('source.mp4','output.mp4',cuts,music_cues=(cue,))
            for command in (build_measurement_command(plan,LoudnessTarget()),build_render_command(plan)):
                self.assertIn(str(audio.resolve()),command)
                self.assertIn('adelay=1000:all=1',command[command.index('-filter_complex')+1])
            cue['end_sec']=8
            with self.assertRaises(RenderError):build_render_command(plan)
