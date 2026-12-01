"""Align selected subtitle segments with an explicitly selected offline CTC model."""
import argparse
import hashlib
import json
import math
import os
import re
from pathlib import Path
import subprocess
import unicodedata
from copy import deepcopy

try:
    from .ctc_alignment import AlignmentError, NoAlignmentPathError, align_tokens, frame_intervals_to_seconds, acoustically_supported, speech_onset, contextual_onset_support
except ImportError:
    from ctc_alignment import AlignmentError, NoAlignmentPathError, align_tokens, frame_intervals_to_seconds, acoustically_supported, speech_onset, contextual_onset_support


def extract_alignment_audio(request, segment, window_start, window_end, sample_rate):
    import numpy as np
    # A transcript row records the track actually recognized. The global
    # setting is only a default for older rows without that provenance.
    track = int(segment.get('track_index', request.get('track_index', 0)))
    if track < 0:
        raise AlignmentError('자막 음성 트랙 번호가 올바르지 않습니다.')
    command = [request['ffmpeg'], '-v', 'error', '-ss', str(window_start),
               '-t', str(window_end-window_start), '-i', request['source'],
               '-map', f'0:a:{track}', '-vn', '-ac', '1', '-ar', str(sample_rate), '-f', 'f32le', '-']
    extracted = subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True, timeout=120,
                               **({'creationflags': subprocess.CREATE_NO_WINDOW} if os.name == 'nt' else {}))
    if extracted.returncode or not extracted.stdout:
        raise AlignmentError('자막 정렬용 원본 음성을 읽지 못했습니다.')
    return np.frombuffer(extracted.stdout, dtype='<f4').copy()


def guard_fallback_onset(row, audio, window_start, sample_rate):
    words = row.get('words') or []
    protected = ('offline_ctc_alignment', 'ctc_onset_alignment', 'speech_activity_onset', 'contextual_speech_onset')
    if not words or all(w.get('timing_basis') in protected for w in words) or sample_rate != 16000:
        return row
    try:
        import numpy as np
        from faster_whisper.vad import get_vad_model
    except ImportError:
        return row
    # Use the existing offline Silero asset bundled with the selected runtime.
    padded = np.pad(audio, (0, (-len(audio)) % 512))
    probabilities = get_vad_model()(padded)
    result = deepcopy(row)
    changed = []
    for word in result['words']:
        if word.get('timing_basis') in protected:
            continue
        onset = speech_onset(probabilities, window_start, 512/sample_rate,
                             word['start_sec'], word['end_sec'])
        if onset is not None:
            changed.append(word['word'])
            word.update(start_sec=onset, timing_basis='speech_activity_onset',
                        original_start_sec=word['start_sec'])
    if not changed:
        return row
    reason = '원본 발화 확률로 시작 시각 재추정: ' + ', '.join(changed) + ' · 단어 인식과 동기 검수 필요'
    result['alignment_warning'] = ' · '.join(filter(None, (result.get('alignment_warning'), reason)))
    return result


class UnsupportedTextError(AlignmentError):
    pass


class AlignmentCheckpoint:
    def __init__(self, request, path=None):
        self.path = Path(path) if path else None
        self.total = len(request['segments'])
        self.results = []
        identities = []
        for path in [Path(request['source']), *sorted(Path(request['model_path']).glob('*'))]:
            if path.is_file():
                stat = path.stat()
                identities.append([str(path.resolve()), stat.st_size, stat.st_mtime_ns])
        self.signature = hashlib.sha256(json.dumps(['numeric-ctc-v10-track-provenance', request, identities],
            sort_keys=True, ensure_ascii=False).encode()).hexdigest()
        if self.path and self.path.is_file():
            try:
                saved = json.loads(self.path.read_text(encoding='utf-8'))
                results = saved.get('segments')
                if (saved.get('signature') == self.signature and isinstance(results, list)
                        and len(results) <= self.total and all(isinstance(row, dict) and
                            row.get('text') == request['segments'][i]['text'] for i,row in enumerate(results))):
                    self.results = results
            except (OSError, ValueError, AttributeError):
                pass

    def append(self, row):
        self.results.append(row)
        if self.path:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            temporary = self.path.with_suffix('.tmp')
            temporary.write_text(json.dumps({'signature':self.signature,'segments':self.results},
                ensure_ascii=False), encoding='utf-8')
            os.replace(temporary, self.path)
            progress = self.path.with_name('aligned.progress.json')
            temporary = progress.with_suffix('.tmp')
            temporary.write_text(json.dumps({'message': f'자막 음성 정렬 {len(self.results)}/{self.total}',
                'completed':len(self.results),'total':self.total}, ensure_ascii=False), encoding='utf-8')
            os.replace(temporary, progress)


