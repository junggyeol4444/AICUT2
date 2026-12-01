"""Human-reviewed speech alignment examples for subsequent local planning."""
import json
import base64
import math
import os
import re
import shutil
import subprocess
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from difflib import SequenceMatcher
from pathlib import Path
from .environment import stt_options
from .media import probe_media, source_file_identity
from .processes import ProcessSupervisor
from .stt import transcribe_tracks
from .learning import analyze_source_output
from .speech_correspondence import correspondence_spans
from .learning_media import learning_input, fetch_learning_media, cleanup_downloads, prepare_youtube
from .learning_provenance import confirmed_observation_context
from .environment import find_tool
from .editing_styles import save_style, validate_style, merge_learning_render_settings, export_style_library


def learning_track(analysis, role, default=0):
    track = (analysis or {}).get(role + '_track_index', default)
    if type(track) is not int or track < 0:
        raise ValueError('대사 트랙 번호는 0 이상의 정수여야 합니다.')
    return track


def has_pending_style_export(database):
    """Previously saved approvals can still be retried after a desktop restart."""
    with database.connect() as connection:
        rows=connection.execute("SELECT result_json FROM edit_learning_jobs WHERE status='APPROVED'").fetchall()
    for row in rows:
        try:
            if json.loads(row['result_json']).get('style_export_pending') is True:return True
        except (ValueError,TypeError,AttributeError):
            continue
    return False


def transcribe_learning_track(path, info, track, options, directory, runner):
    if not info.audio_tracks:
        return []
    if track >= info.audio_tracks:
        raise ValueError(f'선택한 대사 트랙 {track}이 영상에 없습니다. 학습 화면에서 트랙을 다시 선택하세요.')
    ffmpeg = find_tool('ffmpeg')
    if not ffmpeg:
        raise ValueError('학습 대사 트랙 추출에 필요한 FFmpeg가 없습니다.')
    directory.mkdir(parents=True, exist_ok=True)
    duration = float(info.duration_sec)
    chunk = options.get('stt_chunk_sec')
    chunk = duration if chunk is None else float(chunk)
    if not math.isfinite(duration) or duration <= 0 or not math.isfinite(chunk) or chunk <= 0:
        raise ValueError('학습 영상 길이와 음성 인식 구간 길이를 확인하세요.')
    audio = directory / 'selected-dialogue.flac'
    rows = []
    start = 0.0
    try:
        while start < duration:
            end = min(duration, start + chunk)
            if end <= start:
                raise ValueError('학습 음성 인식 구간을 나누지 못했습니다.')
            result = runner([ffmpeg, '-hide_banner', '-y', '-ss', str(start), '-i', str(path),
                             '-t', str(end-start), '-map', f'0:a:{track}',
                             '-vn', '-c:a', 'flac', str(audio)], capture_output=True, text=True,
                            encoding='utf-8', errors='replace', check=False)
            if result.returncode:
                raise ValueError('학습 대사 트랙 추출 실패: ' + (result.stderr or '')[-2000:])
            segments = transcribe_tracks(options['stt_executable'], [str(audio)], end-start,
                                         directory, options.get('language'), runner)['segments']
            for row in segments:
                # The recognizer reports times relative to the extracted chunk.
                # Restore both sentence and word times for source comparison.
                adjusted = {**row, 'track_index': track}
                for key in ('start_sec', 'end_sec'):
                    if key in row:
                        adjusted[key] = row[key] + start
                if 'words' in row:
                    adjusted['words'] = [{**word, 'start_sec':word['start_sec']+start,
                                          'end_sec':word['end_sec']+start} for word in row['words']]
                rows.append(adjusted)
            audio.unlink(missing_ok=True)
            start = end
        return rows
    finally:
        audio.unlink(missing_ok=True)


def _normalized_speech(text):
    return re.sub(r'[^\w]', '', text).lower()


def _timed_words(row):
    """Return word intervals and their positions in this exact transcript row."""
    text = row['text']
    characters = list(re.finditer(r'\w', text))
    result = []
    cursor = 0
    previous = row['start_sec']
    for word in row.get('words') or []:
        if not isinstance(word, dict) or not isinstance(word.get('word'), str):
            return []
        token = _normalized_speech(word['word'])
        if not token:
            continue
        start, end = word.get('start_sec'), word.get('end_sec')
        length = len(re.sub(r'[^\w]', '', word['word']))
        if (not all(type(v) in (int,float) and math.isfinite(v) for v in (start,end))
                or not previous <= start < end <= row['end_sec'] or cursor+length > len(characters)):
            return []
        first = characters[cursor].start() if cursor else 0
        cursor += length
        last = characters[cursor].start() if cursor < len(characters) else len(text)
        if _normalized_speech(text[first:last]) != token:
            return []
        result.append({'token':token,'start':start,'end':end,'row':row,'first':first,'last':last})
        previous = end
    return result if cursor == len(characters) else []


