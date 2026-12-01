"""User-triggered, checksum-verified FFmpeg installation under user data."""
import hashlib
import os
import re
import shutil
import tempfile
import threading
import urllib.request
import zipfile
from pathlib import Path

from .environment import probe

ARCHIVE = 'https://www.gyan.dev/ffmpeg/builds/packages/ffmpeg-9.0.1-essentials_build.zip'
MAX_BYTES = 1024 * 1024 * 1024


def extract_binaries(archive, destination):
    """Write only the two expected executables, never archive-supplied paths."""
    destination = Path(destination)
    destination.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(archive) as bundle:
        for name in ('ffmpeg.exe', 'ffprobe.exe'):
            matches = [entry for entry in bundle.infolist()
                       if entry.filename.endswith('/bin/' + name) and not entry.is_dir()]
            if len(matches) != 1 or matches[0].file_size > MAX_BYTES:
                raise ValueError(f'설치 파일의 {name} 구조가 올바르지 않습니다.')
            with bundle.open(matches[0]) as source, (destination / name).open('wb') as output:
                shutil.copyfileobj(source, output)
        # Retain distributor notices alongside binaries.
        for name in ('LICENSE', 'README.txt'):
            matches = [entry for entry in bundle.infolist() if entry.filename.split('/')[-1] == name]
            if matches and matches[0].file_size < 1024 * 1024:
                (destination / name).write_bytes(bundle.read(matches[0]))


class ToolInstaller:
    def __init__(self, store):
        self.store = store
        self.lock = threading.Lock()
        self.cancelled = threading.Event()
        self.thread = None
        self.state = {'status': 'IDLE', 'downloaded_bytes': 0, 'total_bytes': None}

    def status(self):
        with self.lock:
            return dict(self.state)

    def set_state(self, **values):
        with self.lock:
            self.state.update(values)

    def start(self):
        if os.name != 'nt':
            raise ValueError('자동 FFmpeg 설치는 현재 Windows에서 지원합니다.')
        with self.lock:
            if self.thread and self.thread.is_alive():
                return False
            self.cancelled.clear()
            self.state = {'status': 'DOWNLOADING', 'downloaded_bytes': 0, 'total_bytes': None}
            self.thread = threading.Thread(target=self.run, name='ffmpeg-install', daemon=True)
            self.thread.start()
            return True

    def cancel(self):
        self.cancelled.set()

    def check_cancel(self):
        if self.cancelled.is_set():
            raise InterruptedError('설치를 취소했습니다.')

    def run(self):
        try:
            root = self.store.path.parent / 'tools'
            root.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(prefix='ffmpeg-install-', dir=root) as temporary:
                temp = Path(temporary)
                with urllib.request.urlopen(ARCHIVE + '.sha256', timeout=15) as response:
                    checksum = response.read(4096).decode('ascii').strip().split()[0].lower()
                if not re.fullmatch('[0-9a-f]{64}', checksum):
                    raise ValueError('배포처의 SHA-256 정보를 확인하지 못했습니다.')
                archive = temp / 'ffmpeg.zip'
                digest = hashlib.sha256()
                count = 0
                with urllib.request.urlopen(ARCHIVE, timeout=15) as response, archive.open('wb') as output:
                    total = int(response.headers.get('Content-Length', 0)) or None
                    if total and total > MAX_BYTES:
                        raise ValueError('설치 파일이 허용 크기를 초과했습니다.')
                    self.set_state(total_bytes=total)
                    while True:
                        self.check_cancel()
                        chunk = response.read(1024 * 1024)
                        if not chunk:
                            break
                        count += len(chunk)
                        if count > MAX_BYTES:
                            raise ValueError('설치 파일이 허용 크기를 초과했습니다.')
                        output.write(chunk)
                        digest.update(chunk)
                        self.set_state(downloaded_bytes=count)
                if digest.hexdigest() != checksum:
                    raise ValueError('FFmpeg SHA-256 검증에 실패했습니다. 설치하지 않았습니다.')
                self.check_cancel()
                self.set_state(status='VERIFYING')
                binaries = temp / 'bin'
                extract_binaries(archive, binaries)
                for name in ('ffmpeg.exe', 'ffprobe.exe'):
                    self.check_cancel()
                    if not probe([str(binaries / name), '-version'])['ok']:
                        raise ValueError(f'{name} 실행 검증에 실패했습니다.')
                self.check_cancel()
                target = root / ('ffmpeg-' + checksum)
                if not target.exists():
                    # Windows scanners can temporarily lock freshly executed files against
                    # directory renames. Copy into a new immutable version directory instead.
                    shutil.copytree(binaries, target)
                else:
                    # An interrupted prior install must never be silently trusted.
                    for name in ('ffmpeg.exe', 'ffprobe.exe'):
                        if hashlib.sha256((target / name).read_bytes()).digest() != hashlib.sha256((binaries / name).read_bytes()).digest():
                            raise ValueError('기존 FFmpeg 설치가 배포 파일과 다릅니다.')
                self.store.update({'ffmpeg_directory': str(target.resolve())})
                self.set_state(status='COMPLETE', directory=str(target.resolve()), sha256=checksum)
        except InterruptedError as error:
            self.set_state(status='CANCELLED', error=str(error))
        except Exception as error:
            self.set_state(status='FAILED', error=str(error))

    def shutdown(self):
        self.cancel()
        if self.thread:
            self.thread.join(20)
