"""Measure dissolves and wipes between two speech-matched shots in a reference pair.

Around an output point where one matched sentence ends and an unrelated one
begins, every output frame is modelled as a mix of the two source shots
continued past their matched speech: ``O = A + alpha * (B - A)``. A dissolve
shows a gradual, picture-wide alpha; a wipe shows bands that are each fully A or
fully B with the B area growing from one side. A hard cut, a slide, a push or any
picture that the two shots cannot explain produces no observation.
"""
from __future__ import annotations

import math

if __package__:
    from .paired_fades import MAX_PROBE_FRAMES, ProbeTooLarge, decoded_samples
    from .speech_correspondence import correspondence_spans
else:
    from paired_fades import MAX_PROBE_FRAMES, ProbeTooLarge, decoded_samples
    from speech_correspondence import correspondence_spans

LOW, HIGH = 0.08, 0.92
WIPE_DIRECTIONS = {('columns', 'right'): 'wipe_left', ('columns', 'left'): 'wipe_right',
                   ('rows', 'bottom'): 'wipe_up', ('rows', 'top'): 'wipe_down'}


def _alpha(output, first, second):
    """Least-squares mix weight and the residual relative to the two shots' difference."""
    import numpy as np
    a, b, o = (value.astype(float) for value in (first, second, output))
    difference = b - a
    energy = float(np.sum(difference * difference))
    if energy <= 0:
        return None
    alpha = float(np.sum((o - a) * difference) / energy)
    residual = float(np.sqrt(np.mean(np.square(o - a - alpha * difference))))
    scale = float(np.sqrt(np.mean(np.square(difference))))
    return alpha, residual / scale if scale else math.inf


def _band_alphas(output, first, second, axis, bands):
    import numpy as np
    size = output.shape[axis]
    edges = np.linspace(0, size, bands + 1).round().astype(int)
    result = []
    for left, right in zip(edges, edges[1:]):
        index = [slice(None)] * 3
        index[axis] = slice(left, right)
        value = _alpha(output[tuple(index)], first[tuple(index)], second[tuple(index)])
        result.append(value)
    return result


def classify_mix(samples):
    """Classify one ordered list of ``(time, output, A, B)`` frame triples."""
    fits = []
    for time, output, first, second in samples:
        value = _alpha(output, first, second)
        fits.append((time, value, output, first, second))
    usable = [item for item in fits if item[1] is not None]
    if len(usable) < 4:
        return None
    alphas = [item[1][0] for item in usable]
    middle = [index for index, alpha in enumerate(alphas) if LOW < alpha < HIGH]
    if not middle:
        return None
    first, last = middle[0], middle[-1]
    if (middle != list(range(first, last + 1)) or first == 0 or last == len(alphas) - 1
            or alphas[first - 1] > LOW or alphas[last + 1] < HIGH
            or any(b < a - 0.05 for a, b in zip(alphas[first - 1:last + 2], alphas[first:last + 2]))):
        return None
    frames = usable[first:last + 1]
    # Frames just outside the mix are each one shot; their fit sets the
    # re-encoding error that the mixed frames are allowed.
    baseline = max(usable[first - 1][1][1], usable[last + 1][1][1])
    # A wipe: bands are wholly one shot except at the moving edge, and the B
    # area grows from one side.
    for axis, name, bands in ((1, 'columns', 16), (0, 'rows', 12)):
        per_frame = [_band_alphas(output, a, b, axis, bands) for _, _, output, a, b in frames]
        if any(value is None for row in per_frame for value in row):
            continue
        sides, valid = set(), True
        for row in per_frame:
            kinds = []
            for alpha, residual in row:
                if alpha < 0.2 and residual < max(0.3, 2 * baseline):
                    kinds.append(False)
                elif alpha > 0.8 and residual < max(0.3, 2 * baseline):
                    kinds.append(True)
                else:
                    kinds.append(None)
            if sum(kind is None for kind in kinds) > 2:
                valid = False
                break
            mask = [kind for kind in kinds if kind is not None]
            if all(mask) or not any(mask):
                continue
            if mask == sorted(mask):
                sides.add('right' if name == 'columns' else 'bottom')
            elif mask == sorted(mask, reverse=True):
                sides.add('left' if name == 'columns' else 'top')
            else:
                valid = False
                break
        if valid and len(sides) == 1:
            return {'transition_type': WIPE_DIRECTIONS[(name, sides.pop())], 'frames': frames,
                    'alphas': alphas[first:last + 1]}
    # A dissolve: one picture-wide mix explains each frame as well as a single shot.
    if all(item[1][1] <= baseline * 1.3 + 0.03 for item in frames):
        return {'transition_type': 'cross_dissolve', 'frames': frames, 'alphas': alphas[first:last + 1]}
    return None


