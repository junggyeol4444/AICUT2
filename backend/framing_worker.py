"""Find where the main person is in each retained cut with a local object detector.

Frames are sampled inside each cut and a COCO ``person`` detector (default
``PekingU/rtdetr_r18vd_coco_o365``) finds people. The largest confident person
gives the cut's framing point, used to centre zooms and portrait crops. This is
a position on screen, not an identification of who the person is. No model is
downloaded without ``--allow-download``.

A streamer's avatar or face cam stays in one place for the whole video, while the
detector's mistakes on game pictures (rocks, trees, mascots) come and go. So a box
that returns to about the same place in at least half of the measured cuts is a
*steady subject*: it is accepted from a lower score and preferred over other boxes
in the cuts where it is found. Every other box needs ``--min-score``. The values
below were chosen from measurements on public test material (B8, 2026-12-02), not
learned from the user's videos.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import subprocess
from pathlib import Path

DEFAULT_MODEL = 'PekingU/rtdetr_r18vd_coco_o365'
LOCAL_MODEL_FOLDER = 'rtdetr_r18vd_coco_o365'
# B8 measurements: game rocks/trees/mascots reached 0.72-0.91 only in single frames; 2D/3D anime avatars
# and face cams in a fixed place mostly scored 0.3-0.95. Other boxes need DEFAULT_MIN_SCORE; a steady
# subject (same place, IoU >= STEADY_IOU, in >= STEADY_SHARE of the cuts, at least STEADY_MIN_CUTS cuts,
# at least STEADY_MIN_HEIGHT of the picture tall) is accepted from STEADY_MIN_SCORE.
DEFAULT_MIN_SCORE = 0.7
STEADY_MIN_SCORE = 0.3
STEADY_SHARE = 0.5
STEADY_MIN_CUTS = 3
STEADY_IOU = 0.5
STEADY_MIN_HEIGHT = 0.12
SAMPLE_FRACTIONS = (0.25, 0.5, 0.75)
# A cut may name its own frame times instead (thumbnail frames: one exact picture each).
MAX_SAMPLE_TIMES = 5
LIMITATION = ('사람 형태를 찾는 모델의 위치 추정입니다. 누구인지 확인하지 않으며, 그림체 캐릭터·작은 페이스캠·'
              '여러 사람이 있는 화면에서는 다른 대상을 고르거나 찾지 못할 수 있습니다. 여러 컷에서 같은 자리에 '
              '계속 잡히는 대상(아바타·페이스캠)을 우선하므로, 화면에 계속 떠 있는 다른 그림도 그렇게 잡힐 수 있습니다.')


def model_source(model_directory, allow_download):
    folder = str(model_directory or '')
    if not folder.strip() or not Path(folder).is_absolute():
        raise ValueError('실행 환경에서 모델 저장 폴더를 지정하세요. 인물 위치 모델도 해당 폴더를 사용합니다.')
    if type(allow_download) is not bool:
        raise ValueError('인물 위치 모델 다운로드 선택값이 올바르지 않습니다.')
    root = Path(folder)
    local = root / LOCAL_MODEL_FOLDER
    name = str(local) if (local / 'config.json').is_file() else DEFAULT_MODEL
    return name, {'cache_dir': str(root / '.cache' / 'huggingface' / 'hub'), 'local_files_only': not allow_download}


def load_detector(model_directory, allow_download):
    name, options = model_source(model_directory, allow_download)
    from transformers import AutoImageProcessor, AutoModelForObjectDetection
    try:
        processor = AutoImageProcessor.from_pretrained(name, **options)
        model = AutoModelForObjectDetection.from_pretrained(name, use_safetensors=True, **options).eval()
    except OSError as error:
        if options['local_files_only']:
            raise ValueError('지정한 모델 폴더에 인물 위치 모델이 없습니다. 모델 다운로드 허용을 선택하거나 '
                             f'모델 폴더 안에 {LOCAL_MODEL_FOLDER} 폴더를 넣어 주세요.') from error
        raise
    labels = {int(key): str(value).lower() for key, value in model.config.id2label.items()}
    people = {key for key, value in labels.items() if value == 'person'}
    if not people:
        raise ValueError('선택한 모델에 person 분류가 없어 인물 위치를 찾을 수 없습니다.')
    return processor, model, people, name


def sample_times(start, end, fractions=SAMPLE_FRACTIONS):
    return [start + (end - start) * fraction for fraction in fractions]


def read_frame(ffmpeg, video, time, width=640):
    """Decode one frame as an RGB array scaled to ``width`` (keeping aspect)."""
    import numpy as np
    probe = subprocess.run(
        [ffmpeg, '-v', 'error', '-ss', f'{max(0.0, time):.6f}', '-i', str(video), '-frames:v', '1',
         '-vf', f'scale={width}:-2', '-f', 'rawvideo', '-pix_fmt', 'rgb24', '-'],
        capture_output=True, check=False)
    if probe.returncode or not probe.stdout:
        raise ValueError(f'{time:.3f}초 화면을 읽지 못했습니다.')
    height = len(probe.stdout) // (width * 3)
    if height < 2 or height * width * 3 != len(probe.stdout):
        raise ValueError('화면 크기를 해석하지 못했습니다.')
    return np.frombuffer(probe.stdout, dtype=np.uint8).reshape(height, width, 3)


def detect_people(frames, processor, model, people, min_score, device='cpu'):
    """Return, per frame, people as normalized ``(score, x0, y0, x1, y1)``."""
    import torch
    from PIL import Image
    images = [Image.fromarray(frame) for frame in frames]
    inputs = processor(images=images, return_tensors='pt')
    if device == 'cuda':
        inputs = inputs.to('cuda')
    with torch.inference_mode():
        outputs = model(**inputs)
    sizes = [(image.height, image.width) for image in images]
    results = processor.post_process_object_detection(outputs, target_sizes=sizes, threshold=min_score)
    found = []
    for (height, width), result in zip(sizes, results):
        boxes = []
        for score, label, box in zip(result['scores'].tolist(), result['labels'].tolist(), result['boxes'].tolist()):
            if label not in people:
                continue
            x0, y0, x1, y1 = (max(0.0, min(1.0, value / size)) for value, size in zip(box, (width, height, width, height)))
            if x1 > x0 and y1 > y0:
                boxes.append((float(score), x0, y0, x1, y1))
        found.append(boxes)
    return found


def _iou(a, b):
    width = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    height = max(0.0, min(a[4], b[4]) - max(a[2], b[2]))
    inter = width * height
    union = (a[3] - a[1]) * (a[4] - a[2]) + (b[3] - b[1]) * (b[4] - b[2]) - inter
    return inter / union if union > 0 else 0.0


def steady_places(per_cut):
    """Boxes that come back to about the same place in many cuts (a streamer's avatar or face cam).

    ``per_cut`` holds, for every measured cut, the boxes of each sampled frame. Boxes are grouped
    greedily (strongest first) by overlap with a group's first box; a group seen in at least
    ``STEADY_SHARE`` of the cuts (and ``STEADY_MIN_CUTS``) is a steady place, given by that first box.
    """
    if len(per_cut) < STEADY_MIN_CUTS:
        return []
    needed = max(STEADY_MIN_CUTS, math.ceil(STEADY_SHARE * len(per_cut)))
    candidates = sorted(((box, index) for index, frames in enumerate(per_cut) for boxes in frames for box in boxes
                         if box[0] >= STEADY_MIN_SCORE and box[4] - box[2] >= STEADY_MIN_HEIGHT),
                        key=lambda item: -item[0][0])
    groups = []
    for box, index in candidates:
        group = next((group for group in groups if _iou(group['box'], box) >= STEADY_IOU), None)
        if group is None:
            groups.append({'box': box, 'cuts': {index}})
        else:
            group['cuts'].add(index)
    return [group['box'] for group in groups if len(group['cuts']) >= needed]


def select_boxes(frames, places, min_score):
    """Boxes a cut's focus is chosen from: its steady-subject boxes if any frame has one, else boxes
    scoring ``min_score`` or more. Returns (boxes per frame, whether they are the steady subject)."""
    steady = [[box for box in boxes if box[0] >= STEADY_MIN_SCORE and any(_iou(box, place) >= STEADY_IOU
                                                                         for place in places)]
              for boxes in frames]
    if any(steady):
        return steady, True
    return [[box for box in boxes if box[0] >= min_score] for boxes in frames], False


def visible_people(boxes, places, min_score):
    """Every person in one picture who should stay visible: confident boxes and steady-subject boxes."""
    return [box for box in boxes if box[0] >= min_score
            or (box[0] >= STEADY_MIN_SCORE and any(_iou(box, place) >= STEADY_IOU for place in places))]


def box_row(box):
    score, x0, y0, x1, y1 = box
    return {'score': round(score, 4),
            'box': {'x': round(x0, 6), 'y': round(y0, 6), 'width': round(x1 - x0, 6), 'height': round(y1 - y0, 6)}}


def choose_focus(per_frame):
    """Pick the main person: the largest confident box in each frame, then the median."""
    chosen = []
    for boxes in per_frame:
        if boxes:
            chosen.append(max(boxes, key=lambda box: box[0] * (box[3] - box[1]) * (box[4] - box[2])))
    if not chosen:
        return None

    def median(values):
        values = sorted(values)
        middle = len(values) // 2
        return values[middle] if len(values) % 2 else (values[middle - 1] + values[middle]) / 2

    x0, y0 = median([box[1] for box in chosen]), median([box[2] for box in chosen])
    x1, y1 = median([box[3] for box in chosen]), median([box[4] for box in chosen])
    # Faces sit near the top of a person box; aim a little above the middle.
    return {'x': round((x0 + x1) / 2, 6), 'y': round(y0 + (y1 - y0) * 0.35, 6), 'basis': 'person_detection',
            'box': {'x': round(x0, 6), 'y': round(y0, 6), 'width': round(x1 - x0, 6), 'height': round(y1 - y0, 6)}}


def load_cuts(path):
    payload = json.loads(Path(path).read_text(encoding='utf-8'))
    cuts = payload.get('cuts') if isinstance(payload, dict) else None
    if not isinstance(cuts, list):
        raise ValueError('인물 위치 입력에는 cuts 목록이 필요합니다.')
    result = []
    for item in cuts:
        values = [item.get(key) for key in ('index', 'start_sec', 'end_sec')] if isinstance(item, dict) else [None] * 3
        if (type(values[0]) is not int or any(type(value) not in (int, float) or not math.isfinite(value)
                                              for value in values[1:]) or values[1] < 0 or values[2] <= values[1]):
            raise ValueError('인물 위치 입력 컷의 번호나 시각이 올바르지 않습니다.')
        cut = {'index': values[0], 'start_sec': float(values[1]), 'end_sec': float(values[2])}
        times = item.get('times')
        if times is not None:
            if (not isinstance(times, list) or not 1 <= len(times) <= MAX_SAMPLE_TIMES
                    or any(type(time) not in (int, float) or not math.isfinite(time)
                           or not cut['start_sec'] <= time <= cut['end_sec'] for time in times)):
                raise ValueError('인물 위치 입력의 화면 시각이 올바르지 않습니다.')
            cut['times'] = [float(time) for time in times]
        result.append(cut)
    return result


def measure_detail(cuts, read, detect, min_score=DEFAULT_MIN_SCORE):
    """Detect people in every cut first, find steady places over all cuts, then pick each cut's focus.

    ``detect`` must keep boxes down to ``min(STEADY_MIN_SCORE, min_score)``. Returns (rows, places)."""
    detected = []
    for cut in cuts:
        times = cut.get('times') or sample_times(cut['start_sec'], cut['end_sec'])
        frames = [read(time) for time in times]
        detected.append((len(frames), detect(frames)))
    places = steady_places([frames for _, frames in detected])
    output = []
    for cut, (count, frames) in zip(cuts, detected):
        chosen, steady = select_boxes(frames, places, min_score)
        focus = choose_focus(chosen)
        row = {'index': cut['index'], 'focus': focus, 'sampled_frames': count,
               'frames_with_person': sum(bool(boxes) for boxes in chosen),
               'steady_subject': bool(steady and focus)}
        if cut.get('times'):
            # Named pictures (thumbnail frames) also list everyone visible, not only the main person.
            row['people_per_frame'] = [[box_row(box) for box in visible_people(boxes, places, min_score)]
                                       for boxes in frames]
        output.append(row)
    return output, places


def measure(cuts, read, detect, min_score=DEFAULT_MIN_SCORE):
    return measure_detail(cuts, read, detect, min_score)[0]


def main():
    parser = argparse.ArgumentParser(description='컷마다 화면 속 주 인물의 위치를 찾습니다.')
    parser.add_argument('--video', required=True)
    parser.add_argument('--cuts', required=True, help='index·start_sec·end_sec 목록 JSON')
    parser.add_argument('--output', required=True)
    parser.add_argument('--ffmpeg', default='ffmpeg')
    parser.add_argument('--model-directory', required=True)
    parser.add_argument('--allow-download', action='store_true')
    parser.add_argument('--device', choices=('cpu', 'cuda'), default='cpu')
    parser.add_argument('--min-score', type=float, default=DEFAULT_MIN_SCORE)
    args = parser.parse_args()
    if not 0 < args.min_score < 1:
        raise ValueError('인물 검출 기준 점수는 0과 1 사이여야 합니다.')
    video = Path(args.video).expanduser().resolve()
    if not video.is_file():
        raise ValueError(f'원본 영상을 찾을 수 없습니다: {video}')
    cuts = load_cuts(args.cuts)
    processor, model, people, name = load_detector(args.model_directory, bool(args.allow_download))
    if args.device == 'cuda':
        import torch
        if not torch.cuda.is_available():
            raise ValueError('선택한 CUDA 장치를 사용할 수 없습니다. 실행 환경을 확인하세요.')
        model = model.to('cuda')
    floor = min(STEADY_MIN_SCORE, args.min_score)
    rows, places = measure_detail(cuts, lambda time: read_frame(args.ffmpeg, video, time),
                                  lambda frames: detect_people(frames, processor, model, people, floor, args.device),
                                  args.min_score)
    result = {'cuts': rows, 'model': name, 'min_score': args.min_score, 'steady_min_score': STEADY_MIN_SCORE,
              'steady_places': [[round(value, 4) for value in box] for box in places], 'limitation': LIMITATION}
    output = Path(args.output).expanduser().resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = output.with_suffix(output.suffix + '.tmp')
    temporary.write_text(json.dumps(result, ensure_ascii=False, allow_nan=False), encoding='utf-8')
    os.replace(temporary, output)


if __name__ == '__main__':
    main()
