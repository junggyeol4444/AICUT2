from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path
import math
import hashlib
import json
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR
from fractions import Fraction
from .timeline_clock import cut_frame_clock
from .visual_effects import output_span, playback_rate


class SubtitleError(ValueError):
    pass


def align_for_subtitles(cuts, transcript, source, configuration, directory, runner):
    """Re-align only speech used by this output; preserve all original STT checkpoints."""
    import json
    from .understanding import validate_transcript_segments
    active = [c for c in cuts if c.get('pacing_mode') != 'CUT']
    segments = [row for row in transcript if any(row['start_sec'] < c['source_end_sec']
                and row['end_sec'] > c['source_start_sec'] for c in active)]
    if not segments:
        return []
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    request, result_path = directory/'request.json', directory/'aligned.json'
    ordered = sorted(transcript, key=lambda row: (row.get('track_index', 0), row['start_sec'], row['end_sec']))
    contexts = []
    for segment in segments:
        same_track = [row for row in ordered if row.get('track_index', 0) == segment.get('track_index', 0)]
        if segment.get('recognition_context_sec'):
            first, last = segment['recognition_context_sec']
            same_track = [row for row in same_track if row['start_sec'] >= first and row['end_sec'] <= last]
        index = same_track.index(segment)
        contexts.append(same_track[max(0, index-1):index+2])
    request.write_text(json.dumps({**configuration, 'source': source, 'segments': segments,
                                  'contexts': contexts}, ensure_ascii=False), encoding='utf-8')
    result_path.unlink(missing_ok=True)
    command = [configuration['python_executable'], '-X', 'utf8', str(Path(__file__).with_name('alignment_worker.py')),
               '--input', str(request), '--output', str(result_path)]
    result = runner(command, capture_output=True, text=True, encoding='utf-8', errors='replace', check=False)
    if result.returncode or not result_path.is_file():
        raise SubtitleError('자막 음성 정렬에 실패했습니다. ' + (result.stderr or '')[-2000:])
    aligned = json.loads(result_path.read_text(encoding='utf-8'))['segments']
    if (len(aligned) != len(segments) or any(
            any(a.get('original_'+k, a.get(k)) != b.get(k) for k in ('start_sec', 'end_sec'))
            or a.get('text') != b.get('text')
            or (not a.get('words') and a.get('timing_basis') != 'asr_fallback') for a, b in zip(aligned, segments))):
        raise SubtitleError('자막 정렬 결과가 기존 대사와 일치하지 않습니다.')
    for row, context in zip(aligned, contexts):
        if row['start_sec'] < min(r['start_sec'] for r in context) or row['end_sec'] > max(r['end_sec'] for r in context):
            raise SubtitleError('정렬 결과가 확인한 앞뒤 음성 구간을 벗어났습니다.')
    validated = validate_transcript_segments(aligned, max(s['end_sec'] for context in contexts for s in context))
    for row, evidence in zip(validated, aligned):
        for key in ('timing_basis', 'alignment_warning', 'alignment_context_sec'):
            if key in evidence:
                row[key] = evidence[key]
    for row, original in zip(validated, segments):
        if original.get('recognition_warning'):
            row['recognition_warning'] = original['recognition_warning']
    return validated


# Ways a subtitle event can come on screen (AssStyle.animation).
ANIMATIONS = ('none', 'pop', 'slide_up', 'slide_down', 'rotate', 'pop_rotate', 'shake', 'typing')
SHAKE_AXES = ('x', 'y')


