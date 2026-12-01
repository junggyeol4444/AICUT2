from __future__ import annotations

import json
import copy
import hashlib
import os
import subprocess
import uuid
from pathlib import Path
from typing import Callable

from .producer import validate_analysis_manifest


class PlanningError(RuntimeError):
    pass


def dynamic_planning_input(analysis_input: dict, executable: list[str]) -> tuple[dict, str]:
    """Plan from current evidence, excluding this stage's earlier outputs."""
    request=copy.deepcopy(analysis_input)
    # Episodes and planning versions are outputs of this stage. Sending them
    # back invalidates its own checkpoint after a successful application.
    request['episodes']=[]
    request['planning_versions']=[]
    for window in request.get('scan_windows',[]):
        if isinstance(window,dict):window.pop('status',None)
    signature=hashlib.sha256(json.dumps(['dynamic-planning-evidence-v1',executable,request],
        sort_keys=True,ensure_ascii=False,allow_nan=False).encode('utf-8')).hexdigest()
    return request,signature


def dynamic_planning_existing_guard(analysis_input: dict) -> str:
    """Detect concurrent edits separately from the reusable evidence signature."""
    return hashlib.sha256(json.dumps([analysis_input.get('episodes',[]),
        analysis_input.get('planning_versions',[])],sort_keys=True,ensure_ascii=False,
        allow_nan=False).encode('utf-8')).hexdigest()


def run_dynamic_planner(
    executable: list[str], analysis_input: dict, output_directory: str | Path,
    duration_sec: float, runner: Callable = subprocess.run,
) -> dict:
    """Generate non-linear edit episodes from validated candidates and retrieved scenes."""
    if not executable or not all(isinstance(value, str) and value for value in executable):
        raise PlanningError("동적 기획 AI 실행 명령은 비어 있지 않은 인자 배열이어야 합니다.")
    if not analysis_input.get("candidates"):
        raise PlanningError("동적 기획에는 하나 이상의 콘텐츠 후보가 필요합니다.")
    output = Path(output_directory).expanduser().resolve()
    output.mkdir(parents=True, exist_ok=True)
    input_path, result_path = output / "planning-input.json", output / "planning-output.json"
    run_id=uuid.uuid4().hex
    pending_input=output / f'.planning-input-{run_id}.pending.json'
    pending_result=output / f'.planning-output-{run_id}.pending.json'
    command = [*executable, "--input", str(pending_input), "--output", str(pending_result)]
    try:
        # Each worker must see its own inputs and produce a new result even if
        # another planner is using the same project workspace concurrently.
        pending_input.write_text(json.dumps(analysis_input, ensure_ascii=False, indent=2), encoding="utf-8")
        result = runner(command, capture_output=True, text=True, check=False)
        if result.returncode:
            raise PlanningError((result.stderr or '')[-4000:] or "동적 콘텐츠 기획 AI 실행에 실패했습니다.")
        if not pending_result.is_file():
            raise PlanningError(f"동적 기획 결과 파일이 생성되지 않았습니다: {result_path}")
        try:
            payload = json.loads(pending_result.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as error:
            raise PlanningError(f"동적 기획 결과 JSON을 읽을 수 없습니다: {error}") from error
        episodes = payload.get("episodes") if isinstance(payload, dict) else None
        if not isinstance(episodes, list):
            raise PlanningError("동적 기획 결과 episodes는 배열이어야 합니다.")
        def retain_unapplied(reason):
            saved=output / f'planning-output-unapplied-{run_id}.json'
            os.replace(pending_result,saved)
            raise PlanningError(f'{reason} 적용하지 않은 결과: {saved}')
        for collection,key in (('events','event_id'),('candidates','candidate_id')):
            if collection not in payload:
                continue
            supplied=payload[collection]
            expected=analysis_input.get(collection,[])
            if not isinstance(supplied,list) or any(not isinstance(item,dict) or key not in item for item in supplied):
                retain_unapplied('동적 기획이 반환한 사건·후보 형식이 올바르지 않아 새 영상을 저장하지 않았습니다.')
            supplied_by_id={str(item[key]):item for item in supplied}
            expected_by_id={str(item[key]):item for item in expected}
            if len(supplied_by_id)!=len(supplied) or supplied_by_id!=expected_by_id:
                retain_unapplied('동적 기획이 기존 사건·후보와 다른 내용을 반환해 합치지 않았습니다.')
        manifest = {"events": analysis_input.get("events", []),
                    "candidates": analysis_input.get("candidates", []), "episodes": episodes}
        try:
            manifest = validate_analysis_manifest(manifest, duration_sec)
        except ValueError as error:
            raise PlanningError(str(error)) from error
        os.replace(pending_result,result_path)
        os.replace(pending_input,input_path)
    finally:
        pending_input.unlink(missing_ok=True)
        pending_result.unlink(missing_ok=True)
    return {"manifest": manifest, "episodes": episodes, "command": command,
            "input_path": str(input_path), "output_path": str(result_path)}
