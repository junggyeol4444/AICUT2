"""Measure the editing of one finished video: cuts, burned-in captions and sound effects.

Runs with the Python chosen in the app (torch + transformers), like style_worker.py.
Reads a request JSON and writes a result JSON; progress lines go to stdout.

Text on screen is read with PaddleOCR's PP-OCRv5 models through transformers (detection
plus Korean recognition). Sudden sounds are ranked against sound-effect descriptions with
CLAP. No model is downloaded unless the request allows it.
"""
from __future__ import annotations

import argparse
import json
import math
import subprocess
import sys
import time
from pathlib import Path

if __package__:
    from . import font_identification as fonts_rank
    from . import reference_style as rs
    from .style_worker import load_audio_model
else:
    import font_identification as fonts_rank
    import reference_style as rs
    from style_worker import load_audio_model

DETECTION_MODEL = 'PaddlePaddle/PP-OCRv5_mobile_det_safetensors'
RECOGNITION_MODEL = 'PaddlePaddle/korean_PP-OCRv5_mobile_rec_safetensors'
LOCAL_DETECTION_FOLDER = 'aicut-text-detection'
LOCAL_RECOGNITION_FOLDER = 'aicut-text-recognition'
MAX_READ_WIDTH = 1920
MAX_SCORED_ONSETS = 400
EFFECT_WINDOW_SEC = 0.6   # short, so the next sound does not leak into the window


PROGRESS_FILE = None


def progress(message):
    """Latest step for the app (a small file it reads while this runs) and the console."""
    print(message, flush=True)
    if PROGRESS_FILE:
        try:
            Path(PROGRESS_FILE).write_text(message, encoding='utf-8')
        except OSError:
            pass


def _model(root, local_folder, name):
    local = root / local_folder
    return str(local) if (local / 'config.json').is_file() else name


def load_reader(model_directory, allow_download, device):
    folder = str(model_directory or '')
    if not folder.strip() or not Path(folder).is_absolute():
        raise ValueError('실행 환경에서 모델 저장 폴더를 지정하세요. 글자 읽기 모델도 이 폴더를 사용합니다.')
    root = Path(folder)
    options = {'cache_dir': str(root / '.cache' / 'huggingface' / 'hub'), 'local_files_only': not allow_download}
    try:
        import torch
        from transformers import AutoModelForObjectDetection, AutoModelForTextRecognition
    except ImportError as error:
        raise ValueError('설치된 transformers가 PP-OCRv5 글자 읽기 모델을 지원하지 않습니다. '
                         '실행 환경 Python에서 transformers를 업데이트하세요(pip install -U transformers).') from error
    detection_name = _model(root, LOCAL_DETECTION_FOLDER, DETECTION_MODEL)
    recognition_name = _model(root, LOCAL_RECOGNITION_FOLDER, RECOGNITION_MODEL)
    try:
        detector = AutoModelForObjectDetection.from_pretrained(detection_name, use_safetensors=True, **options).eval()
        reader = AutoModelForTextRecognition.from_pretrained(recognition_name, use_safetensors=True, **options).eval()
        if Path(recognition_name).is_dir():
            config = Path(recognition_name) / 'preprocessor_config.json'
        else:
            from huggingface_hub import hf_hub_download
            config = hf_hub_download(recognition_name, 'preprocessor_config.json', cache_dir=options['cache_dir'],
                                     local_files_only=options['local_files_only'])
        characters = json.loads(Path(config).read_text(encoding='utf-8'))['character_list']
    except (OSError, KeyError, ValueError) as error:
        if options['local_files_only']:
            raise ValueError('모델 폴더에 글자 읽기 모델이 없습니다. 학습 화면에서 글자 읽기 모델 다운로드를 허용하거나 '
                             f'모델 폴더 안에 {LOCAL_DETECTION_FOLDER}·{LOCAL_RECOGNITION_FOLDER} 폴더를 넣어 주세요.') from error
        raise
    if device == 'cuda':
        if not torch.cuda.is_available():
            raise ValueError('선택한 CUDA 장치를 사용할 수 없습니다. 실행 환경을 확인하세요.')
        detector, reader = detector.to('cuda'), reader.to('cuda')
    return detector, reader, characters, {'detection': detection_name, 'recognition': recognition_name}


def _every(native_fps, wanted_fps):
    """Read every n-th decoded frame: the n and the resulting rate. Frame n of a constant-rate file is at n / fps,
    so sample times are exact (FFmpeg's fps filter would move a frame by up to half a sample)."""
    step = max(1, int(round(native_fps / wanted_fps)))
    return step, native_fps / step


