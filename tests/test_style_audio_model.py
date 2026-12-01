import tempfile
import unittest
import io
import json
import struct
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from backend.style_worker import (audio_model_options, load_audio_model, audio_sample, aligned_audio_range,
                                  configure_style_audio_device, style_audio_inputs, analyze)


class StyleAudioModelTest(unittest.TestCase):
    def test_nonfinite_audio_model_scores_are_not_saved_as_learned_observations(self):
        from PIL import Image
        image=io.BytesIO();Image.new('RGB',(2,2),'blue').save(image,format='PNG')
        processor=Mock(return_value={'input_value':'placeholder'})
        processor.feature_extractor=SimpleNamespace(nb_max_samples=48000,sampling_rate=48000)
        model=Mock(return_value=SimpleNamespace(logits_per_audio=[SimpleNamespace(tolist=lambda:[float('nan')]*8)]))
        with tempfile.TemporaryDirectory() as directory:
            request=Path(directory)/'request.json';output=Path(directory)/'result.json'
            output.write_text('기존 결과',encoding='utf-8')
            request.write_text(json.dumps({'interval_sec':1,'audio_interval_sec':1,'duration_sec':1,
                'has_audio':True,'ffmpeg':'ffmpeg','source':'source','output':'output','vision_model':'vision'}),encoding='utf-8')
            with patch.dict('sys.modules',{'torch':SimpleNamespace(inference_mode=nullcontext)}), \
                 patch('backend.style_worker.load_audio_model',return_value=(processor,model)), \
                 patch('backend.style_worker.frame',return_value=image.getvalue()), \
                 patch('backend.style_worker.observe',return_value=[]), \
                 patch('backend.style_worker.audio_sample',return_value=struct.pack('<f',.2)*48000), \
                 self.assertRaisesRegex(ValueError,'점수'):
                analyze(SimpleNamespace(request=str(request),output=str(output)))
            self.assertEqual(output.read_text(encoding='utf-8'),'기존 결과')

    def test_missing_output_and_source_audio_are_recorded_without_false_comparison(self):
        from PIL import Image
        image=io.BytesIO();Image.new('RGB',(2,2),'blue').save(image,format='PNG')
        class Processor:
            feature_extractor=SimpleNamespace(nb_max_samples=48000,sampling_rate=48000)
            def __call__(self,**_kwargs):return {'input_value':'placeholder'}
        class Model:
            def __call__(self,**_kwargs):
                return SimpleNamespace(logits_per_audio=[SimpleNamespace(tolist=lambda:[0.1]*8)])
        fake_torch=SimpleNamespace(inference_mode=nullcontext)
        match={'output_start_sec':0,'output_end_sec':1,'source_start_sec':10,'source_end_sec':11}
        full=struct.pack('<f',.2)*48000;half=struct.pack('<f',.2)*24000
        with tempfile.TemporaryDirectory() as directory:
            request=Path(directory)/'request.json';output=Path(directory)/'result.json'
            request.write_text(json.dumps({'interval_sec':1,'audio_interval_sec':1,'duration_sec':2,
                'has_audio':True,'source_has_audio':True,'ffmpeg':'ffmpeg','source':'source',
                'output':'output','vision_model':'vision','matches':[match]}),encoding='utf-8')
            with patch.dict('sys.modules',{'torch':fake_torch}), \
                 patch('backend.style_worker.load_audio_model',return_value=(Processor(),Model())), \
                 patch('backend.style_worker.frame',return_value=image.getvalue()), \
                 patch('backend.style_worker.observe',return_value=[]), \
                 patch('backend.style_worker.audio_sample',side_effect=[full,half,b'']), \
                 patch('backend.style_worker.infer_production_principles',return_value=[]):
                analyze(SimpleNamespace(request=str(request),output=str(output)))
            result=json.loads(output.read_text(encoding='utf-8'))
        self.assertEqual(result['coverage']['audio_analysis'],'partial_missing')
        self.assertEqual(result['coverage']['audio_missing_output'][0]['start_sec'],1)
        self.assertEqual(result['coverage']['audio_missing_source'][0]['start_sec'],10)
        observed=[item for item in result['observations'] if item['kind']=='audio']
        self.assertEqual(len(observed),1)
        self.assertNotIn('source_start_sec',observed[0]['parameters']['source_comparison'])
        self.assertIn('보류',observed[0]['parameters']['source_comparison']['limitation'])

    def test_partial_output_audio_is_retained_only_as_uncertain_window(self):
        from PIL import Image
        image=io.BytesIO();Image.new('RGB',(2,2),'blue').save(image,format='PNG')
        processor=Mock(return_value={'input_value':'placeholder'})
        processor.feature_extractor=SimpleNamespace(nb_max_samples=48000,sampling_rate=48000)
        model=Mock(return_value=SimpleNamespace(logits_per_audio=[SimpleNamespace(tolist=lambda:[.1]*8)]))
        match={'output_start_sec':0,'output_end_sec':1,'source_start_sec':10,'source_end_sec':11}
        with tempfile.TemporaryDirectory() as directory:
            request=Path(directory)/'request.json';output=Path(directory)/'result.json'
            request.write_text(json.dumps({'interval_sec':1,'audio_interval_sec':1,'duration_sec':1,
                'has_audio':True,'source_has_audio':True,'ffmpeg':'ffmpeg','source':'source',
                'output':'output','vision_model':'vision','matches':[match]}),encoding='utf-8')
            with patch.dict('sys.modules',{'torch':SimpleNamespace(inference_mode=nullcontext)}), \
                 patch('backend.style_worker.load_audio_model',return_value=(processor,model)), \
                 patch('backend.style_worker.frame',return_value=image.getvalue()), \
                 patch('backend.style_worker.observe',return_value=[]), \
                 patch('backend.style_worker.audio_sample',return_value=struct.pack('<f',.2)*24000) as sample, \
                 patch('backend.style_worker.infer_production_principles',return_value=[]):
                analyze(SimpleNamespace(request=str(request),output=str(output)))
            result=json.loads(output.read_text(encoding='utf-8'))
        sample.assert_called_once()
        item=next(item for item in result['observations'] if item['kind']=='audio')
        self.assertEqual((item['start_sec'],item['end_sec']),(0,1))
        self.assertEqual(item['parameters']['coverage'],'partial_unknown_timing')
        self.assertEqual(result['coverage']['audio_missing_output'][0]['sample_duration_sec'],.5)
        self.assertIn('보류',item['parameters']['source_comparison']['limitation'])

    def test_complete_audio_observation_uses_selected_cuda(self):
        from PIL import Image
        image=io.BytesIO();Image.new('RGB',(2,2),'blue').save(image,format='PNG')
        moves=[]
        class Batch(dict):
            def to(self, device):moves.append(('inputs',device));return self
        class Processor:
            feature_extractor=SimpleNamespace(nb_max_samples=48000,sampling_rate=48000)
            def __call__(self,**_kwargs):return Batch(input_value='placeholder')
        class Model:
            def to(self, device):moves.append(('model',device));return self
            def __call__(self,**_kwargs):
                return SimpleNamespace(logits_per_audio=[SimpleNamespace(tolist=lambda:[0.1]*8)])
        fake_torch=SimpleNamespace(cuda=SimpleNamespace(is_available=lambda:True),inference_mode=nullcontext)
        with tempfile.TemporaryDirectory() as directory:
            request=Path(directory)/'request.json';output=Path(directory)/'result.json'
            request.write_text(json.dumps({'interval_sec':1,'audio_interval_sec':1,'duration_sec':1,
                'has_audio':True,'source_has_audio':False,'audio_device':'cuda','ffmpeg':'ffmpeg',
                'source':'source','output':'output','vision_model':'vision'}),encoding='utf-8')
            with patch.dict('sys.modules',{'torch':fake_torch}), \
                 patch('backend.style_worker.load_audio_model',return_value=(Processor(),Model())), \
                 patch('backend.style_worker.frame',return_value=image.getvalue()), \
                 patch('backend.style_worker.observe',return_value=[]), \
                 patch('backend.style_worker.audio_sample',return_value=struct.pack('<f',0.2)), \
                 patch('backend.style_worker.infer_production_principles',return_value=[]):
                analyze(SimpleNamespace(request=str(request),output=str(output)))
            result=json.loads(output.read_text(encoding='utf-8'))
        self.assertEqual(moves,[('model','cuda'),('inputs','cuda')])
        self.assertEqual(result['coverage']['audio_device'],'cuda')
        self.assertTrue(any(row['kind']=='audio' for row in result['observations']))

    def test_selected_audio_device_is_used_or_reported_unavailable(self):
        model=Mock(); model.to.return_value=model
        cpu=configure_style_audio_device(model,'cpu')
        self.assertIs(cpu,model);model.to.assert_not_called()
        with patch.dict('sys.modules',{'torch':SimpleNamespace(cuda=SimpleNamespace(is_available=lambda:True))}):
            self.assertIs(configure_style_audio_device(model,'cuda'),model)
            model.to.assert_called_once_with('cuda')
        with patch.dict('sys.modules',{'torch':SimpleNamespace(cuda=SimpleNamespace(is_available=lambda:False))}):
            with self.assertRaisesRegex(ValueError,'CUDA'):
                configure_style_audio_device(model,'cuda')
        batch=Mock();processor=Mock(return_value=batch)
        self.assertIs(style_audio_inputs(processor,['소리'],[.2],'cpu'),batch)
        batch.to.assert_not_called()
        style_audio_inputs(processor,['소리'],[.2],'cuda')
        batch.to.assert_called_once_with('cuda')

    def test_audio_source_comparison_does_not_ignore_overlapping_ambiguous_match(self):
        unique={'output_start_sec':0,'output_end_sec':2,'source_start_sec':4,'source_end_sec':6}
        ambiguous={'output_start_sec':0,'output_end_sec':2,'source_start_sec':10,'source_end_sec':12,
                   'alternative_count':2}
        self.assertEqual(aligned_audio_range([unique],.5,1), (4.5,5.0))
        self.assertIsNone(aligned_audio_range([unique,ambiguous],.5,1))

    def test_explicitly_skipped_audio_preserves_visual_results_and_reports_limit(self):
        from PIL import Image
        image=io.BytesIO(); Image.new('RGB',(2,2),'blue').save(image,format='PNG')
        with tempfile.TemporaryDirectory() as directory:
            request=Path(directory)/'request.json'; output=Path(directory)/'result.json'
            request.write_text(json.dumps({'interval_sec':1,'duration_sec':1,'has_audio':True,
                'skip_audio_analysis':True,'allow_audio_model_download':True,
                'ffmpeg':'ffmpeg','source':'source','output':'output','vision_model':'vision'}),encoding='utf-8')
            with patch('backend.style_worker.load_audio_model',side_effect=AssertionError('소리 모델을 사용하면 안 됨')), \
                 patch('backend.style_worker.frame',return_value=image.getvalue()), \
                 patch('backend.style_worker.observe',return_value=[{'kind':'subtitle','description':'자막'}]), \
                 patch('backend.style_worker.infer_production_principles',return_value=[]):
                analyze(SimpleNamespace(request=str(request),output=str(output)))
            result=json.loads(output.read_text(encoding='utf-8'))
            self.assertTrue(any(item['kind']=='subtitle' for item in result['observations']))
            self.assertFalse(any(item['kind']=='audio' for item in result['observations']))
            self.assertEqual(result['coverage']['audio_analysis'],'skipped_by_user')
            self.assertEqual((result['coverage']['visual_sample_width'],result['coverage']['visual_sample_height']),(2,2))
            self.assertTrue(any('소리 편집은 학습하지 않았습니다' in item for item in result['limitations']))

    def test_variable_sample_dimensions_are_not_presented_as_one_reference(self):
        from PIL import Image
        def frame(width,height):
            value=io.BytesIO();Image.new('RGB',(width,height),'blue').save(value,format='PNG');return value.getvalue()
        with tempfile.TemporaryDirectory() as directory:
            request=Path(directory)/'request.json';output=Path(directory)/'result.json'
            request.write_text(json.dumps({'interval_sec':1,'duration_sec':2,'has_audio':False,
                'ffmpeg':'ffmpeg','source':'source','output':'output','vision_model':'vision'}),encoding='utf-8')
            with patch('backend.style_worker.frame',side_effect=[frame(4,2),frame(2,4)]), \
                 patch('backend.style_worker.observe',return_value=[]), \
                 patch('backend.style_worker.infer_production_principles',return_value=[]):
                analyze(SimpleNamespace(request=str(request),output=str(output)))
            result=json.loads(output.read_text(encoding='utf-8'))
            self.assertNotIn('visual_sample_width',result['coverage'])
            self.assertNotIn('visual_sample_height',result['coverage'])
            self.assertTrue(any('샘플 크기' in item for item in result['limitations']))

    def test_audio_analysis_remains_required_by_default(self):
        with tempfile.TemporaryDirectory() as directory:
            request=Path(directory)/'request.json'
            request.write_text(json.dumps({'interval_sec':1,'duration_sec':1,'has_audio':True}),encoding='utf-8')
            with patch('backend.style_worker.load_audio_model',side_effect=ValueError('소리 모델 없음')) as load, \
                 patch('backend.style_worker.frame') as frame, self.assertRaisesRegex(ValueError,'소리 모델 없음'):
                analyze(SimpleNamespace(request=str(request),output=str(Path(directory)/'result.json')))
            load.assert_called_once(); frame.assert_not_called()

    def test_empty_source_frame_uses_output_only_and_explains_missing_comparison(self):
        from PIL import Image
        image=io.BytesIO(); Image.new('RGB',(2,2),'blue').save(image,format='PNG')
        with tempfile.TemporaryDirectory() as directory:
            request=Path(directory)/'request.json'; output=Path(directory)/'result.json'
            request.write_text(json.dumps({'interval_sec':1,'duration_sec':1,'has_audio':False,
                'ffmpeg':'ffmpeg','source':'source','output':'output','vision_model':'vision',
                'matches':[{'source_start_sec':4,'source_end_sec':5,
                            'output_start_sec':0,'output_end_sec':1}]}),encoding='utf-8')
            with patch('backend.style_worker.frame',side_effect=[image.getvalue(),b'']), \
                 patch('backend.style_worker.observe',return_value=[]) as observe, \
                 patch('backend.style_worker.infer_production_principles',return_value=[]):
                analyze(SimpleNamespace(request=str(request),output=str(output)))
            evidence=observe.call_args.args[2]
            self.assertEqual(observe.call_args.args[1],[image.getvalue()])
            self.assertIsNone(evidence['source_time_sec'])
            self.assertEqual(evidence['requested_source_time_sec'],4)
            result=json.loads(output.read_text(encoding='utf-8'))
            self.assertTrue(any('원본 프레임이 없어' in item for item in result['limitations']))

    def test_visual_observation_retains_tentative_source_provenance(self):
        from PIL import Image
        image=io.BytesIO(); Image.new('RGB',(2,2),'blue').save(image,format='PNG')
        match={'source_start_sec':4,'source_end_sec':6,'output_start_sec':0,'output_end_sec':1,
               'source_text':'원본','output_text':'완성본','alternative_group':0,'alternative_count':1}
        with tempfile.TemporaryDirectory() as directory:
            request=Path(directory)/'request.json';output=Path(directory)/'result.json'
            request.write_text(json.dumps({'interval_sec':1,'duration_sec':1,'has_audio':False,
                'ffmpeg':'ffmpeg','source':'source','output':'output','vision_model':'vision','matches':[match]}),encoding='utf-8')
            with patch('backend.style_worker.frame',return_value=image.getvalue()), \
                 patch('backend.style_worker.observe',return_value=[{'kind':'framing','description':'화면'}]), \
                 patch('backend.style_worker.infer_production_principles',return_value=[]):
                analyze(SimpleNamespace(request=str(request),output=str(output)))
            observation=json.loads(output.read_text(encoding='utf-8'))['observations'][0]
            reference=observation['source_comparison']
            self.assertEqual(reference['status'],'draft')
            self.assertEqual(reference['source_time_sec'],4)
            self.assertEqual(reference['match'],match)
            self.assertIn('확인되지 않았습니다',reference['limitation'])

    def test_overlapping_dialogue_matches_do_not_choose_a_source_frame(self):
        from PIL import Image
        image=io.BytesIO(); Image.new('RGB',(2,2),'blue').save(image,format='PNG')
        matches=[{'source_start_sec':4,'source_end_sec':6,'output_start_sec':0,'output_end_sec':1},
                 {'source_start_sec':40,'source_end_sec':42,'output_start_sec':0,'output_end_sec':1}]
        with tempfile.TemporaryDirectory() as directory:
            request=Path(directory)/'request.json'; output=Path(directory)/'result.json'
            request.write_text(json.dumps({'interval_sec':1,'duration_sec':1,'has_audio':False,
                'ffmpeg':'ffmpeg','source':'source','output':'output','vision_model':'vision',
                'matches':matches}),encoding='utf-8')
            with patch('backend.style_worker.frame',return_value=image.getvalue()) as frame, \
                 patch('backend.style_worker.observe',return_value=[{'kind':'framing','description':'화면'}]) as observe, \
                 patch('backend.style_worker.infer_production_principles',return_value=[]):
                analyze(SimpleNamespace(request=str(request),output=str(output)))
            frame.assert_called_once_with('ffmpeg','output',0)
            self.assertEqual(len(observe.call_args.args[1]),1)
            comparison=json.loads(output.read_text(encoding='utf-8'))['observations'][0]['source_comparison']
            self.assertEqual(comparison['status'],'ambiguous_match')
            self.assertIn('여러 개',comparison['limitation'])
            self.assertNotIn('source_time_sec',comparison)

    def test_failed_intent_inference_keeps_observations_and_reports_partial_result(self):
        from PIL import Image
        image=io.BytesIO(); Image.new('RGB',(2,2),'blue').save(image,format='PNG')
        with tempfile.TemporaryDirectory() as directory:
            request=Path(directory)/'request.json'; output=Path(directory)/'result.json'
            request.write_text(json.dumps({'interval_sec':1,'duration_sec':1,'has_audio':False,
                'ffmpeg':'ffmpeg','source':'source','output':'output','vision_model':'vision'}),encoding='utf-8')
            with patch('backend.style_worker.frame',return_value=image.getvalue()), \
                 patch('backend.style_worker.observe',return_value=[{'kind':'framing','description':'관찰된 화면'}]), \
                 patch('backend.style_worker.infer_production_principles',side_effect=ValueError('모델 입력 초과')):
                analyze(SimpleNamespace(request=str(request),output=str(output)))
            result=json.loads(output.read_text(encoding='utf-8'))
            self.assertEqual(result['principle_inference']['status'],'failed')
            self.assertIn('모델 입력 초과',result['principle_inference']['reason'])
            self.assertTrue(any(item.get('description')=='관찰된 화면' for item in result['observations']))
            self.assertFalse(any(item['kind']=='production_principle' for item in result['observations']))
            self.assertTrue(any('제작 의도 추론에 실패' in item for item in result['limitations']))

    def test_audio_sample_uses_chosen_track_and_rejects_invalid_track_before_processing(self):
        request={'ffmpeg':'ffmpeg','output':'edited.mp4','audio_track_index':2}
        with patch('backend.style_worker.run',return_value=b'audio') as runner:
            self.assertEqual(audio_sample(request,5,10),b'audio')
            args=runner.call_args.args[0]
            self.assertEqual(args[args.index('-map')+1],'0:a:2')
            runner.reset_mock()
            for invalid in (-1,True,1.5,'2'):
                with self.assertRaises(ValueError):audio_sample({**request,'audio_track_index':invalid},5,10)
            runner.assert_not_called()

    def test_explicit_folder_and_download_choice_reach_both_loaders(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            processor, model = Mock(), Mock()
            fake=SimpleNamespace(ClapProcessor=processor, ClapModel=model)
            with patch.dict('sys.modules', {'transformers':fake}):
                for allow in (False, True):
                    load_audio_model({'model_download_directory':str(root), 'allow_audio_model_download':allow})
                    for loader in (processor,model):
                        self.assertEqual(loader.from_pretrained.call_args.kwargs['local_files_only'],not allow)
                        self.assertEqual(Path(loader.from_pretrained.call_args.kwargs['cache_dir']),root/'.cache'/'huggingface'/'hub')
                local=root/'clap-htsat-unfused';local.mkdir();(local/'config.json').write_text('{}')
                load_audio_model({'model_download_directory':str(root)})
                self.assertEqual(model.from_pretrained.call_args.args[0],str(local))

    def test_missing_folder_or_missing_model_does_not_fall_back_to_automatic_download(self):
        for folder in ('','relative'):
            with self.assertRaises(ValueError):audio_model_options({'model_download_directory':folder})
        with tempfile.TemporaryDirectory() as directory:
            processor=Mock();processor.from_pretrained.side_effect=OSError('not installed')
            model=Mock()
            with patch.dict('sys.modules', {'transformers':SimpleNamespace(ClapProcessor=processor,ClapModel=model)}):
                with self.assertRaisesRegex(ValueError,'다운로드를 선택'):
                    load_audio_model({'model_download_directory':directory})
            self.assertTrue(processor.from_pretrained.call_args.kwargs['local_files_only'])
            model.from_pretrained.assert_not_called()