@dataclass(frozen=True)
class AssStyle:
    font_name: str
    font_size: int
    primary_color: str
    outline_color: str
    margin_v: int
    alignment: int = 2
    margin_l: int = 40
    margin_r: int = 40
    outline: float = 2
    shadow: float = 0
    bold: bool = False
    fade_in_ms: int = 0
    fade_out_ms: int = 0
    position_x: float | None = None
    position_y: float | None = None
    max_phrase_characters: int = 24
    animation: str = 'none'
    animation_ms: int = 0
    pop_scale_percent: float = 100
    slide_px: float = 0
    # An opaque box behind the text (ASS BorderStyle 3): libass fills it with the outline color,
    # with ``outline`` as the padding.
    box: bool = False
    # Typing entrance: letters appear one by one at this many per second (animation 'typing').
    typing_cps: float = 0
    # Rotate entrance: starts turned by this many degrees (ASS \\frz: positive is anticlockwise) and
    # turns back to level (animation 'rotate'; 'pop_rotate' also grows from pop_scale_percent meanwhile).
    rotate_degrees: float = 0
    # Shake entrance: moves left and right (shake_axis 'x') or up and down ('y') by up to this many
    # pixels, this many times a second, and settles (animation 'shake').
    shake_px: float = 0
    shake_hz: float = 0
    shake_axis: str = 'x'

    @classmethod
    def from_dict(cls, value: dict) -> "AssStyle":
        required = ("font_name", "font_size", "primary_color", "outline_color", "margin_v")
        if any(key not in value for key in required):
            raise SubtitleError("ASS 스타일은 채널 프로파일의 폰트·크기·색상·여백을 모두 지정해야 합니다.")
        size, margin = int(value["font_size"]), int(value["margin_v"])
        if not str(value["font_name"]).strip() or size <= 0 or margin < 0:
            raise SubtitleError("ASS 스타일의 폰트, 크기 또는 여백이 올바르지 않습니다.")
        import re, math
        font=str(value['font_name']).strip()
        if any(c in font for c in ',\n\r{}'): raise SubtitleError('폰트 이름에 제어 문자를 사용할 수 없습니다.')
        for key in ('primary_color','outline_color'):
            if not re.fullmatch(r'&H[0-9A-Fa-f]{8}',str(value[key])): raise SubtitleError('자막 색상은 ASS 색상값이어야 합니다.')
        alignment=int(value.get('alignment',2))
        left,right=int(value.get('margin_l',40)),int(value.get('margin_r',40))
        outline,shadow=float(value.get('outline',2)),float(value.get('shadow',0))
        if alignment not in range(1,10) or min(left,right,outline,shadow)<0 or not all(map(math.isfinite,(outline,shadow))):
            raise SubtitleError('자막 위치·외곽선·그림자 설정이 올바르지 않습니다.')
        fade_in,fade_out=int(value.get('fade_in_ms',0)),int(value.get('fade_out_ms',0))
        if min(fade_in,fade_out)<0: raise SubtitleError('자막 페이드 시간은 음수일 수 없습니다.')
        phrase_limit=value.get('max_phrase_characters',24)
        if type(phrase_limit) is not int or phrase_limit<1:
            raise SubtitleError('자막 한 묶음의 글자 수는 1 이상의 정수여야 합니다.')
        position = (value.get('position_x'), value.get('position_y'))
        if any(v is not None for v in position):
            if any(type(v) not in (int,float) or not math.isfinite(v) or v < 0 for v in position):
                raise SubtitleError('자막의 가로·세로 위치를 모두 유효한 숫자로 입력하세요.')
            for coordinate, dimension in zip(position, ('reference_width','reference_height')):
                if dimension in value and coordinate > float(value[dimension]):
                    raise SubtitleError('자막 위치가 기준 화면 범위를 벗어났습니다.')
        animation = value.get('animation', 'none')
        if animation not in ANIMATIONS:
            raise SubtitleError('자막 등장 효과는 없음·팝·아래에서 올라오기·위에서 내려오기·회전·커지며 회전·흔들림·타자 중에서 선택하세요.')
        typing_cps = value.get('typing_cps', 0)
        if type(typing_cps) not in (int, float) or not math.isfinite(typing_cps) or not 0 <= typing_cps <= 60:
            raise SubtitleError('타자 효과의 초당 글자 수는 0~60 사이여야 합니다.')
        if animation == 'typing' and typing_cps <= 0:
            raise SubtitleError('타자 효과에는 초당 글자 수가 필요합니다.')
        animation_ms = value.get('animation_ms', 0)
        scale_from = value.get('pop_scale_percent', 100)
        slide = value.get('slide_px', 0)
        if (type(animation_ms) is not int or animation_ms < 0 or type(scale_from) not in (int, float)
                or not math.isfinite(scale_from) or not 1 <= scale_from <= 400
                or type(slide) not in (int, float) or not math.isfinite(slide) or slide < 0):
            raise SubtitleError('자막 등장 효과의 시간·크기·이동 거리가 올바르지 않습니다.')
        if animation not in ('none', 'typing') and animation_ms == 0:
            raise SubtitleError('자막 등장 효과에는 0보다 긴 시간이 필요합니다.')
        if animation in ('slide_up', 'slide_down') and (position[0] is None or slide <= 0):
            raise SubtitleError('올라오거나 내려오는 자막에는 자막 위치와 이동 거리가 필요합니다.')
        rotate = value.get('rotate_degrees', 0)
        shake, shake_hz = value.get('shake_px', 0), value.get('shake_hz', 0)
        if (type(rotate) not in (int, float) or not math.isfinite(rotate) or not -180 <= rotate <= 180
                or type(shake) not in (int, float) or not math.isfinite(shake) or shake < 0
                or type(shake_hz) not in (int, float) or not math.isfinite(shake_hz) or not 0 <= shake_hz <= 30):
            raise SubtitleError('자막 회전 각도(-180~180도) 또는 흔들림 폭·빠르기(초당 0~30번)가 올바르지 않습니다.')
        if animation in ('rotate', 'pop_rotate') and (position[0] is None or not rotate):
            raise SubtitleError('회전하며 나오는 자막에는 자막 위치와 0이 아닌 시작 각도가 필요합니다.')
        if animation == 'pop_rotate' and scale_from == 100:
            raise SubtitleError('커지며 회전하는 자막에는 100%가 아닌 시작 크기가 필요합니다.')
        shake_axis = value.get('shake_axis', 'x')
        if shake_axis not in SHAKE_AXES:
            raise SubtitleError('자막 흔들림 방향은 좌우(x) 또는 위아래(y)여야 합니다.')
        if animation == 'shake' and (position[0] is None or shake <= 0 or shake_hz <= 0):
            raise SubtitleError('흔들리며 나오는 자막에는 자막 위치와 흔들림 폭·빠르기가 필요합니다.')
        if type(value.get('box', False)) is not bool:
            raise SubtitleError('자막 상자 사용 여부가 올바르지 않습니다.')
        return cls(font,size,str(value['primary_color']),str(value['outline_color']),margin,
                   alignment,left,right,outline,shadow,bool(value.get('bold',False)),fade_in,fade_out,*position,
                   max_phrase_characters=phrase_limit, animation=animation, animation_ms=animation_ms,
                   pop_scale_percent=float(scale_from), slide_px=float(slide), box=bool(value.get('box', False)),
                   typing_cps=float(typing_cps), rotate_degrees=float(rotate), shake_px=float(shake),
                   shake_hz=float(shake_hz), shake_axis=shake_axis)


def _centiseconds(seconds: float, *, start: bool = False) -> int:
    # Timeline subtraction and CTC stride arithmetic leave binary-float noise
    # around exact centiseconds. Normalize at nanosecond precision before the
    # directed rounding; real sub-centisecond onsets still round inward.
    precise = Decimal(str(seconds)).quantize(Decimal('0.000000001'))
    return int((precise * 100).to_integral_value(
        rounding=ROUND_CEILING if start else ROUND_FLOOR))


def _time(seconds: float, *, start: bool = False) -> str:
    # ASS stores centiseconds. Keep the serialized cue inside its measured interval.
    centiseconds = _centiseconds(seconds, start=start)
    hours, remainder = divmod(centiseconds, 360000)
    minutes, remainder = divmod(remainder, 6000)
    secs, fraction = divmod(remainder, 100)
    return f"{hours}:{minutes:02d}:{secs:02d}.{fraction:02d}"


