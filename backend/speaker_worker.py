"""Group transcript segments by voice with a local speaker-embedding model.

Each transcript segment that is long enough is embedded with an x-vector model
(default ``microsoft/wavlm-base-plus-sv``) and the embeddings are grouped by
cosine similarity. The labels say "the same voice as other segments with this
label"; they do not name a person and are not verified identities. No model is
downloaded without an explicit ``--allow-download`` flag.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import wave
from pathlib import Path

DEFAULT_MODEL = 'microsoft/wavlm-base-plus-sv'
LOCAL_MODEL_FOLDER = 'wavlm-base-plus-sv'
MODEL_RATE = 16000
# The model card's example is 0.86 and notes the optimum is dataset-dependent. On a
# 4-speaker English LibriSpeech mix (24 utterances) 0.86 merged two voices and 0.90
# separated all four; Korean broadcasts have not been measured.
DEFAULT_THRESHOLD = 0.90
LIMITATION = ('같은 목소리로 보이는 구간을 묶은 결과입니다. 사람 이름이나 신원을 확인하지 않으며, '
              '겹친 말·짧은 말·잡음이 많은 구간은 다른 화자로 묶이거나 묶이지 않을 수 있습니다.')


def parse_track(value):
    index, separator, name = str(value).partition(':')
    if not separator or not index.isdecimal() or not name:
        raise ValueError('오디오 트랙은 번호:파일 경로 형식이어야 합니다.')
    path = Path(name).expanduser().resolve()
    if not path.is_file():
        raise ValueError(f'화자 구분에 사용할 오디오 파일을 찾을 수 없습니다: {path}')
    return int(index), path


def read_segment(path, start_sec, end_sec):
    """Return mono float32 samples and the file's sample rate for one source range."""
    import numpy as np
    with wave.open(str(path), 'rb') as stream:
        rate, width, channels = stream.getframerate(), stream.getsampwidth(), stream.getnchannels()
        if stream.getcomptype() != 'NONE' or width not in (1, 2, 4) or channels < 1:
            raise ValueError('화자 구분에는 8·16·32비트 PCM WAV 트랙이 필요합니다.')
        total = stream.getnframes()
        first = min(total, max(0, math.floor(start_sec * rate)))
        last = min(total, max(first, math.ceil(end_sec * rate)))
        stream.setpos(first)
        raw = stream.readframes(last - first)
    values = np.frombuffer(raw, dtype={1: 'u1', 2: '<i2', 4: '<i4'}[width]).astype(np.float32)
    if len(values) % channels:
        raise ValueError('오디오 프레임이 중간에 끊어져 화자 구분을 중단했습니다.')
    if width == 1:
        values -= 128
    values /= float(1 << (width * 8 - 1))
    return values.reshape(-1, channels).mean(axis=1, dtype=np.float32), rate


