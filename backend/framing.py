"""Run the local framing worker for one episode and attach its focus points to cuts."""
from __future__ import annotations

import json
import math
import os
import subprocess
from pathlib import Path
from typing import Callable

from .visual_effects import VisualEffectError, validate_focus, validate_region
from .worker_paths import current_worker_command


class FramingError(RuntimeError):
    pass


def active_cut_indexes(timeline: list[dict]) -> list[int]:
    """The same retained cuts the renderer draws."""
    return [index for index, cut in enumerate(timeline) if cut.get('pacing_mode') != 'CUT']


def framing_request(timeline: list[dict]) -> list[dict]:
    return [{'index': index, 'start_sec': float(timeline[index]['source_start_sec']),
             'end_sec': float(timeline[index]['source_end_sec'])} for index in active_cut_indexes(timeline)]


def _run_worker(executable: list[str], video: str, request: list[dict], output_directory: str | Path, name: str,
                runner: Callable, **options) -> tuple[dict, dict, dict]:
    """Run the framing worker on ``request`` cuts.

    Returns (validated focus by cut index, worker rows by cut index, raw payload)."""
    if not executable:
        raise FramingError('인물 위치 실행 명령이 필요합니다.')
    output = Path(output_directory).expanduser().resolve()
    output.mkdir(parents=True, exist_ok=True)
    cuts_path, result_path = output / f'{name}-cuts.json', output / f'{name}.json'
    cuts_path.write_text(json.dumps({'cuts': request}, ensure_ascii=False), encoding='utf-8')
    result_path.unlink(missing_ok=True)
    command = [*current_worker_command(executable), '--video', str(video), '--cuts', str(cuts_path),
               '--output', str(result_path)]
    result = runner(command, capture_output=True, text=True, encoding='utf-8', errors='replace',
                    env=dict(os.environ, PYTHONUTF8='1'), check=False, **options)
    if result.returncode:
        raise FramingError((result.stderr or '')[-4000:] or '인물 위치 찾기에 실패했습니다.')
    try:
        payload = json.loads(result_path.read_text(encoding='utf-8'))
    except (OSError, json.JSONDecodeError) as error:
        raise FramingError(f'인물 위치 결과를 읽을 수 없습니다: {error}') from error
    rows = payload.get('cuts') if isinstance(payload, dict) else None
    expected = {item['index'] for item in request}
    if not isinstance(rows, list) or {row.get('index') for row in rows if isinstance(row, dict)} != expected \
            or len(rows) != len(expected):
        raise FramingError('인물 위치 결과의 컷이 요청한 컷과 다릅니다.')
    focus = {}
    for row in rows:
        if row.get('focus') is None:
            continue
        try:
            focus[row['index']] = validate_focus(row['focus'])
        except VisualEffectError as error:
            raise FramingError(f'인물 위치 결과가 올바르지 않습니다: {error}') from error
    return focus, {row['index']: row for row in rows}, payload


def measure_framing(executable: list[str], video: str, timeline: list[dict], output_directory: str | Path,
                    runner: Callable = subprocess.run) -> dict:
    request = framing_request(timeline)
    focus, _, payload = _run_worker(executable, video, request, output_directory, 'framing', runner)
    return {'focus': {str(index): value for index, value in focus.items()},
            'measured_cuts': len(request), 'cuts_with_person': len(focus),
            'model': payload.get('model'), 'limitation': payload.get('limitation')}


# Thumbnail frames are single pictures; the window only satisfies the cut format (the worker reads ``times``).
FRAME_WINDOW_SEC = 0.5
FRAME_PEOPLE_TIMEOUT_SEC = 600


def without_download(executable: list[str]) -> list[str]:
    return [arg for arg in executable if arg != '--allow-download']


def _frame_people(row: dict) -> list[dict]:
    frames = row.get('people_per_frame')
    if not isinstance(frames, list) or len(frames) != 1 or not isinstance(frames[0], list):
        raise FramingError('인물 위치 결과에 화면별 사람 목록이 없습니다.')
    people = []
    for item in frames[0]:
        score = item.get('score') if isinstance(item, dict) else None
        if type(score) not in (int, float) or not math.isfinite(score) or not 0 <= score <= 1:
            raise FramingError('인물 위치 결과의 점수가 올바르지 않습니다.')
        try:
            people.append({'score': float(score), 'box': validate_region(item.get('box'), '인물 영역')})
        except VisualEffectError as error:
            raise FramingError(f'인물 위치 결과가 올바르지 않습니다: {error}') from error
    return people


def measure_frame_people(executable: list[str], video: str, times: list[float], output_directory: str | Path,
                         runner: Callable = subprocess.run) -> dict:
    """Everyone the user's framing detector finds at each given time of a video.

    The detector command is the one the user turned on for the project, but this step never downloads a
    model: a model that is not in the model folder yet is reported as an error. Returns
    ``{'people': {time: [{'score', 'box'}, ...]}, 'model', 'limitation'}`` with boxes as 0-1 of the whole
    picture (confident people and the steady subject, as the worker keeps them)."""
    distinct = list(dict.fromkeys(float(time) for time in times))
    if not distinct or any(not math.isfinite(time) or time < 0 for time in distinct):
        raise FramingError('인물 위치를 볼 화면 시각이 올바르지 않습니다.')
    request = [{'index': index, 'start_sec': max(0.0, time - FRAME_WINDOW_SEC), 'end_sec': time + FRAME_WINDOW_SEC,
                'times': [time]} for index, time in enumerate(distinct)]
    _, rows, payload = _run_worker(without_download(executable), video, request, output_directory, 'frame-people',
                                   runner, timeout=FRAME_PEOPLE_TIMEOUT_SEC)
    return {'people': {time: _frame_people(rows[index]) for index, time in enumerate(distinct)},
            'model': payload.get('model'), 'limitation': payload.get('limitation')}


def apply_focus(timeline: list[dict], measured: dict) -> list[dict]:
    """Copy the timeline with each measured focus point in its cut's visual effect."""
    result = []
    for index, cut in enumerate(timeline):
        point = (measured.get('focus') or {}).get(str(index))
        if point is None:
            result.append(cut)
            continue
        raw = cut.get('visual_effect')
        effect = {'type': raw} if isinstance(raw, str) else dict(raw or {'type': 'none'})
        # A focus chosen by the user or the planner is kept.
        effect.setdefault('focus', point)
        result.append({**cut, 'visual_effect': effect})
    return result


def framing_model_identity(command: list[str]) -> dict | None:
    try:
        root = Path(command[command.index('--model-directory') + 1]).expanduser()
    except (ValueError, IndexError, TypeError):
        return None
    try:
        model = root / 'rtdetr_r18vd_coco_o365'
        revision = None
        if not (model / 'config.json').is_file():
            cache = root / '.cache' / 'huggingface' / 'hub' / 'models--PekingU--rtdetr_r18vd_coco_o365'
            revision = (cache / 'refs' / 'main').read_text(encoding='utf-8').strip()
            if not revision or any(char not in '0123456789abcdefABCDEF' for char in revision):
                return None
            model = cache / 'snapshots' / revision
        files = sorted((path.name, path.stat().st_size) for path in model.iterdir()
                       if path.is_file() and path.suffix.lower() in ('.json', '.safetensors'))
        if not any(name.endswith('.safetensors') for name, _ in files):
            return None
        return {'revision': revision, 'files': files}
    except OSError:
        return None
