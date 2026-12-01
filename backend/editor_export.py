from __future__ import annotations

import csv
import math
import xml.etree.ElementTree as ET
from fractions import Fraction
from pathlib import Path
from .timeline_clock import cut_frame_clock
from .visual_effects import CROSS_TRANSITION_LABELS, VisualEffectError, playback_rate, validate_cross_transitions


class EditorExportError(ValueError):
    pass


def editor_frame_rate(value):
    """Translate an editor's displayed NTSC rate to its rational timeline clock."""
    fractional = {Fraction('23.976'):Fraction(24000,1001), Fraction('23.98'):Fraction(24000,1001),
                  Fraction('29.97'):Fraction(30000,1001), Fraction('59.94'):Fraction(60000,1001)}
    try:
        rate = Fraction(str(value)).limit_denominator(1000000)
    except (ValueError, ZeroDivisionError) as error:
        raise EditorExportError('편집기의 프레임 속도를 읽을 수 없습니다.') from error
    rate = fractional.get(rate, rate)
    if rate not in {24,25,30,50,60,*fractional.values()}:
        raise EditorExportError('편집기 프레임 속도는 23.976/24/25/29.97/30/50/59.94/60 FPS를 지원합니다.')
    return rate


def _active_cuts(cuts: list[dict]) -> list[dict]:
    active = [cut for cut in cuts if cut.get("pacing_mode") != "CUT"]
    if not active:
        raise EditorExportError("편집기로 내보낼 활성 컷이 없습니다.")
    for cut in active:
        start, end = float(cut["source_start_sec"]), float(cut["source_end_sec"])
        if not math.isfinite(start) or not math.isfinite(end) or start < 0 or end <= start:
            raise EditorExportError("컷의 원본 시간 범위가 올바르지 않습니다.")
        if cut.get('pacing_mode') not in (None, 'KEEP', 'TRIM'):
            raise EditorExportError('편집기 내보내기에서 지원하지 않는 속도 변경입니다.')
    return active


def _rational(value: Fraction) -> str:
    value = Fraction(value)
    return f'{value.numerator}/{value.denominator}s' if value.denominator != 1 else f'{value.numerator}s'


def _frame_timecode(frames: int, fps: int) -> str:
    hours, frames = divmod(frames, fps * 3600)
    minutes, frames = divmod(frames, fps * 60)
    secs, frames = divmod(frames, fps)
    return f"{hours:02d}:{minutes:02d}:{secs:02d}:{frames:02d}"