def _word_index(source):
    index = {}
    run = []
    previous = None
    for row in sorted(source,key=lambda r:(r['start_sec'],r['end_sec'])):
        words = _timed_words(row)
        # Adjacent transcript rows can split a phrase. A gap between rows or
        # changed speaker/track ends the search run. Word pauses stay explicit.
        if (not words or previous is None or not run or previous['end_sec'] != row['start_sec']
                or previous.get('track_index') != row.get('track_index')
                or previous.get('speaker_tag') != row.get('speaker_tag')):
            run = []
        for word in words:
            index.setdefault(word['token'], []).append((run,len(run)))
            run.append(word)
        previous = row
    return index


def _word_alternatives(index, target):
    words = _timed_words(target)
    if not words:
        return [], set()
    tokens = [w['token'] for w in words]
    results, covered = [], set()
    # Search from the least frequent word of this actual phrase. A common
    # opening like "네" need not rescan every occurrence in a long recording.
    pivot = min(range(len(tokens)), key=lambda i:len(index.get(tokens[i], ())))
    for run, position in index.get(tokens[pivot], []):
        start = position - pivot
        if start < 0 or start+len(tokens) > len(run):
            continue
        if any(run[start+i]['token'] != token for i,token in enumerate(tokens)):
            continue
        span = run[start:start+len(words)]
        covered.update(id(w['row']) for w in span)
        pieces = []
        previous_row = None
        for w in span:
            row = w['row']
            if previous_row is not None and row is not previous_row:
                pieces.append(' ')
            pieces.append(row['text'][w['first']:w['last']])
            previous_row = row
        results.append({'source_start_sec':span[0]['start'],'source_end_sec':span[-1]['end'],
                        'output_start_sec':words[0]['start'],'output_end_sec':words[-1]['end'],
                        'source_text':''.join(pieces).strip(),'output_text':target['text'],
                        'similarity':1.0,'match_basis':'exact_word_sequence',
                        'word_alignment':[{'source_start_sec':s['start'],'source_end_sec':s['end'],
                                           'output_start_sec':o['start'],'output_end_sec':o['end']}
                                          for s,o in zip(span,words)]})
    return results, covered


def propose_alignment(source, output):
    normalized = _normalized_speech
    references = [(s, normalized(s['text'])) for s in source if normalized(s['text'])]
    word_index = _word_index(source) if any(row.get('words') for row in output) else {}
    exact_matches = {}
    for segment, text in references:
        exact_matches.setdefault(text, []).append(segment)
    # Repeated output captions and repeated source phrases are common in long
    # recordings. Reuse the same comparison without dropping any time matches.
    compared = {}
    rows = []
    for target_index, target in enumerate(output):
        text = normalized(target['text'])
        if not text or not references:
            continue
        timed, covered = _word_alternatives(word_index, target) if word_index else ([],set())
        if timed:
            # Older projects may contain a second, equally exact sentence without
            # word timings. Keep it available for review alongside timed matches.
            timed.extend({'source_start_sec':m['start_sec'],'source_end_sec':m['end_sec'],
                          'output_start_sec':target['start_sec'],'output_end_sec':target['end_sec'],
                          'source_text':m['text'],'output_text':target['text'],'similarity':1.0}
                         for m in exact_matches.get(text,[]) if id(m) not in covered)
            alternatives = {(m['source_start_sec'],m['source_end_sec'],m['source_text']):m
                            for m in reversed(timed)}
            rows.extend({**m,'alternative_group':target_index,'alternative_count':len(alternatives)}
                        for m in sorted(alternatives.values(),key=lambda m:(m['source_start_sec'],m['source_end_sec'])))
            continue
        if text not in compared:
            exact = exact_matches.get(text)
            if exact:
                score, matches = 1.0, exact
            else:
                score, matching_texts = 0.0, set()
                for candidate in exact_matches:
                    matcher = SequenceMatcher(None, text, candidate, autojunk=False)
                    # Both ratios are upper bounds on ratio(); equal bounds must
                    # still be checked to retain every equally good alternative.
                    if matcher.real_quick_ratio() < score or matcher.quick_ratio() < score:
                        continue
                    value = matcher.ratio()
                    if value > score:
                        score, matching_texts = value, {candidate}
                    elif value == score:
                        matching_texts.add(candidate)
                matches = [segment for segment, candidate in references if candidate in matching_texts]
            compared[text] = (score, matches)
        score, matches = compared[text]
        if score == 0:
            continue
        alternatives = list({(s['start_sec'], s['end_sec'], s['text']): s
                             for s in matches}.values())
        for match in alternatives:
            rows.append({'source_start_sec': match['start_sec'], 'source_end_sec': match['end_sec'],
                         'output_start_sec': target['start_sec'], 'output_end_sec': target['end_sec'],
                         'source_text': match['text'], 'output_text': target['text'], 'similarity': score,
                         'alternative_group': target_index, 'alternative_count': len(alternatives)})
    return rows