def _frames(ffmpeg, path, step, scale, width, height, channels):
    select = f"select='not(mod(n\\,{step}))'," if step > 1 else ''
    command = [ffmpeg, '-hide_banner', '-nostdin', '-v', 'error', '-i', str(path), '-map', '0:v:0', '-an', '-sn',
               '-vf', f'{select}{scale}', '-fps_mode', 'passthrough',
               '-pix_fmt', 'rgb24' if channels == 3 else 'gray', '-f', 'rawvideo', '-']
    import numpy as np
    process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL,
                               creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    size = width * height * channels
    try:
        while True:
            chunk = process.stdout.read(size)
            if len(chunk) < size:
                break
            frame = np.frombuffer(chunk, np.uint8)
            yield frame.reshape(height, width, channels) if channels == 3 else frame.reshape(height, width)
    finally:
        process.stdout.close()
        error = process.stderr.read().decode('utf-8', 'replace')
        if process.wait() and not error.strip().endswith('Broken pipe'):
            raise ValueError('영상을 읽지 못했습니다: ' + error[-1500:])


def read_text(frame, detector, reader, characters, side):
    """Text pieces (box, text, score, characters) in one RGB frame."""
    import numpy as np
    import torch
    from PIL import Image
    height, width = frame.shape[:2]
    ratio = min(1.0, side / max(width, height))
    small_width = max(32, int(round(width * ratio / 32) * 32))
    small_height = max(32, int(round(height * ratio / 32) * 32))
    image = Image.fromarray(frame)
    small = np.asarray(image.resize((small_width, small_height), Image.BILINEAR), np.float32) / 255
    normalized = (small - np.array(rs.DETECTION_MEAN, np.float32)) / np.array(rs.DETECTION_STD, np.float32)
    device = next(detector.parameters()).device
    tensor = torch.from_numpy(normalized[:, :, ::-1].transpose(2, 0, 1).copy())[None].to(device)
    with torch.inference_mode():
        probability = detector(pixel_values=tensor).last_hidden_state[0, 0].float().cpu().numpy()
    pieces = []
    for x0, y0, x1, y1, score in rs.text_boxes(probability, width / small_width, height / small_height):
        x0, y0 = int(x0), int(y0)
        x1, y1 = min(width, int(round(x1))), min(height, int(round(y1)))
        if x1 - x0 < 4 or y1 - y0 < 4:
            continue
        crop = image.crop((x0, y0, x1, y1))
        input_width = rs.recognition_width(*crop.size)
        resized = np.asarray(crop.resize((input_width, rs.RECOGNITION_HEIGHT), Image.BILINEAR), np.float32) / 255
        values = (resized - 0.5) / 0.5
        if input_width < rs.RECOGNITION_MIN_WIDTH:
            values = np.concatenate([values, np.zeros((rs.RECOGNITION_HEIGHT, rs.RECOGNITION_MIN_WIDTH - input_width, 3),
                                                      np.float32)], axis=1)
        tensor = torch.from_numpy(values.transpose(2, 0, 1).copy())[None].to(next(reader.parameters()).device)
        with torch.inference_mode():
            probabilities = reader(pixel_values=tensor).last_hidden_state[0].float().cpu().numpy()
        decoded = rs.ctc_decode(probabilities, characters, left=x0, width=x1 - x0, input_width=input_width)
        if decoded['text'].strip() and decoded['score'] >= 0.5:
            pieces.append({'box': [x0, y0, x1, y1], 'text': decoded['text'], 'score': decoded['score'],
                           'chars': decoded['chars']})
    return pieces


def measure_look(frame, block):
    """Caption look from the frame where it was read."""
    height, width = frame.shape[:2]
    x0, y0, x1, y1 = block['box']
    line_height = min(line['box'][3] - line['box'][1] for line in block['lines'])
    pad = max(4, int(0.4 * line_height))
    left, top = max(0, int(x0) - pad), max(0, int(y0) - pad)
    right, bottom = min(width, int(x1) + pad), min(height, int(y1) + pad)
    lines = [{'box': [line['box'][0] - left, line['box'][1] - top, line['box'][2] - left, line['box'][3] - top],
              'chars': [{**character, 'x': character['x'] - left} for piece in line['pieces'] for character in piece['chars']]}
             for line in block['lines']]
    return rs.caption_look(frame[top:bottom, left:right], lines, height)


