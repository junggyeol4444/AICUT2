"""Continuous picture-change and loudness measurement for silent stretches.

Sampled frames (one every few seconds) cannot see what happens between them,
and a video without speech gives the planner no transcript. This module measures
the whole source cheaply with FFmpeg: the mean absolute difference between
consecutive 64x36 grey frames at 4 frames per second, and the RMS level of
every 0.25 s of audio. Moments where either rises far above its own surrounding
level become *leads*: places worth looking at, never a claim about what happened.

The thresholds below are fixed presets chosen for robustness (median and MAD of
the surrounding minute), not values learned from footage.

Leads are spread over the whole source: every minute first gets its own strongest
moments, and only the budget left over goes to the busiest stretches (v2). A change
into, out of or through a near-black or near-white picture (loading screens, fades,
blinks) is marked as such, and the frame shown to the vision model for it is the
nearest one of the change that is not black or white.

v3 also measures the audio every 0.05 s and keeps where any sound stands
SOUND_ABOVE_FLOOR_DB above the quiet level around it (``sound_spans``). Cutting a
pause between words (backend/pause_tightening.py) needs to know where the speech
really starts and ends: speech-recognition word times were measured up to about
0.4 s off (early or late), and 12 dB above the quiet level misses soft syllables.
"""
from __future__ import annotations

import bisect
import math
import re
import subprocess
from typing import Callable

VERSION = 'activity-v3'
RATE = 4.0  # picture samples per second
AUDIO_STEP_SEC = 0.25
FINE_STEP_SEC = 0.05      # sound edges for cutting pauses
SOUND_ABOVE_FLOOR_DB = 6.0
WINDOW_SEC = 30.0  # baseline half-window
Z_THRESHOLD = 3.5
MIN_PICTURE_CHANGE = 3.0  # mean absolute grey difference, 0-255
MIN_LOUDNESS_DB = -40.0
SCENE_CHANGE = 40.0  # a single-sample jump this large is a cut or a full-screen switch
MERGE_GAP_SEC = 1.0
LEAD_SPACING_SEC = 5.0
SILENT_DB = -120.0
SHARE_WINDOW_SEC = 60.0   # each minute first gets its share of the leads
LEADS_PER_MINUTE = 2
DARK_LEVEL = 24.0         # 90% of the small grey picture at or below this: a black screen
BRIGHT_LEVEL = 232.0      # 90% at or above this: a white screen
FLOOR_WINDOW_SEC = 15.0   # quiet level: 10th percentile of the loudness within this on each side
FLOOR_PERCENTILE = 0.1
AUDIBLE_ABOVE_FLOOR_DB = 12.0

_TIME = re.compile(r'pts_time:([-0-9.eE+]+)')
_VALUE = re.compile(r'^lavfi\.astats\.Overall\.RMS_level=(.+)$')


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


def _parse_frames(text, offset):
    """Per-frame signalstats values: {time: {'YDIF': .., 'YLOW': .., 'YHIGH': ..}}."""
    frames, time = {}, None
    for line in text.splitlines():
        line = line.strip()
        match = _TIME.search(line)
        if match:
            time = round(offset + float(match.group(1)), 4)
            continue
        if time is None or not line.startswith('lavfi.signalstats.'):
            continue
        key, _, raw = line[len('lavfi.signalstats.'):].partition('=')
        if key in _PICTURE_KEYS:
            try:
                value = float(raw)
            except ValueError:
                continue
            if math.isfinite(value):
                frames.setdefault(time, {})[key] = value
    return frames


_PICTURE_KEYS = ('YDIF', 'YLOW', 'YHIGH')


def _picture_graph(direct=True):
    """Small grey frames with signalstats. One unbuffered print per key keeps the output to the three values
    used here; FFmpeg builds without the metadata filter's ``direct`` option print every key instead
    (several buffered prints to one pipe would cut lines apart)."""
    prints = (','.join(f'metadata=mode=print:key=lavfi.signalstats.{key}:file=-:direct=1' for key in _PICTURE_KEYS)
              if direct else 'metadata=mode=print:file=-')
    return f'fps={RATE:g},scale=64:36:flags=area,format=gray,signalstats,{prints}'


