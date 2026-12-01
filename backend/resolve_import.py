"""Import AICUT's CSV edit decisions into a new Resolve timeline.

Runs inside Resolve; importing this module does not require Resolve installed.
"""
from __future__ import annotations

import csv
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path
from uuid import uuid4


def frame_ranges(rows, fps, frame_count):
    """Convert exclusive second endpoints to Resolve's inclusive frame endpoints."""
    rate = Decimal(str(fps))
    if not rate.is_finite() or rate <= 0:
        raise ValueError("원본 FPS를 확인할 수 없습니다.")
    ranges = []
    for row in rows:
        if row.get("pacing_mode") == "CUT":
            continue
        if row.get("pacing_mode", "KEEP") not in {"KEEP", "TRIM", ""}:
            raise ValueError("속도 변경 컷은 아직 Resolve 직접 가져오기에서 지원하지 않습니다.")
        try:
            start, end = (Decimal(str(row[key])) for key in ("source_in_sec", "source_out_sec"))
            if not start.is_finite() or not end.is_finite() or start < 0 or end <= start:
                raise ValueError("잘못된 컷 시간 범위입니다.")
            first, stop = (int((value * rate).to_integral_value(rounding=ROUND_HALF_UP)) for value in (start, end))
        except (InvalidOperation, KeyError) as exc:
            raise ValueError("컷 시간 형식이 잘못되었습니다.") from exc
        if first >= stop or stop > frame_count:
            raise ValueError("컷이 한 프레임보다 짧거나 원본 범위를 벗어났습니다.")
        ranges.append((first, stop - 1))
    return ranges


def _rate(row):
    try:
        value = Decimal(str(row.get("playback_rate") or "1"))
    except InvalidOperation as exc:
        raise ValueError("재생 속도 값이 올바르지 않습니다.") from exc
    if not value.is_finite() or value <= 0:
        raise ValueError("재생 속도 값이 올바르지 않습니다.")
    return value


def _import_retimed(project, pool, csv_path, rows):
    """Resolve's API cannot set clip speed; import the FCPXML written beside the CSV."""
    fcpxml = csv_path.with_name("aicut-timeline.fcpxml")
    if not fcpxml.is_file():
        raise ValueError("속도 변경 컷이 있어 같은 폴더의 aicut-timeline.fcpxml이 필요합니다.")
    rate = Decimal(str(project.GetSetting("timelineFrameRate")))
    expected = []
    for row in rows:
        seconds = Decimal(str(row.get("output_duration_sec") or 0))
        if not seconds.is_finite() or seconds <= 0:
            raise ValueError("속도 변경 컷의 출력 길이가 없습니다. 최신 프로그램으로 다시 내보내세요.")
        expected.append(int((seconds * rate).to_integral_value(rounding=ROUND_HALF_UP)))
    name = "AICUT " + csv_path.parent.name + " " + uuid4().hex[:8]
    timeline = pool.ImportTimelineFromFile(str(fcpxml), {"timelineName": name})
    if not timeline:
        raise RuntimeError("속도 변경 타임라인 가져오기에 실패했습니다.")
    if not project.SetCurrentTimeline(timeline):
        raise RuntimeError("타임라인은 생성됐으나 화면 전환에 실패했습니다: " + name)
    clips = timeline.GetItemListInTrack("video", 1) or []
    # Allow one frame per clip for the CSV's rounded seconds; speed not applied would differ far more.
    if len(clips) != len(expected) or any(abs(c.GetDuration() - e) > 1 for c, e in zip(clips, expected)):
        raise RuntimeError("가져온 타임라인의 컷 길이가 재생 속도와 맞지 않습니다: " + name)
    return {"status": "IMPORTED", "timeline": name, "clip_count": len(clips),
            "frames": sum(c.GetDuration() for c in clips), "retimed": True}


def import_csv(resolve, csv_path):
    path = Path(csv_path).expanduser().resolve()
    with path.open(encoding="utf-8-sig", newline="") as stream:
        rows = [r for r in csv.DictReader(stream) if r.get("pacing_mode") != "CUT"]
    if not rows:
        return {"status": "NO_CONTENT", "clip_count": 0}
    sources = {str(Path(r["source_file"]).expanduser().resolve()) for r in rows}
    if len(sources) != 1:
        raise ValueError("현재 직접 가져오기는 단일 원본 편집을 지원합니다.")
    source = sources.pop()
    if not Path(source).is_file():
        raise ValueError("원본 파일을 찾을 수 없습니다: " + source)
    project = resolve.GetProjectManager().GetCurrentProject()
    if not project:
        raise ValueError("먼저 Resolve 프로젝트를 여세요.")
    pool = project.GetMediaPool()
    if any(_rate(row) != 1 for row in rows):
        return _import_retimed(project, pool, path, rows)
    media = pool.ImportMedia([source])
    if not media or len(media) != 1:
        raise RuntimeError("Resolve가 원본을 가져오지 못했습니다.")
    item = media[0]
    properties = item.GetClipProperty()
    ranges = frame_ranges(rows, properties.get("FPS"), int(properties.get("Frames", 0)))
    # Reject conversion rather than silently changing source timing.
    if Decimal(str(project.GetSetting("timelineFrameRate"))) != Decimal(str(properties["FPS"])):
        raise ValueError("프로젝트 FPS와 원본 FPS가 다릅니다. 같은 FPS의 프로젝트에서 가져오세요.")
    name = "AICUT " + path.parent.name + " " + uuid4().hex[:8]
    timeline = pool.CreateTimelineFromClips(name, [
        {"mediaPoolItem": item, "startFrame": first, "endFrame": last}
        for first, last in ranges
    ])
    if not timeline:
        raise RuntimeError("새 타임라인 생성에 실패했습니다.")
    if not project.SetCurrentTimeline(timeline):
        raise RuntimeError("타임라인은 생성됐으나 화면 전환에 실패했습니다: " + name)
    clips = timeline.GetItemListInTrack("video", 1) or []
    expected = sum(last - first + 1 for first, last in ranges)
    if len(clips) != len(ranges) or sum(c.GetDuration() for c in clips) != expected:
        raise RuntimeError("생성된 타임라인의 컷 수/길이 검증에 실패했습니다: " + name)
    return {"status": "IMPORTED", "timeline": name, "clip_count": len(clips), "frames": expected}
