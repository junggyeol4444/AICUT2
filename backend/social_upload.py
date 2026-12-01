"""TikTok, Facebook Page and Instagram uploads for reviewed episodes.

Each platform uses the user's own developer app credentials and an OAuth
login in the system browser; tokens are stored with the same encrypted store
as YouTube. Uploads only start for episodes a person approved, and the most
conservative publishing mode each platform offers is the default:

* TikTok: the video is sent to the creator's TikTok inbox as a draft
  (``video.upload`` scope); the person finishes posting in the TikTok app.
* Facebook Page: the video is created unpublished unless the person
  explicitly asks to publish it.
* Instagram: the Graph API has no private or draft post. Publishing a Reel
  is public, so it requires an explicit confirmation in the request.
"""
from __future__ import annotations

import hashlib
import json
import math
import secrets
import threading
import time
import uuid
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, build_opener

GRAPH_VERSION = 'v26.0'
TIKTOK_AUTHORIZE = 'https://www.tiktok.com/v2/auth/authorize/'
TIKTOK_TOKEN = 'https://open.tiktokapis.com/v2/oauth/token/'
TIKTOK_INBOX_INIT = 'https://open.tiktokapis.com/v2/post/publish/inbox/video/init/'
TIKTOK_STATUS = 'https://open.tiktokapis.com/v2/post/publish/status/fetch/'
MEGABYTE = 1024 * 1024
PLATFORMS = ('tiktok', 'facebook', 'instagram')


class SocialUploadError(RuntimeError):
    """Messages may be shown to the user and never contain tokens."""


def _opener():
    return build_opener()


def _read_json(response):
    raw = response.read()
    try:
        return json.loads(raw.decode('utf-8')) if raw else {}
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise SocialUploadError('플랫폼 응답을 읽지 못했습니다.') from None


def http_json(method, url, *, data=None, headers=None, opener=None, timeout=120):
    request = Request(url, data=data, method=method, headers=headers or {})
    try:
        with (opener or _opener()).open(request, timeout=timeout) as response:
            return response.status, _read_json(response), dict(response.headers)
    except HTTPError as error:
        try:
            detail = json.loads(error.read().decode('utf-8'))
        except Exception:
            detail = {}
        message = (detail.get('error') or {}) if isinstance(detail.get('error'), dict) else {}
        text = message.get('message') or detail.get('error_description') or detail.get('message') or ''
        raise SocialUploadError(f'플랫폼 요청이 거부되었습니다(HTTP {error.code}). {str(text)[:300]}'.strip()) from None
    except (URLError, TimeoutError, OSError):
        raise SocialUploadError('플랫폼에 연결하지 못했습니다. 네트워크 상태를 확인하세요.') from None


