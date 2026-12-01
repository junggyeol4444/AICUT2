import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock

from backend.pipeline import PipelineManager


class RenderContinuationTest(unittest.TestCase):
    def test_pacing_cut_replans_only_effects_and_preserves_user_state(self):
        from backend.database import Database
        from backend.local_ai import apply_editing_style
        from backend.episode_edit_worker import edit_candidate
        from types import SimpleNamespace
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory); db=Database(root/'db')
            project=db.create_project({'file_path':str(root/'source.mp4')})['project_id']
            db.set_media_info(project,{'duration_sec':20,'audio_tracks':1,'frame_rate':30})
            style={'name':'선택한 편집법','render_settings':{'transition_sec':.2}}
            episode={'episode_id':'e','target_type':'LONG','timeline':[
                {'source_start_sec':1,'source_end_sec':3,'pacing_mode':'KEEP','scene_role':'준비'},
                {'source_start_sec':5,'source_end_sec':7,'pacing_mode':'KEEP','scene_role':'결과'}],
                'metadata':{'title':'주제','basic_edit_version':4,'edit_decisions':[{'action':'KEEP'}],
                            'editorial_review':{'decision':'APPROVE'}}}
            answer={'music_ranges':[],'fade_in_cuts':[1],'fade_out_cuts':[],'zoom_cuts':[]}
            with patch('backend.local_ai.chat',return_value=answer):
                apply_editing_style('model',{'episodes':[episode]},[],style,frame_rate=30)
            db.import_analysis(project,{'episodes':[episode]})
            db.apply_pacing_decisions(project,[{'episode_id':'e','sequence_order':1,'pacing_mode':'CUT','reason':'변경'}])
            before=db.get_episode('e');cuts=db.get_timeline('e')
            runner_calls=[]
            def runner(command,**kwargs):
                payload=json.loads(Path(command[command.index('--input')+1]).read_text(encoding='utf8'))
                self.assertIn('effects_only_episode',payload)
                runner_calls.append(payload)
                with patch('backend.local_ai.chat',return_value={**answer,'fade_in_cuts':[0]}):
                    result=edit_candidate(payload,'model')
                Path(command[command.index('--output')+1]).write_text(json.dumps(result),encoding='utf8')
                return SimpleNamespace(returncode=0,stderr='')
            outputs=[]
            def fake_render(plan,**kwargs):
                outputs.append(plan);Path(plan.output_path).write_bytes(b'fake output')
                return {'output_path':plan.output_path}
            manager=PipelineManager(db,render_episode=fake_render)
            manager._hash_context.value='source';manager._retry_context.value={}
            try:
                options={'producer_executable':['python','--ollama-model','model'],
                         '_run_editing_context':(style,[])}
                result=manager._ensure_basic_edit(project,before,[],options,root,runner,threading.Event(),frame_rate=30)
                self.assertEqual(db.get_timeline('e'),cuts)
                self.assertEqual(result['metadata']['style_edit_plan']['transitions'][0]['cut_index'],0)
                self.assertTrue(result['metadata']['style_effect_plan_pending_render'])
                self.assertEqual((result['review_status'],result['render_status'],result['output_mp4_path']),
                                 (before['review_status'],before['render_status'],before['output_mp4_path']))
                self.assertEqual(len(runner_calls),1)
                saved=manager._render_project(project,{'file_path':str(root/'source.mp4')},
                    {'audio_tracks':1,'frame_rate':30},{**options,'ensure_basic_edit':True,
                    'basic_subtitles':False,'render_output_directory':str(root)},root,runner,threading.Event(),False,{})
                self.assertEqual(saved['saved'],1)
                self.assertEqual(outputs[0].transitions[0]['cut_index'],0)
                self.assertNotIn('style_effect_plan_pending_render',db.get_episode('e')['metadata'])
            finally:manager.shutdown()

    def test_pacing_effect_replan_preserves_failure_concurrent_edit_and_finished_video(self):
        from backend.database import Database
        from backend.local_ai import apply_editing_style
        from backend.episode_edit_worker import edit_candidate
        from types import SimpleNamespace
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);db=Database(root/'db')
            project=db.create_project({'file_path':'source.mp4'})['project_id']
            db.set_media_info(project,{'duration_sec':20,'audio_tracks':1,'frame_rate':30})
            style={'name':'편집법','render_settings':{'transition_sec':.2}}
            episode={'episode_id':'e','target_type':'LONG','timeline':[
                {'source_start_sec':1,'source_end_sec':3,'pacing_mode':'KEEP','scene_role':'준비'},
                {'source_start_sec':5,'source_end_sec':7,'pacing_mode':'KEEP','scene_role':'결과'}],
                'metadata':{'basic_edit_version':4,'edit_decisions':[{'action':'KEEP'}],
                            'editorial_review':{'decision':'APPROVE'}}}
            answer={'music_ranges':[],'fade_in_cuts':[0],'fade_out_cuts':[],'zoom_cuts':[]}
            with patch('backend.local_ai.chat',return_value=answer):
                apply_editing_style('model',{'episodes':[episode]},[],style,frame_rate=30)
            db.import_analysis(project,{'episodes':[episode]})
            db.apply_pacing_decisions(project,[{'episode_id':'e','sequence_order':1,'pacing_mode':'CUT','reason':'변경'}])
            manager=PipelineManager(db)
            options={'producer_executable':['python','--ollama-model','model'],'_run_editing_context':(style,[])}
            before=db.get_episode('e');before_cuts=db.get_timeline('e')
            try:
                failed=Mock(return_value=SimpleNamespace(returncode=1,stderr='모델 실패'))
                with self.assertRaisesRegex(ValueError,'모델 실패'):
                    manager._ensure_basic_edit(project,before,[],options,root,failed,threading.Event(),frame_rate=30)
                self.assertEqual(db.get_episode('e'),before);self.assertEqual(db.get_timeline('e'),before_cuts)
                def concurrent(command,**kwargs):
                    payload=json.loads(Path(command[command.index('--input')+1]).read_text(encoding='utf8'))
                    with patch('backend.local_ai.chat',return_value=answer):result=edit_candidate(payload,'model')
                    db.review_episode('e',True)
                    Path(command[command.index('--output')+1]).write_text(json.dumps(result),encoding='utf8')
                    return SimpleNamespace(returncode=0,stderr='')
                with self.assertRaisesRegex(ValueError,'검토가 변경'):
                    manager._ensure_basic_edit(project,before,[],options,root,concurrent,threading.Event(),frame_rate=30)
                self.assertEqual(db.get_timeline('e'),before_cuts)
                self.assertEqual(db.get_episode('e')['metadata'],before['metadata'])
                output=root/'e.mp4';output.write_bytes(b'existing user output')
                db.set_render_status('e','COMPLETE',str(output))
                completed=db.get_episode('e');never=Mock()
                with self.assertRaisesRegex(ValueError,'기존 영상과 검토'):
                    manager._ensure_basic_edit(project,completed,[],options,root,never,threading.Event(),frame_rate=30)
                skipped=manager._ensure_basic_edit(project,completed,[],{**options,'only_incomplete':True,
                    'render_output_directory':str(root)},root,never,threading.Event(),frame_rate=30)
                self.assertTrue(skipped['_skip_completed_effect_replan']);never.assert_not_called()
                outcome=manager._render_project(project,{'file_path':'source.mp4'},
                    {'audio_tracks':1,'frame_rate':30},{**options,'only_incomplete':True,
                    'render_output_directory':str(root)},root,never,threading.Event(),False,{})
                self.assertEqual(outcome['saved'],1)
                never.assert_not_called()
                self.assertEqual(output.read_bytes(),b'existing user output')
                self.assertEqual(db.get_episode('e'),completed)
            finally:manager.shutdown()

    def test_mixed_restyle_preserves_story_and_reapplies_subtitles_and_effects(self):
        from backend.database import Database
        from backend.episode_edit_worker import edit_candidate
        from unittest.mock import patch
        from types import SimpleNamespace
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory); db=Database(root/'db')
            project=db.create_project({'file_path':str(root/'source.mp4')})['project_id']
            db.set_media_info(project,{'duration_sec':90,'audio_tracks':1})
            timeline=[{'source_start_sec':50,'source_end_sec':52,'pacing_mode':'KEEP','scene_role':'설명'},
                      {'source_start_sec':3,'source_end_sec':5,'pacing_mode':'KEEP','scene_role':'화면'},
                      {'source_start_sec':80,'source_end_sec':82,'pacing_mode':'KEEP','scene_role':'결과'}]
            frames=[{'source_time_sec':3,'visible':'시작 상태','uncertain':''},
                    {'source_time_sec':5,'visible':'끝 상태','uncertain':''}]
            metadata={'title':'주제','composition_mode':'longform','basic_edit_version':4,
                'edit_decisions':[{'action':'KEEP'}],'editorial_review':{'decision':'APPROVE'},
                'mixed_visual_review':{'decision':'APPROVE','reason':'연결 확인'},
                'mixed_visual_insertions':[{'candidate_id':'c','start_sec':3,'end_sec':5}],
                'mixed_timeline':[{'kind':kind,'source_start_sec':cut['source_start_sec'],
                                   'source_end_sec':cut['source_end_sec']} for kind,cut in
                                  zip(('speech','visual','speech'),timeline)],
                'visual_evidence':frames}
            db.import_analysis(project,{'episodes':[{'episode_id':'mixed','target_type':'LONG',
                'timeline':timeline,'metadata':metadata}]})
            db.replace_transcript(project,[{'track_index':0,'start_sec':50,'end_sec':52,'speaker_tag':'A',
                'text':'설명','confidence':None,'words':[]},{'track_index':0,'start_sec':80,'end_sec':82,
                'speaker_tag':'A','text':'결과','confidence':None,'words':[]}])
            style={'name':'학습 편집법','rules':{'pacing':'대화 흐름'},'render_settings':{'transition_sec':0.2},
                   'subtitle_style':{'font_name':'확인한 글꼴','font_size':50}}
            outputs=[]
            def runner(command,**_kwargs):
                request=json.loads(Path(command[command.index('--input')+1]).read_text(encoding='utf-8'))
                self.assertIn('mixed_episode',request)
                edited=edit_candidate(request,'model')
                Path(command[command.index('--output')+1]).write_text(json.dumps(edited,ensure_ascii=False),encoding='utf-8')
                return SimpleNamespace(returncode=0,stderr='')
            def fake_render(plan,**_kwargs):
                outputs.append(plan); Path(plan.output_path).write_bytes(b'fixture')
                return {'output_path':plan.output_path}
            manager=PipelineManager(db,render_episode=fake_render)
            manager._hash_context.value='source'; manager._retry_context.value={}
            subtitle=root/'style.ass'; subtitle.write_text('fixture',encoding='utf-8')
            manager._generate_subtitles=Mock(return_value={'path':str(subtitle),'cue_count':1})
            try:
                with patch('backend.local_ai.chat',return_value={'music_ranges':[],
                    'fade_in_cuts':[1],'fade_out_cuts':[],'zoom_cuts':[]}):
                    result=manager._render_project(project,{'file_path':str(root/'source.mp4')},{'audio_tracks':1},
                        {'ensure_basic_edit':True,'producer_executable':['python','--ollama-model','model'],
                         '_run_editing_context':(style,[]),'subtitle_style':style['subtitle_style'],
                         'render_output_directory':str(root)},root,runner,threading.Event(),False,{})
                self.assertEqual(result['saved'],1)
                self.assertEqual([(cut['source_start_sec'],cut['source_end_sec']) for cut in db.get_timeline('mixed')],
                                 [(50,52),(3,5),(80,82)])
                saved=db.get_episode('mixed')['metadata']
                self.assertIs(saved['mixed_style_reapply']['composition_replanned'],False)
                self.assertEqual(saved['visual_evidence'],frames)
                self.assertEqual(saved['style_edit_plan']['transitions'][0]['cut_index'],1)
                self.assertEqual(manager._generate_subtitles.call_args.args[2],style['subtitle_style'])
                self.assertEqual(outputs[0].transitions[0]['cut_index'],1)
            finally:manager.shutdown()

    def test_mixed_restyle_rejects_inconsistent_visual_history_without_replacement(self):
        with tempfile.TemporaryDirectory() as directory:
            db=Mock();db.get_timeline.return_value=[{'source_start_sec':1,'source_end_sec':2,'pacing_mode':'KEEP'}]
            manager=PipelineManager(db);runner=Mock()
            metadata={'mixed_visual_insertions':[{'start_sec':3,'end_sec':4}],
                      'mixed_visual_review':{'decision':'APPROVE'},
                      'mixed_timeline':[{'kind':'visual','source_start_sec':3,'source_end_sec':4}]}
            try:
                with self.assertRaisesRegex(ValueError,'순서가 검토 기록과 다릅니다'):
                    manager._ensure_basic_edit('p',{'episode_id':'e','metadata':metadata},[],
                        {'producer_executable':['python','--ollama-model','model'],
                         '_run_editing_context':({'rules':{}},[])},Path(directory),runner,threading.Event())
                runner.assert_not_called();db.replace_episode_edit.assert_not_called()
            finally:manager.shutdown()

    def test_visual_only_restyle_keeps_required_episode_fields_when_saving(self):
        from backend.database import Database
        from backend.episode_edit_worker import edit_candidate
        from unittest.mock import patch
        from types import SimpleNamespace
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);db=Database(root/'db')
            project=db.create_project({'file_path':str(root/'source.mp4')})['project_id']
            db.set_media_info(project,{'duration_sec':10,'audio_tracks':0})
            db.import_analysis(project,{'episodes':[{'episode_id':'visual','target_type':'LONG',
                'planned_duration_sec':2,'timeline':[{'source_start_sec':1,'source_end_sec':3,
                    'pacing_mode':'KEEP','scene_role':'화면'}],
                'metadata':{'analysis_modality':'visual_only','editorial_review':{'decision':'APPROVE'}}}]})
            def runner(command,**_kwargs):
                request=json.loads(Path(command[command.index('--input')+1]).read_text(encoding='utf-8'))
                result=edit_candidate(request,'model')
                Path(command[command.index('--output')+1]).write_text(json.dumps(result),encoding='utf-8')
                return SimpleNamespace(returncode=0,stderr='')
            manager=PipelineManager(db)
            try:
                with patch('backend.local_ai.chat',return_value={'music_ranges':[],
                    'fade_in_cuts':[0],'fade_out_cuts':[],'zoom_cuts':[]}):
                    result=manager._ensure_basic_edit(project,db.get_episode('visual'),[],
                        {'producer_executable':['python','--ollama-model','model'],
                         '_run_editing_context':({'name':'편집법','render_settings':{'transition_sec':0.2}},[])},
                         root,runner,threading.Event())
                self.assertEqual(result['target_type'],'LONG')
                self.assertEqual(result['planned_duration_sec'],2)
                self.assertEqual(result['metadata']['style_edit_plan']['transitions'][0]['cut_index'],0)
            finally:manager.shutdown()

    def test_save_resume_uses_output_inputs_and_respects_changed_destination(self):
        from backend.database import Database
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory); first=root/'first'; second=root/'second'
            first.mkdir();second.mkdir()
            source=root/'source.mkv';source.write_bytes(b'fixture source, not video')
            db=Database(root/'test.db')
            project=db.create_project({'file_path':str(source)})['project_id']
            db.set_media_info(project,{'duration_sec':10,'audio_tracks':0,'frame_rate':30})
            db.import_analysis(project,{'episodes':[{'episode_id':'e','target_type':'LONG','timeline':[
                {'source_start_sec':1,'source_end_sec':3,'pacing_mode':'KEEP','scene_role':'설명'}]}]})
            def save(plan,**kwargs):
                Path(plan.output_path).write_bytes(b'fake renderer output')
                return {'output_path':plan.output_path}
            renderer=Mock(side_effect=save)
            manager=PipelineManager(db,render_episode=renderer)
            try:
                def run(folder,**options):
                    state=manager.run_sync(project,options={'render_only':True,
                        'render_output_directory':str(folder),**options})
                    self.assertFalse(state['failed'],db.get_project(project).get('error_message'))
                run(first)
                self.assertEqual(renderer.call_count,1)
                db.review_episode('e',True)
                run(first,only_incomplete=True)
                self.assertEqual(renderer.call_count,1)
                self.assertEqual(db.get_episode('e')['review_status'],'APPROVED')
                run(first,only_incomplete=True,render_width=1280)
                self.assertEqual(renderer.call_count,2)
                self.assertEqual(db.get_episode('e')['review_status'],'PENDING')
                run(second,only_incomplete=True,render_width=1280)
                self.assertEqual(renderer.call_count,3)
                self.assertEqual(Path(db.get_episode('e')['output_mp4_path']),second/'e.mp4')
                self.assertTrue((first/'e.mp4').is_file())
            finally:
                manager.shutdown()

    def test_changed_selected_style_reenters_editing_with_longform_context(self):
        from backend.local_ai import editing_style_signature
        from types import SimpleNamespace
        from unittest.mock import patch
        style={'name':'선택 편집법','category':'게임','rules':{'pacing':'준비 유지'}}
        episode={'episode_id':'e','target_type':'LONG','metadata':{
            'title':'주제','required_context':'준비에서 결과까지','composition_mode':'longform','basic_edit_version':4,
            'visual_evidence':[{'source_time_sec':21,'visible':'준비 화면','uncertain':''}],
            'edit_decisions':[{'action':'KEEP'}],'editorial_review':{'decision':'APPROVE'},
            'editing_style_signature':editing_style_signature(style),
            'chapter_plan':[{'evidence_id':'e0','summary':'준비','ranges':[{'first':0,'last':0}]},
                            {'evidence_id':'e1','summary':'결과','ranges':[{'first':1,'last':1}]}]}}
        rows=[{'start_sec':20,'end_sec':22,'text':'준비'},{'start_sec':90,'end_sec':92,'text':'결과'}]
        cuts=[{'source_start_sec':r['start_sec'],'source_end_sec':r['end_sec'],'pacing_mode':'KEEP'} for r in rows]
        with tempfile.TemporaryDirectory() as directory:
            db=Mock();db.pipeline_steps.return_value=[];db.get_timeline.return_value=cuts
            db.reviewed_editing_examples.return_value=[]
            manager=PipelineManager(db)
            def worker(command,**kwargs):
                payload=json.loads(Path(command[command.index('--input')+1]).read_text(encoding='utf-8'))
                self.assertEqual(payload['editing_style']['rules'],{'pacing':'설명과 결과 모두 유지'})
                self.assertEqual(payload['composition_mode'],'longform')
                self.assertEqual(payload['context'],'준비에서 결과까지')
                self.assertEqual(len(payload['chapter_plan']),2)
                self.assertEqual(payload['visual_evidence'],episode['metadata']['visual_evidence'])
                self.assertEqual(payload['reviewed_editing_examples'],db.reviewed_editing_examples.return_value)
                Path(command[command.index('--output')+1]).write_text(json.dumps({
                    'decision':'EDITED','episode':{'timeline':cuts}}),encoding='utf-8')
                return SimpleNamespace(returncode=0,stderr='')
            runner=Mock(side_effect=worker)
            try:
                with patch('backend.editing_styles.selected_style',return_value=style):
                    self.assertIs(manager._ensure_basic_edit('p',episode,rows,{},Path(directory),runner,threading.Event()),episode)
                    runner.assert_not_called()
                with patch('backend.editing_styles.selected_style',return_value={**style,'rules':{'pacing':'설명과 결과 모두 유지'}}):
                    manager._ensure_basic_edit('p',episode,rows,{'producer_executable':['python','--ollama-model','local']},
                        Path(directory),runner,threading.Event())
                runner.assert_called_once()
                db.replace_episode_edit.assert_called_once()
                runner.reset_mock()
                episode['metadata']['editing_style_signature']=editing_style_signature({**style,'rules':{'pacing':'설명과 결과 모두 유지'}})
                db.reviewed_editing_examples.return_value=[{'instruction':'결과에 앞서 준비를 보여준다'}]
                with patch('backend.editing_styles.selected_style',return_value={**style,'rules':{'pacing':'설명과 결과 모두 유지'}}):
                    manager._ensure_basic_edit('p',episode,rows,{'producer_executable':['python','--ollama-model','local']},
                        Path(directory),runner,threading.Event())
                runner.assert_called_once()
            finally:
                manager.shutdown()

    def test_basic_edit_uses_run_style_and_reviewed_examples_even_if_library_changes(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        style={'name':'이전 편집법','category':'게임','rules':{'pacing':'준비 유지'}}
        examples=[{'instruction':'이전 검수 예시'}]
        episode={'episode_id':'e','target_type':'LONG','metadata':{'analysis_modality':'visual_only'}}
        cuts=[{'source_start_sec':0,'source_end_sec':2,'pacing_mode':'KEEP'}]
        with tempfile.TemporaryDirectory() as directory:
            db=Mock(); db.get_timeline.return_value=cuts
            db.reviewed_editing_examples.return_value=[{'instruction':'새 예시'}]
            manager=PipelineManager(db)
            def worker(command,**kwargs):
                payload=json.loads(Path(command[command.index('--input')+1]).read_text(encoding='utf8'))
                self.assertEqual(payload['editing_style'],style)
                self.assertEqual(payload['reviewed_editing_examples'],examples)
                self.assertEqual(payload['frame_rate'],29.97)
                Path(command[command.index('--output')+1]).write_text(json.dumps({
                    'decision':'EDITED','episode':{'timeline':cuts}}),encoding='utf8')
                return SimpleNamespace(returncode=0,stderr='')
            try:
                with patch('backend.editing_styles.selected_style') as selected:
                    manager._ensure_basic_edit('p',episode,[],{
                        'producer_executable':['python','--ollama-model','local'],
                        '_run_editing_context':(style,examples)},Path(directory),worker,threading.Event(),frame_rate=29.97)
                    selected.assert_not_called()
                    db.reviewed_editing_examples.assert_not_called()
            finally:
                manager.shutdown()

    def test_no_content_render_request_does_not_claim_a_video_was_saved(self):
        from backend.database import Database
        with tempfile.TemporaryDirectory() as directory:
            db=Database(Path(directory)/'test.db')
            project=db.create_project({'file_path':'source.mp4'})
            db.set_media_info(project['project_id'],{'duration_sec':10,'width':1920,'height':1080,'audio_tracks':0})
            renderer=Mock()
            manager=PipelineManager(db,render_episode=renderer)
            try:
                for status in ('NO_CONTENT','EVALUATING'):
                    with self.subTest(status=status):
                        db.update_status(project['project_id'],status,100,'제작 근거 없음')
                        result=manager.run_sync(project['project_id'],options={
                            'render_only':True,'render_output_directory':directory})
                        self.assertFalse(result['failed'])
                        self.assertEqual(db.get_project(project['project_id'])['status'],status)
                renderer.assert_not_called()
            finally:
                manager.shutdown()

    def test_cancelled_render_is_not_reported_as_failed_and_keeps_previous_output(self):
        from backend.pipeline import PipelineCancelled
        with tempfile.TemporaryDirectory() as directory:
            database = Mock()
            database.pipeline_steps.return_value = []
            database.list_episodes.return_value = [{'episode_id': 'e', 'metadata': {},
                'output_mp4_path': 'previous.mp4'}]
            database.analysis_input.return_value = {'transcript': []}
            database.get_timeline.return_value = [{'source_start_sec': 1, 'source_end_sec': 3}]
            manager = PipelineManager(database, render_episode=Mock(side_effect=PipelineCancelled()))
            manager._hash_context.value = 'source'
            manager._retry_context.value = {}
            try:
                with self.assertRaises(PipelineCancelled):
                    manager._render_project('p', {'file_path': 'source'}, {}, {},
                        Path(directory), None, threading.Event(), False, {})
                database.set_render_status.assert_called_with('e', 'CANCELLED')
                self.assertTrue(all(len(call.args) == 2 for call in database.set_render_status.call_args_list))
            finally:
                manager.shutdown()

    def test_subtitle_work_updates_episode_state_before_alignment_and_on_failure(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Mock()
            database.pipeline_steps.return_value = []
            database.list_episodes.return_value = [{'episode_id': 'e', 'metadata': {}, 'render_status': 'CANCELLED'}]
            database.analysis_input.return_value = {'transcript': []}
            database.get_timeline.return_value = [{'source_start_sec': 1, 'source_end_sec': 3}]
            renderer = Mock()
            manager = PipelineManager(database, render_episode=renderer)
            manager._hash_context.value = 'same source'
            manager._retry_context.value = {}
            def failed_alignment(*args, **kwargs):
                database.set_render_status.assert_called_with('e', 'RUNNING')
                raise ValueError('alignment failed')
            manager._generate_subtitles = failed_alignment
            try:
                with self.assertRaisesRegex(ValueError, 'alignment failed'):
                    manager._render_project('p', {'file_path': 'source'}, {}, {'basic_subtitles': True},
                        Path(directory), None, threading.Event(), False, {})
                database.set_render_status.assert_called_with('e', 'FAILED')
                renderer.assert_not_called()
            finally:
                manager.shutdown()

    def test_changed_frame_clock_regenerates_cached_subtitles(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            subtitle = root/'saved.ass'
            subtitle.write_text('saved subtitles', encoding='utf-8')
            database = Mock()
            database.pipeline_steps.return_value = []
            database.list_episodes.return_value = [{'episode_id': 'e', 'metadata': {}}]
            database.analysis_input.return_value = {'transcript': []}
            database.get_timeline.return_value = [{'sequence_order': 0, 'source_start_sec': 1, 'source_end_sec': 1.127}]
            manager = PipelineManager(database, render_episode=Mock(return_value={'output_path': str(root/'out.mp4')}))
            manager._hash_context.value = 'unchanged source'
            manager._retry_context.value = {}
            manager._generate_subtitles = Mock(return_value={'path': str(subtitle), 'cue_count': 1})
            try:
                def run(fps, completed):
                    manager._render_project('p', {'file_path': 'source'}, {'frame_rate': fps},
                        {'basic_subtitles': True}, root, None, threading.Event(), False, completed)
                run(24, {})
                saved = next(c.kwargs for c in database.save_pipeline_step.call_args_list
                             if c.args[1:3] == ('SUBTITLES_e', 'COMPLETE'))
                run(24, {'SUBTITLES_e': saved})
                self.assertEqual(manager._generate_subtitles.call_count, 1)
                run(60, {'SUBTITLES_e': saved})
                self.assertEqual(manager._generate_subtitles.call_count, 2)
                self.assertEqual(manager._generate_subtitles.call_args.kwargs['frame_rate'], 60)
            finally:
                manager.shutdown()

    def test_learned_subtitle_status_is_recorded_only_after_successful_render(self):
        style={'font_name':'Arial','font_size':52}
        examples=[{'style_observations':[{'kind':'subtitle','description':'큰 자막'}]}]
        cases=[({},1,'rendered_with_style'),({},0,'no_subtitle_cues'),
               ({'subtitle_paths':{'e':'external.ass'}},1,'external_subtitles'),
               ({'subtitle_style':{'font_name':'Other','font_size':52}},1,'style_not_used')]
        for extra,cues,expected in cases:
            with self.subTest(expected=expected),tempfile.TemporaryDirectory() as directory:
                root=Path(directory); db=Mock();db.pipeline_steps.return_value=[]
                db.list_episodes.return_value=[{'episode_id':'e','metadata':{}}]
                db.analysis_input.return_value={'transcript':[]};db.get_timeline.return_value=[]
                renderer=Mock(return_value={'output_path':str(root/'e.mp4')})
                manager=PipelineManager(db,render_episode=renderer)
                manager._hash_context.value='source';manager._retry_context.value={}
                manager._generate_subtitles=Mock(return_value={'path':str(root/'x.ass'),'cue_count':cues})
                options={'subtitle_style':style,'_run_editing_context':({'subtitle_style':style},examples),**extra}
                try:
                    manager._render_project('p',{'file_path':'source'},{},options,root,None,threading.Event(),False,{})
                    db.complete_episode_render.assert_called_once()
                    saved_episode, saved_path, metadata, _ = db.complete_episode_render.call_args.args
                    self.assertEqual((saved_episode, saved_path), ('e', str(root/'e.mp4')))
                    self.assertEqual(metadata['subtitle_learning_application']['status'], expected)
                finally:manager.shutdown()
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);db=Mock();db.pipeline_steps.return_value=[]
            db.list_episodes.return_value=[{'episode_id':'e','metadata':{}}]
            db.analysis_input.return_value={'transcript':[]};db.get_timeline.return_value=[]
            manager=PipelineManager(db,render_episode=Mock(side_effect=ValueError('render failed')))
            manager._hash_context.value='source';manager._retry_context.value={}
            manager._generate_subtitles=Mock(return_value={'path':str(root/'x.ass'),'cue_count':1})
            try:
                with self.assertRaisesRegex(ValueError,'render failed'):
                    manager._render_project('p',{'file_path':'source'},{},{'subtitle_style':style,
                        '_run_editing_context':({'subtitle_style':style},examples)},root,None,threading.Event(),False,{})
                db.complete_episode_render.assert_not_called()
                self.assertEqual(db.set_render_status.call_args.args[1],'FAILED')
            finally:manager.shutdown()

    def test_changed_subtitle_style_invalidates_subtitles_and_render(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory); subtitle=root/'saved.ass'; subtitle.write_text('saved',encoding='utf8')
            output=root/'e.mp4'; output.write_bytes(b'fixture')
            database=Mock(); database.pipeline_steps.return_value=[]
            database.list_episodes.return_value=[{'episode_id':'e','metadata':{},
                'render_status':'COMPLETE','output_mp4_path':str(output)}]
            database.analysis_input.return_value={'transcript':[]}
            database.get_timeline.return_value=[{'source_start_sec':1,'source_end_sec':3}]
            renderer=Mock(return_value={'output_path':str(output)})
            manager=PipelineManager(database,render_episode=renderer)
            manager._hash_context.value='unchanged source'; manager._retry_context.value={}
            manager._generate_subtitles=Mock(return_value={'path':str(subtitle),'cue_count':1})
            try:
                def run(size,completed):
                    manager._render_project('p',{'file_path':'source'},{},
                        {'only_incomplete':True,'subtitle_style':{'font_size':size}},
                        root,None,threading.Event(),True,completed)
                run(52,{})
                saved={c.args[1]:c.kwargs for c in database.save_pipeline_step.call_args_list
                       if c.args[2]=='COMPLETE'}
                run(52,saved)
                self.assertEqual(renderer.call_count,1)
                self.assertEqual(manager._generate_subtitles.call_count,1)
                run(64,saved)
                self.assertEqual(renderer.call_count,2)
                self.assertEqual(manager._generate_subtitles.call_count,2)
            finally:manager.shutdown()

    def test_changed_style_audio_regenerates_only_its_video_and_reuses_subtitles(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory); music=root/'music.wav'; other=root/'other.wav'
            music.write_bytes(b'music'); other.write_bytes(b'other music')
            subtitle=root/'saved.ass'; subtitle.write_text('saved',encoding='utf-8')
            episodes=[]
            for identity,sound,kind in (('music',music,'music_cues'),('effect',other,'sound_effect_cues')):
                output=root/(identity+'.mp4'); output.write_bytes(b'previous output')
                episodes.append({'episode_id':identity,'render_status':'COMPLETE','output_mp4_path':str(output),
                    'metadata':{'style_edit_plan':{kind:[{'path':str(sound),'start_sec':0,'end_sec':1,'gain_db':0}]}}})
            database=Mock(); database.pipeline_steps.return_value=[]; database.list_episodes.return_value=episodes
            database.analysis_input.return_value={'transcript':[]}
            database.get_timeline.return_value=[{'source_start_sec':1,'source_end_sec':3}]
            renderer=Mock(side_effect=lambda plan,**_kw:{'output_path':plan.output_path})
            manager=PipelineManager(database,render_episode=renderer)
            manager._hash_context.value='source'; manager._retry_context.value={}
            manager._generate_subtitles=Mock(return_value={'path':str(subtitle),'cue_count':1})
            try:
                def run(completed):
                    manager._render_project('p',{'file_path':'source'},{},
                        {'only_incomplete':True,'subtitle_style':{'font_size':52},'render_output_directory':str(root)},
                        root,None,threading.Event(),True,completed)
                run({})
                saved={c.args[1]:c.kwargs for c in database.save_pipeline_step.call_args_list if c.args[2]=='COMPLETE'}
                run(saved)
                self.assertEqual(renderer.call_count,2)
                self.assertEqual(manager._generate_subtitles.call_count,2)
                music.write_bytes(b'replacement music with different content')
                run(saved)
                self.assertEqual(renderer.call_count,3)
                self.assertEqual(Path(renderer.call_args.args[0].output_path).name,'music.mp4')
                self.assertEqual(manager._generate_subtitles.call_count,2)
                saved={c.args[1]:c.kwargs for c in database.save_pipeline_step.call_args_list if c.args[2]=='COMPLETE'}
                other.write_bytes(b'replacement sound effect')
                run(saved)
                self.assertEqual(renderer.call_count,4)
                self.assertEqual(Path(renderer.call_args.args[0].output_path).name,'effect.mp4')
                self.assertEqual(manager._generate_subtitles.call_count,2)
            finally:manager.shutdown()

    def test_source_audio_availability_reaches_render_plan(self):
        with tempfile.TemporaryDirectory() as directory:
            database=Mock(); database.pipeline_steps.return_value=[]
            database.list_episodes.return_value=[{'episode_id':'e','metadata':{}}]
            database.analysis_input.return_value={'transcript':[]}
            database.get_timeline.return_value=[{'source_start_sec':0,'source_end_sec':2}]
            renderer=Mock(return_value={'output_path':str(Path(directory)/'e.mp4')})
            manager=PipelineManager(database,render_episode=renderer)
            manager._hash_context.value='source'; manager._retry_context.value={}
            try:
                for tracks, expected in ((0,False),(1,True)):
                    manager._render_project('p',{'file_path':'source'},{'audio_tracks':tracks},{},
                                            Path(directory),None,threading.Event(),False,{})
                    self.assertIs(renderer.call_args.args[0].source_has_audio,expected)
            finally:manager.shutdown()

    def test_explicit_render_reuses_matching_subtitles_but_changed_cuts_regenerate_them(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            subtitle=root/'saved.ass'
            subtitle.write_text('saved subtitles',encoding='utf-8')
            database=Mock()
            database.pipeline_steps.return_value=[]
            database.list_episodes.return_value=[{'episode_id':'e','metadata':{}}]
            database.analysis_input.return_value={'transcript':[]}
            database.get_timeline.return_value=[{'source_start_sec':1,'source_end_sec':3}]
            renderer=Mock(return_value={'output_path':str(root/'out.mp4')})
            manager=PipelineManager(database,render_episode=renderer)
            manager._hash_context.value='unchanged source'
            manager._retry_context.value={}
            manager._generate_subtitles=Mock(return_value={'path':str(subtitle),'cue_count':1})
            try:
                def run(completed):
                    manager._render_project('p',{'file_path':'source'},{}, {'basic_subtitles':True},
                        root,None,threading.Event(),False,completed)
                run({})
                saved=next(c.kwargs for c in database.save_pipeline_step.call_args_list
                           if c.args[1:3]==('SUBTITLES_e','COMPLETE'))
                run({'SUBTITLES_e':saved})
                self.assertEqual(manager._generate_subtitles.call_count,1)
                self.assertEqual(renderer.call_count,2)
                database.get_timeline.return_value=[{'source_start_sec':2,'source_end_sec':3}]
                run({'SUBTITLES_e':saved})
                self.assertEqual(manager._generate_subtitles.call_count,2)
            finally:
                manager.shutdown()

    def test_changed_timeline_invalidates_render_checkpoint_without_restarting_analysis(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Mock()
            database.pipeline_steps.return_value = []
            database.list_episodes.return_value = [{'episode_id': 'e', 'metadata': {}}]
            database.analysis_input.return_value = {'transcript': []}
            manager = PipelineManager(database, render_episode=Mock(return_value={'output_path': 'out.mp4'}))
            manager._hash_context.value = 'same-source-and-settings'
            manager._retry_context.value = {}
            signatures = []
            try:
                for start in (1, 10):
                    database.get_timeline.return_value = [{'sequence_order': 0, 'source_start_sec': start,
                        'source_end_sec': start+2, 'pacing_mode': 'KEEP'}]
                    manager._render_project('p', {'file_path': 'source'}, {}, {},
                        Path(directory), None, threading.Event(), False, {})
                    signatures.append(database.save_pipeline_step.call_args.kwargs['input_hash'])
                self.assertNotEqual(*signatures)
            finally:
                manager.shutdown()

    def test_source_frame_rate_changes_only_the_render_signature(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Mock()
            database.pipeline_steps.return_value = []
            database.list_episodes.return_value = [{'episode_id': 'e', 'metadata': {}}]
            database.analysis_input.return_value = {'transcript': []}
            database.get_timeline.return_value = [{'source_start_sec': 1, 'source_end_sec': 3}]
            renderer = Mock(return_value={'output_path': 'out.mp4'})
            manager = PipelineManager(database, render_episode=renderer)
            manager._hash_context.value = 'source'
            manager._retry_context.value = {}
            signatures = []
            try:
                for fps in (24, 60):
                    manager._render_project('p', {'file_path': 'source'}, {'frame_rate': fps}, {},
                        Path(directory), None, threading.Event(), False, {})
                    signatures.append(database.save_pipeline_step.call_args.kwargs['input_hash'])
                    self.assertEqual(renderer.call_args.args[0].frame_rate, fps)
                self.assertNotEqual(*signatures)
            finally:
                manager.shutdown()

    def test_production_render_cannot_bypass_basic_edit_with_missing_or_false_ui_flag(self):
        for options in ({}, {'ensure_basic_edit': False}):
            with self.subTest(options=options), tempfile.TemporaryDirectory() as directory:
                database = Mock()
                database.list_episodes.return_value = [{'episode_id': 'legacy', 'metadata': {}}]
                database.analysis_input.return_value = {'transcript': []}
                database.pipeline_steps.return_value = []
                manager = PipelineManager(database)
                manager._hash_context.value = 'test'
                manager._ensure_basic_edit = Mock(return_value=None)
                try:
                    result = manager._render_project('p', {'file_path': 'source'}, {}, {**options,'render_output_directory':directory},
                        Path(directory), None, threading.Event(), False, {})
                    manager._ensure_basic_edit.assert_called_once()
                    self.assertEqual(result, {'saved': 0, 'rejected': 1})
                    database.set_render_status.assert_not_called()
                finally:
                    manager.shutdown()

    def test_invalid_worker_result_is_error_not_no_content_and_version_alone_is_not_evidence(self):
        from types import SimpleNamespace
        with tempfile.TemporaryDirectory() as directory:
            database = Mock()
            database.run_options.return_value = {}
            database.reviewed_editing_examples.return_value = []
            database.pipeline_steps.return_value = []
            database.get_timeline.return_value = []
            manager = PipelineManager(database)
            def runner(command, **kwargs):
                Path(command[command.index('--output')+1]).write_text('{"decision":"FAILED"}', encoding='utf-8')
                return SimpleNamespace(returncode=0, stderr='')
            try:
                with self.assertRaisesRegex(ValueError, '콘텐츠 없음으로 처리하지 않습니다'):
                    manager._ensure_basic_edit('p', {'episode_id': 'e', 'metadata': {'basic_edit_version': 1}}, [],
                        {'producer_executable': ['python', '--ollama-model', 'model']},
                        Path(directory), runner, threading.Event())
                database.reject_episode_edit.assert_not_called()
                database.replace_episode_edit.assert_not_called()
            finally:
                manager.shutdown()

    def test_only_selected_episode_renders_and_invalid_selection_never_renders_all(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Mock()
            database.pipeline_steps.return_value = []
            database.recover_interrupted_steps.return_value = []
            database.list_episodes.return_value = [{'episode_id': name, 'render_status': 'PENDING', 'metadata': {}} for name in ('one', 'two')]
            database.analysis_input.return_value = {'transcript': []}
            database.get_timeline.return_value = []
            renderer = Mock(return_value={'output_path': str(Path(directory)/'two.mp4')})
            manager = PipelineManager(database, render_episode=renderer)
            manager._hash_context.value = 'selected'
            manager._retry_context.value = {}
            try:
                for selection in ([], ['missing'], 'two'):
                    with self.assertRaises(ValueError):
                        manager._render_project('project', {'file_path': 'source'}, {'audio_tracks': 0},
                            {'render_episode_ids': selection}, Path(directory), None, threading.Event(), False, {})
                renderer.assert_not_called()
                manager._render_project('project', {'file_path': 'source'}, {'audio_tracks': 0},
                    {'render_episode_ids': ['two'], 'render_output_directory': directory}, Path(directory), None, threading.Event(), False, {})
                renderer.assert_called_once()
                database.get_timeline.assert_called_once_with('two')
            finally:
                manager.shutdown()

    def run_case(self, directory, *, only_incomplete=True, status="COMPLETE", file_state="valid", same_folder=True, changed_input=False):
        root = Path(directory)
        output = root / "episode.mp4"
        if file_state != "missing":
            output.write_bytes(b"previous-output" if file_state == "valid" else b"")
        database = Mock()
        database.pipeline_steps.return_value = []
        database.recover_interrupted_steps.return_value = []
        database.list_episodes.return_value = [{
            "episode_id": "episode", "render_status": status,
            "output_mp4_path": str(output if same_folder else root / "old" / "episode.mp4"),
            "metadata": {},
        }]
        database.analysis_input.return_value = {"transcript": []}
        database.get_timeline.return_value = []
        renderer = Mock(return_value={"output_path": str(output)})
        manager = PipelineManager(database, render_episode=renderer)
        manager._hash_context.value = "render-continuation"
        manager._retry_context.value = {}
        try:
            manager._render_project("project", {"file_path": "source.mkv"}, {"audio_tracks": 0},
                {"render_output_directory": str(root)}, root, None, threading.Event(), False, {})
            checkpoint=next(call.kwargs for call in database.save_pipeline_step.call_args_list
                            if call.args[1:3]==('RENDER_episode','COMPLETE'))
            renderer.reset_mock()
            database.set_render_status.reset_mock()
            database.complete_episode_render.reset_mock()
            if changed_input:
                database.get_timeline.return_value=[{'source_start_sec':2,'source_end_sec':4}]
            manager._render_project("project", {"file_path": "source.mkv"}, {"audio_tracks": 0},
                {"render_output_directory": str(root), "only_incomplete": only_incomplete},
                root, None, threading.Event(), False, {'RENDER_episode':checkpoint})
        finally:
            manager.shutdown()
        return renderer, database

    def test_completed_output_in_selected_folder_is_preserved(self):
        with tempfile.TemporaryDirectory() as directory:
            renderer, database = self.run_case(directory)
            renderer.assert_not_called()
            database.set_render_status.assert_not_called()
            self.assertEqual((Path(directory) / "episode.mp4").read_bytes(), b"previous-output")

    def test_unfinished_missing_empty_moved_and_explicit_regeneration_are_rendered(self):
        cases = [{"status": "FAILED"}, {"file_state": "missing"}, {"file_state": "empty"},
                 {"same_folder": False}, {"only_incomplete": False}, {"changed_input":True}]
        for case in cases:
            with self.subTest(**case), tempfile.TemporaryDirectory() as directory:
                renderer, database = self.run_case(directory, **case)
                renderer.assert_called_once()
                database.complete_episode_render.assert_called_once()
                self.assertEqual(database.complete_episode_render.call_args.args[0], 'episode')

    def test_render_only_never_restarts_analysis(self):
        from unittest.mock import MagicMock
        database = Mock()
        database.connect = MagicMock()
        database.reviewed_editing_examples.return_value = []
        database.pipeline_steps.return_value = []
        database.get_project.return_value = {
            "file_path": "source.mkv", "media_info_json": json.dumps({"audio_tracks": 0}),
        }
        database.run_options.return_value = {}
        probe, transcribe, produce = Mock(), Mock(), Mock()
        manager = PipelineManager(database, probe=probe, transcribe=transcribe, produce=produce)
        manager._render_project = Mock()
        try:
            with tempfile.TemporaryDirectory() as directory:
                manager._run("project", {"render_only": True, "only_incomplete": True,
                    "render_output_directory": directory}, True, threading.Event())
            manager._render_project.assert_called_once()
            probe.assert_not_called()
            transcribe.assert_not_called()
            produce.assert_not_called()
            self.assertEqual(database.update_status.call_args.args[1], "REVIEW_PENDING")
        finally:
            manager.shutdown()

    def test_basic_edit_applies_subtitles_without_learning(self):
        with tempfile.TemporaryDirectory() as directory:
            database=Mock()
            database.pipeline_steps.return_value=[]
            database.recover_interrupted_steps.return_value=[]
            database.list_episodes.return_value=[{'episode_id':'edited','render_status':'PENDING','metadata':{'basic_edit_version':1}}]
            database.analysis_input.return_value={'transcript':[{'start_sec':0,'end_sec':2,'text':'실제 대사'}]}
            database.get_timeline.return_value=[{'sequence_order':0,'source_start_sec':0,'source_end_sec':2,'pacing_mode':'KEEP'}]
            renderer=Mock(return_value={'output_path':str(Path(directory)/'out.mp4')})
            manager=PipelineManager(database,render_episode=renderer)
            manager._hash_context.value='basic';manager._retry_context.value={}
            try:
                manager._render_project('project',{'file_path':'source.mkv'},{'audio_tracks':1},
                    {'render_output_directory':directory},Path(directory),None,threading.Event(),False,{})
                plan=renderer.call_args.args[0]
                self.assertIn('실제 대사',Path(plan.subtitle_path).read_text(encoding='utf-8-sig'))
            finally:manager.shutdown()
