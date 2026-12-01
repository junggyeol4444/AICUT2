"""Inspect output packet timing without decoding an entire long video.

This verifies container timing, not editing quality or subtitle recognition.
"""
import argparse
import json
from fractions import Fraction
from pathlib import Path
import subprocess


def verify(path, ffprobe):
    result = subprocess.run([str(ffprobe), '-v', 'error', '-show_streams',
        '-show_format', '-of', 'json', str(path)], capture_output=True, check=True)
    media = json.loads(result.stdout)
    video = next(s for s in media['streams'] if s['codec_type'] == 'video')
    audio = next(s for s in media['streams'] if s['codec_type'] == 'audio')
    result = subprocess.run([str(ffprobe), '-v', 'error', '-select_streams', 'a:0',
        '-show_packets', '-show_entries', 'packet=pts,duration', '-of', 'json', str(path)],
        capture_output=True, check=True)
    packets = json.loads(result.stdout)['packets']
    errors = []
    time_base = Fraction(audio['time_base'])
    for index, (current, following) in enumerate(zip(packets, packets[1:])):
        delta = following['pts'] - current['pts']
        if delta <= 0:
            errors.append({'packet': index, 'error': 'non-increasing timestamp'})
        if audio['codec_name'] == 'aac' and audio.get('profile') == 'LC':
            samples = delta * time_base * int(audio['sample_rate'])
            if abs(samples - 1024) > 1:
                errors.append({'packet': index, 'error': 'irregular AAC-LC sample clock',
                               'samples': float(samples)})
    if not packets:
        errors.append({'error': 'no audio packets'})
    return {'path': str(Path(path).resolve()), 'video_duration_sec': float(video['duration']),
            'audio_duration_sec': float(audio['duration']), 'video_frames': int(video.get('nb_frames', 0)),
            'video_rate': video['r_frame_rate'], 'audio_sample_rate': int(audio['sample_rate']),
            'audio_packets': len(packets), 'timing_error_count': len(errors),
            'first_errors': errors[:10], 'passed': not errors,
            'scope': 'container timestamps only; not perceptual or subtitle quality'}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('video')
    parser.add_argument('--ffprobe', required=True)
    parser.add_argument('--report')
    args = parser.parse_args()
    report = verify(args.video, args.ffprobe)
    if args.report:
        Path(args.report).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(report, ensure_ascii=False))
    raise SystemExit(0 if report['passed'] else 1)
