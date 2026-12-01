import json
import tempfile
import threading
import time
import unittest
from concurrent.futures import Future
from pathlib import Path
from types import SimpleNamespace

from backend.database import Database
from backend.pipeline import PipelineManager


class PipelineTest(unittest.TestCase):
    def test_silent_source_skips_speech_recognition_and_keeps_supplied_transcript(self):
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as directory:
            db=Database(Path(directory)/'pipeline.db');project=db.create_project({'file_path':'/media/silent.mkv'})
            pid=project['project_id'];media={'duration_sec':10,'width':1920,'height':1080,'audio_tracks':0}
            db.set_media_info(pid,media)
            db.replace_transcript(pid,[{'track_index':0,'start_sec':1,'end_sec':2,'text':'사용자가 입력한 대사',
                                       'speaker_tag':'UNKNOWN','confidence':None,'words':[]}])
            manager=PipelineManager(db,probe=lambda _:SimpleNamespace(to_dict=lambda:media))
            try:
                with patch.object(manager,'_transcribe_chunk',side_effect=AssertionError('no audio')) as stt:
                    manager._run(pid,{'stt_executable':['stt'],'stt_track_index':0},False,threading.Event())
                stt.assert_not_called()
                self.assertEqual(db.analysis_input(pid)['transcript'][0]['text'],'사용자가 입력한 대사')
                self.assertTrue(any('음성 인식을 건너뛰고' in row['message'] for row in db.logs(pid)))
            finally:manager.shutdown()
    def test_local_sound_model_checkpoint_changes_do_not_repeat_speech(self):
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);database=Database(root/'pipeline.db')
            project=database.create_project({'file_path':str(root/'video.mkv')});pid=project['project_id']
            audio=root/'track.wav';audio.write_bytes(b'audio')
            model=root/'models'/'clap-htsat-unfused';model.mkdir(parents=True)
            (model/'config.json').write_text('{}',encoding='utf-8')
            weights=model/'model.safetensors';weights.write_bytes(b'first model')
            worker=str(Path.cwd()/'backend'/'broadcast_audio_worker.py')
            command=['python',worker,'--model-directory',str(model.parent)]
            calls=[]
            def analyze(_command,_paths,_output,_duration,*,start_sec,end_sec,window_sec):
                calls.append(start_sec)
                return {'observations':[{'kind':'AUDIO_TEXT_SIMILARITY','track_index':0,
                    'start_sec':start_sec,'end_sec':end_sec,'payload':{'score_is_probability':False}}]}
            manager=PipelineManager(database,probe=lambda _:SimpleNamespace(to_dict=lambda:{
                'duration_sec':10,'width':1920,'height':1080,'audio_tracks':1}),analyze_external_audio=analyze)
            options={'broadcast_audio_analysis':True,'broadcast_audio_window_sec':2,'broadcast_audio_download':False,
                'audio_analysis':True,'audio_executable':command,'audio_paths':[str(audio)],
                'audio_window_sec':2,'audio_analysis_chunk_sec':4,'stt_executable':['fake-stt']}
            before={key:value for key,value in options.items() if key not in (
                'broadcast_audio_analysis','broadcast_audio_window_sec','broadcast_audio_download',
                'audio_analysis','audio_executable','audio_window_sec','audio_analysis_chunk_sec')}
            self.assertEqual(manager.analysis_input_hash(str(root/'video.mkv'),before),
                             manager.analysis_input_hash(str(root/'video.mkv'),options))
            try:
                with patch.object(manager,'_transcribe_chunk',return_value={'segments':[]}) as stt:
                    manager._run(pid,options,True,threading.Event())
                    manager._run(pid,options,True,threading.Event())
                    self.assertEqual(calls,[0,4,8])
                    self.assertEqual(stt.call_count,1)
                    weights.write_bytes(b'changed model weights')
                    manager._run(pid,options,True,threading.Event())
                    self.assertEqual(calls,[0,4,8,0,4,8])
                    self.assertEqual(stt.call_count,1)
                    changed={**options,'broadcast_audio_window_sec':3,'audio_window_sec':3}
                    manager._run(pid,changed,True,threading.Event())
                    self.assertEqual(calls,[0,4,8,0,4,8,0,4,8])
                    self.assertEqual(stt.call_count,1)
            finally:manager.shutdown()

    def test_user_selected_work_folder_is_isolated_per_project_and_used_for_render(self):
        from backend.pipeline import _project_artifact_root
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory).resolve()
            options={'analysis_workspace_directory':str(root)}
            first=_project_artifact_root('project-one',options)
            second=_project_artifact_root('project-two',{**options,'render_only':True})
            self.assertEqual(first,root/'AICUT-작업'/'project-one')
            self.assertEqual(second,root/'AICUT-작업'/'project-two')
            self.assertNotEqual(first,second)
            self.assertEqual(_project_artifact_root('project-one',{'output_directory':str(root/'old')}),root/'old')
            with self.assertRaisesRegex(ValueError,'분석 작업 폴더'):
                _project_artifact_root('project-one',{'analysis_workspace_directory':'relative/folder'})

    def test_analysis_and_render_receive_the_same_selected_workspace(self):
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory).resolve();database=Database(root/'pipeline.db')
            project=database.create_project({'file_path':'/media/live.mkv'});pid=project['project_id']
            media={'duration_sec':10,'width':1920,'height':1080,'audio_tracks':0}
            outputs=[]
            manager=PipelineManager(database,probe=lambda _:SimpleNamespace(to_dict=lambda:media),
                render_episode=lambda *_args,**_kwargs:None,
                produce=lambda _command,_data,output,_duration:outputs.append(output) or {
                    'manifest':{'schema_version':1,'events':[],'candidates':[],'episodes':[]}})
            try:
                options={'analysis_workspace_directory':str(root),'producer_executable':['producer']}
                manager._run(pid,options,False,threading.Event())
                expected=root/'AICUT-작업'/pid
                self.assertEqual(outputs,[expected/'producer'])
                with patch.object(manager,'_render_project',return_value={}) as render:
                    manager._run(pid,{**options,'render_only':True},False,threading.Event())
                self.assertEqual(render.call_args.args[4],expected)
            finally:manager.shutdown()

    def test_audio_discovery_only_uses_observations_from_current_analysis(self):
        from backend.pipeline import _current_audio_discovery_observations
        coarse={'modality':'AUDIO','kind':'SIGNAL_WINDOW'}
        precise={'modality':'AUDIO','kind':'PRECISION_AUDIO'}
        visual={'modality':'VISION','kind':'SAMPLED_VISIBLE_STATE'}
        saved=[coarse,precise,visual]
        self.assertEqual(_current_audio_discovery_observations(saved,False,False),[])
        self.assertEqual(_current_audio_discovery_observations(saved,True,False),[coarse])
        self.assertEqual(_current_audio_discovery_observations(saved,False,True),[precise])
        self.assertEqual(_current_audio_discovery_observations(saved,True,True),[coarse,precise])
        self.assertEqual(saved,[coarse,precise,visual])

    def test_transcript_source_provenance_only_for_project_extracted_audio(self):
        from unittest.mock import patch
        from backend.media import source_file_identity
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);source=root/'video.mkv';source.write_bytes(b'project media')
            external=root/'external.wav';external.write_bytes(b'external audio')
            db=Database(root/'db');project=db.create_project({'file_path':str(source)})['project_id']
            manager=PipelineManager(db,
                probe=lambda _:SimpleNamespace(to_dict=lambda:{'duration_sec':10,'width':1920,'height':1080,'audio_tracks':1}),
                preprocess=lambda _plan:{'artifacts':[]})
            row={'track_index':0,'start_sec':0,'end_sec':1,'text':'대사','speaker_tag':'A','confidence':None,'words':[]}
            options={'preprocess':True,'preprocess_audio_only':True,'stt_executable':['test-stt'],
                     'stt_track_index':0,'output_directory':str(root/'artifacts')}
            try:
                with patch.object(manager,'_transcribe_chunk',return_value={'segments':[row]}):
                    manager._run(project,options,False,threading.Event())
                    self.assertEqual(db.transcript_source_identity(project),source_file_identity(source))
                    manager._run(project,{**options,'audio_paths':[str(external)]},False,threading.Event())
                    self.assertIsNone(db.transcript_source_identity(project))
            finally:manager.shutdown()

    def test_changed_source_during_transcription_does_not_save_wrong_transcript(self):
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);source=root/'video.mkv';source.write_bytes(b'old media')
            db=Database(root/'db');project=db.create_project({'file_path':str(source)})['project_id']
            manager=PipelineManager(db,
                probe=lambda _:SimpleNamespace(to_dict=lambda:{'duration_sec':10,'width':1920,'height':1080,'audio_tracks':1}),
                preprocess=lambda _plan:{'artifacts':[]})
            def transcribe(*_args,**_kwargs):
                source.write_bytes(b'new media')
                return {'segments':[{'track_index':0,'start_sec':0,'end_sec':1,'text':'이전 대사',
                                     'speaker_tag':'A','confidence':None,'words':[]}]}
            options={'preprocess':True,'preprocess_audio_only':True,'stt_executable':['test-stt'],
                     'stt_track_index':0,'output_directory':str(root/'artifacts')}
            try:
                with patch.object(manager,'_transcribe_chunk',side_effect=transcribe):
                    manager._run(project,options,False,threading.Event())
                self.assertEqual(db.get_project(project)['status'],'FAILED')
                self.assertEqual(db.analysis_input(project)['transcript'],[])
                self.assertIsNone(db.transcript_source_identity(project))
            finally:manager.shutdown()

    def test_editor_and_async_jobs_share_project_reservation(self):
        from unittest.mock import Mock
        db=Mock();db.recover_interrupted_pipeline_steps.return_value=[]
        db.get_project.return_value={'status':'REVIEW_PENDING'};db.pipeline_steps.return_value=[]
        manager=PipelineManager(db)
        entered=threading.Event();release=threading.Event(); errors=[]
        def execute(_project,_configuration,_resume,cancel):
            entered.set()
            if not release.wait(5):errors.append('timeout')
        manager._run=execute
        def run_editor():
            try:manager.run_sync('p',options={'editing_style_id':'A'})
            except Exception as error:errors.append(error)
        thread=threading.Thread(target=run_editor)
        try:
            thread.start();self.assertTrue(entered.wait(5))
            self.assertTrue(manager.has_running_jobs())
            self.assertFalse(manager.submit('p',options={'editing_style_id':'B'}))
            db.run_options.assert_not_called()
            with self.assertRaisesRegex(RuntimeError,'이미 실행 중'):
                manager.run_sync('p',options={'editing_style_id':'C'})
        finally:
            release.set();thread.join(timeout=5);manager.shutdown()
        self.assertFalse(thread.is_alive())
        self.assertEqual(errors,[])
        self.assertFalse(manager.has_running_jobs())

    def test_running_async_job_rejects_editor_job(self):
        from unittest.mock import Mock
        db=Mock();db.recover_interrupted_pipeline_steps.return_value=[]
        manager=PipelineManager(db)
        entered=threading.Event();release=threading.Event()
        def execute(_project,_configuration,_resume,_cancel):
            entered.set();release.wait(5)
        manager._run=execute
        try:
            self.assertTrue(manager.submit('p',options={'editing_style_id':'A'}))
            self.assertTrue(entered.wait(5))
            with self.assertRaisesRegex(RuntimeError,'이미 실행 중'):
                manager.run_sync('p',options={'editing_style_id':'B'})
            db.run_options.assert_called_once_with('p',{'editing_style_id':'A'})
        finally:
            release.set();manager.shutdown()

    def test_subtitle_status_reads_current_recovery_instead_of_old_alignment(self):
        from unittest.mock import Mock
        import os
        with tempfile.TemporaryDirectory() as directory:
            db=Mock(); db.recover_interrupted_pipeline_steps.return_value=[]
            db.get_project.return_value={'status':'RENDERING'}
            db.pipeline_steps.return_value=[{'step':'SUBTITLES_episode','status':'RUNNING'}]
            db.run_options.return_value={'output_directory':directory}
            base=Path(directory)/'subtitles'/'episode'
            old=base.with_suffix('.alignment')/'aligned.progress.json'
            old.parent.mkdir(parents=True)
            old.write_text(json.dumps({'message':'old 304/304'}),encoding='utf-8')
            os.utime(old,(1,1))
            current=base.with_suffix('.progress.json')
            current.write_text(json.dumps({'message':'대사 재확인 1/2'}),encoding='utf-8')
            manager=PipelineManager(db)
            future=Future(); manager._jobs['p']=future
            try:
                self.assertEqual(manager.state('p')['model_progress'],'대사 재확인 1/2')
            finally:
                future.set_result(None)
                manager.shutdown()

    def test_status_reads_progress_from_selected_project_workspace(self):
        from unittest.mock import Mock
        with tempfile.TemporaryDirectory() as directory:
            db=Mock(); db.recover_interrupted_pipeline_steps.return_value=[]
            db.get_project.return_value={'status':'PLANNING'}
            db.run_options.return_value={'analysis_workspace_directory':directory}
            manager=PipelineManager(db)
            future=Future(); manager._jobs['p']=future
            root=Path(directory)/'AICUT-작업'/'p'
            try:
                for step,relative in (
                        ('AI_PRODUCER','producer/producer-output.progress.json'),
                        ('LONGFORM_COMPOSE','longform/producer-output.progress.json'),
                        ('SUBTITLES_episode','subtitles/episode.progress.json')):
                    with self.subTest(step=step):
                        path=root/relative
                        path.parent.mkdir(parents=True,exist_ok=True)
                        path.write_text(json.dumps({'message':step}),encoding='utf-8')
                        db.pipeline_steps.return_value=[{'step':step,'status':'RUNNING'}]
                        self.assertEqual(manager.state('p')['model_progress'],step)
            finally:
                future.set_result(None)
                manager.shutdown()

    def test_immediately_finished_submission_does_not_hold_callback_lock(self):
        from unittest.mock import Mock, patch
        db=Mock(); db.recover_interrupted_pipeline_steps.return_value=[]
        manager=PipelineManager(db)
        case=self
        class FinishedFuture(Future):
            def add_done_callback(self, callback):
                case.assertFalse(manager._lock.locked(), 'An immediate completion would deadlock the API')
                return super().add_done_callback(callback)
        def finished(*args):
            future=FinishedFuture();future.set_result(None);return future
        try:
            with patch.object(manager.executor,'submit',side_effect=finished):
                self.assertTrue(manager.submit('p'))
                self.assertFalse(manager.has_running_jobs())
                self.assertEqual(manager._cancel,{})
                self.assertTrue(manager.submit('p'))
        finally:
            manager.shutdown()

    def test_submit_failure_does_not_change_or_execute_requested_style(self):
        from unittest.mock import Mock, patch
        db=Mock();db.recover_interrupted_pipeline_steps.return_value=[]
        manager=PipelineManager(db)
        manager._run=Mock()
        try:
            with patch.object(manager.executor,'submit',side_effect=RuntimeError('executor stopped')):
                with self.assertRaisesRegex(RuntimeError,'executor stopped'):
                    manager.submit('p',options={'editing_style_id':'new'})
            db.run_options.assert_not_called()
            self.assertFalse(manager.has_running_jobs())
            db.run_options.side_effect=OSError('database unavailable')
            with self.assertRaisesRegex(OSError,'database unavailable'):
                manager.submit('p',options={'editing_style_id':'new'})
            self.assertFalse(manager.has_running_jobs())
        finally:
            manager.shutdown()
        manager._run.assert_not_called()

    def test_updated_style_replans_without_repeating_source_analysis(self):
        from backend.editing_styles import save_style
        with tempfile.TemporaryDirectory() as directory:
            db=Database(Path(directory)/'test.db')
            project=db.create_project({'file_path':'source.mp4'})
            style=save_style(db,{'name':'편집법','category':'게임','rules':{'pacing':'준비 유지'}})
            probes=[]; produced=[]
            def probe(path):
                probes.append(path)
                return SimpleNamespace(to_dict=lambda:{'duration_sec':10,'width':1920,'height':1080,'audio_tracks':0})
            def produce(command,data,root,duration):
                produced.append(data['editing_style']['rules'])
                return {'manifest':{'events':[],'candidates':[],'episodes':[]}}
            manager=PipelineManager(db,probe=probe,produce=produce)
            options={'producer_executable':['test-producer'],'editing_style_id':style['style_id']}
            try:
                manager.run_sync(project['project_id'],options=options)
                save_style(db,{**style,'rules':{'pacing':'준비와 결과 모두 유지'}})
                manager.run_sync(project['project_id'],options=options)
                manager.run_sync(project['project_id'],options=options)
            finally:
                manager.shutdown()
            self.assertEqual(len(probes),1)
            self.assertEqual(produced,[{'pacing':'준비 유지'},{'pacing':'준비와 결과 모두 유지'}])

    def test_new_style_selection_replans_without_repeating_source_analysis(self):
        from backend.editing_styles import save_style
        with tempfile.TemporaryDirectory() as directory:
            db=Database(Path(directory)/'test.db')
            project=db.create_project({'file_path':'source.mp4'})
            first=save_style(db,{'name':'첫 번째','category':'게임','rules':{'pacing':'준비 유지'}})
            second=save_style(db,{'name':'두 번째','category':'게임','rules':{'pacing':'결과 유지'}})
            probes=[]; produced=[]
            def probe(path):
                probes.append(path)
                return SimpleNamespace(to_dict=lambda:{'duration_sec':10,'width':1920,'height':1080,'audio_tracks':0})
            def produce(command,data,root,duration):
                produced.append(data['editing_style']['name'])
                return {'manifest':{'events':[],'candidates':[],'episodes':[]}}
            manager=PipelineManager(db,probe=probe,produce=produce)
            try:
                for style in (first,second):
                    manager.run_sync(project['project_id'],options={'producer_executable':['test-producer'],
                        'editing_style_id':style['style_id']})
            finally:manager.shutdown()
            self.assertEqual(len(probes),1)
            self.assertEqual(produced,['첫 번째','두 번째'])

    def test_effect_planning_version_only_replans_style_producer(self):
        from backend.editing_styles import save_style
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as directory:
            db=Database(Path(directory)/'test.db')
            project=db.create_project({'file_path':'source.mp4'})
            style=save_style(db,{'name':'편집법','category':'게임','render_settings':{'zoom_ratio':1.2}})
            probes=[];produced=[]
            def probe(path):
                probes.append(path)
                return SimpleNamespace(to_dict=lambda:{'duration_sec':10,'width':1920,'height':1080,'audio_tracks':0})
            def produce(command,data,root,duration):
                produced.append(data['editing_style']['name'])
                return {'manifest':{'events':[],'candidates':[],'episodes':[]}}
            manager=PipelineManager(db,probe=probe,produce=produce)
            options={'producer_executable':['python','/app/backend/local_ai.py','produce','--ollama-model','model'],
                     'editing_style_id':style['style_id']}
            try:
                with patch('backend.pipeline._local_producer_model_cache_identity',return_value={'digest':'stable'}), \
                     patch('backend.local_ai.editing_style_signature',return_value='effect-v1'):
                    manager.run_sync(project['project_id'],options=options)
                    manager.run_sync(project['project_id'],options=options)
                with patch('backend.pipeline._local_producer_model_cache_identity',return_value={'digest':'stable'}), \
                     patch('backend.local_ai.editing_style_signature',return_value='effect-v2'):
                    manager.run_sync(project['project_id'],options=options)
            finally:
                manager.shutdown()
            self.assertEqual(len(probes),1)
            self.assertEqual(produced,['편집법','편집법'])

    def test_subtitle_style_change_does_not_invalidate_source_analysis(self):
        from backend.editing_styles import save_style
        with tempfile.TemporaryDirectory() as directory:
            db=Database(Path(directory)/'test.db')
            project=db.create_project({'file_path':'source.mp4'})
            subtitle={'font_name':'Arial','font_size':52,'primary_color':'&H00FFFFFF',
                      'outline_color':'&H00000000','margin_v':80}
            style=save_style(db,{'name':'편집법','category':'게임','rules':{},'subtitle_style':subtitle})
            probes=[]
            def probe(path):
                probes.append(path)
                return SimpleNamespace(to_dict=lambda:{'duration_sec':10,'width':1920,'height':1080,'audio_tracks':0})
            manager=PipelineManager(db,probe=probe,produce=lambda *args:{'manifest':{'events':[],'candidates':[],'episodes':[]}})
            options={'producer_executable':['test-producer'],'editing_style_id':style['style_id']}
            try:
                manager.run_sync(project['project_id'],options=options)
                save_style(db,{**style,'subtitle_style':{**subtitle,'font_size':64}})
                manager.run_sync(project['project_id'],options=options)
            finally:manager.shutdown()
            self.assertEqual(len(probes),1)

    def test_style_and_reviewed_examples_stay_consistent_through_one_run(self):
        from backend.editing_styles import save_style
        with tempfile.TemporaryDirectory() as directory:
            db=Database(Path(directory)/'test.db')
            project=db.create_project({'file_path':'source.mp4'})
            first=db.save_source_output_pair('local-source','youtube-output',
                {'human_reviewed':True,'editing_instruction':'이전 예시'})
            style=save_style(db,{'name':'편집법','category':'게임','rules':{'pacing':'이전'},'pair_id':first['pair_id']})
            calls=[]
            def probe(path):
                second=db.save_source_output_pair('youtube-source','local-output',
                    {'human_reviewed':True,'editing_instruction':'새 예시'})
                save_style(db,{**style,'rules':{'pacing':'새 설정'},'pair_id':second['pair_id']})
                return SimpleNamespace(to_dict=lambda:{'duration_sec':10,'width':1920,'height':1080,'audio_tracks':0})
            def produce(command,data,root,duration):
                calls.append((data['editing_style']['rules']['pacing'],
                              [item['instruction'] for item in data['reviewed_editing_examples']]))
                return {'manifest':{'events':[],'candidates':[],'episodes':[]}}
            manager=PipelineManager(db,probe=probe,produce=produce)
            options={'producer_executable':['test-producer'],'editing_style_id':style['style_id']}
            try:
                manager.run_sync(project['project_id'],options=options)
                manager.run_sync(project['project_id'],options=options)
            finally:manager.shutdown()
            self.assertEqual(calls[0],('이전',['이전 예시']))
            self.assertEqual(calls[1][0],'새 설정')
            self.assertCountEqual(calls[1][1],['이전 예시','새 예시'])

    def test_startup_cancels_orphaned_render_even_when_step_was_already_recovered(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Database(Path(directory)/'pipeline.db')
            project = database.create_project({'file_path': '/media/live.mkv'})
            manifest = json.loads((Path(__file__).parent/'fixtures'/'analysis-manifest.json').read_text())
            database.import_analysis(project['project_id'], manifest)
            database.set_render_status('episode-operation','RUNNING','/output/previous.mp4')
            database.save_pipeline_step(project['project_id'],'RENDER_episode-operation','CANCELLED',97)
            manager = PipelineManager(database)
            recovered = database.get_episode('episode-operation')
            self.assertEqual(recovered['render_status'],'CANCELLED')
            self.assertEqual(recovered['output_mp4_path'],'/output/previous.mp4')
            self.assertFalse(manager._jobs)
            manager.shutdown()
            database.set_render_status('episode-operation','COMPLETE','/output/complete.mp4')
            database.recover_interrupted_pipeline_steps()
            self.assertEqual(database.get_episode('episode-operation')['render_status'],'COMPLETE')

    def test_all_rejected_candidates_do_not_become_video_ready_after_render_stage(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            database = Database(root/'pipeline.db')
            project = database.create_project({'file_path': '/media/source.mkv'})
            manifest = root/'manifest.json'
            manifest.write_text(json.dumps({'events': [], 'episodes': [], 'candidates': [
                {'candidate_id': 'rejected', 'summary': '불완전한 사건', 'event_ids': [],
                 'decision': 'REJECT', 'decision_reason': '결과 근거가 없음', 'independence_score': .5}
            ]}), encoding='utf-8')
            manager = PipelineManager(database, probe=lambda _: SimpleNamespace(to_dict=lambda: {
                'duration_sec': 10, 'width': 1920, 'height': 1080, 'audio_tracks': 0}))
            manager._run(project['project_id'], {'manifest_path': str(manifest), 'render': True,
                'render_output_directory':str(root)}, True, threading.Event())
            self.assertEqual(database.get_project(project['project_id'])['status'], 'NO_CONTENT')
            self.assertEqual(database.list_candidates(project['project_id'])[0]['decision_reason'], '결과 근거가 없음')
            manager.shutdown()

    def test_candidate_vision_configuration_preserves_existing_analysis_hash(self):
        with tempfile.TemporaryDirectory() as directory:
            manager = PipelineManager(Database(Path(directory)/'pipeline.db'))
            command = ['python', '/app/backend/local_ai.py', 'produce', '--ollama-model', 'text']
            original = manager._input_hash('source', {'producer_executable': command})
            with_memory=manager._input_hash('source',{'producer_executable':command,
                'understanding_executable':['python','/backend/local_ai.py','understand','--ollama-model','selected']})
            self.assertEqual(original,with_memory)
            with_visual_memory=manager._input_hash('source',{'producer_executable':command,
                'vision_analysis':True,'vision_interval_sec':7,
                'vision_executable':['python','/backend/local_ai.py','vision','--vision-model','selected']})
            self.assertEqual(original,with_visual_memory)
            self.assertEqual(original,manager._input_hash('source',{
                'producer_executable':command,'vision_analysis':False}))
            upgraded = manager._input_hash('source', {'producer_executable': command +
                                            ['--vision-model', 'vision', '--ffmpeg', '/tools/ffmpeg']})
            self.assertEqual(original, upgraded)
            aligned = manager._input_hash('source', {'producer_executable': command,
                                                    'subtitle_alignment': {'model_path': 'selected-model'}})
            self.assertEqual(original, aligned)
            manager.shutdown()

    def test_completed_async_job_releases_in_memory_tracking(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Database(Path(directory) / "pipeline.db")
            project = database.create_project({"file_path": "/media/live.mkv"})
            manager = PipelineManager(database, probe=lambda _path: SimpleNamespace(to_dict=lambda: {
                "duration_sec": 10, "width": 1920, "height": 1080, "audio_tracks": 0,
            }))
            try:
                self.assertTrue(manager.submit(project["project_id"]))
                # The SQLite work can take longer than two seconds on a busy machine.
                deadline = time.monotonic() + 30
                while project["project_id"] in manager._jobs and time.monotonic() < deadline:
                    time.sleep(0.01)
                self.assertNotIn(project["project_id"], manager._jobs)
                self.assertNotIn(project["project_id"], manager._cancel)
            finally:
                manager.shutdown()

    def test_pipeline_persists_steps_and_reuses_checkpoints(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Database(Path(directory) / "pipeline.db")
            project = database.create_project({"file_path": "/media/live.mkv"})
            calls = []

            def probe(_path):
                calls.append("probe")
                return SimpleNamespace(to_dict=lambda: {
                    "duration_sec": 100, "width": 1920, "height": 1080, "audio_tracks": 0,
                })

            manager = PipelineManager(database, probe=probe)
            manager._run(project["project_id"], {"coarse_window_sec": 30}, True, threading.Event())
            self.assertEqual(
                [step["step"] for step in database.pipeline_steps(project["project_id"])],
                ["PROBE", "SCAN_PLAN"],
            )
            self.assertEqual(database.get_project(project["project_id"])["status"], "UNDERSTANDING")
            manager._run(project["project_id"], {"coarse_window_sec": 30}, True, threading.Event())
            self.assertEqual(calls, ["probe"])
            manager.shutdown()

    def test_shutdown_cancels_active_project_events_and_child_processes(self):
        with tempfile.TemporaryDirectory() as directory:
            manager = PipelineManager(Database(Path(directory) / "pipeline.db"))
            event = threading.Event()
            future = Future()
            cancelled = []
            manager._jobs["project-one"] = future
            manager._cancel["project-one"] = event
            manager.processes = SimpleNamespace(cancel=lambda project_id: cancelled.append(project_id))
            self.assertEqual(manager.cancel_all(), 1)
            manager.shutdown(cancel_running=False)
        self.assertTrue(event.is_set())
        self.assertEqual(cancelled, ["project-one"])

    def test_new_manager_recovers_orphaned_running_step_for_explicit_resume(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Database(Path(directory) / "pipeline.db")
            project = database.create_project({"file_path": "/media/live.mkv"})
            database.update_status(project["project_id"], "ANALYZING", 20, "running")
            database.save_pipeline_step(project["project_id"], "VISION_ANALYSIS", "RUNNING", 20)
            manager = PipelineManager(database)
            step = database.pipeline_steps(project["project_id"])[0]
            recovered_project = database.get_project(project["project_id"])
            logs = database.logs(project["project_id"])
            manager.shutdown()
        self.assertEqual(manager.recovered_steps, [{
            "project_id": project["project_id"], "step": "VISION_ANALYSIS",
        }])
        self.assertEqual(step["status"], "CANCELLED")
        self.assertIn("이전 프로세스", step["error_message"])
        self.assertEqual(recovered_project["status"], "QUEUED")
        self.assertIn("복구", logs[0]["message"])

    def test_failed_step_is_durable_and_project_can_retry(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Database(Path(directory) / "pipeline.db")
            project = database.create_project({"file_path": "/missing.mkv"})
            manager = PipelineManager(database, probe=lambda _path: (_ for _ in ()).throw(RuntimeError("probe failed")))
            manager._run(project["project_id"], {}, True, threading.Event())
            self.assertEqual(database.get_project(project["project_id"])["status"], "FAILED")
            self.assertEqual(database.pipeline_steps(project["project_id"])[0]["status"], "FAILED")
            manager.shutdown()

    def test_step_retry_policy_recovers_and_records_each_attempt(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Database(Path(directory) / "pipeline.db")
            project = database.create_project({"file_path": "/media/live.mkv"})
            calls = []

            def probe(_path):
                calls.append("probe")
                if len(calls) == 1:
                    raise RuntimeError("temporary probe failure")
                return SimpleNamespace(to_dict=lambda: {
                    "duration_sec": 100, "width": 1920, "height": 1080, "audio_tracks": 0,
                })

            manager = PipelineManager(database, probe=probe)
            manager._run(project["project_id"], {
                "retry_policy": {"PROBE": {"max_attempts": 2, "backoff_sec": 0}},
            }, True, threading.Event())
            probe_step = database.pipeline_steps(project["project_id"])[0]
            self.assertEqual(calls, ["probe", "probe"])
            self.assertEqual(probe_step["status"], "COMPLETE")
            self.assertEqual(probe_step["attempt_count"], 2)
            self.assertIsNone(probe_step["error_message"])
            manager.shutdown()

    def test_invalid_retry_policy_fails_before_analysis(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Database(Path(directory) / "pipeline.db")
            project = database.create_project({"file_path": "/media/live.mkv"})
            manager = PipelineManager(database, probe=lambda _path: self.fail("probe must not run"))
            manager._run(project["project_id"], {
                "retry_policy": {"PROBE": {"max_attempts": 0}},
            }, True, threading.Event())
            self.assertEqual(database.get_project(project["project_id"])["status"], "FAILED")
            self.assertEqual(database.pipeline_steps(project["project_id"]), [])
            manager.shutdown()

    def test_changed_options_invalidate_old_checkpoints(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Database(Path(directory) / "pipeline.db")
            project = database.create_project({"file_path": "/media/live.mkv"})
            calls = []
            manager = PipelineManager(database, probe=lambda _path: (
                calls.append("probe") or SimpleNamespace(to_dict=lambda: {
                    "duration_sec": 100, "width": 1920, "height": 1080, "audio_tracks": 0,
                })
            ))
            manager._run(project["project_id"], {"coarse_window_sec": 30}, True, threading.Event())
            first_hash = database.pipeline_steps(project["project_id"])[0]["input_hash"]
            manager._run(project["project_id"], {"coarse_window_sec": 20}, True, threading.Event())
            step = database.pipeline_steps(project["project_id"])[0]
            self.assertEqual(calls, ["probe", "probe"])
            self.assertNotEqual(first_hash, step["input_hash"])
            self.assertEqual(step["attempt_count"], 2)
            manager.shutdown()

    def test_activating_a_learned_strategy_invalidates_planning_inputs(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Database(Path(directory) / "pipeline.db")
            project = database.create_project({"file_path": "/media/live.mkv", "channel_ref": "channel"})
            calls = []
            planned_with = []
            manager = PipelineManager(database, produce=lambda _,data,*args:planned_with.append(
                data['production_strategy']) or {'manifest':{'events':[],'candidates':[],'episodes':[]}},
                probe=lambda _path: (
                calls.append("probe") or SimpleNamespace(to_dict=lambda: {
                    "duration_sec": 100, "width": 1920, "height": 1080, "audio_tracks": 0,
                })
            ))
            options={'producer_executable':['local-test-producer'],'output_directory':directory}
            try:
                manager.run_sync(project['project_id'],options=options)
                strategy = database.save_strategy_version("channel", {"proposals": [{"decision": "PROMOTE"}]})
                database.activate_strategy_version(strategy["strategy_version_id"])
                manager.run_sync(project['project_id'],options=options)
                manager.run_sync(project['project_id'],options=options)
            finally:
                manager.shutdown()
            self.assertEqual(calls, ['probe'])
            self.assertEqual([s['strategy_version_id'] if s else None for s in planned_with],
                             [None, strategy['strategy_version_id']])

    def test_corrupt_checkpoint_output_is_recomputed(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Database(Path(directory) / "pipeline.db")
            project = database.create_project({"file_path": "/media/live.mkv"})
            calls = []
            manager = PipelineManager(database, probe=lambda _path: (
                calls.append("probe") or SimpleNamespace(to_dict=lambda: {
                    "duration_sec": 100, "width": 1920, "height": 1080, "audio_tracks": 0,
                })
            ))
            manager._run(project["project_id"], {}, True, threading.Event())
            with database.connect() as connection:
                connection.execute(
                    "UPDATE pipeline_steps SET output_json='not-json' WHERE project_id=? AND step='PROBE'",
                    (project["project_id"],),
                )
            self.assertTrue(database.pipeline_steps(project["project_id"])[0]["corrupt_output"])
            manager._run(project["project_id"], {}, True, threading.Event())
            self.assertEqual(calls, ["probe", "probe"])
            self.assertFalse(database.pipeline_steps(project["project_id"])[0]["corrupt_output"])
            manager.shutdown()

    def test_missing_preprocess_artifact_invalidates_its_checkpoint(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Database(Path(directory) / "pipeline.db")
            project = database.create_project({"file_path": "/media/live.mkv"})
            calls = []

            def preprocess(_plan):
                calls.append("preprocess")
                return {"artifacts": [{"kind": "FRAMES", "path": str(Path(directory) / "missing.jpg"),
                                        "command": ["ffmpeg"]}]}

            manager = PipelineManager(
                database, preprocess=preprocess,
                probe=lambda _path: SimpleNamespace(to_dict=lambda: {
                    "duration_sec": 100, "width": 1920, "height": 1080, "audio_tracks": 0,
                }),
            )
            options = {"preprocess": True, "frame_interval_sec": 10}
            manager._run(project["project_id"], options, True, threading.Event())
            manager._run(project["project_id"], options, True, threading.Event())
            self.assertEqual(calls, ["preprocess", "preprocess"])
            manager.shutdown()

    def test_disk_check_runs_before_analysis(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Database(Path(directory) / "pipeline.db")
            project = database.create_project({"file_path": "/media/live.mkv"})
            calls = []
            manager = PipelineManager(
                database,
                probe=lambda _path: SimpleNamespace(to_dict=lambda: {
                    "duration_sec": 100, "width": 1920, "height": 1080, "audio_tracks": 0,
                }),
                check_disk=lambda _path, required, reserve: (
                    calls.append((required, reserve)) or {"available_bytes": required}
                ),
            )
            manager._run(project["project_id"], {
                "disk_check": True, "disk_required_bytes": 1000, "disk_reserve_bytes": 200,
            }, True, threading.Event())
            self.assertEqual(calls, [(1000, 200)])
            self.assertEqual([step["step"] for step in database.pipeline_steps(project["project_id"])],
                             ["PROBE", "DISK_CHECK", "SCAN_PLAN"])
            manager.shutdown()

    def test_channel_calibration_supplies_pipeline_defaults(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Database(Path(directory) / "pipeline.db")
            profile = database.save_calibration("channel-1", "profile", {
                "pipeline_options": {"coarse_window_sec": 4},
            }, 90)
            project = database.create_project({
                "file_path": "/media/live.mkv", "calibration_profile_id": profile["profile_id"],
            })
            manager = PipelineManager(database, probe=lambda _path: SimpleNamespace(to_dict=lambda: {
                "duration_sec": 10, "width": 1920, "height": 1080, "audio_tracks": 0,
            }))
            manager._run(project["project_id"], {}, True, threading.Event())
            coarse = [item for item in database.analysis_input(project["project_id"])["scan_windows"]
                      if item["pass_kind"] == "COARSE"]
            self.assertEqual([(item["start_sec"], item["end_sec"]) for item in coarse], [(0, 4), (4, 8), (8, 10)])
            self.assertEqual(database.get_calibration(profile["profile_id"])["name"], "profile")
            manager.shutdown()

    def test_long_term_understanding_carries_memory_across_windows(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Database(Path(directory) / "pipeline.db")
            project = database.create_project({"file_path": "/media/live.mkv"})
            received = []

            def understand(_executable, window, _timeline, memory, _output):
                received.append(dict(memory))
                count = memory.get("count", 0) + 1
                return {"summary": f"window {count}", "memory": {"count": count},
                        "precision_ranges": []}

            manager = PipelineManager(
                database, understand_window=understand,
                probe=lambda _path: SimpleNamespace(to_dict=lambda: {
                    "duration_sec": 10, "width": 1920, "height": 1080, "audio_tracks": 0,
                }),
            )
            manager._run(project["project_id"], {
                "coarse_window_sec": 5, "understanding_executable": ["model"],
            }, True, threading.Event())
            self.assertEqual(received, [{}, {"count": 1}])
            windows = database.analysis_input(project["project_id"])["understanding_windows"]
            self.assertEqual([item["summary"] for item in windows], ["window 1", "window 2"])
            self.assertEqual(windows[-1]["memory"]["count"], 2)
            manager.shutdown()

    def test_builtin_analysis_checkpoints_follow_model_weights_without_reprobing_source(self):
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as directory:
            database = Database(Path(directory) / 'pipeline.db')
            project = database.create_project({'file_path': '/media/live.mkv'})
            calls = {'probe': 0, 'vision': 0, 'understanding': 0}
            versions = {'vision': 'vision-a', 'text': 'text-a'}
            def probe(_path):
                calls['probe'] += 1
                return SimpleNamespace(to_dict=lambda: {'duration_sec': 10, 'width': 1920,
                    'height': 1080, 'audio_tracks': 0})
            def understand(_executable, _window, _timeline, _memory, _output):
                calls['understanding'] += 1
                return {'summary': '확인', 'memory': {}, 'precision_ranges': []}
            def vision(*_args):
                calls['vision'] += 1
                return {'observations': []}
            manager = PipelineManager(database, probe=probe, understand_window=understand)
            options = {'vision_analysis': True, 'coarse_window_sec': 10,
                'vision_executable': ['python', '/app/backend/local_ai.py', 'vision', '--vision-model', 'vision'],
                'understanding_executable': ['python', '/app/backend/local_ai.py', 'understand', '--ollama-model', 'text']}
            try:
                with patch('backend.pipeline.get_local_model_digest', side_effect=lambda model: versions[model]), \
                     patch.object(manager, '_analyze_vision_chunk', side_effect=vision):
                    manager._run(project['project_id'], options, True, threading.Event())
                    manager._run(project['project_id'], options, True, threading.Event())
                    self.assertEqual(calls, {'probe': 1, 'vision': 1, 'understanding': 1})
                    versions.update({'vision': 'vision-b', 'text': 'text-b'})
                    manager._run(project['project_id'], options, True, threading.Event())
                    self.assertEqual(calls, {'probe': 1, 'vision': 2, 'understanding': 2})
            finally:
                manager.shutdown()

    def test_missing_builtin_model_identity_does_not_reuse_analysis(self):
        from unittest.mock import patch
        from backend.pipeline import _local_analysis_model_cache_identity
        command=['python','/app/backend/local_ai.py','vision','--vision-model','vision']
        with patch('backend.pipeline.get_local_model_digest', return_value=None):
            self.assertNotEqual(_local_analysis_model_cache_identity(command,'--vision-model'),
                                _local_analysis_model_cache_identity(command,'--vision-model'))
        self.assertIsNone(_local_analysis_model_cache_identity(['custom-vision'], '--vision-model'))

    def test_disabled_frame_model_does_not_feed_old_samples_to_understanding(self):
        from backend.pipeline import _understanding_window_timeline
        window={'start_sec':0, 'end_sec':10}
        speech={'modality':'STT', 'kind':'TRANSCRIPT_SEGMENT', 'start_sec':1, 'end_sec':2}
        old_sample={'modality':'VISION', 'kind':'SAMPLED_VISIBLE_STATE', 'start_sec':2, 'end_sec':3}
        precision={'modality':'VISION', 'kind':'PRECISION_SCENE', 'start_sec':3, 'end_sec':4}
        saved=[speech, old_sample, precision]
        self.assertEqual(_understanding_window_timeline(saved,window,False),[speech,precision])
        self.assertEqual(_understanding_window_timeline(saved,window,True),saved)
        self.assertEqual(len(saved),3)

    def test_understanding_excludes_old_audio_and_future_precision_analysis(self):
        from backend.pipeline import _understanding_window_timeline
        window={'start_sec':0,'end_sec':10}
        coarse={'modality':'AUDIO','kind':'SIGNAL_WINDOW','start_sec':1,'end_sec':2}
        precision={'modality':'AUDIO','kind':'PRECISION_SIGNAL','start_sec':3,'end_sec':4}
        speech={'modality':'STT','kind':'TRANSCRIPT_SEGMENT','start_sec':4,'end_sec':5}
        saved=[coarse,precision,speech]
        self.assertEqual(_understanding_window_timeline(saved,window,False,False),[speech])
        self.assertEqual(_understanding_window_timeline(saved,window,False,True),[coarse,speech])
        self.assertEqual(saved,[coarse,precision,speech])

    def test_precision_plan_does_not_use_audio_when_no_audio_was_analyzed(self):
        with tempfile.TemporaryDirectory() as directory:
            database=Database(Path(directory)/'pipeline.db')
            project=database.create_project({'file_path':'/media/live.mkv'})
            media={'duration_sec':10,'width':1920,'height':1080,'audio_tracks':0}
            database.set_media_info(project['project_id'],media)
            old=[{'kind':'SIGNAL_WINDOW','start_sec':0,'end_sec':1,'track_index':0,
                  'payload':{'rms_dbfs':-40}},
                 {'kind':'SIGNAL_WINDOW','start_sec':1,'end_sec':2,'track_index':0,
                  'payload':{'rms_dbfs':-5}}]
            database.replace_observations(project['project_id'],'AUDIO',old)
            called=[]
            manager=PipelineManager(database,
                probe=lambda _:SimpleNamespace(to_dict=lambda:media),
                analyze_precision=lambda *_args,**_kwargs: called.append(True) or {'observations':[]})
            try:
                manager._run(project['project_id'],{'audio_analysis':True,'precision_analysis':True,
                    'precision_audio_window_sec':.2,'precision_vision_interval_sec':.4,
                    'precision_policy':{'context_before_sec':0,'context_after_sec':0,
                                        'audio_rms_delta_db':10}},False,threading.Event())
                self.assertEqual(called,[])
                self.assertEqual(len(database.analysis_input(project['project_id'])['observations']),2)
            finally:manager.shutdown()

    def test_precision_plan_does_not_use_old_vision_when_vision_disabled(self):
        with tempfile.TemporaryDirectory() as directory:
            database=Database(Path(directory)/'pipeline.db')
            project=database.create_project({'file_path':'/media/live.mkv'})
            media={'duration_sec':10,'width':1920,'height':1080,'audio_tracks':0}
            database.set_media_info(project['project_id'],media)
            database.replace_observations(project['project_id'],'VISION',[
                {'kind':'FRAME_SIGNAL','start_sec':2,'end_sec':3,'payload':{'scd.score':.9}}])
            called=[]
            manager=PipelineManager(database,probe=lambda _:SimpleNamespace(to_dict=lambda:media),
                analyze_precision=lambda *_args,**_kwargs:called.append(True) or {'observations':[]})
            try:
                manager._run(project['project_id'],{'vision_analysis':False,'precision_analysis':True,
                    'precision_audio_window_sec':.2,'precision_vision_interval_sec':.4,
                    'precision_policy':{'context_before_sec':0,'context_after_sec':0,
                                        'vision_scene_score_above':.8}},False,threading.Event())
                self.assertEqual(called,[])
                self.assertEqual(len(database.analysis_input(project['project_id'])['observations']),1)
            finally:manager.shutdown()

    def test_builtin_producer_excludes_saved_audio_if_no_tracks_were_analyzed(self):
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as directory:
            database=Database(Path(directory)/'pipeline.db')
            project=database.create_project({'file_path':'/media/live.mkv'})
            media={'duration_sec':10,'width':1920,'height':1080,'audio_tracks':0}
            database.set_media_info(project['project_id'],media)
            database.replace_observations(project['project_id'],'AUDIO',[
                {'kind':'SIGNAL_WINDOW','start_sec':0,'end_sec':1,'track_index':0,'payload':{'rms_dbfs':-10}}])
            inputs=[]
            manager=PipelineManager(database,probe=lambda _:SimpleNamespace(to_dict=lambda:media),
                produce=lambda _command,data,*_args:inputs.append(data) or {
                    'manifest':{'schema_version':1,'events':[],'candidates':[],'episodes':[]}})
            try:
                with patch('backend.pipeline._local_producer_model_cache_identity',return_value=None):
                    manager._run(project['project_id'],{'audio_analysis':True,
                        'producer_executable':['python','backend/local_ai.py']},False,threading.Event())
                self.assertEqual(len(inputs),1)
                self.assertEqual(inputs[0]['audio_discovery_observations'],[])
                self.assertEqual(len(inputs[0]['observations']),1)
            finally:manager.shutdown()

    def test_builtin_producer_respects_explicit_disabled_vision_without_deleting_observations(self):
        from unittest.mock import patch
        for disabled in (True,False):
            with self.subTest(disabled=disabled),tempfile.TemporaryDirectory() as directory:
                database=Database(Path(directory)/'pipeline.db')
                project=database.create_project({'file_path':'/media/live.mkv'})
                pid=project['project_id']
                media={'duration_sec':10,'width':1920,'height':1080,'audio_tracks':0}
                database.set_media_info(pid,media)
                database.replace_observations(pid,'VISION',[
                    {'kind':'SAMPLED_VISIBLE_STATE','start_sec':1,'end_sec':2,
                     'payload':{'model':'vision','visible':'장면','uncertain':'확인 필요',
                                'coverage':'single_frame_only','source_time_sec':1}}])
                captured=[]
                def produce(command,data,*_args):
                    captured.append((command,data))
                    return {'manifest':{'schema_version':1,'events':[],'candidates':[],'episodes':[]}}
                manager=PipelineManager(database,probe=lambda _:SimpleNamespace(to_dict=lambda:media),produce=produce)
                options={'producer_executable':['python','backend/local_ai.py','produce',
                    '--ollama-model','text','--vision-model','vision','--ffmpeg','ffmpeg']}
                if disabled:options['vision_analysis']=False
                try:
                    with patch('backend.pipeline._local_producer_model_cache_identity',return_value={'model':'same'}):
                        manager._run(pid,options,False,threading.Event())
                    command,data=captured[0]
                    self.assertEqual('--vision-model' in command,not disabled)
                    self.assertEqual('--ffmpeg' in command,not disabled)
                    self.assertEqual(any(item['modality']=='VISION' for item in data['observations']),not disabled)
                    self.assertEqual(any(item['modality']=='VISION' for item in data['timeline']),not disabled)
                    self.assertEqual(len(database.analysis_input(pid)['observations']),1)
                finally:manager.shutdown()

    def test_disabled_vision_excludes_unattributed_old_memory_from_producer(self):
        from unittest.mock import patch
        for disabled in (True,False):
            with self.subTest(disabled=disabled),tempfile.TemporaryDirectory() as directory:
                database=Database(Path(directory)/'pipeline.db')
                project=database.create_project({'file_path':'/media/live.mkv'});pid=project['project_id']
                media={'duration_sec':10,'width':1920,'height':1080,'audio_tracks':0}
                database.set_media_info(pid,media)
                database.replace_understanding_windows(pid,[{'start_sec':0,'end_sec':10,
                    'summary':'대사와 화면이 함께 섞인 예전 요약','memory':{'observed':'확인 불가'}}])
                captured=[]
                manifest={'schema_version':1,'events':[],
                    'candidates':[{'candidate_id':'c','summary':'대사','event_ids':[],
                        'independence_score':1,'decision':'MAKE','decision_reason':'근거'}],
                    'episodes':[{'episode_id':'e','candidate_ids':['c'],'target_type':'LONG',
                        'timeline':[{'source_start_sec':1,'source_end_sec':2,'scene_role':'맥락',
                                     'pacing_mode':'KEEP'}]}]}
                manager=PipelineManager(database,probe=lambda _:SimpleNamespace(to_dict=lambda:media),
                    produce=lambda _command,data,*_args:captured.append(data) or {'manifest':manifest})
                options={'producer_executable':['python','backend/local_ai.py','produce',
                                                '--ollama-model','text']}
                if disabled:options['vision_analysis']=False
                try:
                    with patch('backend.pipeline._local_producer_model_cache_identity',return_value={'model':'same'}):
                        manager._run(pid,options,False,threading.Event())
                    self.assertEqual(bool(captured[0]['understanding_windows']),not disabled)
                    self.assertEqual(len(database.analysis_input(pid)['understanding_windows']),1)
                    episode=database.get_episode('e')
                    if disabled:
                        self.assertIn('대사·소리 맥락도 함께 제외',
                                      episode['metadata']['understanding_context_exclusion'])
                        self.assertTrue(any('출처를 구분할 수 없는 이전 장기 이해 요약' in item['message']
                                            for item in database.logs(pid)))
                    else:
                        self.assertNotIn('understanding_context_exclusion',episode['metadata'])
                finally:manager.shutdown()

    def test_disabled_vision_rebuilt_builtin_memory_uses_no_visual_observations(self):
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as directory:
            database=Database(Path(directory)/'pipeline.db')
            project=database.create_project({'file_path':'/media/live.mkv'});pid=project['project_id']
            media={'duration_sec':10,'width':1920,'height':1080,'audio_tracks':0}
            database.set_media_info(pid,media)
            database.replace_observations(pid,'VISION',[
                {'kind':'FRAME_SIGNAL','start_sec':2,'end_sec':3,'payload':{'value':1}},
                {'kind':'SAMPLED_VISIBLE_STATE','start_sec':4,'end_sec':5,'payload':{'value':2}}])
            seen=[];captured=[]
            def understand(_command,_window,timeline,_memory,_output):
                seen.extend(timeline)
                return {'summary':'이번 대사 기반 요약','memory':{},'precision_ranges':[]}
            manager=PipelineManager(database,probe=lambda _:SimpleNamespace(to_dict=lambda:media),
                understand_window=understand,produce=lambda _command,data,*_args:captured.append(data) or {
                    'manifest':{'schema_version':1,'events':[],'candidates':[],'episodes':[]}})
            options={'vision_analysis':False,'coarse_window_sec':10,
                     'understanding_executable':['python','backend/local_ai.py','understand','--ollama-model','text'],
                     'producer_executable':['python','backend/local_ai.py','produce','--ollama-model','text']}
            try:
                with patch('backend.pipeline._local_producer_model_cache_identity',return_value={'model':'same'}), \
                     patch('backend.pipeline._local_analysis_model_cache_identity',return_value={'model':'same'}):
                    manager._run(pid,options,False,threading.Event())
                self.assertFalse(any(item['modality']=='VISION' for item in seen))
                self.assertEqual(captured[0]['understanding_windows'][0]['summary'],'이번 대사 기반 요약')
                self.assertEqual(len(database.analysis_input(pid)['observations']),2)
            finally:manager.shutdown()

    def test_excluded_memory_does_not_turn_empty_plan_into_no_content(self):
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as directory:
            database=Database(Path(directory)/'pipeline.db')
            project=database.create_project({'file_path':'/media/live.mkv'});pid=project['project_id']
            media={'duration_sec':10,'width':1920,'height':1080,'audio_tracks':0}
            database.set_media_info(pid,media)
            database.replace_understanding_windows(pid,[{'start_sec':0,'end_sec':10,
                'summary':'출처 확인 불가','memory':{}}])
            manager=PipelineManager(database,probe=lambda _:SimpleNamespace(to_dict=lambda:media),
                produce=lambda *_args:{'manifest':{'schema_version':1,'events':[],'candidates':[],'episodes':[]}})
            options={'vision_analysis':False,'producer_executable':['python','backend/local_ai.py','produce',
                                                                      '--ollama-model','text']}
            try:
                with patch('backend.pipeline._local_producer_model_cache_identity',return_value={'model':'same'}):
                    manager._run(pid,options,False,threading.Event())
                    self.assertEqual(database.get_project(pid)['status'],'EVALUATING')
                    manager._run(pid,options,True,threading.Event())
                    self.assertEqual(database.get_project(pid)['status'],'EVALUATING')
                self.assertEqual(len(database.analysis_input(pid)['understanding_windows']),1)
            finally:manager.shutdown()

    def test_producer_resume_uses_current_audio_subset_not_only_saved_rows(self):
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as directory:
            database=Database(Path(directory)/'pipeline.db')
            project=database.create_project({'file_path':'/media/live.mkv'})
            media={'duration_sec':10,'width':1920,'height':1080,'audio_tracks':0}
            database.set_media_info(project['project_id'],media)
            rows=[{'modality':'AUDIO','kind':'SIGNAL_WINDOW','start_sec':0,'end_sec':1,
                   'track_index':0,'payload':{'rms_dbfs':-10}},
                  {'modality':'AUDIO','kind':'PRECISION_SIGNAL','start_sec':2,'end_sec':3,
                   'track_index':0,'payload':{'rms_dbfs':-4}}]
            database.replace_observations(project['project_id'],'AUDIO',rows)
            captured=[]
            manager=PipelineManager(database,probe=lambda _:SimpleNamespace(to_dict=lambda:media),
                produce=lambda _command,data,*_args:captured.append(data) or {
                    'manifest':{'schema_version':1,'events':[],'candidates':[],'episodes':[]}})
            options={'audio_analysis':False,'producer_executable':['python','backend/local_ai.py']}
            try:
                # Keep stored rows, model and other input unchanged. Simulate a
                # run whose eligible audio provenance changes between resumes.
                with patch('backend.pipeline._local_producer_model_cache_identity',return_value={'model':'same'}), \
                     patch('backend.pipeline._current_audio_discovery_observations',side_effect=[[rows[0]],[rows[1]],[rows[1]]]):
                    manager._run(project['project_id'],options,False,threading.Event())
                    manager._run(project['project_id'],options,True,threading.Event())
                    manager._run(project['project_id'],options,True,threading.Event())
                self.assertEqual(len(captured),2)
                self.assertEqual(captured[0]['audio_discovery_observations'],[rows[0]])
                self.assertEqual(captured[1]['audio_discovery_observations'],[rows[1]])
            finally:manager.shutdown()

    def test_longform_compose_retains_saved_audio_without_claiming_it_is_current(self):
        with tempfile.TemporaryDirectory() as directory:
            database=Database(Path(directory)/'pipeline.db')
            project=database.create_project({'file_path':'/media/live.mkv'})
            media={'duration_sec':10,'width':1920,'height':1080,'audio_tracks':0}
            database.set_media_info(project['project_id'],media)
            database.replace_observations(project['project_id'],'AUDIO',[
                {'kind':'SIGNAL_WINDOW','start_sec':0,'end_sec':1,'track_index':0,'payload':{'rms_dbfs':-10}}])
            inputs=[]
            manager=PipelineManager(database,render_episode=lambda *_args,**_kwargs:None,
                produce=lambda _command,data,*_args:inputs.append(data) or {
                'manifest':{'schema_version':1,'events':[],'candidates':[],'episodes':[]}})
            try:
                manager._run(project['project_id'],{'render_only':True,'compose_longform':True,
                    'producer_executable':['python','backend/local_ai.py']},False,threading.Event())
                self.assertEqual(len(inputs),1)
                self.assertEqual(inputs[0]['audio_discovery_observations'],[])
                self.assertEqual(len(inputs[0]['observations']),1)
            finally:manager.shutdown()

    def test_longform_compose_keeps_existing_episode_when_evidence_ids_repeat(self):
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as directory:
            database=Database(Path(directory)/'pipeline.db')
            project=database.create_project({'file_path':'/media/live.mkv'})
            pid=project['project_id']
            media={'duration_sec':7200,'width':1920,'height':1080,'audio_tracks':0}
            database.set_media_info(pid,media)
            manifest=json.loads((Path(__file__).parent/'fixtures'/'analysis-manifest.json').read_text(encoding='utf-8'))
            database.import_analysis(pid,manifest)
            database.set_render_status('episode-operation','COMPLETE','/output/old.mp4')
            composed=json.loads(json.dumps(manifest));composed['episodes'][0]['episode_id']='episode-new'
            manager=PipelineManager(database,render_episode=lambda *_args,**_kwargs:None,
                produce=lambda *_args:{'manifest':composed})
            try:
                with patch.object(manager,'_render_project',return_value={}) as render:
                    manager._run(pid,{'render_only':True,'compose_longform':True,
                        'producer_executable':['python','backend/local_ai.py']},False,threading.Event())
                render.assert_called_once()
                self.assertEqual(database.get_episode('episode-operation')['output_mp4_path'],'/output/old.mp4')
                self.assertNotEqual(database.get_episode('episode-new')['candidate_ids'][0],'candidate-operation')
            finally:manager.shutdown()

    def test_content_discovery_persists_event_graph_without_forcing_episodes(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Database(Path(directory) / "pipeline.db")
            project = database.create_project({"file_path": "/media/live.mkv"})
            manager = PipelineManager(
                database,
                probe=lambda _path: SimpleNamespace(to_dict=lambda: {
                    "duration_sec": 10, "width": 1920, "height": 1080, "audio_tracks": 0,
                }),
                discover=lambda *_args: {"manifest": {
                    "events": [{"event_id": "event-1", "summary": "event",
                                "mentions": [{"start_sec": 1, "end_sec": 2, "role": "origin"}]}],
                    "candidates": [{"candidate_id": "candidate-1", "summary": "candidate",
                                    "event_ids": ["event-1"], "independence_score": .8,
                    "decision": "MAKE", "decision_reason": "complete"}], "episodes": [],
                }},
                retrieve=lambda *_args: {"scenes": [{
                    "candidate_id": "candidate-1", "query": "origin", "start_sec": 1, "end_sec": 2,
                    "score": .9, "scene_role": "origin", "reasons": ["event_mention"],
                }]},
            )
            manager._run(project["project_id"], {
                "discovery_executable": ["model"], "retrieval_executable": ["retriever"],
            }, True, threading.Event())
            analysis = database.analysis_input(project["project_id"])
            self.assertEqual(analysis["events"][0]["mentions"][0]["role"], "origin")
            self.assertEqual(analysis["candidates"][0]["event_ids"], ["event-1"])
            self.assertEqual(analysis["retrieved_scenes"][0]["reasons"], ["event_mention"])
            self.assertEqual(database.get_project(project["project_id"])["status"], "PLANNING")
            manager.shutdown()

    def test_scene_search_resume_uses_current_candidate_review_without_self_invalidating(self):
        with tempfile.TemporaryDirectory() as directory:
            database=Database(Path(directory)/'pipeline.db')
            project=database.create_project({'file_path':'/media/live.mkv'})
            manifest={'events':[{'event_id':'event-1','summary':'사건',
                                 'mentions':[{'start_sec':1,'end_sec':2,'role':'처음'}]}],
                      'candidates':[{'candidate_id':'candidate-1','summary':'후보','event_ids':['event-1'],
                                     'independence_score':.5,'decision':'MAKE','decision_reason':'맥락'}],
                      'episodes':[]}
            searches=[]
            def retrieve(_executable,analysis,_output,_duration):
                candidate=analysis['candidates'][0]
                searches.append((candidate['decision'],candidate['user_feedback'],analysis['retrieved_scenes']))
                return {'scenes':[{'candidate_id':'candidate-1','query':'상황','start_sec':1,'end_sec':2,
                                   'score':.5,'scene_role':'맥락','reasons':['원본']}]}
            manager=PipelineManager(database,probe=lambda _:SimpleNamespace(to_dict=lambda:{
                'duration_sec':10,'width':1920,'height':1080,'audio_tracks':0}),
                discover=lambda *_args:{'manifest':manifest},retrieve=retrieve)
            options={'discovery_executable':['discover'],'retrieval_executable':['retrieve']}
            try:
                manager._run(project['project_id'],options,True,threading.Event())
                manager._run(project['project_id'],options,True,threading.Event())
                self.assertEqual(searches,[('MAKE','',[])])
                database.review_candidate('candidate-1','HOLD','사람 검토')
                manager._run(project['project_id'],options,True,threading.Event())
                self.assertEqual(searches,[('MAKE','',[]),('HOLD','사람 검토',[])])
                database.review_candidate('candidate-1','HOLD','앞선 원인도 확인')
                manager._run(project['project_id'],options,True,threading.Event())
                self.assertEqual(searches[-1],('HOLD','앞선 원인도 확인',[]))
                self.assertEqual(len(searches),3)
                self.assertEqual(database.list_candidates(project['project_id'])[0]['user_feedback'],'앞선 원인도 확인')
            finally:manager.shutdown()

    def test_scene_search_does_not_overwrite_results_after_concurrent_review(self):
        with tempfile.TemporaryDirectory() as directory:
            database=Database(Path(directory)/'pipeline.db')
            project=database.create_project({'file_path':'/media/live.mkv'});pid=project['project_id']
            manifest={'events':[{'event_id':'event-1','summary':'사건',
                                 'mentions':[{'start_sec':1,'end_sec':2,'role':'처음'}]}],
                      'candidates':[{'candidate_id':'candidate-1','summary':'후보','event_ids':['event-1'],
                                     'independence_score':.5,'decision':'MAKE','decision_reason':'맥락'}],
                      'episodes':[]}
            edit=[False]
            def retrieve(_executable,_analysis,_output,_duration):
                if edit[0]:database.review_candidate('candidate-1','REJECT','검색 도중 수정')
                return {'scenes':[{'candidate_id':'candidate-1','query':'새 검색' if edit[0] else '이전 검색',
                                   'start_sec':1,'end_sec':2,'score':.5,'scene_role':'맥락','reasons':['원본']}]}
            manager=PipelineManager(database,probe=lambda _:SimpleNamespace(to_dict=lambda:{
                'duration_sec':10,'width':1920,'height':1080,'audio_tracks':0}),
                discover=lambda *_args:{'manifest':manifest},retrieve=retrieve)
            options={'discovery_executable':['discover'],'retrieval_executable':['retrieve']}
            try:
                manager._run(pid,options,True,threading.Event())
                database.review_candidate('candidate-1','HOLD','재검색 요청')
                edit[0]=True
                manager._run(pid,options,True,threading.Event())
                self.assertEqual(database.analysis_input(pid)['retrieved_scenes'][0]['query'],'이전 검색')
                self.assertEqual(database.list_candidates(pid)[0]['decision'],'REJECT')
                self.assertEqual(database.list_candidates(pid)[0]['user_feedback'],'검색 도중 수정')
                self.assertIn('후보 검토가 변경',database.get_project(pid)['error_message'])
            finally:manager.shutdown()

    def test_dynamic_planning_versions_non_linear_episode(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Database(Path(directory) / "pipeline.db")
            project = database.create_project({"file_path": "/media/live.mkv"})
            artifact_root = Path(directory) / "artifacts"
            subtitle = artifact_root / "subtitles" / "episode-1.ass"
            database.replace_transcript(project["project_id"], [{
                "track_index": 0, "start_sec": 50, "end_sec": 52,
                "speaker_tag": "HOST", "text": "결과 장면", "confidence": .95, "words": [],
            }])
            discovery = {"events": [{"event_id": "event-1", "summary": "event", "mentions": []}],
                         "candidates": [{"candidate_id": "candidate-1", "summary": "candidate",
                                         "event_ids": ["event-1"], "independence_score": .8,
                                         "decision": "MAKE", "decision_reason": "complete"}], "episodes": []}

            def render_episode(plan, loudness_target):
                self.assertEqual(plan.subtitle_path, str(subtitle))
                self.assertIn("결과 장면", subtitle.read_text(encoding="utf-8-sig"))
                self.assertEqual(plan.audio_mix[1]["role"], "GAME")
                self.assertEqual(plan.ducking["foreground_track_index"], 0)
                output = Path(plan.output_path)
                output.parent.mkdir(parents=True, exist_ok=True)
                output.write_bytes(b"rendered")
                return {"output_path": str(output), "target": loudness_target.integrated_lufs}

            def generate_packages(_executable, analysis, _output):
                self.assertEqual(analysis["episodes"][0]["render_status"], "COMPLETE")
                return {"packages": [{
                    "episode_id": "episode-1", "metadata": {
                        "title_options": ["제목 A", "제목 B", "제목 C"],
                        "description": "설명", "tags": ["게임"], "chapters": [],
                    }, "thumbnail_timestamps": [1],
                }]}

            def package_episode(metadata, _video, _timestamps, output):
                output.mkdir(parents=True, exist_ok=True)
                json_path, text_path = output / "metadata.json", output / "metadata.txt"
                thumbnail = output / "thumbnail-01.jpg"
                json_path.write_text(json.dumps(metadata))
                text_path.write_text("metadata")
                thumbnail.write_bytes(b"image")
                return {"json_path": str(json_path), "text_path": str(text_path),
                        "thumbnails": [str(thumbnail)], "metadata": metadata}

            manager = PipelineManager(
                database,
                probe=lambda _path: SimpleNamespace(to_dict=lambda: {
                    "duration_sec": 100, "width": 1920, "height": 1080, "audio_tracks": 2,
                }),
                discover=lambda *_args: {"manifest": discovery},
                plan=lambda *_args: {"episodes": [{
                    "episode_id": "episode-1", "candidate_ids": ["candidate-1"], "target_type": "LONG",
                    "timeline": [{"source_start_sec": 50, "source_end_sec": 55, "scene_role": "result",
                                  "pacing_mode": "KEEP"},
                                 {"source_start_sec": 10, "source_end_sec": 20, "scene_role": "context",
                                  "pacing_mode": "TRIM"}],
                }], "manifest": {**discovery, "episodes": [{
                    "episode_id": "episode-1", "candidate_ids": ["candidate-1"], "target_type": "LONG",
                    "timeline": [{"source_start_sec": 50, "source_end_sec": 55, "scene_role": "result",
                                  "pacing_mode": "KEEP"},
                                 {"source_start_sec": 10, "source_end_sec": 20, "scene_role": "context",
                                  "pacing_mode": "TRIM"}],
                }]}},
                pace=lambda *_args: {"decisions": [
                    {"episode_id": "episode-1", "sequence_order": 1, "pacing_mode": "KEEP",
                     "reason": "preserve result reaction"},
                    {"episode_id": "episode-1", "sequence_order": 2, "pacing_mode": "CUT",
                     "reason": "remove repeated context"},
                ]},
                render_episode=render_episode,
                generate_packages=generate_packages,
                package_episode=package_episode,
            )
            manager._run(project["project_id"], {
                "discovery_executable": ["discovery"], "planner_executable": ["planner"],
                "pacing_executable": ["pacing"], "render": True,
                "output_directory": str(artifact_root),
                "render_output_directory": str(Path(directory) / "renders"),
                "subtitle_style": {
                    "font_name": "Open Sans", "font_size": 52,
                    "primary_color": "&H00FFFFFF", "outline_color": "&H00000000", "margin_v": 80,
                },
                "render_audio_mix": [{"track_index": 0, "volume": 1, "role": "MIC"},
                                     {"track_index": 1, "volume": 0.4, "role": "GAME"}],
                "render_ducking": {"foreground_track_index": 0, "threshold": 0.08, "ratio": 6,
                                   "attack_ms": 20, "release_ms": 350},
                "packaging_executable": ["packager"],
                "package_output_directory": str(Path(directory) / "packages"),
            }, True, threading.Event())
            self.assertEqual([item["source_start_sec"] for item in database.get_timeline("episode-1")], [50, 10])
            self.assertEqual([item["pacing_mode"] for item in database.get_timeline("episode-1")], ["KEEP", "CUT"])
            self.assertEqual(database.get_timeline("episode-1")[1]["pacing_reason"], "remove repeated context")
            versions = database.analysis_input(project["project_id"])["planning_versions"]
            self.assertEqual(versions[0]["version_number"], 1)
            self.assertEqual(database.get_episode("episode-1")["render_status"], "COMPLETE")
            self.assertEqual(
                next(step for step in database.pipeline_steps(project["project_id"])
                     if step["step"] == "SUBTITLES_episode-1")["output"]["cue_count"],
                1,
            )
            self.assertEqual(database.get_episode("episode-1")["metadata"]["title_options"][0], "제목 A")
            self.assertTrue(Path(database.get_episode("episode-1")["thumbnail_path"]).is_file())
            self.assertEqual(database.get_project(project["project_id"])["status"], "REVIEW_PENDING")
            manager.shutdown()

    def test_chunked_analysis_resumes_from_the_failed_chunk(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Database(Path(directory) / "pipeline.db")
            project = database.create_project({"file_path": "/media/live.mkv"})
            calls, fail_once = [], {4.0}

            def analyze_audio(_paths, _duration, *, window_sec, ranges):
                start = ranges[0]["start_sec"]
                calls.append(start)
                if start in fail_once:
                    fail_once.remove(start)
                    raise RuntimeError("temporary chunk failure")
                return {"observations": [{
                    "kind": "SIGNAL_WINDOW", "track_index": 0, "start_sec": start,
                    "end_sec": ranges[0]["end_sec"], "confidence": None,
                    "payload": {"rms_dbfs": -10, "window_sec": window_sec},
                }]}

            manager = PipelineManager(
                database,
                probe=lambda _path: SimpleNamespace(to_dict=lambda: {
                    "duration_sec": 10, "width": 1920, "height": 1080, "audio_tracks": 1,
                }),
                analyze_audio=analyze_audio,
            )
            manager._default_audio = True
            options = {"audio_analysis": True, "audio_paths": ["track.wav"], "analysis_chunk_sec": 4}
            manager._run(project["project_id"], options, True, threading.Event())
            self.assertEqual(database.get_project(project["project_id"])["status"], "FAILED")
            manager._run(project["project_id"], options, True, threading.Event())
            self.assertEqual(calls, [0.0, 4.0, 4.0, 8.0])
            observations = database.analysis_input(project["project_id"])["observations"]
            self.assertEqual([(item["start_sec"], item["end_sec"]) for item in observations],
                             [(0, 4), (4, 8), (8, 10)])
            manager.shutdown()

    def test_pipeline_can_run_external_producer_contract(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Database(Path(directory) / "pipeline.db")
            project = database.create_project({"file_path": "/media/live.mkv"})
            manifest = json.loads(
                (Path(__file__).parent / "fixtures" / "analysis-manifest.json").read_text(encoding="utf-8")
            )
            observed = {}

            def produce(_command, analysis_input, _output, _duration):
                observed.update(analysis_input)
                return {"manifest": manifest, "command": ["producer"]}

            manager = PipelineManager(
                database,
                probe=lambda _path: SimpleNamespace(to_dict=lambda: {
                    "duration_sec": 5000, "width": 1920, "height": 1080, "audio_tracks": 0,
                }),
                produce=produce,
            )
            manager._run(project["project_id"], {"producer_executable": ["producer"]}, True, threading.Event())
            self.assertEqual(observed["project"]["project_id"], project["project_id"])
            self.assertEqual(database.get_project(project["project_id"])["status"], "PLANNING")
            self.assertEqual(database.pipeline_steps(project["project_id"])[-1]["step"], "AI_PRODUCER")
            manager.shutdown()

    def test_reanalysis_preserves_existing_user_review_and_adds_new_result(self):
        with tempfile.TemporaryDirectory() as directory:
            database=Database(Path(directory)/'pipeline.db')
            project=database.create_project({'file_path':'/media/live.mkv'});pid=project['project_id']
            manifest=json.loads((Path(__file__).parent/'fixtures'/'analysis-manifest.json').read_text(encoding='utf-8'))
            def produce(command,*_args):
                result=json.loads(json.dumps(manifest))
                if 'new-result' in command:result['episodes'][0]['metadata']['title']='새 기획'
                return {'manifest':result,'command':command}
            manager=PipelineManager(database,produce=produce,
                probe=lambda _:SimpleNamespace(to_dict=lambda:{'duration_sec':5000,'width':1920,
                    'height':1080,'audio_tracks':0}))
            try:
                manager._run(pid,{'producer_executable':['producer']},True,threading.Event())
                database.review_candidate('candidate-operation','REJECT','사용자 판단')
                database.set_render_status('episode-operation','COMPLETE','/output/old.mp4')
                manager._run(pid,{'producer_executable':['producer']},True,threading.Event())
                self.assertEqual(len(database.list_episodes(pid)),1)
                self.assertEqual(database.get_episode('episode-operation')['output_mp4_path'],'/output/old.mp4')
                manager._run(pid,{'producer_executable':['producer','new-result']},True,threading.Event())
                episodes=database.list_episodes(pid)
                self.assertEqual(len(episodes),2)
                self.assertEqual(database.get_episode('episode-operation')['output_mp4_path'],'/output/old.mp4')
                self.assertEqual(next(c for c in database.list_candidates(pid)
                    if c['candidate_id']=='candidate-operation')['decision'],'REJECT')
                new=next(item for item in episodes if item['episode_id']!='episode-operation')
                self.assertEqual(new['metadata']['title'],'새 기획')
            finally:manager.shutdown()

    def test_new_producer_render_targets_only_new_episode(self):
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as directory:
            db=Database(Path(directory)/'pipeline.db');project=db.create_project({'file_path':'/media/live.mkv'})
            manifest=json.loads((Path(__file__).parent/'fixtures'/'analysis-manifest.json').read_text(encoding='utf-8'))
            def produce(command,*_args):
                result=json.loads(json.dumps(manifest))
                if 'new' in command:result['episodes'][0]['metadata']['title']='추가 기획'
                return {'manifest':result,'command':command}
            manager=PipelineManager(db,produce=produce,render_episode=lambda *_args:None,
                probe=lambda _:SimpleNamespace(to_dict=lambda:{'duration_sec':5000,'width':1920,
                    'height':1080,'audio_tracks':0}))
            try:
                manager._run(project['project_id'],{'producer_executable':['producer']},True,threading.Event())
                db.set_render_status('episode-operation','COMPLETE','/output/old.mp4')
                with patch.object(manager,'_render_project',return_value={'saved':1}) as render:
                    manager._run(project['project_id'],{'producer_executable':['producer','new'],'render':True},True,threading.Event())
                self.assertEqual(render.call_count,1)
                selected=render.call_args.args[3]['render_episode_ids']
                self.assertEqual(len(selected),1)
                self.assertNotEqual(selected[0],'episode-operation')
                self.assertEqual(db.get_episode('episode-operation')['output_mp4_path'],'/output/old.mp4')
            finally:manager.shutdown()

    def test_separate_analysis_paths_preserve_existing_video_and_review_on_resume(self):
        for kind in ('discovery','planner','manifest'):
            with self.subTest(kind=kind),tempfile.TemporaryDirectory() as directory:
                root=Path(directory);db=Database(root/'pipeline.db')
                project=db.create_project({'file_path':'/media/live.mkv'});pid=project['project_id']
                old=json.loads((Path(__file__).parent/'fixtures'/'analysis-manifest.json').read_text(encoding='utf-8'))
                db.import_analysis(pid,old)
                db.set_render_status('episode-operation','COMPLETE','/output/old.mp4')
                db.review_episode('episode-operation',True)
                db.review_candidate('candidate-operation','REJECT','사용자 판단')
                new=json.loads(json.dumps(old));new['episodes'][0]['episode_id']='episode-new'
                new['episodes'][0]['metadata']['title']='추가 기획'
                manifest_path=root/'new.json';manifest_path.write_text(json.dumps(new),encoding='utf-8')
                manager=PipelineManager(db,
                    discover=lambda *_args:{'manifest':new},
                    plan=lambda _command,data,*_args:{'manifest':{**new,'events':data['events'],
                        'candidates':data['candidates']},'episodes':new['episodes']},
                    probe=lambda _:SimpleNamespace(to_dict=lambda:{'duration_sec':5000,'width':1920,
                        'height':1080,'audio_tracks':0}))
                options={'discovery_executable':['discovery']} if kind=='discovery' else (
                    {'planner_executable':['planner']} if kind=='planner' else {'manifest_path':str(manifest_path)})
                try:
                    manager._run(pid,options,True,threading.Event())
                    manager._run(pid,options,True,threading.Event())
                    self.assertEqual(len(db.list_episodes(pid)),2)
                    self.assertEqual(db.get_episode('episode-operation')['output_mp4_path'],'/output/old.mp4')
                    self.assertEqual(db.get_episode('episode-operation')['review_status'],'APPROVED')
                    self.assertEqual(next(item for item in db.list_candidates(pid)
                        if item['candidate_id']=='candidate-operation')['decision'],'REJECT')
                finally:manager.shutdown()

    def test_pacing_only_changes_new_episode_and_never_reapplies_to_old_edit(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);db=Database(root/'pipeline.db');project=db.create_project({'file_path':'/media/live.mkv'})
            pid=project['project_id'];old=json.loads((Path(__file__).parent/'fixtures'/'analysis-manifest.json').read_text(encoding='utf-8'))
            db.import_analysis(pid,old)
            db.set_render_status('episode-operation','COMPLETE','/output/old.mp4')
            db.review_episode('episode-operation',True)
            old_timeline=db.get_timeline('episode-operation')
            new=json.loads(json.dumps(old));new['episodes'][0]['episode_id']='episode-new'
            seen=[]
            def pace(_command,analysis,_output):
                seen.append([item['episode_id'] for item in analysis['episodes']])
                return {'decisions':[{'episode_id':'episode-new','sequence_order':1,'pacing_mode':'CUT','reason':'검토'}]}
            manager=PipelineManager(db,discover=lambda *_args:{'manifest':new},pace=pace,
                probe=lambda _:SimpleNamespace(to_dict=lambda:{'duration_sec':5000,'width':1920,
                    'height':1080,'audio_tracks':0}))
            options={'discovery_executable':['discovery'],'pacing_executable':['pacing']}
            try:
                manager._run(pid,options,True,threading.Event())
                self.assertEqual(seen,[['episode-new']])
                self.assertEqual(db.get_timeline('episode-operation'),old_timeline)
                self.assertEqual(db.get_timeline('episode-new')[0]['pacing_mode'],'CUT')
                manager._run(pid,options,True,threading.Event())
                self.assertEqual(seen,[['episode-new']])
                self.assertEqual(db.get_timeline('episode-operation'),old_timeline)
                self.assertEqual(db.get_episode('episode-operation')['review_status'],'APPROVED')
            finally:manager.shutdown()

    def test_interrupted_pacing_is_not_reapplied_to_possibly_edited_episode(self):
        for user_edited in (False,True):
            with self.subTest(user_edited=user_edited),tempfile.TemporaryDirectory() as directory:
                db=Database(Path(directory)/'pipeline.db');project=db.create_project({'file_path':'/media/live.mkv'})
                manifest=json.loads((Path(__file__).parent/'fixtures'/'analysis-manifest.json').read_text(encoding='utf-8'))
                calls=[]
                def pace(*_args):
                    calls.append(True)
                    raise RuntimeError('페이싱 중단')
                manager=PipelineManager(db,produce=lambda *_args:{'manifest':manifest},pace=pace,
                    probe=lambda _:SimpleNamespace(to_dict=lambda:{'duration_sec':5000,'width':1920,
                        'height':1080,'audio_tracks':0}))
                options={'producer_executable':['producer'],'pacing_executable':['pacing']}
                try:
                    manager._run(project['project_id'],options,True,threading.Event())
                    self.assertEqual(db.get_project(project['project_id'])['status'],'FAILED')
                    if user_edited:
                        db.apply_pacing_decisions(project['project_id'],[{'episode_id':'episode-operation',
                            'sequence_order':1,'pacing_mode':'TRIM','reason':'사용자가 수정'}])
                    retained=db.get_timeline('episode-operation')
                    manager._run(project['project_id'],options,True,threading.Event())
                    self.assertEqual(calls,[True] if user_edited else [True,True])
                    self.assertEqual(db.get_timeline('episode-operation'),retained)
                    self.assertEqual(db.get_project(project['project_id'])['status'],'EVALUATING' if user_edited else 'FAILED')
                    if user_edited:
                        self.assertTrue(any('기존 영상의 페이싱을 변경하지 않았습니다' in item['message']
                                            for item in db.logs(project['project_id'])))
                finally:manager.shutdown()

    def test_pacing_result_cannot_modify_existing_episode_outside_request(self):
        with tempfile.TemporaryDirectory() as directory:
            db=Database(Path(directory)/'pipeline.db');project=db.create_project({'file_path':'/media/live.mkv'})
            pid=project['project_id'];manifest=json.loads((Path(__file__).parent/'fixtures'/'analysis-manifest.json').read_text(encoding='utf-8'))
            db.import_analysis(pid,manifest);old=db.get_timeline('episode-operation')
            new=json.loads(json.dumps(manifest));new['episodes'][0]['episode_id']='episode-new'
            manager=PipelineManager(db,discover=lambda *_args:{'manifest':new},
                pace=lambda *_args:{'decisions':[{'episode_id':'episode-operation','sequence_order':1,
                                                   'pacing_mode':'CUT','reason':'잘못된 대상'}]},
                probe=lambda _:SimpleNamespace(to_dict=lambda:{'duration_sec':5000,'width':1920,
                    'height':1080,'audio_tracks':0}))
            try:
                manager._run(pid,{'discovery_executable':['discovery'],'pacing_executable':['pacing']},True,threading.Event())
                self.assertEqual(db.get_project(pid)['status'],'FAILED')
                self.assertEqual(db.get_timeline('episode-operation'),old)
            finally:manager.shutdown()

    def test_user_edit_during_pacing_is_not_overwritten(self):
        with tempfile.TemporaryDirectory() as directory:
            db=Database(Path(directory)/'pipeline.db');project=db.create_project({'file_path':'/media/live.mkv'})
            pid=project['project_id'];manifest=json.loads((Path(__file__).parent/'fixtures'/'analysis-manifest.json').read_text(encoding='utf-8'))
            def pace(*_args):
                db.apply_pacing_decisions(pid,[{'episode_id':'episode-operation','sequence_order':1,
                    'pacing_mode':'TRIM','reason':'사용자가 수정'}])
                return {'decisions':[{'episode_id':'episode-operation','sequence_order':1,
                    'pacing_mode':'CUT','reason':'기존 분석 결과'}]}
            manager=PipelineManager(db,produce=lambda *_args:{'manifest':manifest},pace=pace,
                probe=lambda _:SimpleNamespace(to_dict=lambda:{'duration_sec':5000,'width':1920,
                    'height':1080,'audio_tracks':0}))
            try:
                manager._run(pid,{'producer_executable':['producer'],'pacing_executable':['pacing']},True,threading.Event())
                self.assertEqual(db.get_project(pid)['status'],'FAILED')
                self.assertEqual(db.get_timeline('episode-operation')[0]['pacing_mode'],'TRIM')
                self.assertEqual(db.get_timeline('episode-operation')[0]['pacing_reason'],'사용자가 수정')
                self.assertTrue(any('편집이 변경되어' in item['message'] for item in db.logs(pid)))
            finally:manager.shutdown()

    def test_changed_transcript_during_pacing_blocks_stale_decisions(self):
        with tempfile.TemporaryDirectory() as directory:
            db=Database(Path(directory)/'pipeline.db');project=db.create_project({'file_path':'/media/live.mkv'})
            pid=project['project_id'];manifest=json.loads((Path(__file__).parent/'fixtures'/'analysis-manifest.json').read_text(encoding='utf-8'))
            def pace(*_args):
                db.replace_transcript(pid,[{'track_index':0,'start_sec':1,'end_sec':2,
                    'speaker_tag':'UNKNOWN','text':'수정한 대사','confidence':None,'words':[]}])
                return {'decisions':[{'episode_id':'episode-operation','sequence_order':1,
                    'pacing_mode':'CUT','reason':'이전 대사로 분석'}]}
            manager=PipelineManager(db,produce=lambda *_args:{'manifest':manifest},pace=pace,
                probe=lambda _:SimpleNamespace(to_dict=lambda:{'duration_sec':5000,'width':1920,
                    'height':1080,'audio_tracks':0}))
            try:
                manager._run(pid,{'producer_executable':['producer'],'pacing_executable':['pacing']},True,threading.Event())
                self.assertEqual(db.get_project(pid)['status'],'FAILED')
                self.assertEqual(db.analysis_input(pid)['transcript'][0]['text'],'수정한 대사')
                self.assertNotEqual(db.get_timeline('episode-operation')[0]['pacing_mode'],'CUT')
                self.assertTrue(any('판단 근거가 변경' in item['message'] for item in db.logs(pid)))
            finally:manager.shutdown()

    def test_failed_pacing_retries_unchanged_episode_and_preserves_no_user_edits(self):
        with tempfile.TemporaryDirectory() as directory:
            db=Database(Path(directory)/'pipeline.db');project=db.create_project({'file_path':'/media/live.mkv'})
            pid=project['project_id'];manifest=json.loads((Path(__file__).parent/'fixtures'/'analysis-manifest.json').read_text(encoding='utf-8'))
            calls=[]
            def pace(*_args):
                calls.append(True)
                if len(calls)==1:raise RuntimeError('일시 오류')
                return {'decisions':[{'episode_id':'episode-operation','sequence_order':1,
                                      'pacing_mode':'CUT','reason':'재시도 결과'}]}
            manager=PipelineManager(db,produce=lambda *_args:{'manifest':manifest},pace=pace,
                probe=lambda _:SimpleNamespace(to_dict=lambda:{'duration_sec':5000,'width':1920,
                    'height':1080,'audio_tracks':0}))
            options={'producer_executable':['producer'],'pacing_executable':['pacing']}
            try:
                manager._run(pid,options,True,threading.Event())
                self.assertEqual(db.get_project(pid)['status'],'FAILED')
                manager._run(pid,options,True,threading.Event())
                self.assertEqual(len(calls),2)
                self.assertEqual(db.get_timeline('episode-operation')[0]['pacing_mode'],'CUT')
                self.assertNotEqual(db.get_project(pid)['status'],'FAILED')
            finally:manager.shutdown()

    def test_completed_pacing_resumes_render_without_overwriting_later_user_edit(self):
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as directory:
            db=Database(Path(directory)/'pipeline.db');project=db.create_project({'file_path':'/media/live.mkv'})
            pid=project['project_id'];manifest=json.loads((Path(__file__).parent/'fixtures'/'analysis-manifest.json').read_text(encoding='utf-8'))
            calls=[]
            def pace(*_args):
                calls.append(True)
                return {'decisions':[{'episode_id':'episode-operation','sequence_order':1,
                                      'pacing_mode':'CUT','reason':'페이싱 결과'}]}
            manager=PipelineManager(db,produce=lambda *_args:{'manifest':manifest},pace=pace,
                render_episode=lambda *_args:None,probe=lambda _:SimpleNamespace(to_dict=lambda:{
                    'duration_sec':5000,'width':1920,'height':1080,'audio_tracks':0}))
            options={'producer_executable':['producer'],'pacing_executable':['pacing'],'render':True}
            try:
                with patch.object(manager,'_render_project',side_effect=RuntimeError('저장 중단')):
                    manager._run(pid,options,True,threading.Event())
                self.assertEqual(db.get_project(pid)['status'],'FAILED')
                self.assertEqual(db.get_timeline('episode-operation')[0]['pacing_mode'],'CUT')
                db.apply_pacing_decisions(pid,[{'episode_id':'episode-operation','sequence_order':1,
                                               'pacing_mode':'TRIM','reason':'사용자가 수정'}])
                with patch.object(manager,'_render_project',return_value={'saved':1}) as render:
                    manager._run(pid,options,True,threading.Event())
                self.assertEqual(calls,[True]);render.assert_called_once()
                self.assertEqual(db.get_timeline('episode-operation')[0]['pacing_mode'],'TRIM')
                self.assertEqual(db.get_timeline('episode-operation')[0]['pacing_reason'],'사용자가 수정')
                self.assertEqual(db.get_project(pid)['status'],'REVIEW_PENDING')
            finally:manager.shutdown()

    def test_generated_pacing_is_applied_after_resume_when_input_is_unchanged(self):
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as directory:
            db=Database(Path(directory)/'pipeline.db');project=db.create_project({'file_path':'/media/live.mkv'})
            pid=project['project_id'];manifest=json.loads((Path(__file__).parent/'fixtures'/'analysis-manifest.json').read_text(encoding='utf-8'))
            calls=[]
            def pace(*_args):
                calls.append(True)
                return {'decisions':[{'episode_id':'episode-operation','sequence_order':1,
                                      'pacing_mode':'CUT','reason':'페이싱 결과'}]}
            manager=PipelineManager(db,produce=lambda *_args:{'manifest':manifest},pace=pace,
                render_episode=lambda *_args:None,probe=lambda _:SimpleNamespace(to_dict=lambda:{
                    'duration_sec':5000,'width':1920,'height':1080,'audio_tracks':0}))
            options={'producer_executable':['producer'],'pacing_executable':['pacing'],'render':True}
            try:
                with patch.object(db,'apply_pacing_decisions',side_effect=RuntimeError('반영 중단')):
                    manager._run(pid,options,True,threading.Event())
                self.assertEqual(db.get_project(pid)['status'],'FAILED')
                original=db.get_timeline('episode-operation')
                with patch.object(manager,'_render_project',return_value={'saved':1}) as render:
                    manager._run(pid,options,True,threading.Event())
                render.assert_called_once();self.assertEqual(calls,[True])
                self.assertNotEqual(db.get_timeline('episode-operation'),original)
                self.assertEqual(db.get_timeline('episode-operation')[0]['pacing_mode'],'CUT')
                self.assertEqual(db.get_project(pid)['status'],'REVIEW_PENDING')
            finally:manager.shutdown()

    def test_changed_transcript_before_resume_does_not_reuse_old_pacing(self):
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as directory:
            db=Database(Path(directory)/'pipeline.db');project=db.create_project({'file_path':'/media/live.mkv'})
            pid=project['project_id'];manifest=json.loads((Path(__file__).parent/'fixtures'/'analysis-manifest.json').read_text(encoding='utf-8'))
            calls=[]
            def pace(*_args):
                calls.append(True)
                return {'decisions':[{'episode_id':'episode-operation','sequence_order':1,
                                      'pacing_mode':'CUT','reason':'이전 대사'}]}
            manager=PipelineManager(db,produce=lambda *_args:{'manifest':manifest},pace=pace,
                render_episode=lambda *_args:None,probe=lambda _:SimpleNamespace(to_dict=lambda:{
                    'duration_sec':5000,'width':1920,'height':1080,'audio_tracks':0}))
            options={'producer_executable':['producer'],'pacing_executable':['pacing'],'render':True}
            try:
                with patch.object(db,'apply_pacing_decisions',side_effect=RuntimeError('반영 중단')):
                    manager._run(pid,options,True,threading.Event())
                db.replace_transcript(pid,[{'track_index':0,'start_sec':1,'end_sec':2,'speaker_tag':'UNKNOWN',
                                            'text':'사용자가 수정한 대사','confidence':None,'words':[]}])
                with patch.object(manager,'_render_project') as render:
                    manager._run(pid,options,True,threading.Event())
                render.assert_not_called()
                self.assertEqual(len(calls),1)
                self.assertNotEqual(db.get_timeline('episode-operation')[0]['pacing_mode'],'CUT')
                self.assertEqual(db.get_project(pid)['status'],'EVALUATING')
            finally:manager.shutdown()

    def test_resume_pacing_survives_pipeline_status_and_artifact_rewrites(self):
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);source=root/'live.mkv';source.write_bytes(b'source')
            artifact=root/'frame.jpg';artifact.write_bytes(b'frame')
            db=Database(root/'pipeline.db');pid=db.create_project({'file_path':str(source)})['project_id']
            manifest=json.loads((Path(__file__).parent/'fixtures'/'analysis-manifest.json').read_text(encoding='utf-8'))
            calls={'preprocess':0,'pace':0}
            def preprocess(_plan):
                calls['preprocess']+=1
                return {'artifacts':[{'kind':'FRAMES','path':str(artifact),'command':['ffmpeg']}]}
            def pace(*_args):
                calls['pace']+=1
                return {'decisions':[{'episode_id':'episode-operation','sequence_order':1,
                                      'pacing_mode':'CUT','reason':'기획 결과'}]}
            manager=PipelineManager(db,preprocess=preprocess,produce=lambda *_args:{'manifest':manifest},pace=pace,
                render_episode=lambda *_args:None,probe=lambda _:SimpleNamespace(to_dict=lambda:{
                    'duration_sec':5000,'width':1920,'height':1080,'audio_tracks':0}))
            options={'preprocess':True,'frame_interval_sec':10,'producer_executable':['producer'],
                     'pacing_executable':['pacing'],'render':True,'output_directory':str(root/'artifacts')}
            try:
                with patch.object(db,'apply_pacing_decisions',side_effect=RuntimeError('적용 전 중단')):
                    manager._run(pid,options,True,threading.Event())
                with db.connect() as connection:
                    connection.execute("UPDATE scan_windows SET status='COMPLETE' WHERE project_id=?",(pid,))
                    connection.execute("UPDATE source_artifacts SET created_at='changed' WHERE project_id=?",(pid,))
                with patch.object(manager,'_render_project',return_value={'saved':1}) as render:
                    manager._run(pid,options,True,threading.Event())
                render.assert_called_once()
                self.assertEqual(calls,{'preprocess':1,'pace':1})
                self.assertEqual(db.get_timeline('episode-operation')[0]['pacing_mode'],'CUT')
            finally:manager.shutdown()

    def test_resume_of_cached_no_content_remains_a_normal_result(self):
        with tempfile.TemporaryDirectory() as directory:
            db=Database(Path(directory)/'pipeline.db');project=db.create_project({'file_path':'/media/live.mkv'})
            manager=PipelineManager(db,produce=lambda *_args:{'manifest':{'events':[],'candidates':[],'episodes':[]}},
                render_episode=lambda *_args:None,probe=lambda _:SimpleNamespace(to_dict=lambda:{
                    'duration_sec':10,'width':1920,'height':1080,'audio_tracks':0}))
            try:
                options={'producer_executable':['producer'],'render':True}
                manager._run(project['project_id'],options,True,threading.Event())
                self.assertEqual(db.get_project(project['project_id'])['status'],'NO_CONTENT')
                manager._run(project['project_id'],options,True,threading.Event())
                self.assertEqual(db.get_project(project['project_id'])['status'],'NO_CONTENT')
            finally:manager.shutdown()

    def test_resume_does_not_recreate_or_render_deleted_episode(self):
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as directory:
            db=Database(Path(directory)/'pipeline.db');project=db.create_project({'file_path':'/media/live.mkv'})
            manifest=json.loads((Path(__file__).parent/'fixtures'/'analysis-manifest.json').read_text(encoding='utf-8'))
            manager=PipelineManager(db,produce=lambda *_args:{'manifest':manifest},render_episode=lambda *_args:None,
                probe=lambda _:SimpleNamespace(to_dict=lambda:{'duration_sec':5000,'width':1920,
                    'height':1080,'audio_tracks':0}))
            try:
                options={'producer_executable':['producer'],'render':True}
                with patch.object(manager,'_render_project',return_value={'saved':1}):
                    manager._run(project['project_id'],options,True,threading.Event())
                with db.connect() as connection:
                    connection.execute('DELETE FROM episodes WHERE episode_id=?',('episode-operation',))
                with patch.object(manager,'_render_project') as render:
                    manager._run(project['project_id'],options,True,threading.Event())
                render.assert_not_called()
                self.assertEqual(db.list_episodes(project['project_id']),[])
                self.assertTrue(any('삭제된 영상은 다시 만들지 않습니다' in row['message']
                                    for row in db.logs(project['project_id'])))
            finally:manager.shutdown()

    def test_resume_renders_only_existing_episode_after_partial_deletion(self):
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as directory:
            db=Database(Path(directory)/'pipeline.db');project=db.create_project({'file_path':'/media/live.mkv'})
            manifest=json.loads((Path(__file__).parent/'fixtures'/'analysis-manifest.json').read_text(encoding='utf-8'))
            second=json.loads(json.dumps(manifest['episodes'][0]));second['episode_id']='episode-survives'
            manifest['episodes'].append(second)
            manager=PipelineManager(db,produce=lambda *_args:{'manifest':manifest},render_episode=lambda *_args:None,
                probe=lambda _:SimpleNamespace(to_dict=lambda:{'duration_sec':5000,'width':1920,
                    'height':1080,'audio_tracks':0}))
            try:
                options={'producer_executable':['producer'],'render':True}
                with patch.object(manager,'_render_project',return_value={'saved':1}):
                    manager._run(project['project_id'],options,True,threading.Event())
                with db.connect() as connection:
                    connection.execute('DELETE FROM episodes WHERE episode_id=?',('episode-operation',))
                with patch.object(manager,'_render_project',return_value={'saved':1}) as render:
                    manager._run(project['project_id'],options,True,threading.Event())
                self.assertEqual(render.call_args.args[3]['render_episode_ids'],['episode-survives'])
                self.assertEqual([item['episode_id'] for item in db.list_episodes(project['project_id'])],['episode-survives'])
            finally:manager.shutdown()

    def test_corrected_transcript_invalidates_producer_checkpoint(self):
        with tempfile.TemporaryDirectory() as directory:
            database=Database(Path(directory)/'pipeline.db')
            project=database.create_project({'file_path':'/media/live.mkv'})
            observed=[]
            def produce(_command, data, _output, _duration):
                observed.append([row['text'] for row in data['transcript']])
                return {'manifest':{'events':[], 'candidates':[], 'episodes':[]}, 'command':['producer']}
            manager=PipelineManager(database,produce=produce,
                probe=lambda _:SimpleNamespace(to_dict=lambda:{'duration_sec':10,'width':1920,
                    'height':1080,'audio_tracks':0}))
            try:
                options={'producer_executable':['producer']}
                manager._run(project['project_id'],options,True,threading.Event())
                manager._run(project['project_id'],options,True,threading.Event())
                self.assertEqual(observed,[[]])
                database.replace_transcript(project['project_id'],[{'track_index':0,'start_sec':1,'end_sec':2,
                    'speaker_tag':'A','text':'수정된 대사','confidence':None,'words':[]}])
                manager._run(project['project_id'],options,True,threading.Event())
                self.assertEqual(observed,[[],['수정된 대사']])
            finally:
                manager.shutdown()

    def test_pipeline_aligns_audio_and_vision_before_producer(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Database(Path(directory) / "pipeline.db")
            project = database.create_project({"file_path": "/media/live.mkv"})
            observed = {}
            manager = PipelineManager(
                database,
                probe=lambda _path: SimpleNamespace(to_dict=lambda: {
                    "duration_sec": 10, "width": 1920, "height": 1080, "audio_tracks": 1,
                }),
                analyze_audio=lambda *_args, **_kwargs: {"observations": [{
                    "kind": "SIGNAL_WINDOW", "track_index": 0, "start_sec": 0, "end_sec": 1,
                    "confidence": None, "payload": {"rms_dbfs": -12},
                }]},
                analyze_vision=lambda *_args, **_kwargs: {"observations": [{
                    "kind": "FRAME_SIGNAL", "track_index": None, "start_sec": 0, "end_sec": 5,
                    "confidence": None, "payload": {"signalstats.YAVG": 80},
                }]},
                produce=lambda _command, analysis, *_args: observed.update(analysis) or {
                    "manifest": {"schema_version": 1, "events": [], "candidates": [], "episodes": []}
                },
            )
            manager._run(project["project_id"], {
                "audio_analysis": True, "vision_analysis": True, "audio_paths": ["ignored.wav"],
                "producer_executable": ["producer"],
            }, True, threading.Event())
            self.assertEqual([item["modality"] for item in observed["observations"]], ["AUDIO", "VISION"])
            self.assertEqual([item["modality"] for item in observed["timeline"]], ["AUDIO", "VISION"])
            self.assertEqual([step["step"] for step in database.pipeline_steps(project["project_id"])],
                             ["PROBE", "SCAN_PLAN", "AUDIO_ANALYSIS", "VISION_ANALYSIS", "AI_PRODUCER"])
            manager.shutdown()

    def test_pipeline_executes_selected_precision_ranges(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Database(Path(directory) / "pipeline.db")
            project = database.create_project({"file_path": "/media/live.mkv"})
            selected = []
            manager = PipelineManager(
                database,
                probe=lambda _path: SimpleNamespace(to_dict=lambda: {
                    "duration_sec": 10, "width": 1920, "height": 1080, "audio_tracks": 0,
                }),
                analyze_vision=lambda *_args, **_kwargs: {"observations": [{
                    "kind": "FRAME_SIGNAL", "track_index": None, "start_sec": 4, "end_sec": 5,
                    "confidence": None, "payload": {"scd.score": 0.9},
                }]},
                analyze_precision=lambda _source, _audio, _duration, ranges, **_kwargs: (
                    selected.extend(ranges) or {"observations": [{
                        "modality": "VISION", "kind": "PRECISION_FRAME_SIGNAL", "track_index": None,
                        "start_sec": 3, "end_sec": 6, "confidence": None,
                        "payload": {"selection_reason": "vision_scene_change"},
                    }]}
                ),
            )
            manager._run(project["project_id"], {
                "vision_analysis": True, "precision_analysis": True,
                "precision_audio_window_sec": 0.2, "precision_vision_interval_sec": 0.4,
                "precision_policy": {"context_before_sec": 1, "context_after_sec": 1,
                                     "vision_scene_score_above": 0.8},
            }, True, threading.Event())
            self.assertEqual(selected, [{"start_sec": 3, "end_sec": 6, "reason": "vision_scene_change"}])
            self.assertIn("PRECISION_ANALYSIS", [step["step"] for step in database.pipeline_steps(project["project_id"])])
            self.assertIn("PRECISION_FRAME_SIGNAL", {
                item["kind"] for item in database.analysis_input(project["project_id"])["observations"]
            })
            manager.shutdown()


if __name__ == "__main__":
    unittest.main()
