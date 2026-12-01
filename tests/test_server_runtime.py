import os
import subprocess
import sys
import tempfile
import unittest
import json
from unittest.mock import patch
from pathlib import Path

from backend.server import create_runtime


class ServerRuntimeTest(unittest.TestCase):
    def test_package_endpoint_preserves_story_and_reedit_evidence(self):
        from unittest.mock import Mock
        from types import SimpleNamespace
        from backend.server import ApiHandler
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);runtime=create_runtime({'AICUT_DB':str(root/'test.db')})
            try:
                pid=runtime.database.create_project({'file_path':'source.mp4'})['project_id']
                runtime.database.set_media_info(pid,{'duration_sec':5000,'width':100,'height':100,'audio_tracks':0})
                manifest=json.loads((Path(__file__).parent/'fixtures'/'analysis-manifest.json').read_text(encoding='utf-8'))
                runtime.database.import_analysis(pid,manifest)
                original=manifest['episodes'][0];original['metadata']['story_evidence']='원본 이야기'
                runtime.database.replace_episode_edit(original['episode_id'],original)
                handler=object.__new__(ApiHandler);handler.server=SimpleNamespace(runtime=runtime)
                handler.path=f"/api/episodes/{original['episode_id']}/package";handler.headers={}
                handler.body=Mock(return_value={'execute':True,'output_directory':str(root/'metadata'),
                    'metadata':{'title_options':['첫째','둘째','셋째'],'description':'설명','tags':[],
                                'chapters':[],'story_evidence':'덮어쓰기'}})
                handler.json=Mock();handler.log_error=Mock()
                handler.do_POST()
                metadata=runtime.database.get_episode(original['episode_id'])['metadata']
                self.assertEqual(metadata['story_evidence'],'원본 이야기')
                self.assertIn('previous_timeline',metadata)
                self.assertEqual(metadata['title_options'],['첫째','둘째','셋째'])
            finally:runtime.shutdown()

    def test_project_events_endpoint_exposes_separate_source_mentions(self):
        from unittest.mock import Mock
        from types import SimpleNamespace
        from backend.server import ApiHandler
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);runtime=create_runtime({'AICUT_DB':str(root/'test.db')})
            try:
                pid=runtime.database.create_project({'file_path':'source.mp4'})['project_id']
                runtime.database.set_media_info(pid,{'duration_sec':100,'width':100,'height':100,'audio_tracks':0})
                runtime.database.import_analysis(pid,{'events':[{'event_id':'event','summary':'소리 후보',
                    'mentions':[{'start_sec':1,'end_sec':2,'role':'트랙 1'},
                                {'start_sec':90,'end_sec':92,'role':'트랙 1'}]}]})
                handler=object.__new__(ApiHandler);handler.server=SimpleNamespace(runtime=runtime)
                handler.path=f'/api/projects/{pid}/events';handler.headers={};handler.json=Mock();handler.log_error=Mock()
                handler.do_GET()
                events=handler.json.call_args.args[0]
                self.assertEqual([(m['start_sec'],m['end_sec']) for m in events[0]['mentions']],[(1,2),(90,92)])
            finally:runtime.shutdown()
    def test_source_audio_uses_only_measured_project_metadata(self):
        from backend.server import source_audio_from_project
        self.assertFalse(source_audio_from_project({'media_info_json':'{"audio_tracks":0}'}))
        self.assertTrue(source_audio_from_project({'media_info_json':'{"audio_tracks":2}'}))
        for raw in ('{}', '{bad', '{"audio_tracks":true}', '{"audio_tracks":-1}', '[]'):
            with self.subTest(raw=raw), self.assertRaisesRegex(ValueError,'오디오 정보를 확인'):
                source_audio_from_project({'media_info_json':raw})

    def test_pending_learning_export_failure_allows_startup_and_retry(self):
        from backend.database import Database
        from backend.edit_learning import EditLearningManager
        from backend.environment import SettingsStore
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'runtime.db';db=Database(path)
            with db.connect() as c:
                c.execute('INSERT INTO edit_learning_jobs VALUES(?,?,?,?,?,?)',
                    ('job','source','output','REVIEW_PENDING',json.dumps({'source_duration_sec':20,'matches':[]}),''))
            manager=EditLearningManager(db,SettingsStore(Path(directory)/'settings.json'))
            try:
                with patch('backend.edit_learning.export_style_library',side_effect=OSError('file locked')):
                    with self.assertRaisesRegex(RuntimeError,'저장됐지만'):
                        manager.approve('job',[],'참고',{'name':'내 편집법','category':'게임'})
                pair_id=manager.list()[0]['result']['pair_id']
            finally:manager.shutdown()
            with patch('backend.editing_styles.export_style_library',side_effect=OSError('file locked')):
                runtime=create_runtime({'AICUT_DB':str(path),'AICUT_BACKUP_DIR':str(Path(directory)/'backups')})
            try:
                self.assertTrue(runtime.edit_learning.list()[0]['result']['style_export_pending'])
                pair=runtime.edit_learning.approve('job',None,None)
                self.assertEqual(pair['pair_id'],pair_id)
                self.assertEqual(len(runtime.database.list_source_output_pairs()),1)
                self.assertFalse(runtime.edit_learning.list()[0]['result']['style_export_pending'])
                self.assertTrue((Path(directory)/'editing-styles.json').is_file())
            finally:runtime.shutdown()

    def test_unrelated_library_export_failure_still_fails_startup(self):
        with tempfile.TemporaryDirectory() as directory, \
             patch('backend.editing_styles.export_style_library',side_effect=OSError('file locked')):
            with self.assertRaisesRegex(OSError,'file locked'):
                create_runtime({'AICUT_DB':str(Path(directory)/'runtime.db')})

    def test_importing_server_has_no_database_or_configuration_side_effects(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "must-not-exist.db"
            environment = {
                **os.environ,
                "AICUT_DB": str(database),
                "AICUT_MAX_REQUEST_BYTES": "0",
            }
            result = subprocess.run(
                [sys.executable, "-c", "import backend.server"],
                cwd=Path(__file__).resolve().parents[1], env=environment,
                capture_output=True, text=True,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertFalse(database.exists())

    def test_runtime_factory_validates_configuration_before_creating_database(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "must-not-exist.db"
            with self.assertRaisesRegex(ValueError, "0보다 커야"):
                create_runtime({"AICUT_DB": str(database), "AICUT_MAX_REQUEST_BYTES": "0"})
            self.assertFalse(database.exists())

    def test_runtime_factory_uses_injected_environment(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "runtime.db"
            runtime = create_runtime({
                "AICUT_DB": str(database),
                "AICUT_BACKUP_DIR": str(Path(directory) / "backups"),
                "AICUT_API_KEY": "runtime-secret",
                "YOUTUBE_ACCESS_TOKEN": "youtube-secret",
            })
            try:
                self.assertEqual(runtime.database.path, str(database))
                self.assertTrue(runtime.auth.enabled)
                self.assertEqual(runtime.max_request_bytes, 1024 * 1024)
                self.assertEqual(runtime.uploads.client.access_token, "youtube-secret")
            finally:
                runtime.shutdown()


if __name__ == "__main__":
    unittest.main()