def export_editor_bundle(
    input_path: str, cuts: list[dict], output_directory: str | Path, *,
    title: str = "AICUT Timeline", fps: int | float | str | Fraction = 30, cross_transitions=(),
) -> dict:
    """Export one edit decision into open interchange files used by major NLEs.

    Cuts stay hard cuts on the exported timeline. Planned cross transitions are
    written as markers, EDL comments and CSV columns for the editor to apply:
    their effect identifiers differ between editors and are not written blindly.
    """
    source = Path(input_path).expanduser().resolve()
    if not source.is_file():
        raise EditorExportError(f"원본 영상 파일을 찾을 수 없습니다: {source}")
    fps = editor_frame_rate(fps)
    nominal = round(fps)  # The EDL uses non-drop frame numbering.
    def xml_time(frames):
        return f'{frames * fps.denominator}/{fps.numerator}s'
    active = _active_cuts(cuts)
    output = Path(output_directory).expanduser().resolve()
    output.mkdir(parents=True, exist_ok=True)

    try:
        _, counts = cut_frame_clock(active, fps)
    except ValueError as error:
        raise EditorExportError(str(error)) from error
    frame_cuts, offset = [], 0
    for cut, count in zip(active, counts):
        start = round(Fraction(str(cut['source_start_sec'])) * fps)
        rate = Fraction(str(playback_rate(cut)))
        # ``count`` is the cut's length on the output timeline; a retimed cut
        # consumes count × rate source frames.
        timing = {'source_start_frame': start, 'source_end_frame': start + round(count * rate),
                  'output_start_frame': offset, 'frame_count': count}
        if rate != 1:
            timing['playback_rate'] = float(rate)
        frame_cuts.append(timing)
        offset += count
    total_frames = offset
    try:
        planned = {item['after_cut']: item for item in validate_cross_transitions(list(cross_transitions), len(active))}
    except VisualEffectError as error:
        raise EditorExportError(str(error)) from error
    transition_notes = {}
    for after, item in planned.items():
        total = max(2, int(round(item['duration_sec'] * float(fps))))
        label = CROSS_TRANSITION_LABELS[item['type']]
        transition_notes[after] = {'type': item['type'], 'label': label, 'frames': total,
                                   'frames_before_cut': total // 2,
                                   'text': f"다음 컷으로 {label} {total}프레임 ({item['duration_sec']:g}초, 컷 경계 중앙)"}
    root = ET.Element("fcpxml", version="1.10")
    resources = ET.SubElement(root, "resources")
    format_attributes = {'name':f'FFVideoFormat{nominal}p'} if fps.denominator == 1 else {}
    ET.SubElement(resources, "format", id="r1", frameDuration=xml_time(1), **format_attributes)
    asset = ET.SubElement(resources, "asset", id="r2", name=source.name, start="0s", hasVideo="1", hasAudio="1")
    ET.SubElement(asset, "media-rep", kind="original-media", src=source.as_uri())
    library = ET.SubElement(root, "library")
    event = ET.SubElement(library, "event", name="AICUT")
    project = ET.SubElement(event, "project", name=title)
    sequence = ET.SubElement(project, "sequence", format="r1", duration=xml_time(total_frames), tcStart="0s")
    spine = ET.SubElement(sequence, "spine")
    for index, (cut, timing) in enumerate(zip(active, frame_cuts), 1):
        rate = Fraction(str(timing.get('playback_rate', 1)))
        clip = ET.SubElement(spine, "asset-clip", {
            "name": str(cut.get("cut_id") or f"Cut {index}"), "ref": "r2",
            "offset": xml_time(timing['output_start_frame']),
            # A retimed clip's start is in its own (retimed) local time.
            "start": (xml_time(timing['source_start_frame']) if rate == 1
                      else _rational(Fraction(timing['source_start_frame']) / fps / rate)),
            "duration": xml_time(timing['frame_count']),
        })
        if rate != 1:
            # Constant speed: local time t shows source time t × rate. Two points
            # spanning the used range define the straight-line mapping.
            local_start = Fraction(timing['source_start_frame']) / fps / rate
            local_end = local_start + Fraction(timing['frame_count']) / fps
            time_map = ET.SubElement(clip, "timeMap")
            for local in (local_start, local_end):
                ET.SubElement(time_map, "timept", time=_rational(local), value=_rational(local * rate),
                              interp="linear")
        note = transition_notes.get(index - 1)
        if note:
            # A marker where the planned transition starts, in the clip's local time.
            clip_start = (Fraction(timing['source_start_frame']) / fps if rate == 1
                          else Fraction(timing['source_start_frame']) / fps / rate)
            at = clip_start + Fraction(timing['frame_count'] - note['frames_before_cut']) / fps
            ET.SubElement(clip, "marker", start=_rational(at), duration=xml_time(1), value=note['text'])
    fcpxml_path = output / "aicut-timeline.fcpxml"
    ET.ElementTree(root).write(fcpxml_path, encoding="utf-8", xml_declaration=True)

    edl_path = output / "aicut-timeline.edl"
    lines = [f"TITLE: {title}", "FCM: NON-DROP FRAME", ""]
    for index, timing in enumerate(frame_cuts, 1):
        start = timing['source_start_frame']
        record, duration = timing['output_start_frame'], timing['frame_count']
        rate = timing.get('playback_rate', 1)
        # CMX 3600 motion events keep source out = source in + record duration;
        # the M2 line carries the playback speed in frames per second.
        end = start + duration if rate != 1 else timing['source_end_frame']
        lines.append(
            f"{index:03d}  AX       V     C        {_frame_timecode(start, nominal)} {_frame_timecode(end, nominal)} "
            f"{_frame_timecode(record, nominal)} {_frame_timecode(record + duration, nominal)}")
        if rate != 1:
            lines.append(f"M2   AX       {float(fps) * rate:05.1f}                {_frame_timecode(start, nominal)}")
        lines.append(f"* FROM CLIP NAME: {source.name}")
        if index - 1 in transition_notes:
            lines.append(f"* AICUT TRANSITION TO NEXT: {transition_notes[index - 1]['type'].upper()} "
                         f"{transition_notes[index - 1]['frames']} FRAMES CENTERED (APPLY IN EDITOR)")
        lines.append("")
    edl_path.write_text("\n".join(lines), encoding="utf-8")

    csv_path = output / "aicut-timeline.csv"
    with csv_path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=(
            "order", "cut_id", "source_file", "source_in_sec", "source_out_sec",
            "duration_sec", "pacing_mode", "scene_role", "reason", "playback_rate", "output_duration_sec",
            "transition_to_next", "transition_sec",
        ))
        writer.writeheader()
        for index, cut in enumerate(active, 1):
            start, end = float(cut["source_start_sec"]), float(cut["source_end_sec"])
            writer.writerow({
                "order": index, "cut_id": cut.get("cut_id", ""), "source_file": str(source),
                "source_in_sec": start, "source_out_sec": end, "duration_sec": end - start,
                "pacing_mode": cut.get("pacing_mode", "KEEP"), "scene_role": cut.get("scene_role", ""),
                "reason": cut.get("pacing_reason", ""), "playback_rate": playback_rate(cut),
                "output_duration_sec": (end - start) / playback_rate(cut),
                "transition_to_next": transition_notes[index - 1]['label'] if index - 1 in transition_notes else "",
                "transition_sec": planned[index - 1]['duration_sec'] if index - 1 in planned else "",
            })
    return {
        "fcpxml": str(fcpxml_path), "edl": str(edl_path), "csv": str(csv_path),
        "active_cut_count": len(active), "duration_sec": float(total_frames / fps),
        "frame_rate": fps.numerator if fps.denominator == 1 else float(fps), "frame_cuts": frame_cuts,
        "frame_rate_fraction":str(fps),
        "retimed_cut_count": sum('playback_rate' in timing for timing in frame_cuts),
        "transitions": [{'after_cut': after, **{k: v for k, v in note.items() if k != 'text'}}
                        for after, note in sorted(transition_notes.items())],
    }