def retain_asr_timing(segment, error):
    return {**segment, 'timing_basis': 'asr_fallback',
            'alignment_warning': str(error) + ' · 기존 인식 시각 유지, 검수 필요'}


def korean_number(number, native=False):
    value = int(number)
    if native and 0 < value < 100:
        tens = ('', '열', '스물', '서른', '마흔', '쉰', '예순', '일흔', '여든', '아흔')
        units = ('', '한', '두', '세', '네', '다섯', '여섯', '일곱', '여덟', '아홉')
        return '스무' if value == 20 else tens[value//10] + units[value % 10]
    if value == 0:
        return '영'
    digits, result = '영일이삼사오육칠팔구', ''
    for group_index, group_unit in enumerate(('', '만', '억', '조', '경')):
        group = value % 10000
        value //= 10000
        part = ''
        for power, unit in enumerate(('', '십', '백', '천')):
            digit = group // (10**power) % 10
            if digit:
                part = ('' if digit == 1 and power else digits[digit]) + unit + part
        if part:
            result = part + group_unit + result
        if not value:
            return result
    raise UnsupportedTextError('정렬할 숫자 범위가 너무 큽니다.')


def spoken_number_form(word, reading):
    # Keep the displayed caption unchanged. Try both common Korean readings
    # against audio; never pick a timing merely from the written number.
    def replace_number(match):
        literal = match.group().replace(',', '')
        suffix = word[match.end():]
        native = reading == 'native' and bool(re.match(r'(개|명|번|살|시|마리|잔|장|대|권|채|송이|가지)', suffix))
        if '.' in literal:
            integer, fraction = literal.split('.')
            return korean_number(integer) + '점' + ''.join('영일이삼사오육칠팔구'[int(c)] for c in fraction)
        return korean_number(literal, native)
    return re.sub(r'\d+(?:,\d{3})*(?:\.\d+)?', replace_number, word)


def liaison_candidate(text):
    # Pronunciation candidate only, selected against audio alongside spelling.
    # Simple liaison: https://m.korean.go.kr/kornorms/regltn/regltnView.do?regltn_code=0002&regltn_no=346
    # Do not guess compound-coda, ㅎ-deletion or ㄷ/ㅌ palatalization rules.
    consonants = {1:0, 2:1, 4:2, 8:5, 16:6, 17:7, 19:9, 20:10, 22:12, 23:14, 24:15, 26:17}
    chars = list(text)
    for i in range(len(chars)-1):
        left, right = ord(chars[i])-0xac00, ord(chars[i+1])-0xac00
        if not (0 <= left < 11172 and 0 <= right < 11172):
            continue
        final = left % 28
        if final in consonants and right//588 == 11:
            chars[i] = chr(0xac00+left-final)
            chars[i+1] = chr(0xac00+consonants[final]*588+right%588)
    return ''.join(chars)


def text_tokens(text, tokenizer, reading='sino'):
    tokens, groups = [], []
    for word in str(text).split():
        spoken = ''.join(c for c in word if not unicodedata.category(c).startswith(('P', 'S')))
        if not spoken:
            continue
        if reading.endswith('+liaison'):
            spoken = liaison_candidate(spoken)
        ids = tokenizer(spoken, add_special_tokens=False).input_ids
        if tokenizer.unk_token_id in ids and re.search(r'\d', word):
            spoken = ''.join(c for c in spoken_number_form(word, reading.split('+')[0])
                             if not unicodedata.category(c).startswith(('P', 'S')))
            if reading.endswith('+liaison'):
                spoken = liaison_candidate(spoken)
            ids = tokenizer(spoken, add_special_tokens=False).input_ids
        if not ids or tokenizer.unk_token_id in ids or tokenizer.pad_token_id in ids:
            raise UnsupportedTextError(f'정렬 모델이 지원하지 않는 표기: {word}')
        if tokens:
            separator = tokenizer.word_delimiter_token_id
            if separator is None:
                raise AlignmentError('이 모델에는 단어 구분 토큰이 없습니다.')
            tokens.append(separator)
        start = len(tokens)
        tokens.extend(ids)
        groups.append((word, start, len(tokens)))
    if not groups:
        raise UnsupportedTextError('정렬할 발화 문자가 없습니다.')
    return tokens, groups


def align_readings(context, target_index, tokenizer, emissions, blank_id):
    choices, seen = [], set()
    for reading in ('sino', 'native', 'sino+liaison', 'native+liaison'):
        try:
            tokens, groups = text_tokens(' '.join(row['text'] for row in context), tokenizer, reading)
            first = sum(len(text_tokens(row['text'], tokenizer, reading)[1]) for row in context[:target_index])
            targets = groups[first:first+len(text_tokens(context[target_index]['text'], tokenizer, reading)[1])]
        except UnsupportedTextError:
            # Vocabulary coverage differs between spellings/pronunciations.
            # A failed optional reading must not abort valid alternatives or
            # discard already aligned subtitles from the rest of the video.
            continue
        if tuple(tokens) in seen:
            continue
        seen.add(tuple(tokens))
        try:
            frames = align_tokens(emissions, tokens, blank_id)
        except NoAlignmentPathError:
            continue
        supported = [acoustically_supported(emissions, tokens[a:b], frames[a:b]) for _, a, b in targets]
        score = sum(f['mean_log_probability'] for f in frames) / len(frames)
        choices.append(((sum(supported), score), tokens, targets, frames, supported, reading))
    if not choices:
        raise NoAlignmentPathError('숫자 발음을 포함한 음성 정렬 경로가 없습니다.')
    best = max(choices, key=lambda choice: choice[0])
    # An alternate spelling/pronunciation can confirm the same onset even if
    # the best complete-context path uses another syllable token there.
    # Require the exact same acoustic frame, not a guessed timing tolerance.
    for index, (_, first, last) in enumerate(best[2]):
        for choice in choices:
            _, a, b = choice[2][index]
            if (choice[3][a]['start_frame'] == best[3][first]['start_frame']
                    and acoustically_supported(emissions, choice[1][a:a+1], choice[3][a:a+1])):
                best[3][first]['onset_confirmed_by_reading'] = True
                break
    _, all_groups = text_tokens(' '.join(row['text'] for row in context), tokenizer, best[-1])
    for (_, first, last), supported in zip(all_groups, contextual_onset_support(
            emissions, best[1], best[3], all_groups, blank_id, tokenizer.word_delimiter_token_id)):
        if supported:
            best[3][first]['speech_onset_between_anchors'] = True
    return best[1:]


def supported_context(context, tokenizer):
    result = []
    for row in context:
        try:
            text_tokens(row['text'], tokenizer)
        except UnsupportedTextError:
            continue
        result.append(row)
    return result


def apply_verified_onsets(words, candidates, supported_onsets, *, basis='ctc_onset_alignment'):
    """Keep a confirmed first syllable even when the word's ending is uncertain."""
    result = deepcopy(words)
    for i, (word, candidate, supported) in enumerate(zip(result, candidates, supported_onsets)):
        if not supported or word.get('timing_basis') in ('offline_ctc_alignment', 'ctc_onset_alignment'):
            continue
        start = candidate['start_sec']
        previous_end = result[i-1]['end_sec'] if i else 0
        if previous_end <= start < word['end_sec']:
            word.update(start_sec=start, timing_basis=basis,
                        original_start_sec=word['start_sec'])
    return result


def extend_verified_offsets(words, candidates, supported_offsets, window_end):
    """Do not clip a recognized final syllable at the old ASR estimate."""
    result = deepcopy(words)
    for i, (word, candidate, supported) in enumerate(zip(result, candidates, supported_offsets)):
        if not supported or word.get('timing_basis') == 'offline_ctc_alignment':
            continue
        end = candidate['end_sec']
        boundary = result[i+1]['start_sec'] if i+1 < len(result) else window_end
        if word['end_sec'] < end <= boundary:
            word.update(end_sec=end, end_timing_basis='ctc_offset_alignment',
                        original_end_sec=word['end_sec'])
    return result


def merge_verified_words(segment, candidates, supported):
    """Correct supported words without losing the rest of a partially matched line."""
    def letters(value):
        return ''.join(c for c in str(value) if not c.isspace()
                       and not unicodedata.category(c).startswith(('P', 'S')))
    originals = segment.get('words') or []
    if not originals or ''.join(letters(w['word']) for w in originals) != ''.join(
            letters(w['word']) for w in candidates):
        return None
    source, cursor = [], 0
    for word in originals:
        end = cursor + len(letters(word['word']))
        source.append((cursor, end, word))
        cursor = end
    fallback, cursor = [], 0
    for word in candidates:
        end = cursor + len(letters(word['word']))
        matching = [w for a, b, w in source if a < end and b > cursor]
        if not matching:
            return None
        fallback.append({'word': word['word'], 'start_sec': matching[0]['start_sec'],
                         'end_sec': matching[-1]['end_sec'], 'timing_basis': 'asr_fallback'})
        cursor = end
    accepted = list(supported)
    while True:
        words = [{**word, 'timing_basis': 'offline_ctc_alignment'} if accepted[i] else dict(fallback[i])
                 for i, word in enumerate(candidates)]
        # Rough ASR bounds must not veto a measured neighbouring word. Clip
        # only the uncertain interval to those acoustic anchors; do not stretch
        # it, shift the sentence, or label the clipped interval as verified.
        for i, word in enumerate(words):
            if accepted[i]:
                continue
            before = next((j for j in range(i-1, -1, -1) if accepted[j]), None)
            after = next((j for j in range(i+1, len(words)) if accepted[j]), None)
            start = max(word['start_sec'], words[before]['end_sec']) if before is not None else word['start_sec']
            end = min(word['end_sec'], words[after]['start_sec']) if after is not None else word['end_sec']
            if start < end and (start != word['start_sec'] or end != word['end_sec']):
                word.update(start_sec=start, end_sec=end, timing_basis='asr_bounded_by_alignment')
        # Infeasible intervals and conflicts between verified anchors still
        # require review; never delete speech to make an alignment fit.
        conflicts = {j for i in range(1, len(words))
                     if words[i]['start_sec'] < words[i-1]['end_sec']
                     for j in (i-1, i) if accepted[j]}
        if not conflicts:
            return words, accepted
        for i in conflicts:
            accepted[i] = False


def run_alignment(request, checkpoint_path=None):
    import numpy as np
    import torch
    # Set CPU thread budget before model construction as well as inference.
    torch.set_num_threads(max(1, int(os.environ.get('AICUT_ALIGNMENT_THREADS', '4'))))
    from transformers import AutoProcessor, AutoModelForCTC

    model_path = Path(request['model_path']).resolve()
    if not (model_path/'model.safetensors').is_file():
        raise AlignmentError('앱에서 다운로드한 자막 정렬 모델 폴더를 선택하세요.')
    # Inference must never trigger a hidden model/dependency download.
    os.environ['HF_HUB_OFFLINE'] = '1'
    processor = AutoProcessor.from_pretrained(str(model_path), local_files_only=True, trust_remote_code=False)
    model = AutoModelForCTC.from_pretrained(str(model_path), local_files_only=True,
                                          trust_remote_code=False, use_safetensors=True)
    device = request.get('device', 'auto')
    if device == 'auto':
        device = 'cuda' if torch.cuda.is_available() else 'cpu'
    if device == 'cpu':
        torch.set_num_threads(max(1, int(os.environ.get('AICUT_ALIGNMENT_THREADS', '4'))))
    model = model.to(device).eval()
    sample_rate = int(processor.feature_extractor.sampling_rate)
    stride = math.prod(model.config.conv_stride)
    checkpoint = AlignmentCheckpoint(request, checkpoint_path)
    result = checkpoint.results
    completed = len(result)
    for i, segment in enumerate(request['segments']):
        if i < completed:
            continue
        start, end = float(segment['start_sec']), float(segment['end_sec'])
        if not all(map(math.isfinite, (start, end))) or start < 0 or end <= start:
            raise AlignmentError('정렬 대상 대사의 시간 범위가 올바르지 않습니다.')
        try:
            text_tokens(segment['text'], processor.tokenizer)
        except UnsupportedTextError as error:
            checkpoint.append(retain_asr_timing(segment, error))
            print(f'SUBTITLE_ALIGNMENT_REVIEW {i+1}/{len(request["segments"])}', flush=True)
            continue
        context = supported_context(request.get('contexts', [[s] for s in request['segments']])[i], processor.tokenizer)
        target_index = next((n for n, row in enumerate(context) if all(row.get(k) == segment.get(k)
                            for k in ('start_sec', 'end_sec', 'text'))), None)
        if target_index is None:
            raise AlignmentError('앞뒤 대사에 정렬 대상 문장이 없습니다.')
        window_start = min(float(row['start_sec']) for row in context)
        window_end = max(float(row['end_sec']) for row in context)
        audio = extract_alignment_audio(request, segment, window_start, window_end, sample_rate)
        inputs = processor(audio, sampling_rate=sample_rate, return_tensors='pt')
        with torch.inference_mode():
            logits = model(**{key: value.to(device) for key, value in inputs.items()}).logits[0]
            emissions = logits.log_softmax(-1).cpu().numpy()
        try:
            # ASR segment bounds are the estimate being corrected, not truth.
            # Align the complete neighboring transcript in order, then select
            # the target words. Hard bounds previously forced late cues.
            tokens, target_groups, frames, supported, reading = align_readings(
                context, target_index, processor.tokenizer, emissions, int(model.config.pad_token_id))
        except NoAlignmentPathError as error:
            checkpoint.append(guard_fallback_onset(retain_asr_timing(segment, error),
                                                   audio, window_start, sample_rate))
            print(f'SUBTITLE_ALIGNMENT_REVIEW {i+1}/{len(request["segments"])}', flush=True)
            continue
        intervals = frame_intervals_to_seconds(frames, sample_rate=sample_rate, stride_samples=stride,
                                              source_start_sec=window_start, source_end_sec=window_end)
        words = [{'word': word, 'start_sec': intervals[first]['start_sec'],
                  'end_sec': intervals[last-1]['end_sec'],
                  'alignment_mean_log_probability': sum(frames[n]['mean_log_probability']
                                                       for n in range(first, last))/(last-first)}
                 for word, first, last in target_groups]
        warning = None
        if not all(supported):
            merged = merge_verified_words(segment, words, supported)
            onset_support = [frames[first].get('onset_confirmed_by_reading', False) or
                             acoustically_supported(emissions, tokens[first:first+1], frames[first:first+1])
                             for _, first, last in target_groups]
            if merged:
                corrected = apply_verified_onsets(merged[0], words, onset_support)
                corrected = apply_verified_onsets(corrected, words,
                    [frames[first].get('speech_onset_between_anchors', False) for _, first, last in target_groups],
                    basis='contextual_speech_onset')
                corrected = extend_verified_offsets(corrected, words,
                    [acoustically_supported(emissions, tokens[last-1:last], frames[last-1:last])
                     for _, first, last in target_groups], window_end)
                merged = corrected, merged[1]
            if not merged or not (any(merged[1]) or any(w.get('timing_basis') in
                    ('ctc_onset_alignment', 'contextual_speech_onset') or
                    w.get('end_timing_basis') == 'ctc_offset_alignment' for w in merged[0])):
                checkpoint.append(guard_fallback_onset(retain_asr_timing(segment,
                    NoAlignmentPathError('정렬 모델의 실제 음성 인식이 해당 대사를 뒷받침하지 못합니다.')),
                    audio, window_start, sample_rate))
                print(f'SUBTITLE_ALIGNMENT_REVIEW {i+1}/{len(request["segments"])}', flush=True)
                continue
            words, supported = merged
            unresolved = [word['word'] for word, accepted in zip(words, supported) if not accepted]
            warning = '단어 전체의 음성 대응이 불확실함(시작·종료 시각 부분 보정): ' + ', '.join(unresolved)
        aligned = {**segment, 'start_sec': min(start, words[0]['start_sec']),
                       'end_sec': max(end, words[-1]['end_sec']),
                       'original_start_sec': start, 'original_end_sec': end,
                       'words': words, 'timing_basis': 'partial_ctc_alignment' if warning else 'offline_ctc_alignment',
                       'number_reading': reading,
                       'alignment_context_sec': [window_start, window_end]}
        if warning:
            aligned['alignment_warning'] = warning + ' · 검수 필요'
        checkpoint.append(guard_fallback_onset(aligned, audio, window_start, sample_rate))
        print(f'SUBTITLE_ALIGNMENT {i+1}/{len(request["segments"])}', flush=True)
    return {'segments': result, 'model_path': str(model_path), 'device': device, 'human_review_required': True}


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--input', required=True)
    parser.add_argument('--output', required=True)
    args = parser.parse_args()
    result = run_alignment(json.loads(Path(args.input).read_text(encoding='utf-8')),
                           Path(args.output).with_suffix('.checkpoints.json'))
    Path(args.output).write_text(json.dumps(result, ensure_ascii=False), encoding='utf-8')