def tiktok_chunk_plan(size):
    """Chunk rules from TikTok's media transfer guide (5–64 MB, at most 1,000 chunks)."""
    if type(size) is not int or size <= 0:
        raise SocialUploadError('업로드할 영상 파일이 비어 있습니다.')
    if size < 5 * MEGABYTE:
        return size, 1
    chunk = max(10 * MEGABYTE, math.ceil(size / 1000))
    if chunk > 64 * MEGABYTE:
        raise SocialUploadError('TikTok에 보낼 수 있는 파일 크기를 넘었습니다.')
    count = max(1, size // chunk)
    if size - chunk * (count - 1) > 128 * MEGABYTE:
        raise SocialUploadError('TikTok 마지막 조각 크기 제한을 넘었습니다.')
    return chunk, count


def tiktok_code_challenge(verifier):
    # TikTok desktop PKCE uses the hex SHA-256 digest of the verifier.
    return hashlib.sha256(verifier.encode('ascii')).hexdigest()


class TikTokClient:
    def __init__(self, client_key, client_secret, redirect_uri, tokens=None, *, opener=None, clock=time.time):
        self.client_key, self.client_secret, self.redirect_uri = client_key, client_secret, redirect_uri
        self.tokens, self.opener, self.clock = tokens, opener, clock
        self.pending = {}

    def authorization_url(self):
        state, verifier = secrets.token_urlsafe(24), secrets.token_urlsafe(64)[:96]
        self.pending = {'state': state, 'verifier': verifier}
        query = urlencode({'client_key': self.client_key, 'response_type': 'code', 'scope': 'user.info.basic,video.upload',
                           'redirect_uri': self.redirect_uri, 'state': state,
                           'code_challenge': tiktok_code_challenge(verifier), 'code_challenge_method': 'S256'})
        return TIKTOK_AUTHORIZE + '?' + query

    def _token(self, values):
        body = urlencode({'client_key': self.client_key, 'client_secret': self.client_secret, **values}).encode()
        _, payload, _ = http_json('POST', TIKTOK_TOKEN, data=body, opener=self.opener,
                                  headers={'Content-Type': 'application/x-www-form-urlencoded'})
        if not payload.get('access_token'):
            raise SocialUploadError('TikTok 로그인 토큰을 받지 못했습니다.')
        self.tokens = {'access_token': payload['access_token'], 'refresh_token': payload.get('refresh_token', ''),
                       'expires_at': self.clock() + float(payload.get('expires_in', 0)),
                       'open_id': payload.get('open_id'), 'scope': payload.get('scope', '')}
        return self.tokens

    def exchange(self, code, state):
        if not self.pending or not secrets.compare_digest(str(state), self.pending['state']):
            raise SocialUploadError('TikTok 로그인 확인값이 일치하지 않습니다. 다시 연결하세요.')
        verifier = self.pending['verifier']
        self.pending = {}
        tokens = self._token({'code': code, 'grant_type': 'authorization_code', 'redirect_uri': self.redirect_uri,
                              'code_verifier': verifier})
        if 'video.upload' not in str(tokens.get('scope', '')).split(','):
            raise SocialUploadError('TikTok에서 영상 업로드 권한(video.upload)이 승인되지 않았습니다.')
        return tokens

    def access_token(self):
        if not self.tokens:
            raise SocialUploadError('TikTok 계정을 먼저 연결하세요.')
        if self.tokens.get('expires_at', 0) - 60 <= self.clock():
            if not self.tokens.get('refresh_token'):
                raise SocialUploadError('TikTok 로그인이 만료되었습니다. 다시 연결하세요.')
            self._token({'grant_type': 'refresh_token', 'refresh_token': self.tokens['refresh_token']})
        return self.tokens['access_token']

    def upload(self, path, *, progress=None, cancel=None, poll_interval=3.0, poll_limit=60, sleep=time.sleep):
        size = Path(path).stat().st_size
        chunk, count = tiktok_chunk_plan(size)
        headers = {'Authorization': 'Bearer ' + self.access_token(), 'Content-Type': 'application/json; charset=UTF-8'}
        body = json.dumps({'source_info': {'source': 'FILE_UPLOAD', 'video_size': size, 'chunk_size': chunk,
                                           'total_chunk_count': count}}).encode()
        _, payload, _ = http_json('POST', TIKTOK_INBOX_INIT, data=body, headers=headers, opener=self.opener)
        data = payload.get('data') or {}
        upload_url, publish_id = data.get('upload_url'), data.get('publish_id')
        if not isinstance(upload_url, str) or not upload_url.startswith('https://') or not publish_id:
            raise SocialUploadError('TikTok 업로드 주소를 받지 못했습니다.')
        with open(path, 'rb') as stream:
            for index in range(count):
                if cancel is not None and cancel.is_set():
                    raise SocialUploadError('업로드를 취소했습니다.')
                first = index * chunk
                last = size - 1 if index == count - 1 else first + chunk - 1
                piece = stream.read(last - first + 1)
                status, _, _ = http_json('PUT', upload_url, data=piece, opener=self.opener, timeout=600, headers={
                    'Content-Type': 'video/mp4', 'Content-Length': str(len(piece)),
                    'Content-Range': f'bytes {first}-{last}/{size}'})
                expected = 201 if index == count - 1 else 206
                if status != expected:
                    raise SocialUploadError(f'TikTok이 {index + 1}번째 조각을 예상과 다르게 처리했습니다(HTTP {status}).')
                if progress:
                    progress(last + 1, size)
        for _ in range(poll_limit):
            _, payload, _ = http_json('POST', TIKTOK_STATUS, data=json.dumps({'publish_id': publish_id}).encode(),
                                      headers={**headers, 'Authorization': 'Bearer ' + self.access_token()},
                                      opener=self.opener)
            state = (payload.get('data') or {}).get('status')
            if state == 'FAILED':
                reason = (payload.get('data') or {}).get('fail_reason') or ''
                raise SocialUploadError(f'TikTok 처리에 실패했습니다. {reason}'.strip())
            if state in ('SEND_TO_USER_INBOX', 'PUBLISH_COMPLETE'):
                return {'remote_id': publish_id, 'remote_status': state}
            sleep(poll_interval)
        return {'remote_id': publish_id, 'remote_status': 'PROCESSING'}


class MetaClient:
    """Facebook Login (manual flow) for Page videos and the Page-linked Instagram account."""

    def __init__(self, app_id, app_secret, redirect_uri, tokens=None, *, config_id='', opener=None):
        self.app_id, self.app_secret, self.redirect_uri = app_id, app_secret, redirect_uri
        self.config_id, self.tokens, self.opener = config_id, tokens, opener
        self.pending = {}

    def graph(self, path):
        return f'https://graph.facebook.com/{GRAPH_VERSION}/{path}'

    def authorization_url(self):
        state = secrets.token_urlsafe(24)
        self.pending = {'state': state}
        values = {'client_id': self.app_id, 'redirect_uri': self.redirect_uri, 'state': state, 'response_type': 'code'}
        if self.config_id:
            values['config_id'] = self.config_id  # Facebook Login for Business configuration
        else:
            values['scope'] = ('pages_show_list,pages_read_engagement,pages_manage_posts,'
                               'instagram_basic,instagram_content_publish,business_management')
        return f'https://www.facebook.com/{GRAPH_VERSION}/dialog/oauth?' + urlencode(values)

    def _get(self, path, values):
        _, payload, _ = http_json('GET', self.graph(path) + '?' + urlencode(values), opener=self.opener)
        return payload

    def exchange(self, code, state):
        if not self.pending or not secrets.compare_digest(str(state), self.pending['state']):
            raise SocialUploadError('Facebook 로그인 확인값이 일치하지 않습니다. 다시 연결하세요.')
        self.pending = {}
        short = self._get('oauth/access_token', {'client_id': self.app_id, 'redirect_uri': self.redirect_uri,
                                                 'client_secret': self.app_secret, 'code': code})
        if not short.get('access_token'):
            raise SocialUploadError('Facebook 로그인 토큰을 받지 못했습니다.')
        long = self._get('oauth/access_token', {'grant_type': 'fb_exchange_token', 'client_id': self.app_id,
                                                'client_secret': self.app_secret, 'fb_exchange_token': short['access_token']})
        user_token = long.get('access_token') or short['access_token']
        pages = self._get('me/accounts', {'fields': 'id,name,access_token,instagram_business_account',
                                          'access_token': user_token}).get('data') or []
        self.tokens = {'user_access_token': user_token, 'pages': [
            {'id': str(page['id']), 'name': str(page.get('name', '')), 'access_token': page['access_token'],
             'instagram_user_id': str((page.get('instagram_business_account') or {}).get('id') or '') or None}
            for page in pages if isinstance(page, dict) and page.get('id') and page.get('access_token')]}
        if not self.tokens['pages']:
            raise SocialUploadError('업로드 권한이 있는 Facebook 페이지를 찾지 못했습니다.')
        return self.tokens

    def page(self, page_id):
        page = next((item for item in (self.tokens or {}).get('pages', []) if item['id'] == str(page_id)), None)
        if not page:
            raise SocialUploadError('연결된 Facebook 페이지를 다시 선택하세요.')
        return page

    def targets(self):
        pages = (self.tokens or {}).get('pages', [])
        return {'facebook': [{'id': p['id'], 'name': p['name']} for p in pages],
                'instagram': [{'id': p['instagram_user_id'], 'name': p['name'], 'page_id': p['id']}
                              for p in pages if p.get('instagram_user_id')]}

    @staticmethod
    def _multipart(fields, file_field=None, file_bytes=b''):
        boundary = uuid.uuid4().hex
        parts = []
        for key, value in fields.items():
            parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{key}"\r\n\r\n{value}\r\n'.encode())
        if file_field:
            parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{file_field}"; filename="chunk"\r\n'
                         'Content-Type: application/octet-stream\r\n\r\n'.encode() + file_bytes + b'\r\n')
        parts.append(f'--{boundary}--\r\n'.encode())
        return b''.join(parts), f'multipart/form-data; boundary={boundary}'

    def upload_page_video(self, page_id, path, title, description, *, publish=False, progress=None, cancel=None):
        page = self.page(page_id)
        size = Path(path).stat().st_size
        url = f'https://graph-video.facebook.com/{GRAPH_VERSION}/{page["id"]}/videos'
        def post(fields, file_bytes=None):
            body, content_type = self._multipart({**fields, 'access_token': page['access_token']},
                                                 'video_file_chunk' if file_bytes is not None else None,
                                                 file_bytes or b'')
            return http_json('POST', url, data=body, headers={'Content-Type': content_type},
                             opener=self.opener, timeout=600)[1]
        started = post({'upload_phase': 'start', 'file_size': str(size)})
        session, video_id = started.get('upload_session_id'), started.get('video_id')
        start, end = int(started.get('start_offset', 0)), int(started.get('end_offset', 0))
        if not session or not video_id:
            raise SocialUploadError('Facebook 업로드 세션을 만들지 못했습니다.')
        with open(path, 'rb') as stream:
            while start < end:
                if cancel is not None and cancel.is_set():
                    post({'upload_phase': 'cancel', 'upload_session_id': session})
                    raise SocialUploadError('업로드를 취소했습니다.')
                stream.seek(start)
                piece = stream.read(end - start)
                reply = post({'upload_phase': 'transfer', 'upload_session_id': session, 'start_offset': str(start)}, piece)
                new_start, new_end = int(reply.get('start_offset', -1)), int(reply.get('end_offset', -1))
                if new_start <= start or new_end < new_start:
                    raise SocialUploadError('Facebook이 업로드 위치를 올바르게 돌려주지 않았습니다.')
                start, end = new_start, new_end
                if progress:
                    progress(min(start, size), size)
        finished = post({'upload_phase': 'finish', 'upload_session_id': session, 'title': title,
                         'description': description, 'published': 'true' if publish else 'false'})
        if finished.get('success') is not True:
            raise SocialUploadError('Facebook 업로드를 마무리하지 못했습니다.')
        return {'remote_id': str(video_id), 'remote_status': 'PUBLISHED' if publish else 'UNPUBLISHED'}

    def upload_instagram_reel(self, ig_user_id, path, caption, *, progress=None, cancel=None,
                              poll_interval=5.0, poll_limit=360, sleep=time.sleep):
        page = next((item for item in (self.tokens or {}).get('pages', [])
                     if item.get('instagram_user_id') == str(ig_user_id)), None)
        if not page:
            raise SocialUploadError('연결된 Instagram 프로페셔널 계정을 다시 선택하세요.')
        token = page['access_token']
        auth = {'Authorization': 'Bearer ' + token, 'Content-Type': 'application/json'}
        _, container, _ = http_json('POST', self.graph(f'{ig_user_id}/media'), opener=self.opener, headers=auth,
                                    data=json.dumps({'media_type': 'REELS', 'upload_type': 'resumable',
                                                     'caption': caption}).encode())
        container_id = container.get('id')
        upload_uri = container.get('uri') or f'https://rupload.facebook.com/ig-api-upload/{GRAPH_VERSION}/{container_id}'
        if not container_id or not str(upload_uri).startswith('https://rupload.facebook.com/'):
            raise SocialUploadError('Instagram 업로드 컨테이너를 만들지 못했습니다.')
        size = Path(path).stat().st_size
        if cancel is not None and cancel.is_set():
            raise SocialUploadError('업로드를 취소했습니다.')
        with open(path, 'rb') as stream:
            # Stream the file body; Content-Length lets urllib send it without loading it into memory.
            status, reply, _ = http_json('POST', upload_uri, data=stream, opener=self.opener, timeout=1800, headers={
                'Authorization': 'OAuth ' + token, 'offset': '0', 'file_size': str(size),
                'Content-Length': str(size)})
        if status != 200 or reply.get('success') is False:
            raise SocialUploadError('Instagram에 영상을 보내지 못했습니다.')
        if progress:
            progress(size, size)
        for _ in range(poll_limit):
            if cancel is not None and cancel.is_set():
                raise SocialUploadError('게시 전에 취소했습니다. Instagram에는 게시되지 않았습니다.')
            _, state, _ = http_json('GET', self.graph(container_id) + '?' + urlencode(
                {'fields': 'status_code', 'access_token': token}), opener=self.opener)
            code = state.get('status_code')
            if code == 'FINISHED':
                break
            if code in ('ERROR', 'EXPIRED'):
                raise SocialUploadError(f'Instagram 영상 처리에 실패했습니다({code}).')
            sleep(poll_interval)
        else:
            raise SocialUploadError('Instagram 영상 처리가 끝나지 않아 게시하지 않았습니다. 나중에 다시 시도하세요.')
        _, published, _ = http_json('POST', self.graph(f'{ig_user_id}/media_publish'), opener=self.opener, headers=auth,
                                    data=json.dumps({'creation_id': container_id}).encode())
        if not published.get('id'):
            raise SocialUploadError('Instagram 게시를 완료하지 못했습니다.')
        return {'remote_id': str(published['id']), 'remote_status': 'PUBLISHED'}


