"""Validated local/YouTube inputs for temporary editing comparisons."""
import re
import shutil
import threading
from pathlib import Path
from urllib.parse import urlparse, parse_qs

from .project_run_locks import ProjectRunLocks


def prepare_youtube(settings, tools_directory, runner, *, cancel_event=None):
    python = settings.get('python_executable') or shutil.which('python') or shutil.which('python3')
    if not python:
        raise ValueError('실행 환경에서 Python을 설정하세요.')
    destination = Path(tools_directory).resolve()
    ready = destination / '.aicut-ready'
    if not ready.is_file():
        destination.parent.mkdir(parents=True, exist_ok=True)
        locks = ProjectRunLocks(destination, group='install')
        stopped = cancel_event if cancel_event is not None else threading.Event()
        while not ready.is_file():
            if stopped.is_set():
                raise ValueError('유튜브 가져오기 도구 준비를 중지했습니다.')
            lease = locks.try_acquire('yt-dlp')
            if lease is None:
                stopped.wait(.25)
                continue
            try:
                if not ready.is_file():
                    result = runner([python, '-m', 'pip', 'install', '--disable-pip-version-check',
                                     '--upgrade', '--target', str(destination), 'yt-dlp[default]'],
                                    capture_output=True, text=True)
                    if result.returncode:
                        raise ValueError('유튜브 가져오기 도구 설치에 실패했습니다. 실행 환경의 Python과 네트워크 연결을 확인하세요.')
                    ready.write_text('yt-dlp[default]', encoding='utf-8')
            finally:
                lease.close()
    return [python, '-c', 'import sys,runpy;sys.path.insert(0,sys.argv.pop(1));runpy.run_module("yt_dlp",run_name="__main__")', str(destination)]


def learning_input(value):
    if not isinstance(value, str) or not value.strip():
        raise ValueError('원본과 완성본을 각각 선택하거나 유튜브 링크를 입력하세요.')
    value = value.strip()
    if '://' in value:
        url = urlparse(value)
        if url.scheme != 'https' or url.username or url.password or url.port not in (None, 443):
            raise ValueError('https 유튜브 영상 링크를 입력하세요.')
        host = (url.hostname or '').lower()
        video_id = None
        if host == 'youtu.be':
            video_id = url.path.strip('/')
        elif host in ('youtube.com', 'www.youtube.com', 'm.youtube.com'):
            if url.path == '/watch':
                video_id = parse_qs(url.query).get('v', [''])[0]
            elif re.fullmatch(r'/(shorts|live|embed)/[^/]+/?', url.path):
                video_id = url.path.split('/')[2]
        if not video_id or not re.fullmatch(r'[A-Za-z0-9_-]{11}', video_id):
            raise ValueError('재생목록이나 채널 주소 대신 개별 유튜브 영상 링크를 입력하세요.')
        return f'https://www.youtube.com/watch?v={video_id}'
    path = Path(value).resolve()
    if not path.is_file():
        raise ValueError('선택한 로컬 영상 파일을 찾을 수 없습니다.')
    return str(path)


def fetch_learning_media(value, folder, settings, runner, downloader=None):
    if not value.startswith('https://'):
        return value
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    if downloader:
        command = list(downloader)
    else:
        python = settings.get('python_executable') or shutil.which('python') or shutil.which('python3')
        if not python:
            raise ValueError('실행 환경에서 Python을 설정하세요.')
        command = [python, '-m', 'yt_dlp']
    command += ['--ignore-config', '--no-playlist',
               '--no-progress', '--no-warnings', '--socket-timeout', '30',
               '--retries', '3', '--no-cache-dir', '--match-filter', '!is_live',
               '-f', 'bestvideo+bestaudio/best', '--merge-output-format', 'mkv',
               '-o', str(folder / 'media.%(ext)s'), '--print', 'after_move:filepath']
    if settings.get('ffmpeg_directory'):
        command += ['--ffmpeg-location', settings['ffmpeg_directory']]
    if shutil.which('node'):
        command += ['--js-runtimes', 'node:' + shutil.which('node')]
    command += ['--', value]
    result = runner(command, capture_output=True, text=True)
    if result.returncode:
        message = (result.stderr or '').strip()
        if 'No module named yt_dlp' in message:
            raise ValueError('유튜브 가져오기 도구가 없습니다. 실행 환경의 Python에 yt-dlp를 설치하세요.')
        raise ValueError('유튜브 가져오기 실패: ' + (message[-2000:] or '작업이 취소되었거나 영상을 받을 수 없습니다.'))
    paths = (result.stdout or '').strip().splitlines()
    path = Path(paths[-1]).resolve() if paths else None
    if not path or not path.is_relative_to(folder.resolve()) or not path.is_file():
        raise ValueError('유튜브에서 가져온 영상 파일을 확인하지 못했습니다.')
    return str(path)


def cleanup_downloads(root):
    # Delete only this application's dedicated download subdirectory.
    root = Path(root).resolve()
    target = (root / 'downloads').resolve()
    if target.parent != root:
        raise ValueError('임시 미디어 경로가 올바르지 않습니다.')
    if target.exists():
        shutil.rmtree(target)
