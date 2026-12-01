import json
import math
import tempfile
import threading
import unittest
import wave
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

from backend import speaker_worker
from backend.database import Database
from backend.environment import merge_run_options, speaker_diarization_options
from backend.pipeline import PipelineManager
from backend.speakers import SpeakerError, apply_speaker_tags, assign_speakers, speaker_model_identity


def write_wav(path, samples, rate=48000):
    data = (np.clip(samples, -1, 1) * 32767).astype('<i2').tobytes()
    with wave.open(str(path), 'wb') as stream:
        stream.setnchannels(1)
        stream.setsampwidth(2)
        stream.setframerate(rate)
        stream.writeframes(data)


def voices(seed=1, per_speaker=6, dims=32, spread=0.08):
    rng = np.random.default_rng(seed)
    bases = rng.normal(size=(3, dims))
    bases /= np.linalg.norm(bases, axis=1, keepdims=True)
    order = [0, 1, 0, 2, 1, 2] * per_speaker
    vectors = [bases[index] + rng.normal(scale=spread, size=dims) for index in order]
    return order, [vector / np.linalg.norm(vector) for vector in vectors]


class ClusterTest(unittest.TestCase):
    def test_groups_by_voice_and_numbers_in_order_of_first_appearance(self):
        order, vectors = voices()
        labels, similarities = speaker_worker.cluster_speakers(vectors, 0.6)
        self.assertEqual(labels[:6], [0, 1, 0, 2, 1, 2])
        expected = {0: 0, 1: 1, 2: 2}
        self.assertEqual(labels, [expected[value] for value in order])
        self.assertTrue(all(value > 0.6 for value in similarities))

    def test_maximum_speaker_count_merges_the_most_similar_voices(self):
        _, vectors = voices()
        labels, _ = speaker_worker.cluster_speakers(vectors, 0.6, max_speakers=2)
        self.assertEqual(len(set(labels)), 2)

    def test_rejects_invalid_threshold_and_maximum(self):
        _, vectors = voices(per_speaker=1)
        for threshold in (0, 1, -0.2):
            with self.assertRaises(ValueError):
                speaker_worker.cluster_speakers(vectors, threshold)
        with self.assertRaises(ValueError):
            speaker_worker.cluster_speakers(vectors, 0.5, max_speakers=0)
        self.assertEqual(speaker_worker.cluster_speakers([], 0.5), ([], []))


class AudioTest(unittest.TestCase):
    def test_resampling_keeps_length_and_tone(self):
        rate = 48000
        time = np.arange(rate * 2) / rate
        tone = np.sin(2 * math.pi * 1000 * time).astype(np.float32)
        result = speaker_worker.resample_to_model_rate(tone, rate)
        self.assertEqual(len(result), 32000)
        spectrum = np.abs(np.fft.rfft(result))
        peak = np.argmax(spectrum) * 16000 / len(result)
        self.assertAlmostEqual(peak, 1000, delta=2)
        other = speaker_worker.resample_to_model_rate(np.zeros(44100, dtype=np.float32), 44100)
        self.assertEqual(len(other), 16000)
        # A tone above the new Nyquist frequency is removed instead of folding back.
        high = np.sin(2 * math.pi * 12000 * time).astype(np.float32)
        folded = speaker_worker.resample_to_model_rate(high, rate)
        self.assertLess(np.sqrt(np.mean(folded[200:-200] ** 2)), 0.05)

    def test_long_segments_use_bounded_windows(self):
        samples = np.zeros(16000 * 30, dtype=np.float32)
        windows = speaker_worker.embedding_windows(samples)
        self.assertEqual(len(windows), 3)
        self.assertTrue(all(len(window) == 16000 * 8 for window in windows))
        self.assertEqual(len(speaker_worker.embedding_windows(samples[:16000 * 5])), 1)


