"""Continuous picture-change and loudness measurement for silent stretches.

Sampled frames (one every few seconds) cannot see what happens between them,
and a video without speech gives the planner no transcript. This module measures
the whole source cheaply with FFmpeg: the mean absolute difference between
consecutive 64x36 grey frames at 4 frames per second, and the RMS level of
every 0.25 s of audio. Moments where either rises far above its own surrounding
level become *leads*: places worth looking at, never a claim about what happened.

The thresholds below are fixed presets chosen for robustness (median and MAD of
the surrounding minute), not values learned from footage.
"""
from __future__ import annotations

import bisect
import math
import re
import subprocess
from typing import Callable

VERSION = 'activity-v1'
RATE = 4.0  # picture samples per second
AUDIO_STEP_SEC = 0.25
WINDOW_SEC = 30.0  # baseline half-window
Z_THRESHOLD = 3.5
MIN_PICTURE_CHANGE = 3.0  # mean absolute grey difference, 0-255
MIN_LOUDNESS_DB = -40.0
SCENE_CHANGE = 40.0  # a single-sample jump this large is a cut or a full-screen switch
MERGE_GAP_SEC = 1.0
LEAD_SPACING_SEC = 5.0
SILENT_DB = -120.0

_TIME = re.compile(r'pts_time:([-0-9.eE+]+)')
_VALUE = re.compile(r'^lavfi\.(?:signalstats\.YAVG|astats\.Overall\.RMS_level)=(.+)$')


class ActivityError(ValueError):
    pass


def _parse_metadata(text, offset):
    series, time = [], None
    for line in text.splitlines():
        line = line.strip()
        match = _TIME.search(line)
        if match:
            time = float(match.group(1))
            continue
        match = _VALUE.match(line)
        if match and time is not None:
            raw = match.group(1).strip()
            value = SILENT_DB if raw in ('-inf', 'inf', 'nan') else float(raw)
            if math.isfinite(value):
                series.append((round(offset + time, 4), max(SILENT_DB, value)))
            time = None
    return series


def picture_change(ffmpeg, source, start, end, *, runner: Callable = subprocess.run):
    """Mean absolute difference of consecutive small grey frames (value at t compares t-0.25 s and t)."""
    graph = (f'fps={RATE:g},scale=64:36:flags=area,format=gray,tblend=all_mode=difference,signalstats,'
             'metadata=mode=print:key=lavfi.signalstats.YAVG:file=-')
    # Loop-filter skipping only speeds decoding; 64x36 averages do not need deblocked pictures.
    command = [ffmpeg, '-v', 'error', '-nostdin', '-skip_loop_filter', 'all', '-ss', f'{start:.3f}',
               '-t', f'{end - start:.3f}', '-i', str(source), '-map', '0:v:0', '-an', '-sn', '-dn',
               '-vf', graph, '-f', 'null', '-']
    result = runner(command, capture_output=True, text=True, encoding='utf-8', errors='replace', check=False)
    if result.returncode:
        raise ActivityError((result.stderr or '')[-2000:] or '화면 변화량을 측정하지 못했습니다.')
    return [(time, value) for time, value in _parse_metadata(result.stdout, start) if start <= time <= end]


def loudness(ffmpeg, audio, start, end, *, stream=0, runner: Callable = subprocess.run):
    """RMS level (dBFS) of each 0.25 s of one audio stream, mixed to mono."""
    samples = int(8000 * AUDIO_STEP_SEC)
    graph = (f'aformat=channel_layouts=mono,aresample=8000,asetnsamples=n={samples}:p=0,'
             'astats=metadata=1:reset=1,ametadata=mode=print:key=lavfi.astats.Overall.RMS_level:file=-')
    command = [ffmpeg, '-v', 'error', '-nostdin', '-ss', f'{start:.3f}', '-t', f'{end - start:.3f}',
               '-i', str(audio), '-map', f'0:a:{stream}', '-vn', '-sn', '-dn', '-af', graph, '-f', 'null', '-']
    result = runner(command, capture_output=True, text=True, encoding='utf-8', errors='replace', check=False)
    if result.returncode:
        raise ActivityError((result.stderr or '')[-2000:] or '소리 크기를 측정하지 못했습니다.')
    # Each value describes the 0.25 s that starts at its timestamp; report its centre.
    return [(round(time + AUDIO_STEP_SEC / 2, 4), value) for time, value in _parse_metadata(result.stdout, start)
            if start <= time < end]


def loudest(series_list):
    """Per-time maximum across audio tracks (a shout on the microphone or a blast in the game)."""
    merged = {}
    for series in series_list:
        for time, value in series:
            merged[time] = max(value, merged.get(time, SILENT_DB))
    return sorted(merged.items())


