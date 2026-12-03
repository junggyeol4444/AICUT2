from __future__ import annotations

import argparse
import json
import mimetypes
import os
import shutil
import threading
from .output_destination import output_directory as validate_output_directory
from dataclasses import asdict, dataclass, field
from datetime import date, datetime
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

from .database import Database
from .pipeline import PipelineManager
from .media import source_file_identity
from .render import RenderError, RenderPlan, export_plan, render
from .package import MetadataPackage, build_thumbnail_commands, extract_thumbnails, write_metadata_package
from .upload import UnconfiguredYouTubeClient, UploadManager, client_from_environment
from .oauth import OAuthYouTubeClient, YouTubeOAuth
from .accounts import DesktopAccounts
from .token_store import EncryptedTokenStore
from .analytics import AnalyticsCollectionManager, YouTubeAnalyticsClient
from .strategy import channel_strategy_draft
from .discovery_evaluation import read_evaluation, save_evaluation, EvaluationChanged
from .calibration import calibrate_pacing
from .learning import analyze_source_output
from .content_intelligence import validate_reference
from .reference_queue import ReferenceQueue
from .visual_effects import output_span
from .performance import attribute_retention_to_cuts, performance_insights, validate_metrics
from .producer import run_producer
from .understanding import (
    PreprocessPlan, build_preprocess_commands, build_scan_plan, execute_preprocess,
    validate_transcript_segments,
)
from .stt import build_stt_command, SttJob, transcribe_tracks
from .scheduler import PeriodicTask, RuntimeScheduler
from .auth import ApiKeyGuard
from .http_utils import read_json_object
from .backup import DatabaseBackupManager
from .health import runtime_readiness
from .editor_export import export_editor_bundle
from .static_files import StaticFileError, resolve_static_file
from .environment import SettingsStore, inspect_environment, production_options, merge_run_options
from .tool_install import ToolInstaller
from .edit_learning import EditLearningManager, has_pending_style_export
from .reference_style_jobs import ReferenceStyleManager
from .model_selection import ModelSelection

ROOT = Path(__file__).resolve().parents[1]


def source_audio_from_project(project):
    """Use measured media metadata; an unanalysed source is not assumed silent."""
    try:
        media = json.loads(project.get('media_info_json') or '{}')
    except (TypeError, ValueError) as error:
        raise ValueError('원본 오디오 정보를 확인할 수 없습니다. 영상을 다시 분석하세요.') from error
    tracks = media.get('audio_tracks') if isinstance(media, dict) else None
    if type(tracks) is not int or tracks < 0:
        raise ValueError('원본 오디오 정보를 확인할 수 없습니다. 영상을 먼저 분석하세요.')
    return tracks > 0


class RequestsInFlight:
    """Counts API requests being handled; long ones (render, transcription) run inside a request."""

    def __init__(self):
        self.lock = threading.Lock()
        self.count = 0

    def __enter__(self):
        with self.lock:
            self.count += 1

    def __exit__(self, *error):
        with self.lock:
            self.count -= 1

    def busy(self) -> bool:
        with self.lock:
            return self.count > 0


@dataclass
class Runtime:
    database: Database
    pipeline: PipelineManager
    uploads: UploadManager
    youtube_oauth: YouTubeOAuth | None
    auth: ApiKeyGuard
    max_request_bytes: int
    backups: DatabaseBackupManager
    readiness_storage: str | Path
    readiness_min_free_bytes: int
    readiness_tools: tuple[str, ...]
    settings: SettingsStore
    tool_installer: ToolInstaller
    scheduler: RuntimeScheduler | None = None
    edit_learning: EditLearningManager | None = None
    reference_style: ReferenceStyleManager | None = None
    accounts: DesktopAccounts | None = None
    model_selection: ModelSelection | None = None
    reference_queue: ReferenceQueue | None = None
    social: object | None = None
    requests_in_flight: RequestsInFlight = field(default_factory=RequestsInFlight)

    def activity(self) -> dict:
        """Long work running in this app; the desktop app keeps the PC awake while it is not empty."""
        kinds = []
        if self.pipeline.has_running_jobs():
            kinds.append('analysis')
        if self.edit_learning and self.edit_learning.active():
            kinds.append('learning')
        if self.reference_style and self.reference_style.active():
            kinds.append('reference_learning')
        if self.reference_queue and self.reference_queue.working:
            kinds.append('reference')
        if self.uploads.active():
            kinds.append('upload')
        if self.social and callable(getattr(self.social, 'active', None)) and self.social.active():
            kinds.append('social_upload')
        if self.model_selection and self.model_selection.busy():
            kinds.append('model_comparison')
        if self.tool_installer.status().get('status') in ('DOWNLOADING', 'VERIFYING'):
            kinds.append('tool_install')
        if self.requests_in_flight.busy():
            kinds.append('request')
        return {'busy': bool(kinds), 'kinds': kinds}

    def scheduled_uploads(self) -> object:
        if isinstance(self.uploads.client, UnconfiguredYouTubeClient):
            return {"disabled": "YouTube OAuth 또는 access token이 필요합니다."}
        return self.uploads.submit_due()

    def scheduled_analytics(self) -> object:
        if not self.youtube_oauth or not self.youtube_oauth.tokens:
            return {"disabled": "YouTube Analytics OAuth가 필요합니다."}
        client = YouTubeAnalyticsClient(self.youtube_oauth.access_token)
        return AnalyticsCollectionManager(self.database, client).run_due()

    def start_scheduler(self, interval: float, backup_interval: float) -> None:
        self.scheduler = RuntimeScheduler({
            **({'references': self.reference_queue.kick} if self.reference_queue else {}),
            "uploads": self.scheduled_uploads,
            "analytics": self.scheduled_analytics,
            "backups": PeriodicTask(self.backups.create, backup_interval),
        }, interval, on_run=lambda results, completed_at: self.database.save_scheduler_run(results, completed_at))
        self.scheduler.start()

    def shutdown(self) -> None:
        if self.model_selection:
            self.model_selection.shutdown()
        if self.edit_learning:
            self.edit_learning.shutdown()
        if self.reference_style:
            self.reference_style.shutdown()
        self.tool_installer.shutdown()
        if self.scheduler:
            self.scheduler.stop(5)
        if self.reference_queue:
            self.reference_queue.shutdown()
        if self.social:
            self.social.shutdown()
        self.pipeline.cancel_all()
        self.uploads.cancel_all()
        self.pipeline.shutdown(cancel_running=False)
        self.uploads.shutdown(cancel_running=False)