def caption_pass(request, size, reader_models):
    ffmpeg, video = request['ffmpeg'], request['video']
    step, rate = _every(float(request.get('frame_rate') or 30.0), float(request['ocr'].get('sample_fps') or 2.0))
    side = int(request['ocr'].get('detection_side') or 736)
    width, height = size
    detector, reader, characters = reader_models
    tracker = rs.CaptionTracker(1 / rate)
    looks = {}
    duration = float(request['duration_sec'])
    total = max(1, int(duration * rate))
    for index, frame in enumerate(_frames(ffmpeg, video, step, f'scale={width}:{height}', width, height, 3)):
        time_sec = index / rate
        blocks = [block for block in rs.text_blocks(rs.text_lines(read_text(frame, detector, reader, characters, side)))
                  if rs.normalized_text(block['text'])]
        before = {id(track): track['best'] for track in tracker.active}
        tracker.add(time_sec, blocks)
        for track in tracker.active:
            if before.get(id(track)) is not track['best'] or id(track) not in looks:
                looks[id(track)] = measure_look(frame, track['best'])
        if index % max(1, int(rate * 30)) == 0:
            progress(f'자막 읽는 중 {min(100, round(100 * index / total))}% ({time_sec:.0f}/{duration:.0f}초)')
    tracks = tracker.finish()
    for track in tracks:
        track['look'] = looks.get(id(track))
        best = track.pop('best')
        track['score'] = best['score']
        track['lines'] = [{'box': [round(v, 1) for v in line['box']], 'text': line['text']} for line in best['lines']]
        track['box'] = [round(v, 1) for v in track['box']]
    tracks, dropped = confident_tracks(tracks)
    request.setdefault('_notes', {})['low_score_reads'] = dropped
    return tracks, rate


def confident_tracks(tracks):
    """Reads seen at least once with MIN_TRACK_SCORE confidence, and how many were left out.

    Texture read as letters: on a measured street scene '2K'/'K' scored 0.50-0.60 next to captions
    scored 0.87 and more."""
    kept = [track for track in tracks if track['score'] >= MIN_TRACK_SCORE]
    return kept, len(tracks) - len(kept)


MAX_ENTRANCES = 24
MIN_TRACK_SCORE = 0.7      # a text read never seen with at least this confidence is not counted as a caption


