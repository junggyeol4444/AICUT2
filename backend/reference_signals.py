"""Measured picture-change and sound signals of a public YouTube reference.

Nothing here writes the reference video, its frames or its audio to disk. The
values are measurements (FFmpeg scene-change score, mean luma, PCM loudness and
optional CLAP text similarity). They are not editing labels: whether a measured
change is a cut, a designed transition or a camera move is left to the pattern
step and to the person reviewing the result. Every threshold is supplied by the
user; no unmeasured default threshold is applied.
"""
from __future__ import annotations

import math
import os
import re
import subprocess

FRAME_LINE = re.compile(r'^frame:\s*(\d+)\s+pts:\s*(-?\d+)\s+pts_time:\s*(-?[0-9.]+)')
SCENE_LINE = re.compile(r'^lavfi\.scene_score=([0-9.eE+-]+)')
LUMA_LINE = re.compile(r'^lavfi\.signalstats\.YAVG=([0-9.eE+-]+)')
# Fixed measurement resolution for short loudness changes. This is a sampling
# grid, not a quality threshold; the rise that counts is always user-given.
ONSET_FRAME_SEC = 0.02
SAMPLE_RATE = 48000


class SignalAnalysisError(ValueError):
    """Messages may be shown in the app. They never contain stream addresses."""


def _finite(value):
    return type(value) in (int, float) and math.isfinite(value)


def validate_signal_options(options):
    """Return normalized options. ``None`` disables a measurement."""
    if options is None:
        options = {}
    if not isinstance(options, dict):
        raise SignalAnalysisError('소리·전환 분석 설정이 올바르지 않습니다.')
    allowed = {'transition_threshold', 'audio_window_sec', 'onset_rise_db', 'audio_model_directory',
               'audio_device', 'allow_audio_model_download'}
    unknown = set(options) - allowed
    if unknown:
        raise SignalAnalysisError('지원하지 않는 소리·전환 분석 설정입니다: ' + ', '.join(sorted(unknown)))
    normalized = {}
    threshold = options.get('transition_threshold')
    if threshold is not None:
        if not _finite(threshold) or not 0 < threshold < 1:
            raise SignalAnalysisError('화면 전환 기준값은 0보다 크고 1보다 작은 장면 변화 점수여야 합니다.')
        normalized['transition_threshold'] = float(threshold)
    window = options.get('audio_window_sec')
    if window is not None:
        if not _finite(window) or window < ONSET_FRAME_SEC:
            raise SignalAnalysisError(f'소리 분석 간격은 {ONSET_FRAME_SEC}초 이상이어야 합니다.')
        normalized['audio_window_sec'] = float(window)
    rise = options.get('onset_rise_db')
    if rise is not None:
        if window is None:
            raise SignalAnalysisError('짧은 소리 변화를 찾으려면 소리 분석 간격도 지정하세요.')
        if not _finite(rise) or rise <= 0:
            raise SignalAnalysisError('짧은 소리 변화 기준은 0보다 큰 dB 값이어야 합니다.')
        normalized['onset_rise_db'] = float(rise)
    folder = options.get('audio_model_directory')
    if folder not in (None, ''):
        if window is None:
            raise SignalAnalysisError('소리 종류 비교 모델을 쓰려면 소리 분석 간격도 지정하세요.')
        if not isinstance(folder, str) or not os.path.isabs(folder):
            raise SignalAnalysisError('소리 분석 모델 폴더는 절대 경로여야 합니다.')
        normalized['audio_model_directory'] = folder
        device = options.get('audio_device', 'cpu')
        if device not in ('cpu', 'cuda'):
            raise SignalAnalysisError('소리 분석 장치는 CPU 또는 CUDA여야 합니다.')
        normalized['audio_device'] = device
        allow = options.get('allow_audio_model_download', False)
        if type(allow) is not bool:
            raise SignalAnalysisError('소리 분석 모델 다운로드 선택값이 올바르지 않습니다.')
        normalized['allow_audio_model_download'] = allow
    return normalized


def _environment():
    # A global FFREPORT setting can otherwise write signed input URLs to disk.
    return {key: value for key, value in os.environ.items() if key.upper() != 'FFREPORT'}


