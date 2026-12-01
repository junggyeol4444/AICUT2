import json
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from backend.database import Database
from backend.episode_edit_worker import edit_candidate, mixed_replan_material, validate_mixed_support
from backend.pipeline import PipelineManager


class MixedRestyleTest(unittest.TestCase):
    def test_restyle_rejects_support_attached_to_a_different_cut(self):
        metadata={'mixed_visual_support_review':{'decision':'APPROVE'},
                  'mixed_visual_support':[{'existing_cut_index':0,'start_sec':5,'end_sec':5,
                      'source_cut_start_sec':4,'source_cut_end_sec':6}]}
        with self.assertRaisesRegex(ValueError,'기존 영상은 보존'):
            validate_mixed_support(metadata,[{'source_start_sec':4,'source_end_sec':7}])
        metadata['mixed_timeline']=[{'kind':'visual'}]
        with self.assertRaisesRegex(ValueError,'기존 영상은 보존'):
            validate_mixed_support(metadata,[{'source_start_sec':4,'source_end_sec':6}])

    def test_restyle_reconsiders_single_sample_inside_speech_without_replaying_it(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory); db=Database(root/'db')
            project=db.create_project({'file_path':str(root/'source.mp4')})['project_id']
            db.set_media_info(project,{'duration_sec':100,'audio_tracks':1})
            cut={'source_start_sec':50,'source_end_sec':52,'pacing_mode':'KEEP','scene_role':'설명'}
            frame={'source_time_sec':51,'visible':'화면 속 물건','uncertain':''}
            support={'candidate_id':'screen','start_sec':51,'end_sec':51,'role':'대사 중 화면',
                'connection':'물건 설명','existing_cut_index':0,'source_cut_start_sec':50,
                'source_cut_end_sec':52,'frames':[frame]}
            metadata={'title':'주제','composition_mode':'longform','basic_edit_version':4,
                'edit_decisions':[{'action':'KEEP'}],'editorial_review':{'decision':'APPROVE'},
                'chapter_plan':[{'evidence_id':'e0','summary':'설명','role':'설명','connection':'준비',
                                 'source_ranges':[{'start_sec':50,'end_sec':52}]}],
                'mixed_visual_support':[support],
                'mixed_visual_support_review':{'decision':'APPROVE','reason':'같은 화면'},
                'visual_evidence':[frame]}
            db.import_analysis(project,{'episodes':[{'episode_id':'mixed','target_type':'LONG',
                                                       'timeline':[cut],'metadata':metadata}]})
            db.replace_transcript(project,[{'track_index':0,'start_sec':50,'end_sec':52,'speaker_tag':'A',
                'text':'설명','confidence':None,'words':[]}])
            def refine(_model,story,_rows):
                return {**story,'edit_decisions':[{'action':'KEEP','reason':'근거 유지'}]}
            def review(_model,story,_rows):
                return {'decision':'APPROVE','kept_ranges':story['ranges'],'removed_ranges':[],'reason':'확인'}
            def runner(command,**_kwargs):
                request=json.loads(Path(command[command.index('--input')+1]).read_text(encoding='utf-8'))
                edited=edit_candidate(request,'model')
                Path(command[command.index('--output')+1]).write_text(json.dumps(edited,ensure_ascii=False),encoding='utf-8')
                return SimpleNamespace(returncode=0,stderr='')
            manager=PipelineManager(db)
            options={'producer_executable':['python','--ollama-model','model'],
                     '_run_editing_context':({'name':'새 편집법','rules':{}},[])}
            try:
                with patch('backend.episode_edit_worker.refine_story',side_effect=refine), \
                     patch('backend.episode_edit_worker.review_edited_story',side_effect=review), \
                     patch('backend.episode_edit_worker.chat',side_effect=[
                         {'decisions':[{'id':'0','decision':'KEEP','reason':'같은 물건'}]},
                         {'decision':'APPROVE','reason':'대사와 화면 확인'}]), \
                     patch('backend.local_ai.chat',side_effect=[
                         {'placements':[{'candidate_id':'@replan-candidate:0','start_frame':'0','end_frame':'0',
                                         'before_cut':0,'role':'대사 중 화면','connection':'물건 설명'}]},
                         {'decision':'APPROVE','reason':'같은 대사 컷'}]):
                    updated=manager._ensure_basic_edit(project,db.get_episode('mixed'),
                        db.analysis_input(project)['transcript'],options,root,runner,threading.Event())
                self.assertEqual([(c['source_start_sec'],c['source_end_sec']) for c in db.get_timeline('mixed')],[(50,52)])
                self.assertEqual(updated['metadata']['mixed_visual_support'][0]['candidate_id'],'screen')
                self.assertEqual(updated['metadata']['mixed_visual_support_review']['decision'],'APPROVE')
                self.assertEqual(len(mixed_replan_material(updated['metadata'])),1)
            finally:
                manager.shutdown()

    def test_existing_mixed_edit_without_joint_review_is_revisited_once(self):
        from unittest.mock import Mock
        from backend.local_ai import editing_style_signature
        style={'name':'선택 편집법','rules':{}}
        metadata={'basic_edit_version':4,'edit_decisions':[{'action':'KEEP'}],
                  'editorial_review':{'decision':'APPROVE'},
                  'editing_style_signature':editing_style_signature(style),
                  'mixed_visual_insertions':[{'candidate_id':'c','start_sec':3,'end_sec':5}],
                  'mixed_timeline':[{'kind':'visual','source_start_sec':3,'source_end_sec':5}]}
        episode={'episode_id':'e','target_type':'LONG','metadata':metadata}
        cuts=[{'source_start_sec':3,'source_end_sec':5,'pacing_mode':'KEEP','scene_role':'화면'}]
        db=Mock();db.get_timeline.return_value=cuts
        manager=PipelineManager(db)
        options={'producer_executable':['python','--ollama-model','model'],'_run_editing_context':(style,[])}
        runner=Mock(return_value=SimpleNamespace(returncode=1,stderr='재검토 실행 확인'))
        try:
            with tempfile.TemporaryDirectory() as directory, \
                 patch('backend.episode_edit_worker.mixed_replan_material',return_value=[{'id':'0'}]), \
                 patch('backend.episode_edit_worker.validate_mixed_timeline'), \
                 patch('backend.episode_edit_worker.longform_context',return_value=([],cuts)), \
                 patch('backend.episode_edit_worker.candidate_chapters',return_value=[]):
                with self.assertRaisesRegex(ValueError,'재검토 실행 확인'):
                    manager._ensure_basic_edit('p',episode,[],options,Path(directory),runner,threading.Event())
                runner.assert_called_once()
                episode['render_status']='COMPLETE'
                runner.reset_mock()
                self.assertIs(manager._ensure_basic_edit('p',episode,[],{**options,'only_incomplete':True},
                    Path(directory),runner,threading.Event()),episode)
                runner.assert_not_called()
                metadata['mixed_sequence_review']={'decision':'UNCERTAIN','reason':'사람 확인 필요'}
                runner.reset_mock()
                self.assertIs(manager._ensure_basic_edit('p',episode,[],options,Path(directory),runner,threading.Event()),episode)
                runner.assert_not_called()
        finally:
            manager.shutdown()

    def test_restyle_can_exclude_then_reselect_visual_evidence(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory); db=Database(root/'db')
            project=db.create_project({'file_path':str(root/'source.mp4')})['project_id']
            db.set_media_info(project,{'duration_sec':100,'audio_tracks':1})
            cuts=[{'source_start_sec':50,'source_end_sec':52,'pacing_mode':'KEEP','scene_role':'설명'},
                  {'source_start_sec':3,'source_end_sec':5,'pacing_mode':'KEEP','scene_role':'화면'},
                  {'source_start_sec':80,'source_end_sec':82,'pacing_mode':'KEEP','scene_role':'결과'}]
            first={'source_time_sec':3,'visible':'처음','uncertain':''}
            last={'source_time_sec':5,'visible':'나중','uncertain':''}
            metadata={'title':'주제','composition_mode':'longform','basic_edit_version':4,
                'edit_decisions':[{'action':'KEEP'}],'editorial_review':{'decision':'APPROVE'},
                'chapter_plan':[{'evidence_id':'e0','summary':'설명','role':'설명','connection':'준비',
                                 'source_ranges':[{'start_sec':50,'end_sec':52}]},
                                {'evidence_id':'e1','summary':'결과','role':'결과','connection':'결과',
                                 'source_ranges':[{'start_sec':80,'end_sec':82}]}],
                'mixed_visual_review':{'decision':'APPROVE','reason':'연결'},
                'mixed_visual_insertions':[{'candidate_id':'c','start_sec':3,'end_sec':5,
                                            'role':'화면','connection':'연결'}],
                'mixed_visual_boundary_evidence':[{'candidate_id':'c','start':first,'end':last}],
                'mixed_timeline':[{'kind':kind,'source_start_sec':cut['source_start_sec'],
                                   'source_end_sec':cut['source_end_sec']} for kind,cut in
                                  zip(('speech','visual','speech'),cuts)],
                # The endpoint is not in the visible cut; it remains separate evidence.
                'visual_evidence':[first]}
            db.import_analysis(project,{'episodes':[{'episode_id':'mixed','target_type':'LONG',
                'timeline':cuts,'metadata':metadata}]})
            db.replace_transcript(project,[{'track_index':0,'start_sec':50,'end_sec':52,'speaker_tag':'A',
                'text':'설명','confidence':None,'words':[]},{'track_index':0,'start_sec':80,'end_sec':82,
                'speaker_tag':'A','text':'결과','confidence':None,'words':[]}])
            original=db.get_episode('mixed')
            self.assertEqual(len(mixed_replan_material(original['metadata'])),1)
            def refine(_model,story,_rows):
                return {**story,'edit_decisions':[{'action':'KEEP','reason':'근거 유지'}]}
            def review(_model,story,_rows):
                return {'decision':'APPROVE','kept_ranges':story['ranges'],'removed_ranges':[],'reason':'확인'}
            def runner(command,**_kwargs):
                request=json.loads(Path(command[command.index('--input')+1]).read_text(encoding='utf-8'))
                edited=edit_candidate(request,'model')
                Path(command[command.index('--output')+1]).write_text(json.dumps(edited,ensure_ascii=False),encoding='utf-8')
                return SimpleNamespace(returncode=0,stderr='')
            manager=PipelineManager(db); style={'name':'학습 편집법','rules':{'pacing':'흐름'}}
            options={'producer_executable':['python','--ollama-model','model'], '_run_editing_context':(style,[])}
            try:
                with patch('backend.episode_edit_worker.refine_story',side_effect=refine), \
                     patch('backend.episode_edit_worker.review_edited_story',side_effect=review), \
                     patch('backend.episode_edit_worker.chat',side_effect=[
                         {'decisions':[{'id':'0','decision':'EXCLUDE','reason':'현재 주제와 무관'}]},
                         {'decision':'APPROVE','reason':'제외 근거 확인'}]):
                    result=manager._ensure_basic_edit(project,original,db.analysis_input(project)['transcript'],
                        options,root,runner,threading.Event())
                self.assertEqual(result['metadata']['mixed_visual_insertions'],[])
                self.assertTrue(result['metadata']['mixed_style_reapply']['composition_replanned'])
                self.assertEqual(len(mixed_replan_material(result['metadata'])),1)
                # The draft now has edit history, so the policy is to hold an
                # in-place re-edit and keep the current result untouched.
                other={**options,'_run_editing_context':({'name':'다른 편집법','rules':{'pacing':'화면 연결'}},[])}
                held=db.get_timeline('mixed')
                with self.assertRaisesRegex(ValueError,'별도 버전'):
                    manager._ensure_basic_edit(project,db.get_episode('mixed'),db.analysis_input(project)['transcript'],
                        other,root,runner,threading.Event())
                self.assertEqual(db.get_timeline('mixed'),held)
                # A separate version may choose the previously excluded observation again.
                version=db.create_episode_version('mixed','3f2b1c6e-0d5e-4b8a-9f3e-6a7b8c9d0e1f',None,str(root))['episode_id']
                with patch('backend.episode_edit_worker.refine_story',side_effect=refine), \
                     patch('backend.episode_edit_worker.review_edited_story',side_effect=review), \
                     patch('backend.episode_edit_worker.chat',side_effect=[
                         {'decisions':[{'id':'0','decision':'KEEP','reason':'주제 연결'}]},
                         {'decision':'APPROVE','reason':'유지 근거 확인'}]), \
                     patch('backend.local_ai.chat',side_effect=[
                         {'placements':[{'candidate_id':'@replan-candidate:0','start_frame':'0','end_frame':'1',
                                         'before_cut':1,'role':'화면','connection':'전개'}]},
                         {'decision':'APPROVE','reason':'연결 확인'},
                         {'order':[{'cut_id':'2','role':'결과','connection':'결과로 시작'},
                                   {'cut_id':'1','role':'화면','connection':'장면 연결'},
                                   {'cut_id':'0','role':'설명','connection':'이전 상황'}]},
                         {'decision':'APPROVE','reason':'전체 순서 확인'}]):
                    updated=manager._ensure_basic_edit(project,db.get_episode(version),db.analysis_input(project)['transcript'],
                        other,root,runner,threading.Event())
                self.assertEqual([(i['candidate_id'],i['start_sec'],i['end_sec'])
                                  for i in updated['metadata']['mixed_visual_insertions']],[('c',3,5)])
                self.assertEqual([(cut['source_start_sec'],cut['source_end_sec'])
                                  for cut in db.get_timeline(version)],[(80,82),(3,5),(50,52)])
                self.assertEqual(updated['metadata']['mixed_sequence_review']['decision'],'APPROVE')
                self.assertTrue(updated['metadata']['mixed_style_reapply']['composition_replanned'])
                self.assertEqual(db.get_timeline('mixed'),held)
                db.set_render_status(version,'COMPLETE',str(root/'previous.mp4'))
                before=db.get_timeline(version)
                another={**options,'_run_editing_context':({'name':'세 번째','rules':{}},[])}
                with patch('backend.episode_edit_worker.refine_story',side_effect=refine), \
                     patch('backend.episode_edit_worker.review_edited_story',side_effect=review), \
                     patch('backend.episode_edit_worker.chat',return_value={
                         'decisions':[{'id':'0','decision':'UNCERTAIN','reason':'근거 부족'}]}):
                    with self.assertRaisesRegex(ValueError,'기존 영상'):
                        manager._ensure_basic_edit(project,db.get_episode(version),
                            db.analysis_input(project)['transcript'],another,root,runner,threading.Event())
                self.assertEqual(db.get_timeline(version),before)
                self.assertEqual(db.get_episode(version)['output_mp4_path'],str(root/'previous.mp4'))
            finally:
                manager.shutdown()

    def test_evaluating_candidates_are_not_reported_as_no_content(self):
        from unittest.mock import Mock
        db=Mock(); db.list_episodes.return_value=[]
        manager=PipelineManager(db)
        try:
            db.get_project.return_value={'status':'EVALUATING'}
            self.assertEqual(manager._render_project('p',{}, {}, {}, Path('.'), None, threading.Event(),False,{}),
                             {'saved':0,'rejected':0,'review_pending':True})
            db.get_project.return_value={'status':'NO_CONTENT'}
            self.assertEqual(manager._render_project('p',{}, {}, {}, Path('.'), None, threading.Event(),False,{}),
                             {'saved':0,'rejected':0,'no_content':True})
        finally: manager.shutdown()
