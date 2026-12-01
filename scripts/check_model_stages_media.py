"""Run the app's model stages on a real file with no people: person detection and sound ranking.

Usage:
  python scripts/check_model_stages_media.py --source FILE --model-directory DIR --output OUT.json
         [--cut-sec 5] [--window-sec 5] [--allow-download]

Person detection uses backend/framing_worker.py exactly as the app does (RT-DETR,
frames at 25/50/75% of each cut) but keeps every person box scoring >= 0.2, so the
result can be read at the app's 0.5 and at other thresholds. Sound ranking uses
backend/broadcast_audio_worker.py's CLAP scoring over the first audio track in
windows of --window-sec, with the app's default descriptions. Use it on footage you
know has no people (animation with animal characters, a game without humans): every
person box is then a false detection.
"""
import argparse
import json
import subprocess
import sys
from collections import Counter
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from backend import framing_worker  # noqa: E402
from backend.broadcast_audio_worker import DEFAULT_DESCRIPTIONS, model_scores  # noqa: E402
from backend.style_worker import load_audio_model  # noqa: E402

THRESHOLDS = (0.3, 0.5, 0.7)


def duration_of(source):
    result = subprocess.run(['ffprobe', '-v', 'error', '-show_entries', 'format=duration', '-of', 'csv=p=0', str(source)],
                            capture_output=True, text=True, check=True)
    return float(result.stdout.strip())


def people(source, duration, cut_sec, model_directory, allow_download):
    processor, model, labels, name = framing_worker.load_detector(model_directory, allow_download)
    frames = []
    start = 0.0
    while start + 0.5 < duration:
        end = min(duration, start + cut_sec)
        for time in framing_worker.sample_times(start, end):
            image = framing_worker.read_frame('ffmpeg', source, time)
            boxes = framing_worker.detect_people([image], processor, model, labels, 0.2)[0]
            frames.append({'time': round(time, 3),
                           'boxes': [[round(value, 4) for value in box] for box in sorted(boxes, reverse=True)]})
        start = end
    summary = {f'frames_with_person_at_{threshold}': sum(any(box[0] >= threshold for box in item['boxes'])
                                                          for item in frames) for threshold in THRESHOLDS}
    scores = sorted((box[0] for item in frames for box in item['boxes']), reverse=True)
    return {'model': name, 'sampled_frames': len(frames), **summary, 'top_scores': scores[:10],
            'frames': [item for item in frames if item['boxes']]}


def sounds(source, duration, window_sec, model_directory, allow_download):
    raw = subprocess.run(['ffmpeg', '-v', 'error', '-i', str(source), '-map', '0:a:0', '-ac', '1', '-ar', '48000',
                          '-f', 'f32le', 'pipe:1'], capture_output=True, check=True).stdout
    samples = np.frombuffer(raw, dtype='<f4')
    processor, model = load_audio_model({'model_download_directory': model_directory,
                                         'allow_audio_model_download': allow_download})
    windows = []
    start = 0.0
    # Like the app's worker, stop where the audio track ends (it may be shorter than the video).
    audio_end = min(duration, len(samples) / 48000)
    while start + 1.0 < audio_end:
        end = min(audio_end, start + window_sec)
        piece = samples[int(start * 48000):int(end * 48000)]
        ranked = model_scores(piece, processor, model, list(DEFAULT_DESCRIPTIONS))
        windows.append({'start_sec': round(start, 3), 'end_sec': round(end, 3),
                        'top': [[item['description'], round(item['score'], 3)] for item in ranked[:3]]})
        start = end
    return {'windows': len(windows), 'audio_ends_sec': round(audio_end, 3),
            'first_place': Counter(item['top'][0][0] for item in windows).most_common(), 'detail': windows}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--source', required=True, type=Path)
    parser.add_argument('--model-directory', required=True)
    parser.add_argument('--output', required=True, type=Path)
    parser.add_argument('--cut-sec', type=float, default=5.0)
    parser.add_argument('--window-sec', type=float, default=5.0)
    parser.add_argument('--allow-download', action='store_true')
    args = parser.parse_args()
    duration = duration_of(args.source)
    report = {'source': args.source.name, 'duration_sec': duration,
              'people': people(args.source, duration, args.cut_sec, args.model_directory, args.allow_download),
              'sounds': sounds(args.source, duration, args.window_sec, args.model_directory, args.allow_download)}
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding='utf-8')
    person = report['people']
    print(args.source.name, 'frames', person['sampled_frames'],
          {key: value for key, value in person.items() if key.startswith('frames_with_person')},
          'top person scores', person['top_scores'][:5])
    print('sound first place', report['sounds']['first_place'])


if __name__ == '__main__':
    main()
