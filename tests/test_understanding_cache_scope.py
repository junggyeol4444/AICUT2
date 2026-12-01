import json
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from backend.database import Database
from backend.pipeline import PipelineManager


class UnderstandingCacheScopeTest(unittest.TestCase):
    def test_disabled_vision_memory_change_replans_once_and_preserves_old_episode(self):
        with tempfile.TemporaryDirectory() as directory:
            database=Database(Path(directory)/'pipeline.db')
            project=database.create_project({'file_path':'/media/live.mkv'});pid=project['project_id']
            media={'duration_sec':10,'width':1920,'height':1080,'audio_tracks':0}
            database.set_media_info(pid,media)
            database.replace_understanding_windows(pid,[{'start_sec':0,'end_sec':10,
                'summary':'기존 화면과 대사의 출처 미분리 요약','memory':{}}])
            template={'schema_version':1,'events':[],
                'candidates':[{'candidate_id':'c','summary':'대사','event_ids':[],
                    'independence_score':1,'decision':'MAKE','decision_reason':'근거'}],
                'episodes':[{'episode_id':'e','candidate_ids':['c'],'target_type':'LONG',
                    'timeline':[{'source_start_sec':1,'source_end_sec':2,'scene_role':'맥락',
                                 'pacing_mode':'KEEP'}]}]}
            inputs=[]
            def produce(_command,data,*_args):
                inputs.append(data)
                return {'manifest':json.loads(json.dumps(template))}
            manager=PipelineManager(database,probe=lambda _:SimpleNamespace(to_dict=lambda:media),produce=produce)
            options={'producer_executable':['python','backend/local_ai.py','produce','--ollama-model','text']}
            try:
                with patch('backend.pipeline._local_producer_model_cache_identity',return_value={'model':'same'}):
                    manager._run(pid,options,True,threading.Event())
                    self.assertEqual(len(inputs),1)
                    database.set_render_status('e','COMPLETE','/output/old.mp4')
                    database.review_episode('e',True)
                    original_timeline=database.get_timeline('e')
                    manager._run(pid,{**options,'vision_analysis':False},True,threading.Event())
                    self.assertEqual(len(inputs),2)
                    self.assertTrue(inputs[0]['understanding_windows'])
                    self.assertEqual(inputs[1]['understanding_windows'],[])
                    episodes=database.list_episodes(pid)
                    self.assertEqual(len(episodes),2)
                    new=next(item for item in episodes if item['episode_id']!='e')
                    self.assertIn('understanding_context_exclusion',new['metadata'])
                    manager._run(pid,{**options,'vision_analysis':False},True,threading.Event())
                self.assertEqual(len(inputs),2)
                self.assertEqual(len(database.list_episodes(pid)),2)
                self.assertEqual(database.get_episode('e')['output_mp4_path'],'/output/old.mp4')
                self.assertEqual(database.get_episode('e')['review_status'],'APPROVED')
                self.assertEqual(database.get_timeline('e'),original_timeline)
                self.assertEqual(len(database.analysis_input(pid)['understanding_windows']),1)
            finally:manager.shutdown()
