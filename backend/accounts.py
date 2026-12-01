"""Desktop account configuration. Credentials never appear in public status responses."""
from pathlib import Path
from urllib.parse import urlparse

from .oauth import YouTubeOAuth, OAuthYouTubeClient
from .token_store import EncryptedTokenStore
from .upload import UnconfiguredYouTubeClient


class DesktopAccounts:
    def __init__(self, directory, secret):
        self.directory = Path(directory)
        self.secret = secret
        self.store = EncryptedTokenStore(self.directory / 'account-settings.enc', secret) if secret else None

    def restore(self, runtime):
        config = self.store.load() if self.store else None
        if config and config.get('youtube'):
            self._apply(runtime, config['youtube'])

    def _apply(self, runtime, config):
        runtime.youtube_oauth = YouTubeOAuth(**config, token_store=EncryptedTokenStore(
            self.directory / 'youtube-tokens.enc', self.secret))
        runtime.uploads.client = OAuthYouTubeClient(runtime.youtube_oauth) if runtime.youtube_oauth.tokens else UnconfiguredYouTubeClient()

    def configure_youtube(self, runtime, payload, port):
        if not self.store:
            raise ValueError('운영체제의 암호화 저장소를 사용할 수 없습니다. 데스크톱 앱에서 설정하세요.')
        client_id = str(payload.get('client_id', '')).strip()
        client_secret = str(payload.get('client_secret', '')).strip()
        if not client_id or not client_secret or len(client_id) > 1024 or len(client_secret) > 1024:
            raise ValueError('Google 데스크톱 앱의 OAuth 클라이언트 ID와 보안 비밀번호를 입력하세요.')
        old = self.store.load() or {}
        previous = old.get('youtube', {})
        if previous.get('client_id') and previous['client_id'] != client_id:
            EncryptedTokenStore(self.directory / 'youtube-tokens.enc', self.secret).save({})
        config = {'client_id': client_id, 'client_secret': client_secret,
                  'redirect_uri': f'http://127.0.0.1:{port}/api/youtube/oauth/callback'}
        self._apply(runtime, config)
        old['youtube'] = config
        self.store.save(old)
        return self.status(runtime)

    def start_youtube(self, runtime, port):
        if not runtime.youtube_oauth:
            raise ValueError('프로필의 YouTube 앱 설정을 먼저 저장하세요.')
        if self.store and (self.store.load() or {}).get('youtube'):
            runtime.youtube_oauth.redirect_uri = f'http://127.0.0.1:{port}/api/youtube/oauth/callback'
        return runtime.youtube_oauth.authorization_url()

    def disconnect_youtube(self, runtime):
        if self.store:
            EncryptedTokenStore(self.directory / 'youtube-tokens.enc', self.secret).save({})
        if runtime.youtube_oauth:
            runtime.youtube_oauth.tokens = None
        runtime.uploads.client = UnconfiguredYouTubeClient()
        return self.status(runtime)

    def status(self, runtime):
        oauth = runtime.youtube_oauth
        return {'youtube': {'configured': bool(oauth), 'connected': bool(oauth and oauth.tokens),
                            'secure_storage': bool(self.store)},
                'instagram': {'available': True, 'detail': 'social 항목을 확인하세요.'},
                'tiktok': {'available': True, 'detail': 'social 항목을 확인하세요.'},
                'facebook': {'available': True, 'detail': 'social 항목을 확인하세요.'}}
