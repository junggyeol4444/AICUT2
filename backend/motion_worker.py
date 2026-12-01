"""Local RIFE restoration worker. No downloads, source edits or audio retiming."""
from pathlib import Path
import argparse
import hashlib
import json
import os
import shutil
import subprocess
import tempfile
import time
from fractions import Fraction
from functools import lru_cache

import numpy as np
from PIL import Image
try:
    from .motion_analysis import VERSION, propose_repairs
    from .motion_timing import choose_samples
except ImportError:
    from motion_analysis import VERSION, propose_repairs
    from motion_timing import choose_samples

FLAGS = {'creationflags': subprocess.CREATE_NO_WINDOW} if os.name == 'nt' else {}


def run(command):
    result = subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True, **FLAGS)
    if result.returncode:
        raise RuntimeError(result.stderr.decode('utf-8', errors='replace')[-3000:])
    return result.stdout


def read_frame(stream, size):
    data = bytearray()
    while len(data) < size:
        part = stream.read(size-len(data))
        if not part:
            if data:
                raise RuntimeError('Incomplete decoded frame')
            return None
        data.extend(part)
    return bytes(data)


def source_args(request, cut):
    return [request['ffmpeg'], '-v', 'error', '-ss', str(cut['source_start_sec']),
            '-t', str(cut['source_end_sec']-cut['source_start_sec']), '-i', request['source']]


def frame_clock_filter(request):
    # Raw pixels carry no timestamps. Sample the source timeline before losing
    # PTS, using the same clock in detection, restoration and final rendering.
    rate = Fraction(str(request['frame_rate'])).limit_denominator(1000000)
    if rate <= 0:
        raise ValueError('Frame rate must be positive')
    return f'setpts=PTS-STARTPTS,fps=fps={rate}:start_time=0'


@lru_cache(maxsize=4)
def supports_raw_output(executable):
    result = subprocess.run([executable, '-h'], stdin=subprocess.DEVNULL,
                            capture_output=True, timeout=15, **FLAGS)
    help_text = (result.stdout + result.stderr).decode(errors='replace').lower()
    return '-r ' in help_text and 'raw output to stdout' in help_text


def stream_frames(command, shape, expected, selected):
    """Consume the complete BGR stream; retain only requested RGB frames."""
    size = int(np.prod(shape))
    retained = {}
    with tempfile.TemporaryFile() as errors:
        process = subprocess.Popen(command, stdin=subprocess.DEVNULL,
                                   stdout=subprocess.PIPE, stderr=errors, **FLAGS)
        try:
            for index in range(expected):
                data = read_frame(process.stdout, size)
                if data is None:
                    raise RuntimeError('RIFE returned fewer frames than requested')
                if index in selected:
                    retained[selected[index]] = np.frombuffer(data, dtype=np.uint8).reshape(shape)[:, :, ::-1].copy()
            if process.stdout.read(1):
                raise RuntimeError('RIFE returned extra frames')
            if process.wait():
                errors.seek(0)
                raise RuntimeError(errors.read().decode(errors='replace')[-3000:])
        finally:
            process.stdout.close()
            if process.poll() is None:
                process.kill()
                process.wait()
    return retained


def analyze(request, cut):
    # This raster is for detection only; restoration always uses full resolution.
    command = source_args(request, cut) + ['-an', '-vf', frame_clock_filter(request)+',scale=160:90',
        '-fps_mode', 'passthrough', '-pix_fmt', 'gray', '-f', 'rawvideo', '-']
    with tempfile.TemporaryFile() as errors:
        process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=errors, stdin=subprocess.DEVNULL, **FLAGS)
        previous, changes, count = None, [], 0
        try:
            while (raw := read_frame(process.stdout, 160*90)) is not None:
                current = np.frombuffer(raw, dtype=np.uint8).astype(np.int16)
                if previous is not None:
                    changes.append(float(np.mean(np.abs(current-previous))))
                previous = current
                count += 1
            if process.wait():
                errors.seek(0)
                raise RuntimeError(errors.read().decode(errors='replace')[-2000:])
        finally:
            process.stdout.close()
            if process.poll() is None:
                process.kill()
                process.wait()
    return {**propose_repairs(changes), 'frame_count': count}


