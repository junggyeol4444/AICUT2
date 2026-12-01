from __future__ import annotations

import json
import hashlib
import math
from functools import lru_cache
import shutil
from .environment import find_tool
import subprocess
from dataclasses import dataclass, asdict
from pathlib import Path
from typing import Callable


class MediaProbeError(RuntimeError):
    pass


class DiskCapacityError(RuntimeError):
    pass


def source_file_identity(value):
    """Identify a source without retaining its media; hash sampled file boundaries."""
    path = Path(value).expanduser().resolve()
    identity = {'path':str(path), 'exists':path.is_file()}
    if not identity['exists']:
        return identity
    stat = path.stat()
    digest = hashlib.sha256()
    with path.open('rb') as source:
        digest.update(source.read(1024 * 1024))
        if stat.st_size > 1024 * 1024:
            source.seek(max(0, stat.st_size - 1024 * 1024))
            digest.update(source.read(1024 * 1024))
    identity.update(size=stat.st_size, mtime_ns=stat.st_mtime_ns, sample_sha256=digest.hexdigest())
    return identity


def probe_sound_effect(path):
    source = Path(path).expanduser().resolve()
    if not source.is_file():
        raise MediaProbeError('선택한 효과음 파일을 찾을 수 없습니다.')
    stat = source.stat()
    duration = _sound_duration(str(source), stat.st_size, stat.st_mtime_ns)
    return {'path':str(source), 'duration_sec':duration,
            'file_identity':[stat.st_size, stat.st_mtime_ns]}


@lru_cache(maxsize=128)
def _sound_duration(path, size, modified):
    tool = find_tool('ffprobe')
    if not tool:
        raise MediaProbeError('효과음 길이를 확인하려면 FFprobe가 필요합니다.')
    try:
        result = subprocess.run([tool,'-v','error','-show_format','-show_streams','-of','json',path],
            stdin=subprocess.DEVNULL,capture_output=True,text=True,encoding='utf-8',errors='replace',
            timeout=120,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    except (OSError, subprocess.TimeoutExpired) as error:
        raise MediaProbeError('효과음 파일을 읽지 못했습니다. 파일과 FFprobe 설치 상태를 확인하세요.') from error
    try:
        data = json.loads(result.stdout)
        duration = float(data['format']['duration'])
        if result.returncode or not any(s.get('codec_type')=='audio' for s in data['streams']):
            raise ValueError('오디오 트랙 없음')
        if not math.isfinite(duration) or duration <= 0:
            raise ValueError('길이 오류')
    except (KeyError, TypeError, ValueError) as error:
        raise MediaProbeError('효과음 파일의 오디오와 길이를 확인할 수 없습니다.') from error
    return duration


@dataclass(frozen=True)
class MediaInfo:
    path: str
    duration_sec: float
    size_bytes: int
    format_name: str
    width: int
    height: int
    frame_rate: float
    video_codec: str
    audio_tracks: int
    audio_codecs: tuple[str, ...]
    color_transfer: str = ''
    color_primaries: str = ''
    # PQ (HDR10) or HLG transfer: needs tone mapping for an SDR (BT.709) output.
    hdr: bool = False

    def to_dict(self) -> dict:
        value = asdict(self)
        value["audio_codecs"] = list(self.audio_codecs)
        return value


HDR_TRANSFERS = ('smpte2084', 'arib-std-b67')


def _rate(value: str | None) -> float:
    if not value or value == "0/0":
        return 0
    numerator, denominator = value.split("/", 1)
    return float(numerator) / float(denominator)


def probe_media(path: str | Path, runner: Callable = subprocess.run) -> MediaInfo:
    source = Path(path).expanduser().resolve()
    if not source.is_file():
        raise MediaProbeError(f"미디어 파일을 찾을 수 없습니다: {source}")
    ffprobe = find_tool("ffprobe")
    if not ffprobe:
        raise MediaProbeError("ffprobe가 설치되어 있지 않습니다.")
    command = [ffprobe, "-v", "error", "-show_format", "-show_streams", "-of", "json", str(source)]
    result = runner(command, capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=120, check=False)
    if result.returncode:
        raise MediaProbeError(result.stderr.strip() or "ffprobe 분석에 실패했습니다.")
    try:
        payload = json.loads(result.stdout)
        video = next(stream for stream in payload["streams"] if stream.get("codec_type") == "video")
        audio = [stream for stream in payload["streams"] if stream.get("codec_type") == "audio"]
        return MediaInfo(
            path=str(source), duration_sec=float(payload["format"].get("duration", 0)),
            size_bytes=int(payload["format"].get("size", source.stat().st_size)),
            format_name=payload["format"].get("format_name", "unknown"),
            width=int(video.get("width", 0)), height=int(video.get("height", 0)),
            frame_rate=_rate(video.get("avg_frame_rate")), video_codec=video.get("codec_name", "unknown"),
            audio_tracks=len(audio), audio_codecs=tuple(stream.get("codec_name", "unknown") for stream in audio),
            color_transfer=str(video.get('color_transfer') or ''), color_primaries=str(video.get('color_primaries') or ''),
            hdr=str(video.get('color_transfer') or '') in HDR_TRANSFERS,
        )
    except (KeyError, StopIteration, TypeError, ValueError, json.JSONDecodeError) as error:
        raise MediaProbeError(f"ffprobe 결과가 올바르지 않습니다: {error}") from error


def check_disk_capacity(path: str | Path, required_bytes: int, reserve_bytes: int = 0) -> dict:
    if required_bytes < 0 or reserve_bytes < 0:
        raise ValueError("필요 용량과 예약 용량은 음수일 수 없습니다.")
    target = Path(path).expanduser().resolve()
    existing = target
    while not existing.exists() and existing != existing.parent:
        existing = existing.parent
    usage = shutil.disk_usage(existing)
    available = usage.free - reserve_bytes
    if available < required_bytes:
        raise DiskCapacityError(
            f"디스크 여유 공간이 부족합니다: 필요 {required_bytes} bytes, 사용 가능 {max(0, available)} bytes"
        )
    return {
        "path": str(target), "required_bytes": required_bytes, "reserve_bytes": reserve_bytes,
        "free_bytes": usage.free, "available_bytes": available,
    }
