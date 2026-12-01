import json
import tempfile
import threading
import unittest
from pathlib import Path
from urllib.request import Request, urlopen
from urllib.error import HTTPError
from unittest.mock import patch
from backend.server import create_runtime, create_server


class ReviewApiTest(unittest.TestCase):
    def test_direct_render_uses_measured_source_audio_and_rejects_unknown(self):
        with tempfile.TemporaryDirectory() as directory:
            runtime=create_runtime({'AICUT_DB':str(Path(directory)/'db')})
            db=runtime.database
            project=db.create_project({'file_path':'source.mp4'})['project_id']
            db.set_media_info(project,{'duration_sec':10,'audio_tracks':0})
            db.import_analysis(project,{'episodes':[{'episode_id':'silent','target_type':'LONG','timeline':[
                {'source_start_sec':1,'source_end_sec':3,'pacing_mode':'KEEP','scene_role':'장면'}]}]})
            server=create_server('127.0.0.1',0,runtime)
            thread=threading.Thread(target=server.serve_forever);thread.start()
            url=f'http://127.0.0.1:{server.server_port}/api/episodes/silent/render'
            def send():
                request=Request(url,data=b'{}',headers={'Content-Type':'application/json'})
                with urlopen(request,timeout=5) as response:return json.load(response)
            try:
                db.complete_episode_render('silent','first.mp4',{'subtitle_learning_application':{'phrase_count':1}},
                                           [{'text':'첫 구절'}])
                review_id=db.get_episode('silent')['metadata']['subtitle_learning_application']['review_id']
                review_url=url.removesuffix('/render')+'/caption-review?review_id='+review_id
                with urlopen(review_url,timeout=5) as response:
                    self.assertEqual(json.load(response)['items'][0]['text'],'첫 구절')
                with patch('backend.server.render',return_value={'output_path':'new.mp4'}):
                    request=Request(url,data=b'{"execute":true}',headers={'Content-Type':'application/json'})
                    with urlopen(request,timeout=5) as response:self.assertEqual(response.status,200)
                with self.assertRaises(HTTPError) as stale:urlopen(review_url,timeout=5)
                self.assertEqual(stale.exception.code,400)
                with patch('backend.server.export_plan',side_effect=lambda plan:json.dumps({'source_has_audio':plan.source_has_audio})):
                    self.assertIs(send()['plan']['source_has_audio'],False)
                    db.set_media_info(project,{'duration_sec':10,'audio_tracks':2})
                    self.assertIs(send()['plan']['source_has_audio'],True)
                    with db.connect() as connection:
                        connection.execute('UPDATE projects SET media_info_json=? WHERE project_id=?',('{}',project))
                    with self.assertRaises(HTTPError) as error:send()
                    self.assertEqual(error.exception.code,400)
            finally:
                server.shutdown();thread.join();server.server_close();runtime.shutdown()

    def test_learning_approval_api_keeps_only_selected_style_observations(self):
        with tempfile.TemporaryDirectory() as directory:
            runtime = create_runtime({'AICUT_DB':str(Path(directory)/'db')})
            result = {'source_duration_sec':10,'matches':[], 'style_analysis':{
                'observations':[{'kind':'subtitle','description':'큰 자막','reviewed':False},
                                {'kind':'audio','description':'미확인 소리','reviewed':False}],
                'limitations':['샘플 사이 효과 미확인']}}
            with runtime.database.connect() as c:
                c.execute('INSERT INTO edit_learning_jobs VALUES(?,?,?,?,?,?)',
                          ('job','source','output','REVIEW_PENDING',json.dumps(result),''))
            server = create_server('127.0.0.1',0,runtime)
            thread = threading.Thread(target=server.serve_forever); thread.start()
            base = f'http://127.0.0.1:{server.server_port}'
            try:
                request = Request(base+'/api/learning/compare/job/approve', data=json.dumps({
                    'indices':[], 'feedback':'설명을 읽기 쉽게',
                    'observation_indices':[0],
                    'style':{'name':'내 편집법','category':'설명','rules':{}}}).encode(),
                    headers={'Content-Type':'application/json'})
                with urlopen(request, timeout=5) as response:
                    self.assertEqual(response.status,200)
                with urlopen(base+'/api/learning/styles', timeout=5) as response:
                    example = json.load(response)[0]['learning_examples'][0]
                self.assertEqual([o['description'] for o in example['style_observations']],['큰 자막'])
                self.assertEqual(example['observation_limitations'],['샘플 사이 효과 미확인'])
                self.assertTrue(example['enabled'])
            finally:
                server.shutdown(); thread.join(); server.server_close(); runtime.shutdown()

    def test_style_editor_updates_rules_and_retains_excluded_example_for_restore(self):
        from backend.editing_styles import save_style
        with tempfile.TemporaryDirectory() as directory:
            runtime=create_runtime({'AICUT_DB':str(Path(directory)/'db')})
            pair=runtime.database.save_source_output_pair('source','output',{
                'human_reviewed':True,'editing_instruction':'확인한 예시'})
            style=save_style(runtime.database,{'name':'기존 이름','category':'게임','rules':{},'pair_id':pair['pair_id']})
            server=create_server('127.0.0.1',0,runtime)
            thread=threading.Thread(target=server.serve_forever);thread.start()
            url=f'http://127.0.0.1:{server.server_port}/api/learning/styles'
            try:
                request=Request(url+'/'+style['style_id'],data=json.dumps({
                    'name':'수정한 이름','rules':{'pacing':'불필요한 반복 제거'},'pair_ids':[]}).encode(),
                    headers={'Content-Type':'application/json'})
                with urlopen(request) as response:self.assertEqual(json.load(response)['name'],'수정한 이름')
                with urlopen(url) as response:profile=json.load(response)[0]
                self.assertEqual(profile['learning_examples'][0]['enabled'],False)
                self.assertEqual(profile['learning_examples'][0]['instruction'],'확인한 예시')
                self.assertEqual(runtime.database.reviewed_editing_examples(profile),[])
            finally:
                server.shutdown();thread.join();server.server_close();runtime.shutdown()

    def test_review_requires_a_real_boolean_and_false_never_approves(self):
        with tempfile.TemporaryDirectory() as directory:
            runtime=create_runtime({'AICUT_DB':str(Path(directory)/'db')})
            project=runtime.database.create_project({'file_path':'source.mp4'})
            runtime.database.import_analysis(project['project_id'],json.loads(
                (Path(__file__).parent/'fixtures'/'analysis-manifest.json').read_text()))
            server=create_server('127.0.0.1',0,runtime)
            thread=threading.Thread(target=server.serve_forever);thread.start()
            def send(payload):
                request=Request(f'http://127.0.0.1:{server.server_port}/api/episodes/episode-operation/review',
                    data=json.dumps(payload).encode(),headers={'Content-Type':'application/json'})
                with urlopen(request) as response:return json.load(response)
            try:
                for payload in ({'approved':'false'},{'approved':1},{}):
                    with self.assertRaises(HTTPError) as error:send(payload)
                    self.assertEqual(error.exception.code,400)
                    self.assertNotEqual(runtime.database.get_episode('episode-operation')['review_status'],'APPROVED')
                self.assertEqual(send({'approved':False})['review_status'],'CHANGES_REQUESTED')
                self.assertEqual(send({'approved':True})['review_status'],'APPROVED')
            finally:
                server.shutdown();thread.join();server.server_close();runtime.shutdown()
