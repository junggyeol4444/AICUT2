import hashlib
import json
import tempfile
import threading
import unittest
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from backend.database import Database
from backend.social_upload import (MEGABYTE, MetaClient, SocialPublisher, SocialUploadError, TikTokClient,
                                   tiktok_chunk_plan, tiktok_code_challenge)


class FakeResponse:
    def __init__(self, status, payload, headers=None):
        self.status, self.payload, self.headers = status, payload, headers or {}

    def read(self):
        return json.dumps(self.payload).encode()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class FakeOpener:
    """Replays platform replies in order and records every request."""
    def __init__(self, replies):
        self.replies, self.requests = list(replies), []

    def open(self, request, timeout=None):
        body = request.data
        if hasattr(body, 'read'):
            body = body.read()
        self.requests.append({'method': request.get_method(), 'url': request.full_url,
                              'headers': {k.lower(): v for k, v in request.header_items()}, 'body': body})
        status, payload = self.replies.pop(0)
        return FakeResponse(status, payload)


class TikTokTest(unittest.TestCase):
    def test_chunk_plan_follows_the_documented_limits(self):
        self.assertEqual(tiktok_chunk_plan(4 * MEGABYTE), (4 * MEGABYTE, 1))
        chunk, count = tiktok_chunk_plan(50_000_123)
        self.assertEqual((chunk, count), (10 * MEGABYTE, 4))
        self.assertLessEqual(50_000_123 - chunk * (count - 1), 128 * MEGABYTE)
        chunk, count = tiktok_chunk_plan(20 * 1024 * MEGABYTE)
        self.assertLessEqual(count, 1000)
        self.assertTrue(5 * MEGABYTE <= chunk <= 64 * MEGABYTE)
        with self.assertRaises(SocialUploadError):
            tiktok_chunk_plan(0)

    def test_desktop_login_uses_hex_pkce_and_checks_state_and_scope(self):
        opener = FakeOpener([(200, {'access_token': 'act', 'refresh_token': 'rft', 'expires_in': 86400,
                                    'open_id': 'u', 'scope': 'user.info.basic,video.upload'})])
        client = TikTokClient('key', 'secret', 'http://127.0.0.1:8787/api/social/tiktok/oauth/callback', opener=opener)
        query = parse_qs(urlparse(client.authorization_url()).query)
        verifier = client.pending['verifier']
        self.assertEqual(query['code_challenge'][0], hashlib.sha256(verifier.encode()).hexdigest())
        self.assertEqual(tiktok_code_challenge('abc'), hashlib.sha256(b'abc').hexdigest())
        with self.assertRaises(SocialUploadError):
            client.exchange('code', 'wrong-state')
        client.authorization_url()
        client.exchange('code', client.pending['state'])
        body = parse_qs(opener.requests[0]['body'].decode())
        self.assertEqual(body['code_verifier'][0], client.tokens and body['code_verifier'][0])
        self.assertEqual(client.tokens['access_token'], 'act')
        denied = TikTokClient('key', 'secret', 'http://127.0.0.1:1/cb', opener=FakeOpener(
            [(200, {'access_token': 'a', 'scope': 'user.info.basic'})]))
        denied.authorization_url()
        with self.assertRaisesRegex(SocialUploadError, 'video.upload'):
            denied.exchange('code', denied.pending['state'])

    def test_inbox_upload_sends_ordered_ranges_and_reads_status(self):
        with tempfile.TemporaryDirectory() as root:
            video = Path(root) / 'v.mp4'
            video.write_bytes(b'x' * (12 * MEGABYTE))
            opener = FakeOpener([
                (200, {'data': {'upload_url': 'https://open-upload.tiktokapis.com/video/?upload_id=1', 'publish_id': 'p1'}}),
                (201, {}), (200, {'data': {'status': 'PROCESSING_UPLOAD'}}), (200, {'data': {'status': 'SEND_TO_USER_INBOX'}})])
            client = TikTokClient('k', 's', 'r', {'access_token': 'act', 'expires_at': 9e18}, opener=opener)
            result = client.upload(video, sleep=lambda _: None)
        init = json.loads(opener.requests[0]['body'])
        self.assertEqual(init['source_info'], {'source': 'FILE_UPLOAD', 'video_size': 12 * MEGABYTE,
                                               'chunk_size': 10 * MEGABYTE, 'total_chunk_count': 1})
        self.assertEqual(opener.requests[1]['headers']['content-range'], f'bytes 0-{12 * MEGABYTE - 1}/{12 * MEGABYTE}')
        self.assertEqual(result, {'remote_id': 'p1', 'remote_status': 'SEND_TO_USER_INBOX'})
        self.assertNotIn('act', json.dumps(result))