def create_runtime(environment: dict[str, str] | os._Environ[str] | None = None) -> Runtime:
    env = os.environ if environment is None else environment
    max_request_bytes = int(env.get("AICUT_MAX_REQUEST_BYTES", str(1024 * 1024)))
    if max_request_bytes <= 0:
        raise ValueError("AICUT_MAX_REQUEST_BYTES는 0보다 커야 합니다.")
    database = Database(env.get("AICUT_DB", str(ROOT / "aicut.db")),
                        upgrade_backup_directory=env.get("AICUT_BACKUP_DIR") or None)
    from .editing_styles import export_style_library
    try:
        export_style_library(database)
    except OSError:
        # A saved approval remains usable in the desktop database. Let the app
        # start so the user can retry its failed editor-library export there.
        if not has_pending_style_export(database):raise
    token_store = EncryptedTokenStore(
        env["YOUTUBE_TOKEN_STORE"], env["YOUTUBE_TOKEN_KEY"],
    ) if env.get("YOUTUBE_TOKEN_STORE") and env.get("YOUTUBE_TOKEN_KEY") else None
    youtube_oauth = YouTubeOAuth(
        env["YOUTUBE_CLIENT_ID"], env["YOUTUBE_CLIENT_SECRET"], env["YOUTUBE_REDIRECT_URI"],
        token_store=token_store,
    ) if all(env.get(key) for key in (
        "YOUTUBE_CLIENT_ID", "YOUTUBE_CLIENT_SECRET", "YOUTUBE_REDIRECT_URI",
    )) else None
    uploads = UploadManager(database, client_from_environment(env))
    if youtube_oauth and youtube_oauth.tokens:
        uploads.client = OAuthYouTubeClient(youtube_oauth)
    settings = SettingsStore(env.get('AICUT_SETTINGS_FILE', str(Path(database.path).parent / 'settings.json')))
    runtime = Runtime(
        database=database, pipeline=PipelineManager(database), uploads=uploads,
        edit_learning=EditLearningManager(database, settings),
        reference_style=ReferenceStyleManager(database, settings),
        reference_queue=ReferenceQueue(database, settings),
        youtube_oauth=youtube_oauth, auth=ApiKeyGuard(env.get("AICUT_API_KEY")),
        max_request_bytes=max_request_bytes,
        backups=DatabaseBackupManager(
            database, env.get("AICUT_BACKUP_DIR", str(ROOT / "backups")),
            retention_count=int(env.get("AICUT_BACKUP_RETENTION", "7")),
        ),
        readiness_storage=env.get("AICUT_OUTPUT_DIR", str(ROOT / "outputs")),
        readiness_min_free_bytes=int(env.get("AICUT_MIN_FREE_BYTES", "0")),
        readiness_tools=tuple(filter(None, (
            item.strip() for item in env.get("AICUT_REQUIRED_TOOLS", "").split(",")
        ))),
        settings=settings, tool_installer=ToolInstaller(settings),
    )
    runtime.accounts = DesktopAccounts(Path(database.path).parent, env.get('AICUT_ACCOUNT_KEY', ''))
    runtime.model_selection = ModelSelection(settings)
    runtime.accounts.restore(runtime)
    from .social_upload import SocialPublisher
    runtime.social = SocialPublisher(database, Path(database.path).parent, env.get('AICUT_ACCOUNT_KEY', ''))
    database.recover_social_uploads()
    return runtime


