"""Learn an editing style from one finished video (a YouTube link or a local file).

The video is measured by ``reference_style_worker.py`` (cuts, burned-in captions, sound
effects, pauses between words). The user reviews the numbers and saves the parts they
want into an editing style: a new one (name + category) or one they already have, so
each person's way of editing is kept per category. Downloaded media is deleted after
the measurement.
"""
from __future__ import annotations

import json
import math
import shutil
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

from .environment import find_tool, stt_options
from .learning_media import cleanup_downloads, fetch_learning_media, learning_input, prepare_youtube
from .media import probe_media, source_file_identity
from .processes import ProcessSupervisor

PARTS = ('cuts', 'captions', 'speech', 'sound_effects')
PART_LABELS = {'cuts': '컷 편집', 'captions': '자막', 'speech': '말 사이 공백', 'sound_effects': '효과음'}
WORKER = Path(__file__).with_name('reference_style_worker.py')


def _now():
    return datetime.now(timezone.utc).isoformat()


def confirmed_fonts(result, fonts, parts):
    """The caption fonts the user confirmed, each one of the measured candidates of its group."""
    if fonts in (None, {}):
        return {}
    if not isinstance(fonts, dict) or 'captions' not in parts:
        raise ValueError('자막 글꼴은 자막 항목을 넣을 때만 고를 수 있습니다.')
    chosen = {}
    for group, name in fonts.items():
        if name in (None, ''):
            continue
        offered = (((result.get('captions') or {}).get(group) or {}).get('font_candidates') or {}).get('candidates') or []
        match = next((item for item in offered if item.get('font_name') == name), None)
        if group not in ('speech_captions', 'other_captions') or match is None:
            raise ValueError('측정에서 나온 글꼴 후보 중에서 고르세요.')
        chosen[group] = {'font_name': name, 'similarity': match.get('similarity')}
    return chosen


def learned_parts(result, parts):
    """The summaries an editing style keeps from one measured video (no per-event lists)."""
    kept = {}
    for part in parts:
        value = result.get(part)
        if not value:
            continue
        if part == 'cuts':
            kept[part] = {key: value.get(key) for key in ('shots', 'cuts_per_minute', 'shot_length_sec', 'kinds',
                                                           'per_minute', 'punch_in_zoom')}
            gradual = value.get('gradual') or []
            kept[part]['gradual_sec'] = {kind: round(sum(item['duration_sec'] for item in gradual if item['kind'] == kind)
                                                     / max(1, sum(1 for item in gradual if item['kind'] == kind)), 3)
                                         for kind in {item['kind'] for item in gradual}}
            kept[part]['flashes'] = len(value.get('flashes') or [])
        elif part == 'captions':
            kept[part] = {key: value.get(key) for key in ('speech_captions', 'other_captions', 'speech_covered_share',
                                                           'transcript_available')}
            kept[part]['fixed_text'] = [item.get('text') for item in value.get('fixed_text') or []][:5]
        elif part == 'sound_effects':
            kept[part] = {key: value.get(key) for key in value if key != 'events'}
        else:
            kept[part] = value
    return kept