def _confirmed_dialogue_cuts(matches):
    cuts = []
    for match in matches:
        if 'word_alignment' not in match and match.get('match_basis') != 'exact_word_sequence':
            cuts.append({**match, 'pacing_mode':'KEEP', 'scene_role':'사용자가 확인한 대응 구간'})
            continue
        spans = correspondence_spans(match)
        if not spans:
            raise ValueError('선택한 대사의 단어별 원본·완성본 시각을 확인할 수 없습니다.')
        previous = None
        for span in spans:
            if previous and previous.touches(span):
                cuts[-1]['source_end_sec'] = span.source_end
            else:
                cuts.append({'source_start_sec':span.source_start,'source_end_sec':span.source_end,
                             'pacing_mode':'KEEP','scene_role':'확인한 대사의 발화 구간'})
            previous = span
    return cuts


def legacy_transcript_matches_checkpoint(database, project, source, rows):
    """Reuse old transcripts only when current source signature and all rows match STT checkpoints.

    No media or transcript is changed. Any missing/changed option, incomplete
    chunk or differing manually edited row makes the old provenance unverified.
    """
    from .pipeline import PipelineManager
    try:
        options=database.run_options(project['project_id'])
        if not options.get('preprocess') or options.get('audio_paths') or not options.get('stt_executable'):
            return False
        initial=source_file_identity(source)
        if not initial.get('exists'):return False
        signature=PipelineManager.analysis_input_hash(source,options)
        chunks=PipelineManager._analysis_chunks(float(project['duration_sec']),options.get('stt_chunk_sec'))
        if not chunks:return False
        steps={item['step']:item for item in database.pipeline_steps(project['project_id'])}
        track=options.get('stt_track_index')
        if track is not None and (type(track) is not int or track<0):return False
        expected=[]
        for index in range(len(chunks)):
            key='STT' if len(chunks)==1 else f'STT_{index:06d}'
            step=steps.get(key,{})
            if step.get('status')!='COMPLETE' or not PipelineManager._checkpoint_usable(key,step,signature):
                return False
            for row in step['output']['segments']:
                if not isinstance(row,dict):return False
                expected.append({**row,'track_index':track} if track is not None else row)
        fields=('track_index','start_sec','end_sec','speaker_tag','text','confidence','words')
        if not expected or len(rows)!=len(expected):return False
        expected.sort(key=lambda row:(row['start_sec'],row['track_index']))
        if [{field:row[field] for field in fields} for row in expected] != [
                {field:row[field] for field in fields} for row in rows]:
            return False
        return source_file_identity(source)==initial
    except (KeyError,TypeError,ValueError,OSError,OverflowError):
        return False