class ApiHandler(BaseHTTPRequestHandler):
    server_version = "AICUT/1.0"

    def _social(self, action):
        from .social_upload import SocialUploadError
        if not self.runtime.social:
            raise ValueError('SNS 업로드 기능을 사용할 수 없습니다.')
        try:
            return action(self.runtime.social)
        except SocialUploadError as error:
            raise ValueError(str(error)) from None

    def _content_categories(self):
        """Categories with the number of learned editing styles in each."""
        from .content_types import same_name
        from .editing_styles import list_styles
        styles = list_styles(self.runtime.database)
        return [{**category, 'style_count': sum(1 for style in styles if same_name(style.get('category'), category['name']))}
                for category in self.runtime.database.content_categories()]

    def _checked_content_type(self, value):
        from .content_types import requested_category
        chosen = requested_category(value)
        if chosen and self.runtime.database.content_category(chosen) is None:
            raise ValueError('고른 영상 카테고리를 찾을 수 없습니다. 카테고리를 다시 고르세요.')
        return chosen or 'auto'

    @property
    def runtime(self) -> Runtime:
        return self.server.runtime

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        if not self.runtime.auth.authorized(path, self.headers):
            return self.unauthorized()
        try:
            if path == "/api/health":
                self.json({"status": "ok", "service": "aicut-local-runtime"})
            elif path == '/api/runtime/activity':
                self.json(self.runtime.activity())
            elif path == "/api/ready":
                readiness = runtime_readiness(
                    self.runtime.database, self.runtime.readiness_storage, self.runtime.scheduler.status() if self.runtime.scheduler else {},
                    min_free_bytes=self.runtime.readiness_min_free_bytes, required_tools=self.runtime.readiness_tools,
                )
                status = HTTPStatus.OK if readiness["status"] == "READY" else HTTPStatus.SERVICE_UNAVAILABLE
                self.json(readiness, status)
            elif path == '/api/accounts':
                self.json({**self.runtime.accounts.status(self.runtime),
                           **({'social': self.runtime.social.status()} if self.runtime.social else {})})
            elif path == '/api/social/uploads':
                self.json(self.runtime.database.list_social_uploads())
            elif path in ('/api/social/tiktok/oauth/start', '/api/social/meta/oauth/start'):
                self.json(self._social(lambda social: social.start(path.split('/')[3], self.server.server_port)))
            elif path in ('/api/social/tiktok/oauth/callback', '/api/social/meta/oauth/callback'):
                query = parse_qs(parsed.query)
                if query.get('error'):
                    raise ValueError('플랫폼 로그인이 취소되었거나 거부되었습니다. 앱에서 다시 연결하세요.')
                self._social(lambda social: social.callback(path.split('/')[3], query.get('code', [''])[0],
                                                             query.get('state', [''])[0]))
                self.json({'authorized': True, 'message': '연결되었습니다. AICUT 프로필에서 연결 상태를 확인하세요.'})
            elif path == "/api/projects":
                self.json(self.runtime.database.list_projects())
            elif path == '/api/runtime/environment':
                self.json(inspect_environment(self.runtime.settings))
            elif path == '/api/runtime/models':
                self.json(self.runtime.model_selection.inventory())
            elif path == '/api/runtime/models/status':
                self.json(self.runtime.model_selection.status())
            elif path == '/api/runtime/models/catalog':
                from .model_selection import official_catalog
                self.json(official_catalog())
            elif path == '/api/runtime/settings':
                self.json(self.runtime.settings.load())
            elif path == '/api/runtime/tools/ffmpeg':
                self.json(self.runtime.tool_installer.status())
            elif path == "/api/references":
                self.json(self.runtime.database.list_youtube_references(parse_qs(parsed.query).get("channel_ref", [None])[0]))
            elif path == '/api/reference-queue':
                self.json(self.runtime.reference_queue.listing())
            elif path.startswith('/api/reference-queue/') and len(path.split('/')) == 4:
                self.json(self.runtime.reference_queue.get(path.split('/')[-1]))
            elif path == "/api/knowledge/patterns":
                self.json(self.runtime.database.list_production_patterns(parse_qs(parsed.query).get("kind", [None])[0]))
            elif path.startswith("/api/projects/") and path.endswith("/candidates"):
                self.json(self.runtime.database.list_candidates(path.split("/")[3]))
            elif path.startswith('/api/projects/') and path.endswith('/discovery-evaluation'):
                self.json(read_evaluation(self.runtime.database, path.split('/')[3]))
            elif path.startswith("/api/projects/") and path.endswith("/events"):
                self.json(self.runtime.database.list_events(path.split("/")[3]))
            elif path.startswith("/api/projects/") and path.endswith("/episodes"):
                self.json(self.runtime.database.list_episodes(path.split("/")[3]))
            elif path.startswith('/api/projects/') and path.endswith('/content-type'):
                project_id = path.split('/')[3]
                self.json({'requested': self.runtime.database.run_options(project_id).get('content_type', 'auto'),
                           'resolved': self.runtime.database.content_type(project_id),
                           'categories': self._content_categories()})
            elif path == '/api/content-categories':
                self.json({'categories': self._content_categories()})
            elif path.startswith("/api/projects/") and path.endswith("/logs"):
                self.json(self.runtime.database.logs(path.split("/")[3]))
            elif path.startswith("/api/projects/") and path.endswith("/job"):
                self.json(self.runtime.pipeline.state(path.split("/")[3]))
            elif path.startswith("/api/projects/"):
                self.json(self.runtime.database.get_project(path.split("/")[3]))
            elif path.startswith("/api/episodes/") and path.endswith("/timeline"):
                self.json(self.runtime.database.get_timeline(path.split("/")[3]))
            elif path.startswith('/api/episodes/') and path.endswith('/caption-review'):
                query = parse_qs(parsed.query)
                self.json(self.runtime.database.caption_review_page(unquote(path.split('/')[3]),
                    query.get('review_id', [''])[0], int(query.get('offset', ['0'])[0])))
            elif path == "/api/logs":
                self.json(self.runtime.database.logs())
            elif path == "/api/uploads":
                self.json(self.runtime.database.list_uploads())
            elif path == "/api/runtime/scheduler":
                self.json(self.runtime.scheduler.status() if self.runtime.scheduler else {"running": False})
            elif path == "/api/runtime/backups":
                self.json(self.runtime.backups.list())
            elif path == "/api/runtime/scheduler/runs":
                query = parse_qs(parsed.query)
                self.json(self.runtime.database.list_scheduler_runs(int(query.get("limit", ["50"])[0])))
            elif path == "/api/youtube/oauth/start":
                self.json(self.runtime.accounts.start_youtube(self.runtime, self.server.server_port))
            elif path == "/api/youtube/oauth/callback":
                if not self.runtime.youtube_oauth:
                    raise ValueError("YouTube OAuth 환경변수가 설정되지 않았습니다.")
                query = parse_qs(parsed.query)
                tokens = self.runtime.youtube_oauth.exchange_callback(
                    query.get("code", [""])[0], query.get("state", [""])[0],
                )
                self.runtime.uploads.client = OAuthYouTubeClient(self.runtime.youtube_oauth)
                self.json({"authorized": True, "message": "연결되었습니다. AICUT 프로필에서 연결 상태 확인을 누르세요."})
            elif path == "/api/calibrations":
                self.json(self.runtime.database.list_calibrations())
            elif path == "/api/strategies":
                channel_ref = parse_qs(parsed.query).get("channel_ref", [""])[0]
                self.json(self.runtime.database.list_strategy_versions(channel_ref))
            elif path == '/api/learning/compare':
                self.json(self.runtime.edit_learning.list())
            elif path == '/api/learning/reference-video':
                self.json(self.runtime.reference_style.list())
            elif path == '/api/learning/styles':
                from .editing_styles import list_styles
                from .reference_learning import describe
                self.json([{**s, 'learning_examples': [
                    {**example, 'enabled': example['pair_id'] not in s.get('excluded_pair_ids', [])}
                    for example in self.runtime.database.reviewed_editing_examples(s, include_excluded=True)],
                    'reference_application': describe(s)}
                           for s in list_styles(self.runtime.database)])
            elif path == "/api/learning/source-output":
                self.json(self.runtime.database.list_source_output_pairs())
            elif path.startswith("/api/episodes/") and path.endswith("/performance"):
                self.json(self.runtime.database.list_performance(path.split("/")[3]))
            else:
                self.serve_static(path)
        except ValueError as error:
            self.json({"error": "invalid_request", "message": str(error)}, HTTPStatus.BAD_REQUEST)
        except KeyError as error:
            self.json({"error": "not_found", "id": str(error.args[0])}, HTTPStatus.NOT_FOUND)
        except Exception as error:
            self.log_error("Unhandled GET error: %s", error)
            self.json(
                {"error": "internal_error", "message": "요청을 처리하는 중 내부 오류가 발생했습니다."},
                HTTPStatus.INTERNAL_SERVER_ERROR,
            )

    def do_POST(self) -> None:
        tracker = getattr(self.runtime, 'requests_in_flight', None)
        if not isinstance(tracker, RequestsInFlight):
            return self._handle_post()
        with tracker:
            self._handle_post()

    def _handle_post(self) -> None:
        path = urlparse(self.path).path
        if not self.runtime.auth.authorized(path, self.headers):
            return self.unauthorized()
        stage_lease = None
        try:
            payload = self.body()
            # These older single-stage routes run outside PipelineManager.
            # They must hold the same project slot while changing its analysis.
            parts = path.split('/')
            if len(parts) == 5 and parts[1] == 'api':
                collection, identity, action = parts[2:]
                stage_project = None
                if collection == 'projects' and (action in {'analysis','produce','scan-plan'} or
                        (action in {'preprocess','transcribe'} and payload.get('execute'))):
                    stage_project = self.runtime.database.get_project(identity)['project_id']
                elif collection == 'episodes' and action in {'render','package'} and payload.get('execute'):
                    stage_project = self.runtime.database.get_episode(identity)['project_id']
                if stage_project:
                    stage_lease = self.runtime.database.project_locks.try_acquire(stage_project)
                    if stage_lease is None:
                        return self.json({'error':'project_busy','message':'이 프로젝트의 작업이 끝난 뒤 다시 시도하세요.'},
                                         HTTPStatus.CONFLICT)
                    self.runtime.database.recover_claimed_project(stage_project)
            model_busy = self.runtime.model_selection.busy()
            learning_busy = (any(job['status'] in ('QUEUED', 'RUNNING') for job in self.runtime.edit_learning.list())
                             or bool(self.runtime.reference_style and self.runtime.reference_style.active()))
            if path in {'/api/runtime/models/compare', '/api/runtime/models/download'} and (self.runtime.pipeline.has_running_jobs() or learning_busy):
                return self.json({'error': 'runtime_busy', 'message': '영상 작업이 끝난 뒤 모델을 비교하거나 다운로드하세요.'}, HTTPStatus.CONFLICT)
            if model_busy and (path in ('/api/runtime/settings', '/api/learning/compare', '/api/learning/reference-video')
                               or (path.startswith('/api/projects/') and path.endswith('/run'))):
                return self.json({'error': 'runtime_busy', 'message': '모델 작업이 끝난 뒤 실행하거나 직접 선택으로 전환하세요.'}, HTTPStatus.CONFLICT)
            environment_busy = self.runtime.tool_installer.status()['status'] in {'DOWNLOADING', 'VERIFYING'}
            if path in {'/api/runtime/settings', '/api/runtime/tools/ffmpeg'} and (self.runtime.pipeline.has_running_jobs() or environment_busy):
                return self.json({'error': 'runtime_busy', 'message': '실행 중인 분석 또는 도구 설치가 끝난 뒤 설정을 변경하세요.'}, HTTPStatus.CONFLICT)
            if path.startswith('/api/projects/') and path.endswith('/run') and environment_busy:
                return self.json({'error': 'runtime_busy', 'message': '도구 설치가 끝난 뒤 분석을 실행하세요.'}, HTTPStatus.CONFLICT)
            if path == '/api/runtime/models/compare':
                self.json(self.runtime.model_selection.start('compare', payload), HTTPStatus.ACCEPTED)
            elif path == '/api/runtime/models/download':
                self.json(self.runtime.model_selection.start('download', payload), HTTPStatus.ACCEPTED)
            elif path == '/api/runtime/models/cancel':
                self.json(self.runtime.model_selection.cancel())
            elif path == '/api/runtime/models/manual':
                self.json(self.runtime.model_selection.manual())
            elif path in ('/api/social/tiktok/configure', '/api/social/meta/configure',
                          '/api/social/tiktok/disconnect', '/api/social/meta/disconnect'):
                name = path.split('/')[3]
                if any(job['status'] == 'UPLOADING' for job in self.runtime.database.list_social_uploads()):
                    raise ValueError('업로드 작업이 끝난 뒤 계정 설정을 변경하세요.')
                self.json(self._social(lambda social: social.configure(name, payload, self.server.server_port)
                                       if path.endswith('/configure') else social.disconnect(name)))
            elif path == '/api/social/uploads':
                self.json(self._social(lambda social: social.create(payload)), HTTPStatus.CREATED)
            elif path.startswith('/api/social/uploads/') and path.endswith('/run'):
                job_id = path.split('/')[4]
                self.json(self._social(lambda social: social.run(job_id)), HTTPStatus.ACCEPTED)
            elif path.startswith('/api/social/uploads/') and path.endswith('/cancel'):
                job_id = path.split('/')[4]
                self.json({'accepted': self.runtime.social.cancel(job_id), 'job_id': job_id})
            elif path in {'/api/accounts/youtube/configure', '/api/accounts/youtube/disconnect'}:
                if any(job['status'] in {'QUEUED','UPLOADING','RETRY_QUEUED'} for job in self.runtime.database.list_uploads()):
                    raise ValueError('업로드 작업이 끝난 뒤 계정 설정을 변경하세요.')
                result = self.runtime.accounts.configure_youtube(self.runtime, payload, self.server.server_port) if path.endswith('/configure') else self.runtime.accounts.disconnect_youtube(self.runtime)
                self.json(result)
            elif path.startswith('/api/projects/') and path.endswith('/delete'):
                project_id = path.split('/')[3]
                if self.runtime.pipeline.has_running_jobs():
                    raise ValueError('진행 중인 작업이 끝난 뒤 프로젝트를 삭제하세요.')
                self.json(self.runtime.database.delete_project(project_id))
            elif path == '/api/runtime/settings':
                self.json(self.runtime.settings.save(payload))
            elif path == '/api/runtime/tools/ffmpeg':
                accepted = self.runtime.tool_installer.start()
                self.json({'accepted': accepted}, HTTPStatus.ACCEPTED if accepted else HTTPStatus.CONFLICT)
            elif path == '/api/runtime/tools/ffmpeg/cancel':
                self.runtime.tool_installer.cancel()
                self.json(self.runtime.tool_installer.status())
            elif path.startswith('/api/episodes/') and path.endswith('/versions'):
                episode_id=path.split('/')[3]
                folder=str(validate_output_directory(payload.get('output_directory')))
                self.json(self.runtime.database.create_episode_version(episode_id,payload.get('request_id'),
                    payload.get('editing_style_id'),folder),HTTPStatus.CREATED)
            elif path == "/api/references":
                self.json(self.runtime.database.save_youtube_reference(validate_reference(payload)), HTTPStatus.CREATED)
            elif path == '/api/learning/color-grade':
                from .visual_effects import VisualEffectError, measure_color_grade
                settings = self.runtime.settings.load()
                directory = settings.get('ffmpeg_directory')
                ffmpeg = shutil.which('ffmpeg', path=str(Path(directory).resolve()) if directory else None)
                if not ffmpeg:
                    raise ValueError('실행 환경에서 FFmpeg 설치 상태를 확인하세요.')
                try:
                    self.json(measure_color_grade(ffmpeg, payload.get('source_path', ''), payload.get('output_path', ''),
                                                  payload.get('pairs')))
                except VisualEffectError as error:
                    raise ValueError(str(error)) from None
            elif path == '/api/learning/font-candidates':
                from .font_identification import (FontIdentificationError, default_font_directories, font_files,
                                                  rank_fonts, read_crop)
                settings = self.runtime.settings.load()
                directory = settings.get('ffmpeg_directory')
                ffmpeg = shutil.which('ffmpeg', path=str(Path(directory).resolve()) if directory else None)
                if not ffmpeg:
                    raise ValueError('실행 환경에서 FFmpeg 설치 상태를 확인하세요.')
                folders = payload.get('font_directories') or default_font_directories()
                if (not isinstance(folders, list) or not folders
                        or any(not isinstance(item, (str, Path)) or not Path(item).is_absolute() for item in folders)):
                    raise ValueError('비교할 글꼴 폴더를 절대 경로로 지정하세요.')
                try:
                    crop = read_crop(ffmpeg, payload.get('video_path', ''), payload.get('time_sec'), payload.get('box'))
                    self.json(rank_fonts(crop, payload.get('text'), font_files(folders),
                                         limit=payload.get('limit', 10)))
                except FontIdentificationError as error:
                    raise ValueError(str(error)) from None
            elif path == '/api/reference-search':
                from .reference_discovery import YouTubeReferenceSearch
                from .upload import UploadError

                def token():
                    if not getattr(self.runtime, 'youtube_oauth', None):
                        raise ValueError('설정에서 YouTube 앱 정보를 저장하고 계정을 먼저 연결하세요.')
                    try:
                        return self.runtime.youtube_oauth.access_token()
                    except UploadError as error:
                        raise ValueError(f'{error} 설정에서 YouTube 계정을 먼저 연결하세요.') from None
                self.json(YouTubeReferenceSearch(token).search(payload))
            elif path == '/api/reference-queue':
                self.json(self.runtime.reference_queue.enqueue(payload.get('urls'), payload.get('sample_interval_sec'),
                                                              payload.get('signal_options')),
                          HTTPStatus.ACCEPTED)
            elif path.startswith('/api/reference-queue/') and len(path.split('/')) == 5:
                job_id, action = path.split('/')[-2:]
                self.json(self.runtime.reference_queue.review(job_id, action, payload.get('pattern_ids')))
            elif path == "/api/projects":
                if not payload.get("file_path"):
                    return self.json({"error": "file_path_required"}, HTTPStatus.BAD_REQUEST)
                self.json(self.runtime.database.create_project(payload), HTTPStatus.CREATED)
            elif path == "/api/calibrations":
                result = calibrate_pacing(payload.get("samples", []))
                profile = self.runtime.database.save_calibration(
                    payload.get("channel_ref", "default"), payload.get("name", "Pacing profile"),
                    {"pacing": result.params, "evaluation": result.to_dict()}, result.f1 * 100,
                )
                self.json(profile, HTTPStatus.CREATED)
            elif path == '/api/learning/compare':
                self.json(self.runtime.edit_learning.start(payload['source_path'], payload['output_path'],payload.get('analysis')), HTTPStatus.ACCEPTED)
            elif path == '/api/learning/reference-video':
                self.json(self.runtime.reference_style.start(payload.get('video'), payload.get('options')), HTTPStatus.ACCEPTED)
            elif path.startswith('/api/learning/reference-video/') and path.endswith('/cancel'):
                self.json(self.runtime.reference_style.cancel(path.split('/')[4]))
            elif path.startswith('/api/learning/reference-video/') and path.endswith('/approve'):
                self.json(self.runtime.reference_style.approve(path.split('/')[4], payload.get('target'), payload.get('parts'),
                                                               payload.get('fonts')))
            elif path.startswith('/api/learning/reference-video/') and path.endswith('/delete'):
                self.json(self.runtime.reference_style.remove(path.split('/')[4]))
            elif path.startswith('/api/learning/styles/') and '/reference-videos/' in path and path.endswith('/remove'):
                from .editing_styles import remove_reference_video
                parts = path.split('/')
                self.json(remove_reference_video(self.runtime.database, parts[4], parts[6]))
            elif path.startswith('/api/learning/styles/'):
                from .editing_styles import update_style
                self.json(update_style(self.runtime.database, path.split('/')[4], payload))
            elif path.startswith('/api/learning/compare/') and path.endswith('/approve'):
                self.json(self.runtime.edit_learning.approve(path.split('/')[4], payload.get('indices'), payload.get('feedback'),payload.get('style'),payload.get('observation_indices')))
            elif path.startswith('/api/learning/compare/') and path.endswith('/visual-preview'):
                self.json(self.runtime.edit_learning.visual_candidate_preview(
                    path.split('/')[4], payload.get('observation_index'), payload.get('role'),
                    payload.get('sample_index')))
            elif path.startswith('/api/learning/compare/') and path.endswith('/cancel'):
                self.json(self.runtime.edit_learning.cancel(path.split('/')[4]))
            elif path == "/api/learning/source-output":
                cuts = payload.get("cuts")
                if cuts is None and payload.get("episode_id"):
                    cuts = self.runtime.database.get_timeline(payload["episode_id"])
                analysis = analyze_source_output(payload["source_duration_sec"], cuts or [])
                pair = self.runtime.database.save_source_output_pair(
                    payload["source_ref"], payload["output_ref"], analysis, payload.get("project_id"),
                )
                self.json(pair, HTTPStatus.CREATED)
            elif path.startswith("/api/episodes/") and path.endswith("/performance"):
                episode_id = path.split("/")[3]
                metrics = validate_metrics(payload["metrics"])
                metrics['source'] = 'MANUAL'
                metrics.pop('time_basis', None)
                metrics.pop('cut_attribution', None)
                version = self.runtime.database.latest_planning_version_for_episode(episode_id)
                if version:
                    metrics["planning_version_id"] = version["planning_version_id"]
                    metrics["planning_version_number"] = version["version_number"]
                if payload.get("attribution_profile"):
                    metrics["cut_attribution"] = attribute_retention_to_cuts(
                        metrics, self.runtime.database.get_timeline(episode_id), payload["attribution_profile"],
                    )
                snapshot = self.runtime.database.save_performance(episode_id, metrics)
                snapshot["insights"] = performance_insights(metrics, payload["profile"])
                self.json(snapshot, HTTPStatus.CREATED)
            elif path.startswith("/api/episodes/") and path.endswith("/analytics/collect"):
                episode_id = path.split("/")[3]
                episode = self.runtime.database.get_episode(episode_id)
                if not self.runtime.youtube_oauth:
                    raise ValueError("YouTube Analytics OAuth가 설정되지 않았습니다.")
                published = [item['youtube_video_id'] for item in self.runtime.database.list_uploads()
                    if item['episode_id']==episode_id and item['status']=='COMPLETE' and item['youtube_video_id']]
                video_id = payload.get('video_id') or next(iter(published), None)
                if not video_id or video_id not in published:
                    raise ValueError('이 에피소드에서 업로드가 완료된 영상만 성과를 가져올 수 있습니다.')
                clock = self.runtime.database.uploaded_edit_clock(episode_id,video_id)
                duration = clock['duration_sec'] if clock else episode.get("planned_duration_sec") or sum(
                    output_span(item)
                    for item in self.runtime.database.get_timeline(episode_id) if item["pacing_mode"] != "CUT"
                )
                metrics = YouTubeAnalyticsClient(self.runtime.youtube_oauth.access_token).collect_video_metrics(
                    video_id, date.fromisoformat(payload["start_date"]),
                    date.fromisoformat(payload["end_date"]), duration,
                )
                if clock:
                    metrics['time_basis'] = 'uploaded_edit_clock'
                    version = clock.get('planning_version')
                    if version:
                        metrics['planning_version_id'] = version['planning_version_id']
                        metrics['planning_version_number'] = version['version_number']
                self.json(self.runtime.database.save_performance(episode_id, metrics), HTTPStatus.CREATED)
            elif path == "/api/analytics/run-due":
                if not self.runtime.youtube_oauth:
                    raise ValueError("YouTube Analytics OAuth가 설정되지 않았습니다.")
                manager = AnalyticsCollectionManager(self.runtime.database, YouTubeAnalyticsClient(self.runtime.youtube_oauth.access_token))
                self.json(manager.run_due(), HTTPStatus.OK)
            elif path == "/api/uploads/run-due":
                self.json(self.runtime.uploads.submit_due(), HTTPStatus.ACCEPTED)
            elif path == "/api/runtime/backup":
                self.json(self.runtime.backups.create(), HTTPStatus.CREATED)
            elif path == "/api/strategies/analyze":
                channel_ref = str(payload.get("channel_ref", "")).strip()
                if not channel_ref:
                    raise ValueError("channel_ref가 필요합니다.")
                strategy = channel_strategy_draft(self.runtime.database, channel_ref, payload["profile"],
                                                  payload.get('attribution_profile'))
                self.json(self.runtime.database.save_strategy_version(channel_ref, strategy), HTTPStatus.CREATED)
            elif path.startswith("/api/strategies/") and path.endswith("/activate"):
                self.json(self.runtime.database.activate_strategy_version(path.split("/")[3]))
            elif path.startswith("/api/strategies/") and path.endswith("/deactivate"):
                self.json(self.runtime.database.deactivate_strategy_version(path.split("/")[3]))
            elif path.startswith('/api/projects/') and path.endswith('/content-type'):
                project_id = path.split('/')[3]
                # The next run plans with this category ('auto' = the model's estimate).
                stored = self._checked_content_type(payload.get('content_type'))
                self.runtime.database.run_options(project_id, {'content_type': stored})
                self.json({'requested': stored, 'resolved': self.runtime.database.content_type(project_id)})
            elif path == '/api/content-categories':
                self.json(self.runtime.database.create_content_category(payload), HTTPStatus.CREATED)
            elif path == '/api/content-categories/restore':
                self.json(self.runtime.database.restore_builtin_categories())
            elif path.startswith('/api/content-categories/') and path.endswith('/delete'):
                if self.runtime.pipeline.has_running_jobs():
                    raise ValueError('진행 중인 작업이 끝난 뒤 카테고리를 지우세요.')
                self.json(self.runtime.database.delete_content_category(path.split('/')[3]))
            elif path.startswith('/api/content-categories/') and len(path.split('/')) == 4:
                self.json(self.runtime.database.update_content_category(path.split('/')[3], payload))
            elif path.startswith('/api/projects/') and path.endswith('/discovery-evaluation'):
                try:
                    self.json(save_evaluation(self.runtime.database, path.split('/')[3], payload))
                except EvaluationChanged as error:
                    self.json({'error':'evaluation_changed','message':str(error)}, HTTPStatus.CONFLICT)
            elif path.startswith("/api/projects/") and path.endswith("/run"):
                project_id = path.split("/")[3]
                self.runtime.database.get_project(project_id)
                saved_options = self.runtime.database.run_options(project_id)
                requested_options = payload.get('options') or {}
                if not isinstance(requested_options, dict):
                    raise ValueError('실행 설정은 객체여야 합니다.')
                effective_options = {**saved_options, **requested_options}
                if (payload.get('render_only') or effective_options.get('render')
                        or 'render_output_directory' in requested_options):
                    validate_output_directory(effective_options.get('render_output_directory'))
                if effective_options.get('analysis_workspace_directory'):
                    try:
                        validate_output_directory(effective_options['analysis_workspace_directory'])
                    except ValueError as error:
                        raise ValueError('분석 작업 폴더를 확인하세요. 존재하고 쓰기가 가능한 절대 경로가 필요합니다.') from error
                settings = self.runtime.settings.load()
                current_options = production_options(settings, self.runtime.settings.path.parent / 'models',
                                                     effective_options, render_only=bool(payload.get('render_only')))
                if current_options.get('content_type') not in (None, 'auto'):
                    self._checked_content_type(current_options['content_type'])
                accepted = self.runtime.pipeline.submit(
                    project_id, payload.get("manifest_path"), options=merge_run_options(
                        saved_options, current_options, requested_options,
                        render_only=bool(payload.get('render_only')), only_incomplete=bool(payload.get('only_incomplete'))),
                    resume=bool(payload.get("resume", True)),
                )
                response = {"accepted": accepted, "project_id": project_id}
                if not accepted:
                    response.update(error='project_busy', message='이 프로젝트가 이미 실행 또는 대기 중입니다. 작업을 시작한 창에서 진행 상황을 확인하세요.')
                self.json(response, HTTPStatus.ACCEPTED if accepted else HTTPStatus.CONFLICT)
            elif path.startswith("/api/projects/") and path.endswith("/cancel"):
                project_id = path.split("/")[3]
                self.runtime.database.get_project(project_id)
                accepted = self.runtime.pipeline.cancel(project_id)
                response = {"accepted": accepted, "project_id": project_id}
                if not accepted:
                    response.update(error='not_local_job', message='이 창에서 중단할 작업이 없습니다. 다른 창에서 시작한 작업은 해당 창에서 중단할 수 있습니다.')
                self.json(response, HTTPStatus.ACCEPTED if accepted else HTTPStatus.CONFLICT)
            elif path.startswith("/api/projects/") and path.endswith("/analysis"):
                project_id = path.split("/")[3]
                self.json(self.runtime.database.import_analysis(project_id, payload))
            elif path.startswith("/api/projects/") and path.endswith("/produce"):
                project_id = path.split("/")[3]
                project = self.runtime.database.get_project(project_id)
                executable = payload.get("executable")
                if not isinstance(executable, list):
                    raise ValueError("executable은 셸 문자열이 아닌 인자 배열이어야 합니다.")
                output_directory = payload.get("output_directory") or str(ROOT / "artifacts" / project_id / "producer")
                result = run_producer(executable, self.runtime.database.analysis_input(project_id), output_directory, project["duration_sec"])
                counts = self.runtime.database.import_analysis(project_id, result["manifest"])
                self.json({"project_id": project_id, "counts": counts, "command": result["command"]}, HTTPStatus.CREATED)
            elif path.startswith("/api/projects/") and path.endswith("/preprocess"):
                project_id = path.split("/")[3]
                project = self.runtime.database.get_project(project_id)
                media = json.loads(project.get("media_info_json") or "{}")
                plan = PreprocessPlan(
                    source_path=project["file_path"],
                    output_directory=payload.get("output_directory") or str(ROOT / "artifacts" / project_id),
                    audio_tracks=int(payload.get("audio_tracks", media.get("audio_tracks", 0))),
                    frame_interval_sec=float(payload["frame_interval_sec"]),
                )
                if payload.get("execute", False):
                    result = execute_preprocess(plan)
                    self.runtime.database.add_artifacts(project_id, [
                        {"kind": item["kind"], "path": item["path"], "metadata": {"command": item["command"]}}
                        for item in result["artifacts"]
                    ])
                    self.json({"project_id": project_id, **result})
                else:
                    self.json({"project_id": project_id, "dry_run": True, "commands": build_preprocess_commands(plan)})
            elif path.startswith("/api/projects/") and path.endswith("/scan-plan"):
                project_id = path.split("/")[3]
                project = self.runtime.database.get_project(project_id)
                windows = build_scan_plan(
                    project["duration_sec"], payload["coarse_window_sec"], payload.get("precision_ranges"),
                )
                encoded = [asdict(window) for window in windows]
                self.runtime.database.replace_scan_windows(project_id, encoded)
                self.json({"project_id": project_id, "windows": encoded}, HTTPStatus.CREATED)
            elif path.startswith("/api/projects/") and path.endswith("/transcript"):
                project_id = path.split("/")[3]
                project = self.runtime.database.get_project(project_id)
                segments = validate_transcript_segments(payload.get("segments", []), project["duration_sec"])
                self.runtime.database.replace_transcript(project_id, segments, imported_source=source_file_identity(project['file_path']))
                self.json({"project_id": project_id, "segment_count": len(segments)}, HTTPStatus.CREATED)
            elif path.startswith("/api/projects/") and path.endswith("/transcribe"):
                project_id = path.split("/")[3]
                project = self.runtime.database.get_project(project_id)
                executable = payload.get("executable")
                audio_paths = payload.get("audio_paths", [])
                if not isinstance(executable, list) or not all(isinstance(value, str) for value in executable):
                    raise ValueError("executable은 셸 문자열이 아닌 인자 배열이어야 합니다.")
                output_directory = payload.get("output_directory") or str(ROOT / "artifacts" / project_id / "stt")
                if payload.get("execute", False):
                    result = transcribe_tracks(
                        executable, audio_paths, project["duration_sec"], output_directory, payload.get("language"),
                    )
                    self.runtime.database.replace_transcript(project_id, result["segments"])
                    self.json({"project_id": project_id, **result}, HTTPStatus.CREATED)
                else:
                    commands = [build_stt_command(executable, SttJob(
                        audio_path, index, str(Path(output_directory) / f"audio-track-{index:02d}.json"), payload.get("language"),
                    )) for index, audio_path in enumerate(audio_paths)]
                    self.json({"project_id": project_id, "dry_run": True, "commands": commands})
            elif path.startswith("/api/candidates/") and path.endswith("/review"):
                self.json(self.runtime.database.review_candidate(path.split("/")[3], payload.get("decision", ""), payload.get("feedback", "")))
            elif path.startswith("/api/episodes/") and path.endswith("/review"):
                self.json(self.runtime.database.review_episode(path.split("/")[3], payload.get("approved")))
            elif path.startswith("/api/episodes/") and path.endswith("/render"):
                episode_id = path.split("/")[3]
                episode = self.runtime.database.get_episode(episode_id)
                project = self.runtime.database.get_project(episode['project_id'])
                output_path = payload.get("output_path") or str(Path(self.runtime.readiness_storage) / f"{episode_id}.mp4")
                plan = RenderPlan(
                    input_path=episode["file_path"], output_path=output_path,
                    cuts=tuple(self.runtime.database.get_timeline(episode_id)),
                    no_overwrite=isinstance(episode['metadata'].get('version_origin'), dict),
                    width=int(payload.get("width", 1920)), height=int(payload.get("height", 1080)),
                    source_has_audio=source_audio_from_project(project),
                )
                if not payload.get("execute", False):
                    self.json({"episode_id": episode_id, "dry_run": True, "plan": json.loads(export_plan(plan))})
                else:
                    self.runtime.database.set_render_status(episode_id, "RENDERING")
                    try:
                        result = render(plan)
                    except Exception:
                        self.runtime.database.set_render_status(episode_id, "FAILED")
                        raise
                    self.runtime.database.complete_episode_render(episode_id, result["output_path"],
                        {'subtitle_source':'none'}, style_plan_applied=False,
                        edit_clock=(result.get('verified_media') or {}).get('edit_clock'))
                    self.json({"episode_id": episode_id, **result})
            elif path.startswith("/api/episodes/") and path.endswith("/package"):
                episode_id = path.split("/")[3]
                episode = self.runtime.database.get_episode(episode_id)
                package = MetadataPackage.from_dict(payload["metadata"])
                output_directory = payload.get("output_directory") or str(Path(self.runtime.readiness_storage) / episode_id)
                timestamps = [float(value) for value in payload.get("thumbnail_timestamps", [])]
                video_path = episode.get("output_mp4_path") or str(Path(self.runtime.readiness_storage) / f"{episode_id}.mp4")
                commands = build_thumbnail_commands("ffmpeg", video_path, timestamps, output_directory) if timestamps else []
                if payload.get("execute", False):
                    paths = write_metadata_package(package, output_directory)
                    thumbnails = extract_thumbnails(video_path, timestamps, output_directory) if timestamps else []
                    self.runtime.database.set_episode_package(episode_id, asdict(package))
                    self.json({"episode_id": episode_id, **paths, "thumbnails": thumbnails})
                else:
                    self.json({"episode_id": episode_id, "dry_run": True, "thumbnail_commands": commands})
            elif path.startswith('/api/episodes/') and path.endswith('/thumbnail-drafts'):
                from .media import probe_media
                from .thumbnail_design import draft_preview, make_drafts
                episode_id = path.split('/')[3]
                episode = self.runtime.database.get_episode(episode_id)
                video = episode.get('output_mp4_path')
                if not video or not Path(video).is_file():
                    raise ValueError('저장된 영상 파일이 없습니다. 먼저 영상을 저장하세요.')
                folder = Path(self.runtime.readiness_storage) / episode_id / 'thumbnail-drafts'
                info = probe_media(video)
                # The person detector the user turned on for this project (never downloads here).
                options = self.runtime.database.run_options(episode['project_id'])
                framing_command = (options.get('framing_executable')
                                   if options.get('framing_detection') is not False else None)
                find_people = None
                if framing_command:
                    from .framing import measure_frame_people
                    find_people = lambda times: measure_frame_people(framing_command, video, times, folder / 'people')
                result = make_drafts(video, info.duration_sec, payload, folder, size=(info.width, info.height),
                                     find_people=find_people)
                for draft in result['drafts']:
                    draft['data_url'] = draft_preview(draft['path'], folder)
                self.json({'episode_id': episode_id, **result})
            elif path.startswith('/api/episodes/') and path.endswith('/thumbnail'):
                from .thumbnail_design import draft_preview
                episode_id = path.split('/')[3]
                self.runtime.database.get_episode(episode_id)
                folder = Path(self.runtime.readiness_storage) / episode_id / 'thumbnail-drafts'
                draft_preview(str(payload.get('path') or ''), folder)
                chosen = str(Path(payload['path']).expanduser().resolve())
                self.runtime.database.set_episode_thumbnail(episode_id, chosen)
                self.json({'episode_id': episode_id, 'thumbnail_path': chosen})
            elif path.startswith("/api/episodes/") and path.endswith("/editor-export"):
                episode_id = path.split("/")[3]
                episode = self.runtime.database.get_episode(episode_id)
                output_directory = payload.get("output_directory") or str(ROOT / "exports" / episode_id)
                result = export_editor_bundle(
                    episode["file_path"], self.runtime.database.get_timeline(episode_id), output_directory,
                    title=payload.get("title") or episode.get("title") or episode_id,
                    fps=payload.get("fps", 30),
                    cross_transitions=((episode.get('metadata') or {}).get('style_edit_plan') or {}).get(
                        'cross_transitions', []),
                )
                self.json({"episode_id": episode_id, **result}, HTTPStatus.CREATED)
            elif path.startswith('/api/episodes/') and path.endswith('/upload-metadata'):
                episode_id = path.split('/')[3]
                episode = self.runtime.database.get_episode(episode_id)
                title = str(payload.get('title', '')).strip()
                description = str(payload.get('description', ''))
                if not title or len(title) > 100 or len(description.encode('utf-8')) > 5000:
                    raise ValueError('제목(1~100자)과 설명(UTF-8 5,000바이트 이내)을 확인하세요.')
                self.runtime.database.update_episode_metadata(episode_id, {**episode['metadata'], 'title': title, 'selected_title': title, 'description': description})
                self.json({'saved': True})
            elif path.startswith("/api/episodes/") and path.endswith("/publish"):
                episode_id = path.split("/")[3]
                self.json(self.runtime.database.queue_upload(episode_id, payload.get("privacy_status", "PRIVATE")), HTTPStatus.CREATED)
            elif path.startswith("/api/uploads/") and path.endswith("/run"):
                upload_id = path.split("/")[3]
                accepted = self.runtime.uploads.submit(upload_id)
                self.json({"upload_id": upload_id, "accepted": accepted}, HTTPStatus.ACCEPTED if accepted else HTTPStatus.CONFLICT)
            elif path.startswith("/api/uploads/") and path.endswith("/cancel"):
                upload_id = path.split("/")[3]
                accepted = self.runtime.uploads.cancel(upload_id)
                self.json(
                    {"upload_id": upload_id, "accepted": accepted},
                    HTTPStatus.ACCEPTED if accepted else HTTPStatus.CONFLICT,
                )
            elif path.startswith("/api/uploads/") and path.endswith("/thumbnail"):
                upload_id = path.split("/")[3]
                job = next((item for item in self.runtime.database.list_uploads() if item["upload_id"] == upload_id), None)
                if not job or job["status"] != "COMPLETE" or not job.get("youtube_video_id"):
                    raise ValueError("완료된 YouTube 업로드가 필요합니다.")
                thumbnail_path = payload.get("thumbnail_path") or job.get("thumbnail_path")
                method = getattr(self.runtime.uploads.client, "upload_thumbnail", None)
                if not method:
                    raise ValueError("현재 YouTube 클라이언트가 썸네일 업로드를 지원하지 않습니다.")
                result = method(job["youtube_video_id"], thumbnail_path)
                self.json({"upload": self.runtime.database.record_thumbnail_uploaded(upload_id), "youtube": result})
            elif path.startswith("/api/uploads/") and path.endswith("/publication"):
                upload_id = path.split("/")[3]
                job = next((item for item in self.runtime.database.list_uploads() if item["upload_id"] == upload_id), None)
                if not job or job["status"] != "COMPLETE" or not job.get("youtube_video_id"):
                    raise ValueError("완료된 YouTube 업로드가 필요합니다.")
                privacy = str(payload.get("privacy_status", "")).upper()
                publish_at = datetime.fromisoformat(payload["publish_at"]) if payload.get("publish_at") else None
                method = getattr(self.runtime.uploads.client, "update_video_status", None)
                if not method:
                    raise ValueError("현재 YouTube 클라이언트가 공개 상태 변경을 지원하지 않습니다.")
                result = method(job["youtube_video_id"], privacy, publish_at)
                recorded = self.runtime.database.record_upload_publication(
                    upload_id, "SCHEDULED" if publish_at else privacy,
                    publish_at.isoformat() if publish_at else None,
                )
                self.json({"upload": recorded, "youtube": result})
            else:
                self.json({"error": "not_found"}, HTTPStatus.NOT_FOUND)
        except ValueError as error:
            self.json({"error": "invalid_request", "message": str(error)}, HTTPStatus.BAD_REQUEST)
        except RenderError as error:
            self.json({"error": "render_error", "message": str(error)}, HTTPStatus.UNPROCESSABLE_ENTITY)
        except KeyError as error:
            self.json({"error": "not_found", "id": str(error.args[0])}, HTTPStatus.NOT_FOUND)
        except Exception as error:
            self.log_error("Unhandled POST error: %s", error)
            self.json(
                {"error": "internal_error", "message": "요청을 처리하는 중 내부 오류가 발생했습니다."},
                HTTPStatus.INTERNAL_SERVER_ERROR,
            )
        finally:
            if stage_lease is not None:
                stage_lease.close()

    def body(self) -> dict:
        return read_json_object(
            self.rfile, self.headers.get("Content-Length"), self.headers.get("Content-Type"),
            max_bytes=self.runtime.max_request_bytes,
        )

    def do_OPTIONS(self) -> None:
        self.send_response(HTTPStatus.NO_CONTENT)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "Authorization, Content-Type")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.end_headers()

    def unauthorized(self) -> None:
        encoded = json.dumps({
            "error": "unauthorized", "message": "유효한 Bearer API key가 필요합니다.",
        }, ensure_ascii=False).encode()
        self.send_response(HTTPStatus.UNAUTHORIZED)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(encoded)))
        self.send_header("WWW-Authenticate", 'Bearer realm="aicut"')
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(encoded)

    def json(self, value: object, status: HTTPStatus = HTTPStatus.OK) -> None:
        encoded = json.dumps(value, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(encoded)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(encoded)

    def serve_static(self, request_path: str) -> None:
        try:
            target = resolve_static_file(ROOT / "dist", request_path)
        except StaticFileError:
            return self.json({"error": "invalid_path"}, HTTPStatus.BAD_REQUEST)
        except FileNotFoundError:
            return self.json({"error": "frontend_not_built"}, HTTPStatus.NOT_FOUND)
        content = target.read_bytes()
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", mimetypes.guess_type(target.name)[0] or "application/octet-stream")
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)

    def log_message(self, format: str, *args: object) -> None:
        print(f"[AICUT] {self.address_string()} {format % args}")


class ApiServer(ThreadingHTTPServer):
    def __init__(self, address: tuple[str, int], runtime: Runtime):
        self.runtime = runtime
        super().__init__(address, ApiHandler)


def create_server(host: str, port: int, runtime: Runtime) -> ApiServer:
    return ApiServer((host, port), runtime)


def main() -> None:
    parser = argparse.ArgumentParser(description="AICUT local API and web server")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8787)
    args = parser.parse_args()
    interval = float(os.environ.get("AICUT_SCHEDULER_INTERVAL_SEC", "60"))
    backup_interval = float(os.environ.get("AICUT_BACKUP_INTERVAL_SEC", "86400"))
    runtime = create_runtime()
    runtime.start_scheduler(interval, backup_interval)
    print(f"AICUT local runtime: http://{args.host}:{args.port}")
    server = create_server(args.host, args.port, runtime)
    try:
        server.serve_forever()
    finally:
        runtime.shutdown()
        server.server_close()


if __name__ == "__main__":
    main()
