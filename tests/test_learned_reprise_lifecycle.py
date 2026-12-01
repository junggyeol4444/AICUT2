import tempfile
import unittest
import uuid
from pathlib import Path

from backend.database import Database


class LearnedRepriseLifecycleTest(unittest.TestCase):
    key = 'learned_dialogue_reuse_review'

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.db = Database(self.root / 'project.db')
        self.project = self.db.create_project({'file_path':'방송.mkv'})['project_id']
        self.db.set_media_info(self.project, {'duration_sec':20})
        self.review = {'decision':'APPROVE','reason':'복구 장면 뒤에 앞선 발언을 다시 듣는다.',
                       'placements':[{'quote':'꺼졌어','after_chapter_id':'복구'}]}
        self.timeline = [
            {'source_start_sec':start,'source_end_sec':end,'pacing_mode':mode,'scene_role':'대사'}
            for start,end,mode in [(0,2,'KEEP'),(3,4,'CUT'),(10,12,'KEEP'),(0,2,'KEEP')]]
        self.episode = {'episode_id':'ep','target_type':'LONG','candidate_ids':[],
                        'planned_duration_sec':6,'timeline':self.timeline,'metadata':{self.key:self.review}}
        self.db.import_analysis(self.project, {'episodes':[self.episode]})

    def metadata(self, episode='ep'):
        return self.db.get_episode(episode)['metadata']

    def pace(self, changes):
        self.db.apply_pacing_decisions(self.project, [
            {'episode_id':'ep','sequence_order':index,'pacing_mode':mode,'reason':'구간 조정'}
            for index,mode in changes])

    def test_clone_and_pacing_preserve_review_only_for_same_playback(self):
        version = self.db.create_episode_version('ep',str(uuid.uuid4()),None,str(self.root))['episode_id']
        self.pace([(1,'TRIM'),(2,'CUT'),(3,'CUT'),(3,'KEEP')])
        self.assertEqual(self.metadata()[self.key], self.review)
        self.pace([(4,'CUT')])
        self.assertNotIn(self.key,self.metadata())
        self.assertEqual(self.metadata(version)[self.key], self.review)
        self.pace([(4,'KEEP')])
        self.assertNotIn(self.key,self.metadata())
        copy_after_change = self.db.create_episode_version('ep',str(uuid.uuid4()),None,str(self.root))['episode_id']
        self.assertNotIn(self.key,self.metadata(copy_after_change))

    def test_reactivated_cut_and_stale_metadata_writes(self):
        stale = self.metadata()
        self.pace([(2,'KEEP')])
        self.assertNotIn(self.key,self.metadata())
        self.db.update_episode_metadata('ep',{**stale,'title':'새 제목'})
        self.db.set_episode_package('ep',{**stale,'description':'새 설명'})
        self.db.complete_episode_render('ep',str(self.root/'out.mp4'),stale)
        self.assertNotIn(self.key,self.metadata())
        self.assertEqual(self.metadata()['title'],'새 제목')
        self.assertEqual(self.metadata()['description'],'새 설명')

    def test_replace_edit_requires_current_review(self):
        edited = {**self.episode, 'timeline':self.timeline[:3], 'planned_duration_sec':4}
        self.db.replace_episode_edit('ep',edited)
        self.assertNotIn(self.key,self.metadata())  # Worker echoed the entire old metadata.
        fresh = {'decision':'SKIP','reason':'수정한 순서로 다시 검토'}
        self.db.replace_episode_edit('ep',{**edited,'metadata':{self.key:fresh}})
        self.assertEqual(self.metadata()[self.key],fresh)
        self.db.update_episode_metadata('ep',{self.key:self.review})
        self.db.set_episode_package('ep',{self.key:self.review})
        self.assertEqual(self.metadata()[self.key],fresh)
        self.db.replace_episode_edit('ep',{**edited,'metadata':{}})
        self.assertNotIn(self.key,self.metadata())

    def test_failed_pacing_transaction_keeps_both_review_and_timeline(self):
        with self.assertRaises(ValueError):
            self.pace([(4,'CUT'),(99,'KEEP')])
        self.assertEqual(self.metadata()[self.key],self.review)
        self.assertEqual(self.db.get_timeline('ep')[-1]['pacing_mode'],'KEEP')
