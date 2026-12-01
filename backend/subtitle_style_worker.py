"""Run the local caption comparison as a cancellable project child process."""
from __future__ import annotations

import json
import re
import sys
import tempfile
from pathlib import Path

from .learned_subtitle_style import subtitle_style_plan
from .subtitle_style_model import select_subtitle_observations


def worker_main(request_path, result_path):
    request = json.loads(Path(request_path).read_text(encoding='utf-8'))
    plan = select_subtitle_observations(**request)
    result = {key: plan[key] for key in ('choices', 'decision_status', 'fallback_phrase_count',
                                         'selection_error', 'comparison_note') if key in plan}
    Path(result_path).write_text(json.dumps(result, ensure_ascii=False, allow_nan=False), encoding='utf-8')


def _worker_command(producer_command):
    if getattr(sys, 'frozen', False):
        return [sys.executable, '--subtitle-style-worker']
    # Editor hosts can embed Python while sys.executable points to the editor.
    candidates = [sys.executable]
    if isinstance(producer_command, (list, tuple)) and producer_command:
        candidates.append(producer_command[0])
    for candidate in candidates:
        if candidate and re.fullmatch(r'pythonw?(?:\d+(?:\.\d+)*)?(?:\.exe)?', Path(candidate).name, re.I):
            return [str(candidate), '-E', '-m', 'backend.subtitle_style_worker']
    raise ValueError('자막 비교에 사용할 Python 실행 파일을 찾을 수 없습니다.')


def select_subtitle_observations_supervised(runner, command, workspace, model, catalog, phrases,
                                            default_style, width, height, *, check_cancel):
    check_cancel()
    if not model or not catalog or not phrases:
        return select_subtitle_observations(model, catalog, phrases, default_style, width, height,
                                            check_cancel=check_cancel)
    phrase_ids = [row['phrase_id'] for row in phrases]
    request = dict(model=model, catalog=catalog, phrases=phrases, default_style=default_style,
                   width=width, height=height)
    workspace = Path(workspace).resolve()
    workspace.mkdir(parents=True, exist_ok=True)
    try:
        with tempfile.TemporaryDirectory(dir=workspace, prefix='.caption-') as folder:
            source, target = Path(folder)/'request.json', Path(folder)/'result.json'
            source.write_text(json.dumps(request, ensure_ascii=False, allow_nan=False), encoding='utf-8')
            child = runner([*_worker_command(command), str(source), str(target)],
                           cwd=str(Path(__file__).resolve().parent.parent), text=True, capture_output=True)
            check_cancel()
            if child.returncode:
                reason = (child.stderr or '').strip().splitlines()
                raise ValueError(reason[-1] if reason else '자막 비교 작업이 중단되었습니다.')
            result = json.loads(target.read_text(encoding='utf-8'))
            plan = subtitle_style_plan(catalog, phrase_ids, result['choices'], default_style, width, height)
            count = result['fallback_phrase_count']
            unmatched = sum(choice['observation_id'] is None for choice in plan['choices'])
            if type(count) is not int or not 0 <= count <= unmatched:
                raise ValueError('자막 비교를 마치지 못한 구절 수를 확인할 수 없습니다.')
            status = ('fallback' if count == len(phrases) else 'partial_fallback') if count else 'model_review_required'
            if result['decision_status'] != status:
                raise ValueError('구절별 자막 비교 결과와 상태가 일치하지 않습니다.')
            plan.update(decision_status=status, fallback_phrase_count=count)
            for key in ('selection_error', 'comparison_note'):
                if isinstance(result.get(key), str):
                    plan[key] = result[key]
            return plan
    except (OSError, ValueError, KeyError, TypeError) as error:
        check_cancel()
        detail = '학습 자막을 비교하지 못해 기본 모양을 사용합니다. ' + str(error)
        choices = [dict(phrase_id=identity, observation_id=None, reason=detail) for identity in phrase_ids]
        plan = subtitle_style_plan(catalog, phrase_ids, choices, default_style, width, height)
        return {**plan, 'decision_status':'fallback', 'fallback_phrase_count':len(phrases), 'selection_error':detail}


if __name__ == '__main__':
    worker_main(*sys.argv[1:])
