"""Measure possible fades to/from black in selected paired reference windows."""
from bisect import bisect_left, bisect_right
from itertools import accumulate
import math
import re
import subprocess

if __package__:
    from .speech_correspondence import correspondence_spans, matched_source_span
else:
    from speech_correspondence import correspondence_spans, matched_source_span


# Limit decoded reference data per probe, independently of the editor's timing.
MAX_PROBE_FRAMES = 192


class ProbeTooLarge(ValueError):
    pass


def probe_window(anchor, interval, duration, frame_rate):
    # A VFR burst or a much higher source rate can still exceed the byte budget.
    # decoded_samples reports that case rather than treating part of a ramp as complete.
    reach = interval
    if type(frame_rate) in (float, int) and math.isfinite(frame_rate) and frame_rate > 0:
        reach = min(reach, (MAX_PROBE_FRAMES - 1) / (2 * frame_rate))
    return max(0., anchor - reach), min(duration, anchor + reach)


def decoded_samples(ffmpeg, path, start, end):
    """Decode displayed RGB grids and their PTS on the file's playback clock, including VFR."""
    import numpy as np
    width, height = 64, 36
    frame_bytes = width * height * 3
    cursor = math.ceil(start * 1_000_000)
    seek = f'{cursor / 1_000_000:.6f}'
    filters = (f'trim=start={seek}:end={end:.9f},scale={width}:{height}:flags=area,'
               'format=rgb24,settb=1/1000000,showinfo=checksum=0')
    result = subprocess.run([ffmpeg, '-hide_banner', '-nostats', '-loglevel', 'info',
        '-copyts', '-start_at_zero', '-ss', seek, '-i', path, '-map', '0:v:0',
        '-vf', filters, '-frames:v', str(MAX_PROBE_FRAMES + 1), '-fps_mode', 'passthrough',
        '-pix_fmt', 'rgb24', '-f', 'rawvideo', '-'], stdin=subprocess.DEVNULL,
        capture_output=True, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    if result.returncode:
        raise ValueError('참조 영상의 전환 표본을 디코딩할 수 없습니다.')
    count, remainder = divmod(len(result.stdout), frame_bytes)
    if count > MAX_PROBE_FRAMES:
        raise ProbeTooLarge('화면 전환 후보 구간이 한 번에 비교할 수 있는 프레임 수를 넘었습니다.')
    timestamps = [int(x) for x in re.findall(rb'Parsed_showinfo[^\n]*?\bn:\s*\d+\s+pts:\s*(-?\d+)\s+pts_time:', result.stderr)]
    if not count or remainder or len(timestamps) != count:
        raise ValueError('전환 표본의 표시 시각과 화면 수가 일치하지 않습니다.')
    grids = np.frombuffer(result.stdout, dtype=np.uint8).reshape(count, height, width, 3)
    for index, (pts, grid) in enumerate(zip(timestamps, grids)):
        if pts < cursor or (index and pts <= timestamps[index-1]):
            raise ValueError('전환 표본의 표시 시각이 겹칩니다.')
        yield pts / 1_000_000, grid


def _gain(output, source):
    """Fit a common RGB multiplier, allowing for quantization of both decoded grids."""
    import numpy as np
    if output.shape != source.shape or not np.ptp(source.reshape(-1, 3), axis=0).any():
        return None
    if not output.any():
        return 0.
    source = source.astype(float).ravel()
    output = output.astype(float).ravel()
    # Each 8-bit sample represents a rounded code. A fade must admit the same
    # multiplier at every measured position/channel, including black source pixels.
    lower = max(0., float(np.max((output - .5) / (source + .5))))
    positive = source > 0
    upper = min(1., float(np.min((output[positive] + .5) / (source[positive] - .5))))
    if lower > upper:
        return None
    if upper == 1.:
        return 1.
    gain = float(np.dot(output, source) / np.dot(source, source))
    return min(upper, max(lower, gain))


def _compression_fit(output, source):
    """Measure a scaled match and spatial controls on independently decoded RGB grids."""
    import numpy as np
    if output.shape != source.shape or min(source.shape[:2]) < 2:
        return None
    original, edited = source.astype(float), output.astype(float)
    energy = np.mean(np.square(original))
    if not energy or not np.ptp(original, axis=(0,1)).any():
        return None
    identity_error = float(np.sqrt(np.mean(np.square(edited - original))))
    if not output.any():
        return {'gain':0., 'fit_rmse':0., 'identity_rmse':identity_error}
    gain = float(np.mean(edited * original) / energy)
    # Two independently rounded 8-bit codes can differ by one code. A bright
    # endpoint must also reproduce the mean level of each original channel.
    if np.all(np.abs(np.mean(edited - original, axis=(0,1))) <= 1):
        gain = 1.
    if not 0 < gain <= 1:
        return None
    residual = edited - original * gain
    for axis in (0, 1):
        # Require the aligned picture and a one-cell translation to have
        # disjoint error balls on their common support (triangle inequality).
        # Flat, ambiguous and unrelated pictures do not establish alignment.
        first = [slice(None)] * 3
        last = first.copy()
        first[axis], last[axis] = slice(None, -1), slice(1, None)
        shift_error = gain ** 2 * np.mean(np.square(np.diff(original, axis=axis)))
        fit_error = max(np.mean(np.square(residual[tuple(first)])),
                        np.mean(np.square(residual[tuple(last)])))
        if shift_error <= 4 * fit_error:
            return None
    return {'gain':gain, 'fit_rmse':float(np.sqrt(np.mean(np.square(residual)))),
            'identity_rmse':identity_error}


def _ramps(gains):
    """Yield endpoints and the strongest intermediate witness for each complete ramp."""
    first = middle = None
    for index, gain in enumerate(gains):
        if first is not None:
            rising = gains[first] == 0.
            if gain is None or not (gain > gains[index-1] if rising else gain < gains[index-1]):
                first = middle = None
            elif gain in (0., 1.):
                if middle is not None:
                    yield first, middle, index
            elif middle is None or abs(gain - .5) < abs(gains[middle] - .5):
                middle = index
        if gain in (0., 1.):
            first, middle = index, None


def fade_observations(match, start, end, output_frames, source_frames):
    """Recognize a full sampled ramp with an unchanged, textured source endpoint."""
    source_frames = iter(source_frames)
    current = next(source_frames, None)
    following = next(source_frames, None)
    samples, exact, fits = [], [], []
    for time, output in output_frames:
        samples.append(None)
        exact.append(None)
        fits.append(None)
        point = matched_source_span(match, time, time)
        if not start <= time < end or not point:
            continue
        mapped = point[0]
        while following is not None and following[0] <= mapped:
            current, following = following, next(source_frames, None)
        if current is None:
            break
        if current[0] != mapped and not (following and current[0] <= mapped < following[0]):
            continue
        exact[-1] = _gain(output, current[1])
        fits[-1] = _compression_fit(output, current[1])
        sample = {'output_time_sec':time, 'source_time_sec':current[0],
                  'mapped_source_time_sec':mapped}
        if following is not None:
            sample['source_frame_end_sec'] = following[0]
        samples[-1] = sample

    exact_ranges = set()
    for a, m, b in _ramps(exact):
        witnesses = [{**samples[i], 'gain':exact[i]} for i in (a, m, b)]
        exact_ranges.add((a, b))
        yield _observation(match, *witnesses, b-a+1)
    estimated = [fit['gain'] if fit else None for fit in fits]
    for a, m, b in _ramps(estimated):
        if any(a < right and b > left for left, right in exact_ranges):
            continue
        bright = b if estimated[a] == 0 else a
        control = b+1 if bright == b else a-1
        if not 0 <= control < len(samples) or estimated[control] != 1.:
            continue
        measured_error = max(fits[i]['identity_rmse'] for i in (bright, control))
        budget = max(1., measured_error)
        if any(fits[i]['fit_rmse'] > budget or fits[i]['identity_rmse'] <= budget
               for i in range(a, b+1) if i != bright):
            continue
        def witness(i):
            return {**samples[i], **fits[i]}
        result = _observation(match, witness(a), witness(m), witness(b), b-a+1)
        result['parameters'].update(measurement_method='neighbor_calibrated_rgb',
            calibration_frames=[witness(i) for i in sorted((bright, control))],
            calibration_rmse_rgb8=measured_error)
        result['evidence'] += ' 두 영상의 재압축 차이는 원본 밝기를 유지한 인접 프레임과 비교했습니다.'
        yield result


def _observation(match, first, middle, last, count):
    rising = first['gain'] == 0.
    direction = 'fade_in' if rising else 'fade_out'
    description = '검은 화면에서 원본 밝기로 나타남' if rising else '원본 밝기에서 검은 화면으로 사라짐'
    start, end = first['output_time_sec'], last['output_time_sec']
    witnesses = [first, middle, last]
    return {'kind':'transition', 'basis':'paired_fade_samples', 'reviewed':False,
            'description':description + ' · 페이드 후보',
            'evidence':'대사로 대응시킨 원본과 비교해 완성본 표본의 RGB 밝기 배율이 한 방향으로 변했습니다. 원본 대응과 편집 의도는 직접 확인하세요.',
            'start_sec':start, 'end_sec':end,
            'sample_times_sec':[s['output_time_sec'] for s in witnesses],
            'parameters':{'transition_type':direction, 'duration_sec':end-start,
                          'decoded_sample_count':count, 'frame_samples':witnesses},
            'source_comparison':{'status':'draft', 'match':match, 'output_time_sec':start,
                'source_time_sec':first['mapped_source_time_sec'], 'source_start_sec':first['mapped_source_time_sec'],
                'source_end_sec':last['mapped_source_time_sec'],
                'limitation':'표시 프레임 사이의 지속 시간입니다. 원본 대응은 대사에서 추정한 시각입니다.'}}


def measure_fade_windows(request, windows, decode=decoded_samples):
    """Inspect only flagged windows with a unique continuously mapped source."""
    observations = []
    seen, attempted_ranges = set(), set()
    attempted = failed = oversized = 0
    matches = []
    for match in request.get('matches', []) if windows else []:
        spans = correspondence_spans(match)
        if not spans:
            continue
        continuous = []
        previous = None
        for span in spans:
            if previous and previous.touches(span):
                continuous[-1] = (continuous[-1][0], span.output_end)
            else:
                continuous.append((span.output_start, span.output_end))
            previous = span
        matches.append((match, continuous))
    matches.sort(key=lambda entry: entry[0]['output_start_sec'])
    starts = [match['output_start_sec'] for match, _ in matches]
    furthest_ends = list(accumulate((match['output_end_sec'] for match, _ in matches), max))
    for a, b in sorted(set(windows)):
        # Search only the speech near this probe, even for multi-hour references.
        nearby = [(match, spans) for match, spans in
                  matches[bisect_right(furthest_ends, a):bisect_left(starts, b)]
                  if a < match['output_end_sec']]
        for match, spans in nearby:
            if match.get('alternative_count', 1) != 1:
                continue
            for left, right in spans:
                start, end = max(left, a), min(right, b)
                if start >= end:
                    continue
                if any(other is not match and other['output_start_sec'] < end
                       and start < other['output_end_sec'] for other, _ in nearby):
                    continue
                if (start, end) in attempted_ranges:
                    continue
                source = matched_source_span(match, start, end)
                if not source:
                    continue
                attempted_ranges.add((start,end))
                attempted += 1
                try:
                    output_frames = decode(request['ffmpeg'], request['output'], start, end)
                    source_frames = decode(request['ffmpeg'], request['source'], *source)
                    found = list(fade_observations(match, start, end, output_frames, source_frames))
                except ProbeTooLarge:
                    oversized += 1
                    continue
                except (ValueError, OSError):
                    failed += 1
                    continue
                for item in found:
                    key = (item['start_sec'], item['end_sec'], item['parameters']['transition_type'])
                    if key not in seen:
                        observations.append(item)
                        seen.add(key)
    return observations, {'examined_windows':attempted-failed-oversized, 'unreadable_windows':failed,
                          'oversized_windows':oversized}
