import json
import contextlib
import sys
import tempfile
import threading
import unittest
import wave
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from backend.broadcast_audio_worker import analyze, parse_track, model_scores
from backend.audio import run_audio_analyzer


class BroadcastAudioWorkerTest(unittest.TestCase):
    def test_default_descriptions_keep_only_the_measured_game_sounds(self):
        import importlib.util
        from backend.broadcast_audio_worker import DEFAULT_DESCRIPTIONS
        spec=importlib.util.spec_from_file_location('measure_game_sounds',
            Path(__file__).resolve().parents[1]/'scripts'/'measure-game-sounds.py')
        script=importlib.util.module_from_spec(spec);spec.loader.exec_module(script)
        # The measurement script checks exactly the game descriptions that ship by default.
        game=set(script.GAME_DESCRIPTIONS.values())
        self.assertEqual(game,{'an explosion or a gunshot','fire crackling','a monster roaring'})
        self.assertTrue(game<=set(DEFAULT_DESCRIPTIONS))
        self.assertEqual(len(DEFAULT_DESCRIPTIONS),len(set(DEFAULT_DESCRIPTIONS)))
        for rejected in ('footsteps','glass breaking','a victory jingle','a cartoon jump sound'):
            self.assertNotIn(rejected,DEFAULT_DESCRIPTIONS)

    def test_raw_model_scores_keep_every_description_and_reject_nonfinite(self):
        labels=['설명 '+str(i) for i in range(12)]
        values=SimpleNamespace(tolist=lambda:[float(i) for i in range(len(labels))])
        model=lambda **_kwargs:SimpleNamespace(logits_per_audio=[values])
        processor=lambda **_kwargs:{'some_tensor':'input'}
        with patch.dict(sys.modules,{'torch':SimpleNamespace(inference_mode=contextlib.nullcontext)}):
            result=model_scores([0.0],processor,model,labels)
            self.assertEqual(len(result),len(labels))
            self.assertEqual(result[0],{'description':labels[-1],'score':11.0})
            values.tolist=lambda:[float('nan')]*len(labels)
            with self.assertRaisesRegex(ValueError,'점수'):
                model_scores([0.0],processor,model,labels)

    def make_wav(self, path, count, sample):
        with wave.open(str(path),'wb') as stream:
            stream.setnchannels(1);stream.setsampwidth(2);stream.setframerate(48000)
            stream.writeframes(int(sample).to_bytes(2,'little',signed=True)*count)

    def test_streams_each_track_with_measured_limit_and_preserves_missing_coverage(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);first=root/'첫 트랙.wav';second=root/'다음 트랙.wav'
            self.make_wav(first,240,1000);self.make_wav(second,480,2000)
            args=SimpleNamespace(audio=[f'0:{first}',f'1:{second}'],start_sec=0.,end_sec=.01,
                window_sec=.01,output=str(root/'output.json'),model_directory=str(root),
                allow_download=False,label=['label '+str(i) for i in range(12)])
            model=SimpleNamespace(feature_extractor=SimpleNamespace(nb_max_samples=120,sampling_rate=48000))
            calls=[]
            def classify(samples,_processor,_model,labels):
                calls.append((len(samples),float(samples[0]),list(labels)))
                return [{'description':label,'score':float(i)} for i,label in enumerate(labels)]
            with patch('backend.broadcast_audio_worker.load_audio_model',return_value=(model,object())) as load, \
                 patch('backend.broadcast_audio_worker.model_scores',side_effect=classify):
                analyze(args)
            load.assert_called_once_with({'model_download_directory':str(root),'allow_audio_model_download':False})
            observations=json.loads((root/'output.json').read_text(encoding='utf-8'))['observations']
            audio=[item for item in observations if item['kind']=='AUDIO_TEXT_SIMILARITY']
            self.assertEqual([item['track_index'] for item in audio],[0,0,1,1,1,1])
            self.assertTrue(all(item['confidence'] is None and not item['payload']['score_is_probability'] for item in audio))
            self.assertTrue(all(len(item['payload']['ranked_descriptions'])==12 for item in audio))
            self.assertEqual(sum(count for count,sample,_ in calls if sample<.05),240)
            self.assertEqual(sum(count for count,sample,_ in calls if sample>.05),480)
            self.assertTrue(all(count<=120 for count,_,_ in calls))
            for track,end in ((0,.005),(1,.01)):
                spans=[item for item in audio if item['track_index']==track]
                self.assertEqual(spans[0]['start_sec'],0.)
                self.assertEqual(spans[-1]['end_sec'],end)
                self.assertTrue(all(a['end_sec']==b['start_sec'] for a,b in zip(spans,spans[1:])))
            gaps=[item for item in observations if item['kind']=='AUDIO_COVERAGE_GAP']
            self.assertEqual([(item['track_index'],item['start_sec'],item['end_sec']) for item in gaps],[(0,.005,.01)])
            self.assertEqual(parse_track(f'1:{second}'),(1,second.resolve()))

    def test_external_audio_contract_keeps_track_time_and_all_labels(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);audio=root/'audio.wav';self.make_wav(audio,480,1200)
            output=root/'result.json';processor=SimpleNamespace(feature_extractor=SimpleNamespace(
                nb_max_samples=240,sampling_rate=48000))
            def runner(command,**_kwargs):
                def arg(name):return command[command.index(name)+1]
                args=SimpleNamespace(audio=[arg('--audio')],start_sec=float(arg('--start-sec')),
                    end_sec=float(arg('--end-sec')),window_sec=float(arg('--window-sec')),
                    output=arg('--output'),model_directory=str(root),allow_download=False,label=None)
                analyze(args)
                return SimpleNamespace(returncode=0,stderr='',stdout='')
            with patch('backend.broadcast_audio_worker.load_audio_model',return_value=(processor,object())), \
                 patch('backend.broadcast_audio_worker.model_scores',return_value=[{'description':'laughter','score':1.2}]):
                result=run_audio_analyzer(['worker'],[audio],output,.01,start_sec=0,end_sec=.01,
                                          window_sec=.01,runner=runner)
            self.assertEqual([(row['start_sec'],row['end_sec'],row['track_index'])
                              for row in result['observations']],[(0.,.005,0),(.005,.01,0)])
            self.assertEqual(result['observations'][0]['payload']['ranked_descriptions'][0]['score'],1.2)

    def test_failure_preserves_previous_output_and_prevents_implicit_download(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);audio=root/'audio.wav';self.make_wav(audio,240,1)
            output=root/'output.json';output.write_text('original',encoding='utf-8')
            args=SimpleNamespace(audio=[f'0:{audio}'],start_sec=0.,end_sec=.005,window_sec=.005,
                output=str(output),model_directory=str(root),allow_download=False,label=None)
            with patch('backend.broadcast_audio_worker.load_audio_model',side_effect=ValueError('model unavailable')) as load:
                with self.assertRaisesRegex(ValueError,'model unavailable'):analyze(args)
            self.assertFalse(load.call_args.args[0]['allow_audio_model_download'])
            self.assertEqual(output.read_text(encoding='utf-8'),'original')

    def test_selected_cuda_unavailable_is_reported_without_silent_cpu_fallback(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);audio=root/'audio.wav';self.make_wav(audio,240,1)
            args=SimpleNamespace(audio=[f'0:{audio}'],start_sec=0.,end_sec=.005,window_sec=.005,
                output=str(root/'out.json'),model_directory=str(root),allow_download=False,label=None,device='cuda')
            processor=SimpleNamespace(feature_extractor=SimpleNamespace(nb_max_samples=240,sampling_rate=48000))
            fake_torch=SimpleNamespace(cuda=SimpleNamespace(is_available=lambda:False))
            with patch('backend.broadcast_audio_worker.load_audio_model',return_value=(processor,object())), \
                 patch.dict('sys.modules',{'torch':fake_torch}),self.assertRaisesRegex(ValueError,'CUDA'):
                analyze(args)

    def test_pipeline_passes_model_observations_to_local_producer(self):
        from backend.database import Database
        from backend.pipeline import PipelineManager
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);audio=root/'audio.wav';self.make_wav(audio,480,1200)
            models=root/'models';model_dir=models/'clap-htsat-unfused';model_dir.mkdir(parents=True)
            (model_dir/'config.json').write_text('{}',encoding='utf-8')
            (model_dir/'model.safetensors').write_bytes(b'fake model')
            processor=SimpleNamespace(feature_extractor=SimpleNamespace(nb_max_samples=240,sampling_rate=48000))
            def runner(command,**_kwargs):
                def arg(name):return command[command.index(name)+1]
                args=SimpleNamespace(audio=[arg('--audio')],start_sec=float(arg('--start-sec')),
                    end_sec=float(arg('--end-sec')),window_sec=float(arg('--window-sec')),
                    output=arg('--output'),model_directory=str(models),allow_download=False,label=None,device='cpu')
                analyze(args)
                return SimpleNamespace(returncode=0,stderr='',stdout='')
            db=Database(root/'db');project=db.create_project({'file_path':str(root/'video.mkv')})
            captured=[]
            manager=PipelineManager(db,probe=lambda _:SimpleNamespace(to_dict=lambda:{
                'duration_sec':.01,'width':1920,'height':1080,'audio_tracks':1}),
                produce=lambda _command,data,*_args:captured.append(data) or {
                    'manifest':{'schema_version':1,'events':[],'candidates':[],'episodes':[]}})
            options={'broadcast_audio_analysis':True,'broadcast_audio_window_sec':.01,
                'audio_analysis':True,'audio_window_sec':.01,'audio_paths':[str(audio)],
                'audio_executable':['python',str(Path.cwd()/'backend'/'broadcast_audio_worker.py'),
                                    '--model-directory',str(models),'--device','cpu'],
                'producer_executable':['python',str(Path.cwd()/'backend'/'local_ai.py')]}
            try:
                with patch.object(manager.processes,'runner',return_value=runner), \
                     patch('backend.pipeline._local_producer_model_cache_identity',return_value=None), \
                     patch('backend.broadcast_audio_worker.load_audio_model',return_value=(processor,object())), \
                     patch('backend.broadcast_audio_worker.model_scores',return_value=[{'description':'laughter','score':1.2}]):
                    manager._run(project['project_id'],options,False,threading.Event())
                self.assertEqual(len(captured),1)
                observations=captured[0]['audio_discovery_observations']
                self.assertEqual(len(observations),2)
                self.assertTrue(all(o['kind']=='AUDIO_TEXT_SIMILARITY' for o in observations))
                self.assertFalse(observations[0]['payload']['score_is_probability'])
            finally:manager.shutdown()


if __name__=='__main__':
    unittest.main()
