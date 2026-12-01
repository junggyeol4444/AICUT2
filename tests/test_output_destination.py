import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from backend.server import ApiHandler, create_runtime


class OutputDestinationTest(unittest.TestCase):
    def test_user_workspace_and_sound_choice_reach_accepted_project_job(self):
        from backend.environment import DEFAULTS
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);runtime=create_runtime({'AICUT_DB':str(root/'test.db')})
            runtime.pipeline.submit=Mock(return_value=True)
            try:
                pid=runtime.database.create_project({'file_path':str(root/'source.mkv')})['project_id']
                handler=object.__new__(ApiHandler);handler.server=SimpleNamespace(runtime=runtime)
                handler.path=f'/api/projects/{pid}/run';handler.headers={};handler.json=Mock();handler.log_error=Mock()
                options={'render':True,'render_output_directory':str(root),'analysis_workspace_directory':str(root),
                         'broadcast_audio_analysis':True,'broadcast_audio_download':False,'broadcast_audio_window_sec':5}
                handler.body=lambda:{'options':options}
                settings={**DEFAULTS,'python_executable':'python-test','model_download_directory':str(root)}
                with patch.object(runtime.settings,'load',return_value=settings):handler.do_POST()
                self.assertEqual(handler.json.call_args.args[1],202)
                accepted=runtime.pipeline.submit.call_args.kwargs['options']
                self.assertEqual(accepted['analysis_workspace_directory'],str(root))
                self.assertTrue(accepted['audio_analysis'])
                self.assertNotIn('--allow-download',accepted['audio_executable'])
                options['analysis_workspace_directory']=str(root/'missing')
                handler.json.reset_mock();runtime.pipeline.submit.reset_mock()
                with patch.object(runtime.settings,'load',return_value=settings):handler.do_POST()
                self.assertEqual(handler.json.call_args.args[1],400)
                runtime.pipeline.submit.assert_not_called()
            finally:runtime.shutdown()

    def test_embedded_production_rejects_missing_folder_before_source_analysis(self):
        from backend.database import Database
        from backend.pipeline import PipelineManager
        with tempfile.TemporaryDirectory() as directory:
            db=Database(Path(directory)/'test.db')
            project=db.create_project({'file_path':'source.mp4'})
            probe=Mock()
            manager=PipelineManager(db,probe=probe)
            try:
                result=manager.run_sync(project['project_id'],options={'render':True})
                self.assertTrue(result['failed'])
                self.assertIn('폴더를 선택',db.get_project(project['project_id'])['error_message'])
                probe.assert_not_called()
            finally:
                manager.shutdown()

    def test_saved_destination_is_validated_before_submit_and_invalid_changes_are_not_saved(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            runtime = create_runtime({'AICUT_DB': str(root/'test.db')})
            runtime.pipeline.submit = Mock(return_value=True)
            try:
                pid = runtime.database.create_project({'file_path': str(root/'source.mkv')})['project_id']
                handler = object.__new__(ApiHandler)
                handler.server = SimpleNamespace(runtime=runtime)
                handler.path = f'/api/projects/{pid}/run'
                handler.headers = {}
                handler.json = Mock()
                handler.log_error = Mock()
                def request(options):
                    handler.body = lambda: {'render_only': True, 'options': options}
                    handler.json.reset_mock()
                    runtime.pipeline.submit.reset_mock()
                    handler.do_POST()
                    return handler.json.call_args.args

                for value in (None, '', 'relative-folder', str(root/'missing'), 12):
                    with self.subTest(destination=value):
                        runtime.database.run_options(pid, {'render_output_directory': value})
                        response, status = request({})
                        self.assertEqual(status, 400)
                        runtime.pipeline.submit.assert_not_called()

                runtime.database.run_options(pid, {'render_output_directory': str(root)})
                self.assertEqual(request({})[1], 202)
                self.assertEqual(runtime.pipeline.submit.call_args.kwargs['options']['render_output_directory'], str(root))

                with patch('backend.output_destination.tempfile.TemporaryFile', side_effect=PermissionError('denied')):
                    response, status = request({})
                    self.assertEqual(status, 400)
                    self.assertIn('쓸 수 없습니다', response['message'])
                    runtime.pipeline.submit.assert_not_called()

                self.assertEqual(request({'render_output_directory': ''})[1], 400)
                self.assertEqual(runtime.database.run_options(pid)['render_output_directory'], str(root))
                selected = root/'사용자 선택'; selected.mkdir()
                self.assertEqual(request({'render_output_directory': str(selected)})[1], 202)
                self.assertEqual(runtime.pipeline.submit.call_args.kwargs['options']['render_output_directory'], str(selected))
                # The mocked executor does not start the accepted job. Persistent
                # options are written by the job, never by an unaccepted request.
                self.assertEqual(runtime.database.run_options(pid)['render_output_directory'], str(root))
                self.assertEqual(request({'editing_style_id':'selected-style','editing_style_snapshot':None})[1],202)
                self.assertEqual(runtime.pipeline.submit.call_args.kwargs['options']['editing_style_id'],'selected-style')
                self.assertIsNone(runtime.database.get_project(pid)['editing_style_id'])
            finally:
                runtime.shutdown()

    def test_rejected_or_invalid_run_cannot_change_an_active_style(self):
        import threading
        from backend.editing_styles import save_style
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            runtime=create_runtime({'AICUT_DB':str(root/'test.db'),'AICUT_BACKUP_DIR':str(root/'backups')})
            started=threading.Event();release=threading.Event()
            try:
                pid=runtime.database.create_project({'file_path':str(root/'source.mkv')})['project_id']
                local_pair=runtime.database.save_source_output_pair('local-source','local-output',
                    {'human_reviewed':True,'editing_instruction':'채널 A 편집'})
                youtube_pair=runtime.database.save_source_output_pair('https://youtube.example/source','https://youtube.example/output',
                    {'human_reviewed':True,'editing_instruction':'채널 B 편집'})
                first=save_style(runtime.database,{'name':'원본·로컬 예시','category':'채널 A','pair_id':local_pair['pair_id']})
                second=save_style(runtime.database,{'name':'유튜브 예시','category':'채널 B','pair_id':youtube_pair['pair_id']})
                def probe(_path):
                    started.set()
                    if not release.wait(timeout=10):raise RuntimeError('test timed out')
                    return SimpleNamespace(to_dict=lambda:{'duration_sec':10,'width':1920,'height':1080,'audio_tracks':0})
                runtime.pipeline.probe=probe
                handler=object.__new__(ApiHandler)
                handler.server=SimpleNamespace(runtime=runtime)
                handler.path=f'/api/projects/{pid}/run';handler.headers={}
                handler.json=Mock();handler.log_error=Mock()
                def request(style_id):
                    handler.body=lambda:{'options':{'editing_style_id':style_id}}
                    handler.json.reset_mock();handler.do_POST()
                    return handler.json.call_args.args
                self.assertEqual(request(first['style_id'])[1],202)
                self.assertEqual(runtime.database.run_options(pid)['editing_style_id'],first['style_id'])
                self.assertTrue(started.wait(timeout=10))
                self.assertEqual(runtime.database.run_options(pid)['editing_style_id'],first['style_id'])
                self.assertEqual(request(second['style_id'])[1],409)
                self.assertEqual(runtime.database.run_options(pid)['editing_style_id'],first['style_id'])
                self.assertEqual([item['instruction'] for item in runtime.database.analysis_input(pid)['reviewed_editing_examples']],
                                 ['채널 A 편집'])
                with patch('backend.server.production_options',side_effect=ValueError('환경 설정 오류')):
                    self.assertEqual(request(second['style_id'])[1],400)
                self.assertEqual(runtime.database.run_options(pid)['editing_style_id'],first['style_id'])
            finally:
                release.set()
                runtime.shutdown()