def _clip(ffmpeg, path, start, length, scale, crop):
    """Gray frames of one region at the file's own frame rate, from ``start`` for ``length`` seconds."""
    import numpy as np
    x, y, width, height = crop
    command = [ffmpeg, '-hide_banner', '-nostdin', '-v', 'error', '-ss', f'{max(0.0, start):.3f}', '-t', f'{length:.3f}',
               '-i', str(path), '-map', '0:v:0', '-an', '-sn', '-vf', f'{scale},crop={width}:{height}:{x}:{y},format=gray',
               '-f', 'rawvideo', '-']
    result = subprocess.run(command, capture_output=True, stdin=subprocess.DEVNULL,
                            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    if result.returncode:
        raise ValueError('자막 등장 부분을 읽지 못했습니다: ' + result.stderr.decode('utf-8', 'replace')[-800:])
    size = width * height
    raw = result.stdout
    return [np.frombuffer(raw, np.uint8, size, offset).reshape(height, width).astype(np.float32)
            for offset in range(0, len(raw) - size + 1, size)]


def _entrance_choice(tracks, width, height, limit=None):
    """Up to MAX_ENTRANCES captions spread over the screen regions captions used, then over time.

    Taking them evenly over time alone left a few reaction captions in a corner unmeasured next to
    a hundred speech captions at the bottom: each region now gets its turn."""
    limit = MAX_ENTRANCES if limit is None else limit
    if len(tracks) <= limit:
        return list(tracks)
    _, owners = caption_regions(tracks, width, height)
    regions = {}
    for track, owner in zip(tracks, owners):
        regions.setdefault(owner, []).append(track)
    queues = sorted(regions.values(), key=len)
    shares, left = [], limit
    for position, queue in enumerate(queues):
        share = min(len(queue), left // (len(queues) - position))
        shares.append(share)
        left -= share
    chosen = []
    for queue, share in zip(queues, shares):
        step = len(queue) / share if share else 0
        chosen += [queue[int(index * step)] for index in range(share)]
    return sorted(chosen, key=lambda track: track['start_sec'])


def entrance_pass(request, tracks, size):
    """How captions came on screen: each measured caption gets ``entrance`` (pop / slide / turn / turn while growing / shake sideways or up and down / fade /
    typing / none).

    Reads the caption's region at the file's own frame rate from ENTRANCE_BEFORE_SEC before its
    tracked start to ENTRANCE_AFTER_SEC after it, and follows the settled caption's edges back in time
    (backend/reference_style.py). At most MAX_ENTRANCES captions lasting 1 s or more are measured."""
    import numpy as np
    width, height = size
    fps = float(request.get('frame_rate') or 30.0)
    chosen = _entrance_choice([track for track in tracks if track['end_sec'] - track['start_sec'] >= 1.0], width, height)
    for count, track in enumerate(chosen):
        x0, y0, x1, y1 = track['box']
        box_height = max(4.0, y1 - y0)
        entrance = _entrance_of(request, track, size, fps, box_height, tall=False)
        if entrance and _turned_far(entrance):
            # Turned by more than the region holds (a caption turned upright is as tall as it is wide):
            # measured again in a region that holds it at any angle.
            again = _entrance_of(request, track, size, fps, box_height, tall=True)
            # Kept when it saw the turn at least as far: the taller region only adds what the first cut off.
            if (again and again['kind'] in ('rotate', 'pop_rotate')
                    and abs(again['start_degrees']) >= abs(entrance.get('start_degrees') or 0)):
                entrance = again
        if entrance:
            if entrance.get('shift_ratio') is not None:
                entrance['shift_frame_ratio'] = round(entrance['shift_ratio'] * box_height / height, 4)
            if entrance.get('shake_ratio') is not None:
                # A shake's size as a share of the frame's width (sideways) or height (up and down).
                across = height if entrance['kind'] == 'shake_vertical' else width
                entrance['shake_frame_ratio'] = round(entrance['shake_ratio'] * box_height / across, 4)
            letters = len(''.join(str(track.get('text') or '').split()))
            if entrance['kind'] == 'typing' and letters:
                # Typing speed in letters per second: the read text's letters times the drawn share per second.
                entrance['chars_per_sec'] = round(entrance['reveal_per_sec'] * letters, 2)
            track['entrance'] = entrance
        if count % 6 == 0:
            progress(f'자막 등장 방식 재는 중 {count + 1}/{len(chosen)}')
    return tracks


TURNED_FAR_DEGREES = 45      # a caption turned this far may reach out of the normal entrance region


def _turned_far(entrance):
    if entrance['kind'] in ('rotate', 'pop_rotate'):
        return abs(entrance.get('start_degrees') or 0) >= TURNED_FAR_DEGREES
    return entrance['kind'] == 'other' and abs(entrance.get('largest_turn') or 0) >= TURNED_FAR_DEGREES


def _entrance_of(request, track, size, fps, box_height, *, tall):
    """One caption's entrance (backend/reference_style.py classify_entrance), or None. ``tall``: the region reaches half the caption's width above and below its middle
    as well, so a caption turned upright stays inside it."""
    import numpy as np
    width, height = size
    x0, y0, x1, y1 = track['box']
    pad, reach = 0.2 * box_height, rs.ENTRANCE_REACH * box_height
    above = below = reach
    if tall:
        half = (x1 - x0) / 2 + pad
        middle = (y0 + y1) / 2
        above, below = max(reach, half - (middle - y0) + pad), max(reach, half - (y1 - middle) + pad)
    left, top = max(0, int(x0 - pad - 0.1 * (x1 - x0))), max(0, int(y0 - pad - above))
    right, bottom = min(width, int(x1 + pad + 0.1 * (x1 - x0))), min(height, int(y1 + pad + below))
    # Halve big regions: the edges of a caption survive it and the search is four times faster.
    factor = 2 if box_height >= 40 else 1
    start = track['start_sec'] - rs.ENTRANCE_BEFORE_SEC
    frames = _clip(request['ffmpeg'], request['video'], start,
                   rs.ENTRANCE_BEFORE_SEC + min(rs.ENTRANCE_AFTER_SEC, track['end_sec'] - track['start_sec'] - 0.1),
                   f'scale={width}:{height}', (left, top, right - left, bottom - top))
    if len(frames) < 4:
        return None
    if factor == 2:
        frames = [rs._small(frame) for frame in frames]
    edges = [rs.edge_map(frame) for frame in frames]
    # The settled caption's own edges: the median over its last frames keeps the still caption and
    # weakens a moving background behind it.
    settled = np.median(np.stack(edges[-min(8, max(1, len(edges) // 4)):]), axis=0)
    box = [int((x0 - pad - left) / factor), int((y0 - pad - top) / factor),
           int((x1 + pad - left) / factor), int((y1 + pad - top) / factor)]
    template = settled[max(0, box[1]):box[3], max(0, box[0]):box[2]]
    if template.size < 16 or float(template.std()) < 1.0:
        return None
    centre = ((box[0] + box[2]) / 2, (box[1] + box[3]) / 2)
    rows = [rs.match_entrance(frame, template, centre, reach / factor) for frame in edges]
    reveals = [rs.reveal_profile(frame, template, centre) for frame in edges]
    return rs.classify_entrance(rows, fps, box_height / factor, reveals)


MAX_FONT_SAMPLES = 4         # one-line captions per group compared with every installed font
MIN_FONT_LETTERS = 4         # shorter reads ('헉!') gave no useful ranking on a measured clip
FONT_CANDIDATES = 5


def _line_png(ffmpeg, video, at_sec, box, size):
    """One caption line's region (read-size pixels, a little margin) as PNG bytes."""
    width, height = size
    x0, y0, x1, y1 = (int(round(value)) for value in box)
    pad = max(2, int(0.15 * (y1 - y0)))
    x0, y0, x1, y1 = max(0, x0 - pad), max(0, y0 - pad), min(width, x1 + pad), min(height, y1 + pad)
    result = subprocess.run([ffmpeg, '-hide_banner', '-nostdin', '-v', 'error', '-ss', f'{max(0.0, at_sec):.3f}', '-i', str(video),
                             '-frames:v', '1', '-vf', f'scale={width}:{height},crop={x1 - x0}:{y1 - y0}:{x0}:{y0}',
                             '-f', 'image2pipe', '-c:v', 'png', 'pipe:1'],
                            capture_output=True, stdin=subprocess.DEVNULL, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    return result.stdout if result.returncode == 0 else b''


def font_pass(request, groups, size, fonts=None):
    """Installed fonts ranked by glyph shape against a few one-line captions of each group.

    Each caption's line is drawn with every installed font and compared with the read picture
    (backend/font_identification.py); a font's score is its mean over the captions it could draw.
    This proposes candidates for the user to confirm; it never names the original font."""
    fonts = fonts_rank.font_files(fonts_rank.default_font_directories()) if fonts is None else fonts
    if not fonts:
        return {}
    found = {}
    for key, tracks in groups.items():
        picked = sorted([track for track in tracks if len(track.get('lines') or []) == 1 and track.get('best_sec') is not None
                         and len(''.join(str(track['lines'][0].get('text') or '').split())) >= MIN_FONT_LETTERS],
                        key=lambda track: -float(track.get('score') or 0))[:MAX_FONT_SAMPLES]
        scores, measured = {}, 0
        for track in picked:
            picture = _line_png(request['ffmpeg'], request['video'], float(track['best_sec']), track['lines'][0]['box'], size)
            if not picture:
                continue
            try:
                ranked = fonts_rank.rank_fonts(picture, track['lines'][0]['text'], fonts, limit=len(fonts))
            except fonts_rank.FontIdentificationError:
                continue
            measured += 1
            for item in ranked['candidates']:
                scores.setdefault(item['font_name'], (item.get('family'), item.get('style'), []))[2].append(item['shape_similarity'])
        if measured:
            ranking = sorted(((sum(values) / len(values), name, family, style) for name, (family, style, values) in scores.items()
                              if len(values) == measured), key=lambda item: (-item[0], item[1]))[:FONT_CANDIDATES]
            found[key] = {'measured': measured, 'candidates': [
                {'font_name': name, 'family': family, 'style': style, 'similarity': round(score, 3)}
                for score, name, family, style in ranking]}
        progress(f'자막 글꼴 후보 비교 ({key}) {measured}개')
    return found


def caption_regions(tracks, width, height, limit=60):
    """Distinct screen regions captions used, to time their changes in the cut pass."""
    regions, owners = [], []
    for track in tracks:
        x0, y0, x1, y1 = track['box']
        box = (x0 / width, y0 / height, x1 / width, y1 / height)
        for position, region in enumerate(regions):
            if rs._iou(region, box) >= 0.5:
                owners.append(position)
                break
        else:
            if len(regions) < limit:
                regions.append(box)
                owners.append(len(regions) - 1)
            else:
                owners.append(None)
    return regions, owners


def cut_pass(request, regions):
    height, width = rs.CUT_FRAME
    step, fps = _every(float(request.get('frame_rate') or 30.0), 30.0)
    detector = rs.CutDetector(fps, regions=regions)
    duration = float(request['duration_sec'])
    for index, frame in enumerate(_frames(request['ffmpeg'], request['video'], step, f'scale={width}:{height}',
                                          width, height, 1)):
        detector.push(frame)
        if index % int(fps * 60) == 0:
            progress(f'컷 찾는 중 {min(100, round(100 * index / max(1, duration * fps)))}%')
    return detector.finish(), detector.region_differences, fps


def _audio(ffmpeg, video, track, rate):
    import numpy as np
    command = [ffmpeg, '-hide_banner', '-nostdin', '-v', 'error', '-i', str(video), '-map', f'0:a:{track}', '-vn',
               '-ac', '1', '-ar', str(rate), '-f', 'f32le', '-']
    result = subprocess.run(command, capture_output=True, stdin=subprocess.DEVNULL,
                            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    if result.returncode:
        raise ValueError('소리를 읽지 못했습니다: ' + result.stderr.decode('utf-8', 'replace')[-1500:])
    return np.frombuffer(result.stdout, np.float32)


def _windows(ffmpeg, video, track, starts, length_sec=1.0, rate=48000):
    """One-second windows at the given (sorted) start times, read from a single streamed decode."""
    import numpy as np
    command = [ffmpeg, '-hide_banner', '-nostdin', '-v', 'error', '-i', str(video), '-map', f'0:a:{track}', '-vn',
               '-ac', '1', '-ar', str(rate), '-f', 'f32le', '-']
    process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
                               creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    length = int(length_sec * rate)
    wanted = [(max(0, int(start * rate)), position) for position, start in enumerate(starts)]
    windows = [np.zeros(length, np.float32) for _ in starts]
    offset, pending = 0, 0
    try:
        while pending < len(wanted):
            block = process.stdout.read(rate * 4 * 10)
            if not block:
                break
            values = np.frombuffer(block[:len(block) // 4 * 4], np.float32)
            end = offset + len(values)
            for first, position in wanted[pending:]:
                if first >= end:
                    break
                lo, hi = max(first, offset), min(first + length, end)
                if hi > lo:
                    windows[position][lo - first:hi - first] = values[lo - offset:hi - offset]
            while pending < len(wanted) and wanted[pending][0] + length <= end:
                pending += 1
            offset = end
    finally:
        process.stdout.close()
        process.kill()
        process.wait()
    return windows


def keyframes(ffmpeg, video, fps):
    """Frame numbers (at ``fps``) of the encoder's keyframes; only keyframes are decoded."""
    import re
    command = [ffmpeg, '-hide_banner', '-nostdin', '-skip_frame', 'nokey', '-i', str(video), '-map', '0:v:0',
               '-an', '-sn', '-vf', 'showinfo', '-fps_mode', 'passthrough', '-f', 'null', '-']
    result = subprocess.run(command, capture_output=True, stdin=subprocess.DEVNULL,
                            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    times = [float(value) for value in re.findall(r'pts_time:\s*(-?[0-9.]+)', result.stderr.decode('utf-8', 'replace'))]
    if result.returncode or not times:
        return None
    first = times[0]
    return sorted({int(round((time - first) * fps)) for time in times})


def sound_pass(request, samples=None):
    """Sudden sounds, the ones that stand out as added effects and, with the sound model, what each resembles."""
    sound = request.get('sound') or {}
    track = int(request.get('audio_track_index') or 0)
    if samples is None:
        samples = _audio(request['ffmpeg'], request['video'], track, rs.SOUND_RATE)
    flux, level = rs.onset_strength(samples)
    onsets = rs.find_onsets(flux, level)
    candidates = rs.effect_candidates(onsets)[:MAX_SCORED_ONSETS]
    progress(f'갑자기 커진 소리 {len(onsets)}곳, 효과음으로 보이는 소리 {len(candidates)}곳')
    if not sound.get('enabled') or not candidates:
        return onsets, candidates, None, level
    processor, model = load_audio_model({'model_download_directory': sound.get('model_directory', ''),
                                         'allow_audio_model_download': bool(sound.get('allow_download'))})
    if sound.get('device') == 'cuda':
        model = model.to('cuda')
    import numpy as np
    import torch
    windows = _windows(request['ffmpeg'], request['video'], track,
                       [max(0.0, item['time_sec'] - 0.05) for item in candidates], length_sec=EFFECT_WINDOW_SEC)
    keys = list(rs.EFFECT_DESCRIPTIONS)
    texts = [rs.EFFECT_DESCRIPTIONS[key] for key in keys]
    rankings = []
    for start in range(0, len(candidates), 16):
        inputs = processor(text=texts, audio=windows[start:start + 16], sampling_rate=48000, return_tensors='pt', padding=True)
        device = getattr(model, 'device', 'cpu')
        if str(device) != 'cpu':
            inputs = inputs.to(device)
        with torch.inference_mode():
            logits = model(**inputs).logits_per_audio.float().cpu().numpy()
        for row in logits:
            order = np.argsort(-row)
            rankings.append([{'key': keys[index], 'score': round(float(row[index]), 3)} for index in order[:3]])
        progress(f'효과음 종류 비교 {min(len(candidates), start + 16)}/{len(candidates)}')
    return onsets, candidates, rankings, level


def analyze(request):
    started = time.time()
    width, height = int(request['width']), int(request['height'])
    if width > MAX_READ_WIDTH:
        height, width = int(round(height * MAX_READ_WIDTH / width / 2) * 2), MAX_READ_WIDTH
    duration = float(request['duration_sec'])
    transcript = request.get('transcript') or []
    limitations = []
    timings = {}
    tracks, sample_rate = [], None
    models = {}
    if (request.get('ocr') or {}).get('enabled', True):
        ocr = request['ocr']
        detector, reader, characters, models = load_reader(ocr.get('model_directory'), bool(ocr.get('allow_download')),
                                                           ocr.get('device', 'cpu'))
        progress('자막 읽기 시작')
        tracks, sample_rate = caption_pass(request, (width, height), (detector, reader, characters))
        timings['captions_sec'] = round(time.time() - started, 1)
    else:
        limitations.append('글자 읽기를 끄고 측정해 자막은 재지 않았습니다.')
    regions, owners = caption_regions(tracks, width, height)
    progress('컷 찾기 시작')
    mark = time.time()
    cut_result, region_differences, fps = cut_pass(request, regions)
    timings['cuts_sec'] = round(time.time() - mark, 1)
    if tracks and sample_rate:
        rs.refine_caption_times(tracks, [region_differences[owner] if owner is not None else []
                                         for owner in owners], fps, 1 / sample_rate)
        mark = time.time()
        entrance_pass(request, tracks, (width, height))
        timings['entrance_sec'] = round(time.time() - mark, 1)
    cuts = cut_result['cuts']
    effects = None
    onsets, level = [], None
    spliced = None
    if request.get('has_audio'):
        mark = time.time()
        samples = _audio(request['ffmpeg'], request['video'], int(request.get('audio_track_index') or 0), rs.SOUND_RATE)
        onsets, candidates, rankings, level = sound_pass(request, samples)
        weak = cut_result.get('weak_changes') or []
        if weak:
            keys = keyframes(request['ffmpeg'], request['video'], fps)
            taken = [cut['time_sec'] for cut in cuts] + [flash['time_sec'] for flash in cut_result['flashes']]
            jumps, spliced = rs.sound_spliced_jumps(weak, samples, rs.SOUND_RATE, fps, keyframes=keys or (),
                                                    taken_sec=taken, effects_sec=[item['time_sec'] for item in candidates])
            spliced = {**spliced, 'found': len(jumps), 'keyframes_known': keys is not None}
            cuts = sorted(cuts + jumps, key=lambda cut: cut['time_sec'])
            if spliced.get('skipped') == 'not_above_chance':
                progress(f'화면이 조금만 바뀐 곳 {len(weak)}곳이 소리 변화와 우연보다 많이 겹치지 않아 소리로 찾은 점프 컷은 넣지 않음')
            else:
                progress(f'화면이 조금만 바뀐 곳 {len(weak)}곳 중 소리가 이어 붙은 점프 컷 {len(jumps)}곳')
        del samples
        timings['sound_sec'] = round(time.time() - mark, 1)
    cut_times = sorted([cut['time_sec'] for cut in cuts] + [item['time_sec'] for item in cut_result['gradual']])
    if request.get('has_audio'):
        starts = [track['start_sec'] for track in tracks]
        effects = rs.sound_effects(candidates, rankings, transcript, cut_times, starts)
        if rankings is None:
            limitations.append('소리 모델 없이 측정해 효과음 종류는 고르지 않았습니다(위치만 셌습니다).')
    captions = rs.caption_summary(tracks, duration, width, height, transcript)
    if tracks and (request.get('fonts') or {}).get('enabled', True):
        mark = time.time()
        # The same split as caption_summary: long-lasting text is fixed, the rest is said or other.
        shown = [track for track in tracks if track['end_sec'] - track['start_sec'] < rs.FIXED_TEXT_SEC
                 and not (duration and track['end_sec'] - track['start_sec'] >= 0.4 * duration)]
        said = [track for track in shown if (track.get('speech_share') or 0) >= 0.5]
        other = [track for track in shown if (track.get('speech_share') or 0) < 0.5]
        try:
            ranked = font_pass(request, {'speech_captions': said, 'other_captions': other}, (width, height))
        except (OSError, ImportError) as error:
            ranked = {}
            limitations.append(f'자막 글꼴 후보를 비교하지 못했습니다: {error}')
        for key, value in ranked.items():
            if captions.get(key):
                captions[key]['font_candidates'] = value
        timings['fonts_sec'] = round(time.time() - mark, 1)
    dropped = (request.get('_notes') or {}).get('low_score_reads')
    if dropped:
        limitations.append(f'읽기 확신이 {MIN_TRACK_SCORE} 미만인 글자 {dropped}곳(화면 무늬를 글자로 읽은 것 등)은 자막으로 세지 않았습니다.')
    if not transcript:
        limitations.append('음성 인식 결과가 없어 말 자막과 다른 자막을 나누지 못했습니다.')
    limitations += [
        '컷은 화면이 한 프레임에 크게 바뀐 곳입니다. 움직임이 큰 장면의 점프 컷은 놓칠 수 있고, 빠른 동작이 컷으로 잡힐 수 있습니다. '
        '카메라가 고정된 화면에서는 인물·아바타처럼 일부만 한 프레임에 크게 바뀐 곳도 점프 컷으로 찾고(자막 자리는 빼고 봄), '
        '화면이 아주 조금만 바뀐 곳은 같은 순간 소리가 이어 붙은 흔적(앞뒤 소리가 갑자기 달라지거나, 짧게 겹쳐 넘어가기 '
        '전후 소리가 크게 다름)이 있을 때만 점프 컷으로 셉니다. 컷 앞뒤 화면이 전혀 바뀌지 않은 점프 컷, 소리가 조용한 곳'
        '(-45dB 아래)의 점프 컷은 찾지 못하고, 소리를 겹쳐 이어 붙인(크로스페이드) 점프 컷은 일부만 찾아 컷 수가 실제보다 '
        '적게 나올 수 있습니다. 화면이 조금만 바뀐 곳이 많은데 소리 변화와 우연 이상으로 겹치지 않으면(같은 프레임이 반복되는 '
        '낮은 프레임 영상, 화면과 효과음이 함께 움직이는 애니메이션 등) 소리로 찾은 점프 컷은 하나도 넣지 않습니다.',
        '자막은 초당 %.1f장을 읽어 찾고 나온·사라진 시각은 그 사이 화면 변화로 맞췄습니다. 등장 효과는 1초 넘게 나온 자막 '
        '%d개까지 원래 프레임 속도로 읽어, 자리를 잡은 자막의 테두리 모양을 앞 프레임에서 찾아 팝(커지며 나옴)·올라오기·'
        '내려오기·페이드·타자(한 글자씩)·없음으로 나눴습니다. 아주 작게 시작하는 팝은 길이를 짧게 잴 수 있습니다.'
        % (sample_rate or 0, MAX_ENTRANCES),
        '글자 크기는 채움 글자의 높이입니다. 글꼴은 알 수 없어, 한 줄짜리 자막 몇 개를 설치된 글꼴로 그려 모양이 비슷한 후보만 냅니다(쓸지는 사용자가 고름).',
        '효과음은 주변보다 8dB 이상 갑자기 커진 소리입니다. 말소리만큼 작은 효과음은 놓치고, 영상 속 실제 소리(문 닫힘 등)도 효과음으로 셀 수 있습니다. '
        '종류는 소리 모델이 가장 비슷하다고 본 설명이며 공개 게임 효과음으로 재 보니 자주 틀렸습니다.',
    ]
    return {
        'version': rs.VERSION,
        'video': {'duration_sec': duration, 'width': int(request['width']), 'height': int(request['height']),
                  'frame_rate': request.get('frame_rate'), 'read_width': width, 'read_height': height},
        'models': models,
        'cuts': {**rs.shot_summary(cuts, cut_result['gradual'], duration),
                 'events': [{key: cut[key] for key in ('time_sec', 'kind', 'zoom', 'center', 'similarity', 'basis') if key in cut}
                            for cut in cuts][:500],
                 'gradual': cut_result['gradual'][:100], 'flashes': cut_result['flashes'][:100]},
        'captions': {**captions,
                     'events': [{key: track.get(key) for key in ('start_sec', 'end_sec', 'text', 'box', 'look', 'speech_share',
                                                               'speech_offset_sec', 'score', 'entrance')} for track in tracks][:600]},
        'sound_splices': spliced,
        'speech': rs.speech_summary(transcript, cut_times, level, rs.ONSET_HOP / rs.SOUND_RATE if level is not None else None),
        'sound_effects': {**(rs.effect_summary(effects, duration) or {}), 'sudden_sounds': len(onsets),
                          'events': (effects or [])[:300]} if request.get('has_audio') else None,
        'limitations': limitations,
        'timings': {**timings, 'total_sec': round(time.time() - started, 1)},
    }


def _json_value(value):
    """numpy numbers and arrays as plain JSON values."""
    if hasattr(value, 'tolist'):
        return value.tolist()
    if hasattr(value, 'item'):
        return value.item()
    raise TypeError(f'{type(value).__name__} is not JSON serializable')


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument('--request', required=True)
    parser.add_argument('--output', required=True)
    parser.add_argument('--progress')
    args = parser.parse_args(argv)
    global PROGRESS_FILE
    PROGRESS_FILE = args.progress
    request = json.loads(Path(args.request).read_text(encoding='utf-8'))
    try:
        result = analyze(request)
    except ValueError as error:
        print(str(error), file=sys.stderr, flush=True)
        return 2
    Path(args.output).write_text(json.dumps(result, ensure_ascii=False, default=_json_value), encoding='utf-8')
    return 0


if __name__ == '__main__':
    sys.exit(main())
