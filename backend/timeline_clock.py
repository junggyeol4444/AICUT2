"""One cumulative frame clock for video, audio and subtitle cut boundaries."""
import math
from fractions import Fraction

if __package__:
    from .visual_effects import exact_output_span, output_span
else:
    from visual_effects import exact_output_span, output_span


def sampled_fade_frames(duration_sec, frame_rate):
    """Count display intervals between the measured black and visible endpoints."""
    if frame_rate is None:
        return 0
    try:
        duration = Fraction(str(duration_sec))
        rate = Fraction(str(frame_rate)).limit_denominator(1000000)
    except (ValueError, ZeroDivisionError):
        return 0
    if duration <= 0 or rate <= 0:
        return 0
    return math.floor(duration * rate + Fraction(1, 2))


def cut_frame_clock(cuts, frame_rate):
    if frame_rate is None:
        return None
    if not math.isfinite(float(frame_rate)) or float(frame_rate) <= 0:
        raise ValueError('원본 프레임 속도가 올바르지 않습니다.')
    rate = Fraction(str(frame_rate)).limit_denominator(1000000)
    total, previous, counts = Fraction(0), 0, []
    for cut in cuts:
        if cut.get('pacing_mode') == 'CUT':
            continue
        start, end = Fraction(str(cut['source_start_sec'])), Fraction(str(cut['source_end_sec']))
        if start < 0 or end <= start:
            raise ValueError('편집 구간의 원본 시간 범위가 올바르지 않습니다.')
        # A slowed or sped-up cut occupies its played length on the output clock.
        total += exact_output_span(cut)
        boundary = round(total*rate)
        if boundary <= previous:
            raise ValueError('편집 구간이 원본 한 프레임보다 짧습니다. 컷 경계를 확인하세요.')
        counts.append(boundary-previous)
        previous = boundary
    return rate, counts


def learned_cue_clock(cue, cuts, clock):
    """Map style-planner offsets onto the same output clock used by rendering."""
    start,end=map(float,(cue['start_sec'],cue['end_sec']))
    if not clock or cue.get('clock_basis') != 'retained_source_cuts':
        return start,end
    rate,counts=clock
    raw=[0.0]
    frames=[0]
    for cut,count in zip(cuts,counts):
        raw.append(raw[-1]+output_span(cut))
        frames.append(frames[-1]+count)
    def mapped(value):
        if value==raw[-1]:return float(Fraction(frames[-1],1)/rate)
        for index in range(len(cuts)):
            if value==raw[index]:return float(Fraction(frames[index],1)/rate)
            if raw[index]<value<raw[index+1]:
                start_frame=float(Fraction(frames[index],1)/rate)
                end_frame=float(Fraction(frames[index+1],1)/rate)
                return min(end_frame,start_frame+value-raw[index])
        raise ValueError('학습한 효과의 원래 출력 시각이 편집 범위를 벗어났습니다.')
    new_start=mapped(start)
    if 'cut_index' in cue:
        # Older plans only recorded a source-clock-clipped end. New plans retain
        # the actual one-shot asset length, so an output rounded up by the frame
        # clock doesn't accidentally cut off an otherwise available sound.
        duration=cue.get('asset_duration_sec',end-start)
        if type(duration) not in (int,float) or not math.isfinite(duration) or duration<=0:
            raise ValueError('효과음의 원래 길이가 올바르지 않습니다.')
        new_end=min(float(Fraction(frames[-1],1)/rate),new_start+duration)
    else:
        new_end=mapped(end)
    return new_start,new_end
