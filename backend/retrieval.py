from __future__ import annotations

import json
import math
import os
import subprocess
import uuid
import copy
import hashlib
from pathlib import Path
from typing import Callable


class RetrievalError(RuntimeError):
    pass


def scene_retrieval_input(analysis_input: dict, executable: list[str]) -> tuple[dict, str]:
    """Use current source evidence, not previous search output, for retrieval."""
    request=copy.deepcopy(analysis_input)
    # A prior search is an output of this stage; feeding it back makes a
    # completed search invalidate itself on every resume.
    request['retrieved_scenes']=[]
    # Remove non-evidence bookkeeping from the request itself as well as the
    # cache signature; the model cannot depend on a value ignored by caching.
    for window in request.get('scan_windows',[]):
        if isinstance(window,dict):window.pop('status',None)
    for episode in request.get('episodes',[]):
        if isinstance(episode,dict):
            for key in ('render_status','output_mp4_path','thumbnail_path',
                        'created_at','updated_at'):
                episode.pop(key,None)
    for version in request.get('planning_versions',[]):
        if isinstance(version,dict):version.pop('created_at',None)
    signature=hashlib.sha256(json.dumps(['scene-retrieval-current-evidence-v1',executable,request],
        sort_keys=True,ensure_ascii=False,allow_nan=False).encode('utf-8')).hexdigest()
    return request,signature


def run_scene_retrieval(
    executable: list[str], analysis_input: dict, output_directory: str | Path,
    duration_sec: float, runner: Callable = subprocess.run,
) -> dict:
    """Run hybrid semantic scene retrieval and validate every returned source range."""
    if not executable or not all(isinstance(value, str) and value for value in executable):
        raise RetrievalError("장면 검색 실행 명령은 비어 있지 않은 인자 배열이어야 합니다.")
    if type(duration_sec) not in (int,float) or not math.isfinite(duration_sec) or duration_sec <= 0:
        raise RetrievalError("원본 방송 길이가 올바르지 않습니다.")
    output = Path(output_directory).expanduser().resolve()
    output.mkdir(parents=True, exist_ok=True)
    input_path, result_path = output / "retrieval-input.json", output / "retrieval-output.json"
    run_id = uuid.uuid4().hex
    pending_input = output / f'.retrieval-input-{run_id}.pending.json'
    pending = output / f'.retrieval-output-{run_id}.pending.json'
    command = [*executable, "--input", str(pending_input), "--output", str(pending)]
    try:
        # Another process may search the same project concurrently. Never let it
        # replace the request before this worker has read its own evidence.
        pending_input.write_text(json.dumps(analysis_input, ensure_ascii=False, indent=2), encoding="utf-8")
        result = runner(command, capture_output=True, text=True, check=False)
        if result.returncode:
            raise RetrievalError((result.stderr or '')[-4000:] or "장면 검색 실행에 실패했습니다.")
        if not pending.is_file():
            raise RetrievalError(f"장면 검색 결과 파일이 생성되지 않았습니다: {result_path}")
        try:
            payload = json.loads(pending.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as error:
            raise RetrievalError(f"장면 검색 결과 JSON을 읽을 수 없습니다: {error}") from error
        raw = payload.get("scenes") if isinstance(payload, dict) else None
        if not isinstance(raw, list):
            raise RetrievalError("장면 검색 결과 scenes는 배열이어야 합니다.")
        candidate_ids = {str(item["candidate_id"]) for item in analysis_input.get("candidates", [])}
        scenes = [_normalize(item, duration_sec, candidate_ids) for item in raw]
        scenes.sort(key=lambda item: (item["candidate_id"], -item["score"], item["start_sec"]))
        os.replace(pending,result_path)
        os.replace(pending_input,input_path)
    finally:
        pending.unlink(missing_ok=True)
        pending_input.unlink(missing_ok=True)
    return {"scenes": scenes, "command": command, "input_path": str(input_path), "output_path": str(result_path)}


def _normalize(item: dict, duration: float, candidate_ids: set[str]) -> dict:
    if not isinstance(item, dict):
        raise RetrievalError("검색 장면은 객체여야 합니다.")
    candidate_id = str(item.get("candidate_id", ""))
    if candidate_id not in candidate_ids:
        raise RetrievalError("검색 장면이 존재하지 않는 콘텐츠 후보를 참조합니다.")
    try:
        start, end, score = float(item["start_sec"]), float(item["end_sec"]), float(item["score"])
    except (KeyError,TypeError,ValueError,OverflowError) as error:
        raise RetrievalError("검색 장면의 원본 시각 또는 점수가 올바르지 않습니다.") from error
    if not all(math.isfinite(value) for value in (start,end,score)) or start < 0 or end <= start or end > duration:
        raise RetrievalError("검색 장면이 원본 방송 시간 범위를 벗어났습니다.")
    if not 0 <= score <= 1:
        raise RetrievalError("장면 검색 점수는 0과 1 사이여야 합니다.")
    reasons = item.get("reasons", [])
    if not isinstance(reasons, list) or not reasons or not all(str(reason).strip() for reason in reasons):
        raise RetrievalError("장면 검색에는 비어 있지 않은 선택 이유가 필요합니다.")
    return {"candidate_id": candidate_id, "query": str(item.get("query", "")).strip(),
            "start_sec": start, "end_sec": end, "score": score,
            "scene_role": str(item.get("scene_role", "supporting")), "reasons": [str(value) for value in reasons]}