def picture_measurements(ffmpeg, source, start, end, *, runner: Callable = subprocess.run):
    """Picture change (mean absolute difference from the frame 0.25 s earlier) and how dark/bright each
    small grey frame is (10th and 90th percentile), from one decoding pass."""
    def run(direct):
        command = [ffmpeg, '-v', 'error', '-nostdin', '-skip_loop_filter', 'all', '-ss', f'{start:.3f}',
                   '-t', f'{end - start:.3f}', '-i', str(source), '-map', '0:v:0', '-an', '-sn', '-dn',
                   '-vf', _picture_graph(direct), '-f', 'null', '-']
        return runner(command, capture_output=True, text=True, encoding='utf-8', errors='replace', check=False)
    result = run(True)
    if result.returncode and 'direct' in (result.stderr or ''):
        result = run(False)
    if result.returncode:
        raise ActivityError((result.stderr or '')[-2000:] or '화면 변화량을 측정하지 못했습니다.')
    frames = sorted((time, values) for time, values in _parse_frames(result.stdout, start).items() if start <= time <= end)
    # The first frame has nothing before it to differ from.
    change = [(time, values['YDIF']) for time, values in frames[1:] if 'YDIF' in values]
    brightness = [(time, values['YLOW'], values['YHIGH']) for time, values in frames
                  if 'YLOW' in values and 'YHIGH' in values]
    return change, brightness


