"""Run the local speaker worker over a transcript and apply its voice groups."""
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import Callable

from .worker_paths import current_worker_command


class SpeakerError(RuntimeError):
    pass


def speaker_request(transcript: list[dict]) -> list[dict]:
    """Only timing and track identify a segment for voice grouping."""
    return [{'index': index, 'track_index': int(item['track_index']),
             'start_sec': float(item['start_sec']), 'end_sec': float(item['end_sec'])}
            for index, item in enumerate(transcript)]


def assign_speakers(executable: list[str], audio_paths: list[str], transcript: list[dict],
                    output_directory: str | Path, runner: Callable = subprocess.run) -> dict:
    if not executable:
        raise SpeakerError('화자 구분 실행 명령이 필요합니다.')
    output = Path(output_directory).expanduser().resolve()
    output.mkdir(parents=True, exist_ok=True)
    request = speaker_request(transcript)
    tracks = sorted({item['track_index'] for item in request})
    if any(not 0 <= track < len(audio_paths) for track in tracks):
        raise SpeakerError('대사의 오디오 트랙이 추출된 트랙 목록에 없습니다.')
    segments_path = output / 'speaker-segments.json'
    result_path = output / 'speakers.json'
    segments_path.write_text(json.dumps({'segments': request}, ensure_ascii=False), encoding='utf-8')
    result_path.unlink(missing_ok=True)
    command = [*current_worker_command(executable), '--segments', str(segments_path), '--output', str(result_path)]
    for track in tracks:
        command.extend(['--audio', f'{track}:{audio_paths[track]}'])
    result = runner(command, capture_output=True, text=True, encoding='utf-8', errors='replace',
                    env=dict(os.environ, PYTHONUTF8='1'), check=False)
    if result.returncode:
        raise SpeakerError((result.stderr or '')[-4000:] or '화자 구분에 실패했습니다.')
    try:
        payload = json.loads(result_path.read_text(encoding='utf-8'))
    except (OSError, json.JSONDecodeError) as error:
        raise SpeakerError(f'화자 구분 결과를 읽을 수 없습니다: {error}') from error
    rows = payload.get('segments') if isinstance(payload, dict) else None
    if not isinstance(rows, list) or len(rows) != len(request):
        raise SpeakerError('화자 구분 결과의 구간 수가 대사 구간 수와 다릅니다.')
    tags = {}
    for row in rows:
        index, tag = (row.get('index'), row.get('speaker_tag')) if isinstance(row, dict) else (None, None)
        if type(index) is not int or not 0 <= index < len(request) or index in tags:
            raise SpeakerError('화자 구분 결과의 구간 번호가 올바르지 않습니다.')
        if not isinstance(tag, str) or not tag.strip():
            raise SpeakerError('화자 구분 결과에 화자 표시가 없습니다.')
        tags[index] = tag.strip()
    return {'tags': [tags[index] for index in range(len(request))],
            'speakers': payload.get('speakers', []), 'threshold': payload.get('threshold'),
            'max_speakers': payload.get('max_speakers'), 'model': payload.get('model'),
            'limitation': payload.get('limitation'), 'command': command}


def apply_speaker_tags(transcript: list[dict], tags: list[str]) -> list[dict]:
    if len(tags) != len(transcript):
        raise SpeakerError('화자 표시 수가 대사 구간 수와 다릅니다.')
    return [{**item, 'speaker_tag': tag} for item, tag in zip(transcript, tags)]


def speaker_model_identity(command: list[str]) -> dict | None:
    """Identify installed speaker-model files without downloading or changing them."""
    try:
        index = command.index('--model-directory')
        root = Path(command[index + 1]).expanduser()
    except (ValueError, IndexError, TypeError):
        return None
    try:
        model = root / 'wavlm-base-plus-sv'
        revision = None
        if not (model / 'config.json').is_file():
            cache = root / '.cache' / 'huggingface' / 'hub' / 'models--microsoft--wavlm-base-plus-sv'
            revision = (cache / 'refs' / 'main').read_text(encoding='utf-8').strip()
            if not revision or any(char not in '0123456789abcdefABCDEF' for char in revision):
                return None
            model = cache / 'snapshots' / revision
        files = sorted((path.name, path.stat().st_size) for path in model.iterdir()
                       if path.is_file() and path.suffix.lower() in ('.json', '.bin', '.safetensors'))
        if not any(name == 'config.json' for name, _ in files) or not any(
                name.endswith(('.bin', '.safetensors')) for name, _ in files):
            return None
        return {'revision': revision, 'files': files}
    except OSError:
        return None
