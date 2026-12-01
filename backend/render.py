from __future__ import annotations

import json
import math
import os
import tempfile
import shutil
from fractions import Fraction
from .environment import find_tool
from .playback_clock import verify_audio_clock
from .timeline_clock import cut_frame_clock, learned_cue_clock, sampled_fade_frames
from .visual_effects import (CROSS_TRANSITIONS, VERTICAL_MODES, VisualEffectError, color_filter, stretch_filter,
                             cross_transition_frames, output_span, playback_rate, subject_crop_filters,
                             transition_source_handles, validate_cross_transitions, validate_region,
                             validate_visual_effect, zoom_filters)
import subprocess
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Callable


class RenderError(RuntimeError):
    pass


@dataclass(frozen=True)
class RenderPlan:
    input_path: str
    output_path: str
    cuts: tuple[dict, ...]
    width: int = 1920
    height: int = 1080
    video_codec: str = "libx264"
    audio_codec: str = "aac"
    subtitle_path: str | None = None
    audio_mix: tuple[dict, ...] = ()
    ducking: dict | None = None
    music_cues: tuple[dict, ...] = ()
    transitions: tuple[dict, ...] = ()
    frame_rate: float | None = None
    motion_repair: dict | None = None
    repaired_video_paths: tuple[str | None, ...] = ()
    source_has_audio: bool = True
    no_overwrite: bool = False
    monochrome_cuts: tuple[int, ...] = ()
    cross_transitions: tuple[dict, ...] = ()
    source_duration_sec: float | None = None
    # Portrait outputs (Shorts): 'auto' crops around a measured subject when the
    # cut has one and otherwise fills with a blurred copy of the whole picture.
    vertical_mode: str = 'auto'
    facecam_region: dict | None = None
    # HDR (PQ/HLG) sources are tone-mapped to SDR BT.709 before any other picture filter.
    hdr_tonemap: bool = False
    # Retimed audio: 'rubberband' when the FFmpeg build has it (chosen in render()), else 'atempo'.
    audio_stretch: str = 'atempo'


@dataclass(frozen=True)
class LoudnessTarget:
    integrated_lufs: float = -14.0
    true_peak_db: float = -1.0
    loudness_range: float = 11.0


@dataclass(frozen=True)
class LoudnessMeasurement:
    input_i: float
    input_tp: float
    input_lra: float
    input_thresh: float
    target_offset: float


def _number(value: object, name: str) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError) as error:
        raise RenderError(f"{name} 값이 숫자가 아닙니다.") from error
    if not math.isfinite(number) or number < 0:
        raise RenderError(f"{name} 값은 유한한 0 이상의 숫자여야 합니다.")
    return number


def validate_plan(plan: RenderPlan) -> tuple[dict, ...]:
    if not plan.input_path:
        raise RenderError("입력 파일 경로가 필요합니다.")
    if not plan.output_path:
        raise RenderError("출력 파일 경로가 필요합니다.")
    active = tuple(cut for cut in plan.cuts if cut.get("pacing_mode") != "CUT")
    if not active:
        raise RenderError("렌더링할 활성 컷이 없습니다.")
    if (any(type(index) is not int or not 0 <= index < len(active) for index in plan.monochrome_cuts)
            or len(set(plan.monochrome_cuts)) != len(plan.monochrome_cuts)):
        raise RenderError('흑백 연출을 적용할 컷 번호가 올바르지 않습니다.')
    if plan.repaired_video_paths and len(plan.repaired_video_paths) != len(active):
        raise RenderError('끊김 보정 영상 개수가 활성 컷과 일치하지 않습니다.')
    if not plan.source_has_audio and plan.audio_mix:
        raise RenderError('오디오가 없는 원본에는 원본 오디오 트랙을 선택할 수 없습니다.')
    if plan.cross_transitions:
        try:
            validate_cross_transitions(list(plan.cross_transitions), len(active))
        except VisualEffectError as error:
            raise RenderError(str(error)) from error
        if any(plan.repaired_video_paths):
            raise RenderError('녹화 끊김 보정 영상에는 원본 여유 구간이 없어 화면 전환을 함께 적용할 수 없습니다.')
    if plan.vertical_mode not in VERTICAL_MODES:
        raise RenderError('지원하지 않는 세로 화면 구성입니다.')
    if plan.vertical_mode == 'split_facecam':
        if plan.facecam_region is None:
            raise RenderError('페이스캠 위아래 구성에는 원본 화면의 페이스캠 영역이 필요합니다.')
        try:
            validate_region(plan.facecam_region, '페이스캠 영역')
        except VisualEffectError as error:
            raise RenderError(str(error)) from error
    for expected, cut in enumerate(active, 1):
        start = _number(cut.get("source_start_sec"), "source_start_sec")
        end = _number(cut.get("source_end_sec"), "source_end_sec")
        if end <= start:
            raise RenderError(f"컷 {expected}의 종료 시각은 시작 시각보다 커야 합니다.")
        try:
            validate_visual_effect(cut.get("visual_effect"))
        except VisualEffectError as error:
            raise RenderError(f"컷 {expected}: {error}") from error
    seen_tracks = set()
    for track in plan.audio_mix:
        try:
            index, volume = int(track["track_index"]), float(track.get("volume", 1.0))
        except (KeyError, TypeError, ValueError) as error:
            raise RenderError("오디오 믹스의 트랙 번호와 볼륨이 올바르지 않습니다.") from error
        if index < 0 or not math.isfinite(volume) or volume < 0 or index in seen_tracks:
            raise RenderError("오디오 믹스에는 중복되지 않은 트랙 번호와 음수가 아닌 볼륨이 필요합니다.")
        seen_tracks.add(index)
    if plan.ducking:
        required = ("foreground_track_index", "threshold", "ratio", "attack_ms", "release_ms")
        if any(key not in plan.ducking for key in required):
            raise RenderError("자동 덕킹 값은 채널 캘리브레이션 프로파일에서 모두 지정해야 합니다.")
        foreground = int(plan.ducking["foreground_track_index"])
        threshold, ratio = float(plan.ducking["threshold"]), float(plan.ducking["ratio"])
        attack, release = float(plan.ducking["attack_ms"]), float(plan.ducking["release_ms"])
        if foreground not in seen_tracks or len(seen_tracks) < 2:
            raise RenderError("자동 덕킹에는 믹스에 포함된 전경 트랙과 하나 이상의 배경 트랙이 필요합니다.")
        if not 0 < threshold <= 1 or ratio < 1 or not 0.01 <= attack <= 2000 or not 1 <= release <= 9000:
            raise RenderError("자동 덕킹 캘리브레이션 값이 FFmpeg 허용 범위를 벗어났습니다.")
    return active