def _spoken_cues(segment, cut_start, cut_end, max_phrase_characters=24):
    """Reveal measured words at their onset; never show the rest of a sentence early."""
    words = segment.get('words') or []
    if not words:
        return [{'start_sec': segment['start_sec'], 'end_sec': segment['end_sec'],
                 'text': segment.get('text', ''), 'timing_basis': 'segment_only'}]
    valid = []
    sentence, cursor = str(segment.get('text', '')), 0
    for word in words:
        try:
            start, end = float(word['start_sec']), float(word['end_sec'])
        except (KeyError, TypeError, ValueError) as exc:
            raise SubtitleError('단어별 자막 시간이 올바르지 않습니다.') from exc
        if not math.isfinite(start) or not math.isfinite(end) or end < start:
            raise SubtitleError('단어별 자막 시간이 올바르지 않습니다.')
        text = str(word.get('word', '')).strip()
        # Whisper/WhisperX can split a Korean word into multiple timed pieces.
        # Recover only spacing from the sentence, never untimed missing speech.
        position = sentence.find(text, cursor) if text else -1
        separator = ' '
        if position >= 0:
            between = sentence[cursor:position]
            if not between:
                separator = ''
            elif between.isspace():
                separator = ' '
            cursor = position + len(text)
        if text and end > start and start < cut_end and end > cut_start:
            # A word already being spoken at the cut must remain visible.
            # Exclude earlier completed words, but clip this overlapping word.
            valid.append((max(start, cut_start), min(end, cut_end), (separator, text)))
    valid.sort(key=lambda w: w[0])
    groups = []
    for start, end, text in valid:
        if groups and groups[-1][0] == start:
            groups[-1][1] = max(groups[-1][1], end)
            groups[-1][2].append(text)
        else:
            groups.append([start, end, [text]])
    prefix, cues, layout_group = '', [], 0
    for i, (start, end, texts) in enumerate(groups):
        # CTC emits narrow acoustic peaks, not readable display durations. Keep
        # already spoken words visible until the next onset in this utterance.
        # Reset by layout width, not every small gap between acoustic peaks.
        incoming = ''.join(separator+text for separator, text in texts)
        if prefix and len(prefix) + len(incoming) > max_phrase_characters:
            prefix = ''
            layout_group += 1
        for separator, text in texts:
            prefix += (separator if prefix else '') + text
        finish = min(cut_end, groups[i+1][0]) if i+1 < len(groups) else end
        if i+1 == len(groups) and segment.get('timing_basis') in ('offline_ctc_alignment', 'partial_ctc_alignment'):
            # A CTC peak marks a sound, not a readable display duration. Retain
            # the already-spoken final phrase within its existing utterance;
            # do not invent a global delay or show the next phrase early.
            finish = min(cut_end, max(end, float(segment['end_sec'])))
        if finish > start:
            cues.append({'start_sec': start, 'end_sec': finish, 'text': prefix,
                         'timing_basis': 'word_onset', '_layout_group': layout_group})
    # Reserve the final line width so earlier words don't jump sideways every
    # time a new word appears. The reserved suffix is fully transparent in ASS.
    layouts = {cue['_layout_group']: cue['text'] for cue in cues}
    for cue in cues:
        cue['layout_text'] = layouts[cue.pop('_layout_group')]
    return cues


def phrase_onset_sec(segment, phrase, cut_start, cut_end, max_phrase_characters=24):
    """Source second at which ``phrase`` of ``segment`` starts to show in this cut's word-by-word subtitle
    (the moment its emphasis colour appears), or None when no displayed line holds the whole phrase."""
    phrase = str(phrase or '').strip()
    if not phrase:
        return None
    for cue in _spoken_cues(segment, cut_start, cut_end, max_phrase_characters):
        layout = str(cue.get('layout_text', cue['text'])).strip()
        text = str(cue['text']).strip()
        at = layout.find(phrase)
        # Same rule as the rendered line: the phrase is marked in the reserved layout and
        # shows once its first character is among the words already spoken.
        if at >= 0 and layout.startswith(text) and len(text) > at:
            return max(float(cue['start_sec']), float(segment['start_sec']), float(cut_start))
    return None


def default_subtitle_style(height=1080):
    """Readable presentation preset; not a learned timing/quality threshold."""
    return {'font_name': 'Malgun Gothic', 'font_size': round(height * .056),
            'primary_color': '&H00FFFFFF', 'outline_color': '&H00000000',
            'margin_v': round(height * .15), 'margin_l': round(height * .09),
            'margin_r': round(height * .09), 'outline': height / 270,
            'shadow': height / 1080, 'bold': True}


def scale_subtitle_style(style, width, height):
    """Keep a reviewed caption design proportional across output resolutions."""
    if 'reference_width' not in style and 'reference_height' not in style:
        return dict(style)
    dimensions = [style.get('reference_width'), style.get('reference_height'), width, height]
    if any(type(v) not in (int, float) or not math.isfinite(v) or v <= 0 for v in dimensions):
        raise SubtitleError('자막 기준 해상도와 출력 해상도는 양수여야 합니다.')
    if style.get('position_x') is not None or style.get('position_y') is not None:
        AssStyle.from_dict(style)
    x, y = width / style['reference_width'], height / style['reference_height']
    result = dict(style)
    for key, ratio in [('font_size', y), ('margin_v', y), ('margin_l', x), ('margin_r', x),
                       ('position_x', x), ('position_y', y)]:
        if key in result and result[key] is not None:
            result[key] = round(float(result[key]) * ratio)
    result['font_size'] = max(1, result['font_size'])
    for key in ('outline', 'shadow'):
        if key in result:
            result[key] = float(result[key]) * y
    if 'slide_px' in result:
        result['slide_px'] = float(result['slide_px']) * y
    if 'shake_px' in result:
        result['shake_px'] = float(result['shake_px']) * (y if result.get('shake_axis') == 'y' else x)
    result.update(reference_width=width, reference_height=height)
    return result


def build_output_cues(cuts: list[dict], transcript: list[dict], *, frame_rate=None, max_phrase_characters=24) -> tuple[list[dict], float]:
    """Map source-timeline transcript segments onto a non-linear output timeline."""
    cues: list[dict] = []
    if type(max_phrase_characters) is not int or max_phrase_characters<1:
        raise SubtitleError('자막 한 묶음의 글자 수는 1 이상의 정수여야 합니다.')
    output_offset = 0.0
    ordered_cuts = sorted(cuts, key=lambda item: int(item["sequence_order"]))
    try:
        clock = cut_frame_clock(ordered_cuts, frame_rate)
    except ValueError as error:
        raise SubtitleError(str(error)) from error
    active_index, total_frames = 0, 0
    ordered_transcript = sorted(
        transcript, key=lambda item: (float(item["start_sec"]), int(item.get("track_index", 0))),
    )
    for cut in ordered_cuts:
        if cut.get("pacing_mode") == "CUT":
            continue
        cut_start, cut_end = float(cut["source_start_sec"]), float(cut["source_end_sec"])
        if not all(map(math.isfinite, (cut_start, cut_end))) or cut_start < 0 or cut_end <= cut_start:
            raise SubtitleError("자막을 배치할 컷의 원본 시간 범위가 올바르지 않습니다.")
        rate = playback_rate(cut)
        output_cut_duration = float(Fraction(clock[1][active_index], 1)/clock[0]) if clock else output_span(cut)
        output_cut_end = float(Fraction(total_frames+clock[1][active_index], 1)/clock[0]) if clock else output_offset+output_cut_duration
        for segment in ordered_transcript:
            segment_start = float(segment["start_sec"])
            segment_end = float(segment["end_sec"])
            if not all(map(math.isfinite, (segment_start, segment_end))) or segment_start < 0 or segment_end <= segment_start:
                raise SubtitleError("대사의 원본 시간 범위가 올바르지 않습니다.")
            overlap_start, overlap_end = max(cut_start, segment_start), min(cut_end, segment_end)
            if overlap_end <= overlap_start:
                continue
            for spoken in _spoken_cues(segment, cut_start, cut_end,max_phrase_characters):
                start, end = max(overlap_start, spoken['start_sec']), min(overlap_end, spoken['end_sec'])
                # A slowed cut plays its source words later; map through the rate.
                end = min(end, cut_start+output_cut_duration*rate)
                text = str(spoken['text']).strip()
                if not text or end <= start:
                    continue
                cues.append({
                    "start_sec": output_offset + (start - cut_start) / rate,
                    "end_sec": min(output_cut_end, output_offset + (end - cut_start) / rate),
                    "speaker_tag": segment.get("speaker_tag", "UNKNOWN"),
                    "text": text, "timing_basis": spoken['timing_basis'],
                    "layout_text": spoken.get('layout_text', text),
                    "source_start_sec": start, "source_end_sec": end,
                    "cut_id": cut.get("cut_id", cut["sequence_order"]),
                    **({'scene_role': cut['scene_role']} if isinstance(cut.get('scene_role'), str) else {}),
                })
        if clock:
            total_frames += clock[1][active_index]
            output_offset = float(Fraction(total_frames, 1)/clock[0])
        else:
            output_offset += output_span(cut)
        active_index += 1
    cues.sort(key=lambda item: (item["start_sec"], item["end_sec"]))
    return cues, output_offset


