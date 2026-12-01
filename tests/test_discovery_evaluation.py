import json
import tempfile
import threading
import unittest
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from backend.database import Database
from backend.discovery_evaluation import EvaluationChanged, read_evaluation, save_evaluation
from backend.server import create_runtime, create_server


class DiscoveryEvaluationTest(unittest.TestCase):
    def setUp(self):
        work=tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.db=Database(Path(work.name)/'db')
        self.project=self.db.create_project({'file_path':'broadcast.mkv'})['project_id']

    def payload(self):
        current=read_evaluation(self.db,self.project)
        return {'snapshot':current['snapshot'],'revision':0,'references':[],'matches':[]}

    def test_empty_analysis_and_verified_no_content_are_distinct(self):
        with self.assertRaises(ValueError):
            save_evaluation(self.db,self.project,self.payload())
        self.db.update_status(self.project,'NO_CONTENT',100,'콘텐츠 없음')
        result=save_evaluation(self.db,self.project,self.payload())['evaluation']
        self.assertIsNone(result['metrics']['precision'])
        self.assertIsNone(result['metrics']['recall'])
        missed={**self.payload(),'revision':1,'references':[{'id':'a','description':'놓친 결말'}]}
        self.assertEqual(save_evaluation(self.db,self.project,missed)['evaluation']['metrics']['recall'],0)

    def test_candidate_duplicates_and_misses_and_concurrent_review(self):
        source=json.loads((Path(__file__).parent/'fixtures'/'analysis-manifest.json').read_text(encoding='utf-8'))
        original=source['candidates'][0]
        source['candidates']=[{**original,'candidate_id':key} for key in ('c1','c2','c3')]
        source['episodes']=[]
        self.db.import_analysis(self.project,source)
        payload={**self.payload(),'references':[{'id':'t1','description':'사건과 반전'},{'id':'t2','description':'재도전'}],
                 'matches':[{'candidate_id':key,'reference_id':ref} for key,ref in [('c1','t1'),('c2','t1'),('c3',None)]]}
        with self.assertRaises(ValueError):
            save_evaluation(self.db,self.project,{**payload,'matches':payload['matches'][:-1]})
        with self.assertRaises(ValueError):
            save_evaluation(self.db,self.project,{**payload,'references':[]})
        saved=save_evaluation(self.db,self.project,payload)
        self.assertEqual(saved['evaluation']['metrics'],{'candidate_count':3,'reference_count':2,
            'true_positive':1,'false_positive':2,'false_negative':1,'duplicate_count':1,'unmatched_count':1,
            'precision':1/3,'recall':1/2})
        self.assertEqual(len(saved['candidates'][0]['events'][0]['mentions']),3)
        with self.assertRaises(EvaluationChanged):
            save_evaluation(self.db,self.project,payload)
        with self.db.connect() as connection:
            connection.execute('UPDATE events SET summary=? WHERE project_id=?',('새 사건 설명',self.project))
        self.assertTrue(read_evaluation(self.db,self.project)['evaluation']['stale'])
        with self.assertRaises(EvaluationChanged):
            save_evaluation(self.db,self.project,{**payload,'revision':1})

    def test_http_routes_allow_review_and_reject_stale_submissions(self):
        self.db.update_status(self.project,'NO_CONTENT',100,'콘텐츠 없음')
        runtime=create_runtime({'AICUT_DB':str(self.db.path)})
        server=create_server('127.0.0.1',0,runtime)
        thread=threading.Thread(target=server.serve_forever)
        thread.start()
        try:
            url=f'http://127.0.0.1:{server.server_port}/api/projects/{self.project}/discovery-evaluation'
            with urlopen(url,timeout=4) as response:data=json.load(response)
            payload={'snapshot':data['snapshot'],'revision':0,'references':[],'matches':[]}
            request=Request(url,data=json.dumps(payload).encode(),headers={'Content-Type':'application/json'})
            with urlopen(request,timeout=4) as response:self.assertEqual(json.load(response)['evaluation']['revision'],1)
            with self.assertRaises(HTTPError) as conflict:urlopen(request,timeout=4)
            self.assertEqual(conflict.exception.code,409)
        finally:
            server.shutdown();thread.join();server.server_close();runtime.shutdown()
