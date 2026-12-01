import io
import json
import unittest
from datetime import datetime, timezone
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlparse

from backend.reference_discovery import (ReferenceSearchError, YouTubeReferenceSearch, iso_duration_seconds,
                                         validate_search)


class FakeYouTube:
    def __init__(self):
        self.requests = []

    def __call__(self, request, timeout=None):
        url = urlparse(request.full_url)
        params = {key: values[0] for key, values in parse_qs(url.query).items()}
        self.requests.append((url.path, params, request.headers.get('Authorization')))
        if url.path.endswith('/search'):
            body = {'items': [{'id': {'videoId': 'aaaaaaaaaaa'}}, {'id': {'videoId': 'bbbbbbbbbbb'}},
                              {'id': {'channelId': 'UCxxxxxxxxxxxxxxxxxxxxxx'}}]}
        else:
            body = {'items': [{'id': 'aaaaaaaaaaa', 'snippet': {'title': '마크 하드코어 1일차', 'channelId': 'UC1',
                                                                 'channelTitle': '채널', 'publishedAt': '2026-11-01T00:00:00Z',
                                                                 'thumbnails': {'high': {'url': 'https://i.ytimg.com/a.jpg'}}},
                               'statistics': {'viewCount': '1200', 'commentCount': '30'},
                               'contentDetails': {'duration': 'PT1H2M3S'}}]}
        return io.BytesIO(json.dumps(body).encode())


class ReferenceDiscoveryTest(unittest.TestCase):
    def test_search_returns_public_statistics_without_inventing_hidden_counts(self):
        fake = FakeYouTube()
        client = YouTubeReferenceSearch(lambda: 'token', opener=fake,
                                        now=lambda: datetime(2026, 12, 1, tzinfo=timezone.utc))
        result = client.search({'query': '마인크래프트 하드코어', 'order': 'viewCount', 'max_results': 5,
                                'published_within_days': 30, 'video_duration': 'long'})
        search_path, search, auth = fake.requests[0]
        self.assertEqual((search['type'], search['order'], search['maxResults'], search['videoDuration']),
                         ('video', 'viewCount', '5', 'long'))
        self.assertEqual(search['publishedAfter'], '2026-11-01T00:00:00Z')
        self.assertEqual(auth, 'Bearer token')
        self.assertEqual(fake.requests[1][1]['id'], 'aaaaaaaaaaa,bbbbbbbbbbb')
        # A video that vanished between the two calls is skipped.
        self.assertEqual(len(result['videos']), 1)
        video = result['videos'][0]
        self.assertEqual((video['view_count'], video['like_count'], video['comment_count']), (1200, None, 30))
        self.assertEqual(video['duration_sec'], 3723)
        self.assertEqual(video['url'], 'https://www.youtube.com/watch?v=aaaaaaaaaaa')

    def test_invalid_requests_and_quota_errors_are_reported(self):
        for bad in ({}, {'query': 'x', 'channel_id': 'abc'}, {'query': 'x', 'max_results': 50},
                    {'query': 'x', 'order': 'random'}, {'query': 'x', 'published_within_days': 0}):
            with self.assertRaises(ReferenceSearchError):
                validate_search(bad)

        def quota(request, timeout=None):
            raise HTTPError(request.full_url, 403, 'Forbidden', {}, io.BytesIO(b'{"error":{"errors":[{"reason":"quotaExceeded"}]}}'))
        with self.assertRaisesRegex(ReferenceSearchError, '사용량'):
            YouTubeReferenceSearch(lambda: 't', opener=quota).search({'query': 'x'})
        self.assertIsNone(iso_duration_seconds('P0D'.replace('0D', '')))
        self.assertEqual(iso_duration_seconds('PT45S'), 45)

    def test_api_asks_for_youtube_connection_first(self):
        import json
        import tempfile
        import threading
        from pathlib import Path
        from urllib.request import Request, urlopen
        from backend.server import create_runtime, create_server
        with tempfile.TemporaryDirectory() as directory:
            runtime = create_runtime({'AICUT_DB': str(Path(directory) / 'test.db'), 'AICUT_API_KEY': 'k'})
            server = create_server('127.0.0.1', 0, runtime)
            thread = threading.Thread(target=server.serve_forever)
            thread.start()
            try:
                request = Request(f'http://127.0.0.1:{server.server_port}/api/reference-search',
                                  data=json.dumps({'query': '마인크래프트'}).encode(),
                                  headers={'Content-Type': 'application/json', 'Authorization': 'Bearer k'})
                with self.assertRaises(HTTPError) as error:
                    urlopen(request)
                self.assertEqual(error.exception.code, 400)
                self.assertIn('YouTube', json.load(error.exception)['message'])
            finally:
                server.shutdown()
                thread.join()
                server.server_close()
                runtime.shutdown()


if __name__ == '__main__':
    unittest.main()
