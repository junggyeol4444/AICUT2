import json
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from backend.database import Database
from backend.episode_edit_worker import edit_candidate
from backend.local_ai import apply_editing_style
from backend.pipeline import PipelineManager


class PendingRestyleTest(unittest.TestCase):
    def test_completed_video_is_not_overwritten_for_changed_style_even_if_cut_signature_matches(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);db=Database(root/'db')
            project=db.create_project({'file_path':'source.mp4'})['project_id']
            db.set_media_info(project,{'duration_sec':20,'audio_tracks':1})
            old={'name':'기존','render_settings':{'transition_sec':.2}}
            episode={'episode_id':'e','target_type':'LONG','timeline':[{'source_start_sec':1,'source_end_sec':3,
                'pacing_mode':'KEEP','scene_role':'상황'}], 'metadata':{'analysis_modality':'visual_only',
                'basic_edit_version':4,'edit_decisions':[{'action':'KEEP'}],'editorial_review':{'decision':'APPROVE'}}}
            with patch('backend.local_ai.chat',return_value={'music_ranges':[],'fade_in_cuts':[],
                                                           'fade_out_cuts':[],'zoom_cuts':[]}):
                apply_editing_style('model',{'episodes':[episode]},[],old)
            db.import_analysis(project,{'episodes':[episode]})
            output=root/'e.mp4';output.write_bytes(b'existing')
            db.set_render_status('e','COMPLETE',str(output));db.review_episode('e',True)
            before,cuts=db.get_episode('e'),db.get_timeline('e')
            options={'producer_executable':['python','--ollama-model','model'],
                     '_run_editing_context':({'name':'새 편집법'},[])}
            manager=PipelineManager(db)
            try:
                with self.assertRaisesRegex(ValueError,'별도 버전'):
                    manager._ensure_basic_edit(project,before,[],options,root,None,threading.Event())
                result=manager._ensure_basic_edit(project,before,[],{**options,'only_incomplete':True,
                    'render_output_directory':str(root)},root,None,threading.Event())
                self.assertTrue(result['_skip_completed_effect_replan'])
                self.assertEqual(db.get_episode('e'),before);self.assertEqual(db.get_timeline('e'),cuts)
                self.assertEqual(output.read_bytes(),b'existing')
            finally:manager.shutdown()

    def test_matching_effect_timeline_still_rejects_concurrent_review(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);db=Database(root/'db')
            project=db.create_project({'file_path':'source.mp4'})['project_id']
            db.set_media_info(project,{'duration_sec':20,'audio_tracks':1})
            old={'name':'기존','render_settings':{'transition_sec':.2}}
            episode={'episode_id':'e','target_type':'LONG','timeline':[{'source_start_sec':1,'source_end_sec':3,
                'pacing_mode':'KEEP','scene_role':'상황'}], 'metadata':{'analysis_modality':'visual_only',
                'basic_edit_version':4,'edit_decisions':[{'action':'KEEP'}],'editorial_review':{'decision':'APPROVE'}}}
            decision={'music_ranges':[],'fade_in_cuts':[],'fade_out_cuts':[],'zoom_cuts':[]}
            with patch('backend.local_ai.chat',return_value=decision):apply_editing_style('model',{'episodes':[episode]},[],old)
            db.import_analysis(project,{'episodes':[episode]});before=db.get_episode('e');cuts=db.get_timeline('e')
            manager=PipelineManager(db)
            def runner(command,**_kwargs):
                payload=json.loads(Path(command[command.index('--input')+1]).read_text(encoding='utf8'))
                result=edit_candidate(payload,'model');db.review_episode('e',True)
                Path(command[command.index('--output')+1]).write_text(json.dumps(result),encoding='utf8')
                return SimpleNamespace(returncode=0,stderr='')
            try:
                with self.assertRaisesRegex(ValueError,'검토 또는 컷이 변경'):
                    manager._ensure_basic_edit(project,before,[],{'producer_executable':['python','--ollama-model','model'],
                        '_run_editing_context':({'name':'새 편집법'},[])},root,runner,threading.Event())
                self.assertEqual(db.get_episode('e')['review_status'],'APPROVED')
                self.assertEqual(db.get_episode('e')['metadata'],before['metadata']);self.assertEqual(db.get_timeline('e'),cuts)
            finally:manager.shutdown()

    def test_initial_no_content_remains_normal_and_concurrent_review_is_preserved(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);db=Database(root/'db')
            project=db.create_project({'file_path':'source.mp4'})['project_id']
            db.set_media_info(project,{'duration_sec':20,'audio_tracks':1})
            episode={'episode_id':'e','target_type':'LONG','timeline':[{'source_start_sec':1,'source_end_sec':3,
                'pacing_mode':'KEEP','scene_role':'상황'}],'metadata':{'analysis_modality':'visual_only'}}
            db.import_analysis(project,{'episodes':[episode]});before=db.get_episode('e');cuts=db.get_timeline('e')
            manager=PipelineManager(db)
            def runner(command,**_kwargs):
                Path(command[command.index('--output')+1]).write_text(json.dumps({'decision':'NO_CONTENT','reason':'근거 없음'}),encoding='utf8')
                return SimpleNamespace(returncode=0,stderr='')
            try:
                def concurrent(command,**kwargs):
                    result=runner(command,**kwargs);db.review_episode('e',True);return result
                options={'producer_executable':['python','--ollama-model','model'],'_run_editing_context':(None,[])}
                with self.assertRaisesRegex(ValueError,'검토 또는 컷이 변경'):
                    manager._ensure_basic_edit(project,before,[],options,root,concurrent,threading.Event())
                self.assertEqual(db.get_episode('e')['review_status'],'APPROVED');self.assertEqual(db.get_timeline('e'),cuts)
                with db.connect() as connection:connection.execute("UPDATE episodes SET review_status='PENDING' WHERE episode_id='e'")
                result=manager._ensure_basic_edit(project,db.get_episode('e'),[],options,root,runner,threading.Event())
                self.assertIsNone(result);self.assertEqual(db.get_episode('e')['metadata']['basic_edit_rejection'],'근거 없음')
            finally:manager.shutdown()

    def test_selected_new_style_preserves_pending_video_and_detects_concurrent_review(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            db = Database(root / 'test.db')
            project = db.create_project({'file_path': 'source.mp4'})['project_id']
            db.set_media_info(project, {'duration_sec': 20, 'audio_tracks': 1, 'frame_rate': 30})
            old_style = {'name': '이전 편집법', 'render_settings': {'transition_sec': .2}}
            new_style = {'name': '새 편집법', 'render_settings': {'transition_sec': .3}}
            decision = {'music_ranges': [], 'fade_in_cuts': [], 'fade_out_cuts': [], 'zoom_cuts': []}
            episode = {'episode_id': 'e', 'target_type': 'LONG', 'timeline': [
                {'source_start_sec': 1, 'source_end_sec': 3, 'pacing_mode': 'KEEP', 'scene_role': '상황'},
                {'source_start_sec': 5, 'source_end_sec': 7, 'pacing_mode': 'KEEP', 'scene_role': '결과'}],
                'metadata': {'analysis_modality': 'visual_only', 'basic_edit_version': 4,
                             'edit_decisions': [{'action': 'KEEP'}], 'editorial_review': {'decision': 'APPROVE'}}}
            with patch('backend.local_ai.chat', return_value=decision):
                apply_editing_style('model', {'episodes': [episode]}, [], old_style, frame_rate=30)
            db.import_analysis(project, {'episodes': [episode]})
            db.apply_pacing_decisions(project, [{'episode_id': 'e', 'sequence_order': 1,
                                                 'pacing_mode': 'CUT', 'reason': '변경'}])
            options = {'producer_executable': ['python', '--ollama-model', 'model'],
                       '_run_editing_context': (new_style, [])}
            manager = PipelineManager(db)
            before, cuts = db.get_episode('e'), db.get_timeline('e')
            def runner(command, **_kwargs):
                payload = json.loads(Path(command[command.index('--input') + 1]).read_text(encoding='utf8'))
                self.assertEqual(payload['editing_style']['name'], '새 편집법')
                with patch('backend.local_ai.chat', return_value=decision):
                    result = edit_candidate(payload, 'model')
                Path(command[command.index('--output') + 1]).write_text(json.dumps(result), encoding='utf8')
                return SimpleNamespace(returncode=0, stderr='')
            try:
                def concurrent(command, **kwargs):
                    result = runner(command, **kwargs)
                    db.review_episode('e', True)
                    return result
                with self.assertRaisesRegex(ValueError, '검토 또는 컷이 변경'):
                    manager._ensure_basic_edit(project, before, [], options, root, concurrent,
                                               threading.Event(), frame_rate=30)
                self.assertEqual(db.get_timeline('e'), cuts)
                self.assertEqual(db.get_episode('e')['metadata'], before['metadata'])
                with db.connect() as connection:
                    connection.execute("UPDATE episodes SET review_status='PENDING' WHERE episode_id='e'")
                # The render path uses list_episodes, which does not include
                # the file_path joined by get_episode.
                pending = db.list_episodes(project)[0]
                result = manager._ensure_basic_edit(project, pending, [], options, root, runner,
                                                    threading.Event(), frame_rate=30)
                self.assertEqual(result['metadata']['style_name'], '새 편집법')
                self.assertEqual(result['metadata']['previous_timeline'], cuts)
                self.assertEqual(result['review_status'], 'PENDING')
                self.assertIsNone(result['output_mp4_path'])
            finally:
                manager.shutdown()

    def test_no_content_does_not_reject_a_previously_planned_video(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            db = Database(root / 'test.db')
            project = db.create_project({'file_path': 'source.mp4'})['project_id']
            db.set_media_info(project, {'duration_sec': 20, 'audio_tracks': 1})
            episode = {'episode_id': 'e', 'target_type': 'LONG', 'timeline': [
                {'source_start_sec': 1, 'source_end_sec': 3, 'pacing_mode': 'KEEP', 'scene_role': '상황'}],
                'metadata': {'analysis_modality': 'visual_only', 'editorial_review': {'decision': 'APPROVE'},
                             'editing_style_signature': 'old', 'style_edit_plan': {'music_cues': []}}}
            db.import_analysis(project, {'episodes': [episode]})
            before, cuts = db.get_episode('e'), db.get_timeline('e')
            manager = PipelineManager(db)
            def runner(command, **_kwargs):
                Path(command[command.index('--output') + 1]).write_text(
                    json.dumps({'decision': 'NO_CONTENT', 'reason': '확인 필요'}), encoding='utf8')
                return SimpleNamespace(returncode=0, stderr='')
            try:
                with self.assertRaisesRegex(ValueError, '기존 편집을 보존'):
                    manager._ensure_basic_edit(project, before, [],
                        {'producer_executable': ['python', '--ollama-model', 'model'],
                         '_run_editing_context': ({'name': '새 편집법'}, [])}, root, runner, threading.Event())
                self.assertEqual(db.get_episode('e'), before)
                self.assertEqual(db.get_timeline('e'), cuts)
            finally:
                manager.shutdown()


if __name__ == '__main__':
    unittest.main()