def _nearest(frames, time):
    best = None
    for frame_time, grid in frames:
        if best is None or abs(frame_time - time) < abs(best[0] - time):
            best = (frame_time, grid)
    return best


def _bounds(match):
    spans = correspondence_spans(match)
    if not spans:
        return None
    return spans[0].output_start, spans[-1].output_end, spans[0].source_start, spans[-1].source_end


def measure_cross_transitions(request, *, decode=decoded_samples, max_gap=2.0, reach=1.0):
    """Inspect the junctions between consecutive, unrelated speech matches."""
    matches = []
    for match in request.get('matches', []):
        if not isinstance(match, dict) or match.get('alternative_count', 1) != 1:
            continue
        bounds = _bounds(match)
        if bounds:
            matches.append((bounds, match))
    matches.sort(key=lambda item: item[0][0])
    frame_rate = request.get('output_frame_rate')
    limit = (MAX_PROBE_FRAMES - 1) / frame_rate if type(frame_rate) in (int, float) and frame_rate > 0 else 6.0
    observations, examined, failed = [], 0, 0
    for (first, first_match), (second, second_match) in zip(matches, matches[1:]):
        gap = second[0] - first[1]
        if not 0 <= gap <= max_gap:
            continue
        # The second sentence must not simply continue the first one's source.
        if abs(second[2] - (first[3] + gap)) < 0.5:
            continue
        start = max(0.0, first[1] - reach)
        end = min(second[0] + reach, start + limit)
        if end <= start:
            continue
        offset_a, offset_b = first[3] - first[1], second[2] - second[0]
        try:
            output = list(decode(request['ffmpeg'], request['output'], start, end))
            shot_a = list(decode(request['ffmpeg'], request['source'], max(0.0, start + offset_a), end + offset_a))
            shot_b = list(decode(request['ffmpeg'], request['source'], max(0.0, start + offset_b), end + offset_b))
        except ProbeTooLarge:
            failed += 1
            continue
        except (ValueError, OSError):
            failed += 1
            continue
        examined += 1
        samples = []
        for time, grid in output:
            a, b = _nearest(shot_a, time + offset_a), _nearest(shot_b, time + offset_b)
            if a is None or b is None:
                continue
            samples.append((time, grid, a[1], b[1]))
        found = classify_mix(samples)
        if not found:
            continue
        times = [item[0] for item in found['frames']]
        if len(times) < 2:
            continue
        # Both a dissolve's mix and a wipe's covered area change linearly in
        # time; the fitted line gives where the mix starts (0) and ends (1).
        mean_t, mean_a = sum(times) / len(times), sum(found['alphas']) / len(times)
        slope = (sum((t - mean_t) * (a - mean_a) for t, a in zip(times, found['alphas']))
                 / sum((t - mean_t) ** 2 for t in times))
        if slope <= 0:
            continue
        begin = mean_t - mean_a / slope
        duration = 1 / slope
        label = {'cross_dissolve': '디졸브', 'wipe_left': '왼쪽으로 닦아내기', 'wipe_right': '오른쪽으로 닦아내기',
                 'wipe_up': '위로 닦아내기', 'wipe_down': '아래로 닦아내기'}[found['transition_type']]
        observations.append({
            'kind': 'transition', 'basis': 'paired_cross_samples', 'reviewed': False,
            'description': f'두 원본 장면 사이 {label} 후보',
            'evidence': '대사로 대응시킨 두 원본 장면을 이어서 재생했을 때 완성본 프레임이 두 장면의 혼합으로 설명됩니다. 원본 대응과 편집 의도는 직접 확인하세요.',
            'start_sec': max(0.0, begin), 'end_sec': begin + duration,
            'sample_times_sec': [times[0], times[len(times) // 2], times[-1]],
            'parameters': {'transition_type': found['transition_type'], 'duration_sec': round(duration, 4),
                           'timing_basis': 'linear_fit_of_mix_weights',
                           'decoded_sample_count': len(samples),
                           'mix_alphas': [round(value, 4) for value in found['alphas']]},
            'source_comparison': {'status': 'draft', 'match': second_match, 'previous_match': first_match,
                                  'output_time_sec': times[0], 'source_time_sec': times[0] + offset_b,
                                  'limitation': '두 대사 구간 밖의 원본 화면은 대사 대응을 같은 속도로 연장해 추정했습니다.'}})
    return observations, {'examined_junctions': examined, 'unreadable_junctions': failed}
