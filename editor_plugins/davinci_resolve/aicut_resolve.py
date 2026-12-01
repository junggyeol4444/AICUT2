"""Install in DaVinci Resolve's Scripts/Edit folder and invoke from Workspace > Scripts."""

import os
import sys
from pathlib import Path

ROOT = Path(os.environ.get("AICUT_ROOT", Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(ROOT))

from backend.editor_jobs import launch_editor_job


def run(resolve):
    root = ROOT
    project = resolve.GetProjectManager().GetCurrentProject()
    if not project:
        raise RuntimeError("먼저 Resolve 프로젝트를 여세요.")
    clips = project.GetMediaPool().GetSelectedClips() or []
    if len(clips) != 1:
        raise RuntimeError("Media Pool에서 분석할 원본 영상 하나를 선택하세요.")
    clip = clips[0]
    media_path = clip.GetClipProperty().get("File Path")
    if not media_path:
        raise RuntimeError("파일 경로가 있는 원본 영상을 선택하세요.")
    fps = project.GetSetting("timelineFrameRate")
    bundled = Path(os.environ.get("PROGRAMFILES", "C:/Program Files")) / "Blackmagic Design/DaVinci Resolve/ResolvePython/ResolvePython.exe"
    python = os.environ.get("AICUT_PYTHON") or (str(bundled) if bundled.is_file() else sys.executable)
    workspace = Path(os.environ.get("AICUT_EDITOR_WORKSPACE", Path.home() / ".aicut-editor"))
    return launch_editor_job(
        root, media_path, workspace, fps=fps, python_executable=python,
        options_json=os.environ.get("AICUT_EDITOR_OPTIONS"), manifest_path=os.environ.get("AICUT_EDITOR_MANIFEST"),
    )


if "resolve" in globals():
    try:
        RESULT = run(resolve)
        print("AICUT2 분석 작업:", RESULT)
    except Exception as exc:
        print("AICUT2 분석 시작 실패:", exc)