class ReferenceStyleManager:
    def __init__(self, database, settings):
        self.database, self.settings = database, settings
        self.executor = ThreadPoolExecutor(max_workers=1)
        self.processes = ProcessSupervisor()
        self.cancelled = {}

    def active(self):
        return any(not event.is_set() for event in self.cancelled.values())

    def _row(self, job_id, connection=None):
        def read(c):
            return c.execute('SELECT * FROM reference_style_jobs WHERE job_id=?', (job_id,)).fetchone()
        if connection is not None:
            row = read(connection)
        else:
            with self.database.connect() as c:
                row = read(c)
        if row is None:
            raise ValueError('배울 영상 작업을 찾을 수 없습니다.')
        return row

    def list(self):
        with self.database.connect() as c:
            rows = [dict(row) for row in c.execute('SELECT * FROM reference_style_jobs ORDER BY created_at DESC')]
        for row in rows:
            row['options'] = json.loads(row.pop('options_json'))
            row['result'] = json.loads(row.pop('result_json'))
            if row['status'] in ('QUEUED', 'RUNNING'):
                row['execution_owner'] = 'this_instance' if row['job_id'] in self.cancelled else 'unknown'
                progress = row['result'].get('progress_file')
                if progress:
                    try:
                        row['result']['stage'] = Path(progress).read_text(encoding='utf-8').strip() or row['result'].get('stage')
                    except OSError:
                        pass
        return rows

    def start(self, video, options=None):
        options = dict(options or {})
        video = learning_input(video)
        settings = self.settings.load()
        python = settings.get('python_executable') or shutil.which('python') or shutil.which('python3')
        if not python:
            raise ValueError('실행 환경에서 Python을 설정하세요. 완성 영상 측정에 씁니다.')
        model_directory = str(settings.get('model_download_directory') or '').strip()
        if not model_directory or not Path(model_directory).is_absolute():
            raise ValueError('실행 환경에서 모델 저장 폴더를 지정하세요. 글자 읽기·소리 모델을 이 폴더에 둡니다.')
        track = options.get('audio_track_index', 0)
        if type(track) is not int or track < 0:
            raise ValueError('소리 트랙 번호는 0 이상의 정수여야 합니다.')
        for key in ('allow_text_model_download', 'use_sound_model', 'allow_sound_model_download', 'read_captions'):
            if key in options and type(options[key]) is not bool:
                raise ValueError('학습 선택값이 올바르지 않습니다.')
        rate = options.get('caption_sample_fps', 2.0)
        if type(rate) not in (int, float) or not math.isfinite(rate) or not 0.5 <= rate <= 5:
            raise ValueError('자막을 읽는 간격은 초당 0.5~5장 사이로 입력하세요.')
        workspace = options.get('workspace_directory') or ''
        if not isinstance(workspace, str) or '\0' in workspace:
            raise ValueError('학습 작업 폴더 경로가 올바르지 않습니다.')
        if workspace:
            folder = Path(workspace).expanduser()
            if not folder.is_absolute() or not folder.is_dir():
                raise ValueError('존재하는 학습 작업 폴더를 선택하세요.')
            workspace = str(folder.resolve())
        speech = stt_options(settings, self.settings.path.parent / 'models')
        accepted = {'python': python, 'model_directory': model_directory, 'audio_track_index': track,
                    'read_captions': options.get('read_captions', True),
                    'allow_text_model_download': options.get('allow_text_model_download', False),
                    'use_sound_model': options.get('use_sound_model', True),
                    'allow_sound_model_download': options.get('allow_sound_model_download', False),
                    'caption_sample_fps': float(rate), 'workspace_directory': workspace,
                    'device': settings.get('device', 'cpu'), 'speech': speech}
        job_id = str(uuid.uuid4())
        stamp = _now()
        with self.database.connect() as c:
            c.execute('INSERT INTO reference_style_jobs VALUES(?,?,?,?,?,?,?,?)',
                      (job_id, video, 'QUEUED', json.dumps(accepted, ensure_ascii=False), '{}', '', stamp, stamp))
        event = threading.Event()
        self.cancelled[job_id] = event
        self.executor.submit(self._run, job_id, video, accepted, event)
        return {'job_id': job_id}

    def _save(self, job_id, status, result=None, error=''):
        with self.database.connect() as c:
            c.execute('UPDATE reference_style_jobs SET status=?,result_json=?,error=?,updated_at=? WHERE job_id=?',
                      (status, json.dumps(result or {}, ensure_ascii=False), error, _now(), job_id))

    def _run(self, job_id, video, options, event):
        workspace = options.get('workspace_directory')
        root = (Path(workspace) / 'AICUT-편집법-작업' / job_id if workspace
                else self.settings.path.parent / 'reference-learning' / job_id)
        stage = {'progress_file': str(root / 'progress.txt')}
        try:
            root.mkdir(parents=True, exist_ok=False)
            self._save(job_id, 'RUNNING', {**stage, 'stage': '준비 중'})
            runner = self.processes.runner(job_id, event)
            settings = {**self.settings.load(), 'python_executable': options['python']}
            path = video
            if video.startswith('https://'):
                self._save(job_id, 'RUNNING', {**stage, 'stage': '유튜브 가져오기 도구 준비 중 (최초 실행 시 설치)'})
                downloader = prepare_youtube(settings, self.settings.path.parent / 'tools' / 'youtube', runner,
                                             cancel_event=event)
                self._save(job_id, 'RUNNING', {**stage, 'stage': '유튜브 영상 가져오는 중'})
                path = fetch_learning_media(video, root / 'downloads' / 'video', settings, runner, downloader)
            if event.is_set():
                self._save(job_id, 'CANCELLED')
                return
            identity = source_file_identity(path)
            info = probe_media(path)
            track = options['audio_track_index']
            if info.audio_tracks and track >= info.audio_tracks:
                raise ValueError(f'선택한 소리 트랙 {track}이 영상에 없습니다.')
            transcript = []
            if info.audio_tracks and (options.get('speech') or {}).get('stt_executable'):
                self._save(job_id, 'RUNNING', {**stage, 'stage': '영상의 말 알아듣는 중'})
                from .edit_learning import transcribe_learning_track
                transcript = transcribe_learning_track(path, info, track, options['speech'], root / 'speech', runner)
            if event.is_set():
                self._save(job_id, 'CANCELLED')
                return
            ffmpeg = find_tool('ffmpeg')
            if not ffmpeg:
                raise ValueError('영상 측정에 필요한 FFmpeg가 없습니다.')
            width, height = getattr(info, 'width', None), getattr(info, 'height', None)
            if not width or not height:
                raise ValueError('영상 크기를 확인할 수 없습니다.')
            request = {
                'video': str(path), 'ffmpeg': ffmpeg, 'duration_sec': float(info.duration_sec),
                'frame_rate': getattr(info, 'frame_rate', None) or 30.0, 'width': width, 'height': height,
                'has_audio': bool(info.audio_tracks), 'audio_track_index': track, 'transcript': transcript,
                'ocr': {'enabled': options['read_captions'], 'model_directory': options['model_directory'],
                        'allow_download': options['allow_text_model_download'],
                        'sample_fps': options['caption_sample_fps'], 'device': options['device']},
                'sound': {'enabled': options['use_sound_model'], 'model_directory': options['model_directory'],
                          'allow_download': options['allow_sound_model_download'], 'device': options['device']},
            }
            request_path, result_path = root / 'request.json', root / 'result.json'
            request_path.write_text(json.dumps(request, ensure_ascii=False), encoding='utf-8')
            self._save(job_id, 'RUNNING', {**stage, 'stage': '컷·자막·효과음 재는 중'})
            completed = runner([options['python'], '-X', 'utf8', str(WORKER), '--request', str(request_path),
                                '--output', str(result_path), '--progress', stage['progress_file']],
                               capture_output=True, text=True)
            if event.is_set():
                self._save(job_id, 'CANCELLED')
                return
            if completed.returncode:
                raise ValueError('완성 영상 측정 실패: ' + ((completed.stderr or '').strip()[-2500:] or '알 수 없는 오류'))
            result = json.loads(result_path.read_text(encoding='utf-8'))
            if not video.startswith('https://') and source_file_identity(path) != identity:
                raise ValueError('측정하는 동안 영상 파일이 바뀌었습니다. 다시 배우기를 시작하세요.')
            result['source'] = {'kind': 'youtube' if video.startswith('https://') else 'local',
                                'value': video if video.startswith('https://') else Path(video).name}
            result['transcript_segments'] = len(transcript)
            result['measured_at'] = _now()
            self._save(job_id, 'REVIEW_PENDING', result)
        except Exception as error:
            self._save(job_id, 'CANCELLED' if event.is_set() else 'FAILED', error=str(error))
        finally:
            try:
                cleanup_downloads(root)
            except (OSError, ValueError):
                pass
            self.cancelled.pop(job_id, None)

    def cancel(self, job_id):
        event = self.cancelled.get(job_id)
        if event is None:
            raise ValueError('이 창에서 진행 중인 배우기 작업이 아닙니다.')
        event.set()
        self.processes.cancel(job_id)
        return {'cancelled': True, 'job_id': job_id}

    def approve(self, job_id, target, parts, fonts=None):
        """Save the chosen parts of a reviewed measurement into an editing style (new or existing).

        ``fonts`` maps a caption group ('speech_captions', 'other_captions') to the font candidate the user
        confirmed for it; only names the measurement offered are accepted."""
        from .editing_styles import list_styles, save_style
        if not isinstance(parts, list) or not parts or any(part not in PARTS for part in parts):
            raise ValueError('편집법에 넣을 항목(컷 편집·자막·말 사이 공백·효과음)을 하나 이상 고르세요.')
        if not isinstance(target, dict):
            raise ValueError('저장할 편집법을 고르세요.')
        row = self._row(job_id)
        if row['status'] != 'REVIEW_PENDING':
            raise ValueError('측정이 끝나 확인을 기다리는 작업만 편집법에 넣을 수 있습니다.')
        result = json.loads(row['result_json'])
        kept = learned_parts(result, parts)
        if not kept:
            raise ValueError('고른 항목에 측정된 값이 없습니다.')
        entry = {'job_id': job_id, 'source': result.get('source'), 'measured_at': result.get('measured_at'),
                 'version': result.get('version'), 'video': result.get('video'), 'parts': kept,
                 'limitations': result.get('limitations', [])}
        confirmed = confirmed_fonts(result, fonts, parts)
        if confirmed:
            entry['confirmed_fonts'] = confirmed
        if target.get('style_id'):
            style = next((item for item in list_styles(self.database) if item.get('style_id') == target['style_id']), None)
            if style is None:
                raise ValueError('저장할 편집법을 찾을 수 없습니다.')
            style = {**style, 'reference_learning': [*(style.get('reference_learning') or []), entry]}
        else:
            name, category = str(target.get('name') or '').strip(), str(target.get('category') or '').strip()
            if not name or not category:
                raise ValueError('새 편집법의 이름과 카테고리를 입력하세요.')
            style = {'name': name, 'category': category, 'rules': {}, 'reference_learning': [entry]}
        saved = save_style(self.database, style)
        with self.database.connect() as c:
            c.execute("UPDATE reference_style_jobs SET status='APPROVED',updated_at=? WHERE job_id=?", (_now(), job_id))
        return saved

    def remove(self, job_id):
        row = self._row(job_id)
        if row['status'] in ('QUEUED', 'RUNNING'):
            raise ValueError('진행 중인 작업은 먼저 중지하세요.')
        with self.database.connect() as c:
            c.execute('DELETE FROM reference_style_jobs WHERE job_id=?', (job_id,))
        return {'deleted': True, 'job_id': job_id}

    def shutdown(self):
        for event in self.cancelled.values():
            event.set()
        for job_id in list(self.cancelled):
            self.processes.cancel(job_id)
        self.executor.shutdown(wait=False, cancel_futures=True)
