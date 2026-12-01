import tempfile
import unittest
import threading
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch, Mock
from types import SimpleNamespace
from pathlib import Path
from backend.database import Database
from backend.environment import SettingsStore
from backend.media import source_file_identity
from backend.edit_learning import EditLearningManager, propose_alignment, learning_track, transcribe_learning_track
from backend.editing_styles import list_styles, save_style
import json


class EditLearningTest(unittest.TestCase):
    def test_new_manager_never_removes_another_instances_active_download(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);db=Database(root/'db');settings=SettingsStore(root/'settings.json')
            job='5bf70c65-662b-4ce2-bfe0-565d85759d32'
            temporary=root/'learning'/job/'downloads'/'media.mkv'
            temporary.parent.mkdir(parents=True);temporary.write_bytes(b'active media')
            with db.connect() as connection:
                connection.execute('INSERT INTO edit_learning_jobs VALUES(?,?,?,?,?,?)',
                    (job,'source','output','RUNNING','{}',''))
            manager=EditLearningManager(db,settings)
            try:
                row=manager.list()[0]
                self.assertEqual(row['status'],'RUNNING')
                self.assertEqual(row['execution_owner'],'unknown')
                self.assertEqual(temporary.read_bytes(),b'active media')
            finally:manager.shutdown()

    def test_job_workspace_survives_status_updates_and_restart(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);workspace=root/'chosen';workspace.mkdir()
            source=root/'source.mkv';output=root/'output.mp4';source.touch();output.touch()
            db=Database(root/'db');settings=SettingsStore(root/'settings.json')
            manager=EditLearningManager(db,settings)
            try:
                with patch.object(settings,'load',return_value={'stt_track_index':0}), \
                     patch('backend.edit_learning.stt_options',return_value={'stt_executable':['python']}), \
                     patch.object(manager.executor,'submit'):
                    job=manager.start(str(source),str(output),{'vision_model':'vision','interval_sec':1,
                        'audio_interval_sec':1,'workspace_directory':str(workspace)})['job_id']
                    manager._save(job,'RUNNING',{'stage':'진행 중'})
                    self.assertEqual(manager.list()[0]['execution_owner'],'this_instance')
                other=EditLearningManager(db,settings)
                try:
                    row=other.list()[0]
                    self.assertEqual(row['execution_owner'],'unknown')
                    self.assertEqual(row['result']['workspace_job_directory'],
                        str(workspace/'AICUT-편집법-작업'/job))
                    self.assertEqual(row['result']['stage'],'진행 중')
                finally:other.shutdown()
            finally:manager.shutdown()

    def test_cleanup_failure_reports_the_temporary_folder_without_losing_job_status(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);workspace=root/'workspace';workspace.mkdir()
            db=Database(root/'db');manager=EditLearningManager(db,SettingsStore(root/'settings.json'))
            job='5bf70c65-662b-4ce2-bfe0-565d85759d32'
            with db.connect() as connection:
                connection.execute('INSERT INTO edit_learning_jobs VALUES(?,?,?,?,?,?)',
                    (job,'source','output','QUEUED','{}',''))
            event=threading.Event();event.set()
            try:
                with patch.object(manager.processes,'runner',return_value=Mock()), \
                     patch('backend.edit_learning.cleanup_downloads',side_effect=OSError('사용 중')):
                    manager._run(job,'source','output',{'learning_workspace_directory':str(workspace)},event)
                result=manager.list()[0]
                self.assertEqual(result['status'],'CANCELLED')
                self.assertIn('정리에 실패',result['error'])
                self.assertIn(str(workspace),result['result']['cleanup_warning'])
            finally:manager.shutdown()

    def test_chosen_learning_workspace_is_validated_and_passed_to_job(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory); source=root/'source.mkv'; output=root/'output.mp4'
            source.touch();output.touch();workspace=root/'workspace';workspace.mkdir()
            manager=EditLearningManager(Database(root/'db'),SettingsStore(root/'settings.json'))
            settings={'stt_track_index':0,'ollama_model':'model'}
            analysis={'vision_model':'vision','interval_sec':1,'audio_interval_sec':1,
                      'workspace_directory':str(workspace)}
            try:
                with patch.object(manager.settings,'load',return_value=settings), \
                     patch('backend.edit_learning.stt_options',return_value={'stt_executable':['python']}), \
                     patch.object(manager.executor,'submit') as submit:
                    manager.start(str(source),str(output),analysis)
                    self.assertEqual(submit.call_args.args[4]['learning_workspace_directory'],str(workspace.resolve()))
                    self.assertNotIn('workspace_directory',submit.call_args.args[4]['style_analysis'])
                    with self.assertRaisesRegex(ValueError,'작업 폴더'):
                        manager.start(str(source),str(output),{**analysis,'workspace_directory':'relative'})
            finally:manager.shutdown()

    def test_user_workspace_keeps_downloads_inside_owned_job_and_cleans_them(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory); chosen=root/'chosen';chosen.mkdir()
            local=root/'output.mp4';local.write_bytes(b'user video')
            db=Database(root/'db');manager=EditLearningManager(db,SettingsStore(root/'settings.json'))
            job='5bf70c65-662b-4ce2-bfe0-565d85759d32';event=threading.Event()
            with db.connect() as connection:
                connection.execute('INSERT INTO edit_learning_jobs VALUES(?,?,?,?,?,?)',
                    (job,'https://youtu.be/abcdefghijk',str(local),'QUEUED','{}',''))
            def fetch(_url, folder, *_args):
                folder.mkdir(parents=True)
                media=folder/'media.mp4';media.write_bytes(b'temporary')
                event.set()
                return str(media)
            try:
                with patch.object(manager.processes,'runner',return_value=Mock()), \
                     patch('backend.edit_learning.prepare_youtube',return_value=['downloader']), \
                     patch('backend.edit_learning.fetch_learning_media',side_effect=fetch):
                    manager._run(job,'https://youtu.be/abcdefghijk',str(local),
                        {'learning_workspace_directory':str(chosen),'learning_python':'python'},event)
                job_root=chosen/'AICUT-편집법-작업'/job
                self.assertTrue(job_root.is_dir())
                self.assertFalse((job_root/'downloads').exists())
                self.assertEqual(local.read_bytes(),b'user video')
                self.assertEqual(manager.list()[0]['status'],'CANCELLED')
            finally:manager.shutdown()

    def test_workspace_collision_never_cleans_preexisting_user_files(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);chosen=root/'chosen';chosen.mkdir()
            db=Database(root/'db');manager=EditLearningManager(db,SettingsStore(root/'settings.json'))
            job='5bf70c65-662b-4ce2-bfe0-565d85759d32'
            preexisting=chosen/'AICUT-편집법-작업'/job/'downloads'/'user.mp4'
            preexisting.parent.mkdir(parents=True);preexisting.write_bytes(b'keep')
            with db.connect() as connection:
                connection.execute('INSERT INTO edit_learning_jobs VALUES(?,?,?,?,?,?)',
                    (job,'source','output','QUEUED','{}',''))
            try:
                manager._run(job,'source','output',{'learning_workspace_directory':str(chosen)},threading.Event())
                self.assertEqual(preexisting.read_bytes(),b'keep')
                self.assertEqual(manager.list()[0]['status'],'FAILED')
            finally:manager.shutdown()

    def test_explicit_skip_audio_allows_visual_learning_with_unused_audio_tracks(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory); source=root/'source.mkv'; output=root/'output.mp4'
            source.write_bytes(b'source'); output.write_bytes(b'output')
            db=Database(root/'db'); settings=SettingsStore(root/'settings.json')
            manager=EditLearningManager(db,settings); requests=[]
            initial={'python_executable':'selected-python','ollama_model':'text','stt_track_index':0}
            def runner(command, **_kwargs):
                requests.append(json.loads(Path(command[command.index('--request')+1]).read_text(encoding='utf-8')))
                Path(command[command.index('--output')+1]).write_text('{"observations":[],"limitations":["소리 생략"]}',encoding='utf-8')
                return SimpleNamespace(returncode=0,stderr='')
            try:
                with patch.object(manager.executor,'submit') as submit, \
                     patch.object(settings,'load',return_value=initial), \
                     patch('backend.edit_learning.stt_options',return_value={'stt_executable':['selected-python']}), \
                     patch.object(manager.processes,'runner',return_value=runner), \
                     patch('backend.edit_learning.probe_media',return_value=SimpleNamespace(duration_sec=5,audio_tracks=1)), \
                     patch('backend.edit_learning.transcribe_learning_track',return_value=[]), \
                     patch('backend.edit_learning.find_tool',return_value='ffmpeg'):
                    manager.start(str(source),str(output),{'vision_model':'vision','interval_sec':1,'audio_interval_sec':1,
                        'skip_audio_analysis':True,'source_audio_track_index':99,'audio_track_index':99})
                    args=submit.call_args.args; args[0](*args[1:])
                job=manager.list()[0]
                self.assertEqual(job['status'],'REVIEW_PENDING')
                self.assertTrue(requests[0]['skip_audio_analysis'])
                self.assertEqual(job['result']['style_analysis']['limitations'],['소리 생략'])
            finally:
                manager.shutdown()

    def test_audio_skip_option_must_be_boolean(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory); source=root/'source.mkv'; output=root/'output.mp4'
            source.write_bytes(b'source'); output.write_bytes(b'output')
            db=Database(root/'db'); settings=SettingsStore(root/'settings.json')
            manager=EditLearningManager(db,settings)
            try:
                with patch.object(settings,'load',return_value={'stt_track_index':0}), \
                     patch('backend.edit_learning.stt_options',return_value={'stt_executable':['python']}), \
                     self.assertRaisesRegex(ValueError,'생략 선택값'):
                    manager.start(str(source),str(output),{'vision_model':'vision','interval_sec':1,
                        'audio_interval_sec':1,'skip_audio_analysis':'yes'})
                self.assertEqual(manager.list(),[])
            finally:
                manager.shutdown()

    def test_silent_local_and_youtube_learning_without_stt_keeps_selected_python(self):
        for youtube in (False, True):
            with self.subTest(youtube=youtube), tempfile.TemporaryDirectory() as directory:
                root=Path(directory); source=root/'source.mkv'; output=root/'output.mp4'
                source.write_bytes(b'source'); output.write_bytes(b'output')
                db=Database(root/'db'); settings=SettingsStore(root/'settings.json')
                manager=EditLearningManager(db,settings); requests=[]; downloads=[]
                initial={'python_executable':'chosen-python','ollama_model':'text-model','stt_track_index':0}
                later={'python_executable':'changed-python','ollama_model':'changed-model'}
                def runner(command, **_kwargs):
                    self.assertEqual(command[0],'chosen-python')
                    requests.append(json.loads(Path(command[command.index('--request')+1]).read_text(encoding='utf-8')))
                    Path(command[command.index('--output')+1]).write_text('{"observations":[]}',encoding='utf-8')
                    return SimpleNamespace(returncode=0,stderr='')
                def prepare(settings_arg, _directory, _runner, *, cancel_event):
                    self.assertEqual(settings_arg['python_executable'],'chosen-python')
                    return ['downloader']
                def fetch(url, _directory, settings_arg, _runner, downloader):
                    self.assertEqual(settings_arg['python_executable'],'chosen-python')
                    self.assertEqual(downloader,['downloader'])
                    downloads.append(url)
                    return str(source if len(downloads)==1 else output)
                inputs=('https://youtu.be/abcdefghijk','https://youtu.be/lmnopqrstuv') if youtube else (str(source),str(output))
                try:
                    with patch.object(manager.executor,'submit') as submit, \
                         patch.object(settings,'load',side_effect=[initial,later]), \
                         patch('backend.edit_learning.stt_options',return_value={}), \
                         patch.object(manager.processes,'runner',return_value=runner), \
                         patch('backend.edit_learning.probe_media',return_value=SimpleNamespace(duration_sec=5,audio_tracks=0,width=1080,height=1920)), \
                         patch('backend.edit_learning.prepare_youtube',side_effect=prepare), \
                         patch('backend.edit_learning.fetch_learning_media',side_effect=fetch), \
                         patch('backend.edit_learning.find_tool',return_value='ffmpeg'):
                        manager.start(*inputs,{'vision_model':'vision','interval_sec':1,'audio_interval_sec':1})
                        args=submit.call_args.args; args[0](*args[1:])
                    self.assertEqual(manager.list()[0]['status'],'REVIEW_PENDING')
                    self.assertEqual(manager.list()[0]['result']['output_resolution'],{'width':1080,'height':1920})
                    self.assertEqual(requests[0]['vision_model'],'vision')
                    self.assertEqual(requests[0]['analysis_model'],'text-model')
                    self.assertEqual(requests[0]['output_transcript'],[])
                    self.assertEqual(requests[0]['matches'],[])
                    self.assertEqual(len(downloads),2 if youtube else 0)
                finally:
                    manager.shutdown()

    def test_audio_track_without_stt_fails_before_style_analysis(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory); source=root/'source.mkv'; output=root/'output.mp4'
            source.write_bytes(b'source'); output.write_bytes(b'output')
            db=Database(root/'db'); settings=SettingsStore(root/'settings.json')
            manager=EditLearningManager(db,settings)
            initial={'python_executable':'chosen-python','ollama_model':'text-model','stt_track_index':0}
            try:
                with patch.object(manager.executor,'submit') as submit, \
                     patch.object(settings,'load',return_value=initial), \
                     patch('backend.edit_learning.stt_options',return_value={}), \
                     patch('backend.edit_learning.probe_media',side_effect=[SimpleNamespace(duration_sec=5,audio_tracks=0),
                         SimpleNamespace(duration_sec=5,audio_tracks=1)]), \
                     patch('backend.edit_learning.transcribe_learning_track') as transcribe, \
                     patch.object(manager.processes,'runner') as runner:
                    manager.start(str(source),str(output),{'vision_model':'vision','interval_sec':1,'audio_interval_sec':1})
                    args=submit.call_args.args; args[0](*args[1:])
                job=manager.list()[0]
                self.assertEqual(job['status'],'FAILED')
                self.assertIn('오디오 트랙',job['error'])
                self.assertIn('음성 인식 모델',job['error'])
                transcribe.assert_not_called()
                runner.return_value.assert_not_called()
            finally:
                manager.shutdown()

    def test_learning_does_not_offer_mixed_version_inputs_or_cancelled_result(self):
        for action in ('unchanged', 'source', 'output', 'cancel'):
            with self.subTest(action=action), tempfile.TemporaryDirectory() as directory:
                root=Path(directory); source=root/'source.mkv'; output=root/'output.mp4'
                source.write_bytes(b'source'); output.write_bytes(b'output')
                db=Database(root/'db'); manager=EditLearningManager(db,SettingsStore(root/'settings.json'))
                with db.connect() as c:
                    c.execute('INSERT INTO edit_learning_jobs VALUES(?,?,?,?,?,?)',
                              ('job',str(source),str(output),'QUEUED','{}',''))
                event=threading.Event()
                def transcribe(path, *_args):
                    if Path(path)==output:
                        if action in ('source', 'output'):
                            (source if action=='source' else output).write_bytes(b'replaced input')
                        if action=='cancel': event.set()
                    return [{'track_index':0,'text':'대사','start_sec':0,'end_sec':1}]
                try:
                    with patch('backend.edit_learning.probe_media',return_value=SimpleNamespace(duration_sec=5,audio_tracks=1)), \
                         patch('backend.edit_learning.transcribe_learning_track',side_effect=transcribe):
                        manager._run('job',str(source),str(output),{'stt_executable':['python']},event)
                    job=manager.list()[0]
                    if action=='unchanged':
                        self.assertEqual(job['status'],'REVIEW_PENDING')
                        self.assertTrue(job['result']['matches'])
                    elif action=='cancel':
                        self.assertEqual(job['status'],'CANCELLED')
                    else:
                        self.assertEqual(job['status'],'FAILED')
                        self.assertIn(('원본' if action=='source' else '완성본')+' 영상이 변경',job['error'])
                        self.assertFalse(job['result'])
                finally:
                    manager.shutdown()

    def test_learning_checks_changes_and_cancellation_after_style_worker(self):
        for action in ('source', 'output', 'cancel'):
            with self.subTest(action=action), tempfile.TemporaryDirectory() as directory:
                root=Path(directory); source=root/'source.mkv'; output=root/'output.mp4'
                source.write_bytes(b'source'); output.write_bytes(b'output')
                db=Database(root/'db'); manager=EditLearningManager(db,SettingsStore(root/'settings.json'))
                with db.connect() as c:
                    c.execute('INSERT INTO edit_learning_jobs VALUES(?,?,?,?,?,?)',
                              ('job',str(source),str(output),'QUEUED','{}',''))
                event=threading.Event()
                def runner(command, **_kwargs):
                    Path(command[command.index('--output')+1]).write_text('{"observations":[]}',encoding='utf-8')
                    if action=='cancel': event.set()
                    else: (source if action=='source' else output).write_bytes(b'replaced input')
                    return SimpleNamespace(returncode=0,stderr='')
                try:
                    with patch.object(manager.processes,'runner',return_value=runner), \
                         patch('backend.edit_learning.probe_media',return_value=SimpleNamespace(duration_sec=5,audio_tracks=0)), \
                         patch('backend.edit_learning.find_tool',return_value='ffmpeg'):
                        manager._run('job',str(source),str(output),
                                     {'stt_executable':['python'],'style_analysis':{'vision_model':'vision'}},event)
                    job=manager.list()[0]
                    self.assertEqual(job['status'],'CANCELLED' if action=='cancel' else 'FAILED')
                    if action!='cancel': self.assertIn('영상이 변경',job['error'])
                    self.assertFalse(job['result'])
                finally:
                    manager.shutdown()

    def test_style_analysis_uses_resolved_stt_python_when_setting_is_blank(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory); db=Database(root/'db'); manager=EditLearningManager(db,SettingsStore(root/'settings.json'))
            with db.connect() as c:
                c.execute('INSERT INTO edit_learning_jobs VALUES(?,?,?,?,?,?)',('job','source','output','QUEUED','{}',''))
            commands=[]
            def runner(command, **_kwargs):
                commands.append(command)
                Path(command[command.index('--output')+1]).write_text('{"observations":[]}', encoding='utf-8')
                return SimpleNamespace(returncode=0,stderr='')
            try:
                with patch.object(manager.processes, 'runner', return_value=runner), \
                     patch('backend.edit_learning.probe_media',return_value=SimpleNamespace(duration_sec=10,audio_tracks=0)), \
                     patch('backend.edit_learning.transcribe_learning_track',return_value=[]), \
                     patch('backend.edit_learning.find_tool',return_value='ffmpeg'):
                    manager._run('job','source','output',{'stt_executable':['resolved-python'],
                        'style_analysis':{'vision_model':'vision'}},threading.Event())
                self.assertEqual(manager.list()[0]['status'],'REVIEW_PENDING')
                self.assertEqual(commands[0][0], 'resolved-python')
            finally:
                manager.shutdown()

    def test_queued_style_analysis_keeps_the_model_selected_at_submission(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory); source=root/'source.mkv'; output=root/'output.mp4'
            source.write_bytes(b'source'); output.write_bytes(b'output')
            db=Database(root/'db'); settings=SettingsStore(root/'settings.json')
            manager=EditLearningManager(db,settings); requests=[]
            def runner(command, **_kwargs):
                requests.append(json.loads(Path(command[command.index('--request')+1]).read_text(encoding='utf-8')))
                Path(command[command.index('--output')+1]).write_text('{"observations":[]}',encoding='utf-8')
                return SimpleNamespace(returncode=0,stderr='')
            initial={'ollama_model':'text-first','model_download_directory':str(root/'models'),'device':'cuda'}
            changed={'ollama_model':'text-later','model_download_directory':str(root/'other'),'device':'cpu'}
            try:
                with patch.object(manager.executor,'submit') as submit, \
                     patch.object(settings,'load',side_effect=[initial,changed]), \
                     patch('backend.edit_learning.stt_options',return_value={'stt_executable':['python']}), \
                     patch.object(manager.processes,'runner',return_value=runner), \
                     patch('backend.edit_learning.probe_media',return_value=SimpleNamespace(duration_sec=5,audio_tracks=0)), \
                     patch('backend.edit_learning.transcribe_learning_track',return_value=[]), \
                     patch('backend.edit_learning.find_tool',return_value='ffmpeg'):
                    job=manager.start(str(source),str(output),{'vision_model':'vision','interval_sec':1,'audio_interval_sec':1})
                    args=submit.call_args.args
                    args[0](*args[1:])
                self.assertEqual(requests[0]['analysis_model'],'text-first')
                self.assertEqual(requests[0]['vision_model'],'vision')
                self.assertEqual(requests[0]['audio_device'],'cuda')
                self.assertEqual(requests[0]['model_download_directory'],str(root/'models'))
                self.assertEqual(manager.list()[0]['job_id'],job['job_id'])
                self.assertEqual(manager.list()[0]['status'],'REVIEW_PENDING')
            finally:
                manager.shutdown()

    def test_failed_style_save_rolls_back_pair_and_approval_before_retry(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);db=Database(root/'db');manager=EditLearningManager(db,SettingsStore(root/'settings.json'))
            try:
                with db.connect() as c:
                    c.execute('INSERT INTO edit_learning_jobs VALUES(?,?,?,?,?,?)',
                        ('job','local-source','https://youtube.example/output','REVIEW_PENDING',json.dumps({
                            'source_duration_sec':20,'matches':[],
                            'style_analysis':{'observations':[{'kind':'subtitle','description':'선택 자막'}]}}),''))
                actual_save=save_style
                def fail_after_style_insert(*args,**kwargs):
                    actual_save(*args,**kwargs)
                    raise ValueError('스타일 저장 실패')
                with patch('backend.edit_learning.save_style',side_effect=fail_after_style_insert):
                    with self.assertRaisesRegex(ValueError,'스타일 저장 실패'):
                        manager.approve('job',[],'참고',{'name':'내 편집법','category':'게임'},observation_indices=[0])
                self.assertEqual(manager.list()[0]['status'],'REVIEW_PENDING')
                self.assertEqual(db.list_source_output_pairs(),[])
                self.assertEqual(db.reviewed_editing_examples(None),[])
                self.assertEqual(list_styles(db),[])
                pair=manager.approve('job',[],'참고',{'name':'내 편집법','category':'게임'},observation_indices=[0])
                self.assertEqual(len(db.list_source_output_pairs()),1)
                style=list_styles(db)[0]
                self.assertEqual(db.reviewed_editing_examples(style)[0]['pair_id'],pair['pair_id'])
                self.assertEqual(db.reviewed_editing_examples(None),[])
            finally:manager.shutdown()

    def test_failed_editor_export_retries_existing_approval_without_duplicate(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);db=Database(root/'db');manager=EditLearningManager(db,SettingsStore(root/'settings.json'))
            try:
                with db.connect() as c:
                    c.execute('INSERT INTO edit_learning_jobs VALUES(?,?,?,?,?,?)',
                        ('job','https://youtube.example/source','output-file','REVIEW_PENDING',json.dumps({
                            'source_duration_sec':20,'matches':[],
                            'style_analysis':{'observations':[{'kind':'audio','description':'확인한 음악'}]}}),''))
                with patch('backend.edit_learning.export_style_library',side_effect=OSError('쓰기 실패')):
                    with self.assertRaisesRegex(RuntimeError,'저장됐지만'):
                        manager.approve('job',[],'참고',{'name':'내 편집법','category':'게임'},observation_indices=[0])
                job=manager.list()[0]
                self.assertEqual(job['status'],'APPROVED')
                self.assertTrue(job['result']['style_export_pending'])
                self.assertEqual(len(db.list_source_output_pairs()),1)
                self.assertEqual(db.reviewed_editing_examples(None),[])
                pair=manager.approve('job',[],'참고',{'name':'내 편집법','category':'게임'},observation_indices=[0])
                self.assertEqual(pair['pair_id'],job['result']['pair_id'])
                self.assertEqual(len(db.list_source_output_pairs()),1)
                self.assertFalse(manager.list()[0]['result']['style_export_pending'])
                exported=json.loads((root/'editing-styles.json').read_text(encoding='utf-8'))[0]
                self.assertEqual(exported['reviewed_editing_examples'][0]['pair_id'],pair['pair_id'])
                with self.assertRaises(ValueError):manager.approve('job',[],'다른 요청',{'name':'x','category':'y'})
            finally:manager.shutdown()

    def test_concurrent_approval_creates_one_pair_and_preserves_legacy_job(self):
        from backend.learning import analyze_source_output
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);db=Database(root/'db');manager=EditLearningManager(db,SettingsStore(root/'settings.json'))
            barrier=threading.Barrier(2)
            def analyze(*args,**kwargs):
                barrier.wait(timeout=10)
                return analyze_source_output(*args,**kwargs)
            def approve():
                try:return manager.approve('job',[],'참고',{'name':'편집법','category':'게임'})
                except ValueError:return None
            try:
                with db.connect() as c:
                    c.execute('INSERT INTO edit_learning_jobs VALUES(?,?,?,?,?,?)',
                        ('job','source','output','REVIEW_PENDING',json.dumps({'source_duration_sec':20,'matches':[]} ),''))
                    c.execute('INSERT INTO edit_learning_jobs VALUES(?,?,?,?,?,?)',
                        ('legacy','old-source','old-output','APPROVED',json.dumps({'pair_id':'old'}),''))
                with patch('backend.edit_learning.analyze_source_output',side_effect=analyze),ThreadPoolExecutor(max_workers=2) as executor:
                    results=list(executor.map(lambda _:approve(),range(2)))
                self.assertEqual(sum(item is not None for item in results),1)
                self.assertEqual(len(db.list_source_output_pairs()),1)
                self.assertEqual(len(list_styles(db)),1)
                with self.assertRaises(ValueError):manager.approve('legacy',[],'참고',{'name':'x','category':'y'})
            finally:manager.shutdown()

    def test_learned_intent_survives_approval_and_editor_export_as_hypothesis(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            db=Database(root/'db')
            manager=EditLearningManager(db,SettingsStore(root/'settings.json'))
            observation={'kind':'production_principle','start_sec':0,'end_sec':3,
                         'description':'결과 강조','reviewed':False,
                         'parameters':{'intent_status':'hypothesis','situation':'결과 설명',
                                       'when_not_to_apply':'결과가 확인되지 않음',
                                       'supporting_observations':[{'kind':'subtitle',
                                           'parameters':{'exact_font_identity':'unknown'}}]}}
            try:
                with db.connect() as c:
                    c.execute('INSERT INTO edit_learning_jobs VALUES(?,?,?,?,?,?)',
                              ('intent','source','output','REVIEW_PENDING',json.dumps({
                                  'source_duration_sec':20,'matches':[],
                                  'style_analysis':{'observations':[observation]}}),''))
                manager.approve('intent',[], '참고 예시',{'name':'내 편집법','category':'설명'},observation_indices=[0])
                style=list_styles(db)[0]
                learned=db.reviewed_editing_examples(style)[0]['style_observations'][0]
                self.assertTrue(learned['reviewed'])
                self.assertEqual(learned['parameters'],observation['parameters'])
                self.assertFalse(style.get('rules'))
                exported=json.loads((root/'editing-styles.json').read_text(encoding='utf-8'))[0]
                editor=Database(root/'editor.db')
                self.assertEqual(editor.reviewed_editing_examples(exported)[0]['style_observations'][0],learned)
            finally:
                manager.shutdown()

    def test_intent_uses_only_reviewed_correspondence_for_new_and_old_examples(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory); db=Database(root/'db'); manager=EditLearningManager(db,SettingsStore(root/'settings.json'))
            chosen={'source_start_sec':1,'source_end_sec':2,'output_start_sec':0,'output_end_sec':1,
                    'source_text':'선택','output_text':'선택','similarity':1.0,'alternative_group':0,'alternative_count':1}
            draft={'source_start_sec':8,'source_end_sec':9,'output_start_sec':2,'output_end_sec':3,
                   'source_text':'미선택','output_text':'초안','similarity':0.5,'alternative_group':1,'alternative_count':1}
            observation={'kind':'production_principle','description':'장면 강조','reviewed':False,
                         'parameters':{'intent_status':'hypothesis','limitations':['기존 한계'],
                                       'source_output_matches':[chosen,draft]}}
            try:
                with db.connect() as c:
                    c.execute('INSERT INTO edit_learning_jobs VALUES(?,?,?,?,?,?)',
                        ('job','source','output','REVIEW_PENDING',json.dumps({
                            'source_duration_sec':20,'matches':[chosen,draft],
                            'style_analysis':{'observations':[observation]}}),''))
                manager.approve('job',[0],'확인한 편집',{'name':'내 편집법','category':'게임'},observation_indices=[0])
                style=list_styles(db)[0]
                example=db.reviewed_editing_examples(style)[0]
                context=example['style_observations'][0]['parameters']
                self.assertEqual(context['source_output_matches'],[chosen])
                self.assertIn('미확인 대사 대응 초안',context['limitations'][-1])
                self.assertEqual(manager.list()[0]['result']['style_analysis']['observations'][0],observation)

                # Previously approved editor snapshots remain readable, but do
                # not send their unselected draft to new editing requests.
                old={'reviewed_matches':[chosen],'style_observations':[{**observation,'reviewed':True}]}
                snapshot={'reviewed_editing_examples':[old]}
                cleaned=db.reviewed_editing_examples(snapshot)[0]
                self.assertEqual(cleaned['style_observations'][0]['parameters']['source_output_matches'],[chosen])
                self.assertEqual(snapshot['reviewed_editing_examples'][0]['style_observations'][0]['parameters']['source_output_matches'],[chosen,draft])
            finally:
                manager.shutdown()

    def test_approved_audio_observation_does_not_include_unselected_source_comparison(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);db=Database(root/'db');manager=EditLearningManager(db,SettingsStore(root/'settings.json'))
            chosen={'source_start_sec':1,'source_end_sec':2,'output_start_sec':0,'output_end_sec':1,
                    'source_text':'선택','output_text':'선택','similarity':1.,'alternative_group':0,'alternative_count':1}
            draft={'source_start_sec':8,'source_end_sec':9,'output_start_sec':2,'output_end_sec':3,
                   'source_text':'다른 대사','output_text':'다른 대사','similarity':1.,'alternative_group':1,'alternative_count':1}
            comparison={'status':'draft','match':draft,'alignment':'speech-derived draft, not verified',
                        'source_start_sec':8,'source_end_sec':9,'source_rms_dbfs':-10,
                        'source_ranked_labels':[{'label':'음악','score':.5}]}
            observation={'kind':'audio','start_sec':2,'end_sec':3,'reviewed':False,
                         'parameters':{'ranked_labels':[{'label':'효과음','score':.5}],
                                       'source_comparison':comparison}}
            try:
                with db.connect() as c:
                    c.execute('INSERT INTO edit_learning_jobs VALUES(?,?,?,?,?,?)',
                        ('job','source','output','REVIEW_PENDING',json.dumps({'source_duration_sec':20,
                            'matches':[chosen,draft],'style_analysis':{'observations':[observation]}}),''))
                manager.approve('job',[0],'선택한 편집',{'name':'내 편집법','category':'게임'},observation_indices=[0])
                style=list_styles(db)[0]
                example=db.reviewed_editing_examples(style)[0]
                saved=example['style_observations'][0]['parameters']['source_comparison']
                self.assertEqual(saved['status'],'unreviewed_match')
                self.assertNotIn('source_start_sec',saved)
                self.assertNotIn('source_ranked_labels',saved)
                self.assertEqual(manager.list()[0]['result']['style_analysis']['observations'][0],observation)
                exported=json.loads((root/'editing-styles.json').read_text(encoding='utf-8'))[0]
                self.assertEqual(db.reviewed_editing_examples(exported)[0]['style_observations'][0]
                                 ['parameters']['source_comparison'],saved)
            finally:manager.shutdown()

    def test_imported_style_does_not_trust_unmatched_previously_reviewed_frame_time(self):
        with tempfile.TemporaryDirectory() as directory:
            db=Database(Path(directory)/'db')
            match={'source_start_sec':1,'source_end_sec':2,'output_start_sec':0,'output_end_sec':1}
            comparison={'status':'reviewed_match_estimated_time','match':match,'source_time_sec':1.5}
            style={'reviewed_editing_examples':[{'reviewed_matches':[],
                'style_observations':[{'kind':'framing','source_comparison':comparison}]}]}
            stored=db.reviewed_editing_examples(style)[0]['style_observations'][0]['source_comparison']
            self.assertEqual(stored['status'],'unreviewed_match')
            self.assertNotIn('source_time_sec',stored)
            self.assertEqual(comparison['source_time_sec'],1.5)

    def test_unavailable_music_track_fails_before_transcription_or_model_processing(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            db=Database(root/'db')
            manager=EditLearningManager(db,SettingsStore(root/'settings.json'))
            with db.connect() as c:
                c.execute('INSERT INTO edit_learning_jobs VALUES(?,?,?,?,?,?)',('job','source','output','QUEUED','{}',''))
            try:
                for settings in ({'audio_track_index':2},{'source_audio_track_index':2}):
                    with self.subTest(settings=settings),patch('backend.edit_learning.probe_media',return_value=SimpleNamespace(duration_sec=10,audio_tracks=1)),patch(
                        'backend.edit_learning.transcribe_learning_track') as transcribe:
                        manager._run('job','source','output',{'stt_executable':['test-stt'],'style_analysis':settings},threading.Event())
                    transcribe.assert_not_called()
                    job=manager.list()[0]
                    self.assertEqual(job['status'],'FAILED')
                    self.assertIn('음악·효과음',job['error'])
            finally:
                manager.shutdown()

    def test_adding_learning_keeps_previous_examples_and_editor_settings(self):
        with tempfile.TemporaryDirectory() as directory:
            db = Database(Path(directory, 'db.sqlite3'))
            manager = EditLearningManager(db, SettingsStore(Path(directory, 'settings.json')))
            try:
                for job_id in ('first', 'second'):
                    with db.connect() as c:
                        c.execute('INSERT INTO edit_learning_jobs VALUES(?,?,?,?,?,?)',
                                  (job_id, job_id+'-source', job_id+'-output', 'REVIEW_PENDING',
                                   json.dumps({'source_duration_sec': 30, 'matches': [],
                                       'style_analysis':{'observations':[
                                           {'kind':'subtitle','description':job_id,'reviewed':False,
                                            'parameters':{'font_size':48},'basis':'sampled_visual_model'},
                                           {'kind':'audio','description':'선택하지 않은 음악 추정','reviewed':False}],
                                           'limitations':['정확한 폰트명 미확인']}}), ''))
                for invalid in ([True], [2], [0,0], '0'):
                    with self.assertRaisesRegex(ValueError, '관찰 항목'):
                        manager.approve('first', [], '설명', {'name':'내 편집법','category':'게임'},
                                        observation_indices=invalid)
                manager.approve('first', [], '설명을 남겨 주세요', {
                    'name': '내 편집법', 'category': '게임', 'rules': {'story': '상황 설명 유지'},
                    'render_settings': {'zoom_ratio': 1.1}}, observation_indices=[0])
                original = list_styles(db)[0]
                manager.approve('second', [], '후반 반응을 연결해 주세요', {
                    'style_id': original['style_id'], 'rules': {'story': '상황 설명 유지\n후반 반응 연결'},
                    'subtitle_style': None, 'render_settings': {}}, observation_indices=[0])
                styles = list_styles(db)
                self.assertEqual(len(styles), 1)
                current = styles[0]
                self.assertEqual(current['name'], '내 편집법')
                self.assertEqual(current['rules']['story'], '상황 설명 유지\n후반 반응 연결')
                self.assertEqual(current['render_settings']['zoom_ratio'], 1.1)
                self.assertEqual(len(current['pair_ids']), 2)
                self.assertEqual({e['instruction'] for e in db.reviewed_editing_examples(current)},
                                 {'설명을 남겨 주세요', '후반 반응을 연결해 주세요'})
                self.assertEqual(db.reviewed_editing_examples(None), [])
                # Desktop exports every reviewed pair, even when an old snapshot is saved again.
                snapshot = json.loads((Path(directory)/'editing-styles.json').read_text(encoding='utf-8'))[0]
                save_style(db, {**snapshot, 'reviewed_editing_examples': []})
                exported = json.loads((Path(directory)/'editing-styles.json').read_text(encoding='utf-8'))[0]
                editor = Database(Path(directory, 'editor.db'))
                self.assertEqual(len(editor.reviewed_editing_examples(exported)), 2)
                examples = editor.reviewed_editing_examples(exported)
                self.assertEqual({e['style_observations'][0]['description'] for e in examples},
                                 {'first','second'})
                for example in examples:
                    self.assertEqual(len(example['style_observations']),1)
                    self.assertTrue(example['style_observations'][0]['reviewed'])
                    self.assertEqual(example['style_observations'][0]['parameters']['font_size'],48)
                    self.assertEqual(example['observation_limitations'],['정확한 폰트명 미확인'])
                self.assertFalse(manager.list()[0]['result']['style_analysis']['observations'][0]['reviewed'])
            finally:
                manager.shutdown()

    def test_exact_dialogue_lookup_keeps_all_alternatives_without_fuzzy_rescanning(self):
        source=[{'start_sec':i,'end_sec':i+1,'text':text} for i,text in enumerate(('준비 끝!','다른 대사','준비 끝'))]
        with patch('backend.edit_learning.SequenceMatcher',side_effect=AssertionError('exact matches need no fuzzy scan')):
            rows=propose_alignment(source,[{'start_sec':0,'end_sec':1,'text':'준비 끝.'}])
        self.assertEqual([row['source_start_sec'] for row in rows],[0,2])
        self.assertEqual([row['alternative_count'] for row in rows],[2,2])

    def test_repeated_fuzzy_dialogue_reuses_comparison_and_keeps_all_ties(self):
        from difflib import SequenceMatcher
        source=[{'start_sec':i,'end_sec':i+1,'text':text}
                for i,text in enumerate(('abc','abd','zzzz','abc'))]
        output=[{'start_sec':0,'end_sec':1,'text':'abx'},
                {'start_sec':2,'end_sec':3,'text':'a b x!'}]
        with patch('backend.edit_learning.SequenceMatcher', wraps=SequenceMatcher) as matcher:
            rows=propose_alignment(source,output)
        self.assertEqual(matcher.call_count,3)
        self.assertEqual([row['source_start_sec'] for row in rows],[0,1,3,0,1,3])
        self.assertEqual([row['alternative_group'] for row in rows],[0,0,0,1,1,1])
        self.assertTrue(all(row['similarity']==2/3 and row['alternative_count']==3 for row in rows))

    def test_learning_reuses_only_selected_source_track(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            source=root/'source.mkv'; source.write_bytes(b'source')
            output=root/'output.mp4'; output.write_bytes(b'output')
            db=Database(root/'db')
            project=db.create_project({'file_path':str(source)})['project_id']
            db.set_media_info(project,{'duration_sec':10,'audio_tracks':3})
            db.replace_transcript(project,[
                {'track_index':0,'start_sec':0,'end_sec':2,'text':'다른 소리','speaker_tag':'A','confidence':None,'words':[]},
                {'track_index':2,'start_sec':0,'end_sec':2,'text':'선택한 대사','speaker_tag':'A','confidence':None,'words':[]}],
                source_identity=source_file_identity(source))
            manager=EditLearningManager(db,SettingsStore(root/'settings.json'))
            with db.connect() as c:
                c.execute('INSERT INTO edit_learning_jobs VALUES(?,?,?,?,?,?)',('job',str(source),str(output),'QUEUED','{}',''))
            try:
                with patch('backend.edit_learning.probe_media',return_value=SimpleNamespace(duration_sec=10,audio_tracks=3)),patch(
                    'backend.edit_learning.transcribe_learning_track',return_value=[{'start_sec':0,'end_sec':2,'text':'선택한 대사'}]) as transcribe:
                    manager._run('job',str(source),str(output),{'stt_executable':['test-stt'],
                        'source_track_index':2,'output_track_index':1},threading.Event())
                transcribe.assert_called_once()
                self.assertEqual(transcribe.call_args.args[2],1)
                job=manager.list()[0]
                self.assertEqual(job['status'],'REVIEW_PENDING',job['error'])
                self.assertEqual(job['result']['matches'][0]['source_text'],'선택한 대사')
            finally:
                manager.shutdown()

    def test_learning_does_not_reuse_unverified_or_replaced_source_transcript(self):
        import os
        for case in ('legacy', 'replaced'):
            with self.subTest(case=case), tempfile.TemporaryDirectory() as directory:
                root=Path(directory);source=root/'source.mkv';output=root/'output.mp4'
                source.write_bytes(b'source');output.write_bytes(b'output')
                db=Database(root/'db');project=db.create_project({'file_path':str(source)})['project_id']
                db.set_media_info(project,{'duration_sec':10,'audio_tracks':1})
                old=[{'track_index':0,'start_sec':0,'end_sec':2,'text':'옛 영상 대사',
                      'speaker_tag':'A','confidence':None,'words':[]}]
                identity=source_file_identity(source) if case=='replaced' else None
                db.replace_transcript(project,old,source_identity=identity)
                if case=='replaced':
                    stat=source.stat();source.write_bytes(b'altvid')
                    os.utime(source,ns=(stat.st_atime_ns,stat.st_mtime_ns))
                manager=EditLearningManager(db,SettingsStore(root/'settings.json'))
                with db.connect() as c:
                    c.execute('INSERT INTO edit_learning_jobs VALUES(?,?,?,?,?,?)',('job',str(source),str(output),'QUEUED','{}',''))
                try:
                    rows=[{'start_sec':0,'end_sec':2,'text':'새 영상 대사'}]
                    with patch('backend.edit_learning.probe_media',return_value=SimpleNamespace(duration_sec=10,audio_tracks=1)), \
                         patch('backend.edit_learning.transcribe_learning_track',return_value=rows) as transcribe:
                        manager._run('job',str(source),str(output),{'stt_executable':['test-stt']},threading.Event())
                    self.assertEqual(transcribe.call_count,2)
                    self.assertEqual(transcribe.call_args_list[0].args[0],str(source))
                    self.assertEqual(manager.list()[0]['result']['matches'][0]['source_text'],'새 영상 대사')
                finally:manager.shutdown()

    def test_replacing_transcript_without_verified_source_clears_provenance(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);source=root/'source.mkv';source.write_bytes(b'source')
            db=Database(root/'db');project=db.create_project({'file_path':str(source)})['project_id']
            db.replace_transcript(project,[],source_identity=source_file_identity(source))
            self.assertEqual(db.transcript_source_identity(project),source_file_identity(source))
            db.replace_transcript(project,[])
            self.assertIsNone(db.transcript_source_identity(project))

    def test_legacy_transcript_reuses_only_complete_matching_source_checkpoints(self):
        from backend.pipeline import PipelineManager
        for case in ('verified','changed_options','edited_transcript','incomplete_checkpoint'):
            with self.subTest(case=case), tempfile.TemporaryDirectory() as directory:
                root=Path(directory);source=root/'source.mkv';output=root/'output.mp4'
                source.write_bytes(b'source');output.write_bytes(b'output')
                db=Database(root/'db');project=db.create_project({'file_path':str(source)})['project_id']
                db.set_media_info(project,{'duration_sec':10,'audio_tracks':1})
                options={'preprocess':True,'stt_executable':['old-stt'],'stt_track_index':0}
                db.run_options(project,options)
                row={'track_index':0,'start_sec':0,'end_sec':2,'text':'원본 대사',
                     'speaker_tag':'A','confidence':None,'words':[]}
                signature=PipelineManager.analysis_input_hash(str(source),options,None)
                db.save_pipeline_step(project,'STT','COMPLETE',58,output={'segments':[row]},input_hash=signature)
                db.replace_transcript(project,[{**row,'text':'수동 수정 대사'}] if case=='edited_transcript' else [row])
                if case=='changed_options':db.run_options(project,{'language':'en'})
                if case=='incomplete_checkpoint':
                    db.save_pipeline_step(project,'STT','FAILED',45,input_hash=signature)
                manager=EditLearningManager(db,SettingsStore(root/'settings.json'))
                with db.connect() as c:
                    c.execute('INSERT INTO edit_learning_jobs VALUES(?,?,?,?,?,?)',('job',str(source),str(output),'QUEUED','{}',''))
                try:
                    rows=[{'start_sec':0,'end_sec':2,'text':'원본 대사'}]
                    with patch('backend.edit_learning.probe_media',return_value=SimpleNamespace(duration_sec=10,audio_tracks=1)), \
                         patch('backend.edit_learning.transcribe_learning_track',return_value=rows) as transcribe:
                        manager._run('job',str(source),str(output),{'stt_executable':['test-stt']},threading.Event())
                    self.assertEqual(manager.list()[0]['status'],'REVIEW_PENDING')
                    self.assertEqual(transcribe.call_count,1 if case=='verified' else 2)
                finally:manager.shutdown()

    def test_selected_track_is_extracted_and_temporary_audio_removed(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            info=SimpleNamespace(audio_tracks=3,duration_sec=20)
            def extract(command, **kwargs):
                self.assertEqual(command[command.index('-map')+1],'0:a:2')
                Path(command[-1]).write_bytes(b'audio')
                return SimpleNamespace(returncode=0)
            with patch('backend.edit_learning.find_tool',return_value='ffmpeg'), patch('backend.edit_learning.transcribe_tracks',return_value={'segments':[{'text':'대사','track_index':0}]}) as stt:
                rows=transcribe_learning_track('source.mkv',info,2,{'stt_executable':['stt']},root,extract)
                self.assertEqual(rows[0]['track_index'],2)
                self.assertEqual(stt.call_args.args[1],[str(root/'selected-dialogue.flac')])
                self.assertFalse((root/'selected-dialogue.flac').exists())
                stt.side_effect=ValueError('STT failed')
                with self.assertRaises(ValueError):
                    transcribe_learning_track('source.mkv',info,2,{'stt_executable':['stt']},root,extract)
                self.assertFalse((root/'selected-dialogue.flac').exists())

    def test_invalid_track_fails_before_extraction(self):
        for value in (True,-1,1.5,'1'):
            with self.assertRaises(ValueError):learning_track({'source_track_index':value},'source')
        runner=Mock()
        with self.assertRaises(ValueError):
            transcribe_learning_track('source',SimpleNamespace(audio_tracks=1),2,{},Path('unused'),runner)
        runner.assert_not_called()

    def test_learning_transcribes_configured_chunks_and_restores_word_times(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            info=SimpleNamespace(audio_tracks=2,duration_sec=12)
            extracted=[]
            def extract(command, **_kwargs):
                extracted.append((float(command[command.index('-ss')+1]),
                                  float(command[command.index('-t')+1]),
                                  command[command.index('-map')+1]))
                Path(command[-1]).write_bytes(b'audio')
                return SimpleNamespace(returncode=0)
            def recognize(_command, _paths, duration, *_args):
                return {'segments':[{'track_index':0,'text':'대사','start_sec':0,
                                     'end_sec':duration,'words':[{'word':'대사',
                                     'start_sec':0.25,'end_sec':duration}]}]}
            with patch('backend.edit_learning.find_tool',return_value='ffmpeg'), \
                 patch('backend.edit_learning.transcribe_tracks',side_effect=recognize):
                rows=transcribe_learning_track('source.mkv',info,1,
                    {'stt_executable':['stt'],'stt_chunk_sec':5},root,extract)
            self.assertEqual(extracted,[(0,5,'0:a:1'),(5,5,'0:a:1'),(10,2,'0:a:1')])
            self.assertEqual([(r['start_sec'],r['end_sec']) for r in rows],[(0,5),(5,10),(10,12)])
            self.assertEqual([r['words'][0]['start_sec'] for r in rows],[0.25,5.25,10.25])
            self.assertTrue(all(r['track_index']==1 for r in rows))
            self.assertFalse((root/'selected-dialogue.flac').exists())

    def test_repeated_dialogue_returns_alternatives_instead_of_claiming_first_match(self):
        source = [{'start_sec': 0, 'end_sec': 2, 'text': '성공했다'},
                  {'start_sec': 20, 'end_sec': 22, 'text': '성공했다'}]
        rows = propose_alignment(source, [{'start_sec': 0, 'end_sec': 2, 'text': '성공했다'}])
        self.assertEqual([r['source_start_sec'] for r in rows], [0, 20])
        self.assertEqual([r['alternative_count'] for r in rows], [2, 2])
        self.assertEqual(len({r['alternative_group'] for r in rows}), 1)
        self.assertEqual(propose_alignment(source, [{'start_sec': 0, 'end_sec': 2, 'text': 'xyz'}]), [])

    def test_ambiguous_alternatives_cannot_both_be_approved(self):
        with tempfile.TemporaryDirectory() as directory:
            db = Database(Path(directory)/'db.sqlite3')
            manager = EditLearningManager(db, SettingsStore(Path(directory)/'settings.json'))
            try:
                with db.connect() as c:
                    c.execute('INSERT INTO edit_learning_jobs VALUES(?,?,?,?,?,?)', ('job','source','output','RUNNING','{}',''))
                rows = propose_alignment([{'start_sec': 0, 'end_sec': 2, 'text': '대사'},
                                          {'start_sec': 20, 'end_sec': 22, 'text': '대사'}],
                                         [{'start_sec': 0, 'end_sec': 2, 'text': '대사'}])
                manager._save('job', 'REVIEW_PENDING', {'source_duration_sec': 30, 'matches': rows})
                with self.assertRaisesRegex(ValueError, '하나만'):
                    manager.approve('job', [0, 1], '반응을 선택')
                manager.approve('job', [1], '나중에 한 대사를 선택')
            finally:
                manager.shutdown()

    def test_proposals_preserve_output_order_and_do_not_auto_approve(self):
        source = [{'start_sec':0,'end_sec':2,'text':'처음 상황'}, {'start_sec':20,'end_sec':23,'text':'마지막 반응'}]
        output = [{'start_sec':0,'end_sec':3,'text':'마지막 반응'}, {'start_sec':3,'end_sec':5,'text':'처음 상황'}]
        rows = propose_alignment(source, output)
        self.assertEqual([r['source_start_sec'] for r in rows], [20,0])
        self.assertEqual(rows[0]['similarity'], 1)
        self.assertNotIn('approved', rows[0])

    def test_only_human_reviewed_examples_enter_planning_input(self):
        with tempfile.TemporaryDirectory() as directory:
            db = Database(Path(directory,'db.sqlite3'))
            project = db.create_project({'file_path':'source.mkv','name':'test'})
            manager = EditLearningManager(db, SettingsStore(Path(directory,'settings.json')))
            try:
                with db.connect() as c:
                    c.execute('INSERT INTO edit_learning_jobs VALUES(?,?,?,?,?,?)', ('job','source','output','RUNNING','{}',''))
                result = {'source_duration_sec':30,'matches':[{'source_start_sec':20,'source_end_sec':23,'output_start_sec':0,'output_end_sec':3,'source_text':'반응','output_text':'반응','similarity':1}]}
                manager._save('job','REVIEW_PENDING',result)
                self.assertEqual(db.analysis_input(project['project_id'])['reviewed_editing_examples'], [])
                with self.assertRaises(ValueError):
                    manager.approve('job',[], '반응을 앞에')
                pair = manager.approve('job',[0], '반응을 앞에 배치')
                analysis = pair['selection_analysis']
                self.assertEqual(analysis['removed_segments'], [])
                self.assertEqual(analysis['alignment_scope'], 'partial_matches')
                self.assertTrue(analysis['unverified_source_segments'])
                self.assertNotIn('selection_ratio', analysis)
                examples = db.analysis_input(project['project_id'])['reviewed_editing_examples']
                self.assertEqual(examples[0]['instruction'], '반응을 앞에 배치')
                self.assertEqual(examples[0]['reviewed_matches'][0]['source_text'], '반응')
                self.assertEqual(examples[0]['alignment_scope'], 'partial_matches')
                self.assertNotIn('style_observations', examples[0])
                with self.assertRaises(ValueError):
                    manager.approve('job',[0], '중복 저장')
            finally:
                manager.shutdown()
