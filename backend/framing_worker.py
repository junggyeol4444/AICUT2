"""Find where the main person is in each retained cut with a local object detector.

Frames are sampled inside each cut and a COCO ``person`` detector (default
``PekingU/rtdetr_r18vd_coco_o365``) finds people. The largest confident person
gives the cut's framing point, used to centre zooms and portrait crops. This is
a position on screen, not an identification of who the person is. No model is
downloaded without ``--allow-download``.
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
# The value used in the model's own detection example; not measured on broadcasts.
DEFAULT_MIN_SCORE = 0.5
SAMPLE_FRACTIONS = (0.25, 0.5, 0.75)
LIMITATION = ('사람 형태를 찾는 모델의 위치 추정입니다. 누구인지 확인하지 않으며, 그림체 캐릭터·작은 페이스캠·'
              '여러 사람이 있는 화면에서는 다른 대상을 고르거나 찾지 못할 수 있습니다.')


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
        result.append({'index': values[0], 'start_sec': float(values[1]), 'end_sec': float(values[2])})
    return result


def measure(cuts, read, detect):
    output = []
    for cut in cuts:
        frames = [read(time) for time in sample_times(cut['start_sec'], cut['end_sec'])]
        detected = detect(frames)
        output.append({'index': cut['index'], 'focus': choose_focus(detected), 'sampled_frames': len(frames),
                       'frames_with_person': sum(bool(boxes) for boxes in detected)})
    return output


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
    result = {'cuts': measure(cuts, lambda time: read_frame(args.ffmpeg, video, time),
                              lambda frames: detect_people(frames, processor, model, people, args.min_score, args.device)),
              'model': name, 'min_score': args.min_score, 'limitation': LIMITATION}
    output = Path(args.output).expanduser().resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = output.with_suffix(output.suffix + '.tmp')
    temporary.write_text(json.dumps(result, ensure_ascii=False, allow_nan=False), encoding='utf-8')
    os.replace(temporary, output)


if __name__ == '__main__':
    main()
