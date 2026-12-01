import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from backend.content_intelligence import validate_reference
from backend.database import Database
from backend.environment import SettingsStore
from backend.reference_queue import ReferenceQueue
from backend.server import create_runtime, create_server


VIDEO_ID = 'abcdefghijk'
URL = 'https://youtu.be/' + VIDEO_ID


def analyzed(job):
    return {'video_id': job['video_id'], 'channel_ref': '참고 채널', 'media_discarded': True,
            'metadata': {'title': '예시', 'sample_count': 3}, 'public_metrics': {'views': 10},
            'patterns': [{'kind': 'FRAMING', 'title': title, 'description': '화면에 보이는 배치',
                          'confidence': .7, 'evidence': [{'at_sec': 4, 'observation': '중앙 자막'}]}
                         for title in ('선택할 패턴', '제외할 패턴')]}


class PublicReferenceQueueTest(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.path = Path(root.name)
        self.settings = SettingsStore(self.path / 'settings.json')
        self.settings.save({**self.settings.load(), 'ollama_model':'text', 'vision_model':'vision'})
        self.db = Database(self.path / 'queue.db')
        self.queue = ReferenceQueue(self.db, self.settings)
        self.addCleanup(self.queue.shutdown)

    def test_review_is_atomic_and_does_not_replace_preexisting_patterns(self):
        old = analyzed({'video_id': VIDEO_ID})
        old['patterns'] = [{**old['patterns'][0], 'title':'기존에 저장된 패턴'}]
        self.db.save_youtube_reference(validate_reference(old))
        with patch.object(self.queue, 'kick'):
            counts = self.queue.enqueue([URL, 'https://www.youtube.com/watch?v=' + VIDEO_ID], 9.5)
        self.assertEqual(counts, {'added':1, 'existing':1})
        with patch.object(self.queue, '_analyze', side_effect=analyzed):
            self.queue.run_pending()
        row, = self.queue.listing()
        self.assertEqual((row['status'], row['pattern_count'], row['title']), ('READY', 2, '예시'))
        self.assertEqual(len(self.db.list_production_patterns()), 1)
        selected = self.queue.get(row['job_id'])['result']['patterns'][0]['pattern_id']
        with self.assertRaises(ValueError):
            self.queue.review(row['job_id'], 'approve', [selected, 'outdated'])
        saved = self.queue.review(row['job_id'], 'approve', [selected])
        self.assertEqual(saved['status'], 'SAVED')
        self.assertEqual({p['title'] for p in self.db.list_production_patterns()}, {'선택할 패턴','기존에 저장된 패턴'})
        with self.assertRaises(ValueError):
            self.queue.review(row['job_id'], 'approve', [selected])

    def test_recovery_retry_and_discard_use_real_sqlite_ownership(self):
        with patch.object(self.queue, 'kick'):
            with self.assertRaises(ValueError):
                self.queue.enqueue([URL, 'https://example.com/test'], 3)
            self.assertFalse(self.queue.listing())
            self.queue.enqueue([URL], 3)
        jid = self.queue.listing()[0]['job_id']
        lock = self.queue.locks.try_acquire('reference-consumer')
        try:
            with self.db.connect() as db:
                db.execute("UPDATE reference_analysis_jobs SET status='RUNNING'")
            with patch.object(self.queue, '_analyze', side_effect=AssertionError):
                self.queue.run_pending()
            self.assertEqual(self.queue.get(jid)['status'], 'RUNNING')
        finally:
            lock.close()
        with patch.object(self.queue, '_analyze', side_effect=ValueError('비공개 영상')):
            self.queue.run_pending()
        self.assertEqual(self.queue.get(jid)['error'], '비공개 영상')
        self.queue.review(jid, 'discard')
        with patch.object(self.queue, 'kick'):
            self.queue.review(jid, 'retry')
        with patch.object(self.queue, '_analyze', return_value={**analyzed({'video_id':VIDEO_ID}),'patterns':[]}):
            self.queue.run_pending()
        self.assertEqual(self.queue.review(jid, 'approve', [])['status'], 'SAVED')
        self.assertEqual(self.db.list_production_patterns(), [])
        self.assertEqual(len(self.db.list_youtube_references()), 1)

    def test_app_http_flow_approves_only_reviewed_patterns(self):
        runtime = create_runtime({'AICUT_DB': str(self.path / 'http.db'), 'AICUT_SETTINGS_FILE':str(self.settings.path),
                                  'AICUT_API_KEY':'local-test'})
        self.addCleanup(runtime.shutdown)
        server = create_server('127.0.0.1', 0, runtime)
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        def close_server():
            server.shutdown()
            thread.join()
            server.server_close()
        self.addCleanup(close_server)
        def request(route, value=None):
            body = json.dumps(value).encode() if value is not None else None
            req = Request(f'http://127.0.0.1:{server.server_port}/api{route}', data=body,
                          headers={'Authorization':'Bearer local-test','Content-Type':'application/json'})
            with urlopen(req, timeout=5) as response:
                return json.load(response)
        with patch.object(runtime.reference_queue,'kick'):
            self.assertEqual(request('/reference-queue', {'urls':[URL],'sample_interval_sec':5})['added'], 1)
        with patch.object(runtime.reference_queue,'_analyze',side_effect=analyzed):
            runtime.reference_queue.run_pending()
        job = request('/reference-queue')[0]
        base = '/reference-queue/' + job['job_id']
        chosen = request(base)['result']['patterns'][1]['pattern_id']
        self.assertFalse(request('/knowledge/patterns'))
        with self.assertRaises(HTTPError) as bad:
            request(base+'/approve', {'pattern_ids':['absent']})
        self.assertEqual(bad.exception.code, 400)
        self.assertEqual(request(base+'/approve', {'pattern_ids':[chosen]})['status'], 'SAVED')
        self.assertEqual([p['pattern_id'] for p in request('/knowledge/patterns')], [chosen])