def restore_batch(frames, offset, spans, request, directory, timing_reports=None):
    """Batch equal gaps for one model load, copy only proposed interior frames."""
    groups = {}
    for left, right in spans:
        if offset <= left < right < offset+len(frames):
            groups.setdefault(right-left, []).append((left-offset, right-offset))
    repaired = {}
    for gap, pairs in groups.items():
        source, target = directory / f'in-{gap}', directory / f'out-{gap}'
        source.mkdir(); target.mkdir()
        for index, (left, right) in enumerate(pairs):
            for side, frame in enumerate((left, right)):
                Image.fromarray(frames[frame]).save(source / f'{index*2+side:08d}.png', compress_level=0)
        # RIFE uses position = output_index * input_count / output_count.
        # Pair boundaries also produce images; those images are NEVER used.
        dense_gap = gap*2
        command = [request['rife_executable'], '-i', str(source),
                   '-n', str(len(pairs)*2*dense_gap), '-m', request['model_path']]
        if supports_raw_output(request['rife_executable']):
            selected = {index*2*dense_gap+step: (index, step)
                        for index in range(len(pairs)) for step in range(1, dense_gap)}
            retained = stream_frames(command + ['-r', '-p', '0'], frames[0].shape,
                                     len(pairs)*2*dense_gap, selected)
        else:
            run(command + ['-o', str(target), '-f', '%08d.png'])
            retained = {}
            for index in range(len(pairs)):
                for step in range(1, dense_gap):
                    with Image.open(target / f'{index*2*dense_gap+step+1:08d}.png') as image:
                        retained[index, step] = np.array(image.convert('RGB'))
        for index, (left, right) in enumerate(pairs):
            candidates = [retained[index, step] for step in range(1, dense_gap)]
            choices, evidence = choose_samples(frames[left], frames[right], candidates, gap)
            for step, choice in enumerate(choices, 1):
                repaired[left+step] = candidates[choice]
            if timing_reports is not None:
                timing_reports.append({'span': [offset+left, offset+right], **evidence})
        del retained
    return repaired


def restore(request, cut, analysis, output, progress):
    width, height = int(request['width']), int(request['height'])
    rate = str(Fraction(str(request['frame_rate'])).limit_denominator(1000000))
    spans = analysis['spans']
    # Bound temporary storage/RAM by pixels, not by a particular video's length.
    # Leave room for oversampled candidates as well as pending originals.
    # A larger bounded batch avoids repeatedly loading the same GPU model.
    capacity = max(2, (256*1024*1024)//(width*height*3))
    timing_reports = []
    max_gap = max(right-left for left, right in spans)
    capacity = max(capacity, max_gap+2)
    decode = source_args(request, cut) + ['-an', '-vf',
        frame_clock_filter(request)+f',scale={width}:{height}:force_original_aspect_ratio=decrease,pad={width}:{height}:(ow-iw)/2:(oh-ih)/2',
        '-fps_mode', 'passthrough', '-pix_fmt', 'rgb24', '-f', 'rawvideo', '-']
    encode = [request['ffmpeg'], '-v', 'error', '-y', '-f', 'rawvideo', '-pix_fmt', 'rgb24',
        '-s', f'{width}x{height}', '-framerate', rate, '-i', '-', '-an',
        '-vf', 'scale=out_color_matrix=bt709:out_range=tv,format=yuv420p',
        '-c:v', 'libx264', '-preset', 'fast', '-crf', '16', '-pix_fmt', 'yuv420p',
        '-colorspace', 'bt709', '-color_primaries', 'bt709', '-color_trc', 'bt709', '-color_range', 'tv', str(output)]
    with tempfile.TemporaryFile() as de, tempfile.TemporaryFile() as ee:
        decoder = subprocess.Popen(decode, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=de, **FLAGS)
        encoder = subprocess.Popen(encode, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=ee, **FLAGS)
        offset, pending, total_repaired = 0, [], 0
        try:
            eof = False
            while not eof or pending:
                while len(pending) < capacity and not eof:
                    raw = read_frame(decoder.stdout, width*height*3)
                    if raw is None:
                        eof = True
                    else:
                        pending.append(np.frombuffer(raw, dtype=np.uint8).reshape(height, width, 3))
                if not pending:
                    break
                # Keep any crossing span in the next batch with both anchors.
                boundary = offset+len(pending)
                if not eof:
                    crossing = [left for left, right in spans if left < boundary <= right]
                    if crossing:
                        boundary = min(crossing)
                count = boundary-offset
                if count <= 0:
                    raise RuntimeError('Restoration buffer cannot contain its anchors')
                local_spans = [(l, r) for l, r in spans if offset <= l < boundary and r < offset+len(pending)]
                with tempfile.TemporaryDirectory(prefix='frames-', dir=output.parent) as temp:
                    repaired = restore_batch(pending, offset, local_spans, request, Path(temp), timing_reports)
                    for index, original in enumerate(pending[:count]):
                        encoder.stdin.write(repaired.get(index, original).tobytes())
                    total_repaired += sum(index < count for index in repaired)
                offset += count
                pending = pending[count:]
                progress(offset, analysis['frame_count'], total_repaired)
            encoder.stdin.close()
            if decoder.wait() or encoder.wait():
                de.seek(0); ee.seek(0)
                raise RuntimeError((de.read()+ee.read()).decode(errors='replace')[-3000:])
            if offset != analysis['frame_count']:
                raise RuntimeError('Restoration changed decoded frame count')
        finally:
            decoder.stdout.close()
            for process in (decoder, encoder):
                if process.poll() is None:
                    process.kill(); process.wait()
            if not encoder.stdin.closed:
                encoder.stdin.close()
    analysis['motion_timing'] = timing_reports
    return total_repaired


def atomic_json(path, value):
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(value, ensure_ascii=False), encoding='utf-8')
    # Windows readers can briefly prevent replacement of an open destination.
    for delay in (0.02, 0.05, 0.1, 0.2, None):
        try:
            os.replace(temporary, path)
            return
        except PermissionError:
            if delay is None:
                raise
            time.sleep(delay)