class EditLearningManager:
    def __init__(self, database, settings):
        self.database, self.settings = database, settings
        self.executor = ThreadPoolExecutor(max_workers=1)
        self.processes = ProcessSupervisor()
        self.cancelled = {}
        # Other instances may still own these jobs, and their child downloaders
        # can survive their parent. Do not mark them interrupted or remove media
        # when their ownership and process state cannot be established.

    def active(self):
        """Whether a comparison started by this instance is still queued or running."""
        if not self.cancelled:
            return False
        with self.database.connect() as c:
            rows = c.execute("SELECT job_id FROM edit_learning_jobs WHERE status IN ('QUEUED','RUNNING')").fetchall()
        return any(row['job_id'] in self.cancelled for row in rows)

    def list(self):
        with self.database.connect() as c:
            rows = [dict(r) for r in c.execute('SELECT * FROM edit_learning_jobs ORDER BY rowid DESC')]
        for row in rows:
            row['result'] = json.loads(row.pop('result_json'))
            if row['status'] in ('QUEUED','RUNNING'):
                row['execution_owner'] = 'this_instance' if row['job_id'] in self.cancelled else 'unknown'
        return rows

    def visual_candidate_preview(self, job_id, index, role, sample_index=None):
        """Preview only a saved candidate of this comparison; never accept a path or time."""
        if type(index) is not int or index < 0 or role not in ('source', 'output'):
            raise ValueError('확인할 화면 후보를 선택하세요.')
        with self.database.connect() as connection:
            row = connection.execute('SELECT * FROM edit_learning_jobs WHERE job_id=?', (job_id,)).fetchone()
        if not row or row['status'] != 'REVIEW_PENDING':
            raise ValueError('검토 중인 비교 작업을 찾을 수 없습니다.')
        result = json.loads(row['result_json'])
        observations = result.get('style_analysis', {}).get('observations', [])
        if not isinstance(observations, list) or index >= len(observations):
            raise ValueError('화면 후보를 찾을 수 없습니다.')
        candidate = observations[index]
        if not isinstance(candidate, dict):
            raise ValueError('화면 비교 후보가 아닙니다.')
        parameters = candidate.get('parameters') or {}
        if not isinstance(parameters, dict):
            raise ValueError('화면 후보의 시각을 확인할 수 없습니다.')
        paired = candidate.get('kind') == 'transition' and candidate.get('basis') == 'paired_fade_samples'
        if paired:
            frames = parameters.get('frame_samples')
            if (not isinstance(frames, list) or type(sample_index) is not int or
                    not 0 <= sample_index < len(frames) or not isinstance(frames[sample_index], dict)):
                raise ValueError('확인할 페이드 표본을 선택하세요.')
            time = frames[sample_index].get(role + '_time_sec')
        elif candidate.get('kind') == 'visual_alignment_candidate' and sample_index is None:
            time = parameters.get(role + '_time_sec')
        else:
            raise ValueError('화면 비교 후보가 아닙니다.')
        duration = result.get(role + '_duration_sec')
        if (type(time) not in (int, float) or not math.isfinite(time) or time < 0 or
                type(duration) not in (int, float) or not math.isfinite(duration) or time >= duration):
            raise ValueError('후보 시각이 영상 범위를 벗어났습니다.')
        value = row[role + '_path']
        if value.startswith('https://'):
            url = learning_input(value)
            return {'kind': 'youtube', 'url': f'{url}&t={int(time)}'}
        identity = source_file_identity(value)
        if not identity.get('exists'):
            raise ValueError('비교에 사용한 영상 파일을 찾을 수 없습니다.')
        saved = result.get('input_identities', {}).get(role)
        if saved and saved != identity:
            raise ValueError('분석 후 영상 파일이 변경됐습니다. 영상을 다시 비교하세요.')
        directory = self.settings.load().get('ffmpeg_directory', '')
        if directory:
            executable = Path(directory) / ('ffmpeg.exe' if os.name == 'nt' else 'ffmpeg')
            ffmpeg = str(executable) if executable.is_file() else None
        else:
            ffmpeg = shutil.which('ffmpeg')
        if not ffmpeg:
            raise ValueError('화면을 확인하려면 FFmpeg가 필요합니다.')
        seek = ['-ss', str(time)]
        filters = 'scale=960:-2'
        if paired:
            # Show this measured PTS, including at fractional/VFR boundaries.
            # End the filter immediately after the requested timestamp if absent.
            tick = round(time * 1_000_000)
            seek = ['-copyts', '-start_at_zero', '-ss', f'{max(tick-1, 0)/1_000_000:.6f}']
            filters = f'settb=1/1000000,trim=start_pts={tick}:end_pts={tick+1},' + filters
        try:
            frame = subprocess.run([ffmpeg, '-v', 'error', '-nostdin', *seek,
                                    '-protocol_whitelist', 'file,pipe', '-i', value,
                                    '-map', '0:v:0', '-frames:v', '1', '-vf', filters,
                                    '-f', 'image2pipe', '-vcodec', 'mjpeg', '-'],
                                   stdin=subprocess.DEVNULL, capture_output=True, timeout=30, check=False,
                                   creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        except (OSError, subprocess.TimeoutExpired) as error:
            raise ValueError('화면을 불러오지 못했습니다. 파일과 FFmpeg를 확인하세요.') from error
        if frame.returncode or not frame.stdout.startswith(b'\xff\xd8'):
            raise ValueError('후보 시각의 화면을 불러오지 못했습니다.')
        if source_file_identity(value) != identity:
            raise ValueError('화면을 불러오는 중 파일이 변경됐습니다. 다시 비교하세요.')
        return {'kind': 'local', 'data_url': 'data:image/jpeg;base64,' + base64.b64encode(frame.stdout).decode('ascii'),
                'identity_verified': bool(saved)}

    def start(self, source, output, analysis=None):
        source, output = learning_input(source), learning_input(output)
        if source == output:
            raise ValueError('서로 다른 원본 영상과 완성 영상을 선택하세요.')
        settings = self.settings.load()
        options = stt_options(settings, self.settings.path.parent / 'models')
        workspace = (analysis or {}).get('workspace_directory', '')
        if not isinstance(workspace, str) or '\0' in workspace:
            raise ValueError('학습 작업 폴더 경로가 올바르지 않습니다.')
        if workspace:
            directory = Path(workspace).expanduser()
            if not directory.is_absolute() or not directory.is_dir():
                raise ValueError('존재하는 학습 작업 폴더를 선택하세요.')
            options['learning_workspace_directory'] = str(directory.resolve())
        options['source_track_index'] = learning_track(analysis, 'source', settings.get('stt_track_index', 0))
        options['output_track_index'] = learning_track(analysis, 'output')
        if not options.get('stt_executable'):
            # Silent videos can still teach visual editing. We cannot know
            # their audio tracks until local or YouTube media is probed, so
            # defer the STT requirement until that information is available.
            if not analysis:
                raise ValueError('실행 환경에서 음성 인식 모델을 설정하세요.')
            python = settings.get('python_executable') or shutil.which('python') or shutil.which('python3')
            if not python:
                raise ValueError('화면 편집법 분석에 사용할 Python을 실행 환경에서 설정하세요.')
            options['learning_python'] = python
        if analysis:
            import math
            for key in ('interval_sec','audio_interval_sec'):
                if not math.isfinite(float(analysis[key])) or float(analysis[key])<=0:
                    raise ValueError('화면·소리 분석 간격은 양수여야 합니다.')
            if not str(analysis.get('vision_model','')).strip(): raise ValueError('화면 분석 모델을 선택하세요.')
            if type(analysis.get('allow_audio_model_download', False)) is not bool:
                raise ValueError('소리 분석 모델 다운로드 선택값이 올바르지 않습니다.')
            if type(analysis.get('skip_audio_analysis', False)) is not bool:
                raise ValueError('음악·효과음 분석 생략 선택값이 올바르지 않습니다.')
            visual_search=analysis.get('search_visual_alignment',False)
            if type(visual_search) is not bool:
                raise ValueError('원본 화면 후보 검색 선택값이 올바르지 않습니다.')
            if visual_search:
                interval=analysis.get('source_visual_interval_sec')
                count=analysis.get('visual_candidates_per_frame')
                if (type(interval) not in (int,float) or not math.isfinite(interval) or interval<=0
                        or type(count) is not int or count<1):
                    raise ValueError('원본 화면 검색 간격과 표시할 후보 수를 입력하세요.')
            options['style_analysis']={**{key:value for key,value in analysis.items() if key != 'workspace_directory'},
                'audio_track_index': learning_track(analysis, 'audio'),
                'source_audio_track_index': learning_track(analysis, 'source_audio'),
                # A queued comparison must use the content model selected when
                # the user started it, even if settings change while it waits.
                'analysis_model': settings.get('ollama_model') or analysis['vision_model'],
                'audio_device': settings.get('device', 'cpu'),
                'model_download_directory': settings.get('model_download_directory', '')}
        job_id = str(uuid.uuid4())
        job_root = (Path(options['learning_workspace_directory']) / 'AICUT-편집법-작업' / job_id
                    if options.get('learning_workspace_directory') else
                    self.settings.path.parent / 'learning' / job_id)
        with self.database.connect() as c:
            c.execute('INSERT INTO edit_learning_jobs VALUES(?,?,?,?,?,?)',
                      (job_id,str(source),str(output),'QUEUED',
                       json.dumps({'workspace_job_directory':str(job_root)},ensure_ascii=False),''))
        event = threading.Event()
        self.cancelled[job_id] = event
        self.executor.submit(self._run, job_id, str(source), str(output), options, event)
        return {'job_id': job_id}

    def _save(self, job_id, status, result=None, error=''):
        with self.database.connect() as c:
            previous=c.execute('SELECT result_json FROM edit_learning_jobs WHERE job_id=?',(job_id,)).fetchone()
            try:old=json.loads(previous['result_json']) if previous else {}
            except (ValueError,TypeError):old={}
            result=dict(result or {})
            if isinstance(old,dict) and old.get('workspace_job_directory'):
                result.setdefault('workspace_job_directory',old['workspace_job_directory'])
            c.execute('UPDATE edit_learning_jobs SET status=?,result_json=?,error=? WHERE job_id=?',
                      (status, json.dumps(result, ensure_ascii=False), error, job_id))

    def _record_cleanup_failure(self, job_id, root, error):
        """Preserve analysis status while exposing temporary-media cleanup failure."""
        message=f'임시 영상 정리에 실패했습니다. 직접 확인할 폴더: {root / "downloads"} · {error}'
        with self.database.connect() as connection:
            row=connection.execute('SELECT result_json,error FROM edit_learning_jobs WHERE job_id=?',
                                   (job_id,)).fetchone()
            if row is None:return
            try:result=json.loads(row['result_json'])
            except (ValueError,TypeError):result={}
            if not isinstance(result,dict):result={}
            result['cleanup_warning']=message
            prior=row['error'] or ''
            connection.execute('UPDATE edit_learning_jobs SET result_json=?,error=? WHERE job_id=?',
                (json.dumps(result,ensure_ascii=False),f'{prior} · {message}' if prior else message,job_id))

    def _run(self, job_id, source, output, options, event):
        local_inputs = {'source': not source.startswith('https://'), 'output': not output.startswith('https://')}
        workspace = options.get('learning_workspace_directory')
        root = (Path(workspace) / 'AICUT-편집법-작업' / job_id if workspace else
                self.settings.path.parent / 'learning' / job_id)
        owns_root = not workspace
        try:
            if workspace:
                # Never adopt a pre-existing folder as our disposable workspace.
                if root.parent.resolve().parent != Path(workspace).resolve():
                    raise ValueError('학습 작업 폴더가 선택한 폴더 밖을 가리킵니다.')
                root.mkdir(parents=True, exist_ok=False)
                owns_root = True
            self._save(job_id, 'RUNNING')
            runner = self.processes.runner(job_id, event)
            settings = self.settings.load()
            learning_python = options.get('learning_python') or (options.get('stt_executable') or [None])[0]
            downloader = None
            if any(v.startswith('https://') for v in (source, output)):
                self._save(job_id, 'RUNNING', {'stage': '유튜브 가져오기 도구 준비 중 (최초 실행 시 설치)'})
                # Use the same Python resolved when this learning job was accepted.
                # The setting can be blank when Python was discovered as python3,
                # or changed while this job was waiting in the queue.
                youtube_settings = {**settings, 'python_executable': learning_python}
                downloader = prepare_youtube(youtube_settings, self.settings.path.parent / 'tools' / 'youtube',
                                             runner, cancel_event=event)
            for role, value in [('source', source), ('output', output)]:
                if value.startswith('https://'):
                    self._save(job_id, 'RUNNING', {'stage': ('원본' if role == 'source' else '완성본') + ' 유튜브 영상 가져오는 중'})
                    local = fetch_learning_media(value, root / 'downloads' / role, youtube_settings, runner, downloader)
                    if role == 'source':
                        source = local
                    else:
                        output = local
            if event.is_set():
                self._save(job_id, 'CANCELLED')
                return
            # Local files can be replaced while the long comparison is running.
            # Do not offer a mixed-version transcript and style observation as a
            # reviewed learning example. Downloaded inputs use the same check.
            input_identities = {role: source_file_identity(path) for role, path in
                                (('원본', source), ('완성본', output))}
            self._save(job_id, 'RUNNING', {'stage': '두 영상의 대사 비교 중'})
            source_info, output_info = probe_media(source), probe_media(output)
            if not options.get('stt_executable') and (source_info.audio_tracks or output_info.audio_tracks):
                raise ValueError('오디오 트랙이 있는 영상은 실행 환경에서 음성 인식 모델을 설정한 뒤 다시 비교하세요.')
            source_track = options.get('source_track_index', 0)
            output_track = options.get('output_track_index', 0)
            style_options = options.get('style_analysis') or {}
            style_track = style_options.get('audio_track_index', 0)
            source_style_track = style_options.get('source_audio_track_index', 0)
            analyze_style_audio = bool(style_options) and not style_options.get('skip_audio_analysis', False)
            if analyze_style_audio and source_info.audio_tracks and source_style_track >= source_info.audio_tracks:
                raise ValueError('선택한 음악·효과음 비교 트랙이 원본에 없습니다. 학습 화면에서 트랙을 다시 선택하세요.')
            if analyze_style_audio and output_info.audio_tracks and style_track >= output_info.audio_tracks:
                raise ValueError('선택한 음악·효과음 분석 트랙이 완성본에 없습니다. 학습 화면에서 트랙을 다시 선택하세요.')
            for info, track in ((source_info, source_track), (output_info, output_track)):
                if info.audio_tracks and track >= info.audio_tracks:
                    raise ValueError(f'선택한 대사 트랙 {track}이 영상에 없습니다. 학습 화면에서 트랙을 다시 선택하세요.')
            source_rows = None
            for project in self.database.list_projects():
                if Path(project['file_path']).resolve() == Path(source) and project['duration_sec'] == source_info.duration_sec:
                    stored_identity = self.database.transcript_source_identity(project['project_id'])
                    current_identity = source_file_identity(source)
                    if not current_identity.get('exists') or (stored_identity and current_identity != stored_identity):
                        continue
                    rows = self.database.analysis_input(project['project_id'])['transcript']
                    if not stored_identity and not legacy_transcript_matches_checkpoint(
                            self.database,project,source,rows):
                        # Legacy/imported transcripts without matching complete STT
                        # checkpoints have no verified link to the current file.
                        continue
                    rows = [r for r in rows if r['track_index'] == source_track]
                    if rows and source_file_identity(source) == current_identity:
                        source_rows = rows
                        break
            if source_rows is None and source_info.audio_tracks:
                source_rows = transcribe_learning_track(source, source_info, source_track, options, root / 'source', runner)
            source_rows=source_rows or []
            output_rows = transcribe_learning_track(output, output_info, output_track, options, root / 'output', runner)
            if event.is_set():
                self._save(job_id, 'CANCELLED')
                return
            matches=propose_alignment(source_rows,output_rows)
            style_analysis={}
            if options.get('style_analysis'):
                self._save(job_id,'RUNNING',{'stage':'완성본 화면·자막·음악·효과음 분석 중. 영상 길이와 분석 간격에 따라 시간이 걸립니다.'})
                request={**options['style_analysis'],'source':source,'output':output,
                         'analysis_model':options['style_analysis'].get('analysis_model') or options['style_analysis']['vision_model'],
                         'output_transcript':output_rows,
                         'source_has_audio':bool(source_info.audio_tracks),'source_audio_track_index':source_style_track,
                         'matches':matches,
                         'duration_sec':output_info.duration_sec,'source_duration_sec':source_info.duration_sec,
                         'output_frame_rate':getattr(output_info, 'frame_rate', None),
                         'has_audio':bool(output_info.audio_tracks),'ffmpeg':find_tool('ffmpeg')}
                root.mkdir(parents=True,exist_ok=True)
                request_path=root/'style-request.json'
                result_path=root/'style-result.json'
                request_path.write_text(json.dumps(request,ensure_ascii=False),encoding='utf-8')
                # The configured Python can be blank when stt_options resolves a
                # Python from PATH. Use the already resolved transcription runtime
                # rather than launching an empty executable for style analysis.
                result=runner([learning_python,'-X','utf8',str(Path(__file__).with_name('style_worker.py')),
                               '--request',str(request_path),'--output',str(result_path)],capture_output=True,text=True,
                              encoding='utf-8',errors='replace')
                if result.returncode: raise ValueError('완성본 편집 분석 실패: '+(result.stderr or '')[-3000:])
                style_analysis=json.loads(result_path.read_text(encoding='utf-8'))
            if event.is_set():
                self._save(job_id, 'CANCELLED')
                return
            for role, path in (('원본', source), ('완성본', output)):
                if source_file_identity(path) != input_identities[role]:
                    raise ValueError(f'분석 중 {role} 영상이 변경됐습니다. 파일을 확인하고 비교를 다시 시작하세요.')
            output_width,output_height=getattr(output_info,'width',None),getattr(output_info,'height',None)
            output_resolution=({'width':output_width,'height':output_height}
                if type(output_width) is int and output_width>0 and type(output_height) is int and output_height>0 else None)
            self._save(job_id, 'REVIEW_PENDING', {'source_duration_sec': source_info.duration_sec,
                        'source_track_index': source_track, 'output_track_index': output_track,
                        'output_duration_sec': output_info.duration_sec,'output_resolution':output_resolution, 'matches': matches,
                        'input_identities': {role:input_identities[label] for role,label in
                                             (('source','원본'),('output','완성본')) if local_inputs[role]},
                        'style_analysis':style_analysis,
                        'basis': '대응 구간과 완성본 편집 관찰을 확인하고 편집법으로 저장하세요. 추정값은 수정 후 확정하세요.'})
        except Exception as error:
            self._save(job_id, 'CANCELLED' if event.is_set() else 'FAILED', error=str(error))
        finally:
            try:
                if owns_root:
                    try:cleanup_downloads(root)
                    except (OSError,ValueError) as error:self._record_cleanup_failure(job_id,root,error)
            finally:
                self.cancelled.pop(job_id, None)

    def approve(self, job_id, indices, feedback, style=None, observation_indices=None):
        job = next((j for j in self.list() if j['job_id'] == job_id), None)
        if job and job['status'] == 'APPROVED' and job['result'].get('style_export_pending'):
            return self._finish_approval_export(job_id, job['result']['pair_id'])
        if not job or job['status'] != 'REVIEW_PENDING':
            raise ValueError('검토할 비교 결과가 없습니다.')
        matches = job['result']['matches']
        style_analysis = job['result'].get('style_analysis') or {}
        observations = style_analysis.get('observations', [])
        observation_indices = [] if observation_indices is None else observation_indices
        if (not isinstance(observation_indices, list)
                or any(type(i) is not int or not 0 <= i < len(observations) for i in observation_indices)
                or len(observation_indices) != len(set(observation_indices))):
            raise ValueError('확인한 편집 관찰 항목을 다시 선택하세요.')
        if not isinstance(indices,list) or (not indices and not style) or len(indices) != len(set(indices)) or any(type(i) is not int or not 0 <= i < len(matches) for i in indices):
            raise ValueError('원본과 일치하는 구간을 선택하세요.')
        if not isinstance(feedback, str) or not feedback.strip():
            raise ValueError('다음 편집에 참고할 편집 의도를 입력하세요.')
        selected = [matches[i] for i in sorted(indices)]
        groups = [m['alternative_group'] for m in selected if 'alternative_group' in m]
        if len(groups) != len(set(groups)):
            raise ValueError('같은 완성본 대사의 원본 후보는 실제로 맞는 구간 하나만 선택하세요.')
        cuts = _confirmed_dialogue_cuts(selected)
        analysis = analyze_source_output(job['result']['source_duration_sec'], cuts)
        # Reviewed speech matches are partial evidence, not a complete edit decision list.
        analysis['unverified_source_segments'] = analysis.pop('removed_segments')
        analysis['removed_segments'] = []
        analysis['confirmed_source_coverage_ratio'] = analysis.pop('selection_ratio')
        analysis.pop('output_duration_sec')
        analysis['confirmed_source_duration_sec'] = sum(
            span['end_sec'] - span['start_sec'] for span in analysis['selected_segments'])
        if 'output_duration_sec' in job['result']:
            analysis['output_duration_sec'] = job['result']['output_duration_sec']
        reviewed_observations = []
        for index in sorted(observation_indices):
            checked = confirmed_observation_context({**observations[index], 'reviewed':True}, selected)
            if (checked.get('basis') == 'paired_fade_samples' and
                    checked['source_comparison']['status'] != 'reviewed_match_estimated_time'):
                raise ValueError('페이드를 저장하려면 두 영상에서 일치하는 대사 구간도 선택하세요. 측정 시각이 일치하지 않으면 해당 페이드 선택을 해제하세요.')
            reviewed_observations.append(checked)
        analysis.update(human_reviewed=True, editing_instruction=feedback.strip(),
                        alignment_basis='speech_similarity_reviewed', alignment_scope='partial_matches',
                        reviewed_matches=selected,
                        style_observations=reviewed_observations,
                        observation_limitations=style_analysis.get('limitations', []))
        with self.database.connect() as connection:
            connection.execute('BEGIN IMMEDIATE')
            current=connection.execute('SELECT status,result_json FROM edit_learning_jobs WHERE job_id=?',(job_id,)).fetchone()
            if not current or current['status'] != 'REVIEW_PENDING':
                raise ValueError('검토할 비교 결과가 없습니다.')
            if style:
                if not isinstance(style, dict) or not isinstance(style.get('rules', {}), dict):
                    raise ValueError('편집법과 편집 규칙은 객체여야 합니다.')
                if style.get('style_id'):
                    row=connection.execute('SELECT profile_json FROM editing_styles WHERE style_id=?',
                                           (style['style_id'],)).fetchone()
                    if row is None:raise ValueError('학습을 추가할 편집법을 찾을 수 없습니다.')
                    previous=json.loads(row['profile_json'])
                    if not isinstance(style.get('render_settings', {}), dict):
                        raise ValueError('편집 적용 설정이 올바르지 않습니다.')
                    rules=dict(previous.get('rules',{}))
                    for kind,text in (style.get('rules') or {}).items():
                        if not isinstance(text,str):raise ValueError('편집 규칙은 항목별 설명으로 입력하세요.')
                        rules[kind]='\n'.join(dict.fromkeys(
                            line for line in (rules.get(kind,'')+'\n'+text).splitlines() if line.strip()))
                    style={**previous,**style,'rules':rules,
                        'subtitle_style':style.get('subtitle_style') or previous.get('subtitle_style'),
                        'render_settings':merge_learning_render_settings(previous.get('render_settings') or {},style.get('render_settings') or {})}
                style=validate_style(style)
                style['evidence']={'learning_job_id':job_id,'source':job['source_path'],'output':job['output_path'],
                                   'analysis':job['result'].get('style_analysis',{})}
            pair=self.database.save_source_output_pair(job['source_path'],job['output_path'],analysis,connection=connection)
            if style:style=save_style(self.database,{**style,'pair_id':pair['pair_id']},connection=connection)
            result={**job['result'],'pair_id':pair['pair_id'],'style':style,
                    'style_export_pending':bool(style)}
            connection.execute('UPDATE edit_learning_jobs SET status=?,result_json=?,error=? WHERE job_id=?',
                               ('APPROVED',json.dumps(result,ensure_ascii=False),'',job_id))
        if style:return self._finish_approval_export(job_id,pair['pair_id'])
        return pair

    def _finish_approval_export(self,job_id,pair_id):
        # SQLite is authoritative. If the separate editor snapshot cannot be written,
        # keep the approval and retry this export without saving another pair.
        try:export_style_library(self.database)
        except Exception as error:
            raise RuntimeError('편집법은 저장됐지만 편집기 공유 파일을 갱신하지 못했습니다. 다시 저장을 눌러 재시도하세요.') from error
        with self.database.connect() as connection:
            connection.execute('BEGIN IMMEDIATE')
            row=connection.execute('SELECT status,result_json FROM edit_learning_jobs WHERE job_id=?',(job_id,)).fetchone()
            if not row or row['status']!='APPROVED':raise ValueError('저장된 학습 결과를 찾을 수 없습니다.')
            result=json.loads(row['result_json'])
            if result.get('pair_id')!=pair_id:raise ValueError('저장된 학습 예시가 일치하지 않습니다.')
            result['style_export_pending']=False
            connection.execute('UPDATE edit_learning_jobs SET result_json=? WHERE job_id=?',
                               (json.dumps(result,ensure_ascii=False),job_id))
            saved=connection.execute('SELECT * FROM source_output_pairs WHERE pair_id=?',(pair_id,)).fetchone()
            if not saved:raise ValueError('저장된 학습 예시를 찾을 수 없습니다.')
            pair=dict(saved);pair['selection_analysis']=json.loads(pair.pop('selection_analysis_json'))
        return pair

    def cancel(self, job_id):
        event = self.cancelled.get(job_id)
        if event:
            event.set()
            self.processes.cancel(job_id)
        return {'cancelled': bool(event)}

    def shutdown(self):
        for job_id in list(self.cancelled):
            self.cancel(job_id)
        self.executor.shutdown(wait=True)
