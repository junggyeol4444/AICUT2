import json
import io
import tempfile
import threading
import unittest
from datetime import datetime, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError

from backend.database import Database
from backend.upload import (
    QuotaExceeded,
    ExpiredUploadSession,
    TransientUploadError,
    UploadCancelled,
    UploadError,
    UploadManager,
    YouTubeResumableClient,
    next_quota_reset,
    transient_retry_at,
)


class FakeClient:
    def __init__(self, error=None):
        self.error = error
        self.calls = []

    def upload(self, file_path, metadata, privacy_status):
        self.calls.append((file_path, metadata, privacy_status))
        if self.error:
            raise self.error
        return "youtube-video-123"


class FakeResponse:
    def __init__(self, payload=b"", *, code=200, headers=None):
        self.payload, self.code, self.status = payload, code, code
        self.headers = headers or {}

    def read(self):
        return self.payload


class UploadTest(unittest.TestCase):
    def test_resubmitting_completed_job_keeps_the_completed_result(self):
        self.db.set_upload_status(self.upload['upload_id'],'COMPLETE',youtube_video_id='finished-video')
        client=FakeClient();manager=UploadManager(self.db,client)
        self.assertFalse(manager.submit(self.upload['upload_id']))
        manager.shutdown()
        job=self.db.list_uploads()[0]
        self.assertEqual((job['status'],job['youtube_video_id']),('COMPLETE','finished-video'))
        self.assertEqual(client.calls,[])

    def test_rerender_invalidates_review_and_old_upload_session(self):
        self.db.set_upload_progress(self.upload['upload_id'],'https://upload.example/old',100)
        self.db.set_render_status('episode-operation','RUNNING')
        episode=self.db.get_episode('episode-operation')
        self.assertEqual(episode['review_status'],'PENDING')
        job=self.db.list_uploads(include_resume_state=True)[0]
        self.assertEqual(job['status'],'FAILED')
        self.assertIsNone(job['upload_session_url'])
        self.assertEqual(job['uploaded_bytes'],0)
        self.db.set_render_status('episode-operation','COMPLETE','/output/new.mp4')
        self.db.review_episode('episode-operation',True)
        with self.assertRaises(ValueError):self.db.set_upload_status(self.upload['upload_id'],'UPLOADING')
        client=FakeClient();manager=UploadManager(self.db,client)
        manager.submit(self.upload['upload_id']);manager.shutdown()
        self.assertEqual(client.calls,[])
        self.assertIn('검수',self.db.list_uploads()[0]['error_message'])

    def test_active_upload_prevents_replacing_its_reviewed_video(self):
        self.db.set_upload_status(self.upload['upload_id'],'UPLOADING')
        with self.assertRaisesRegex(ValueError,'업로드 중'):
            self.db.set_render_status('episode-operation','RUNNING')
        with self.assertRaisesRegex(ValueError,'업로드 중'):
            self.db.set_render_status('episode-operation','RENDERING')
        with self.assertRaisesRegex(ValueError,'업로드 중'):
            self.db.review_episode('episode-operation',False)
        episode=self.db.get_episode('episode-operation')
        manifest=json.loads((Path(__file__).parent/'fixtures'/'analysis-manifest.json').read_text())
        with self.assertRaisesRegex(ValueError,'업로드 중'):
            self.db.import_analysis(episode['project_id'],manifest)
        self.assertEqual(self.db.get_episode('episode-operation'),episode)
        self.assertEqual(self.db.list_uploads()[0]['status'],'UPLOADING')
        self.assertEqual((episode['review_status'],episode['render_status']),('APPROVED','COMPLETE'))

    def test_withdrawing_review_stops_queued_upload_before_client_call(self):
        self.db.review_episode('episode-operation',False)
        client=FakeClient();manager=UploadManager(self.db,client)
        manager.submit(self.upload['upload_id']);manager.shutdown()
        self.assertEqual(client.calls,[])

    def test_direct_render_requires_review_of_the_new_finished_video(self):
        self.db.set_render_status('episode-operation','RENDERING')
        self.assertEqual(self.db.get_episode('episode-operation')['review_status'],'PENDING')
        self.assertEqual(self.db.list_uploads()[0]['status'],'FAILED')
        with self.assertRaisesRegex(ValueError,'영상 저장이 끝난 뒤'):
            self.db.review_episode('episode-operation', True)
        self.db.set_render_status('episode-operation','COMPLETE','/output/new.mp4')
        self.assertEqual(self.db.get_episode('episode-operation')['review_status'],'PENDING')
        self.assertEqual(self.db.review_episode('episode-operation',True)['review_status'],'APPROVED')

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.temp.name) / "upload.db")
        project = self.db.create_project({"file_path": "/media/live.mkv"})
        manifest = json.loads((Path(__file__).parent / "fixtures" / "analysis-manifest.json").read_text())
        self.db.import_analysis(project["project_id"], manifest)
        self.db.review_episode("episode-operation", True)
        self.db.set_render_status("episode-operation", "COMPLETE", "/output/episode.mp4")
        self.upload = self.db.queue_upload("episode-operation")

    def tearDown(self):
        self.temp.cleanup()

    def test_successful_upload_records_video_id(self):
        client = FakeClient()
        manager = UploadManager(self.db, client)
        self.assertTrue(manager.submit(self.upload["upload_id"]))
        manager.shutdown()
        job = self.db.list_uploads()[0]
        self.assertEqual((job["status"], job["youtube_video_id"]), ("COMPLETE", "youtube-video-123"))
        self.assertEqual(client.calls[0][2], "PRIVATE")
        published = self.db.record_upload_publication(self.upload["upload_id"], "PUBLIC")
        thumbnail = self.db.record_thumbnail_uploaded(self.upload["upload_id"])
        self.assertEqual(published["publication_status"], "PUBLIC")
        self.assertIsNotNone(thumbnail["thumbnail_uploaded_at"])

    def test_quota_retry_uses_next_pacific_midnight(self):
        # 2026-08-27 is PDT (UTC-7), so the next PT midnight is 07:00 UTC.
        reset = next_quota_reset(datetime(2026, 8, 27, 20, tzinfo=timezone.utc))
        self.assertEqual(reset, datetime(2026, 8, 28, 7, tzinfo=timezone.utc))
        client = FakeClient(QuotaExceeded("quotaExceeded"))
        manager = UploadManager(self.db, client)
        manager.submit(self.upload["upload_id"])
        manager.shutdown()
        job = self.db.list_uploads()[0]
        self.assertEqual(job["status"], "RETRY_QUEUED")
        self.assertIsNotNone(job["retry_at"])

    def test_winter_reset_observes_pacific_standard_time(self):
        reset = next_quota_reset(datetime(2026, 12, 15, 20, tzinfo=timezone.utc))
        self.assertEqual(reset, datetime(2026, 12, 16, 8, tzinfo=timezone.utc))

    def test_duplicate_submission_is_rejected_while_active(self):
        class BlockingClient(FakeClient):
            def upload(inner, *args):
                import time
                time.sleep(.05)
                return super(BlockingClient, inner).upload(*args)
        manager = UploadManager(self.db, BlockingClient())
        self.assertTrue(manager.submit(self.upload["upload_id"]))
        self.assertFalse(manager.submit(self.upload["upload_id"]))
        manager.shutdown()

    def test_resumable_client_uploads_chunks_and_reports_progress(self):
        calls, progress = [], []

        def opener(request):
            calls.append(request)
            if request.get_method() == "POST":
                return FakeResponse(headers={"Location": "https://upload.example/session"})
            if len(calls) == 2:
                return FakeResponse(code=308, headers={"Range": "bytes=0-262143"})
            return FakeResponse(json.dumps({"id": "video-real-1"}).encode())

        with tempfile.TemporaryDirectory() as directory:
            video = Path(directory) / "episode.mp4"
            video.write_bytes(b"x" * 300_000)
            client = YouTubeResumableClient(
                "access-token", chunk_size=256 * 1024, opener=opener,
                progress=lambda sent, total: progress.append((sent, total)),
            )
            video_id = client.upload(str(video), {
                "title_options": ["선택 제목", "B", "C"], "description": "설명", "tags": ["게임"],
            }, "PRIVATE")
        self.assertEqual(video_id, "video-real-1")
        self.assertEqual([request.get_method() for request in calls], ["POST", "PUT", "PUT"])
        self.assertEqual(calls[1].get_header("Content-range"), "bytes 0-262143/300000")
        self.assertEqual(progress[-1], (300_000, 300_000))

    def test_resumable_client_stops_before_next_chunk_when_cancelled(self):
        calls = []
        cancelled = threading.Event()

        def opener(request):
            calls.append(request)
            if request.get_method() == "POST":
                return FakeResponse(headers={"Location": "https://upload.example/session"})
            return FakeResponse(code=308, headers={"Range": "bytes=0-262143"})

        def progress(_sent, _total):
            cancelled.set()

        with tempfile.TemporaryDirectory() as directory:
            video = Path(directory) / "episode.mp4"
            video.write_bytes(b"x" * 300_000)
            client = YouTubeResumableClient(
                "access-token", chunk_size=256 * 1024, opener=opener, progress=progress,
            )
            with self.assertRaises(UploadCancelled):
                client.upload(
                    str(video), {"selected_title": "title"}, "PRIVATE",
                    cancel_event=cancelled,
                )
        self.assertEqual([request.get_method() for request in calls], ["POST", "PUT"])

    def test_resumable_client_continues_from_persisted_session_and_offset(self):
        calls = []

        def opener(request):
            calls.append(request)
            if request.get_header('Content-range') == 'bytes */300000':
                return FakeResponse(code=308, headers={'Range':'bytes=0-262143'})
            return FakeResponse(json.dumps({"id": "video-resumed"}).encode())

        with tempfile.TemporaryDirectory() as directory:
            video = Path(directory) / "episode.mp4"
            video.write_bytes(b"x" * 300_000)
            client = YouTubeResumableClient("token", chunk_size=256 * 1024, opener=opener)
            video_id = client.upload(
                str(video), {"selected_title": "title"}, "PRIVATE",
                resume_session_url="https://upload.example/existing", resume_offset=262_144,
            )
        self.assertEqual(video_id, "video-resumed")
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0].get_method(), "PUT")
        self.assertEqual(calls[0].full_url, "https://upload.example/existing")
        self.assertEqual(calls[0].get_header('Content-range'), 'bytes */300000')
        self.assertEqual(calls[1].get_header("Content-range"), "bytes 262144-299999/300000")

    def test_server_resume_position_overrides_local_checkpoint_and_completed_upload_is_not_resent(self):
        for status, headers, expected in [(308, {}, 'bytes 0-262143/300000'),
                (308, {'Range':'bytes=0-279999'}, 'bytes 280000-299999/300000'), (201, {}, None)]:
            with self.subTest(status=status, headers=headers), tempfile.TemporaryDirectory() as directory:
                video=Path(directory)/'video.mp4';video.write_bytes(b'x'*300000)
                calls=[]
                def opener(request):
                    calls.append(request)
                    if len(calls)==1:
                        return FakeResponse(b'{"id":"already-uploaded"}',code=status,headers=headers)
                    return FakeResponse(b'{"id":"resumed"}')
                client=YouTubeResumableClient('token',chunk_size=262144,opener=opener)
                result=client.upload(str(video),{'selected_title':'title'},'PRIVATE',
                    resume_session_url='https://upload.example/session',resume_offset=262144)
                if expected:
                    self.assertEqual(calls[1].get_header('Content-range'),expected)
                    self.assertEqual(result,'resumed')
                else:
                    self.assertEqual(len(calls),1)
                    self.assertEqual(result,'already-uploaded')

    def test_missing_or_invalid_received_range_does_not_skip_data_or_loop(self):
        for headers, error in [({},TransientUploadError),({'Range':'bytes=0-999999'},UploadError),
                               ({'Range':'invalid'},UploadError)]:
            with self.subTest(headers=headers), tempfile.TemporaryDirectory() as directory:
                video=Path(directory)/'video.mp4';video.write_bytes(b'x'*300000)
                calls=[]; checkpoints=[]
                def opener(request):
                    calls.append(request)
                    if request.get_method()=='POST':return FakeResponse(headers={'Location':'https://upload.example/session'})
                    return FakeResponse(code=308,headers=headers)
                client=YouTubeResumableClient('token',chunk_size=262144,opener=opener)
                with self.assertRaises(error):
                    client.upload(str(video),{'selected_title':'title'},'PRIVATE',checkpoint=lambda url,offset:checkpoints.append(offset))
                self.assertEqual(len(calls),2)
                self.assertTrue(all(offset==0 for offset in checkpoints))

    def test_manager_cancel_returns_job_to_retry_queue(self):
        class CancellableClient:
            def __init__(inner):
                inner.started = threading.Event()

            def upload(inner, _path, _metadata, _privacy, cancel_event=None):
                inner.started.set()
                self.assertIsNotNone(cancel_event)
                cancel_event.wait(1)
                raise UploadCancelled("cancelled")

        client = CancellableClient()
        manager = UploadManager(self.db, client)
        self.assertTrue(manager.submit(self.upload["upload_id"]))
        self.assertTrue(client.started.wait(1))
        self.assertTrue(manager.cancel(self.upload["upload_id"]))
        manager.shutdown()
        job = self.db.list_uploads()[0]
        self.assertEqual(job["status"], "RETRY_QUEUED")
        self.assertEqual(job["error_message"], "cancelled")
        self.assertFalse(manager.cancel(self.upload["upload_id"]))

    def test_manager_shutdown_cooperatively_cancels_active_uploads(self):
        class ShutdownAwareClient:
            def __init__(inner):
                inner.started = threading.Event()

            def upload(inner, _path, _metadata, _privacy, cancel_event=None):
                inner.started.set()
                self.assertTrue(cancel_event.wait(1))
                raise UploadCancelled("runtime shutdown")

        client = ShutdownAwareClient()
        manager = UploadManager(self.db, client)
        manager.submit(self.upload["upload_id"])
        self.assertTrue(client.started.wait(1))
        manager.shutdown()
        job = self.db.list_uploads()[0]
        self.assertEqual(job["status"], "RETRY_QUEUED")
        self.assertEqual(job["error_message"], "runtime shutdown")

    def test_manager_submits_only_uploads_whose_retry_deadline_is_due(self):
        future = self.db.queue_upload("episode-operation")
        self.db.set_upload_status(
            future["upload_id"], "RETRY_QUEUED",
            retry_at="2099-01-01T00:00:00+00:00", error_message="quota",
        )
        manager = UploadManager(self.db, FakeClient())
        result = manager.submit_due(datetime(2026, 8, 31, tzinfo=timezone.utc))
        manager.shutdown()
        statuses = {job["upload_id"]: job["status"] for job in self.db.list_uploads()}
        self.assertEqual(result, {
            "submitted": [self.upload["upload_id"]], "skipped": [future["upload_id"]],
        })
        self.assertEqual(statuses[self.upload["upload_id"]], "COMPLETE")
        self.assertEqual(statuses[future["upload_id"]], "RETRY_QUEUED")

    def test_manager_rejects_naive_retry_scheduler_time(self):
        manager = UploadManager(self.db, FakeClient())
        with self.assertRaises(ValueError):
            manager.submit_due(datetime(2026, 8, 31))
        manager.shutdown()

    def test_manager_persists_chunk_checkpoint_and_reuses_it_after_cancel(self):
        class CheckpointClient:
            def upload(
                inner, _path, _metadata, _privacy, cancel_event=None,
                resume_session_url=None, resume_offset=0, checkpoint=None,
            ):
                if not resume_session_url:
                    checkpoint("https://upload.example/durable", 262_144)
                    raise UploadCancelled("restart")
                self.assertEqual(resume_session_url, "https://upload.example/durable")
                self.assertEqual(resume_offset, 262_144)
                return "resumed-video"

        manager = UploadManager(self.db, CheckpointClient())
        manager.submit(self.upload["upload_id"])
        manager.shutdown()
        interrupted = self.db.list_uploads(include_resume_state=True)[0]
        self.assertEqual(interrupted["uploaded_bytes"], 262_144)
        self.assertEqual(interrupted["status"], "RETRY_QUEUED")
        self.assertNotIn("upload_session_url", self.db.list_uploads()[0])

        manager = UploadManager(self.db, CheckpointClient())
        manager.submit(self.upload["upload_id"])
        manager.shutdown()
        completed = self.db.list_uploads(include_resume_state=True)[0]
        self.assertEqual(completed["status"], "COMPLETE")
        self.assertEqual(completed["uploaded_bytes"], 0)
        self.assertIsNone(completed["upload_session_url"])

    def test_new_manager_recovers_upload_abandoned_by_previous_process(self):
        self.db.set_upload_progress(
            self.upload["upload_id"], "https://upload.example/interrupted", 262_144,
        )
        self.db.set_upload_status(self.upload["upload_id"], "UPLOADING")
        manager = UploadManager(self.db, FakeClient())
        recovered = self.db.list_uploads(include_resume_state=True)[0]
        self.assertEqual(manager.recovered_upload_ids, [self.upload["upload_id"]])
        self.assertEqual(recovered["status"], "RETRY_QUEUED")
        self.assertEqual(recovered["uploaded_bytes"], 262_144)
        self.assertIn("이전 프로세스", recovered["error_message"])
        manager.shutdown()

    def test_resumable_client_maps_real_quota_reason(self):
        def opener(_request):
            raise HTTPError(
                "https://youtube.example", 403, "forbidden", {},
                io.BytesIO(b'{"error":{"errors":[{"reason":"quotaExceeded"}]}}'),
            )

        with tempfile.TemporaryDirectory() as directory:
            video = Path(directory) / "episode.mp4"
            video.write_bytes(b"video")
            client = YouTubeResumableClient("access-token", opener=opener)
            with self.assertRaises(QuotaExceeded):
                client.upload(str(video), {"selected_title": "title"}, "UNLISTED")

    def test_transient_network_and_server_errors_are_retryable(self):
        for error in (
            URLError("offline"),
            HTTPError("https://youtube.example", 503, "unavailable", {}, io.BytesIO(b"later")),
        ):
            with self.subTest(error=type(error).__name__), tempfile.TemporaryDirectory() as directory:
                video = Path(directory) / "episode.mp4"
                video.write_bytes(b"video")
                client = YouTubeResumableClient("token", opener=lambda _request, error=error: (_ for _ in ()).throw(error))
                with self.assertRaises(TransientUploadError):
                    client.upload(str(video), {"selected_title": "title"}, "PRIVATE")

    def test_expired_resumable_session_is_distinguished_from_permanent_errors(self):
        expired = HTTPError(
            "https://upload.example/session", 410, "gone", {}, io.BytesIO(b"expired"),
        )
        with tempfile.TemporaryDirectory() as directory:
            video = Path(directory) / "episode.mp4"
            video.write_bytes(b"x" * 300_000)
            client = YouTubeResumableClient(
                "token", opener=lambda _request: (_ for _ in ()).throw(expired),
            )
            with self.assertRaises(ExpiredUploadSession):
                client.upload(
                    str(video), {"selected_title": "title"}, "PRIVATE",
                    resume_session_url="https://upload.example/session", resume_offset=262_144,
                )

    def test_manager_discards_expired_session_before_retrying(self):
        class ExpiredClient:
            def upload(
                inner, *_args, resume_session_url=None, resume_offset=0, checkpoint=None,
                cancel_event=None,
            ):
                self.assertEqual(resume_session_url, "https://upload.example/expired")
                self.assertEqual(resume_offset, 262_144)
                raise ExpiredUploadSession("expired")

        self.db.set_upload_progress(
            self.upload["upload_id"], "https://upload.example/expired", 262_144,
        )
        manager = UploadManager(self.db, ExpiredClient(), transient_base_delay_sec=1)
        manager.submit(self.upload["upload_id"])
        manager.shutdown()
        job = self.db.list_uploads(include_resume_state=True)[0]
        self.assertEqual(job["status"], "RETRY_QUEUED")
        self.assertIsNone(job["upload_session_url"])
        self.assertEqual(job["uploaded_bytes"], 0)
        self.assertIsNotNone(job["retry_at"])

    def test_transient_failure_uses_bounded_exponential_retry_and_attempt_count(self):
        class TransientClient(FakeClient):
            def upload(inner, *_args):
                raise TransientUploadError("temporary")

        manager = UploadManager(
            self.db, TransientClient(), transient_base_delay_sec=10, transient_max_delay_sec=60,
        )
        manager.submit(self.upload["upload_id"])
        manager.shutdown()
        job = self.db.list_uploads(include_resume_state=True)[0]
        retry_at = datetime.fromisoformat(job["retry_at"])
        self.assertEqual(job["status"], "RETRY_QUEUED")
        self.assertEqual(job["attempt_count"], 1)
        self.assertGreater(retry_at, datetime.now(timezone.utc))
        delay = transient_retry_at("same-id", 10, datetime(2026, 1, 1, tzinfo=timezone.utc),
                                   base_delay_sec=10, max_delay_sec=60)
        self.assertEqual(delay, datetime(2026, 1, 1, 0, 1, tzinfo=timezone.utc))

    def test_thumbnail_upload_uses_owned_video_id_and_image_content_type(self):
        calls = []

        def opener(request):
            calls.append(request)
            return FakeResponse(json.dumps({"items": [{"default": {"url": "thumbnail"}}]}).encode())

        with tempfile.TemporaryDirectory() as directory:
            thumbnail = Path(directory) / "thumbnail.jpg"
            thumbnail.write_bytes(b"jpeg")
            result = YouTubeResumableClient("token", opener=opener).upload_thumbnail("video-1", str(thumbnail))
        self.assertIn("videoId=video-1", calls[0].full_url)
        self.assertEqual(calls[0].get_header("Content-type"), "image/jpeg")
        self.assertIn("items", result)

    def test_publication_update_supports_public_and_scheduled_private(self):
        calls = []

        def opener(request):
            calls.append(json.loads(request.data))
            return FakeResponse(json.dumps({"id": "video-1", "status": calls[-1]["status"]}).encode())

        client = YouTubeResumableClient("token", opener=opener)
        client.update_video_status("video-1", "PUBLIC")
        client.update_video_status(
            "video-1", "PRIVATE", datetime(2099, 1, 1, tzinfo=timezone.utc),
        )
        self.assertEqual(calls[0]["status"]["privacyStatus"], "public")
        self.assertEqual(calls[1]["status"]["publishAt"], "2099-01-01T00:00:00Z")
        with self.assertRaises(UploadError):
            client.update_video_status("video-1", "PUBLIC", datetime(2099, 1, 1, tzinfo=timezone.utc))