class SocialPublisher:
    """Owns platform credentials and runs one reviewed upload at a time per job."""

    def __init__(self, database, directory, secret, *, client_factory=None):
        from .token_store import EncryptedTokenStore
        self.database, self.directory, self.secret = database, Path(directory), secret
        self.store = EncryptedTokenStore(self.directory / 'social-accounts.enc', secret) if secret else None
        self.config = (self.store.load() if self.store else None) or {}
        self.factory = client_factory or {'tiktok': TikTokClient, 'meta': MetaClient}
        self.clients = {}
        self.cancel_events = {}
        self.lock = threading.Lock()
        for name in ('tiktok', 'meta'):
            if self.config.get(name):
                self._build(name)

    def _redirect(self, name, port):
        return f'http://127.0.0.1:{port}/api/social/{name}/oauth/callback'

    def _build(self, name, port=None):
        entry = self.config[name]
        redirect = self._redirect(name, port) if port else entry['redirect_uri']
        if name == 'tiktok':
            client = self.factory['tiktok'](entry['client_key'], entry['client_secret'], redirect, entry.get('tokens'))
        else:
            client = self.factory['meta'](entry['app_id'], entry['app_secret'], redirect, entry.get('tokens'),
                                          config_id=entry.get('config_id', ''))
        self.clients[name] = client
        return client

    def _save(self):
        if not self.store:
            raise SocialUploadError('운영체제의 암호화 저장소를 사용할 수 없습니다. 데스크톱 앱에서 설정하세요.')
        self.store.save(self.config)

    def configure(self, name, payload, port):
        if name not in ('tiktok', 'meta'):
            raise SocialUploadError('지원하지 않는 플랫폼입니다.')
        keys = ('client_key', 'client_secret') if name == 'tiktok' else ('app_id', 'app_secret')
        values = {key: str(payload.get(key, '')).strip() for key in keys}
        if any(not value or len(value) > 1024 for value in values.values()):
            raise SocialUploadError('개발자 앱의 키와 보안 비밀번호를 입력하세요.')
        if name == 'meta':
            config_id = str(payload.get('config_id', '') or '').strip()
            if len(config_id) > 128:
                raise SocialUploadError('Facebook 로그인 구성 ID가 올바르지 않습니다.')
            values['config_id'] = config_id
        previous = self.config.get(name) or {}
        same_app = all(previous.get(key) == values[key] for key in keys)
        self.config[name] = {**values, 'redirect_uri': self._redirect(name, port),
                             **({'tokens': previous['tokens']} if same_app and previous.get('tokens') else {})}
        self._save()
        self._build(name, port)
        return self.status()

    def start(self, name, port):
        if name not in self.config:
            raise SocialUploadError('개발자 앱 설정을 먼저 저장하세요.')
        self.config[name]['redirect_uri'] = self._redirect(name, port)
        client = self._build(name, port)
        return {'authorization_url': client.authorization_url(), 'redirect_uri': self._redirect(name, port)}

    def callback(self, name, code, state):
        client = self.clients.get(name)
        if not client:
            raise SocialUploadError('연결을 다시 시작하세요.')
        tokens = client.exchange(code, state)
        self.config[name]['tokens'] = tokens
        self._save()
        return self.status()

    def disconnect(self, name):
        if name in self.config:
            self.config[name].pop('tokens', None)
            self._save()
            self._build(name)
        return self.status()

    def status(self):
        tiktok, meta = self.clients.get('tiktok'), self.clients.get('meta')
        targets = meta.targets() if meta and meta.tokens else {'facebook': [], 'instagram': []}
        return {'secure_storage': bool(self.store),
                'tiktok': {'configured': bool(tiktok), 'connected': bool(tiktok and tiktok.tokens),
                           'mode': 'inbox_draft'},
                'facebook': {'configured': bool(meta), 'connected': bool(targets['facebook']),
                             'targets': targets['facebook']},
                'instagram': {'configured': bool(meta), 'connected': bool(targets['instagram']),
                              'targets': targets['instagram'], 'public_only': True}}

    def create(self, payload):
        platform = payload.get('platform')
        if platform not in PLATFORMS:
            raise SocialUploadError('지원하지 않는 업로드 플랫폼입니다.')
        episode_id = str(payload.get('episode_id', ''))
        caption = str(payload.get('caption', '')).strip()
        if len(caption) > 2200:
            raise SocialUploadError('설명은 2,200자 이하로 입력하세요.')
        target = str(payload.get('target_id', '') or '')
        publish = payload.get('publish', False)
        if type(publish) is not bool:
            raise SocialUploadError('게시 여부 값이 올바르지 않습니다.')
        if platform == 'instagram' and payload.get('confirm_public') is not True:
            raise SocialUploadError('Instagram 릴스는 비공개로 올릴 수 없어 바로 공개 게시됩니다. 공개 게시에 동의해야 합니다.')
        if platform in ('facebook', 'instagram'):
            meta = self.clients.get('meta')
            available = (meta.targets()[platform] if meta and meta.tokens else [])
            if target not in {item['id'] for item in available}:
                raise SocialUploadError('업로드할 페이지 또는 계정을 선택하세요.')
        elif not (self.clients.get('tiktok') and self.clients['tiktok'].tokens):
            raise SocialUploadError('TikTok 계정을 먼저 연결하세요.')
        return self.database.create_social_upload(episode_id, platform, target, caption,
                                                  publish if platform == 'facebook' else platform == 'instagram')

    def run(self, job_id, *, background=True):
        job = self.database.get_social_upload(job_id)
        if job['status'] not in ('QUEUED', 'FAILED', 'CANCELLED'):
            raise SocialUploadError('이미 진행 중이거나 끝난 업로드입니다.')
        path = self.database.approved_output_for_upload(job['episode_id'])
        with self.lock:
            if job_id in self.cancel_events:
                raise SocialUploadError('이미 진행 중인 업로드입니다.')
            cancel = self.cancel_events[job_id] = threading.Event()
        self.database.update_social_upload(job_id, status='UPLOADING', error=None, uploaded_bytes=0)

        def work():
            try:
                def progress(done, total):
                    self.database.update_social_upload(job_id, uploaded_bytes=int(done), total_bytes=int(total))
                if job['platform'] == 'tiktok':
                    result = self.clients['tiktok'].upload(path, progress=progress, cancel=cancel)
                    self._persist_tokens('tiktok')
                elif job['platform'] == 'facebook':
                    title = self.database.get_episode(job['episode_id']).get('title') or ''
                    result = self.clients['meta'].upload_page_video(job['target_id'], path, title, job['caption'],
                                                                    publish=bool(job['publish']),
                                                                    progress=progress, cancel=cancel)
                else:
                    result = self.clients['meta'].upload_instagram_reel(job['target_id'], path, job['caption'],
                                                                        progress=progress, cancel=cancel)
                self.database.update_social_upload(job_id, status='COMPLETE', remote_id=result['remote_id'],
                                                   remote_status=result['remote_status'])
            except Exception as error:
                status = 'CANCELLED' if cancel.is_set() else 'FAILED'
                message = str(error) if isinstance(error, SocialUploadError) else '업로드 중 오류가 발생했습니다.'
                self.database.update_social_upload(job_id, status=status, error=message)
            finally:
                with self.lock:
                    self.cancel_events.pop(job_id, None)
        if background:
            threading.Thread(target=work, name=f'social-upload-{job_id}', daemon=True).start()
        else:
            work()
        return self.database.get_social_upload(job_id)

    def _persist_tokens(self, name):
        client = self.clients.get(name)
        if client and client.tokens and self.config.get(name, {}).get('tokens') != client.tokens:
            self.config[name]['tokens'] = client.tokens
            self._save()

    def active(self):
        with self.lock:
            return bool(self.cancel_events)

    def cancel(self, job_id):
        with self.lock:
            event = self.cancel_events.get(job_id)
        if event:
            event.set()
        return bool(event)

    def shutdown(self):
        with self.lock:
            for event in self.cancel_events.values():
                event.set()
