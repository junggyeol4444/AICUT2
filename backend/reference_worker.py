"""Analyse a public YouTube reference without writing the video or its frames to disk."""
import argparse
import json
import math
import os
import re
import shutil
import subprocess
import sys
from urllib.parse import urlsplit

if __package__:
    from .local_ai import chat
    from . import reference_signals as signals
else:
    from local_ai import chat
    import reference_signals as signals


class ReferenceAnalysisError(ValueError):
    """Messages of this type may be shown in the app. Never include signed URLs."""


KINDS = ('FRAMING', 'SUBTITLE', 'OVERLAY', 'COLOR', 'VISUAL_SEQUENCE')
SIGNAL_KINDS = ('TRANSITION', 'CUT_RHYTHM', 'SOUND', 'SOUND_PICTURE_SYNC')
OBSERVE = '''Describe visible editing evidence in this single frame in one concise Korean sentence:
composition, placement of graphics, emphasis, on-screen typography, or observable subject placement.
Use an empty string if there is no useful visible evidence. Do not infer what occurs between samples,
camera or subject motion, transitions, soundtrack, editor intent, or viewer response.'''
DERIVE = '''Derive optional transferable editing choices from the supplied sampled still-frame observations.
In Korean, state what was visible and when the choice might suit a new video. Do not claim sounds,
cut boundaries, motion, exact fonts, transitions, pacing, audience impact, or what happened between
samples. VISUAL_SEQUENCE requires distinct times and describes only the order of visible states.
Give only supported patterns and cite the exact sample IDs. Confidence is your estimate, never
a measured performance score. When observations do not support any choice return {"patterns":[]}.'''
DERIVE_SIGNAL = '''Derive optional transferable editing choices from the supplied measurements of a public video.
Each item is a measurement, not an editing decision: t* items are picture changes where an FFmpeg
scene-change score exceeded the user's threshold (ABRUPT = one frame, GRADUAL = consecutive frames with
the measured span and mean-luma numbers); r* summarises intervals between those changes; a* items are
loudness per window, optionally with the most similar CLAP sound descriptions (similarity, not detection);
o* items are short loudness rises above the user's dB threshold. In Korean, state what was measured and
when the choice might suit a new video. TRANSITION: how picture changes were made (abrupt or gradual,
toward dark or bright) using only the measured numbers. CUT_RHYTHM: change intervals. SOUND: loudness or
sound-description patterns. SOUND_PICTURE_SYNC requires both a picture-change item and a sound item at
overlapping or adjacent times. A measured change can also be a camera move, flash or graphic; say so
when unsure. Do not claim exact effect names, music titles, editor intent or audience impact. Cite the
exact item IDs. Confidence is your estimate, never a measured score. When nothing is supported return
{"patterns":[]}.'''


def _valid_id(value):
    return isinstance(value, str) and re.fullmatch(r'[A-Za-z0-9_-]{11}', value) is not None


def _finite(value):
    return type(value) in (int, float) and math.isfinite(value)