def _input_arguments(info):
    command = ['-protocol_whitelist', 'https,tls,tcp', '-rw_timeout', '30000000']
    user_agent = (info.get('http_headers') or {}).get('User-Agent')
    if isinstance(user_agent, str) and user_agent and '\r' not in user_agent and '\n' not in user_agent:
        command.extend(['-user_agent', user_agent])
    return command


def parse_video_signal(lines):
    """Parse ``metadata=print`` output into per-frame measurements in time order."""
    frames, current = [], None
    for raw in lines:
        line = raw.strip()
        if match := FRAME_LINE.match(line):
            if current is not None:
                frames.append(current)
            second = float(match[3])
            if not math.isfinite(second):
                raise SignalAnalysisError('화면 측정값의 표시 시각을 읽지 못했습니다.')
            current = {'at_sec': second, 'scene': None, 'luma': None}
        elif current is not None and (match := SCENE_LINE.match(line)):
            current['scene'] = float(match[1])
        elif current is not None and (match := LUMA_LINE.match(line)):
            current['luma'] = float(match[1])
    if current is not None:
        frames.append(current)
    previous = None
    for frame in frames:
        if (frame['scene'] is None or frame['luma'] is None or not math.isfinite(frame['scene'])
                or not math.isfinite(frame['luma']) or not 0 <= frame['scene'] <= 1):
            raise SignalAnalysisError('화면 변화 측정값이 일부 누락되어 결과를 저장하지 않습니다.')
        if previous is not None and frame['at_sec'] < previous:
            raise SignalAnalysisError('화면 측정값의 시간 순서를 확인하지 못했습니다.')
        previous = frame['at_sec']
    return frames


def transition_candidates(frames, threshold):
    """Group consecutive frames above the user threshold into change candidates.

    A single frame above the threshold is reported as an abrupt change; several
    consecutive frames as a gradual change with its measured span. Mean luma at
    the edges and the darkest point inside are kept as numbers so a reviewer can
    see e.g. a dip toward dark without the code naming it a fade.
    """
    if not 0 < threshold < 1:
        raise SignalAnalysisError('화면 전환 기준값이 올바르지 않습니다.')
    events, run = [], []

    def close(next_index):
        if not run:
            return
        first, last = run[0], run[-1]
        before = frames[first - 1] if first > 0 else None
        after = frames[next_index] if next_index < len(frames) else None
        inside = frames[first:last + 1]
        start = before['at_sec'] if before else frames[first]['at_sec']
        end = frames[last]['at_sec']
        darkest = min(inside, key=lambda item: item['luma'])
        events.append({
            'start_sec': start, 'end_sec': end, 'frame_count': len(inside),
            'shape': 'ABRUPT' if len(inside) == 1 else 'GRADUAL',
            'peak_scene_score': max(item['scene'] for item in inside),
            'luma_before': before['luma'] if before else None,
            'luma_after': after['luma'] if after else None,
            'luma_min': darkest['luma'], 'luma_min_at_sec': darkest['at_sec'],
        })
        run.clear()

    for index, frame in enumerate(frames):
        # The first decoded frame has no predecessor and always scores 0.
        if index and frame['scene'] > threshold:
            if run and run[-1] != index - 1:
                close(run[-1] + 1)
            run.append(index)
        elif run:
            close(index)
    close(len(frames))
    return events


def shot_lengths(events, duration):
    """Spans between measured changes; the first and last spans touch the video edges."""
    points = [0.0, *[event['end_sec'] for event in events], float(duration)]
    spans = [right - left for left, right in zip(points, points[1:]) if right > left]
    if not spans:
        return None
    ordered = sorted(spans)
    middle = len(ordered) // 2
    median = ordered[middle] if len(ordered) % 2 else (ordered[middle - 1] + ordered[middle]) / 2
    return {'count': len(spans), 'median_sec': median, 'shortest_sec': ordered[0],
            'longest_sec': ordered[-1], 'basis': 'intervals_between_measured_picture_changes'}


