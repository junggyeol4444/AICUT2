"""Find public YouTube videos to study, with the user's connected YouTube account.

Uses the YouTube Data API ``search.list`` (videos only) and ``videos.list`` for
public statistics. The app's YouTube connection already requests the
``youtube.readonly`` scope. Results are only suggestions: nothing is analysed or
saved until the user adds chosen links to the reference queue.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from typing import Callable
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

ORDERS = ('relevance', 'viewCount', 'date', 'rating')
DURATIONS = ('any', 'short', 'medium', 'long')
CHANNEL_ID = re.compile(r'UC[0-9A-Za-z_-]{22}')


class ReferenceSearchError(ValueError):
    pass


def iso_duration_seconds(value):
    """'PT1H2M3S' → 3723; ``None`` when the API gives no duration."""
    match = re.fullmatch(r'P(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+(?:\.\d+)?)S)?)?', str(value or ''))
    if not match or not any(match.groups()):
        return None
    days, hours, minutes, seconds = (float(part or 0) for part in match.groups())
    return days * 86400 + hours * 3600 + minutes * 60 + seconds


def validate_search(request):
    if not isinstance(request, dict):
        raise ReferenceSearchError('검색 조건이 올바르지 않습니다.')
    query = str(request.get('query') or '').strip()
    channel = str(request.get('channel_id') or '').strip()
    if not query and not channel:
        raise ReferenceSearchError('검색어나 채널 ID 중 하나는 입력하세요.')
    if len(query) > 200:
        raise ReferenceSearchError('검색어는 200자 이하로 입력하세요.')
    if channel and not CHANNEL_ID.fullmatch(channel):
        raise ReferenceSearchError('채널 ID는 UC로 시작하는 24자 ID로 입력하세요.')
    order = request.get('order', 'relevance')
    duration = request.get('video_duration', 'any')
    count = request.get('max_results', 10)
    days = request.get('published_within_days')
    if order not in ORDERS:
        raise ReferenceSearchError('정렬 기준을 다시 선택하세요.')
    if duration not in DURATIONS:
        raise ReferenceSearchError('영상 길이 조건을 다시 선택하세요.')
    if type(count) is not int or not 1 <= count <= 25:
        raise ReferenceSearchError('가져올 영상 수는 1~25개로 입력하세요.')
    if days is not None and (type(days) is not int or not 1 <= days <= 3650):
        raise ReferenceSearchError('기간은 1~3650일로 입력하거나 비워 두세요.')
    return {'query': query, 'channel_id': channel, 'order': order, 'video_duration': duration,
            'max_results': count, 'published_within_days': days}


class YouTubeReferenceSearch:
    search_endpoint = 'https://www.googleapis.com/youtube/v3/search'
    videos_endpoint = 'https://www.googleapis.com/youtube/v3/videos'

    def __init__(self, access_token: Callable[[], str], *, opener: Callable = urlopen,
                 now: Callable[[], datetime] = lambda: datetime.now(timezone.utc)):
        self.access_token, self.opener, self.now = access_token, opener, now

    def _get(self, endpoint, params):
        request = Request(f'{endpoint}?{urlencode(params)}', headers={
            'Authorization': f'Bearer {self.access_token()}', 'Accept': 'application/json'})
        try:
            return json.loads(self.opener(request, timeout=30).read().decode('utf-8'))
        except HTTPError as error:
            detail = error.read().decode('utf-8', 'replace')[:500]
            if error.code == 403 and 'quota' in detail.lower():
                raise ReferenceSearchError('YouTube API 하루 사용량을 넘었습니다. 내일 다시 시도하세요.') from error
            raise ReferenceSearchError(f'YouTube 검색 요청이 실패했습니다 ({error.code}).') from error
        except (URLError, TimeoutError, json.JSONDecodeError) as error:
            raise ReferenceSearchError(f'YouTube에 연결하지 못했습니다: {error}') from error

    def search(self, request):
        checked = validate_search(request)
        params = {'part': 'snippet', 'type': 'video', 'maxResults': checked['max_results'],
                  'order': checked['order'], 'videoDuration': checked['video_duration'],
                  'regionCode': 'KR', 'relevanceLanguage': 'ko', 'safeSearch': 'moderate'}
        if checked['query']:
            params['q'] = checked['query']
        if checked['channel_id']:
            params['channelId'] = checked['channel_id']
        if checked['published_within_days']:
            after = self.now() - timedelta(days=checked['published_within_days'])
            params['publishedAfter'] = after.strftime('%Y-%m-%dT%H:%M:%SZ')
        found = self._get(self.search_endpoint, params)
        ids = [item.get('id', {}).get('videoId') for item in found.get('items', [])
               if isinstance(item, dict) and isinstance(item.get('id'), dict)]
        ids = [value for value in ids if isinstance(value, str) and re.fullmatch(r'[0-9A-Za-z_-]{11}', value)]
        if not ids:
            return {'videos': [], 'request': checked}
        details = self._get(self.videos_endpoint, {'part': 'snippet,statistics,contentDetails', 'id': ','.join(ids),
                                                   'maxResults': len(ids)})
        by_id = {item.get('id'): item for item in details.get('items', []) if isinstance(item, dict)}
        videos = []
        for video_id in ids:
            item = by_id.get(video_id)
            if not item:
                continue  # removed or private since the search
            snippet, statistics = item.get('snippet') or {}, item.get('statistics') or {}

            def count(key):
                value = statistics.get(key)
                return int(value) if isinstance(value, str) and value.isdecimal() else None

            thumbnails = snippet.get('thumbnails') or {}
            thumbnail = next((thumbnails[key].get('url') for key in ('high', 'medium', 'default')
                              if isinstance(thumbnails.get(key), dict)), None)
            videos.append({
                'video_id': video_id, 'url': f'https://www.youtube.com/watch?v={video_id}',
                'title': str(snippet.get('title') or ''), 'channel_id': str(snippet.get('channelId') or ''),
                'channel_title': str(snippet.get('channelTitle') or ''),
                'published_at': str(snippet.get('publishedAt') or ''),
                'duration_sec': iso_duration_seconds((item.get('contentDetails') or {}).get('duration')),
                # Hidden counts are absent rather than zero.
                'view_count': count('viewCount'), 'like_count': count('likeCount'),
                'comment_count': count('commentCount'), 'thumbnail_url': thumbnail,
                'description': str(snippet.get('description') or '')[:300]})
        return {'videos': videos, 'request': checked}