class DiarizeTest(unittest.TestCase):
    def test_short_segments_stay_unknown_and_voices_are_labelled(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'track.wav'
            rate = 48000
            time = np.arange(rate * 12) / rate
            # Low tone for one voice, high tone for another; the fake model maps loudness pattern to vectors.
            signal = np.where(time < 6, np.sin(2 * math.pi * 200 * time), np.sin(2 * math.pi * 3000 * time))
            write_wav(path, 0.5 * signal, rate)
            segments = [
                {'index': 0, 'track_index': 0, 'start_sec': 0.0, 'end_sec': 2.0},
                {'index': 1, 'track_index': 0, 'start_sec': 6.5, 'end_sec': 8.5},
                {'index': 2, 'track_index': 0, 'start_sec': 2.5, 'end_sec': 4.5},
                {'index': 3, 'track_index': 0, 'start_sec': 9.0, 'end_sec': 9.4},
            ]

            def embed(window_lists):
                vectors = []
                for windows in window_lists:
                    spectrum = np.abs(np.fft.rfft(windows[0]))
                    peak = np.argmax(spectrum) * 16000 / len(windows[0])
                    vectors.append(np.array([1.0, 0.0]) if peak < 1000 else np.array([0.0, 1.0]))
                return vectors

            result = speaker_worker.diarize(segments, {0: path}, threshold=0.8, embed=embed)
            tags = {row['index']: row['speaker_tag'] for row in result['segments']}
            self.assertEqual(tags, {0: 'SPEAKER_01', 1: 'SPEAKER_02', 2: 'SPEAKER_01', 3: 'UNKNOWN'})
            self.assertEqual([row['basis'] for row in result['segments']][3], 'too_short')
            self.assertEqual({item['speaker_tag']: item['segment_count'] for item in result['speakers']},
                             {'SPEAKER_01': 2, 'SPEAKER_02': 1})
            self.assertIn('신원을 확인하지 않으며', result['limitation'])

    def test_model_is_never_downloaded_without_permission(self):
        with tempfile.TemporaryDirectory() as directory:
            name, options = speaker_worker.model_source(directory, False)
            self.assertEqual(name, 'microsoft/wavlm-base-plus-sv')
            self.assertTrue(options['local_files_only'])
            local = Path(directory) / 'wavlm-base-plus-sv'
            local.mkdir()
            (local / 'config.json').write_text('{}', encoding='utf-8')
            name, options = speaker_worker.model_source(directory, True)
            self.assertEqual(name, str(local))
            self.assertFalse(options['local_files_only'])
            with self.assertRaises(ValueError):
                speaker_worker.model_source('relative/models', False)


class RunnerTest(unittest.TestCase):
    def transcript(self):
        return [{'track_index': 1, 'start_sec': 0.0, 'end_sec': 2.0, 'text': '안녕', 'speaker_tag': 'UNKNOWN'},
                {'track_index': 1, 'start_sec': 3.0, 'end_sec': 5.0, 'text': '반가워', 'speaker_tag': 'UNKNOWN'}]

    def test_worker_output_is_validated_and_applied(self):
        with tempfile.TemporaryDirectory() as directory:
            seen = {}

            def runner(command, **_):
                seen['command'] = command
                request = json.loads(Path(command[command.index('--segments') + 1]).read_text(encoding='utf-8'))
                seen['request'] = request
                Path(command[command.index('--output') + 1]).write_text(json.dumps({
                    'segments': [{'index': 0, 'speaker_tag': 'SPEAKER_01'}, {'index': 1, 'speaker_tag': 'SPEAKER_02'}],
                    'speakers': [], 'threshold': 0.86}), encoding='utf-8')
                return SimpleNamespace(returncode=0, stderr='')

            result = assign_speakers(['python', 'speaker_worker.py'], ['/a0.wav', '/a1.wav'], self.transcript(),
                                     directory, runner)
            self.assertIn('1:/a1.wav', seen['command'])
            self.assertNotIn('0:/a0.wav', seen['command'])
            self.assertEqual(seen['request']['segments'][1],
                             {'index': 1, 'track_index': 1, 'start_sec': 3.0, 'end_sec': 5.0})
            tagged = apply_speaker_tags(self.transcript(), result['tags'])
            self.assertEqual([row['speaker_tag'] for row in tagged], ['SPEAKER_01', 'SPEAKER_02'])
            self.assertEqual(tagged[0]['text'], '안녕')

    def test_incomplete_or_failed_results_are_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            def partial(command, **_):
                Path(command[command.index('--output') + 1]).write_text(json.dumps({
                    'segments': [{'index': 0, 'speaker_tag': 'SPEAKER_01'}]}), encoding='utf-8')
                return SimpleNamespace(returncode=0, stderr='')
            with self.assertRaises(SpeakerError):
                assign_speakers(['w'], ['/a0.wav', '/a1.wav'], self.transcript(), directory, partial)
            with self.assertRaises(SpeakerError):
                assign_speakers(['w'], ['/a0.wav', '/a1.wav'], self.transcript(), directory,
                                lambda *_args, **_kw: SimpleNamespace(returncode=1, stderr='모델 없음'))
            with self.assertRaises(SpeakerError):
                assign_speakers(['w'], ['/a0.wav'], self.transcript(), directory, partial)

    def test_model_identity_requires_installed_files(self):
        with tempfile.TemporaryDirectory() as directory:
            command = ['python', 'speaker_worker.py', '--model-directory', directory]
            self.assertIsNone(speaker_model_identity(command))
            model = Path(directory) / 'wavlm-base-plus-sv'
            model.mkdir()
            (model / 'config.json').write_text('{}', encoding='utf-8')
            self.assertIsNone(speaker_model_identity(command))
            (model / 'pytorch_model.bin').write_bytes(b'weights')
            identity = speaker_model_identity(command)
            self.assertIn(('pytorch_model.bin', 7), identity['files'])


class OptionsTest(unittest.TestCase):
    def settings(self, directory):
        return {'stt_enabled': True, 'model_download_directory': directory, 'python_executable': 'python',
                'device': 'cpu'}

    def test_options_are_built_only_when_requested(self):
        with tempfile.TemporaryDirectory() as directory:
            settings = self.settings(directory)
            self.assertEqual(speaker_diarization_options(settings, {}), {})
            command = speaker_diarization_options(settings, {
                'speaker_diarization': True, 'speaker_similarity_threshold': 0.8, 'speaker_max_count': 3,
            })['speaker_executable']
            self.assertTrue(command[3].replace('\\', '/').endswith('/backend/speaker_worker.py'))
            self.assertEqual(command[command.index('--threshold') + 1], '0.8')
            self.assertEqual(command[command.index('--max-speakers') + 1], '3')
            self.assertNotIn('--allow-download', command)
            for bad in ({'speaker_similarity_threshold': 1}, {'speaker_max_count': 0},
                        {'speaker_diarization_download': 'yes'}):
                with self.assertRaises(ValueError):
                    speaker_diarization_options(settings, {'speaker_diarization': True, **bad})
            with self.assertRaises(ValueError):
                speaker_diarization_options({**settings, 'stt_enabled': False}, {'speaker_diarization': True})
            with self.assertRaises(ValueError):
                speaker_diarization_options({**settings, 'model_download_directory': ''}, {'speaker_diarization': True})

    def test_merge_keeps_packaged_worker_path_and_can_disable(self):
        saved = {'speaker_executable': ['py', 'C:/old/_MEI1/backend/speaker_worker.py', '--threshold', '0.86']}
        current = {'speaker_executable': ['py', 'C:/old/_MEI2/backend/speaker_worker.py', '--threshold', '0.86']}
        merged = merge_run_options(saved, current, {})
        self.assertEqual(merged['speaker_executable'][1], 'C:/old/_MEI1/backend/speaker_worker.py')
        disabled = merge_run_options(saved, {}, {'speaker_diarization': False})
        self.assertNotIn('speaker_executable', disabled)


class PipelineSpeakerTest(unittest.TestCase):
    def test_voice_groups_are_saved_without_repeating_speech_recognition(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            database = Database(root / 'pipeline.db')
            project = database.create_project({'file_path': str(root / 'video.mkv')})
            pid = project['project_id']
            audio = root / 'track.wav'
            audio.write_bytes(b'audio')
            media = {'duration_sec': 10, 'width': 1920, 'height': 1080, 'audio_tracks': 1}
            manager = PipelineManager(database, probe=lambda _: SimpleNamespace(to_dict=lambda: media))
            base = {'stt_executable': ['fake-stt'], 'audio_paths': [str(audio)]}
            options = {**base, 'speaker_diarization': True,
                       'speaker_executable': ['python', 'speaker_worker.py', '--model-directory', directory]}
            self.assertEqual(manager.analysis_input_hash(str(root / 'video.mkv'), base),
                             manager.analysis_input_hash(str(root / 'video.mkv'), options))
            segments = {'segments': [
                {'track_index': 0, 'start_sec': 1, 'end_sec': 3, 'text': '첫 대사', 'speaker_tag': 'UNKNOWN',
                 'confidence': None, 'words': []},
                {'track_index': 0, 'start_sec': 4, 'end_sec': 6, 'text': '두 번째', 'speaker_tag': 'UNKNOWN',
                 'confidence': None, 'words': []}]}
            calls = []

            def speakers(executable, paths, transcript, output, runner):
                calls.append([row['text'] for row in transcript])
                return {'tags': ['SPEAKER_01', 'SPEAKER_02'], 'speakers': []}

            try:
                with patch.object(manager, '_transcribe_chunk', return_value=segments) as stt, \
                        patch('backend.pipeline.assign_speakers', side_effect=speakers):
                    manager._run(pid, options, True, threading.Event())
                    stored = database.analysis_input(pid)['transcript']
                    self.assertEqual([row['speaker_tag'] for row in stored], ['SPEAKER_01', 'SPEAKER_02'])
                    self.assertEqual(calls, [['첫 대사', '두 번째']])
                    self.assertEqual(stt.call_count, 1)
            finally:
                manager.shutdown()


if __name__ == '__main__':
    unittest.main()