def publish_progress(path, value):
    # UI telemetry must never discard an expensive, otherwise valid render.
    # Keep the previous complete JSON when a reader temporarily locks it.
    try:
        atomic_json(path, value)
    except OSError:
        pass


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--input', required=True)
    parser.add_argument('--output', required=True)
    args = parser.parse_args()
    request = json.loads(Path(args.input).read_text(encoding='utf-8'))
    result_path = Path(args.output)
    root = result_path.parent
    source = Path(request['source']).stat()
    models = [(p.name, p.stat().st_size, p.stat().st_mtime_ns) for p in Path(request['model_path']).iterdir() if p.is_file()]
    outputs, reports = [], []
    for index, cut in enumerate(request['cuts']):
        signature = hashlib.sha256(json.dumps([VERSION, request['source'], source.st_size, source.st_mtime_ns,
            cut, request['width'], request['height'], request['frame_rate'], models], sort_keys=True).encode()).hexdigest()
        cached, video = root/f'{signature}.json', root/f'{signature}.mp4'
        if cached.is_file():
            report = json.loads(cached.read_text(encoding='utf-8'))
            if not report['spans'] or (video.is_file() and video.stat().st_size):
                reports.append(report); outputs.append(str(video) if report['spans'] else None)
                continue
        def progress(frame=0, total=0, repaired=0):
            publish_progress(root/'progress.json', {'cut': index+1, 'cuts': len(request['cuts']),
                'frame': frame, 'frames': total, 'repaired_frames': repaired,
                'message': f'녹화 끊김 보정 · 구간 {index+1}/{len(request["cuts"])} · {frame}/{total}프레임' if total else f'녹화 끊김 확인 · 구간 {index+1}/{len(request["cuts"])}'})
        progress()
        report = analyze(request, cut)
        if report['spans']:
            staged = video.with_suffix('.partial.mp4')
            try:
                report['repaired_frames'] = restore(request, cut, report, staged, progress)
                os.replace(staged, video)
            finally:
                staged.unlink(missing_ok=True)
        reports.append(report)
        outputs.append(str(video) if report['spans'] else None)
        atomic_json(cached, report)
    atomic_json(result_path, {'video_paths': outputs, 'reports': reports,
        'review_required': any(r['spans'] for r in reports)})
    publish_progress(root/'progress.json', {'message': '끊김 보정 처리 완료 · 소리와 자막을 합쳐 MP4를 저장합니다.'})


if __name__ == '__main__':
    main()
