"""Measure zoom/crop and playback speed from speech-matched reference pairs.

Zoom: at a moment where a spoken word was matched to the source, the output
frame is compared with the source frame shrunk by candidate ratios; the ratio
and position with the highest normalized cross-correlation tell how much the
editor enlarged the picture and where. Speed: the spacing of consecutive
matched words on the two clocks gives the playback rate of that sentence. Both
are measurements for review, not confirmed editing intent.
"""
from __future__ import annotations

import math
import subprocess

if __package__:
    from .speech_correspondence import correspondence_spans
else:
    from speech_correspondence import correspondence_spans

WIDTH, HEIGHT = 160, 90
RATIOS = tuple(round(1 + step * 0.02, 2) for step in range(31))  # 1.00 … 1.60
MIN_SCORE = 0.85
MIN_GAIN = 0.03
MIN_ZOOM = 1.05


def decode_gray(ffmpeg, path, time, width=WIDTH, height=HEIGHT):
    import numpy as np
    result = subprocess.run(
        [ffmpeg, '-v', 'error', '-ss', f'{max(0.0, time):.6f}', '-i', str(path), '-frames:v', '1',
         '-vf', f'scale={width}:{height}:flags=area', '-f', 'rawvideo', '-pix_fmt', 'gray', '-'],
        capture_output=True, check=False, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    if result.returncode or len(result.stdout) != width * height:
        raise ValueError(f'{time:.3f}초 화면을 읽지 못했습니다.')
    return np.frombuffer(result.stdout, dtype=np.uint8).reshape(height, width).astype(np.float64)


def resize(image, height, width):
    """Area-like bilinear resize without extra libraries."""
    import numpy as np
    rows = (np.arange(height) + 0.5) * image.shape[0] / height - 0.5
    cols = (np.arange(width) + 0.5) * image.shape[1] / width - 0.5
    r0 = np.clip(np.floor(rows).astype(int), 0, image.shape[0] - 1)
    c0 = np.clip(np.floor(cols).astype(int), 0, image.shape[1] - 1)
    r1, c1 = np.clip(r0 + 1, 0, image.shape[0] - 1), np.clip(c0 + 1, 0, image.shape[1] - 1)
    fr, fc = np.clip(rows - r0, 0, 1)[:, None], np.clip(cols - c0, 0, 1)[None, :]
    top = image[r0][:, c0] * (1 - fc) + image[r0][:, c1] * fc
    bottom = image[r1][:, c0] * (1 - fc) + image[r1][:, c1] * fc
    return top * (1 - fr) + bottom * fr


def ncc_best(source, template):
    """Best normalized cross-correlation of ``template`` inside ``source`` and its top-left corner."""
    import numpy as np
    H, W = source.shape
    h, w = template.shape
    t = template - template.mean()
    t_norm = math.sqrt(float((t * t).sum()))
    if t_norm == 0:
        return -1.0, (0, 0)
    shape = (H + h - 1, W + w - 1)
    corr = np.fft.irfft2(np.fft.rfft2(source, shape) * np.fft.rfft2(t[::-1, ::-1], shape), shape)
    corr = corr[h - 1:H, w - 1:W]
    integral = np.pad(source.cumsum(0).cumsum(1), ((1, 0), (1, 0)))
    squares = np.pad((source * source).cumsum(0).cumsum(1), ((1, 0), (1, 0)))

    def window(table):
        return table[h:, w:] - table[:-h, w:] - table[h:, :-w] + table[:-h, :-w]

    sums, sq = window(integral), window(squares)
    variance = np.maximum(sq - sums * sums / (h * w), 1e-9)
    scores = corr / (np.sqrt(variance) * t_norm)
    index = np.unravel_index(int(np.argmax(scores)), scores.shape)
    return float(scores[index]), (int(index[0]), int(index[1]))


def estimate_zoom(output, source, ratios=RATIOS):
    """Return ``{'ratio', 'center_x', 'center_y', 'score', 'unzoomed_score'}`` for one frame pair."""
    H, W = output.shape
    best, unzoomed = None, None
    for ratio in ratios:
        h, w = max(4, round(H / ratio)), max(4, round(W / ratio))
        score, (top, left) = ncc_best(source, resize(output, h, w))
        if ratio == 1.0:
            unzoomed = score
        if best is None or score > best['score']:
            best = {'ratio': ratio, 'score': score, 'center_x': (left + w / 2) / W, 'center_y': (top + h / 2) / H}
    return {**best, 'unzoomed_score': unzoomed}


def _sample_points(matches, limit):
    points = []
    for match in matches:
        spans = [span for span in correspondence_spans(match) if span.output_end - span.output_start >= 0.2]
        if spans:
            span = spans[len(spans) // 2]
            middle = (span.output_start + span.output_end) / 2
            points.append((middle, span.source_at(middle), match))
    if len(points) > limit:
        step = len(points) / limit
        points = [points[int(index * step)] for index in range(limit)]
    return points


def measure_zoom(request, *, decode=decode_gray, limit=24):
    matches = [match for match in request.get('matches', []) if isinstance(match, dict)
               and match.get('alternative_count', 1) == 1]
    observations, examined, failed = [], 0, 0
    for output_time, source_time, match in _sample_points(matches, limit):
        try:
            output = decode(request['ffmpeg'], request['output'], output_time)
            source = decode(request['ffmpeg'], request['source'], source_time)
        except (ValueError, OSError):
            failed += 1
            continue
        examined += 1
        found = estimate_zoom(output, source)
        if (found['ratio'] < MIN_ZOOM or found['score'] < MIN_SCORE
                or found['score'] - (found['unzoomed_score'] or -1) < MIN_GAIN):
            continue
        observations.append({
            'kind': 'framing', 'basis': 'paired_crop_samples', 'reviewed': False,
            'description': f"원본 화면을 약 {found['ratio']:.2f}배 확대한 장면 후보",
            'evidence': '대사로 대응시킨 시각의 완성본 화면이 원본 화면의 일부를 확대한 모양과 가장 잘 맞습니다. 원본 대응과 편집 의도는 직접 확인하세요.',
            'start_sec': output_time, 'end_sec': output_time, 'sample_times_sec': [output_time],
            'parameters': {'zoom_ratio': found['ratio'], 'center_x': round(found['center_x'], 4),
                           'center_y': round(found['center_y'], 4), 'match_score': round(found['score'], 4),
                           'unzoomed_score': round(found['unzoomed_score'], 4), 'ratio_step': 0.02},
            'source_comparison': {'status': 'draft', 'match': match, 'output_time_sec': output_time,
                                  'source_time_sec': source_time}})
    return observations, {'examined_samples': examined, 'unreadable_samples': failed}


def word_rate(spans):
    """Median source/output spacing of consecutive matched words, or ``None``."""
    ratios = []
    for previous, current in zip(spans, spans[1:]):
        out = (current.output_start + current.output_end - previous.output_start - previous.output_end) / 2
        src = (current.source_start + current.source_end - previous.source_start - previous.source_end) / 2
        if out > 0.05 and src > 0:
            ratios.append(src / out)
    if len(ratios) < 3:
        return None
    ratios.sort()
    middle = len(ratios) // 2
    median = ratios[middle] if len(ratios) % 2 else (ratios[middle - 1] + ratios[middle]) / 2
    quarter = ratios[len(ratios) // 4], ratios[(3 * len(ratios)) // 4]
    return {'rate': median, 'spread': quarter[1] - quarter[0], 'pairs': len(ratios)}


def measure_speech_rate(request, *, threshold=0.08):
    observations = []
    for match in request.get('matches', []):
        if not isinstance(match, dict) or match.get('alternative_count', 1) != 1:
            continue
        spans = correspondence_spans(match)
        if len(spans) < 4 or spans[-1].output_end - spans[0].output_start < 1.5:
            continue
        found = word_rate(spans)
        # A jump cut inside the sentence moves single pairs, not the median; a
        # wide spread means the spacing is not one steady rate.
        if not found or abs(found['rate'] - 1) <= threshold or found['spread'] > 0.25 * found['rate']:
            continue
        rate = round(found['rate'], 3)
        observations.append({
            'kind': 'pacing', 'basis': 'paired_speech_rate', 'reviewed': False,
            'description': f'대사를 약 {rate:g}배 속도로 재생한 구간 후보',
            'evidence': '대응시킨 단어 사이 간격이 원본과 완성본에서 일정한 비율로 다릅니다. 같은 비율의 말 빠르기 변화인지 직접 확인하세요.',
            'start_sec': spans[0].output_start, 'end_sec': spans[-1].output_end,
            'sample_times_sec': [spans[0].output_start, spans[-1].output_end],
            'parameters': {'playback_rate': rate, 'word_pairs': found['pairs'], 'rate_spread': round(found['spread'], 4)},
            'source_comparison': {'status': 'draft', 'match': match, 'output_time_sec': spans[0].output_start,
                                  'source_time_sec': spans[0].source_start}})
    return observations