def screen_caption_cues(cuts: list[dict], items: list[dict], duration_sec: float, *, frame_rate=None) -> list[dict]:
    """Planned reaction/explanation captions on the output timeline.

    Each item starts at its source moment inside a retained cut and stays ``duration_sec``, but not
    past that cut's end (the next cut is another moment); shorter than 0.3 s is dropped."""
    ordered = sorted(cuts, key=lambda item: int(item['sequence_order']))
    try:
        clock = cut_frame_clock(ordered, frame_rate)
    except ValueError as error:
        raise SubtitleError(str(error)) from error
    placed, offset, total_frames, active = [], 0.0, 0, 0
    for cut in ordered:
        if cut.get('pacing_mode') == 'CUT':
            continue
        start, end, rate = float(cut['source_start_sec']), float(cut['source_end_sec']), playback_rate(cut)
        length = float(Fraction(clock[1][active], 1) / clock[0]) if clock else output_span(cut)
        for item in items:
            moment = float(item['source_start_sec'])
            if start <= moment < end:
                first = offset + (moment - start) / rate
                last = min(first + float(duration_sec), offset + length)
                if last - first >= 0.3:
                    placed.append({'start_sec': round(first, 3), 'end_sec': round(last, 3), 'text': str(item['text']),
                                   'kind': item.get('kind')})
        if clock:
            total_frames += clock[1][active]
            offset = float(Fraction(total_frames, 1) / clock[0])
        else:
            offset += length
        active += 1
    return sorted(placed, key=lambda cue: cue['start_sec'])


def _entrance_tags(style, length_ms):
    """Override tags that make one whole event enter like ``style`` (pop, slide-up or fade-in; typing is
    in the text itself, typed_text)."""
    tags, moved = '', False
    if style.fade_in_ms or style.fade_out_ms:
        scale = min(1.0, length_ms / max(1, style.fade_in_ms + style.fade_out_ms))
        tags += r'{\fad(' + f'{round(style.fade_in_ms * scale)},{round(style.fade_out_ms * scale)}' + ')}'
    if style.animation == 'pop':
        tags += (r'{\fscx' + f'{style.pop_scale_percent:.4g}' + r'\fscy' + f'{style.pop_scale_percent:.4g}'
                 + r'\t(0,' + f'{style.animation_ms}' + r',\fscx100\fscy100)}')
    elif style.animation in ('slide_up', 'slide_down'):
        below = style.slide_px if style.animation == 'slide_up' else -style.slide_px
        tags += (r'{\move(' + f'{style.position_x:g},{style.position_y + below:.4g},{style.position_x:g},'
                 f'{style.position_y:g},0,{style.animation_ms}' + ')}')
        moved = True
    elif style.animation == 'rotate':
        tags += _rotate_tags(style, style.rotate_degrees, style.animation_ms)
    elif style.animation == 'pop_rotate':
        tags += _rotate_tags(style, style.rotate_degrees, style.animation_ms, style.pop_scale_percent)
    if style.position_x is not None and not moved:
        tags += r'{\pos(' + f'{style.position_x:g},{style.position_y:g}' + ')}'
    return tags


def _rotate_tags(style, angle, remaining_ms, scale=None):
    """Turn the event from ``angle`` degrees back to level over ``remaining_ms``, about the middle of
    its text (the anchor point of a bottom-aligned line is the bottom of its letters); with ``scale``
    (percent) it also grows from that size to full size meanwhile."""
    row = (style.alignment - 1) // 3          # 0 bottom, 1 middle, 2 top
    centre_y = style.position_y + (-0.5, 0, 0.5)[row] * style.font_size
    size = '' if scale is None else r'\fscx' + f'{scale:.4g}' + r'\fscy' + f'{scale:.4g}'
    grow = '' if scale is None else r'\fscx100\fscy100'
    return (r'{\org(' + f'{style.position_x:g},{centre_y:.4g}' + r')' + size + r'\frz' + f'{angle:.4g}'
            + r'\t(0,' + f'{remaining_ms}' + r',' + grow + r'\frz0)}')


