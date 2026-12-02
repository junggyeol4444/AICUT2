"""Person-detector scores for VTuber avatars, real face cams and game pictures, and where the
app's framing rule puts the focus (B8 measurement tool).

Usage:
  python scripts/check_avatar_person_scores.py --model-directory DIR --output OUT.json
         --background game=GAME.mp4 [--background cartoon=CARTOON.mp4 ...]
         [--avatar-2d A.png ...] [--avatar-3d B.png ...] [--facecam CAM.mp4 ...]
         [--scene GAME.mp4@40 ...] [--frames 12]

Each --background video gives --frames pictures spread over it (16:9 centre crop, 1920x1080).
On every picture an avatar (RGBA image; its transparent part is ignored) is put standing on
the bottom edge, or a real face cam (frames at 25/50/75% of each --facecam video, square box)
in a corner. The first --background gets every layout; the others only the usual corner
layout. Pictures are scaled to the app's 640-pixel detection width and run through
backend/framing_worker.py's RT-DETR keeping every person box >= 0.2.

Each avatar/face cam in one layout over one background's pictures is replayed as a video
(one picture per cut) through three rules: a single 0.5 threshold, a single 0.7 threshold and
the app's current rule (framing_worker.steady_places/select_boxes with DEFAULT_MIN_SCORE).
A focus is counted on the subject when the chosen box lies mostly inside the subject's
area. --scene VIDEO@SECOND adds a run of --frames pictures one second apart inside one scene
with no subject, to see whether false boxes come back to the same place.
"""
import argparse
import json
import subprocess
import sys
from collections import defaultdict
from pathlib import Path

import numpy as np
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from backend import framing_worker  # noqa: E402

W, H = 1920, 1080
AVATAR_LAYOUTS = [('corner_55', 'right', 0.55), ('small_35', 'left', 0.35), ('tiny_22', 'right', 0.22),
                  ('centre_95', 'centre', 0.95)]
FACECAM_LAYOUTS = [('cam_25', 'right', 0.25), ('cam_15', 'right', 0.15), ('cam_full', 'centre', None)]
USUAL = ('corner_55', 'cam_25')


def duration_of(video):
    return float(subprocess.run(['ffprobe', '-v', 'error', '-show_entries', 'format=duration', '-of', 'csv=p=0',
                                 str(video)], capture_output=True, text=True, check=True).stdout)


def frame_at(video, time):
    size = subprocess.run(['ffprobe', '-v', 'error', '-select_streams', 'v:0', '-show_entries', 'stream=width,height',
                           '-of', 'csv=p=0', str(video)], capture_output=True, text=True, check=True).stdout
    width, height = (int(value) for value in size.strip().split(',')[:2])
    raw = subprocess.run(['ffmpeg', '-v', 'error', '-ss', f'{time:.3f}', '-i', str(video), '-frames:v', '1', '-f',
                          'rawvideo', '-pix_fmt', 'rgb24', '-'], capture_output=True, check=True).stdout
    return Image.fromarray(np.frombuffer(raw, np.uint8)[:width * height * 3].reshape(height, width, 3))


