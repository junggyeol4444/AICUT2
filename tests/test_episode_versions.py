import json
import io
import tempfile
import threading
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from backend.database import Database
from backend.editing_styles import save_style, update_style
from backend.episode_edit_worker import edit_candidate
from backend.local_ai import editing_style_signature
from backend.pipeline import PipelineManager
from backend.server import ApiHandler, create_runtime


class EpisodeVersionsTest(unittest.TestCase):
    def make_source(self, db, root):
        project=db.create_project({'file_path':str(root/'source.mkv')})['project_id']
        db.set_media_info(project,{'duration_sec':20,'audio_tracks':0,'frame_rate':30})
        episode={'episode_id':'original','target_type':'LONG','timeline':[
            {'source_start_sec':1,'source_end_sec':3,'pacing_mode':'KEEP','scene_role':'장면',
             'visual_effect':{'type':'zoom','ratio':1.1}}], 'metadata':{'title':'주제',
             'analysis_modality':'visual_only','editorial_review':{'decision':'APPROVE'},
             'style_edit_plan':{'music_cues':[{'path':'old.mp3'}]},'title_options':['old'],
             'learning_effect_application':[{'action':'PLANNED'}]}}
        db.import_analysis(project,{'episodes':[episode]})
        output=root/'original.mp4';output.write_bytes(b'original video')
        db.set_render_status('original','COMPLETE',str(output));db.review_episode('original',True)
        return project,output

    def test_clone_is_idempotent_and_keeps_original_review_output_and_cut(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);db=Database(root/'db');project,output=self.make_source(db,root)
            style=save_style(db,{'name':'첫 편집법','category':'방송','rules':{'pacing':'상황 설명'}})
            before=db.get_episode('original');before_cuts=db.get_timeline('original')
            request=str(uuid.uuid4())
            result=db.create_episode_version('original',request,style['style_id'],str(root))
            duplicate=db.create_episode_version('original',request,style['style_id'],str(root))
            self.assertTrue(result['created']);self.assertFalse(duplicate['created'])
            self.assertEqual(result['episode_id'],duplicate['episode_id'])
            version=db.get_episode(result['episode_id']);cuts=db.get_timeline(result['episode_id'])
            self.assertEqual((version['render_status'],version['review_status']),('PENDING','PENDING'))
            self.assertIsNone(version['output_mp4_path']);self.assertIsNone(version['thumbnail_path'])
            self.assertNotEqual(cuts[0]['cut_id'],before_cuts[0]['cut_id'])
            self.assertEqual(cuts[0]['visual_effect'],{})
            self.assertNotIn('style_edit_plan',version['metadata']);self.assertNotIn('title_options',version['metadata'])
            self.assertNotIn('learning_effect_application',version['metadata'])
            self.assertEqual(version['metadata']['version_origin']['style']['rules']['pacing'],'상황 설명')
            with self.assertRaisesRegex(ValueError,'이미 사용한'):
                db.create_episode_version('original',request,None,str(root))
            self.assertEqual(db.get_episode('original'),before);self.assertEqual(db.get_timeline('original'),before_cuts)
            self.assertEqual(output.read_bytes(),b'original video');self.assertEqual(len(db.list_episodes(project)),2)

    def test_simultaneous_retries_produce_one_draft(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);db=Database(root/'db');project,_=self.make_source(db,root)
            request=str(uuid.uuid4());barrier=threading.Barrier(2);results=[];errors=[]
            def create():
                try:
                    barrier.wait(timeout=5)
                    results.append(db.create_episode_version('original',request,None,str(root)))
                except Exception as error:errors.append(error)
            threads=[threading.Thread(target=create) for _ in range(2)]
            for thread in threads:thread.start()
            for thread in threads:thread.join(timeout=10)
            self.assertFalse(any(thread.is_alive() for thread in threads));self.assertEqual(errors,[])
            self.assertEqual(len({result['episode_id'] for result in results}),1)
            self.assertEqual(sorted(result['created'] for result in results),[False,True])
            self.assertEqual(len(db.list_episodes(project)),2)

    def test_render_uses_frozen_style_and_keeps_original_after_library_changes(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);db=Database(root/'db');project,output=self.make_source(db,root)
            style=save_style(db,{'name':'처음 선택','category':'방송','rules':{'pacing':'원래 설정'}})
            old=db.get_episode('original');old_cuts=db.get_timeline('original')
            version_id=db.create_episode_version('original',str(uuid.uuid4()),style['style_id'],str(root))['episode_id']
            update_style(db,style['style_id'],{'rules':{'pacing':'바뀐 설정'}})
            captured=[]
            def runner(command,**_kwargs):
                data=json.loads(Path(command[command.index('--input')+1]).read_text(encoding='utf8'))
                captured.append(data['editing_style'])
                result=edit_candidate(data,'model')
                Path(command[command.index('--output')+1]).write_text(json.dumps(result,ensure_ascii=False),encoding='utf8')
                return SimpleNamespace(returncode=0,stderr='')
            plans=[]
            def render(plan,**_kwargs):
                plans.append(plan);Path(plan.output_path).write_bytes(b'new version')
                return {'output_path':plan.output_path}
            manager=PipelineManager(db,render_episode=render)
            manager._hash_context.value='test';manager._retry_context.value={}
            try:
                result=manager._render_project(project,{'file_path':'source.mkv'},
                    {'audio_tracks':0,'frame_rate':30},{'ensure_basic_edit':True,
                    'producer_executable':['python','--ollama-model','model'],
                    '_run_editing_context':({'name':'나중 설정'},[]),
                    'render_episode_ids':[version_id],'render_output_directory':str(root)},
                    root,runner,threading.Event(),False,{})
                self.assertEqual(result['saved'],1)
                self.assertEqual(captured[0]['rules']['pacing'],'원래 설정')
                self.assertEqual(db.get_episode(version_id)['metadata']['editing_style_signature'],
                    editing_style_signature(style,[],30))
                self.assertTrue(plans[0].no_overwrite)
                self.assertNotEqual(Path(plans[0].output_path),output)
                self.assertEqual(db.get_episode('original'),old);self.assertEqual(db.get_timeline('original'),old_cuts)
                self.assertEqual(output.read_bytes(),b'original video')
                self.assertEqual(db.get_episode(version_id)['review_status'],'PENDING')
            finally:manager.shutdown()

    def test_version_run_uses_snapshot_even_if_library_style_was_removed(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);db=Database(root/'db');project,_=self.make_source(db,root)
            style=save_style(db,{'name':'고정 편집법','category':'방송','rules':{'pacing':'원래 설정'}})
            version_id=db.create_episode_version('original',str(uuid.uuid4()),style['style_id'],str(root))['episode_id']
            with db.connect() as connection:
                connection.execute('DELETE FROM editing_styles WHERE style_id=?',(style['style_id'],))
            manager=PipelineManager(db,render_episode=Mock())
            try:
                with patch.object(manager,'_render_project',return_value={'saved':1,'rejected':0}) as execute:
                    manager._run(project,{'render_only':True,'render_episode_ids':[version_id],
                        'editing_style_id':style['style_id'],'render_output_directory':str(root)},False,threading.Event())
                self.assertTrue(execute.called)
                options=execute.call_args.args[3]
                self.assertEqual(options['_run_editing_context'][0]['name'],'고정 편집법')
                self.assertEqual(options['_run_editing_context'][0]['rules']['pacing'],'원래 설정')
            finally:manager.shutdown()

    def test_version_api_validates_folder_and_returns_the_same_draft_on_retry(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);runtime=create_runtime({'AICUT_DB':str(root/'db')})
            try:
                project,_=self.make_source(runtime.database,root)
                handler=object.__new__(ApiHandler);handler.server=SimpleNamespace(runtime=runtime)
                handler.path='/api/episodes/original/versions';handler.headers={};handler.json=Mock();handler.log_error=Mock()
                request=str(uuid.uuid4())
                handler.body=Mock(return_value={'request_id':request,'editing_style_id':None,'output_directory':str(root)})
                handler.do_POST();first=handler.json.call_args.args[0]
                handler.do_POST();second=handler.json.call_args.args[0]
                self.assertEqual(first['episode_id'],second['episode_id']);self.assertFalse(second['created'])
                self.assertEqual(len(runtime.database.list_episodes(project)),2)
            finally:runtime.shutdown()

    def test_http_post_creates_one_draft_and_get_has_no_side_effect(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);runtime=create_runtime({'AICUT_DB':str(root/'db'),'AICUT_API_KEY':'test-key'})
            project,_=self.make_source(runtime.database,root)
            class MemorySocket:
                def __init__(self,data):self.input=io.BytesIO(data);self.output=bytearray()
                def makefile(self,mode,*_args,**_kwargs):return self.input
                def sendall(self,data):self.output.extend(data)
            def request(method,payload=None):
                body=json.dumps(payload).encode() if payload is not None else b''
                header=(f'{method} /api/episodes/original/versions HTTP/1.0\r\n'
                        f'Host: localhost\r\nAuthorization: Bearer test-key\r\n'
                        f'Content-Type: application/json\r\nContent-Length: {len(body)}\r\n\r\n').encode()
                stream=MemorySocket(header+body)
                ApiHandler(stream,('127.0.0.1',1),SimpleNamespace(runtime=runtime))
                raw=bytes(stream.output);head,_,response=raw.partition(b'\r\n\r\n')
                return int(head.split(b' ',2)[1]),response
            try:
                status,_=request('GET')
                self.assertNotEqual(status,201)
                self.assertEqual(len(runtime.database.list_episodes(project)),1)
                payload={'request_id':str(uuid.uuid4()),'editing_style_id':None,'output_directory':str(root)}
                status,body=request('POST',payload);self.assertEqual(status,201);first=json.loads(body)
                status,body=request('POST',payload);self.assertEqual(status,201);second=json.loads(body)
                self.assertTrue(first['created']);self.assertFalse(second['created'])
                self.assertEqual(first['episode_id'],second['episode_id'])
                self.assertEqual(len(runtime.database.list_episodes(project)),2)
            finally:
                runtime.shutdown()


if __name__=='__main__':
    unittest.main()
