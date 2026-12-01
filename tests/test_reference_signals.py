import json
import math
import shutil
import sqlite3
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

from backend import reference_signals as signals
from backend import reference_worker as worker
from backend.content_intelligence import validate_reference
from backend.database import Database
from backend.environment import SettingsStore
from backend.reference_queue import ReferenceQueue


VIDEO = 'abcdefghijk'
VIDEO_STREAM = 'https://r1---sn-a.googlevideo.com/videoplayback?sig=video-secret'
AUDIO_STREAM = 'https://r2---sn-a.googlevideo.com/videoplayback?sig=audio-secret'


def info(stream=VIDEO_STREAM, **changes):
    return {'id': VIDEO, 'availability': 'public', 'live_status': 'not_live', 'url': stream, 'protocol': 'https',
            'vcodec': 'avc1', 'acodec': 'mp4a', 'duration': 6, 'title': '참고 영상', 'channel_id': 'ch', **changes}


class SignalMeasurementTest(unittest.TestCase):
    def test_options_require_explicit_thresholds_and_reject_unknown_values(self):
        self.assertEqual(signals.validate_signal_options(None), {})
        self.assertEqual(signals.validate_signal_options({'transition_threshold': .3}), {'transition_threshold': .3})
        for bad in [{'transition_threshold': 0}, {'transition_threshold': 1}, {'transition_threshold': float('nan')},
                    {'audio_window_sec': .001}, {'onset_rise_db': 6}, {'audio_window_sec': 1, 'onset_rise_db': -1},
                    {'audio_window_sec': 1, 'audio_model_directory': 'relative'}, {'unknown': 1}, []]:
            with self.subTest(bad=bad), self.assertRaises(signals.SignalAnalysisError):
                signals.validate_signal_options(bad)

    def test_consecutive_changes_become_one_gradual_candidate_with_measured_luma(self):
        frames = [{'at_sec': i / 10, 'scene': s, 'luma': l} for i, (s, l) in enumerate(
            [(0, 100), (.01, 100), (.4, 50), (.5, 5), (.45, 60), (.01, 120), (.9, 200), (0, 200)])]
        events = signals.transition_candidates(frames, .3)
        self.assertEqual([(e['shape'], e['frame_count']) for e in events], [('GRADUAL', 3), ('ABRUPT', 1)])
        gradual = events[0]
        self.assertEqual((gradual['start_sec'], gradual['end_sec'], gradual['luma_min']), (.1, .4, 5))
        self.assertEqual((gradual['luma_before'], gradual['luma_after']), (100, 120))
        rhythm = signals.shot_lengths(events, 1.0)
        self.assertEqual(rhythm['count'], 3)
        self.assertAlmostEqual(rhythm['median_sec'], .4)
        text = signals.transition_evidence(events, .3)[0]['observation']
        self.assertIn('3개 연속 화면', text)
        self.assertNotIn('페이드', text)

    def test_partial_or_unordered_frame_measurements_are_rejected(self):
        with self.assertRaises(signals.SignalAnalysisError):
            signals.parse_video_signal(['frame:0 pts:0 pts_time:0', 'lavfi.scene_score=0'])
        lines = ['frame:0 pts:9 pts_time:1', 'lavfi.scene_score=0', 'lavfi.signalstats.YAVG=1',
                 'frame:1 pts:0 pts_time:0.5', 'lavfi.scene_score=0', 'lavfi.signalstats.YAVG=1']
        with self.assertRaises(signals.SignalAnalysisError):
            signals.parse_video_signal(lines)

    def test_loudness_windows_onsets_and_model_parts_cover_every_sample(self):
        rate = signals.SAMPLE_RATE
        quiet = np.full(rate, .01, dtype=np.float32)
        loud = np.full(rate + rate // 2, .5, dtype=np.float32)
        pcm = np.concatenate([quiet, loud]).astype('<f4').tobytes()
        calls = []
        def classify(samples):
            calls.append(len(samples))
            return [{'description': 'laughter', 'score': 1.0}]
        measured = signals.audio_measurements([pcm[:1000], pcm[1000:]], 1.0, onset_rise_db=20,
                                              classify=classify, classify_limit=.6)
        self.assertEqual([round(w['end_sec'] - w['start_sec'], 2) for w in measured['windows']], [1, 1, .5])
        self.assertAlmostEqual(measured['windows'][0]['rms_dbfs'], -40, places=3)
        self.assertEqual(sum(calls), rate * 2 + rate // 2)
        self.assertIn('ranked_description_parts', measured['windows'][0])
        self.assertEqual(len(measured['onsets']), 1)
        self.assertAlmostEqual(measured['onsets'][0]['at_sec'], 1.0)
        self.assertAlmostEqual(measured['duration_sec'], 2.5)
        with self.assertRaises(signals.SignalAnalysisError):
            signals.audio_measurements([np.array([np.nan], dtype='<f4').tobytes()], 1.0)

    @unittest.skipUnless(shutil.which('ffmpeg') and shutil.which('ffprobe'), 'FFmpeg가 필요합니다.')
    def test_real_ffmpeg_measures_cut_and_dark_transition_without_writing_frames(self):
        with tempfile.TemporaryDirectory() as root:
            media = Path(root) / 'sample.mp4'
            subprocess.run(['ffmpeg', '-v', 'error', '-y', '-f', 'lavfi', '-i', 'color=red:s=320x180:r=30:d=2',
                            '-f', 'lavfi', '-i', 'color=blue:s=320x180:r=30:d=2', '-f', 'lavfi',
                            '-i', 'color=white:s=320x180:r=30:d=2', '-f', 'lavfi', '-i', 'sine=f=440:d=6:r=48000',
                            '-filter_complex', '[0][1]xfade=transition=fadeblack:duration=0.5:offset=1.5[a];'
                            "[a][2]concat=n=2:v=1:a=0[v];[3]volume='if(lt(t,3),0.05,1)':eval=frame[au]",
                            '-map', '[v]', '-map', '[au]', '-c:v', 'libx264', '-c:a', 'aac', str(media)], check=True)
            with patch.object(signals, '_input_arguments', lambda _: ['-protocol_whitelist', 'file']):
                frames = signals.read_video_signal('ffmpeg', str(media), {})
                measured = signals.audio_measurements(signals.audio_chunks('ffmpeg', str(media), {}), 1.0,
                                                      onset_rise_db=12)
            self.assertEqual(sorted(path.name for path in Path(root).iterdir()), ['sample.mp4'])
        events = signals.transition_candidates(frames, .1)
        self.assertEqual([e['shape'] for e in events], ['GRADUAL', 'ABRUPT'])
        self.assertLess(events[0]['luma_min'], events[0]['luma_before'])
        self.assertAlmostEqual(events[1]['end_sec'], 3.5, places=2)
        self.assertEqual(len(measured['onsets']), 1)
        self.assertAlmostEqual(measured['onsets'][0]['at_sec'], 3.0, delta=.05)


class SignalWorkerTest(unittest.TestCase):
    def run_worker(self, replies):
        requested = []
        def youtube(video_id, tools, media_format='video'):
            requested.append(media_format)
            return info(AUDIO_STREAM if 'audio' in media_format else VIDEO_STREAM,
                        **({'vcodec': 'none'} if 'audio' in media_format else {}))
        frames = [{'at_sec': i / 2, 'scene': s, 'luma': 80} for i, s in enumerate([0, .1, .8, .1, .1])]
        pcm = np.concatenate([np.full(48000, .01), np.full(48000, .6)]).astype('<f4').tobytes()
        model_inputs = []
        def chat(model, prompt, data, **kwargs):
            if model == 'vision':
                return {'visible': ''}
            model_inputs.append(data)
            return replies.pop(0)
        with patch.object(worker, 'youtube_info', side_effect=youtube), \
                patch.object(worker, 'read_frame', return_value=(0.0, b'jpeg')), \
                patch.object(worker, 'chat', side_effect=chat), \
                patch.object(signals, 'read_video_signal', return_value=frames) as video, \
                patch.object(signals, 'audio_chunks', return_value=iter([pcm])) as audio:
            result = worker.analyze(VIDEO, 'text', 'vision', 'ffmpeg', 10, 'tools',
                                    signal_options={'transition_threshold': .5, 'audio_window_sec': 1,
                                                    'onset_rise_db': 20})
        self.assertEqual(video.call_args.args[1], VIDEO_STREAM)
        self.assertEqual(audio.call_args.args[1], AUDIO_STREAM)
        return result, model_inputs, requested

    def test_measurements_reach_the_model_and_patterns_cite_both_modalities(self):
        reply = {'patterns': [{'kind': 'SOUND_PICTURE_SYNC', 'title': '전환과 음량 상승', 'confidence': .5,
                               'description': '화면이 바뀐 직후 소리가 커졌습니다.', 'sample_ids': ['t0', 'o0']},
                              {'kind': 'CUT_RHYTHM', 'title': '간격', 'confidence': .4,
                               'description': '측정 간격', 'sample_ids': ['r0']}]}
        result, inputs, requested = self.run_worker([reply])
        self.assertIn('bestaudio[protocol=https]', requested)
        ids = [item['sample_id'] for item in inputs[0]['measurements']]
        self.assertEqual(set(ids), {'r0', 't0', 'a0', 'a1', 'o0'})
        times = [item['at_sec'] for item in inputs[0]['measurements']]
        self.assertEqual(times, sorted(times))
        valid = validate_reference(result)
        sync = valid['patterns'][0]
        self.assertEqual([e['sample_id'] for e in sync['evidence']], ['t0', 'o0'])
        self.assertEqual(sync['evidence'][0]['measurement']['shape'], 'ABRUPT')
        summary = result['metadata']['signal_analysis']
        self.assertEqual((summary['picture_change']['abrupt_count'], summary['sound']['onset_count']), (1, 1))
        self.assertIsNone(summary['sound']['description_model'])
        dumped = json.dumps(result)
        self.assertNotIn('secret', dumped)
        self.assertTrue(result['media_discarded'])

    def test_sync_pattern_without_both_kinds_of_evidence_is_rejected(self):
        reply = {'patterns': [{'kind': 'SOUND_PICTURE_SYNC', 'title': '동시', 'confidence': .5,
                               'description': '소리만', 'sample_ids': ['a0']}]}
        with self.assertRaises(worker.ReferenceAnalysisError):
            self.run_worker([reply])
        for kind, ids in [('TRANSITION', ['a0']), ('SOUND', ['t0']), ('FRAMING', ['t0'])]:
            reply = {'patterns': [{'kind': kind, 'title': 'x', 'confidence': .5, 'description': 'y', 'sample_ids': ids}]}
            with self.subTest(kind=kind), self.assertRaises(worker.ReferenceAnalysisError):
                self.run_worker([reply])

    def test_without_signal_options_no_full_stream_measurement_runs(self):
        with patch.object(worker, 'youtube_info', return_value=info()), \
                patch.object(worker, 'read_frame', return_value=(0.0, b'jpeg')), \
                patch.object(worker, 'chat', return_value={'visible': ''}), \
                patch.object(signals, 'read_video_signal', side_effect=AssertionError), \
                patch.object(signals, 'audio_chunks', side_effect=AssertionError):
            result = worker.analyze(VIDEO, 'text', 'vision', 'ffmpeg', 10, 'tools')
        self.assertNotIn('signal_analysis', result['metadata'])


class SignalQueueTest(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.path = Path(root.name)
        self.settings = SettingsStore(self.path / 'settings.json')
        model_folder = self.path / 'models'
        (model_folder / 'clap-htsat-unfused').mkdir(parents=True)
        (model_folder / 'clap-htsat-unfused' / 'config.json').write_text('{}')
        self.settings.save({**self.settings.load(), 'ollama_model': 'text', 'vision_model': 'vision',
                            'model_download_directory': str(model_folder)})
        self.db = Database(self.path / 'queue.db')
        self.queue = ReferenceQueue(self.db, self.settings)
        self.addCleanup(self.queue.shutdown)
        self.model_folder = model_folder

    def test_options_are_saved_with_the_job_and_become_worker_flags(self):
        with patch.object(self.queue, 'kick'):
            with self.assertRaises(ValueError):
                self.queue.enqueue(['https://youtu.be/' + VIDEO], 2, {'transition_threshold': 2})
            with self.assertRaises(ValueError):
                self.queue.enqueue(['https://youtu.be/' + VIDEO], 2, {'audio_window_sec': 1,
                                                                      'audio_model_directory': '/elsewhere'})
            self.queue.enqueue(['https://youtu.be/' + VIDEO], 2, {'transition_threshold': .35, 'audio_window_sec': 2})
        job, = self.queue.listing()
        self.assertEqual(job['signal_options'], {'audio_window_sec': 2.0, 'transition_threshold': .35})
        commands = []
        class Reply:
            returncode, stdout, stderr = 0, '{}', ''
        def runner(command, **kwargs):
            commands.append(command)
            return Reply()
        with patch.object(self.queue.supervisor, 'runner', return_value=runner), \
                patch('backend.reference_queue.prepare_youtube'), \
                patch('backend.reference_queue.shutil.which', return_value='/usr/bin/tool'):
            with self.db.connect() as db:
                row = dict(db.execute('SELECT * FROM reference_analysis_jobs').fetchone())
            self.queue._analyze(row)
        command = commands[0]
        self.assertEqual(command[command.index('--transition-threshold') + 1], '0.35')
        self.assertEqual(command[command.index('--audio-window-sec') + 1], '2.0')
        self.assertEqual(command[command.index('--audio-model-directory') + 1], str(self.model_folder))
        self.assertNotIn('--onset-rise-db', command)

    def test_existing_database_gains_the_options_column(self):
        legacy = self.path / 'legacy.db'
        with sqlite3.connect(legacy) as db:
            db.execute("""CREATE TABLE reference_analysis_jobs (job_id TEXT PRIMARY KEY, video_id TEXT NOT NULL UNIQUE,
                status TEXT NOT NULL, sample_interval_sec REAL NOT NULL, model TEXT NOT NULL, vision_model TEXT NOT NULL,
                result_json TEXT, error TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL)""")
            db.execute("INSERT INTO reference_analysis_jobs VALUES('j','abcdefghijk','QUEUED',1,'t','v',NULL,NULL,'a','a')")
        database = Database(legacy)
        queue = ReferenceQueue(database, self.settings)
        self.addCleanup(queue.shutdown)
        self.assertEqual(queue.get('j')['signal_options'], {})


if __name__ == '__main__':
    unittest.main()