def read_video_signal(ffmpeg, stream, info, *, popen=subprocess.Popen):
    command = [ffmpeg, '-hide_banner', '-nostdin', '-v', 'error', *_input_arguments(info),
               '-format_whitelist', 'mov,matroska,webm', '-i', stream, '-map', '0:v:0', '-an', '-sn', '-dn',
               # One print filter: two filters writing the same pipe lose output.
               '-vf', "scale=160:-2,select='gte(scene,0)',signalstats,metadata=mode=print:file='pipe\\:1'",
               '-fps_mode', 'passthrough', '-f', 'null', '-']
    try:
        process = popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                        env=_environment(), creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    except OSError:
        raise SignalAnalysisError('FFmpeg를 실행하지 못했습니다. 실행 환경을 확인해 주세요.') from None
    try:
        frames = parse_video_signal(line.decode('utf-8', 'replace') for line in process.stdout)
    finally:
        process.stdout.close()
        code = process.wait()
    if code:
        raise SignalAnalysisError('YouTube 화면 변화를 끝까지 측정하지 못했습니다.')
    if len(frames) < 2:
        raise SignalAnalysisError('화면 변화를 비교할 만큼 화면을 읽지 못했습니다.')
    return frames


def _dbfs(values):
    import numpy as np
    if not len(values):
        return None
    energy = float(np.mean(np.square(values, dtype=np.float64)))
    return 20 * math.log10(math.sqrt(energy)) if energy > 0 else None


def audio_measurements(chunks, window_sec, *, onset_rise_db=None, classify=None, classify_limit=None):
    """Measure loudness per window from float32 mono 48 kHz PCM chunks.

    ``classify`` receives a window's samples and returns ranked CLAP
    descriptions. Windows longer than ``classify_limit`` seconds are compared
    with the model in equal parts so no sample is silently dropped.
    """
    import numpy as np
    window = max(1, round(window_sec * SAMPLE_RATE))
    frame = round(ONSET_FRAME_SEC * SAMPLE_RATE)
    pending = np.zeros(0, dtype=np.float32)
    windows, onsets = [], []
    previous_frame_db = None
    consumed = 0
    frame_cursor = 0
    frame_pending = np.zeros(0, dtype=np.float32)

    def emit(samples, start_index):
        start, end = start_index / SAMPLE_RATE, (start_index + len(samples)) / SAMPLE_RATE
        item = {'start_sec': start, 'end_sec': end, 'rms_dbfs': _dbfs(samples),
                'peak_dbfs': (20 * math.log10(float(np.max(np.abs(samples))))
                              if len(samples) and float(np.max(np.abs(samples))) > 0 else None)}
        if classify is not None:
            parts = 1
            if classify_limit:
                parts = max(1, math.ceil((len(samples) / SAMPLE_RATE) / classify_limit))
            ranked = []
            for piece in np.array_split(samples, parts):
                if len(piece):
                    ranked.append(classify(piece))
            item['ranked_descriptions'] = ranked[0] if len(ranked) == 1 else None
            if len(ranked) > 1:
                item['ranked_description_parts'] = ranked
        windows.append(item)

    for chunk in chunks:
        values = np.frombuffer(chunk, dtype='<f4')
        if not np.all(np.isfinite(values)):
            raise SignalAnalysisError('손상된 오디오 샘플이 있어 소리 분석 결과를 저장하지 않습니다.')
        if onset_rise_db is not None:
            frame_pending = np.concatenate([frame_pending, values])
            while len(frame_pending) >= frame:
                current = frame_pending[:frame]
                frame_pending = frame_pending[frame:]
                level = _dbfs(current)
                if (level is not None and previous_frame_db is not None
                        and level - previous_frame_db >= onset_rise_db):
                    onsets.append({'at_sec': frame_cursor / SAMPLE_RATE, 'rise_db': level - previous_frame_db,
                                   'level_dbfs': level})
                previous_frame_db = level if level is not None else previous_frame_db
                frame_cursor += frame
        pending = np.concatenate([pending, values])
        while len(pending) >= window:
            emit(pending[:window], consumed)
            consumed += window
            pending = pending[window:]
    if len(pending):
        emit(pending, consumed)
        consumed += len(pending)
    return {'windows': windows, 'onsets': onsets, 'duration_sec': consumed / SAMPLE_RATE}