def _learned_cue_clock(cue, cuts, clock):
    """Map internally planned source-cut offsets to actual output frame boundaries."""
    try:return learned_cue_clock(cue,cuts,clock)
    except ValueError as error:raise RenderError(str(error)) from error


# Linear light → BT.709 primaries → Hable curve → BT.709 transfer/matrix (needs FFmpeg zscale/zimg).
HDR_TONEMAP = ('zscale=t=linear:npl=100', 'format=gbrpf32le', 'zscale=p=bt709',
               'tonemap=tonemap=hable:desat=0', 'zscale=t=bt709:m=bt709:r=tv', 'format=yuv420p')


def transition_layout(plan: RenderPlan):
    """Frame handles for cross transitions, or ``None`` when the plan has none."""
    if not plan.cross_transitions:
        return None
    cuts = validate_plan(plan)
    transitions = validate_cross_transitions(list(plan.cross_transitions), len(cuts))
    clock = frame_clock(plan)
    if not clock:
        raise RenderError('화면 전환에는 원본 영상의 프레임 속도가 필요합니다.')
    rate, counts = clock
    try:
        pre, post, frames = cross_transition_frames(transitions, counts, rate)
    except VisualEffectError as error:
        raise RenderError(str(error)) from error
    handles = transition_source_handles(cuts, pre, post, rate)
    for index, (cut, (before, after)) in enumerate(zip(cuts, handles), 1):
        if float(cut['source_start_sec']) - before < -1e-6:
            raise RenderError(f'컷 {index} 앞에 화면 전환에 쓸 원본 여유 구간이 없습니다.')
        if (plan.source_duration_sec is not None
                and float(cut['source_end_sec']) + after > float(plan.source_duration_sec) + 1e-6):
            raise RenderError(f'컷 {index} 뒤에 화면 전환에 쓸 원본 여유 구간이 없습니다.')
    return {'transitions': {item['after_cut']: item for item in transitions}, 'pre': pre, 'post': post,
            'frames': frames, 'handles': handles, 'rate': rate}


