import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from backend.local_ai import discover_audio_candidates, produce, ModelEvidenceUncertain, ModelInputTooLarge
from backend.producer import validate_analysis_manifest


class AudioOnlyDiscoveryTest(unittest.TestCase):
    def setUp(self):
        self.audio=[{'modality':'AUDIO','kind':'AUDIO_TEXT_SIMILARITY','start_sec':0,'end_sec':2,
                     'track_index':1,'confidence':None,'payload':{'ranked_descriptions':[
                         {'description':'laughter','score':.3}],'score_is_probability':False}},
                    {'modality':'AUDIO','kind':'AUDIO_TEXT_SIMILARITY','start_sec':90,'end_sec':92,
                     'track_index':1,'confidence':None,'payload':{'ranked_descriptions':[
                         {'description':'music','score':.8}],'score_is_probability':False}}]

    def test_sound_candidates_remain_unapproved_and_keep_source_windows(self):
        answer={'candidates':[{'audio_ids':['0','1'],'summary':'두 소리의 가능성','reason':'비교 필요',
                               'uncertainty':'실제 소리와 관계 미확인','independence_score':.4}]}
        with patch('backend.local_ai.chat',return_value=answer) as model:
            manifest=discover_audio_candidates('text-model',self.audio)
        validate_analysis_manifest(manifest,100)
        self.assertEqual(manifest['episodes'],[])
        self.assertEqual(manifest['candidates'][0]['decision'],'HOLD')
        self.assertEqual([(m['start_sec'],m['end_sec']) for m in manifest['events'][0]['mentions']],[(0,2),(90,92)])
        self.assertTrue(all('오디오 트랙 1' in m['role'] for m in manifest['events'][0]['mentions']))
        self.assertIn('NOT a probability',model.call_args.args[1])

    def test_empty_or_invalid_audio_results_do_not_assert_no_content(self):
        with patch('backend.local_ai.chat',return_value={'candidates':[]}),self.assertRaises(ModelEvidenceUncertain):
            discover_audio_candidates('model',self.audio)
        bad={'candidates':[{'audio_ids':['unknown'],'summary':'소리','reason':'근거',
                            'uncertainty':'미확인','independence_score':.5}]}
        with patch('backend.local_ai.chat',return_value=bad),self.assertRaises(ValueError):
            discover_audio_candidates('model',self.audio)

    def test_split_preserves_all_windows_and_marks_partial(self):
        seen=[]
        def model(_name,_instruction,data,**_kwargs):
            if 'sound_hypotheses' in data:return {'groups':[]}
            values=data['audio_observations']
            if len(values)>1:raise ModelInputTooLarge('large')
            seen.append(values[0]['audio_id'])
            return {'candidates':[{'audio_ids':[values[0]['audio_id']],'summary':'소리 후보',
                'reason':'유사도','uncertainty':'소리 미확인','independence_score':.3}]}
        with patch('backend.local_ai.chat',side_effect=model):
            manifest=discover_audio_candidates('model',self.audio)
        self.assertEqual(seen,['0','1'])
        self.assertTrue(all('나누어 비교' in c['decision_reason'] for c in manifest['candidates']))

    def test_inconclusive_sound_search_can_be_retried(self):
        answer={'candidates':[{'audio_ids':['0'],'summary':'소리 후보','reason':'유사도',
                               'uncertainty':'실제 소리 미확인','independence_score':.3}]}
        with tempfile.TemporaryDirectory() as directory, \
             patch('backend.local_ai.chat',side_effect=[{'candidates':[]},answer]) as model:
            checkpoint=Path(directory)/'audio.json'
            with self.assertRaises(ModelEvidenceUncertain):
                discover_audio_candidates('model',self.audio,checkpoint=checkpoint)
            result=discover_audio_candidates('model',self.audio,checkpoint=checkpoint)
        self.assertEqual(model.call_count,2)
        self.assertEqual(result['candidates'][0]['decision'],'HOLD')

    def test_truncated_model_response_is_retried_in_smaller_batches(self):
        seen=[]
        def model(_name,_instruction,data,**_kwargs):
            if 'sound_hypotheses' in data:return {'groups':[]}
            values=data['audio_observations']
            if len(values)>1:raise ValueError('모델 응답이 길이 한도에서 잘렸습니다.')
            seen.append(values[0]['audio_id'])
            return {'candidates':[{'audio_ids':[values[0]['audio_id']],'summary':'소리 후보',
                'reason':'유사도','uncertainty':'미확인','independence_score':.3}]}
        with patch('backend.local_ai.chat',side_effect=model):
            manifest=discover_audio_candidates('model',self.audio)
        self.assertEqual(seen,['0','1'])
        self.assertEqual(len(manifest['candidates']),2)

    def test_split_sound_hypotheses_can_be_connected_without_losing_originals(self):
        def model(_name,_instruction,data,**_kwargs):
            if 'sound_hypotheses' in data:
                return {'groups':[{'hypothesis_ids':['0','1'],'summary':'관련 가능성',
                    'reason':'두 관찰을 함께 확인할 필요','uncertainty':'관계 미확인',
                    'independence_score':.4}]}
            values=data['audio_observations']
            if len(values)>1:raise ModelInputTooLarge('large')
            return {'candidates':[{'audio_ids':[values[0]['audio_id']],'summary':'소리 후보',
                'reason':'유사도','uncertainty':'미확인','independence_score':.3}]}
        with patch('backend.local_ai.chat',side_effect=model):
            manifest=discover_audio_candidates('model',self.audio)
        validate_analysis_manifest(manifest,100)
        self.assertEqual(len(manifest['candidates']),3)
        self.assertTrue(all(item['decision']=='HOLD' for item in manifest['candidates']))
        self.assertEqual([(m['start_sec'],m['end_sec']) for m in manifest['events'][2]['mentions']],[(0,2),(90,92)])

    def test_failed_hypothesis_comparison_keeps_original_sound_candidates(self):
        def model(_name,_instruction,data,**_kwargs):
            if 'sound_hypotheses' in data:raise ValueError('비교 실패')
            values=data['audio_observations']
            if len(values)>1:raise ModelInputTooLarge('large')
            return {'candidates':[{'audio_ids':[values[0]['audio_id']],'summary':'소리 후보',
                'reason':'유사도','uncertainty':'미확인','independence_score':.3}]}
        with patch('backend.local_ai.chat',side_effect=model):
            manifest=discover_audio_candidates('model',self.audio)
        self.assertEqual(len(manifest['candidates']),2)
        self.assertTrue(all('비교 실패' in c['decision_reason'] for c in manifest['candidates']))

    def test_producer_exposes_sound_candidates_without_fabricating_video(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);request=root/'input.json';output=root/'output.json'
            request.write_text(json.dumps({'project':{'duration_sec':100},'transcript':[],
                'observations':self.audio,'audio_discovery_observations':self.audio}),encoding='utf-8')
            args=SimpleNamespace(input=str(request),output=str(output),ollama_model='model',vision_model=None)
            answer={'candidates':[{'audio_ids':['0'],'summary':'소리 후보','reason':'유사도',
                                   'uncertainty':'실제 소리 미확인','independence_score':.3}]}
            with patch('backend.local_ai.get_local_model_digest',return_value=None), \
                 patch('backend.local_ai.chat',return_value=answer):produce(args)
            result=json.loads(output.read_text(encoding='utf-8'))
            self.assertEqual(result['candidates'][0]['decision'],'HOLD')
            self.assertEqual(result['episodes'],[])

    def test_sound_candidate_survives_when_speech_finds_no_topic(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);request=root/'input.json';output=root/'output.json'
            request.write_text(json.dumps({'project':{'duration_sec':100},
                'transcript':[{'start_sec':4,'end_sec':5,'text':'짧은 대사'}],
                'observations':self.audio,'audio_discovery_observations':self.audio}),encoding='utf-8')
            args=SimpleNamespace(input=str(request),output=str(output),ollama_model='model',vision_model=None)
            answer={'candidates':[{'audio_ids':['0'],'summary':'소리 후보','reason':'유사도',
                                   'uncertainty':'실제 소리 미확인','independence_score':.3}]}
            with patch('backend.local_ai.get_local_model_digest',return_value=None), \
                 patch('backend.local_ai.discover_chunk',return_value={'stories':[]}), \
                 patch('backend.local_ai.chat',return_value=answer):produce(args)
            result=json.loads(output.read_text(encoding='utf-8'))
            self.assertEqual(result['candidates'][0]['decision'],'HOLD')
            self.assertEqual(result['episodes'],[])


if __name__=='__main__':unittest.main()