def audio_chunks(ffmpeg, stream, info, *, popen=subprocess.Popen, chunk_bytes=SAMPLE_RATE * 4):
    command = [ffmpeg, '-hide_banner', '-nostdin', '-v', 'error', *_input_arguments(info),
               '-format_whitelist', 'mov,matroska,webm,mp4,m4a', '-i', stream, '-map', '0:a:0', '-vn', '-sn', '-dn',
               '-ac', '1', '-ar', str(SAMPLE_RATE), '-f', 'f32le', 'pipe:1']
    try:
        process = popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                        env=_environment(), creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    except OSError:
        raise SignalAnalysisError('FFmpeg를 실행하지 못했습니다. 실행 환경을 확인해 주세요.') from None
    remainder = b''
    finished = False
    try:
        while True:
            data = process.stdout.read(chunk_bytes)
            if not data:
                break
            data = remainder + data
            usable = len(data) - len(data) % 4
            remainder = data[usable:]
            if usable:
                yield data[:usable]
        finished = True
    finally:
        if not finished:
            process.kill()
        process.stdout.close()
        code = process.wait()
    if code or remainder:
        raise SignalAnalysisError('YouTube 소리를 끝까지 읽지 못했습니다. 일부만 측정한 결과는 저장하지 않습니다.')


def transition_evidence(events, threshold):
    evidence = []
    for index, event in enumerate(events):
        span = event['end_sec'] - event['start_sec']
        luma = []
        if event['luma_before'] is not None and event['luma_after'] is not None:
            luma.append(f"평균 밝기 {event['luma_before']:.0f}→{event['luma_after']:.0f}")
        if event['shape'] == 'GRADUAL':
            luma.append(f"구간 최저 밝기 {event['luma_min']:.0f}({event['luma_min_at_sec']:.2f}초)")
            text = (f"장면 변화 점수가 {event['frame_count']}개 연속 화면({span:.2f}초) 동안 기준 {threshold:g}을 넘었습니다"
                    f"(최고 {event['peak_scene_score']:.2f}).")
        else:
            text = f"장면 변화 점수가 한 화면에서 기준 {threshold:g}을 넘었습니다(점수 {event['peak_scene_score']:.2f})."
        if luma:
            text += ' ' + ', '.join(luma) + '.'
        evidence.append({'sample_id': f't{index}', 'at_sec': event['start_sec'], 'end_sec': event['end_sec'],
                         'basis': 'ffmpeg_scene_score', 'measurement': event, 'observation': text})
    return evidence


def audio_evidence(measured, window_sec):
    evidence = []
    for index, item in enumerate(measured['windows']):
        level = '무음(신호 없음)' if item['rms_dbfs'] is None else f"평균 음량 {item['rms_dbfs']:.1f} dBFS"
        text = f"{item['start_sec']:.1f}–{item['end_sec']:.1f}초 {level}"
        ranked = item.get('ranked_descriptions')
        if ranked:
            text += ' · 가장 비슷한 소리 설명: ' + ', '.join(row['description'] for row in ranked[:3])
        evidence.append({'sample_id': f'a{index}', 'at_sec': item['start_sec'], 'end_sec': item['end_sec'],
                         'basis': 'pcm_loudness' + ('+clap_audio_text_similarity' if 'ranked_descriptions' in item else ''),
                         'measurement': item, 'observation': text + '.'})
    for index, onset in enumerate(measured['onsets']):
        evidence.append({'sample_id': f'o{index}', 'at_sec': onset['at_sec'],
                         'end_sec': onset['at_sec'] + ONSET_FRAME_SEC, 'basis': 'pcm_short_loudness_rise',
                         'measurement': onset,
                         'observation': (f"{onset['at_sec']:.2f}초에 {ONSET_FRAME_SEC:g}초 단위 음량이 직전보다 "
                                         f"{onset['rise_db']:.1f} dB 커졌습니다.")})
    return sorted(evidence, key=lambda row: (row['at_sec'], row['sample_id']))


def evidence_packets(evidence, packet_characters):
    """Split time-ordered measurements so each model request stays bounded."""
    import json
    packets, packet = [], []
    for item in sorted(evidence, key=lambda row: (row['at_sec'], row['sample_id'])):
        compact = {key: item[key] for key in ('sample_id', 'at_sec', 'end_sec', 'basis', 'observation')}
        if packet and len(json.dumps([*packet, compact], ensure_ascii=False)) > packet_characters:
            packets.append(packet)
            packet = []
        packet.append(compact)
    if packet:
        packets.append(packet)
    return packets
