import copy
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace

from backend.database import Database
from backend.pipeline import PipelineManager


def discovery_manifest(summary):
    if not summary:
        return {'events': [], 'candidates': [], 'episodes': []}
    return {'events': [{'event_id':'ev', 'summary':summary}],
            'candidates':[{'candidate_id':'can','summary':summary,'event_ids':['ev'],
                           'decision':'MAKE','independence_score':0.7,'decision_reason':'방송 대사'}],
            'episodes':[]}


class DiscoveryStateTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.db = Database(self.root / 'project.db')
        self.pid = self.db.create_project({'file_path':'/media/live.mkv'})['project_id']
        self.media = {'duration_sec':10,'width':1920,'height':1080,'audio_tracks':0}
        self.options = {'discovery_executable':['external'],'output_directory':str(self.root)}
        self.calls = []
        self.worker = lambda data: discovery_manifest(data['transcript'][0]['text'] if data['transcript'] else '')
        def discover(_command,data,*_args):
            self.calls.append(copy.deepcopy(data))
            return {'manifest':self.worker(data)}
        self.manager = PipelineManager(self.db,probe=lambda _:SimpleNamespace(to_dict=lambda:self.media),
                                       discover=discover)
        self.addCleanup(self.manager.shutdown)

    def analyze(self):
        self.manager._run(self.pid,self.options,True,threading.Event())
        return self.db.get_project(self.pid)

    def transcript(self, text):
        self.db.replace_transcript(self.pid,[{'track_index':0,'start_sec':1,'end_sec':2,
                                              'speaker_tag':'진행자','text':text,'confidence':0.9,'words':[]}])

    def test_empty_or_positive_result_tracks_changed_transcript_and_observations(self):
        self.assertEqual(self.analyze()['status'],'NO_CONTENT')
        self.transcript('처음 내용')
        self.analyze()
        self.assertEqual(self.db.list_events(self.pid)[0]['summary'],'처음 내용')
        self.analyze()
        self.assertEqual(len(self.calls),2)
        self.transcript('정정한 내용')
        self.analyze()
        self.assertEqual([r['summary'] for r in self.db.list_events(self.pid)],['정정한 내용'])
        self.assertEqual(len(self.db.list_candidates(self.pid)),1)
        self.db.replace_observations(self.pid,'VISION',[{'kind':'FRAME','start_sec':1,'end_sec':2,
                                                         'payload':{'description':'화면에서 관찰한 변화'}}])
        self.analyze()
        self.analyze()
        self.assertEqual(len(self.calls),4)
        self.assertEqual(self.calls[-1]['observations'][0]['payload']['description'],'화면에서 관찰한 변화')
        self.worker = lambda _: discovery_manifest('')
        self.transcript('근거 없음')
        self.assertEqual(self.analyze()['status'],'NO_CONTENT')
        self.assertEqual(self.db.list_candidates(self.pid),[])

    def test_reviewed_candidate_kept_and_same_result_can_gain_another_candidate(self):
        self.transcript('기존 구간')
        self.analyze()
        self.db.review_candidate('can','REJECT','직접 확인')
        def additive(_data):
            manifest = discovery_manifest('기존 구간')
            manifest['candidates'].append({**manifest['candidates'][0],'candidate_id':'new','summary':'별도 주제'})
            return manifest
        self.worker = additive
        self.analyze()
        self.analyze()
        self.assertEqual(len(self.calls),2)
        self.assertEqual(self.calls[-1]['reviewed_candidate_ids'],['can'])
        candidates = {item['candidate_id']:item for item in self.db.list_candidates(self.pid)}
        self.assertEqual(set(candidates),{'can','new'})
        self.assertEqual((candidates['can']['decision'],candidates['can']['user_feedback']),('REJECT','직접 확인'))
        self.assertEqual(len(self.db.list_events(self.pid)),1)
        self.transcript('이전 근거가 사라짐')
        self.worker = lambda _:discovery_manifest('')
        self.assertEqual(self.analyze()['status'],'EVALUATING')
        self.assertEqual(len(self.db.list_candidates(self.pid)),2)

    def test_changes_during_worker_do_not_apply_old_result(self):
        self.transcript('수정 전')
        def change(data):
            self.transcript('수정 후')
            return discovery_manifest(data['transcript'][0]['text'])
        self.worker=change
        self.assertEqual(self.analyze()['status'],'FAILED')
        self.assertEqual(self.db.list_events(self.pid),[])
        self.worker=lambda data:discovery_manifest(data['transcript'][0]['text'])
        self.analyze()
        self.assertEqual(self.db.list_events(self.pid)[0]['summary'],'수정 후')

    def test_downstream_search_is_context_for_next_pass_but_does_not_restart_it(self):
        self.transcript('구간')
        self.analyze()
        self.db.replace_retrieved_scenes(self.pid,[{'candidate_id':'can','start_sec':1,'end_sec':2,
            'query':'원인','score':0.6,'scene_role':'맥락','reasons':['대사']}])
        self.analyze()
        self.assertEqual(len(self.calls),1)
        self.transcript('다른 구간')
        self.assertEqual(self.analyze()['status'],'EVALUATING')
        self.assertEqual(self.calls[-1]['retrieved_scenes'][0]['query'],'원인')
        self.assertEqual(self.db.list_events(self.pid)[0]['summary'],'구간')

    def test_legacy_unowned_positive_checkpoint_keeps_existing_material(self):
        self.db.set_media_info(self.pid,self.media)
        old = discovery_manifest('이전')
        self.db.import_analysis(self.pid,old)
        self.db.save_pipeline_step(self.pid,'CONTENT_DISCOVERY','COMPLETE',82,
                                   output={'manifest':old},input_hash='legacy')
        self.transcript('정정')
        self.assertEqual(self.analyze()['status'],'EVALUATING')
        self.assertEqual(self.calls,[])
        self.assertEqual(self.db.list_events(self.pid)[0]['summary'],'이전')
