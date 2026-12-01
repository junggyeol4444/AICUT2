import copy
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from backend.editing_styles import validate_style, merge_learning_render_settings
from backend.local_ai import apply_editing_style
from backend.media import probe_sound_effect, _sound_duration, MediaProbeError
from backend.render import RenderPlan, build_render_command


class SoundEffectsTest(unittest.TestCase):
    def test_additional_learning_keeps_old_sounds_and_updates_matching_asset(self):
        first={'name':'반응','path':'reaction.wav','gain_db':-6}
        other={'name':'전환','path':'transition.wav','gain_db':-8}
        previous={'sound_effects':[first],'zoom_ratio':1.2}
        merged=merge_learning_render_settings(previous,{'sound_effects':[other,{**first,'gain_db':-10}]})
        self.assertEqual(merged['sound_effects'],[{**first,'gain_db':-10},other])
        self.assertEqual(previous['sound_effects'],[first])
        self.assertEqual(merged['zoom_ratio'],1.2)

    def test_empty_effect_list_during_additional_learning_keeps_prior_assets(self):
        sound={'name':'반응','path':'reaction.wav','gain_db':-6}
        previous={'sound_effects':[sound]}
        self.assertEqual(merge_learning_render_settings(previous,{'sound_effects':[]})['sound_effects'],[sound])
        with self.assertRaises(ValueError):
            merge_learning_render_settings(previous,{'sound_effects':None})

    def test_missing_audio_has_actionable_validation_error(self):
        with self.assertRaisesRegex(ValueError,'효과음'):
            validate_style({'name':'편집','category':'게임','render_settings':{'sound_effects':[
                {'name':'반응','description':'놀람','path':'missing-effect.wav','gain_db':0}]}})

    def test_audio_duration_is_measured_and_submitted_duration_is_not_trusted(self):
        with tempfile.TemporaryDirectory() as directory:
            audio=Path(directory)/'effect.wav';audio.write_bytes(b'audio')
            result=SimpleNamespace(returncode=0,stdout=json.dumps({'format':{'duration':'1.25'},'streams':[{'codec_type':'audio'}]}))
            with patch('backend.media.find_tool',return_value='ffprobe'), patch('backend.media.subprocess.run',return_value=result) as run:
                style=validate_style({'name':'편집','category':'게임','render_settings':{'sound_effects':[
                    {'name':'반응','description':'놀라는 순간','path':str(audio),'gain_db':-4,'duration_sec':900}]}})
                self.assertEqual(style['render_settings']['sound_effects'][0]['duration_sec'],1.25)
                probe_sound_effect(audio)
                self.assertEqual(run.call_count,1)
                _sound_duration.cache_clear()
                result.stdout=json.dumps({'format':{'duration':'nan'},'streams':[{'codec_type':'audio'}]})
                with self.assertRaises(MediaProbeError):probe_sound_effect(audio)

    def test_nonlinear_dialogue_anchor_and_one_shot_mix(self):
        with tempfile.TemporaryDirectory() as directory:
            audio=Path(directory)/'effect.wav';audio.touch()
            manifest={'episodes':[{'metadata':{},'timeline':[
                {'source_start_sec':50,'source_end_sec':54},
                {'source_start_sec':10,'source_end_sec':15}]}]}
            rows=[{'start_sec':12,'end_sec':14,'text':'놀랐다'}]
            style={'render_settings':{'sound_effects':[{'name':'반응','description':'놀람',
                'path':str(audio),'gain_db':-6,'duration_sec':5}]}}
            placement={'asset_index':0,'cut_index':1,'anchor_index':0,'reason':'놀라는 반응'}
            with patch('backend.local_ai.chat',return_value={'sound_effects':[placement]}):
                apply_editing_style('model',manifest,rows,style)
            cue=manifest['episodes'][0]['metadata']['style_edit_plan']['sound_effect_cues'][0]
            self.assertEqual((cue['start_sec'],cue['end_sec']),(6,9))
            self.assertFalse(cue['loop'])
            bgm={**cue,'start_sec':0,'end_sec':9,'loop':True}
            plan=RenderPlan('source.mp4','output.mp4',tuple(manifest['episodes'][0]['timeline']),music_cues=(bgm,cue))
            command=build_render_command(plan)
            self.assertEqual(command.count('-stream_loop'),1)
            graph=command[command.index('-filter_complex')+1]
            self.assertIn('adelay=6000:all=1',graph)
            for bad in [[{**placement,'asset_index':9}],[{**placement,'anchor_index':1}], [placement,placement]]:
                with self.subTest(bad=bad),patch('backend.local_ai.chat',return_value={'sound_effects':bad}), self.assertRaises(ValueError):
                    apply_editing_style('model',copy.deepcopy(manifest),rows,style)

    def test_visual_sound_anchor_uses_observed_time_without_fabricated_dialogue(self):
        with tempfile.TemporaryDirectory() as directory:
            audio=Path(directory)/'effect.wav';audio.touch()
            manifest={'episodes':[{'metadata':{'analysis_modality':'visual_only','visual_evidence':[
                {'source_time_sec':12,'visible':'새 상태 표시','uncertain':'변경 순간 불명'},
                {'source_time_sec':12,'visible':'중복 관찰'},
                {'source_time_sec':15,'visible':'컷 밖'},
                {'source_time_sec':float('nan'),'visible':'잘못된 시각'}]},'timeline':[
                    {'source_start_sec':50,'source_end_sec':54},
                    {'source_start_sec':10,'source_end_sec':15}]}]}
            style={'render_settings':{'sound_effects':[{'name':'강조','description':'상태 표시 강조',
                'path':str(audio),'gain_db':-6,'duration_sec':1}]}}
            placement={'asset_index':0,'cut_index':1,'anchor_index':0,'reason':'관찰된 상태 표시 강조'}
            with patch('backend.local_ai.chat',return_value={'sound_effects':[placement]}) as call:
                apply_editing_style('model',manifest,[],style)
            input_cut=call.call_args.args[2]['cuts'][1]
            self.assertEqual([f['visible'] for f in call.call_args.args[2]['sampled_visual_evidence']],
                             ['새 상태 표시','중복 관찰'])
            self.assertEqual(len(manifest['episodes'][0]['metadata']['visual_evidence']),2)
            self.assertEqual(input_cut['dialogue_anchors'],[])
            self.assertEqual(len(input_cut['sound_anchors']),1)
            self.assertEqual(input_cut['sound_anchors'][0]['basis'],'sampled_visual_state')
            cue=manifest['episodes'][0]['metadata']['style_edit_plan']['sound_effect_cues'][0]
            self.assertEqual((cue['start_sec'],cue['end_sec']),(6,7))
            self.assertEqual(cue['anchor_basis'],'sampled_visual_state')

    def test_spoken_video_can_place_effect_on_retained_visual_observation(self):
        with tempfile.TemporaryDirectory() as directory:
            audio=Path(directory)/'effect.wav';audio.touch()
            manifest={'episodes':[{'metadata':{'visual_evidence':[
                {'source_time_sec':12,'visible':'상태가 보인다','uncertain':'변경 순간 불명'},
                {'source_time_sec':15,'visible':'컷 이후'}]},'timeline':[
                    {'source_start_sec':50,'source_end_sec':54},
                    {'source_start_sec':10,'source_end_sec':15}]}]}
            rows=[{'start_sec':11,'end_sec':13,'text':'상태를 확인하자'}]
            style={'render_settings':{'sound_effects':[{'name':'강조','description':'상태 강조',
                'path':str(audio),'gain_db':-6,'duration_sec':1}]}}
            placement={'asset_index':0,'cut_index':1,'anchor_index':1,'reason':'화면 상태 강조'}
            with patch('backend.local_ai.chat',return_value={'sound_effects':[placement]}) as call:
                apply_editing_style('model',manifest,rows,style)
            anchors=call.call_args.args[2]['cuts'][1]['sound_anchors']
            self.assertEqual([a['basis'] for a in anchors],['spoken_dialogue','sampled_visual_state'])
            self.assertEqual(anchors[1]['uncertain'],'변경 순간 불명')
            cue=manifest['episodes'][0]['metadata']['style_edit_plan']['sound_effect_cues'][0]
            self.assertEqual((cue['start_sec'],cue['end_sec'],cue['anchor_basis']),(6,7,'sampled_visual_state'))