def shake_offset(style, at_ms):
    """Offset (sideways, or up and down for shake_axis 'y') of a shaking entrance ``at_ms`` after it starts: a zigzag between the turning
    points every half swing, from ``shake_px`` to one side down to none at ``animation_ms``."""
    if at_ms >= style.animation_ms:
        return 0.0
    half = 500.0 / style.shake_hz
    turn = int(at_ms // half)

    def point(index):
        moment = min(style.animation_ms, index * half)
        size = style.shake_px * (1 - moment / style.animation_ms)
        return moment, size * (1 if index % 2 == 0 else -1)
    (t0, x0), (t1, x1) = point(turn), point(turn + 1)
    return x0 + (x1 - x0) * ((at_ms - t0) / (t1 - t0) if t1 > t0 else 1.0)


def shake_pieces(style, elapsed_ms, length_ticks):
    """A shaking entrance cut into ASS events, each moving in a straight line between two turning
    points (one ``\\move`` per event): [(first tick, last tick, override tags)] relative to the event's
    own start, ``elapsed_ms`` into the shake. After the shake the text holds its place."""
    half = 500.0 / style.shake_hz
    marks, index = set(), 0
    while index * half < style.animation_ms:
        marks.add(index * half)
        index += 1
    marks.add(float(style.animation_ms))
    ticks = sorted({0, length_ticks} | {round((moment - elapsed_ms) / 10) for moment in marks
                                        if 0 < round((moment - elapsed_ms) / 10) < length_ticks})
    pieces = []
    for first, last in zip(ticks, ticks[1:]):
        start_ms, end_ms = elapsed_ms + first * 10, elapsed_ms + last * 10
        if start_ms >= style.animation_ms:
            tags = r'{\pos(' + f'{style.position_x:g},{style.position_y:g}' + ')}'
        else:
            first_offset = shake_offset(style, start_ms)
            last_offset = shake_offset(style, min(end_ms, style.animation_ms))
            duration = round(min(end_ms, style.animation_ms) - start_ms)
            if style.shake_axis == 'y':
                tags = (r'{\move(' + f'{style.position_x:g},{style.position_y + first_offset:.4g},{style.position_x:g},'
                        f'{style.position_y + last_offset:.4g},0,{duration}' + ')}')
            else:
                tags = (r'{\move(' + f'{style.position_x + first_offset:.4g},{style.position_y:g},'
                        f'{style.position_x + last_offset:.4g},{style.position_y:g},0,{duration}' + ')}')
        if pieces and pieces[-1][2] == tags and tags.startswith(r'{\pos'):
            pieces[-1] = (pieces[-1][0], last, tags)
        else:
            pieces.append((first, last, tags))
    return pieces


TYPING_SHARE = 0.7   # a typed event shows its whole text by this share of its time on screen


def typed_text(markup, skip, cps, length_ms):
    """``markup`` with each visible letter after the first ``skip`` hidden until its turn (typing).

    Override blocks and the \\N, \\n and \\h escapes stay as they are. A block that hides the rest of the
    text (the part of a phrase not spoken yet) ends the typing: what follows stays hidden. Letters come
    every 1/``cps`` seconds, faster when that would not finish within TYPING_SHARE of ``length_ms``."""
    tokens, position = [], 0
    while position < len(markup):
        if markup[position] == '{' and '}' in markup[position:]:
            end = markup.index('}', position) + 1
            tokens.append(('block', markup[position:end]))
            position = end
        elif markup[position] == '\\' and position + 1 < len(markup) and markup[position + 1] in 'Nnh':
            tokens.append(('escape', markup[position:position + 2]))
            position += 2
        else:
            tokens.append(('letter', markup[position]))
            position += 1
    letters, seen = [], 0
    for index, (kind, value) in enumerate(tokens):
        if kind == 'block' and '\\alpha&HFF&' in value:
            break
        if kind == 'letter' and not value.isspace():
            if seen >= skip:
                letters.append(index)
            seen += 1
    if not letters:
        return markup
    step = 1000.0 / cps
    if step * len(letters) > TYPING_SHARE * length_ms:
        step = TYPING_SHARE * length_ms / len(letters)
    turns = {index: round(order * step) for order, index in enumerate(letters)}
    return ''.join((r'{\alpha&HFF&\t(' + f'{turns[index]},{turns[index] + 1}' + r',\alpha&H00&)}' + value)
                   if index in turns else value for index, (kind, value) in enumerate(tokens))


def _caption_band(alignment):
    return 'bottom' if alignment <= 3 else 'middle' if alignment <= 6 else 'top'


def clear_of_speech(screen: AssStyle, speech: AssStyle, width: int, height: int) -> AssStyle:
    """Screen captions anchored on the same edge as the speech captions sit just past them, not on them.

    Distances run from the shared edge (upward from the middle for centred captions); a caption covers
    edge..edge+block, or edge±block/2 when centred. The speech block has as many lines as its longest
    phrase wraps to (Korean glyphs are about as wide as the font size). Left vs right never overlap."""
    band, side = _caption_band(screen.alignment), {1: 'left', 4: 'left', 7: 'left', 3: 'right', 6: 'right', 9: 'right'}
    if band != _caption_band(speech.alignment) or {side.get(screen.alignment), side.get(speech.alignment)} == {'left', 'right'}:
        return screen
    centred = band == 'middle'

    def edge(style):
        if style.position_y is not None:
            return {'bottom': height - style.position_y, 'top': style.position_y, 'middle': height / 2 - style.position_y}[band]
        return 0.0 if centred else float(style.margin_v)

    usable = max(1, width - speech.margin_l - speech.margin_r)
    lines = max(1, min(3, math.ceil(speech.max_phrase_characters * speech.font_size / usable)))
    speech_block = lines * speech.font_size * 1.2 + 2 * speech.outline
    screen_block = screen.font_size * 1.2 + 2 * screen.outline
    gap = 0.25 * screen.font_size
    speech_low = edge(speech) - (speech_block / 2 if centred else 0)
    screen_low = edge(screen) - (screen_block / 2 if centred else 0)
    if screen_low >= speech_low + speech_block + gap or screen_low + screen_block + gap <= speech_low:
        return screen
    moved = speech_low + speech_block + gap + (screen_block / 2 if centred else 0)
    moved = min(moved, (height - screen_block) / 2 if centred else height - screen_block)
    if screen.position_y is not None:
        return replace(screen, position_y=round({'bottom': height - moved, 'top': moved, 'middle': height / 2 - moved}[band]))
    if not centred:
        return replace(screen, margin_v=round(moved))
    x = {'left': screen.margin_l, 'right': width - screen.margin_r}.get(side.get(screen.alignment), width / 2)
    return replace(screen, position_x=round(x), position_y=round(height / 2 - moved))


def _continues_phrase(cue, following):
    return (bool(cue.get('layout_text'))
            and cue['layout_text'] == following.get('layout_text')
            and cue.get('cut_id') == following.get('cut_id')
            and cue.get('speaker_tag') == following.get('speaker_tag')
            and str(following.get('text','')).startswith(str(cue.get('text','')))
            and Decimal(str(cue['end_sec'])).quantize(Decimal('0.000000001'))
                == Decimal(str(following['start_sec'])).quantize(Decimal('0.000000001')))


def _phrase_groups(cues):
    groups = []
    first = 0
    for index, cue in enumerate(cues):
        if index + 1 < len(cues) and _continues_phrase(cue, cues[index + 1]):
            continue
        groups.append((first, index))
        first = index + 1
    return groups


def _dialogue_ticks(cues, index):
    cue = cues[index]
    following = cues[index + 1] if index + 1 < len(cues) else None
    continuation = following is not None and _continues_phrase(cue, following)
    start = _centiseconds(float(cue['start_sec']), start=True)
    end = _centiseconds(float(cue['end_sec']), start=continuation)
    if continuation:
        end = min(end, _centiseconds(float(following['end_sec'])))
    return start, end


def _displayed_phrase_groups(cues):
    # ASS cannot display a dialogue shorter than one serialized tick.
    return [(first, last) for first, last in _phrase_groups(cues)
            if any(end > start for start, end in
                   (_dialogue_ticks(cues, i) for i in range(first, last + 1)))]


def subtitle_phrase_input(cues):
    """Describe consecutive growing-word cues as stable, independent phrases."""
    if not isinstance(cues, list) or any(not isinstance(cue, dict) for cue in cues):
        raise SubtitleError('자막 구절 목록이 올바르지 않습니다.')
    previous_start = -1.0
    for cue in cues:
        try:
            start, end = float(cue['start_sec']), float(cue['end_sec'])
        except (KeyError, TypeError, ValueError, OverflowError) as error:
            raise SubtitleError('자막 구절 시각이 올바르지 않습니다.') from error
        if (not all(map(math.isfinite, (start, end))) or start < 0 or end <= start or start < previous_start
                or not str(cue.get('text', '')).strip()):
            raise SubtitleError('자막 구절은 시작 시간 순서와 유효한 대사가 필요합니다.')
        previous_start = start
    result = []
    fields = ('start_sec', 'end_sec', 'source_start_sec', 'source_end_sec', 'text',
              'layout_text', 'speaker_tag', 'cut_id')
    for ordinal, (first, last) in enumerate(_displayed_phrase_groups(cues)):
        # Include each cue and occurrence, not just the visible text. A plan
        # prepared before timing, words or cut order changed must not be reused.
        evidence = [{key: cue.get(key) for key in fields} for cue in cues[first:last + 1]]
        try:
            raw = json.dumps([ordinal, evidence], sort_keys=True, ensure_ascii=False,
                             allow_nan=False, separators=(',', ':'))
        except (TypeError, ValueError) as error:
            raise SubtitleError('자막 구절 근거를 확인할 수 없습니다.') from error
        # Layout includes transparent future words. Only lines that survived
        # ASS time quantization are evidence for the styling decision.
        displayed = [(i, start, end) for i in range(first, last + 1)
                     for start, end in [_dialogue_ticks(cues, i)] if end > start]
        first, start_tick, _ = displayed[0]
        last, _, end_tick = displayed[-1]
        phrase = {'phrase_id': 'phrase-' + hashlib.sha256(raw.encode('utf-8')).hexdigest(),
                  'text': str(cues[last]['text']).strip(),
                  'start_sec': start_tick / 100, 'end_sec': end_tick / 100}
        speaker = cues[first].get('speaker_tag')
        if isinstance(speaker, str):
            phrase['speaker_tag'] = speaker
        if isinstance(cues[first].get('scene_role'), str):
            phrase['scene_role'] = cues[first]['scene_role']
        source_start, source_end = cues[first].get('source_start_sec'), cues[last].get('source_end_sec')
        if (type(source_start) in (int, float) and type(source_end) in (int, float)
                and math.isfinite(source_start) and math.isfinite(source_end) and 0 <= source_start < source_end):
            phrase.update(source_start_sec=source_start, source_end_sec=source_end)
        result.append(phrase)
    return result


def _phrase_fade(start, end, phrase_start, phrase_end, fade_in_ms, fade_out_ms):
    """Clip one phrase-wide opacity envelope to an ASS event without restarting it."""
    duration=(phrase_end-phrase_start)*1000
    scale=min(1,duration/(fade_in_ms+fade_out_ms))
    fade_in,fade_out=fade_in_ms*scale,fade_out_ms*scale
    first,last=(start-phrase_start)*1000,(end-phrase_start)*1000
    out_start=duration-fade_out
    def alpha(at):
        if fade_in and at<fade_in:return round(255*(1-max(0,at)/fade_in))
        if fade_out and at>out_start:return round(255*min(1,(at-out_start)/fade_out))
        return 0
    middle=alpha(last) if last<=fade_in else alpha(first) if first>=out_start else 0
    length=round(last-first)
    in_end=max(0,min(length,round(fade_in-first)))
    out_begin=max(in_end,min(length,round(out_start-first)))
    return r'{\fade('+f'{alpha(first)},{middle},{alpha(last)},0,{in_end},{out_begin},{length}' + ')}'


def validate_emphasis(emphasis):
    """Emphasis colour/size chosen by the user and the phrases the planner picked."""
    import re
    if emphasis is None:
        return None
    if not isinstance(emphasis, dict) or set(emphasis) - {'color', 'scale_percent', 'items'}:
        raise SubtitleError('자막 강조 설정이 올바르지 않습니다.')
    color = emphasis.get('color')
    if not isinstance(color, str) or not re.fullmatch(r'#[0-9A-Fa-f]{6}', color):
        raise SubtitleError('자막 강조 색은 #RRGGBB 형식이어야 합니다.')
    scale = emphasis.get('scale_percent', 100)
    if type(scale) not in (int, float) or not math.isfinite(scale) or not 100 <= scale <= 200:
        raise SubtitleError('자막 강조 크기는 100~200%여야 합니다.')
    items = []
    for item in emphasis.get('items', []):
        if (not isinstance(item, dict) or not isinstance(item.get('text'), str) or not item['text'].strip()
                or any(type(item.get(key)) not in (int, float) or not math.isfinite(item[key])
                       for key in ('source_start_sec', 'source_end_sec'))
                or item['source_end_sec'] < item['source_start_sec']):
            raise SubtitleError('자막 강조 구간이 올바르지 않습니다.')
        items.append({'text': item['text'].strip(), 'source_start_sec': float(item['source_start_sec']),
                      'source_end_sec': float(item['source_end_sec'])})
    return {'color': color, 'scale_percent': float(scale), 'items': items}


def _ass_inline_color(value):
    """'#RRGGBB' or '&HAABBGGRR' → inline '&HBBGGRR&'."""
    if value.startswith('#'):
        return f'&H{value[5:7]}{value[3:5]}{value[1:3]}&'.upper()
    return f'&H{value[-6:]}&'.upper()


def emphasized_layout(layout, visible_length, phrases, color, scale, restore_color, *, use_scale=True):
    """Return the line text with emphasis tags; characters after ``visible_length`` stay hidden."""
    marks = [False] * len(layout)
    for phrase in phrases:
        start = layout.find(phrase)
        while start >= 0:
            for index in range(start, start + len(phrase)):
                marks[index] = True
            start = layout.find(phrase, start + len(phrase))
    on = r'{\1c' + color + (r'\fscx' + f'{scale:g}' + r'\fscy' + f'{scale:g}' if use_scale and scale != 100 else '') + '}'
    off = r'{\1c' + restore_color + (r'\fscx100\fscy100' if use_scale and scale != 100 else '') + '}'
    pieces, active = [], False
    for index, char in enumerate(layout):
        if index == visible_length:
            pieces.append(r'{\alpha&HFF&}')
        if marks[index] != active:
            pieces.append(on if marks[index] else off)
            active = marks[index]
        pieces.append(char)
    if active:
        pieces.append(off)
    return ''.join(pieces)


def write_ass_subtitles(
    cues: list[dict], style_profile: dict, output_path: str | Path, duration_sec: float,
    width: int = 1920, height: int = 1080, *, learned_style_plan=None,
    reviewed_subtitle_observations=None, style_profile_is_confirmed=True, emphasis=None, screen_captions=None,
) -> str:
    """Create an ASS file from output-timeline cues and a measured channel style profile.

    ``screen_captions`` ({'style': ..., 'cues': [...]}, from screen_caption_cues) adds learned reaction/
    explanation text in its own style above the speech captions."""
    style = AssStyle.from_dict(scale_subtitle_style(style_profile, width, height))
    emphasis = validate_emphasis(emphasis)
    if style.position_x is not None and (style.position_x > width or style.position_y > height):
        raise SubtitleError('자막 위치가 출력 화면 범위를 벗어났습니다.')
    if not math.isfinite(float(duration_sec)) or float(duration_sec) <= 0:
        raise SubtitleError("자막 영상 길이는 유한한 양수여야 합니다.")
    previous_start = -1.0
    dialogue = []
    for cue in cues:
        start,end=float(cue['start_sec']),float(cue['end_sec'])
        if not all(map(math.isfinite,(start,end))) or start<0 or end<=start or end>float(duration_sec) or start<previous_start:
            raise SubtitleError('자막 큐는 완성본 시간 범위 안에서 시작 시간 순으로 정렬되어야 합니다.')
        previous_start=start
    if type(style_profile_is_confirmed) is not bool:
        raise SubtitleError('사용자가 확인한 자막 설정 여부가 올바르지 않습니다.')
    groups = _phrase_groups(cues)
    cue_styles = [('Default', style) for _ in cues]
    named_styles = [('Default', style)]
    if learned_style_plan is not None and not style_profile_is_confirmed:
        from .learned_subtitle_style import (LearnedSubtitleError, projected_subtitle_style,
                                             validate_subtitle_choices)
        if (not isinstance(learned_style_plan, dict)
                or learned_style_plan.get('mode') not in ('planned', 'default')
                or not isinstance(reviewed_subtitle_observations, list)):
            raise SubtitleError('확인한 자막 관찰과 구절 선택이 필요합니다.')
        phrases = subtitle_phrase_input(cues)
        try:
            choices = validate_subtitle_choices(reviewed_subtitle_observations,
                [phrase['phrase_id'] for phrase in phrases], learned_style_plan.get('choices'))
            observations = {item['id']: item for item in reviewed_subtitle_observations}
            selected = {}
            for (first, last), choice in zip(_displayed_phrase_groups(cues), choices):
                identity = choice['observation_id']
                if identity is None:
                    continue
                if identity not in selected:
                    # Rebuild from explicitly supplied approved evidence, not
                    # from arbitrary numeric values returned by the model.
                    projected = projected_subtitle_style(observations[identity], style_profile, width, height)
                    candidate = AssStyle.from_dict(projected['style'])
                    if candidate.font_name != style.font_name:
                        raise SubtitleError('확인되지 않은 원본 폰트를 사용할 수 없습니다.')
                    name = f'Learned{len(selected) + 1}'
                    selected[identity] = (name, candidate)
                    named_styles.append((name, candidate))
                for member in range(first, last + 1):
                    cue_styles[member] = selected[identity]
        except (LearnedSubtitleError, TypeError, KeyError) as error:
            raise SubtitleError('자막 관찰 계획을 적용할 수 없습니다. 기본 설정을 확인하세요.') from error
    phrase_bounds={}
    phrase_first = {member: first for first, last in groups for member in range(first, last + 1)}
    if any(value.fade_in_ms or value.fade_out_ms or value.animation != 'none' for _, value in named_styles):
        for first, last in groups:
            bounds=(_centiseconds(float(cues[first]['start_sec']),start=True)/100,
                    _centiseconds(float(cues[last]['end_sec']))/100)
            for member in range(first,last+1):phrase_bounds[member]=bounds
    for cue_index, cue in enumerate(cues):
        style_name, cue_style = cue_styles[cue_index]
        start, end = float(cue["start_sec"]), float(cue["end_sec"])
        text = str(cue.get("text", "")).strip().replace("\n", r"\N")
        if not text:
            raise SubtitleError("빈 자막 큐는 저장할 수 없습니다.")
        layout = str(cue.get('layout_text', cue['text'])).strip().replace("\n", r"\N")
        phrases = []
        if emphasis and 'source_start_sec' in cue:
            # Only phrases the planner picked from this cue's own source moment.
            phrases = [item['text'] for item in emphasis['items']
                       if item['source_start_sec'] < float(cue['source_end_sec'])
                       and item['source_end_sec'] > float(cue['source_start_sec'])]
        if phrases and layout.startswith(text):
            text = emphasized_layout(layout, len(text), phrases, _ass_inline_color(emphasis['color']),
                                     emphasis['scale_percent'], _ass_inline_color(cue_style.primary_color),
                                     use_scale=cue_style.animation not in ('pop', 'pop_rotate'))
        elif layout.startswith(text) and len(layout) > len(text):
            text += r'{\alpha&HFF&}' + layout[len(text):]
        # A growing phrase is one continuous display. Rounding the old word's
        # end down and the next onset up inserts a blank 10ms interval. Retain
        # only the already-spoken prefix until the next serialized onset, within
        # the same cut/layout; isolated cues still round inward.
        # A sub-centisecond cue cannot be represented without inventing extra time.
        start_tick, end_tick = _dialogue_ticks(cues, cue_index)
        if end_tick <= start_tick:
            continue
        serialized_start, serialized_end = _time(start_tick / 100), _time(end_tick / 100)
        speaker = str(cue.get("speaker_tag", "UNKNOWN")).strip() or "UNKNOWN"
        if cue_style.animation == 'shake':
            elapsed = round((start_tick / 100 - phrase_bounds[cue_index][0]) * 1000)
            if elapsed < cue_style.animation_ms:
                # A shake is a run of straight moves, one ASS event each (one \move per event).
                for first, last, tags in shake_pieces(cue_style, elapsed, end_tick - start_tick):
                    fade = (_phrase_fade((start_tick + first) / 100, (start_tick + last) / 100,
                                         *phrase_bounds[cue_index], cue_style.fade_in_ms, cue_style.fade_out_ms)
                            if cue_style.fade_in_ms or cue_style.fade_out_ms else '')
                    dialogue.append(f"Dialogue: 0,{_time((start_tick + first) / 100)},{_time((start_tick + last) / 100)},"
                                    f"{style_name},{speaker},0,0,0,,{tags}{fade}{text}")
                continue
        if cue_style.fade_in_ms or cue_style.fade_out_ms:
            text=_phrase_fade(start_tick/100,end_tick/100,*phrase_bounds[cue_index],
                             cue_style.fade_in_ms,cue_style.fade_out_ms) + text
        moved = False
        if cue_style.animation == 'typing':
            # A growing phrase types only the letters new in this event; the ones shown before stay.
            first = phrase_first[cue_index]
            skip = (len(''.join(str(cues[cue_index - 1].get('text', '')).split()))
                    if cue_index > first else 0)
            text = typed_text(text, skip, cue_style.typing_cps, (end_tick - start_tick) * 10)
        elif cue_style.animation != 'none':
            # One entrance per phrase. Later events of a growing phrase continue
            # the same motion from where it is at their start instead of restarting.
            elapsed = round((start_tick / 100 - phrase_bounds[cue_index][0]) * 1000)
            remaining = cue_style.animation_ms - elapsed
            if remaining > 0:
                progress = elapsed / cue_style.animation_ms
                if cue_style.animation == 'pop':
                    scale = cue_style.pop_scale_percent + (100 - cue_style.pop_scale_percent) * progress
                    text = (r'{\fscx' + f'{scale:.4g}' + r'\fscy' + f'{scale:.4g}' + r'\t(0,' + f'{remaining}'
                            + r',\fscx100\fscy100)}' + text)
                elif cue_style.animation == 'rotate':
                    text = _rotate_tags(cue_style, cue_style.rotate_degrees * (1 - progress), remaining) + text
                elif cue_style.animation == 'pop_rotate':
                    scale = cue_style.pop_scale_percent + (100 - cue_style.pop_scale_percent) * progress
                    text = _rotate_tags(cue_style, cue_style.rotate_degrees * (1 - progress), remaining, scale) + text
                elif cue_style.animation in ('slide_up', 'slide_down'):
                    below = cue_style.slide_px if cue_style.animation == 'slide_up' else -cue_style.slide_px
                    y0 = cue_style.position_y + below * (1 - progress)
                    text = (r'{\move(' + f'{cue_style.position_x:g},{y0:.4g},{cue_style.position_x:g},'
                            f'{cue_style.position_y:g},0,{remaining}' + ')}' + text)
                    moved = True
        if cue_style.position_x is not None and not moved:
            text = r'{\pos(' + f'{cue_style.position_x:g},{cue_style.position_y:g}' + ')}' + text
        dialogue.append(f"Dialogue: 0,{serialized_start},{serialized_end},{style_name},{speaker},0,0,0,,{text}")
    if screen_captions and screen_captions.get('cues'):
        screen = clear_of_speech(AssStyle.from_dict(scale_subtitle_style(screen_captions['style'], width, height)),
                                 style, width, height)
        named_styles.append(('Screen', screen))
        for cue in screen_captions['cues']:
            start_tick = _centiseconds(float(cue['start_sec']), start=True)
            end_tick = min(_centiseconds(float(cue['end_sec'])), _centiseconds(float(duration_sec)))
            text = ' '.join(str(cue.get('text') or '').split()).replace('{', '(').replace('}', ')')
            if end_tick <= start_tick or not text:
                continue
            if screen.animation == 'shake':
                for first, last, tags in shake_pieces(screen, 0, end_tick - start_tick):
                    fade = (_phrase_fade((start_tick + first) / 100, (start_tick + last) / 100, start_tick / 100,
                                         end_tick / 100, screen.fade_in_ms, screen.fade_out_ms)
                            if screen.fade_in_ms or screen.fade_out_ms else '')
                    dialogue.append(f"Dialogue: 1,{_time((start_tick + first) / 100)},{_time((start_tick + last) / 100)},"
                                    f"Screen,{cue.get('kind') or 'screen'},0,0,0,,{fade}{tags}{text}")
                continue
            tags = _entrance_tags(screen, (end_tick - start_tick) * 10)
            if screen.animation == 'typing':
                text = typed_text(text, 0, screen.typing_cps, (end_tick - start_tick) * 10)
            dialogue.append(f"Dialogue: 1,{_time(start_tick / 100)},{_time(end_tick / 100)},Screen,"
                            f"{cue.get('kind') or 'screen'},0,0,0,,{tags}{text}")
    output = Path(output_path).expanduser().resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    dialogue_text = "\n".join(dialogue)
    style_text = '\n'.join(
        f'Style: {name},{value.font_name},{value.font_size},{value.primary_color},{value.outline_color},'
        f'{-1 if value.bold else 0},0,0,0,100,100,0,0,{3 if value.box else 1},{value.outline},{value.shadow},{value.alignment},'
        f'{value.margin_l},{value.margin_r},{value.margin_v},1' for name, value in named_styles)
    content = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {int(width)}
PlayResY: {int(height)}

[V4+ Styles]
Format: Name,Fontname,Fontsize,PrimaryColour,OutlineColour,Bold,Italic,Underline,StrikeOut,ScaleX,ScaleY,Spacing,Angle,BorderStyle,Outline,Shadow,Alignment,MarginL,MarginR,MarginV,Encoding
{style_text}

[Events]
Format: Layer,Start,End,Style,Name,MarginL,MarginR,MarginV,Effect,Text
{dialogue_text}
"""
    output.write_text(content, encoding="utf-8-sig")
    return str(output)