def to_canvas(picture):
    width, height = picture.size
    if width / height > 16 / 9:
        new = int(height * 16 / 9)
        picture = picture.crop(((width - new) // 2, 0, (width - new) // 2 + new, height))
    else:
        new = int(width * 9 / 16)
        picture = picture.crop((0, (height - new) // 2, width, (height - new) // 2 + new))
    return picture.resize((W, H), Image.BICUBIC).convert('RGBA')


def place_avatar(canvas, avatar, anchor, share):
    avatar = avatar.crop(avatar.getchannel('A').getbbox())
    height = int(H * share)
    width = int(avatar.width * height / avatar.height)
    avatar = avatar.resize((width, height), Image.LANCZOS)
    x = {'right': W - width - int(W * 0.02), 'left': int(W * 0.02), 'centre': (W - width) // 2}[anchor]
    y = H - height
    out = canvas.copy()
    out.alpha_composite(avatar, (x, y))
    box = avatar.getchannel('A').getbbox()
    return out, ((x + box[0]) / W, (y + box[1]) / H, (x + box[2]) / W, (y + box[3]) / H)


def place_facecam(canvas, cam, anchor, share):
    side = H if share is None else int(W * share)
    cam = cam.resize((side, side), Image.BICUBIC).convert('RGBA')
    margin = int(W * 0.015)
    x = {'right': W - side - margin, 'centre': (W - side) // 2}[anchor]
    y = H - side - (margin if share is not None else 0)
    out = canvas.copy()
    out.alpha_composite(cam, (x, y))
    return out, (x / W, y / H, (x + side) / W, (y + side) / H)


def inside(box, target):
    """A box (score, x0, y0, x1, y1) lies mostly inside, or overlaps well, the subject's area."""
    _, x0, y0, x1, y1 = box
    inter = max(0.0, min(x1, target[2]) - max(x0, target[0])) * max(0.0, min(y1, target[3]) - max(y0, target[1]))
    area = max(1e-9, (x1 - x0) * (y1 - y0))
    union = area + (target[2] - target[0]) * (target[3] - target[1]) - inter
    return inter / area >= 0.6 or inter / union >= 0.3


def focus_box(focus):
    box = focus['box']
    return (1.0, box['x'], box['y'], box['x'] + box['width'], box['y'] + box['height'])


RULES = (('single_0.5', 0.5, False), ('single_0.7', 0.7, False), ('app', framing_worker.DEFAULT_MIN_SCORE, True))


def replay(pictures):
    """pictures: [(boxes, target or None)] as one video, one picture per cut."""
    per_cut = [[[tuple(box) for box in boxes]] for boxes, _ in pictures]
    result = {}
    for name, min_score, steady in RULES:
        places = framing_worker.steady_places(per_cut) if steady else []
        counts = {'subject': 0, 'other': 0, 'none': 0}
        for (_, target), frames in zip(pictures, per_cut):
            focus = framing_worker.choose_focus(framing_worker.select_boxes(frames, places, min_score)[0])
            counts['none' if focus is None else 'subject' if target and inside(focus_box(focus), target) else 'other'] += 1
        result[name] = {**counts, 'steady_places': len(places)}
    return result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--model-directory', required=True)
    parser.add_argument('--output', required=True)
    parser.add_argument('--background', action='append', default=[], help='GROUP=VIDEO')
    parser.add_argument('--avatar-2d', action='append', default=[])
    parser.add_argument('--avatar-3d', action='append', default=[])
    parser.add_argument('--facecam', action='append', default=[])
    parser.add_argument('--scene', action='append', default=[], help='VIDEO@SECOND')
    parser.add_argument('--frames', type=int, default=12)
    parser.add_argument('--allow-download', action='store_true')
    args = parser.parse_args()
    if not args.background:
        parser.error('--background is required')
    processor, model, people, name = framing_worker.load_detector(args.model_directory, args.allow_download)

    def detect(picture):
        small = picture.convert('RGB').resize((640, 360), Image.BICUBIC)
        return [[round(value, 4) for value in box]
                for box in framing_worker.detect_people([np.asarray(small)], processor, model, people, 0.2)[0]]

    subjects = [('avatar_2d', Path(path).stem, Image.open(path).convert('RGBA')) for path in args.avatar_2d]
    subjects += [('avatar_3d', Path(path).stem, Image.open(path).convert('RGBA')) for path in args.avatar_3d]
    for video in args.facecam:
        length = duration_of(video)
        subjects += [('facecam', f'{Path(video).stem}@{fraction}', frame_at(video, length * fraction))
                     for fraction in (0.25, 0.5, 0.75)]
    rows = []
    for order, spec in enumerate(args.background):
        group, _, video = spec.partition('=')
        length = duration_of(video)
        for step in range(args.frames):
            time = length * (step + 0.5) / args.frames
            canvas = to_canvas(frame_at(video, time))
            rows.append({'background': group, 'picture': f'{Path(video).name}@{time:.1f}', 'subject': 'none',
                         'label': '', 'layout': 'none', 'target': None, 'boxes': detect(canvas)})
            for kind, label, subject in subjects:
                layouts = FACECAM_LAYOUTS if kind == 'facecam' else AVATAR_LAYOUTS
                for layout, anchor, share in layouts:
                    if (order and layout not in USUAL) or (layout == 'cam_full' and step):
                        continue
                    composed, target = (place_facecam if kind == 'facecam' else place_avatar)(canvas, subject, anchor, share)
                    rows.append({'background': group, 'picture': f'{Path(video).name}@{time:.1f}', 'subject': kind,
                                 'label': label, 'layout': layout, 'target': [round(v, 4) for v in target],
                                 'boxes': detect(composed)})
            print(f'{group} {step + 1}/{args.frames}', flush=True)
    videos = defaultdict(list)
    for row in rows:
        videos[(row['subject'], row['label'], row['layout'], row['background'])].append(row)
    summary = defaultdict(lambda: defaultdict(lambda: {'subject': 0, 'other': 0, 'none': 0}))
    for (kind, _, layout, group), items in videos.items():
        replayed = replay([(row['boxes'], row['target']) for row in items])
        for rule, counts in replayed.items():
            for key in ('subject', 'other', 'none'):
                summary[f'{kind}/{layout}/{group}'][rule][key] += counts[key]
    scenes = {}
    for spec in args.scene:
        video, _, start = spec.rpartition('@')
        boxes = [detect(to_canvas(frame_at(video, float(start) + step))) for step in range(args.frames)]
        scenes[spec] = {'boxes': boxes, 'rules': replay([(item, None) for item in boxes])}
    Path(args.output).write_text(json.dumps({'model': name, 'rules': [rule[0] for rule in RULES],
                                             'app_min_score': framing_worker.DEFAULT_MIN_SCORE,
                                             'summary': summary, 'scenes': scenes, 'rows': rows},
                                            ensure_ascii=False), encoding='utf-8')
    print('focus on the subject / on something else / none, per rule (one picture = one cut)')
    for key in sorted(summary):
        print(key.ljust(32), ' | '.join(f"{rule}: {value['subject']}/{value['other']}/{value['none']}"
                                        for rule, value in summary[key].items()))
    for spec, item in scenes.items():
        print('scene', spec, ' | '.join(f"{rule}: wrong {value['other']} places {value['steady_places']}"
                                        for rule, value in item['rules'].items()))


if __name__ == '__main__':
    main()
