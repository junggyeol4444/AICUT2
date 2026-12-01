import json
import tempfile
import threading
import unittest
from pathlib import Path
from urllib.request import Request, urlopen
from urllib.error import HTTPError
from backend.server import create_runtime, create_server


class ReferenceApiTest(unittest.TestCase):
    def test_reference_routes_round_trip_and_reject_private_data(self):
        with tempfile.TemporaryDirectory() as directory:
            runtime = create_runtime({'AICUT_DB': str(Path(directory) / 'test.db'),
                                      'AICUT_API_KEY': 'test-key'})
            server = create_server('127.0.0.1', 0, runtime)
            thread = threading.Thread(target=server.serve_forever)
            thread.start()
            def request(route, payload=None):
                req = Request(f'http://127.0.0.1:{server.server_port}/api{route}',
                              data=json.dumps(payload).encode() if payload is not None else None,
                              headers={'Content-Type': 'application/json', 'Authorization': 'Bearer test-key'})
                with urlopen(req) as response:
                    return json.load(response)
            try:
                settings = request('/runtime/settings')
                self.assertFalse(settings['stt_enabled'])
                saved_settings = request('/runtime/settings', {**settings, 'model': 'base', 'language': ''})
                self.assertEqual(saved_settings['model'], 'base')
                self.assertEqual(request('/runtime/settings')['language'], '')
                self.assertEqual(request('/runtime/tools/ffmpeg')['status'], 'IDLE')
                payload = {'video_id': 'test-video', 'patterns': [{
                    'kind': 'STORY', 'title': 'Pattern', 'description': 'Description',
                    'confidence': .8, 'evidence': [{'start_sec': 0, 'end_sec': 2}]}]}
                saved = request('/references', payload)
                self.assertEqual(request('/references')[0]['reference_id'], saved['reference_id'])
                self.assertEqual(len(request('/knowledge/patterns?kind=STORY')), 1)
                self.assertEqual(request('/knowledge/patterns?kind=OTHER'), [])
                request('/references', payload)
                self.assertEqual(len(request('/references')), 1)
                with self.assertRaises(HTTPError) as error:
                    request('/references', {**payload, 'metadata': {'nested': {'ctr': .5}}})
                self.assertEqual(error.exception.code, 400)
                with self.assertRaises(HTTPError) as error:
                    request('/references', {**payload, 'metadata': {'nested': {'averageViewDuration': 20}}})
                self.assertEqual(error.exception.code, 400)
                one=request('/references', {**payload, 'video_id': 'https://youtu.be/abcdefghijk'})
                two=request('/references', {**payload, 'video_id': 'https://www.youtube.com/watch?v=abcdefghijk'})
                self.assertEqual(one['reference_id'],two['reference_id'])
            finally:
                server.shutdown()
                thread.join()
                server.server_close()
                runtime.shutdown()
