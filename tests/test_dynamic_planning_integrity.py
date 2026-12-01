import json
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace

from backend.database import Database
from backend.pipeline import PipelineManager


class DynamicPlanningIntegrityTest(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.db=Database(Path(self.temp.name)/'test.db')
        self.project=self.db.create_project({'file_path':'/media/live.mkv'})
        self.pid=self.project['project_id']
        self.media={'duration_sec':5000,'width':1920,'height':1080,'audio_tracks':0}
        self.db.set_media_info(self.pid,self.media)
        self.old=json.loads((Path(__file__).parent/'fixtures'/'analysis-manifest.json').read_text(encoding='utf-8'))
        self.db.import_analysis(self.pid,self.old)
        self.db.set_render_status('episode-operation','COMPLETE','/output/old.mp4')
        self.db.review_episode('episode-operation',True)
        self.options={'planner_executable':['planner']}

    def manager(self,plan):
        manager=PipelineManager(self.db,probe=lambda _:SimpleNamespace(to_dict=lambda:self.media),plan=plan)
        self.addCleanup(manager.shutdown)
        return manager

    def planned(self,data):
        episode=json.loads(json.dumps(self.old['episodes'][0]))
        return {'manifest':{'events':data['events'],'candidates':data['candidates'],
                            'episodes':[episode]},'episodes':[episode]}

    def test_candidate_review_replans_without_duplicating_evidence_or_overwriting_video(self):
        calls=[]
        def plan(_command,data,*_args):
            calls.append(data)
            return self.planned(data)
        manager=self.manager(plan)
        manager._run(self.pid,self.options,True,threading.Event())
        manager._run(self.pid,self.options,True,threading.Event())
        self.assertEqual(len(calls),1)
        self.assertEqual(len(self.db.list_episodes(self.pid)),2)
        self.assertEqual(len(self.db.list_events(self.pid)),1)
        self.assertEqual(len(self.db.list_candidates(self.pid)),1)
        self.db.review_candidate('candidate-operation','HOLD','직접 재검토')
        manager._run(self.pid,self.options,True,threading.Event())
        self.assertEqual(len(calls),2)
        self.assertEqual(calls[-1]['candidates'][0]['user_feedback'],'직접 재검토')
        self.assertEqual(len(self.db.list_events(self.pid)),1)
        self.assertEqual(len(self.db.list_candidates(self.pid)),1)
        self.assertEqual(len(self.db.list_episodes(self.pid)),3)
        self.assertEqual(self.db.get_episode('episode-operation')['output_mp4_path'],'/output/old.mp4')
        self.assertEqual(self.db.get_episode('episode-operation')['review_status'],'APPROVED')

    def test_concurrent_candidate_review_rejects_stale_plan(self):
        def plan(_command,data,*_args):
            self.db.review_candidate('candidate-operation','HOLD','직접 수정')
            return self.planned(data)
        self.manager(plan)._run(self.pid,self.options,False,threading.Event())
        self.assertEqual(self.db.get_project(self.pid)['status'],'FAILED')
        self.assertEqual(len(self.db.list_episodes(self.pid)),1)
        self.assertEqual(self.db.list_candidates(self.pid)[0]['user_feedback'],'직접 수정')
        self.assertEqual(self.db.get_episode('episode-operation')['output_mp4_path'],'/output/old.mp4')

    def test_changed_retrieved_scenes_replans_with_current_source_times(self):
        calls=[]
        def plan(_command,data,*_args):
            calls.append(data)
            return self.planned(data)
        manager=self.manager(plan)
        manager._run(self.pid,self.options,True,threading.Event())
        self.db.replace_retrieved_scenes(self.pid,[{'candidate_id':'candidate-operation',
            'start_sec':14,'end_sec':16,'score':.8,'scene_role':'맥락','reasons':['대사']}])
        manager._run(self.pid,self.options,True,threading.Event())
        self.assertEqual(len(calls),2)
        self.assertEqual(calls[0]['retrieved_scenes'],[])
        self.assertEqual(calls[1]['retrieved_scenes'][0]['start_sec'],14)
        self.assertEqual(self.db.get_episode('episode-operation')['review_status'],'APPROVED')

    def test_concurrent_episode_deletion_does_not_recreate_it(self):
        def plan(_command,data,*_args):
            with self.db.connect() as connection:
                connection.execute('DELETE FROM episodes WHERE episode_id=?',('episode-operation',))
            return self.planned(data)
        self.manager(plan)._run(self.pid,self.options,False,threading.Event())
        self.assertEqual(self.db.get_project(self.pid)['status'],'FAILED')
        self.assertEqual(self.db.list_episodes(self.pid),[])
        self.assertEqual(len(self.db.list_candidates(self.pid)),1)

    def test_changed_or_new_candidate_from_planner_is_not_silently_merged(self):
        for change in ('modified','new'):
            with self.subTest(change=change):
                def plan(_command,data,*_args):
                    result=self.planned(data)
                    result=json.loads(json.dumps(result))
                    if change=='modified':result['manifest']['candidates'][0]['summary']='다른 내용'
                    else:result['manifest']['candidates'].append({**result['manifest']['candidates'][0],
                                                                  'candidate_id':'new'})
                    return result
                self.manager(plan)._run(self.pid,self.options,False,threading.Event())
                self.assertEqual(self.db.get_project(self.pid)['status'],'FAILED')
                self.assertEqual(len(self.db.list_episodes(self.pid)),1)
                self.assertEqual(len(self.db.list_candidates(self.pid)),1)
                self.assertEqual(self.db.get_episode('episode-operation')['review_status'],'APPROVED')