def loudness(ffmpeg, audio, start, end, *, stream=0, runner: Callable = subprocess.run, step=AUDIO_STEP_SEC):
    """RMS level (dBFS) of each ``step`` seconds (0.25 s) of one audio stream, mixed to mono."""
    samples = int(round(8000 * step))
    graph = (f'aformat=channel_layouts=mono,aresample=8000,asetnsamples=n={samples}:p=0,'
             'astats=metadata=1:reset=1,ametadata=mode=print:key=lavfi.astats.Overall.RMS_level:file=-')
    command = [ffmpeg, '-v', 'error', '-nostdin', '-ss', f'{start:.3f}', '-t', f'{end - start:.3f}',
               '-i', str(audio), '-map', f'0:a:{stream}', '-vn', '-sn', '-dn', '-af', graph, '-f', 'null', '-']
    result = runner(command, capture_output=True, text=True, encoding='utf-8', errors='replace', check=False)
    if result.returncode:
        raise ActivityError((result.stderr or '')[-2000:] or '소리 크기를 측정하지 못했습니다.')
    # Each value describes the step that starts at its timestamp; report its centre.
    return [(round(time + step / 2, 4), value) for time, value in _parse_metadata(result.stdout, start)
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


def _screen_state(low, high):
    if high <= DARK_LEVEL:
        return 'black'
    if low >= BRIGHT_LEVEL:
        return 'white'
    return None


def _screen(brightness, times, span):
    """How a picture-change span relates to a black or white screen, from the frames it compares.

    A span whose first change is at t0 and last at t1 compares the frames t0-0.25 ... t1. Returns
    (kind, frame): kind is 'to_black' (ends black), 'from_black' (starts black), 'through_black' (black
    only inside: a blink or a loading screen between two pictures), 'black' (black at both ends), the same
    for white, or None. frame is set only when the peak frame itself is black or white: the last compared
    frame that is not (what the picture shows after a loading screen, or before a cut to black).
    """
    if not brightness:
        return None, None
    first = span['start_sec'] + 0.5 / RATE - 1 / RATE
    last = span['end_sec'] - 0.5 / RATE
    lower = bisect.bisect_left(times, first - 0.05)
    upper = bisect.bisect_right(times, last + 0.05)
    frames = [(time, _screen_state(low, high)) for time, low, high in brightness[lower:upper]]
    colour = next((state for _, state in frames if state), None)
    if not colour:
        return None, None
    begins, ends = frames[0][1] == colour, frames[-1][1] == colour
    kind = colour if begins and ends else f'from_{colour}' if begins else f'to_{colour}' if ends else f'through_{colour}'
    peak = min(frames, key=lambda item: abs(item[0] - span['peak_sec']))
    if not peak[1] or abs(peak[0] - span['peak_sec']) > 0.05:
        return kind, None
    return kind, next((time for time, state in reversed(frames) if not state), None)


def leads(picture, sound, duration, *, brightness=None, limit=None):
    """Combine picture and loudness bursts into a bounded, spaced list of leads spread over the source.

    Every minute first gets up to ``LEADS_PER_MINUTE`` of its own strongest leads, so a busy stretch
    (many scene changes) cannot use up the budget of a long calm one. What is left of the budget then
    goes to the strongest remaining leads anywhere. Changes into, out of or through a black or white
    screen (loading, fades, blinks) are marked with ``screen``; ``sample_sec`` then names a frame of the
    change that is not black or white when the peak frame is.
    """
    found = []
    brightness = sorted(brightness or [])
    times = [item[0] for item in brightness]
    for span in bursts(picture, minimum=MIN_PICTURE_CHANGE, floor=1.0, step=1 / RATE):
        kind = 'scene_change' if span['samples'] == 1 and span['value'] >= SCENE_CHANGE else 'picture_change'
        screen, frame = _screen(brightness, times, span)
        found.append({**span, 'kind': kind, **({'screen': screen} if screen else {}),
                      **({'sample_sec': frame} if frame is not None else {})})
    for span in bursts(sound, minimum=MIN_LOUDNESS_DB, floor=1.5, step=AUDIO_STEP_SEC):
        found.append({**span, 'kind': 'loudness'})
    limit = limit if limit is not None else max(20, int(duration / 60 * LEADS_PER_MINUTE))
    kept = []

    def place(item):
        near = next((lead for lead in kept if abs(lead['peak_sec'] - item['peak_sec']) < LEAD_SPACING_SEC), None)
        if near:
            # The same moment measured both ways: keep one lead that says so.
            key = 'loudness' if item['kind'] == 'loudness' else 'picture_change'
            if key != ('loudness' if near['kind'] == 'loudness' else 'picture_change'):
                near.setdefault('also', {})[key] = {'z': item['z'], 'value': item['value'], 'baseline': item['baseline']}
            return False
        if len(kept) >= limit:
            return False
        kept.append(dict(item))
        return True
    order = lambda item: -item['z']
    windows = {}
    for item in found:
        windows.setdefault(int(item['peak_sec'] // SHARE_WINDOW_SEC), []).append(item)
    share = max(1, round(limit * SHARE_WINDOW_SEC / max(duration, SHARE_WINDOW_SEC)))
    placed = set()
    for window in sorted(windows):
        taken = 0
        for item in sorted(windows[window], key=order):
            if taken >= share:
                break
            if place(item):
                taken += 1
                placed.add(id(item))
    for item in sorted(found, key=order):
        if id(item) not in placed:
            place(item)
    return sorted(({
        'start_sec': item['start_sec'], 'end_sec': max(item['end_sec'], item['start_sec'] + 1e-3),
        'peak_sec': item['peak_sec'], 'kind': item['kind'], 'z': item['z'], 'value': item['value'],
        'baseline': item['baseline'], **({'also': item['also']} if item.get('also') else {}),
        **({key: item[key] for key in ('screen', 'sample_sec') if key in item}),
        'unit': 'dBFS' if item['kind'] == 'loudness' else 'mean_abs_grey_difference',
    } for item in kept), key=lambda item: item['peak_sec'])


def measure(ffmpeg, source, start, end, *, audio_sources=(), runner: Callable = subprocess.run):
    """Measure one source range. ``audio_sources`` is a list of (path, stream_index)."""
    if not all(math.isfinite(value) for value in (start, end)) or start < 0 or end <= start:
        raise ActivityError('측정할 원본 시간 범위가 올바르지 않습니다.')
    picture, brightness = picture_measurements(ffmpeg, source, start, end, runner=runner)
    sound = loudest([loudness(ffmpeg, path, start, end, stream=stream, runner=runner)
                     for path, stream in audio_sources])
    fine = loudest([loudness(ffmpeg, path, start, end, stream=stream, runner=runner, step=FINE_STEP_SEC)
                    for path, stream in audio_sources])
    return {'version': VERSION, 'start_sec': start, 'end_sec': end,
            'picture_change': [[time, round(value, 3)] for time, value in picture],
            'brightness': [[time, round(low, 1), round(high, 1)] for time, low, high in brightness],
            'loudness': [[time, round(value, 2)] for time, value in sound],
            'sound_spans': sound_spans(fine)}


def combine(parts, duration):
    """Join chunk measurements (in time order) and derive leads over the whole source."""
    picture, sound, brightness, heard = [], [], [], []
    for part in sorted(parts, key=lambda item: item['start_sec']):
        if part.get('version') != VERSION:
            raise ActivityError('측정 결과 형식이 다릅니다. 다시 측정하세요.')
        picture.extend((time, value) for time, value in part['picture_change'])
        brightness.extend((time, low, high) for time, low, high in part.get('brightness', []))
        sound.extend((time, value) for time, value in part['loudness'])
        for first, last in part.get('sound_spans', []):
            if heard and first <= heard[-1][1] + 1e-6:      # joined across a chunk boundary
                heard[-1][1] = max(heard[-1][1], last)
            else:
                heard.append([first, last])
    found = leads(picture, sound, duration, brightness=brightness)
    for lead in found:
        lead['basis'] = 'measured_activity'
        lead['limitation'] = ('화면 변화량·소리 크기가 주변보다 크게 바뀐 시각일 뿐, 무슨 일이 있었는지는 '
                              '알려 주지 않습니다.')
        if lead.get('screen'):
            lead['limitation'] += (' 검은(또는 흰) 화면으로 바뀌거나 그런 화면을 지나간 곳이라 로딩·페이드·깜빡임일 수 '
                                   '있습니다.')
    return {'version': VERSION, 'leads': found,
            'summary': {'picture_samples': len(picture), 'loudness_samples': len(sound),
                        'picture_rate_per_sec': RATE, 'loudness_step_sec': AUDIO_STEP_SEC,
                        'z_threshold': Z_THRESHOLD, 'baseline_window_sec': WINDOW_SEC * 2,
                        'busy_spans': busy_spans(picture, sound), 'audible_spans': audible_spans(sound),
                        'sound_spans': heard, 'sound_step_sec': FINE_STEP_SEC,
                        'sound_above_floor_db': SOUND_ABOVE_FLOOR_DB}}


def audible_spans(sound):
    """Where the loudest audio track is clearly above the quiet level around it, as merged [start, end].

    The quiet level is the 10th percentile of the loudness within FLOOR_WINDOW_SEC on each side (room
    tone, or a steady music or game-sound bed). Speech, laughter and sound effects stand
    AUDIBLE_ABOVE_FLOOR_DB or more above it."""
    return _above_floor(sound, AUDIBLE_ABOVE_FLOOR_DB, AUDIO_STEP_SEC)


def sound_spans(fine):
    """Where any sound stands SOUND_ABOVE_FLOOR_DB above the quiet level, every FINE_STEP_SEC (merged).

    Measured on a Korean read-speech clip with known sentence edges: at +6 dB over 0.05 s the found
    start and end of each sentence were within about 0.06 s of the samples, while +12 dB found some
    soft starts 0.6-0.9 s late."""
    return _above_floor(fine, SOUND_ABOVE_FLOOR_DB, FINE_STEP_SEC)


def _above_floor(sound, above_db, step):
    times = [time for time, _ in sound]
    values = [value for _, value in sound]
    spans, window, left, right = [], [], 0, 0
    for index, time in enumerate(times):
        while right < len(times) and times[right] <= time + FLOOR_WINDOW_SEC:
            bisect.insort(window, values[right])
            right += 1
        while times[left] < time - FLOOR_WINDOW_SEC:
            window.pop(bisect.bisect_left(window, values[left]))
            left += 1
        quiet = window[int(FLOOR_PERCENTILE * (len(window) - 1))]
        if values[index] <= SILENT_DB or values[index] < quiet + above_db:
            continue
        first, last = round(time - step / 2, 3), round(time + step / 2, 3)
        if spans and first <= spans[-1][1] + 1e-6:
            spans[-1][1] = last
        else:
            spans.append([first, last])
    return spans


def busy_spans(picture, sound):
    """Every picture-change and loudness burst (no lead budget) as [start, end, peak], in time order.

    Used to leave a silent pause alone when something may happen in it (backend/pause_tightening.py)."""
    spans = [*bursts(picture, minimum=MIN_PICTURE_CHANGE, floor=1.0, step=1 / RATE),
             *bursts(sound, minimum=MIN_LOUDNESS_DB, floor=1.5, step=AUDIO_STEP_SEC)]
    return sorted([round(span['start_sec'], 2), round(span['end_sec'], 2), round(span['peak_sec'], 2)]
                  for span in spans)


def sample_times(leads, chunk, interval, margin=0.5):
    """Lead peaks in a vision chunk that fall between its regular samples.

    The vision worker looks at start + (k + 0.5) * interval; a lead closer than
    ``margin`` seconds to one of those is already seen and is not sampled twice.
    """
    start, end = float(chunk['start_sec']), float(chunk['end_sec'])
    chosen = []
    for lead in leads:
        # A lead whose peak frame is a black/white screen is looked at on a frame of the change that is not.
        time = float(lead.get('sample_sec', lead['peak_sec']))
        if not start <= time < end:
            continue
        regular = start + (round((time - start) / interval - 0.5) + 0.5) * interval
        if abs(time - regular) < margin or any(abs(time - item['time']) < margin for item in chosen):
            continue
        detail = {key: lead[key] for key in ('kind', 'z', 'value', 'baseline', 'unit', 'start_sec', 'end_sec',
                                              'peak_sec', 'also', 'screen') if key in lead}
        chosen.append({'time': round(time, 4), 'measured_activity': detail})
    return chosen
