"""Recheck internally inconsistent ASR locally, without rewriting source analysis."""
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import subprocess
import unicodedata
from difflib import SequenceMatcher

from .environment import find_tool
from .stt import SttError, transcribe_tracks


def speech_text(text):
    return ''.join(c.casefold() for c in unicodedata.normalize('NFKC', text) if c.isalnum())


def incomplete_words(row):
    words = row.get('words') or []
    return not words or speech_text(row['text']) != speech_text(''.join(w.get('word', '') for w in words))


def retain_verified_onsets(previous, revised):
    """A recovery pass must not replace an acoustic anchor with an ASR guess."""
    result = deepcopy(revised)
    verified = ('offline_ctc_alignment', 'ctc_onset_alignment')
    def anchored_letters(row):
        return sum(len(speech_text(w['word'])) if w.get('timing_basis') == 'offline_ctc_alignment'
                   else 1 if w.get('timing_basis') == 'ctc_onset_alignment' else 0
                   for w in row.get('words', []))
    def same_interval(a, b):
        # JSON arithmetic can differ in the last binary digits. Nanosecond
        # normalization is numerical equivalence, not a guessed speech delay.
        return all(round(float(a[key])*1_000_000_000) == round(float(b[key])*1_000_000_000)
                   for key in ('start_sec', 'end_sec'))
    # ASR can merge several words into one unaligned token. Keep the stronger
    # measured segmentation for unchanged speech instead of revealing it early.
    for i, row in enumerate(result):
        matches = [old for old in previous if old.get('track_index', 0) == row.get('track_index', 0)
                   and old['start_sec'] < row['end_sec'] and old['end_sec'] > row['start_sec']
                   and (speech_text(old['text']) == speech_text(row['text'])
                        or same_interval(old, row))]
        if matches:
            best = max(matches, key=anchored_letters)
            if anchored_letters(best) > anchored_letters(row):
                preserved = deepcopy(best)
                for key in ('recognition_warning', 'recognition_context_sec'):
                    if key in row:
                        preserved[key] = row[key]
                if speech_text(best['text']) != speech_text(row['text']):
                    preserved['recognition_warning'] = (
                        '같은 발화의 재인식이 기존 음성 정렬 근거를 잃어 원래 대사와 보정 시각을 유지했습니다. 검수 필요')
                    preserved['rejected_recognition_text'] = row['text']
                result[i] = preserved
    for track in {r.get('track_index', 0) for r in previous}:
        old = [w for r in previous if r.get('track_index', 0) == track for w in r.get('words', [])]
        new = [w for r in result if r.get('track_index', 0) == track for w in r.get('words', [])]
        matcher = SequenceMatcher(None, [speech_text(w['word']) for w in old],
                                  [speech_text(w['word']) for w in new], autojunk=False)
        for a, b, size in matcher.get_matching_blocks():
            for offset in range(size):
                anchor, word = old[a+offset], new[b+offset]
                if anchor.get('timing_basis') not in verified or word.get('timing_basis') in verified:
                    continue
                # Require the same temporal occurrence as well as matching text.
                start = anchor['start_sec']
                lower = max(word['start_sec'], new[b+offset-1]['end_sec'] if b+offset else 0)
                if lower <= start < word['end_sec']:
                    word.update(start_sec=start, timing_basis='ctc_onset_alignment',
                                original_start_sec=word['start_sec'], onset_evidence='previous_alignment_pass')
    return result


def repair_windows(cuts, transcript):
    """Use neighboring utterance boundaries, never a fixed per-video offset."""
    windows = []
    for track in sorted({r.get('track_index', 0) for r in transcript}):
        rows = sorted((r for r in transcript if r.get('track_index', 0) == track),
                      key=lambda r: (r['start_sec'], r['end_sec']))
        for i, row in enumerate(rows):
            needs_recheck = incomplete_words(row) or (
                row.get('alignment_warning') and not row.get('recognition_warning'))
            if not needs_recheck or not any(
                    c.get('pacing_mode') != 'CUT' and row['start_sec'] < c['source_end_sec']
                    and row['end_sec'] > c['source_start_sec'] for c in cuts):
                continue
            context = rows[max(0, i-1):i+2]
            if row.get('alignment_warning') and row.get('alignment_context_sec'):
                first, last = row['alignment_context_sec']
                context = [r for r in context if first <= r['start_sec'] and r['end_sec'] <= last]
                if row not in context:
                    context.append(row)
            start, end = min(r['start_sec'] for r in context), max(r['end_sec'] for r in context)
            while True:
                overlapping = [r for r in rows if r['start_sec'] < end and r['end_sec'] > start]
                expanded = min(r['start_sec'] for r in overlapping), max(r['end_sec'] for r in overlapping)
                if expanded == (start, end):
                    break
                start, end = expanded
            if windows and windows[-1]['track_index'] == track and start <= windows[-1]['end_sec']:
                windows[-1]['end_sec'] = max(end, windows[-1]['end_sec'])
            else:
                windows.append(dict(track_index=track, start_sec=start, end_sec=end))
    return windows