class MetaTest(unittest.TestCase):
    def connected(self, replies):
        opener = FakeOpener([(200, {'access_token': 'short'}), (200, {'access_token': 'long'}),
                             (200, {'data': [{'id': 1, 'name': '내 페이지', 'access_token': 'page-token',
                                              'instagram_business_account': {'id': '178'}}]}), *replies])
        client = MetaClient('app', 'secret', 'http://127.0.0.1:1/cb', opener=opener)
        client.authorization_url()
        client.exchange('code', client.pending['state'])
        return client, opener

    def test_login_collects_page_tokens_and_linked_instagram_account(self):
        client, opener = self.connected([])
        self.assertIn('fb_exchange_token', opener.requests[1]['url'])
        self.assertEqual(client.targets(), {'facebook': [{'id': '1', 'name': '내 페이지'}],
                                            'instagram': [{'id': '178', 'name': '내 페이지', 'page_id': '1'}]})
        business = MetaClient('app', 'secret', 'r', config_id='cfg')
        query = parse_qs(urlparse(business.authorization_url()).query)
        self.assertEqual(query['config_id'], ['cfg'])
        self.assertNotIn('scope', query)

    def test_page_video_is_uploaded_by_server_offsets_and_left_unpublished(self):
        with tempfile.TemporaryDirectory() as root:
            video = Path(root) / 'v.mp4'
            video.write_bytes(b'abcdefghij')
            client, opener = self.connected([
                (200, {'upload_session_id': 's', 'video_id': 'v', 'start_offset': '0', 'end_offset': '6'}),
                (200, {'start_offset': '6', 'end_offset': '10'}), (200, {'start_offset': '10', 'end_offset': '10'}),
                (200, {'success': True})])
            result = client.upload_page_video('1', video, '제목', '설명')
        transfers = [r for r in opener.requests if b'name="upload_phase"\r\n\r\ntransfer' in (r['body'] or b'')]
        self.assertEqual(len(transfers), 2)
        self.assertIn(b'abcdef\r\n', transfers[0]['body'])
        self.assertIn(b'ghij\r\n', transfers[1]['body'])
        self.assertIn(b'name="published"\r\n\r\nfalse', opener.requests[-1]['body'])
        self.assertEqual(result, {'remote_id': 'v', 'remote_status': 'UNPUBLISHED'})

    def test_reel_waits_for_processing_before_publishing(self):
        with tempfile.TemporaryDirectory() as root:
            video = Path(root) / 'v.mp4'
            video.write_bytes(b'reel')
            client, opener = self.connected([
                (200, {'id': 'c1', 'uri': 'https://rupload.facebook.com/ig-api-upload/v26.0/c1'}),
                (200, {'success': True}), (200, {'status_code': 'IN_PROGRESS'}), (200, {'status_code': 'FINISHED'}),
                (200, {'id': 'media-1'})])
            result = client.upload_instagram_reel('178', video, '캡션', sleep=lambda _: None)
        upload = opener.requests[4]
        self.assertEqual((upload['headers']['offset'], upload['headers']['file_size']), ('0', '4'))
        self.assertEqual(upload['headers']['authorization'], 'OAuth page-token')
        self.assertEqual(upload['body'], b'reel')
        self.assertTrue(opener.requests[-1]['url'].endswith('/178/media_publish'))
        self.assertEqual(result['remote_status'], 'PUBLISHED')
        client, opener = self.connected([(200, {'id': 'c1'}), (200, {'success': True}), (200, {'status_code': 'ERROR'})])
        with tempfile.TemporaryDirectory() as root:
            video = Path(root) / 'v.mp4'
            video.write_bytes(b'reel')
            with self.assertRaisesRegex(SocialUploadError, 'ERROR'):
                client.upload_instagram_reel('178', video, '', sleep=lambda _: None)
        self.assertFalse(any(r['url'].endswith('media_publish') for r in opener.requests))


class PublisherGateTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.db = Database(root / 'social.db')
        project = self.db.create_project({'file_path': '/media/live.mkv'})
        manifest = json.loads((Path(__file__).parent / 'fixtures' / 'analysis-manifest.json').read_text())
        self.db.import_analysis(project['project_id'], manifest)
        self.video = root / 'episode.mp4'
        self.video.write_bytes(b'video')
        self.db.set_render_status('episode-operation', 'COMPLETE', str(self.video))

        class Meta:
            def __init__(self, *args, **kwargs):
                self.tokens = {'pages': []}
                self.calls = []
            def targets(self):
                return {'facebook': [{'id': '1', 'name': 'p'}], 'instagram': [{'id': '178', 'name': 'p', 'page_id': '1'}]}
            def upload_instagram_reel(inner, target, path, caption, **kwargs):
                inner.calls.append((target, path, caption))
                return {'remote_id': 'm', 'remote_status': 'PUBLISHED'}
        self.publisher = SocialPublisher(self.db, root, 'secret', client_factory={'tiktok': TikTokClient, 'meta': Meta})
        self.publisher.configure('meta', {'app_id': 'a', 'app_secret': 'meta-app-secret-xyz'}, 8787)

    def test_review_and_public_consent_are_required_before_any_upload(self):
        payload = {'episode_id': 'episode-operation', 'platform': 'instagram', 'target_id': '178', 'caption': 'c'}
        with self.assertRaisesRegex(SocialUploadError, '공개 게시에 동의'):
            self.publisher.create(payload)
        with self.assertRaisesRegex(ValueError, '사람 검수'):
            self.publisher.create({**payload, 'confirm_public': True})
        self.db.review_episode('episode-operation', True)
        with self.assertRaisesRegex(SocialUploadError, '페이지 또는 계정'):
            self.publisher.create({**payload, 'confirm_public': True, 'target_id': '1'})
        job = self.publisher.create({**payload, 'confirm_public': True})
        done = self.publisher.run(job['job_id'], background=False)
        self.assertEqual((done['status'], done['remote_id']), ('COMPLETE', 'm'))
        self.assertEqual(self.publisher.clients['meta'].calls, [('178', str(self.video), 'c')])
        with self.assertRaises(SocialUploadError):
            self.publisher.run(job['job_id'], background=False)

    def test_configuration_is_encrypted_and_restored_without_exposing_secrets(self):
        stored = (Path(self.temp.name) / 'social-accounts.enc').read_text()
        self.assertNotIn('meta-app-secret-xyz', stored)
        restored = SocialPublisher(self.db, Path(self.temp.name), 'secret')
        status = restored.status()
        self.assertTrue(status['facebook']['configured'])
        self.assertNotIn('meta-app-secret-xyz', json.dumps(status))
        self.assertEqual(SocialPublisher(self.db, Path(self.temp.name), '').status()['secure_storage'], False)

    def test_interrupted_upload_is_marked_for_manual_check(self):
        self.db.review_episode('episode-operation', True)
        job = self.db.create_social_upload('episode-operation', 'tiktok', '', '', False)
        self.db.update_social_upload(job['job_id'], status='UPLOADING')
        self.db.recover_social_uploads()
        recovered = self.db.get_social_upload(job['job_id'])
        self.assertEqual(recovered['status'], 'FAILED')
        self.assertIn('게시 여부를 확인', recovered['error'])


if __name__ == '__main__':
    unittest.main()