def robust_scores(series, window_sec=WINDOW_SEC, floor=1.0):
    """z = (value - surrounding median) / (1.4826 * surrounding MAD), with a floor on the spread."""
    times = [time for time, _ in series]
    values = [value for _, value in series]
    scores = []
    window, left, right = [], 0, 0
    for index, time in enumerate(times):
        while right < len(times) and times[right] <= time + window_sec:
            bisect.insort(window, values[right])
            right += 1
        while times[left] < time - window_sec:
            window.pop(bisect.bisect_left(window, values[left]))
            left += 1
        size = len(window)
        median = window[size // 2] if size % 2 else (window[size // 2 - 1] + window[size // 2]) / 2
        deviations = sorted(abs(value - median) for value in window)
        mad = deviations[size // 2] if size % 2 else (deviations[size // 2 - 1] + deviations[size // 2]) / 2
        scores.append((time, values[index], median, (values[index] - median) / max(1.4826 * mad, floor)))
    return scores


def bursts(series, *, minimum, floor, step):
    """Merge runs of samples that stand far above their surroundings."""
    spans = []
    for time, value, median, z in robust_scores(series, floor=floor):
        if z < Z_THRESHOLD or value < minimum:
            continue
        if spans and time - spans[-1]['end_sec'] <= MERGE_GAP_SEC:
            span = spans[-1]
            span['end_sec'] = round(time + step / 2, 4)
            span['samples'] += 1
            if z > span['z']:
                span.update(peak_sec=time, z=round(z, 3), value=round(value, 3), baseline=round(median, 3))
        else:
            spans.append({'start_sec': round(max(0.0, time - step / 2), 4), 'end_sec': round(time + step / 2, 4),
                          'peak_sec': time, 'z': round(z, 3), 'value': round(value, 3),
                          'baseline': round(median, 3), 'samples': 1})
    return spans


def leads(picture, sound, duration, *, limit=None):
    """Combine picture and loudness bursts into a bounded, spaced list of leads."""
    found = []
    for span in bursts(picture, minimum=MIN_PICTURE_CHANGE, floor=1.0, step=1 / RATE):
        kind = 'scene_change' if span['samples'] == 1 and span['value'] >= SCENE_CHANGE else 'picture_change'
        found.append({**span, 'kind': kind})
    for span in bursts(sound, minimum=MIN_LOUDNESS_DB, floor=1.5, step=AUDIO_STEP_SEC):
        found.append({**span, 'kind': 'loudness'})
    found.sort(key=lambda item: -item['z'])
    limit = limit if limit is not None else max(20, int(duration / 60 * 2))
    kept = []
    for item in found:
        near = next((lead for lead in kept if abs(lead['peak_sec'] - item['peak_sec']) < LEAD_SPACING_SEC), None)
        if near:
            # The same moment measured both ways: keep one lead that says so.
            key = 'loudness' if item['kind'] == 'loudness' else 'picture_change'
            near.setdefault('also', {})[key] = {'z': item['z'], 'value': item['value'], 'baseline': item['baseline']}
            continue
        if len(kept) < limit:
            kept.append(dict(item))
    return sorted(({
        'start_sec': item['start_sec'], 'end_sec': max(item['end_sec'], item['start_sec'] + 1e-3),
        'peak_sec': item['peak_sec'], 'kind': item['kind'], 'z': item['z'], 'value': item['value'],
        'baseline': item['baseline'], **({'also': item['also']} if item.get('also') else {}),
        'unit': 'dBFS' if item['kind'] == 'loudness' else 'mean_abs_grey_difference',
    } for item in kept), key=lambda item: item['peak_sec'])


def measure(ffmpeg, source, start, end, *, audio_sources=(), runner: Callable = subprocess.run):
    """Measure one source range. ``audio_sources`` is a list of (path, stream_index)."""
    if not all(math.isfinite(value) for value in (start, end)) or start < 0 or end <= start:
        raise ActivityError('측정할 원본 시간 범위가 올바르지 않습니다.')
    picture = picture_change(ffmpeg, source, start, end, runner=runner)
    sound = loudest([loudness(ffmpeg, path, start, end, stream=stream, runner=runner)
                     for path, stream in audio_sources])
    return {'version': VERSION, 'start_sec': start, 'end_sec': end,
            'picture_change': [[time, round(value, 3)] for time, value in picture],
            'loudness': [[time, round(value, 2)] for time, value in sound]}


def combine(parts, duration):
    """Join chunk measurements (in time order) and derive leads over the whole source."""
    picture, sound = [], []
    for part in sorted(parts, key=lambda item: item['start_sec']):
        if part.get('version') != VERSION:
            raise ActivityError('측정 결과 형식이 다릅니다. 다시 측정하세요.')
        picture.extend((time, value) for time, value in part['picture_change'])
        sound.extend((time, value) for time, value in part['loudness'])
    found = leads(picture, sound, duration)
    for lead in found:
        lead['basis'] = 'measured_activity'
        lead['limitation'] = ('화면 변화량·소리 크기가 주변보다 크게 바뀐 시각일 뿐, 무슨 일이 있었는지는 '
                              '알려 주지 않습니다.')
    return {'version': VERSION, 'leads': found,
            'summary': {'picture_samples': len(picture), 'loudness_samples': len(sound),
                        'picture_rate_per_sec': RATE, 'loudness_step_sec': AUDIO_STEP_SEC,
                        'z_threshold': Z_THRESHOLD, 'baseline_window_sec': WINDOW_SEC * 2}}


def sample_times(leads, chunk, interval, margin=0.5):
    """Lead peaks in a vision chunk that fall between its regular samples.

    The vision worker looks at start + (k + 0.5) * interval; a lead closer than
    ``margin`` seconds to one of those is already seen and is not sampled twice.
    """
    start, end = float(chunk['start_sec']), float(chunk['end_sec'])
    chosen = []
    for lead in leads:
        time = float(lead['peak_sec'])
        if not start <= time < end:
            continue
        regular = start + (round((time - start) / interval - 0.5) + 0.5) * interval
        if abs(time - regular) < margin or any(abs(time - item['time']) < margin for item in chosen):
            continue
        detail = {key: lead[key] for key in ('kind', 'z', 'value', 'baseline', 'unit', 'start_sec', 'end_sec',
                                              'peak_sec', 'also') if key in lead}
        chosen.append({'time': round(time, 4), 'measured_activity': detail})
    return chosen