def recheck_subtitle_speech(cuts, transcript, source, configuration, directory, runner=None, *, progress=None):
    runner = runner or subprocess.run
    revised = deepcopy(transcript)
    windows = repair_windows(cuts, revised)
    if not windows:
        return revised, []
    root = Path(directory)
    root.mkdir(parents=True, exist_ok=True)
    reports = []
    ffmpeg = configuration.get('ffmpeg') or find_tool('ffmpeg')
    for index, window in enumerate(windows):
        if progress:
            progress(f'자막 대사 재확인 {index + 1}/{len(windows)}')
        start, end, track = window['start_sec'], window['end_sec'], window['track_index']
        # Keep complete neighboring rows; never remove a row crossing the window.
        originals = [r for r in revised if r.get('track_index', 0) == track
                     and r['start_sec'] >= start and r['end_sec'] <= end]
        reason = ('음성 정렬 불일치' if any(r.get('alignment_warning') for r in originals)
                  else '문장·단어 불일치')
        report = {**window, 'original_segments': deepcopy(originals), 'status': 'review_required',
                  'trigger': reason}
        work = root / str(index)
        work.mkdir(exist_ok=True)
        # Reuse only a completed decode for the same source, settings and
        # neighboring speech. Failed/interrupted attempts remain retryable.
        cache = work / 'completed.json'
        signature = None
        try:
            source_path = Path(source).resolve()
            stat = source_path.stat()
            signature = hashlib.sha256(json.dumps({
                'version': 1, 'source': str(source_path),
                'size': stat.st_size, 'mtime_ns': stat.st_mtime_ns,
                'configuration': configuration, 'window': window,
                'originals': originals,
            }, sort_keys=True, ensure_ascii=False).encode('utf-8')).hexdigest()
        except OSError:
            pass
        try:
            if not ffmpeg or not configuration.get('executable'):
                raise ValueError('선택한 음성 인식 실행기와 FFmpeg가 필요합니다.')
            saved = None
            if signature:
                try:
                    candidate = json.loads(cache.read_text(encoding='utf-8'))
                    if (candidate.get('signature') == signature
                            and candidate.get('report', {}).get('status') == 'retranscribed'
                            and candidate['report'].get('revised_segments')
                            and candidate.get('digest') == hashlib.sha256(json.dumps(
                                candidate['report'], sort_keys=True, ensure_ascii=False).encode('utf-8')).hexdigest()):
                        saved = candidate['report']
                except (OSError, ValueError, AttributeError):
                    pass
            if saved:
                decoded = saved['revised_segments']
                report = saved
                revised = [r for r in revised if not (r.get('track_index', 0) == track
                           and r['start_sec'] >= start and r['end_sec'] <= end)] + decoded
                reports.append(report)
                (root/'review.json').write_text(json.dumps(reports, ensure_ascii=False, indent=2), encoding='utf-8')
                continue
            audio = work / 'context.wav'
            source_track = configuration.get('source_track_index')
            source_track = track if source_track is None else int(source_track)
            result = runner([ffmpeg, '-v', 'error', '-y', '-ss', str(start), '-t', str(end-start),
                             '-i', str(source), '-map', f'0:a:{source_track}', '-vn', '-ac', '1', '-ar', '16000', str(audio)],
                            capture_output=True, text=True, encoding='utf-8', errors='replace', check=False)
            if result.returncode:
                raise ValueError('재확인할 원본 음성을 읽지 못했습니다.')
            decoded = transcribe_tracks(configuration['executable'], [str(audio)], end-start,
                                        work / 'transcript', configuration.get('language'), runner)['segments']
            if not decoded or any(incomplete_words(row) for row in decoded):
                raise ValueError('재인식 결과도 문장과 단어 시각이 일치하지 않습니다.')
            for row in decoded:
                row['track_index'] = track
                row['start_sec'] += start
                row['end_sec'] += start
                for word in row['words']:
                    word['start_sec'] += start
                    word['end_sec'] += start
                row['recognition_warning'] = reason + '로 앞뒤 음성을 재인식했습니다. 변경 대사 검수 필요'
                row['recognition_context_sec'] = [start, end]
            report.update(status='retranscribed', revised_segments=deepcopy(decoded))
            if signature:
                temporary = cache.with_suffix('.tmp')
                digest = hashlib.sha256(json.dumps(report, sort_keys=True, ensure_ascii=False).encode('utf-8')).hexdigest()
                temporary.write_text(json.dumps({'signature': signature, 'report': report, 'digest': digest},
                                               ensure_ascii=False), encoding='utf-8')
                os.replace(temporary, cache)
            revised = [r for r in revised if not (r.get('track_index', 0) == track
                       and r['start_sec'] >= start and r['end_sec'] <= end)] + decoded
        except (ValueError, SttError, OSError) as error:
            report['reason'] = str(error)
            for row in originals:
                row['recognition_warning'] = reason + ' 재확인 실패: ' + str(error)
        reports.append(report)
        # Persist both versions even when recovery fails; original DB is untouched.
        (root/'review.json').write_text(json.dumps(reports, ensure_ascii=False, indent=2), encoding='utf-8')
    return sorted(revised, key=lambda r: (r['start_sec'], r.get('track_index', 0))), reports