def build_filter_graph(plan: RenderPlan, *, audio_only: bool = False, source_offset: float = 0,
                       independent_inputs: bool = False) -> tuple[str, str, str]:
    cuts = validate_plan(plan)
    chains: list[str] = []
    concat_inputs: list[str] = []
    clock = frame_clock(plan)
    layout = transition_layout(plan)
    video_parts: list[str] = []
    audio_parts: list[str] = []
    monochrome = set(plan.monochrome_cuts)
    repaired_count = sum(bool(path) for path in plan.repaired_video_paths) if independent_inputs else 0
    overlay_base = ((len(cuts) + repaired_count) if independent_inputs else 1) + len(plan.music_cues)
    overlay_cursor = 0
    for index, cut in enumerate(cuts):
        start = float(cut["source_start_sec"]) - source_offset
        end = float(cut["source_end_sec"]) - source_offset
        duration = end - start
        input_index = index if independent_inputs else 0
        video_index = input_index
        repaired = independent_inputs and plan.repaired_video_paths and plan.repaired_video_paths[index]
        if repaired:
            video_index = len(cuts) + sum(bool(path) for path in plan.repaired_video_paths[:index])
        before_src, after_src = layout['handles'][index] if layout else (0.0, 0.0)
        if independent_inputs:
            # Each input is seeked to the cut minus any transition handle.
            start, end = before_src, before_src + duration
        video_start, video_end = start - before_src, end + after_src
        rate = playback_rate(cut)
        tempo = f",{stretch_filter(rate, plan.audio_stretch)}" if rate != 1 else ""
        # From here on ``duration`` is the played (output) length of this cut.
        duration = output_span(cut)
        fade = min(0.005, duration / 4)
        pre_frames = layout['pre'][index] if layout else 0
        post_frames = layout['post'][index] if layout else 0
        pre_out = float(Fraction(pre_frames, 1) / Fraction(layout['rate'])) if layout else 0.0
        head_filters = [
            f"trim=start={video_start:.6f}:end={video_end:.6f}" if layout else f"trim=start={start:.3f}:end={end:.3f}",
            "setpts=PTS-STARTPTS",
            *([f"setpts=PTS/{rate:.9g}"] if rate != 1 else []),
            *(HDR_TONEMAP if plan.hdr_tonemap else []),
        ]
        effect = validate_visual_effect(cut.get("visual_effect"))
        focus = effect.get('focus')
        push_in = []
        video_source = f"[{video_index}:v:0]"
        framing_chains = []
        portrait = plan.height > plan.width
        mode = plan.vertical_mode if portrait else None
        if mode == 'auto':
            # Automatic portrait framing crops only around a person; where the picture moves
            # (games, screens) the whole frame stays visible over a blurred fill.
            mode = 'subject_crop' if focus and focus.get('basis') != 'motion_activity' else 'blur_fill'
        if mode == 'subject_crop':
            video_filters = [*head_filters, *subject_crop_filters(plan.width, plan.height, focus)]
        elif mode in ('blur_fill', 'split_facecam') and not audio_only:
            W, H = plan.width, plan.height
            if mode == 'blur_fill':
                # The whole picture stays visible; a blurred, filled copy replaces black bars.
                framing_chains = [
                    f"{video_source}{','.join(head_filters)},split=2[fb{index}][ff{index}]",
                    f"[fb{index}]scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},"
                    f"gblur=sigma=24,eq=brightness=-0.08[fbg{index}]",
                    f"[ff{index}]scale={W}:{H}:force_original_aspect_ratio=decrease[ffg{index}]",
                    f"[fbg{index}][ffg{index}]overlay=(W-w)/2:(H-h)/2,setsar=1[vfr{index}]",
                ]
            else:
                region = plan.facecam_region
                top = max(2, int(round(H * 0.4 / 2)) * 2)
                bottom = H - top
                framing_chains = [
                    f"{video_source}{','.join(head_filters)},split=2[fc{index}][fg{index}]",
                    f"[fc{index}]crop=w='iw*{region['width']:.6g}':h='ih*{region['height']:.6g}'"
                    f":x='iw*{region['x']:.6g}':y='ih*{region['y']:.6g}',"
                    f"scale={W}:{top}:force_original_aspect_ratio=increase,crop={W}:{top},setsar=1[fct{index}]",
                    f"[fg{index}]{','.join(subject_crop_filters(W, bottom, focus))},setsar=1[fgb{index}]",
                    f"[fct{index}][fgb{index}]vstack[vfr{index}]",
                ]
            video_source = f"[vfr{index}]"
            video_filters = []
        else:
            video_filters = [
                *head_filters,
                f"scale={plan.width}:{plan.height}:force_original_aspect_ratio=decrease",
                f"pad={plan.width}:{plan.height}:(ow-iw)/2:(oh-ih)/2",
            ]
        output_cut_duration = float(Fraction(clock[1][index], 1) / clock[0]) if clock else duration
        transition_filters = []
        learned_intervals = 0
        for transition in plan.transitions:
            if int(transition['cut_index'])==index:
                seconds=float(transition['duration_sec'])
                measured = transition.get('timing_basis') == 'paired_fade_samples'
                if not math.isfinite(seconds) or seconds <= 0 or (not measured and seconds > output_cut_duration/2):
                    raise RenderError('화면 페이드 길이가 컷 범위를 벗어났습니다.')
                if transition['type'] not in ('fade_in','fade_out'):
                    raise RenderError('지원하지 않는 화면 전환입니다.')
                direction = 'in' if transition['type'] == 'fade_in' else 'out'
                if layout and ((direction == 'in' and index - 1 in layout['transitions'])
                               or (direction == 'out' and index in layout['transitions'])):
                    raise RenderError('같은 컷 경계에 검정 페이드와 화면 전환을 함께 적용할 수 없습니다.')
                if measured:
                    intervals = sampled_fade_frames(seconds, clock[0] if clock else None)
                    learned_intervals += intervals
                    if not clock or intervals < 2 or learned_intervals >= clock[1][index]:
                        raise RenderError('학습한 페이드의 중간 밝기와 양 끝 화면을 이 컷의 프레임 속도로 재현할 수 없습니다.')
                    # The final observed black frame has to be visible before the cut.
                    # The exclusive end of a video cut is never displayed.
                    first = 0 if direction == 'in' else clock[1][index] - 1 - intervals
                    transition_filters.append(f'fade=t={direction}:s={first + pre_frames}:n={intervals}')
                else:
                    first = 0 if direction == 'in' else output_cut_duration-seconds
                    transition_filters.append(f'fade=t={direction}:st={first + pre_out if pre_out else first}:d={seconds}')
        if not clock:
            video_filters.extend(transition_filters)
        if effect.get("type") == "zoom":
            ratio = min(max(float(effect.get("ratio", 1.08)), 1.0), 1.5)
            # On the output canvas the subject sits where the framing put it:
            # landscape keeps the source position, a subject crop centres it.
            zoom_focus = (focus if mode is None else
                          {'x': 0.5, 'y': focus['y']} if focus and mode == 'subject_crop' else None)
            if effect.get('zoom_motion') == 'push_in' and clock:
                # Runs after the frame clock so each output frame gets one zoom step.
                push_in = zoom_filters(plan.width, plan.height, ratio, zoom_focus, 'push_in',
                                       pre_frames + clock[1][index], clock[0])
            else:
                video_filters.extend(zoom_filters(plan.width, plan.height, ratio, zoom_focus))
        if effect.get("color"):
            video_filters.append(color_filter(effect["color"]))
        if index in monochrome:
            video_filters.append('hue=s=0')
        # Cropping/subsampling can change SAR during the second scale. All output
        # cuts have the same square-pixel canvas and must agree before concat.
        video_filters.append('setsar=1')
        overlay_chains = []
        if effect.get("overlays") and not audio_only:
            # Graphics are composited onto the cut before the frame clock so the
            # same frames are counted with or without an overlay.
            current = f"[vpre{index}]"
            for position, overlay in enumerate(effect["overlays"]):
                image = overlay_base + overlay_cursor
                overlay_cursor += 1
                label, mixed = f"[ov{index}_{position}]", f"[vov{index}_{position}]"
                width = max(2, int(plan.width * overlay["width_ratio"]) // 2 * 2)
                overlay_chains.append(
                    f"[{image}:v:0]format=rgba,scale={width}:-2,"
                    f"colorchannelmixer=aa={overlay['opacity']:.6g},setpts=PTS-STARTPTS{label}")
                window = ""
                if "start_sec" in overlay:
                    finish = overlay.get("end_sec", duration)
                    window = (f":enable='between(t,{overlay['start_sec'] + pre_out:.6g},"
                              f"{finish + pre_out:.6g})'")
                overlay_chains.append(
                    f"{current}{label}overlay=x=(W-w)*{overlay['x']:.6g}:y=(H-h)*{overlay['y']:.6g}"
                    f":shortest=1:format=auto{window}{mixed}")
                current = mixed
            overlay_output = current
        pre_filters, video_filters = video_filters, []
        if clock:
            rate, counts = clock
            count = counts[index]
            duration = float(Fraction(count, 1) / rate)
            # Quantize cumulative boundaries, not each cut independently. Concat
            # otherwise pads audio to video at every join and accumulates drift.
            video_filters.extend([f'fps=fps={rate}:start_time=0',
                'tpad=stop_mode=clone:stop=-1', f'trim=end_frame={count + pre_frames + post_frames}',
                f'setpts=N/({rate}*TB)'])
            if layout:
                video_filters.append('format=yuv420p')
        if clock:
            video_filters.extend(push_in)
            video_filters.extend(transition_filters)
        if not audio_only:
            chains.extend(framing_chains)
            if overlay_chains:
                chains.append(f"{video_source}{','.join(pre_filters)}[vpre{index}]")
                chains.extend(overlay_chains)
                chains.append(f"{overlay_output}{','.join(video_filters) or 'null'}[v{index}]")
            else:
                chains.append(f"{video_source}{','.join(pre_filters + video_filters)}[v{index}]")
        if not plan.source_has_audio:
            # A video without an audio stream still needs a finite base track
            # for concat and for mixing the user's selected music or effects.
            chains.append(f'anullsrc=r=48000:cl=stereo,atrim=duration={duration:.9f},asetpts=PTS-STARTPTS[a{index}]')
        elif plan.audio_mix:
            audio_inputs = []
            for mix_index, track in enumerate(plan.audio_mix):
                label = f"am{index}_{mix_index}"
                chains.append(
                    f"[{input_index}:a:{int(track['track_index'])}]atrim=start={start:.3f}:end={end:.3f},"
                    f"asetpts=PTS-STARTPTS{tempo},volume={float(track.get('volume', 1.0)):.3f}[{label}]"
                )
                audio_inputs.append(f"[{label}]")
            if plan.ducking:
                foreground_index = next(
                    position for position, track in enumerate(plan.audio_mix)
                    if int(track["track_index"]) == int(plan.ducking["foreground_track_index"])
                )
                foreground = audio_inputs[foreground_index]
                backgrounds = [value for position, value in enumerate(audio_inputs) if position != foreground_index]
                background = backgrounds[0]
                if len(backgrounds) > 1:
                    chains.append(
                        f"{''.join(backgrounds)}amix=inputs={len(backgrounds)}:duration=longest:normalize=0[bg{index}]"
                    )
                    background = f"[bg{index}]"
                chains.append(f"{foreground}asplit=2[fgsc{index}][fgmix{index}]")
                duck = plan.ducking
                chains.append(
                    f"{background}[fgsc{index}]sidechaincompress=threshold={float(duck['threshold']):.4f}:"
                    f"ratio={float(duck['ratio']):.3f}:attack={float(duck['attack_ms']):.3f}:"
                    f"release={float(duck['release_ms']):.3f}[duck{index}]"
                )
                mixed = f"[fgmix{index}][duck{index}]amix=inputs=2:duration=longest:normalize=0"
            else:
                mixed = f"{''.join(audio_inputs)}amix=inputs={len(audio_inputs)}:duration=longest:normalize=0"
            chains.append(
                f"{mixed},afade=t=in:st=0:d={fade:.3f},"
                f"afade=t=out:st={max(duration-fade,0):.3f}:d={fade:.3f}[a{index}]"
            )
        else:
            chains.append(
                f"[{input_index}:a:0]atrim=start={start:.3f}:end={end:.3f},asetpts=PTS-STARTPTS{tempo},"
                f"afade=t=in:st=0:d={fade:.3f},afade=t=out:st={max(duration-fade,0):.3f}:d={fade:.3f}[a{index}]"
            )
        if clock:
            chains.append(f'[a{index}]apad=whole_dur={duration:.9f},'
                          f'atrim=duration={duration:.9f},asetpts=PTS-STARTPTS[clocka{index}]')
            audio_label = f'[clocka{index}]'
        else:
            audio_label = f'[a{index}]'
        concat_inputs.append(audio_label if audio_only else f"[v{index}]{audio_label}")
        video_parts.append(f"[v{index}]")
        audio_parts.append(audio_label)
    video_output = "[vout]"
    concat_video = "[vconcat]" if plan.subtitle_path else video_output
    base_audio='[abase]' if plan.music_cues else '[aout]'
    if audio_only:
        chains.append(f"{''.join(concat_inputs)}concat=n={len(cuts)}:v=0:a=1{base_audio}")
    elif layout:
        # Cross transitions overlap only the handle frames, so audio keeps its
        # own cut boundaries and the output length is unchanged.
        chains.append(f"{''.join(audio_parts)}concat=n={len(cuts)}:v=0:a=1{base_audio}")
        runs, current, length = [], video_parts[0], layout['pre'][0] + clock[1][0] + layout['post'][0]
        for index in range(1, len(cuts)):
            following = layout['pre'][index] + clock[1][index] + layout['post'][index]
            transition = layout['transitions'].get(index - 1)
            if transition:
                _, _, total = layout['frames'][index - 1]
                offset = float(Fraction(length - total, 1) / Fraction(layout['rate']))
                label = f"[xf{index}]"
                chains.append(f"{current}{video_parts[index]}xfade=transition={CROSS_TRANSITIONS[transition['type']]}:"
                              f"duration={float(Fraction(total, 1) / Fraction(layout['rate'])):.9f}:offset={offset:.9f}{label}")
                current, length = label, length + following - total
            else:
                runs.append(current)
                current, length = video_parts[index], following
        runs.append(current)
        if len(runs) == 1:
            chains.append(f"{runs[0]}null{concat_video}")
        else:
            chains.append(f"{''.join(runs)}concat=n={len(runs)}:v=1:a=0{concat_video}")
    else:
        chains.append(f"{''.join(concat_inputs)}concat=n={len(cuts)}:v=1:a=1{concat_video}{base_audio}")
    music_labels=[]
    raw_output_duration=0.0
    for cut in cuts:raw_output_duration+=output_span(cut)
    output_duration=float(Fraction(sum(clock[1]),1)/clock[0]) if clock else raw_output_duration
    for index,cue in enumerate(plan.music_cues,1):
        raw_start,raw_end,gain=map(float,(cue['start_sec'],cue['end_sec'],cue['gain_db']))
        fade_in,fade_out=float(cue.get('fade_in_sec',0)),float(cue.get('fade_out_sec',0))
        cue_output_duration=output_duration
        if cue.get('clock_basis') == 'retained_source_cuts':
            # Recreate the planner's floating-point accumulation, not a different grouping.
            raw_limit=0.0
            for cut in cuts:raw_limit=raw_limit+output_span(cut)
            if not all(map(math.isfinite,(raw_start,raw_end))) or not 0<=raw_start<raw_end<=raw_limit:
                raise RenderError('학습한 효과의 원래 출력 시각이 편집 범위를 벗어났습니다.')
            if not clock:cue_output_duration=raw_limit
        start,end=_learned_cue_clock(cue,cuts,clock)
        if not all(map(math.isfinite,(start,end,gain,fade_in,fade_out))) or not 0<=start<end<=cue_output_duration or min(fade_in,fade_out)<0 or fade_in+fade_out>end-start:
            raise RenderError('BGM 시작·종료·페이드 값이 출력 범위를 벗어났습니다.')
        filters=[f'atrim=duration={end-start}','asetpts=PTS-STARTPTS',f'volume={gain}dB']
        if fade_in: filters.append(f'afade=t=in:st=0:d={fade_in}')
        if fade_out: filters.append(f'afade=t=out:st={end-start-fade_out}:d={fade_out}')
        filters.append(f'adelay={round(start*1000)}:all=1')
        music_index = len(cuts) + sum(bool(p) for p in plan.repaired_video_paths) + index - 1 if independent_inputs else index
        chains.append(f"[{music_index}:a:0]{','.join(filters)}[music{index}]")
        music_labels.append(f'[music{index}]')
    if music_labels:
        chains.append(f"{base_audio}{''.join(music_labels)}amix=inputs={len(music_labels)+1}:duration=first:normalize=0[aout]")
    if plan.subtitle_path and not audio_only:
        subtitle = Path(plan.subtitle_path).expanduser().resolve()
        if not subtitle.is_file():
            raise RenderError(f"ASS 자막 파일을 찾을 수 없습니다: {subtitle}")
        escaped = subtitle.as_posix().replace("\\", r"\\").replace(":", r"\:").replace("'", r"\'")
        chains.append(f"{concat_video}subtitles=filename='{escaped}'{video_output}")
    return ";".join(chains), "[vout]", "[aout]"


def music_inputs(plan):
    inputs=[]
    for cue in plan.music_cues:
        path=Path(cue['path']).resolve()
        if not path.is_file(): raise RenderError('편집법에 지정된 BGM 파일을 찾을 수 없습니다.')
        if cue.get('loop',True):
            inputs.extend(['-stream_loop','-1'])
        inputs.extend(['-i',str(path)])
    return inputs


def overlay_inputs(plan):
    """One looped still input per overlay use, in cut order, after the music inputs."""
    inputs = []
    for cut in validate_plan(plan):
        effect = validate_visual_effect(cut.get('visual_effect'))
        for overlay in effect.get('overlays', []):
            path = Path(overlay['path']).resolve()
            if not path.is_file():
                raise RenderError('편집법에 지정된 그래픽 오버레이 이미지를 찾을 수 없습니다.')
            inputs.extend(['-loop', '1', '-i', str(path)])
    return inputs


def source_window(plan):
    cuts = validate_plan(plan)
    start = min(float(c['source_start_sec']) for c in cuts)
    end = max(float(c['source_end_sec']) for c in cuts)
    return start, ['-ss', f'{start:.6f}', '-t', f'{end-start:.6f}', '-i', plan.input_path]


def source_inputs(plan):
    """Seek each retained cut directly; discarded hours never feed a shared trim graph."""
    cuts = validate_plan(plan)
    input_count = len(cuts) + sum(bool(path) for path in plan.repaired_video_paths)
    decoder_threads = max(1, (os.cpu_count() or 1) // input_count)
    inputs = []
    layout = transition_layout(plan)
    for index, cut in enumerate(cuts):
        start, end = float(cut['source_start_sec']), float(cut['source_end_sec'])
        before, after = layout['handles'][index] if layout else (0.0, 0.0)
        inputs.extend(['-threads', str(decoder_threads), '-ss', f'{start-before:.6f}',
                       '-t', f'{end-start+before+after:.6f}', '-i', plan.input_path])
    for path in plan.repaired_video_paths:
        if path:
            inputs.extend(['-threads', str(decoder_threads), '-i', path])
    return inputs


def prepare_motion_repair(plan, ffmpeg, runner):
    configuration = plan.motion_repair
    if not configuration:
        return plan, None
    for key in ('python_executable', 'rife_executable', 'model_path'):
        if not configuration.get(key) or not Path(configuration[key]).exists():
            raise RenderError('끊김 보정 실행기·모델 경로를 실행 환경에서 확인하세요.')
    directory = Path(plan.output_path).resolve().parent / ('.'+Path(plan.output_path).stem+'.motion')
    directory.mkdir(parents=True, exist_ok=True)
    request, result_path = directory/'request.json', directory/'result.json'
    (directory/'progress.json').unlink(missing_ok=True)
    request.write_text(json.dumps({**configuration, 'ffmpeg': ffmpeg, 'source': plan.input_path,
        'width': plan.width, 'height': plan.height, 'frame_rate': plan.frame_rate,
        'cuts': list(validate_plan(plan))}, ensure_ascii=False), encoding='utf-8')
    result_path.unlink(missing_ok=True)
    command = [configuration['python_executable'], '-X', 'utf8', str(Path(__file__).with_name('motion_worker.py')),
               '--input', str(request), '--output', str(result_path)]
    result = runner(command, capture_output=True, text=True, encoding='utf-8', errors='replace', check=False)
    if result.returncode or not result_path.is_file():
        raise RenderError('녹화 끊김 보정에 실패했습니다. ' + (result.stderr or '')[-2000:])
    report = json.loads(result_path.read_text(encoding='utf-8'))
    paths = report.get('video_paths', [])
    if len(paths) != len(validate_plan(plan)) or any(p and not Path(p).is_file() for p in paths):
        raise RenderError('끊김 보정 결과 파일이 편집 구간과 일치하지 않습니다.')
    return replace(plan, repaired_video_paths=tuple(paths)), report


def frame_clock(plan):
    """Distribute the measured source frame rate over cumulative edit boundaries."""
    try:
        return cut_frame_clock(validate_plan(plan), plan.frame_rate)
    except ValueError as error:
        raise RenderError(str(error)) from error


def build_render_command(
    plan: RenderPlan,
    ffmpeg: str = "ffmpeg",
    target: LoudnessTarget | None = None,
    measurement: LoudnessMeasurement | None = None,
) -> list[str]:
    source = source_inputs(plan)
    graph, video, audio = build_filter_graph(plan, independent_inputs=True)
    audio_map = audio
    if target and measurement:
        loudnorm = (
            f"loudnorm=I={target.integrated_lufs}:TP={target.true_peak_db}:LRA={target.loudness_range}:"
            f"measured_I={measurement.input_i}:measured_TP={measurement.input_tp}:"
            f"measured_LRA={measurement.input_lra}:measured_thresh={measurement.input_thresh}:"
            f"offset={measurement.target_offset}:linear=true:print_format=summary"
        )
        graph = f"{graph};{audio}{loudnorm}[anorm]"
        audio_map = "[anorm]"
    # loudnorm may change its sample rate and emit irregular timestamps on
    # startup. Rebuild the final clock from samples after normalization; a
    # decoder that ignores packet PTS can otherwise conceal playback drift.
    graph = f"{graph};{audio_map}aresample=48000,asetpts=N/SR/TB[aclock]"
    audio_map = "[aclock]"
    return [
        ffmpeg, "-hide_banner", "-y", *source, *music_inputs(plan), *overlay_inputs(plan), "-filter_complex", graph,
        "-map", video, "-map", audio_map, "-c:v", plan.video_codec, "-preset", "medium",
        "-crf", "18", "-c:a", plan.audio_codec, "-ar", "48000", "-b:a", "192k", "-movflags", "+faststart",
        plan.output_path,
    ]


def build_measurement_command(
    plan: RenderPlan, target: LoudnessTarget, ffmpeg: str = "ffmpeg"
) -> list[str]:
    source = source_inputs(plan)
    graph, _, audio = build_filter_graph(plan, audio_only=True, independent_inputs=True)
    graph = (
        f"{graph};{audio}loudnorm=I={target.integrated_lufs}:TP={target.true_peak_db}:"
        f"LRA={target.loudness_range}:print_format=json[ameasure]"
    )
    return [
        ffmpeg, "-hide_banner", "-nostats", *source, *music_inputs(plan),
        "-filter_complex", graph, "-map", "[ameasure]", "-f", "null", "-",
    ]


def parse_loudness_measurement(stderr: str) -> LoudnessMeasurement:
    start = stderr.rfind("{")
    end = stderr.rfind("}")
    if start < 0 or end <= start:
        raise RenderError("FFmpeg 라우드니스 측정 결과를 찾을 수 없습니다.")
    try:
        payload = json.loads(stderr[start:end + 1])
        return LoudnessMeasurement(
            input_i=float(payload["input_i"]), input_tp=float(payload["input_tp"]),
            input_lra=float(payload["input_lra"]), input_thresh=float(payload["input_thresh"]),
            target_offset=float(payload["target_offset"]),
        )
    except (KeyError, TypeError, ValueError, json.JSONDecodeError) as error:
        raise RenderError(f"라우드니스 측정 결과가 올바르지 않습니다: {error}") from error


def verify_rendered_media(plan, runner):
    ffprobe = find_tool('ffprobe')
    if not ffprobe:
        raise RenderError('출력 영상 검증에 필요한 ffprobe가 없습니다.')
    result = runner([ffprobe, '-v', 'error', '-show_entries',
                     'format=duration:stream=codec_type,codec_name,profile,sample_rate,time_base,nb_frames,duration_ts', '-of', 'json', plan.output_path],
                    capture_output=True, text=True, encoding='utf-8', errors='replace', check=False)
    try:
        media = json.loads(result.stdout)
        kinds = {s['codec_type'] for s in media['streams']}
        duration = float(media['format']['duration'])
        if result.returncode or not {'video', 'audio'} <= kinds or not math.isfinite(duration) or duration <= 0:
            raise ValueError('missing streams')
    except (ValueError, KeyError, TypeError) as exc:
        raise RenderError('출력 영상의 영상·오디오 트랙 검증에 실패했습니다. 저장 완료로 처리하지 않습니다.') from exc
    packets = runner([ffprobe, '-v', 'error', '-select_streams', 'a:0', '-show_packets',
                      '-show_entries', 'packet=pts', '-of', 'json', plan.output_path],
                     capture_output=True, text=True, encoding='utf-8', errors='replace', check=False)
    try:
        if packets.returncode:
            raise ValueError('오디오 시간표를 읽지 못했습니다.')
        audio = next(s for s in media['streams'] if s['codec_type'] == 'audio')
        media['audio_clock'] = verify_audio_clock(audio, json.loads(packets.stdout)['packets'])
    except (ValueError, KeyError, TypeError, ZeroDivisionError) as exc:
        raise RenderError(f'출력 영상의 오디오 재생 시간 검증에 실패했습니다. 저장 완료로 처리하지 않습니다. {exc}') from exc
    clock = frame_clock(plan)
    if clock:
        rate, counts = clock
        expected_frames = sum(counts)
        try:
            video = next(s for s in media['streams'] if s['codec_type'] == 'video')
            actual_frames = int(video['nb_frames'])
            tick = Fraction(video['time_base'])
            actual_duration = int(video['duration_ts']) * tick
            expected_duration = Fraction(expected_frames, 1) / rate
            # MP4 stores stream duration in integer time-base ticks. This is a
            # container rounding bound, not a guessed perceptual tolerance.
            if (tick <= 0 or actual_frames != expected_frames
                    or abs(actual_duration - expected_duration) > tick):
                raise ValueError(f'계획 {expected_frames}프레임, 출력 {actual_frames}프레임')
        except (ValueError, KeyError, TypeError, ZeroDivisionError) as exc:
            raise RenderError(f'출력 영상 프레임·길이가 편집 계획과 일치하지 않습니다. 저장 완료로 처리하지 않습니다. {exc}') from exc
        media['video_clock'] = {'frames': actual_frames, 'expected_frames': expected_frames,
                                'duration_sec': float(actual_duration), 'verified': True}
        ranges, cursor = [], 0
        for cut, count in zip(validate_plan(plan), counts):
            ranges.append({**{k:cut.get(k) for k in ('scene_role','pacing_mode','sequence_order',
                                                     'source_start_sec','source_end_sec')},
                           'output_start_sec':float(cursor/rate), 'output_end_sec':float((cursor+count)/rate)})
            cursor += count
        media['edit_clock'] = {'ranges':ranges, 'duration_sec':float(actual_duration)}
    return media


_FILTER_CACHE: dict[tuple[str, str], bool] = {}


def has_filter(ffmpeg: str, name: str, runner: Callable = subprocess.run) -> bool:
    """Whether this FFmpeg build provides a filter (cached per executable)."""
    key = (str(ffmpeg), name)
    if runner is subprocess.run and key in _FILTER_CACHE:
        return _FILTER_CACHE[key]
    try:
        listing = runner([ffmpeg, '-hide_banner', '-filters'], capture_output=True, text=True,
                         encoding='utf-8', errors='replace', timeout=30, check=False)
        found = getattr(listing, 'returncode', 1) == 0 and any(
            line.split()[1:2] == [name] for line in (getattr(listing, 'stdout', '') or '').splitlines() if line.strip())
    except (OSError, subprocess.SubprocessError):
        found = False
    if runner is subprocess.run:
        _FILTER_CACHE[key] = found
    return found


def render(
    plan: RenderPlan,
    runner: Callable = subprocess.run,
    loudness_target: LoudnessTarget | None = None,
) -> dict:
    ffmpeg = find_tool("ffmpeg")
    if not ffmpeg:
        raise RenderError("ffmpeg가 설치되어 있지 않습니다.")
    if any(playback_rate(cut) != 1 for cut in plan.cuts) and has_filter(ffmpeg, 'rubberband', runner):
        plan = replace(plan, audio_stretch='rubberband')
    if plan.frame_rate is None or (plan.cross_transitions and plan.source_duration_sec is None):
        from .media import probe_media
        probed = probe_media(plan.input_path, runner=runner)
        plan = replace(plan, frame_rate=plan.frame_rate if plan.frame_rate is not None else probed.frame_rate,
                       source_duration_sec=(plan.source_duration_sec if plan.source_duration_sec is not None
                                            else getattr(probed, 'duration_sec', None)))
    output = Path(plan.output_path).expanduser()
    # Resolve the directory, but do not follow an existing destination symlink
    # when the caller requires a new file. Even a dangling link occupies the
    # selected name and must not redirect the completed video elsewhere.
    output = output.parent.resolve() / output.name if plan.no_overwrite else output.resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    if plan.no_overwrite and os.path.lexists(output):
        raise RenderError('같은 이름의 파일이 이미 있어 새 영상을 저장하지 않았습니다. 기존 파일은 유지됩니다.')
    plan, motion_report = prepare_motion_repair(plan, ffmpeg, runner)
    target = loudness_target or LoudnessTarget()
    measurement_command = build_measurement_command(plan, target, ffmpeg)
    measurement_result = runner(measurement_command, capture_output=True, text=True, encoding='utf-8', errors='replace', check=False)
    if measurement_result.returncode:
        raise RenderError(measurement_result.stderr[-4000:] or "라우드니스 1차 측정에 실패했습니다.")
    measurement = parse_loudness_measurement(measurement_result.stderr)
    silent = measurement.input_i == -math.inf and measurement.input_tp == -math.inf
    if not silent and not all(math.isfinite(value) for value in measurement.__dict__.values()):
        raise RenderError('음량 측정값이 유효하지 않습니다. 오디오 트랙을 확인하세요.')
    # Encode beside the destination, then publish only the verified file. A failed
    # render must not destroy a previous output or leave a partial MP4 as the result.
    descriptor, temporary = tempfile.mkstemp(prefix='.aicut-render-', suffix=output.suffix or '.mp4', dir=output.parent)
    os.close(descriptor)
    staged = Path(temporary)
    try:
        staged_plan = replace(plan, output_path=str(staged))
        command = build_render_command(staged_plan, ffmpeg, target, None if silent else measurement)
        result = runner(command, capture_output=True, text=True, encoding='utf-8', errors='replace', check=False)
        if result.returncode:
            raise RenderError(result.stderr[-4000:] or "FFmpeg 렌더링에 실패했습니다.")
        if not staged.is_file() or staged.stat().st_size == 0:
            raise RenderError('렌더링된 영상 파일이 비어 있습니다. 저장 완료로 처리하지 않습니다.')
        verified_media = verify_rendered_media(staged_plan, runner)
        if verified_media.get('edit_clock'):
            stat = staged.stat()
            verified_media['edit_clock']['file_identity'] = {'size_bytes':stat.st_size,'modified_ns':stat.st_mtime_ns}
        if plan.no_overwrite:
            # Windows rename refuses an existing destination. On POSIX, link
            # creates the name exclusively; rename would overwrite it. A
            # preflight check or os.replace cannot protect a file created by
            # another process while the render was running.
            try:
                if os.name == 'nt':
                    os.rename(staged, output)
                else:
                    os.link(staged, output)
            except FileExistsError as error:
                raise RenderError('저장 중 같은 이름의 파일이 생겨 새 영상을 저장하지 않았습니다. 기존 파일은 유지됩니다.') from error
            except OSError as error:
                raise RenderError('기존 파일을 덮지 않고 새 영상을 안전하게 저장할 수 없습니다. 저장 폴더를 확인하세요.') from error
        else:
            os.replace(staged, output)
    finally:
        staged.unlink(missing_ok=True)
    return {
        "verified_media": verified_media,
        "motion_repair": motion_report,
        "output_path": str(output), "command": command, "measurement_command": measurement_command,
        "loudness_measurement": {key: value if math.isfinite(value) else None for key, value in measurement.__dict__.items()},
        "normalization": "skipped_silent_audio" if silent else "two_pass",
        "cut_count": len(validate_plan(plan)),
    }


def export_plan(plan: RenderPlan, target: LoudnessTarget | None = None) -> str:
    graph, video, audio = build_filter_graph(plan)
    target = target or LoudnessTarget()
    return json.dumps({
        "input_path": plan.input_path, "output_path": plan.output_path,
        "subtitle_path": plan.subtitle_path,
        "audio_mix": plan.audio_mix,
        "ducking": plan.ducking,
        "filter_graph": graph, "video_map": video, "audio_map": audio,
        "loudness_target": target.__dict__,
        "measurement_command": build_measurement_command(plan, target),
        "final_command_requires_measurement": True,
    }, ensure_ascii=False, indent=2)