def resample_to_model_rate(samples, rate, target=MODEL_RATE):
    """Low-pass then resample; integer ratios are decimated without interpolation."""
    import numpy as np
    samples = np.asarray(samples, dtype=np.float32)
    if rate == target or len(samples) == 0:
        return samples
    if rate <= 0:
        raise ValueError('오디오 샘플 레이트가 올바르지 않습니다.')
    if rate > target:
        cutoff = 0.5 * target / rate * 0.95
        taps = 101
        n = np.arange(taps) - (taps - 1) / 2
        kernel = 2 * cutoff * np.sinc(2 * cutoff * n) * np.hamming(taps)
        kernel /= kernel.sum()
        samples = np.convolve(samples, kernel.astype(np.float32), mode='same').astype(np.float32)
        if rate % target == 0:
            return samples[::rate // target].copy()
    duration = len(samples) / rate
    count = max(1, int(round(duration * target)))
    source_times = np.arange(len(samples), dtype=np.float64) / rate
    target_times = np.arange(count, dtype=np.float64) / target
    return np.interp(target_times, source_times, samples).astype(np.float32)


def embedding_windows(samples, rate=MODEL_RATE, window_sec=8.0, max_windows=3):
    """Split a long segment into evenly spaced windows to bound model input length."""
    length = int(window_sec * rate)
    if len(samples) <= length:
        return [samples]
    count = min(max_windows, math.ceil(len(samples) / length))
    if count <= 1:
        return [samples[:length]]
    starts = [round(index * (len(samples) - length) / (count - 1)) for index in range(count)]
    return [samples[start:start + length] for start in starts]


def model_source(model_directory, allow_download):
    folder = str(model_directory or '')
    if not folder.strip() or not Path(folder).is_absolute():
        raise ValueError('실행 환경에서 모델 저장 폴더를 지정하세요. 화자 구분 모델도 해당 폴더를 사용합니다.')
    if type(allow_download) is not bool:
        raise ValueError('화자 구분 모델 다운로드 선택값이 올바르지 않습니다.')
    root = Path(folder)
    local = root / LOCAL_MODEL_FOLDER
    name = str(local) if (local / 'config.json').is_file() else DEFAULT_MODEL
    return name, {'cache_dir': str(root / '.cache' / 'huggingface' / 'hub'), 'local_files_only': not allow_download}


def load_speaker_model(model_directory, allow_download):
    name, options = model_source(model_directory, allow_download)
    from transformers import AutoFeatureExtractor, AutoModelForAudioXVector
    try:
        extractor = AutoFeatureExtractor.from_pretrained(name, **options)
        model = AutoModelForAudioXVector.from_pretrained(name, **options).eval()
    except OSError as error:
        if options['local_files_only']:
            raise ValueError('지정한 모델 폴더에 화자 구분 모델이 없습니다. 모델 다운로드 허용을 선택하거나 '
                             f'모델 폴더 안에 {LOCAL_MODEL_FOLDER} 폴더를 넣어 주세요.') from error
        raise
    return extractor, model, name


def embed_segments(windows_per_segment, extractor, model, device='cpu'):
    """Return one L2-normalized embedding per segment (mean of its window embeddings)."""
    import numpy as np
    import torch
    results = []
    for windows in windows_per_segment:
        inputs = extractor([window for window in windows], sampling_rate=MODEL_RATE,
                           return_tensors='pt', padding=True)
        if device == 'cuda':
            inputs = inputs.to('cuda')
        with torch.inference_mode():
            vectors = model(**inputs).embeddings
        vectors = torch.nn.functional.normalize(vectors, dim=-1).mean(dim=0)
        vector = torch.nn.functional.normalize(vectors, dim=-1).cpu().numpy().astype(np.float32)
        if not np.all(np.isfinite(vector)):
            raise ValueError('화자 구분 모델의 결과가 올바르지 않습니다.')
        results.append(vector)
    return results


def _normalize_rows(matrix):
    import numpy as np
    norms = np.linalg.norm(matrix, axis=1, keepdims=True)
    norms[norms == 0] = 1
    return matrix / norms


def cluster_speakers(vectors, threshold, max_speakers=None):
    """Group unit vectors by cosine similarity to cluster centroids.

    Returns ``(labels, similarities)`` where labels are 0-based cluster numbers in
    order of first appearance and similarities are each vector's cosine similarity
    to its cluster centroid.
    """
    import numpy as np
    if not 0 < float(threshold) < 1:
        raise ValueError('화자 유사도 기준은 0과 1 사이여야 합니다.')
    if max_speakers is not None and (type(max_speakers) is not int or max_speakers < 1):
        raise ValueError('최대 화자 수는 1 이상의 정수여야 합니다.')
    if not len(vectors):
        return [], []
    data = _normalize_rows(np.asarray(vectors, dtype=np.float64))
    # 1) Sequential assignment builds initial groups without a fixed count.
    sums, members = [], []
    for row in data:
        if sums:
            centroids = _normalize_rows(np.asarray(sums))
            scores = centroids @ row
            best = int(np.argmax(scores))
            if scores[best] >= threshold:
                sums[best] = sums[best] + row
                members[best] += 1
                continue
        sums.append(row.copy())
        members.append(1)
    centroids = _normalize_rows(np.asarray(sums))

    def reassign(centroids):
        labels = np.argmax(data @ centroids.T, axis=1)
        kept = [index for index in range(len(centroids)) if np.any(labels == index)]
        centroids = _normalize_rows(np.asarray([data[labels == index].sum(axis=0) for index in kept]))
        return np.argmax(data @ centroids.T, axis=1), centroids

    # 2) Reassign every vector to its nearest centroid with the updated centroids.
    for _ in range(3):
        labels, centroids = reassign(centroids)
    # 3) Merge groups whose voices are as similar as the threshold, or until the
    #    user's maximum speaker count is respected.
    while len(centroids) > 1:
        similarity = centroids @ centroids.T
        np.fill_diagonal(similarity, -np.inf)
        first, second = np.unravel_index(int(np.argmax(similarity)), similarity.shape)
        too_many = max_speakers is not None and len(centroids) > max_speakers
        if similarity[first, second] < threshold and not too_many:
            break
        labels = np.where(labels == second, first, labels)
        kept = [index for index in range(len(centroids)) if np.any(labels == index)]
        centroids = _normalize_rows(np.asarray([data[labels == index].sum(axis=0) for index in kept]))
        labels = np.argmax(data @ centroids.T, axis=1)
    labels, centroids = reassign(centroids)
    order, renumbered = {}, []
    for label in labels.tolist():
        if label not in order:
            order[label] = len(order)
        renumbered.append(order[label])
    similarities = [float(data[index] @ centroids[label]) for index, label in enumerate(labels.tolist())]
    return renumbered, similarities


def speaker_tag(number):
    return f'SPEAKER_{number + 1:02d}'


def load_segments(path):
    payload = json.loads(Path(path).read_text(encoding='utf-8'))
    segments = payload.get('segments') if isinstance(payload, dict) else None
    if not isinstance(segments, list):
        raise ValueError('화자 구분 입력에는 segments 목록이 필요합니다.')
    result = []
    for item in segments:
        if not isinstance(item, dict):
            raise ValueError('화자 구분 입력 구간이 올바르지 않습니다.')
        values = [item.get(key) for key in ('index', 'track_index', 'start_sec', 'end_sec')]
        if (type(values[0]) is not int or type(values[1]) is not int
                or any(type(value) not in (int, float) or not math.isfinite(value) for value in values[2:])
                or values[2] < 0 or values[3] <= values[2]):
            raise ValueError('화자 구분 입력 구간의 번호나 시각이 올바르지 않습니다.')
        result.append({'index': values[0], 'track_index': values[1],
                       'start_sec': float(values[2]), 'end_sec': float(values[3])})
    if len({item['index'] for item in result}) != len(result):
        raise ValueError('화자 구분 입력 구간 번호가 중복되었습니다.')
    return result


def diarize(segments, tracks, *, threshold, max_speakers=None, min_segment_sec=1.0,
            embed=None, model_name=DEFAULT_MODEL):
    """Assign speaker tags to segments; ``embed`` maps a list of window lists to vectors."""
    if not 0 < min_segment_sec:
        raise ValueError('화자 구분 최소 구간 길이는 0보다 커야 합니다.')
    usable, skipped = [], {}
    for item in segments:
        if item['track_index'] not in tracks:
            raise ValueError(f"오디오 트랙 {item['track_index']}이 화자 구분 입력에 없습니다.")
        if item['end_sec'] - item['start_sec'] < min_segment_sec:
            skipped[item['index']] = 'too_short'
            continue
        samples, rate = read_segment(tracks[item['track_index']], item['start_sec'], item['end_sec'])
        if len(samples) < min_segment_sec * rate * 0.5:
            skipped[item['index']] = 'audio_missing'
            continue
        usable.append((item, embedding_windows(resample_to_model_rate(samples, rate))))
    vectors = embed([windows for _, windows in usable]) if usable else []
    if len(vectors) != len(usable):
        raise ValueError('화자 구분 모델이 일부 구간의 결과를 돌려주지 않았습니다.')
    labels, similarities = cluster_speakers(vectors, threshold, max_speakers)
    assigned = {item['index']: (label, similarity)
                for (item, _), label, similarity in zip(usable, labels, similarities)}
    output, totals = [], {}
    for item in segments:
        if item['index'] in assigned:
            label, similarity = assigned[item['index']]
            tag = speaker_tag(label)
            totals.setdefault(tag, {'speaker_tag': tag, 'segment_count': 0, 'speech_sec': 0.0})
            totals[tag]['segment_count'] += 1
            totals[tag]['speech_sec'] += item['end_sec'] - item['start_sec']
            output.append({'index': item['index'], 'speaker_tag': tag,
                           'centroid_similarity': round(similarity, 6), 'basis': 'voice_embedding'})
        else:
            output.append({'index': item['index'], 'speaker_tag': 'UNKNOWN', 'centroid_similarity': None,
                           'basis': skipped[item['index']]})
    return {'segments': output,
            'speakers': [{**value, 'speech_sec': round(value['speech_sec'], 3)} for value in totals.values()],
            'threshold': float(threshold), 'max_speakers': max_speakers, 'min_segment_sec': float(min_segment_sec),
            'model': model_name, 'limitation': LIMITATION}


def main():
    parser = argparse.ArgumentParser(description='대사 구간을 목소리 기준으로 화자별로 묶습니다.')
    parser.add_argument('--audio', action='append', default=[], required=True, help='트랙 번호:PCM WAV 경로')
    parser.add_argument('--segments', required=True, help='index·track_index·start_sec·end_sec 목록 JSON')
    parser.add_argument('--output', required=True)
    parser.add_argument('--model-directory', required=True)
    parser.add_argument('--allow-download', action='store_true')
    parser.add_argument('--device', choices=('cpu', 'cuda'), default='cpu')
    parser.add_argument('--threshold', type=float, default=DEFAULT_THRESHOLD)
    parser.add_argument('--max-speakers', type=int)
    parser.add_argument('--min-segment-sec', type=float, default=1.0)
    args = parser.parse_args()
    tracks = dict(parse_track(value) for value in args.audio)
    if len(tracks) != len(args.audio):
        raise ValueError('오디오 트랙 번호가 중복되었습니다.')
    segments = load_segments(args.segments)
    extractor, model, name = load_speaker_model(args.model_directory, bool(args.allow_download))
    if args.device == 'cuda':
        import torch
        if not torch.cuda.is_available():
            raise ValueError('선택한 CUDA 장치를 사용할 수 없습니다. 실행 환경을 확인하세요.')
        model = model.to('cuda')
    result = diarize(segments, tracks, threshold=args.threshold, max_speakers=args.max_speakers,
                     min_segment_sec=args.min_segment_sec, model_name=name,
                     embed=lambda windows: embed_segments(windows, extractor, model, args.device))
    output = Path(args.output).expanduser().resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = output.with_suffix(output.suffix + '.tmp')
    temporary.write_text(json.dumps(result, ensure_ascii=False, allow_nan=False), encoding='utf-8')
    os.replace(temporary, output)


if __name__ == '__main__':
    main()