def youtube_info(video_id, tools_dir, media_format='bestvideo[protocol=https]/best[protocol=https]'):
    if not _valid_id(video_id):
        raise ReferenceAnalysisError('개별 YouTube 영상 ID를 확인해 주세요.')
    # Invoke the same isolated module path as the learning downloader, but request JSON only.
    command = [sys.executable, '-X', 'utf8', '-c',
               'import runpy,sys;sys.path.insert(0,sys.argv.pop(1));runpy.run_module("yt_dlp",run_name="__main__")',
               str(tools_dir), '--ignore-config', '--no-playlist', '--no-cache-dir', '--no-warnings',
               '--skip-download', '--dump-single-json', '--socket-timeout', '30',
               '-f', media_format]
    node = shutil.which('node')
    if node:
        command.extend(['--js-runtimes', 'node:' + node])
    command.extend(['--', 'https://www.youtube.com/watch?v=' + video_id])
    try:
        result = subprocess.run(command, capture_output=True, stdin=subprocess.DEVNULL, timeout=240,
                                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        if result.returncode:
            raise ReferenceAnalysisError('공개 영상 정보를 읽지 못했습니다. 링크와 YouTube 가져오기 도구를 확인해 주세요.')
        return json.loads(result.stdout)
    except (OSError, subprocess.TimeoutExpired, json.JSONDecodeError, UnicodeError):
        raise ReferenceAnalysisError('YouTube 공개 영상 정보를 가져오지 못했습니다.') from None


def public_video(info, video_id):
    if (not isinstance(info, dict) or info.get('id') != video_id or info.get('_type', 'video') != 'video'
            or info.get('availability') != 'public' or info.get('live_status') not in ('not_live', 'was_live')
            or info.get('is_live')):
        raise ReferenceAnalysisError('공개 상태가 확인된 일반 영상과 종료된 방송 다시보기만 분석할 수 있습니다.')
    duration = info.get('duration')
    if not _finite(duration) or duration <= 0:
        raise ReferenceAnalysisError('영상의 재생 길이를 확인할 수 없습니다.')
    stream = info.get('url')
    try:
        parsed = urlsplit(stream) if isinstance(stream, str) else None
        valid = (parsed and parsed.scheme == 'https' and parsed.port in (None, 443)
                 and parsed.username is None and parsed.password is None and parsed.hostname
                 and (parsed.hostname == 'googlevideo.com' or parsed.hostname.endswith('.googlevideo.com'))
                 and '\r' not in stream and '\n' not in stream)
    except ValueError:
        valid = False
    if not valid or info.get('protocol') != 'https' or info.get('vcodec') in (None, 'none'):
        raise ReferenceAnalysisError('공개 영상의 직접 재생 주소를 확인하지 못했습니다.')
    return stream, duration


def public_audio(info, video_id):
    """Validate the separately requested audio-only stream of the same public video."""
    if not isinstance(info, dict) or info.get('acodec') in (None, 'none'):
        raise ReferenceAnalysisError('공개 영상의 소리 재생 주소를 확인하지 못했습니다.')
    # The audio-only format has no video codec; reuse the public/stream checks.
    stream, duration = public_video({**info, 'vcodec': 'audio-only'}, video_id)
    return stream, duration


def read_frame(ffmpeg, stream, target, info):
    # Use the decoded presentation timestamp. A seek time is only a request and
    # may resolve to a later frame, especially in variable-frame-rate sources.
    command = [ffmpeg, '-hide_banner', '-nostdin', '-v', 'info', '-copyts', '-start_at_zero',
               '-ss', str(target), '-protocol_whitelist', 'https,tls,tcp', '-rw_timeout', '30000000',
               '-format_whitelist', 'mov,matroska,webm']
    user_agent = (info.get('http_headers') or {}).get('User-Agent')
    if isinstance(user_agent, str) and user_agent and '\r' not in user_agent and '\n' not in user_agent:
        command.extend(['-user_agent', user_agent])
    command.extend(['-i', stream, '-map', '0:v:0', '-an', '-sn', '-dn', '-frames:v', '1', '-vf',
                    f"select='gte(t,{target})',scale=960:960:force_original_aspect_ratio=decrease,showinfo=checksum=0",
                    '-fps_mode', 'passthrough', '-f', 'image2pipe', '-c:v', 'mjpeg', 'pipe:1'])
    # A global FFREPORT setting can otherwise write signed input URLs to disk.
    environment = {key: value for key, value in os.environ.items() if key.upper() != 'FFREPORT'}
    result = subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True, timeout=120, env=environment,
                            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    if result.returncode:
        raise ReferenceAnalysisError('YouTube 화면을 읽지 못했습니다. 공개 재생 가능 여부와 FFmpeg 설정을 확인해 주세요.')
    if not result.stdout:
        return None
    # showinfo's pts_time text is rounded. Use integer PTS and its exact filter clock.
    lines = result.stderr.decode('utf-8', 'replace').splitlines()
    clock = first = None
    for line in lines:
        if 'showinfo' not in line:
            continue
        if match := re.search(r'config in time_base:\s*(\d+)/(\d+)', line):
            clock = tuple(map(int, match.groups()))
        if match := re.search(r'\bn:\s*0\s+pts:\s*(-?\d+)\s', line):
            first = int(match[1])
            break
    if not clock or not all(clock) or first is None or first < 0:
        raise ReferenceAnalysisError('읽은 화면의 실제 표시 시각을 확인하지 못했습니다.')
    return first * clock[0] / clock[1], result.stdout


def _ask(*args, **kwargs):
    try:
        return chat(*args, **kwargs)
    except Exception:
        raise ReferenceAnalysisError('선택한 로컬 모델의 응답을 읽지 못했습니다. 실행 환경에서 모델을 확인해 주세요.') from None


def observe(model, image, second):
    schema = {'type': 'object', 'properties': {'visible': {'type': 'string', 'maxLength': 700}},
              'required': ['visible'], 'additionalProperties': False}
    value = _ask(model, OBSERVE, {'at_sec': second}, schema=schema, images=[image], keep_alive='5m')
    if not isinstance(value, dict) or not isinstance(value.get('visible'), str) or len(value['visible']) > 700:
        raise ReferenceAnalysisError('화면 모델이 관찰 결과를 올바르게 반환하지 않았습니다.')
    return value['visible'].strip()


def infer_patterns(model, samples):
    samples_by_id = {record['sample_id']: record for record in samples}
    fields = {'kind': {'type': 'string', 'enum': list(KINDS)}, 'title': {'type': 'string'},
              'description': {'type': 'string'}, 'confidence': {'type': 'number', 'minimum': 0, 'maximum': 1},
              'sample_ids': {'type': 'array', 'minItems': 1,
                             'items': {'type': 'string', 'enum': list(samples_by_id)}}}
    schema = {'type': 'object', 'properties': {'patterns': {'type': 'array', 'items': {
        'type': 'object', 'properties': fields, 'required': list(fields), 'additionalProperties': False}}},
        'required': ['patterns'], 'additionalProperties': False}
    value = _ask(model, DERIVE, {'samples': samples}, schema=schema, keep_alive='5m')
    if not isinstance(value, dict) or not isinstance(value.get('patterns'), list):
        raise ReferenceAnalysisError('내용 분석 모델이 제작 패턴 목록을 반환하지 않았습니다.')
    patterns = []
    for item in value['patterns']:
        if not isinstance(item, dict):
            raise ReferenceAnalysisError('내용 분석 모델의 패턴 형식이 올바르지 않습니다.')
        ids = item.get('sample_ids')
        if (item.get('kind') not in KINDS or not isinstance(ids, list) or not ids
                or any(not isinstance(i, str) or i not in samples_by_id for i in ids)
                or not all(isinstance(item.get(k), str) and item[k].strip() for k in ('title', 'description'))
                or not _finite(item.get('confidence')) or not 0 <= item['confidence'] <= 1):
            raise ReferenceAnalysisError('모델이 실제 관찰 화면과 연결되는 편집 패턴을 반환하지 않았습니다.')
        cited = set(ids)
        evidence = [sample for sample in samples if sample['sample_id'] in cited]
        if item['kind'] == 'VISUAL_SEQUENCE' and len(evidence) < 2:
            raise ReferenceAnalysisError('화면 순서를 판단하는 데 필요한 서로 다른 시각의 근거가 부족합니다.')
        patterns.append({key: item[key] for key in ('kind', 'title', 'description', 'confidence')}
                        | {'evidence': evidence})
    return patterns


def infer_signal_patterns(model, items):
    items_by_id = {record['sample_id']: record for record in items}
    fields = {'kind': {'type': 'string', 'enum': list(SIGNAL_KINDS)}, 'title': {'type': 'string'},
              'description': {'type': 'string'}, 'confidence': {'type': 'number', 'minimum': 0, 'maximum': 1},
              'sample_ids': {'type': 'array', 'minItems': 1,
                             'items': {'type': 'string', 'enum': list(items_by_id)}}}
    schema = {'type': 'object', 'properties': {'patterns': {'type': 'array', 'items': {
        'type': 'object', 'properties': fields, 'required': list(fields), 'additionalProperties': False}}},
        'required': ['patterns'], 'additionalProperties': False}
    value = _ask(model, DERIVE_SIGNAL, {'measurements': items}, schema=schema, keep_alive='5m')
    if not isinstance(value, dict) or not isinstance(value.get('patterns'), list):
        raise ReferenceAnalysisError('내용 분석 모델이 소리·전환 패턴 목록을 반환하지 않았습니다.')
    patterns = []
    for item in value['patterns']:
        ids = item.get('sample_ids') if isinstance(item, dict) else None
        if (not isinstance(item, dict) or item.get('kind') not in SIGNAL_KINDS or not isinstance(ids, list) or not ids
                or any(not isinstance(i, str) or i not in items_by_id for i in ids)
                or not all(isinstance(item.get(k), str) and item[k].strip() for k in ('title', 'description'))
                or not _finite(item.get('confidence')) or not 0 <= item['confidence'] <= 1):
            raise ReferenceAnalysisError('모델이 실제 측정값과 연결되는 소리·전환 패턴을 반환하지 않았습니다.')
        cited = set(ids)
        evidence = [record for record in items if record['sample_id'] in cited]
        prefixes = {record['sample_id'][0] for record in evidence}
        if item['kind'] == 'SOUND_PICTURE_SYNC' and not ('t' in prefixes and prefixes & {'a', 'o'}):
            raise ReferenceAnalysisError('소리와 화면 변화의 관계에는 화면 변화와 소리 측정 근거가 모두 필요합니다.')
        if item['kind'] == 'TRANSITION' and 't' not in prefixes:
            raise ReferenceAnalysisError('화면 전환 패턴에는 화면 변화 측정 근거가 필요합니다.')
        if item['kind'] == 'SOUND' and not prefixes & {'a', 'o'}:
            raise ReferenceAnalysisError('소리 패턴에는 소리 측정 근거가 필요합니다.')
        if item['kind'] == 'CUT_RHYTHM' and not prefixes & {'t', 'r'}:
            raise ReferenceAnalysisError('편집 간격 패턴에는 화면 변화 측정 근거가 필요합니다.')
        patterns.append({key: item[key] for key in ('kind', 'title', 'description', 'confidence')}
                        | {'evidence': evidence})
    return patterns


def _with_refresh(video_id, youtube_tools, media_format, validate, measure):
    """Run one full-stream measurement; refresh an expired signed address once."""
    info = youtube_info(video_id, youtube_tools, media_format)
    stream, duration = validate(info, video_id)
    try:
        return measure(stream, info), duration
    except signals.SignalAnalysisError:
        info = youtube_info(video_id, youtube_tools, media_format)
        stream, refreshed = validate(info, video_id)
        if refreshed != duration:
            raise ReferenceAnalysisError('분석 도중 공개 영상 길이가 달라졌습니다. 다시 분석해 주세요.')
        try:
            return measure(stream, info), duration
        except signals.SignalAnalysisError as error:
            raise ReferenceAnalysisError(str(error)) from None


def _audio_classifier(options):
    folder = options.get('audio_model_directory')
    if not folder:
        return None, None
    if __package__:
        from .style_worker import load_audio_model, audio_model_window_limit, configure_style_audio_device
        from .broadcast_audio_worker import DEFAULT_DESCRIPTIONS, model_scores
    else:
        from style_worker import load_audio_model, audio_model_window_limit, configure_style_audio_device
        from broadcast_audio_worker import DEFAULT_DESCRIPTIONS, model_scores
    try:
        processor, model = load_audio_model({'model_download_directory': folder,
                                             'allow_audio_model_download': options.get('allow_audio_model_download', False)})
        model = configure_style_audio_device(model, options.get('audio_device', 'cpu'))
        limit = audio_model_window_limit(processor)
    except (ValueError, OSError, ImportError) as error:
        raise ReferenceAnalysisError(str(error) if isinstance(error, ValueError) else
                                     '소리 분석 모델을 불러오지 못했습니다. 실행 환경을 확인해 주세요.') from None
    return (lambda samples: model_scores(samples, processor, model, DEFAULT_DESCRIPTIONS)), limit


def analyze_signals(video_id, model, ffmpeg, youtube_tools, options, duration, *, packet_characters=12000):
    """Measure picture changes and sound of the whole public video; nothing is written to disk."""
    evidence, summary = [], {}
    threshold = options.get('transition_threshold')
    if threshold is not None:
        frames, _ = _with_refresh(video_id, youtube_tools, 'bestvideo[protocol=https]/best[protocol=https]',
                                  public_video, lambda stream, info: signals.read_video_signal(ffmpeg, stream, info))
        events = signals.transition_candidates(frames, threshold)
        rhythm = signals.shot_lengths(events, duration)
        evidence.extend(signals.transition_evidence(events, threshold))
        if rhythm:
            evidence.append({'sample_id': 'r0', 'at_sec': 0.0, 'end_sec': float(duration), 'basis': rhythm['basis'],
                             'measurement': rhythm, 'observation': (
                                 f"측정한 화면 변화 사이 간격 {rhythm['count']}개 · 중앙값 {rhythm['median_sec']:.2f}초 · "
                                 f"최단 {rhythm['shortest_sec']:.2f}초 · 최장 {rhythm['longest_sec']:.2f}초.")})
        summary['picture_change'] = {
            'threshold_scene_score': threshold, 'measured_frame_count': len(frames),
            'abrupt_count': sum(event['shape'] == 'ABRUPT' for event in events),
            'gradual_count': sum(event['shape'] == 'GRADUAL' for event in events),
            'basis': 'ffmpeg_scene_score_on_160px_frames',
            'limitation': '장면 변화 점수가 기준을 넘은 지점입니다. 카메라 이동·번쩍임·그래픽 등장도 포함될 수 있으며 실제 편집 전환을 확정하지 않습니다.'}
    window = options.get('audio_window_sec')
    if window is not None:
        classify, limit = _audio_classifier(options)
        def measure(stream, info):
            return signals.audio_measurements(signals.audio_chunks(ffmpeg, stream, info), window,
                                              onset_rise_db=options.get('onset_rise_db'),
                                              classify=classify, classify_limit=limit)
        measured, _ = _with_refresh(video_id, youtube_tools, 'bestaudio[protocol=https]', public_audio, measure)
        if not measured['windows']:
            raise ReferenceAnalysisError('공개 영상의 소리를 읽지 못했습니다.')
        evidence.extend(signals.audio_evidence(measured, window))
        summary['sound'] = {
            'window_sec': window, 'window_count': len(measured['windows']),
            'measured_duration_sec': measured['duration_sec'],
            'onset_rise_db': options.get('onset_rise_db'), 'onset_count': len(measured['onsets']),
            'onset_frame_sec': signals.ONSET_FRAME_SEC,
            'description_model': 'clap-htsat-unfused' if classify else None,
            'basis': 'pcm_loudness_mono_48k' + ('+clap_audio_text_similarity' if classify else ''),
            'limitation': '음량과 소리 설명 유사도는 측정값입니다. 음악 제목·효과음 종류·삽입 여부를 확정하지 않습니다.'}
    patterns, packets = [], signals.evidence_packets(evidence, packet_characters)
    by_id = {item['sample_id']: item for item in evidence}
    for packet in packets:
        for pattern in infer_signal_patterns(model, packet):
            # Keep the full measurement with the cited item for later review.
            pattern['evidence'] = [by_id[item['sample_id']] for item in pattern['evidence']]
            patterns.append(pattern)
    summary['pattern_packet_count'] = len(packets)
    return patterns, summary


def analyze(video_id, model, vision_model, ffmpeg, interval, youtube_tools, *, packet_characters=12000,
            signal_options=None):
    try:
        signal_options = signals.validate_signal_options(signal_options)
    except signals.SignalAnalysisError as error:
        raise ReferenceAnalysisError(str(error)) from None
    if not _valid_id(video_id) or not _finite(interval) or interval <= 0:
        raise ReferenceAnalysisError('개별 YouTube 영상과 0보다 큰 화면 관찰 간격을 지정해 주세요.')
    if not model.strip() or not vision_model.strip():
        raise ReferenceAnalysisError('내용 분석 모델과 화면 분석 모델을 선택해 주세요.')
    info = youtube_info(video_id, youtube_tools)
    stream, duration = public_video(info, video_id)
    packet, patterns = [], []
    index = seen = missing = packet_count = duplicate_frames = 0
    last_time = None
    while (target := index * interval) < duration:
        if (index + 1) * interval <= target:
            raise ReferenceAnalysisError('원본 시각을 구분할 수 있도록 화면 관찰 간격을 늘려 주세요.')
        try:
            frame = read_frame(ffmpeg, stream, target, info)
        except ReferenceAnalysisError:
            # Signed stream addresses can expire during long local model calls.
            info = youtube_info(video_id, youtube_tools)
            stream, refreshed_duration = public_video(info, video_id)
            if refreshed_duration != duration:
                raise ReferenceAnalysisError('분석 도중 공개 영상 길이가 달라졌습니다. 다시 분석해 주세요.')
            frame = read_frame(ffmpeg, stream, target, info)
        index += 1
        if frame is None:
            missing += 1
            continue
        second, image = frame
        if second == last_time:
            duplicate_frames += 1
            continue
        if not _finite(second) or second < 0 or (last_time is not None and second < last_time):
            raise ReferenceAnalysisError('표본 화면의 시간 순서를 확인하지 못했습니다.')
        last_time = second
        description = observe(vision_model, image, second)
        seen += 1
        if not description:
            continue
        sample = {'sample_id': f's{index - 1}', 'at_sec': second, 'observation': description}
        if packet and len(json.dumps([*packet, sample], ensure_ascii=False)) > packet_characters:
            patterns.extend(infer_patterns(model, packet))
            packet_count += 1
            packet = []
        packet.append(sample)
    if not seen:
        raise ReferenceAnalysisError('분석할 공개 영상 화면을 읽지 못했습니다.')
    if packet:
        patterns.extend(infer_patterns(model, packet))
        packet_count += 1
    metadata = {key: info[key] for key in ('title', 'description', 'channel', 'upload_date')
                if isinstance(info.get(key), str)}
    metadata.update(duration_sec=duration, sample_interval_sec=interval, sample_count=seen,
                    sample_target_count=index, missed_sample_count=missing, duplicate_frame_count=duplicate_frames,
                    pattern_packet_count=packet_count, analysis_basis='sampled_video_frames',
                    analysis_model=model, vision_model=vision_model)
    if isinstance(info.get('categories'), list):
        metadata['categories'] = [name for name in info['categories'] if isinstance(name, str)]
    if signal_options:
        signal_patterns, metadata['signal_analysis'] = analyze_signals(
            video_id, model, ffmpeg, youtube_tools, signal_options, duration, packet_characters=packet_characters)
        patterns.extend(signal_patterns)
    thumbnail = info.get('thumbnail', '')
    if isinstance(thumbnail, str):
        image = urlsplit(thumbnail)
        if image.scheme == 'https' and image.hostname == 'i.ytimg.com' and video_id in image.path.split('/'):
            metadata['thumbnail_url'] = f'https://i.ytimg.com{image.path}'
    metrics = {key: info[raw] for key, raw in [('views', 'view_count'), ('comments', 'comment_count'),
                                                ('likes', 'like_count')]
               if type(info.get(raw)) is int and info[raw] >= 0}
    return {'video_id': video_id, 'channel_ref': info.get('channel_id') or info.get('channel'),
            'metadata': metadata, 'public_metrics': metrics, 'patterns': patterns, 'media_discarded': True}


def main():
    parser = argparse.ArgumentParser()
    for flag in ('video-id', 'model', 'vision-model', 'ffmpeg', 'youtube-tools'):
        parser.add_argument('--' + flag, required=True)
    parser.add_argument('--interval', required=True, type=float)
    parser.add_argument('--transition-threshold', type=float)
    parser.add_argument('--audio-window-sec', type=float)
    parser.add_argument('--onset-rise-db', type=float)
    parser.add_argument('--audio-model-directory')
    parser.add_argument('--audio-device', choices=('cpu', 'cuda'), default='cpu')
    parser.add_argument('--allow-audio-model-download', action='store_true')
    args = parser.parse_args()
    options = {key: value for key, value in {
        'transition_threshold': args.transition_threshold, 'audio_window_sec': args.audio_window_sec,
        'onset_rise_db': args.onset_rise_db, 'audio_model_directory': args.audio_model_directory}.items()
        if value is not None}
    if args.audio_model_directory:
        options.update(audio_device=args.audio_device, allow_audio_model_download=args.allow_audio_model_download)
    try:
        result = analyze(args.video_id, args.model, args.vision_model, args.ffmpeg, args.interval, args.youtube_tools,
                         signal_options=options)
        print(json.dumps(result, ensure_ascii=False, allow_nan=False))
    except (ReferenceAnalysisError, signals.SignalAnalysisError) as error:
        print('AICUT: ' + str(error), file=sys.stderr)
        return 1
    except Exception:
        print('AICUT: 공개 영상 분석을 마치지 못했습니다. 실행 환경과 네트워크 연결을 확인해 주세요.', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
