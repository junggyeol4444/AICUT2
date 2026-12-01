import copy
import unittest
from unittest.mock import patch

from backend.local_ai import apply_editing_style, learning_effect_catalog, learning_effect_schema, validate_learning_effects


class LearningEffectApplicationTest(unittest.TestCase):
    def setUp(self):
        self.examples=[{'pair_id':'pair','style_observations':[
            {'kind':'framing','description':'반응 강조','start_sec':80,'end_sec':82}]}]
        self.catalog=learning_effect_catalog(self.examples)
        self.manifest={'episodes':[{'metadata':{},'timeline':[{'source_start_sec':10,'source_end_sec':14}]}]}

    def test_planned_requires_real_effect_and_preserves_reference_identity(self):
        decision={'zoom_cuts':[0],'learning_decisions':{'0:0':{
            'action':'PLANNED','reason':'새 장면의 반응 강조','effects':[{'kind':'zoom_cuts','index':0}]}}}
        with patch('backend.local_ai.chat',return_value=decision):
            apply_editing_style('model',self.manifest,[],{'render_settings':{'zoom_ratio':1.2}},self.examples)
        episode=self.manifest['episodes'][0]
        self.assertEqual(episode['timeline'][0]['visual_effect'],{'type':'zoom','ratio':1.2})
        item=episode['metadata']['learning_effect_application'][0]
        self.assertEqual(item['reference']['pair_id'],'pair')
        self.assertEqual(item['effects'][0]['placement'],0)

    def test_rejects_claim_of_application_without_actual_effect(self):
        for effects in ([],[{'kind':'zoom_cuts','index':1}],[{'kind':'zoom_cuts','index':True}],
                        [{'kind':'animation','index':0}],
                        [{'kind':'zoom_cuts','index':0}]*2):
            with self.subTest(effects=effects),self.assertRaises(ValueError):
                validate_learning_effects(self.catalog,{'zoom_cuts':[0],'learning_decisions':{
                    '0:0':{'action':'PLANNED','reason':'반영','effects':effects}}})

    def test_skip_and_unsupported_do_not_force_effects(self):
        for action in ('SKIP','UNAVAILABLE'):
            manifest=copy.deepcopy(self.manifest)
            with patch('backend.local_ai.chat',return_value={'learning_decisions':{
                    '0:0':{'action':action,'reason':'현재 장면에 부적합 또는 미지원','effects':[]}}}):
                apply_editing_style('model',manifest,[],{'render_settings':{'zoom_ratio':1.2}},self.examples)
            self.assertNotIn('visual_effect',manifest['episodes'][0]['timeline'][0])

    def test_no_available_settings_does_not_claim_effect_application(self):
        with patch('backend.local_ai.chat') as call:
            apply_editing_style('model',self.manifest,[],{},self.examples)
        call.assert_not_called()
        self.assertEqual(self.manifest['episodes'][0]['metadata']['learning_effect_application'][0]['action'],'UNAVAILABLE')

    def test_subtitle_and_story_observations_are_not_mapped_to_screen_audio_effects(self):
        examples=[{'pair_id':'reviewed','style_observations':[
            {'kind':'subtitle','description':'큰 자막'},
            {'kind':'pacing','description':'맥락 유지'},
            {'kind':'production_principle','description':'시청자 이해'},
            {'kind':'audio','description':'배경음악'},
            {'kind':'transition','description':'페이드'}]}]
        catalog=learning_effect_catalog(examples)
        self.assertEqual(set(catalog),{'0:3','0:4'})
        with patch('backend.local_ai.chat') as call:
            apply_editing_style('model',self.manifest,[],{'subtitle_style':{'font_name':'test'}},
                [{'style_observations':examples[0]['style_observations'][:3]}])
        call.assert_not_called()
        self.assertNotIn('learning_effect_application',self.manifest['episodes'][0]['metadata'])

    def test_schema_offers_only_available_effects_for_each_observation(self):
        catalog=learning_effect_catalog([{'style_observations':[{'kind':'audio'},{'kind':'framing'},{'kind':'overlay'}]}])
        schema=learning_effect_schema(catalog,{'zoom_cuts'})['properties']
        self.assertEqual(schema['0:0']['properties']['action']['enum'],['SKIP','UNAVAILABLE'])
        self.assertEqual(schema['0:0']['properties']['effects']['maxItems'],0)
        self.assertEqual(schema['0:1']['properties']['effects']['items']['properties']['kind']['enum'],['zoom_cuts'])
        self.assertEqual(schema['0:2']['properties']['effects']['maxItems'],0)

    def test_cannot_map_observation_to_an_unrelated_or_unsupported_effect(self):
        for observation,effect in [('audio','zoom_cuts'),('framing','music_ranges'),
                                   ('transition','zoom_cuts'),('overlay','zoom_cuts'),
                                   ('color','fade_in_cuts')]:
            with self.subTest(observation=observation,effect=effect):
                catalog=learning_effect_catalog([{'pair_id':'p','style_observations':[{'kind':observation}]}])
                decision={effect:[0],'learning_decisions':{'0:0':{'action':'PLANNED',
                    'reason':'잘못된 연결','effects':[{'kind':effect,'index':0}]}}}
                with self.assertRaisesRegex(ValueError,'관찰.*효과'):
                    validate_learning_effects(catalog,decision)

    def test_supported_observations_allow_their_own_effects(self):
        for observation,effect in [('audio','music_ranges'),('audio','sound_effects'),
                                   ('framing','zoom_cuts'),('transition','fade_in_cuts'),
                                   ('transition','fade_out_cuts')]:
            with self.subTest(observation=observation,effect=effect):
                catalog=learning_effect_catalog([{'pair_id':'p','style_observations':[{'kind':observation}]}])
                decision={effect:[0],'learning_decisions':{'0:0':{'action':'PLANNED',
                    'reason':'관련 효과','effects':[{'kind':effect,'index':0}]}}}
                self.assertEqual(validate_learning_effects(catalog,decision)[0]['action'],'PLANNED')

    def test_every_selected_observation_requires_a_decision(self):
        with self.assertRaises(ValueError):
            validate_learning_effects(self.catalog,{'learning_decisions':{}})

    def test_identity_zoom_is_not_reported_as_a_learned_visual_effect(self):
        manifest=copy.deepcopy(self.manifest)
        with patch('backend.local_ai.chat') as model:
            apply_editing_style('model',manifest,[],{'render_settings':{'zoom_ratio':1.0}},self.examples)
        model.assert_not_called()
        self.assertEqual(manifest['episodes'][0]['metadata']['learning_effect_application'][0]['action'],'UNAVAILABLE')
        self.assertNotIn('visual_effect',manifest['episodes'][0]['timeline'][0])
        invalid={'music_ranges':[],'fade_in_cuts':[],'fade_out_cuts':[],'zoom_cuts':[0],
                 'learning_decisions':{'0:0':{'action':'PLANNED',
                 'reason':'확대','effects':[{'kind':'zoom_cuts','index':0}]}}}
        with patch('backend.local_ai.chat',return_value=invalid),self.assertRaisesRegex(ValueError,'확대'):
            apply_editing_style('model',copy.deepcopy(self.manifest),[],
                {'render_settings':{'zoom_ratio':1.0,'transition_sec':0.5}},self.examples)

    def test_unusable_settings_do_not_call_model_but_report_unavailable(self):
        for settings in ({'bgm_gain_db':-8}, {'transition_sec':3}, {'zoom_ratio':1.0,'bgm_gain_db':-4}):
            with self.subTest(settings=settings):
                manifest=copy.deepcopy(self.manifest)
                with patch('backend.local_ai.chat') as model:
                    apply_editing_style('model',manifest,[],{'name':'선택한 편집법','render_settings':settings},self.examples)
                model.assert_not_called()
                metadata=manifest['episodes'][0]['metadata']
                self.assertEqual(metadata['style_name'],'선택한 편집법')
                self.assertEqual(metadata['style_edit_plan'],{'music_cues':[],'transitions':[]})
                self.assertEqual(metadata['learning_effect_application'][0]['action'],'UNAVAILABLE')
