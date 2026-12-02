"""Continuous picture-change / loudness leads for stretches without speech (B2)."""
import json
import shutil
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from backend.activity import (VERSION, ActivityError, combine, leads, measure, picture_measurements, robust_scores,
                              sample_times)
from backend.database import Database
from backend.environment import activity_options
from backend.local_ai import discover_visual_candidates, observe_broadcast_frames, sampled_visual_context
from backend.pipeline import PipelineManager
from backend.vision import run_vision_analyzer


def burst_clip(path):
    """40 s of a flat picture with low noise; a 1 s full-screen pattern at 20 s and a loud tone at 30 s."""
    subprocess.run(['ffmpeg', '-v', 'error', '-y', '-f', 'lavfi', '-i', 'color=c=0x406080:s=320x180:r=30:d=40',
                    '-f', 'lavfi', '-i', 'testsrc2=s=320x180:r=30:d=1',
                    '-f', 'lavfi', '-i', 'anoisesrc=a=0.01:d=40:r=48000',
                    '-f', 'lavfi', '-i', 'sine=f=600:d=0.5:r=48000',
                    '-filter_complex', "[0][1]overlay=enable='between(t,20,21)'[v];"
                                       "[3]adelay=30000|30000,apad=whole_dur=40[tone];[2][tone]amix=inputs=2:normalize=0[a]",
                    '-map', '[v]', '-map', '[a]', '-c:v', 'libx264', '-preset', 'ultrafast', '-pix_fmt', 'yuv420p',
                    '-c:a', 'aac', '-t', '40', str(path)], check=True)


class LeadRulesTests(unittest.TestCase):
    def test_flat_series_has_no_lead_and_one_jump_is_found(self):
        flat = [(index / 4, 1.0) for index in range(400)]
        self.assertEqual(leads(flat, [], 100), [])
        jump = [(time, 30.0 if 50 <= time < 51 else value) for time, value in flat]
        found = leads(jump, [], 100)
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0]['kind'], 'picture_change')
        self.assertTrue(49.8 <= found[0]['start_sec'] and found[0]['end_sec'] <= 51.2, found[0])

    def test_a_steadily_busy_picture_is_not_a_lead(self):
        busy = [(index / 4, 20.0 + (index % 3)) for index in range(400)]
        self.assertEqual(leads(busy, [], 100), [])
        # Robust scores use the surrounding median, so the busy level itself scores low.
        self.assertTrue(all(abs(z) < 3.5 for _, _, _, z in robust_scores(busy)))

    def test_same_moment_in_picture_and_sound_is_one_lead(self):
        picture = [(index / 4, 30.0 if 50 <= index / 4 < 51 else 1.0) for index in range(400)]
        sound = [(index / 4 + 0.125, -10.0 if 50 <= index / 4 < 50.5 else -50.0) for index in range(400)]
        found = leads(picture, sound, 100)
        self.assertEqual(len(found), 1)
        self.assertIn('loudness' if found[0]['kind'] != 'loudness' else 'picture_change', found[0]['also'])

    def test_vision_extra_times_skip_regular_samples(self):
        found = [{'peak_sec': 12.4, 'kind': 'loudness', 'z': 9, 'value': -10, 'baseline': -50, 'unit': 'dBFS',
                  'start_sec': 12.2, 'end_sec': 12.6},
                 {'peak_sec': 7.6, 'kind': 'picture_change', 'z': 5, 'value': 9, 'baseline': 1,
                  'unit': 'mean_abs_grey_difference', 'start_sec': 7.5, 'end_sec': 7.8},
                 {'peak_sec': 31, 'kind': 'loudness', 'z': 5, 'value': -9, 'baseline': -50, 'unit': 'dBFS',
                  'start_sec': 30.8, 'end_sec': 31.2}]
        # Regular samples of chunk 0-30 s at 5 s are 2.5, 7.5, 12.5 ...; 12.4 and 7.6 are within 0.5 s.
        self.assertEqual(sample_times(found, {'start_sec': 0, 'end_sec': 30}, 5.0), [])
        chosen = sample_times(found, {'start_sec': 30, 'end_sec': 60}, 5.0)
        self.assertEqual([item['time'] for item in chosen], [31])
        self.assertEqual(chosen[0]['measured_activity']['kind'], 'loudness')

    def test_every_minute_gets_its_share_before_the_busiest_stretch(self):
        # Ten minutes: the first three are full of strong changes, the other seven have one weaker change each.
        picture = []
        for index in range(1, 2400):
            time = index / 4
            strong = time < 180 and time % 6 == 3
            weak = time >= 180 and time % 60 == 30
            picture.append((time, 40.0 if strong else 10.0 if weak else 1.0))
        found = leads(picture, [], 600)
        self.assertEqual(len(found), 20)
        per_minute = [sum(1 for lead in found if minute * 60 <= lead['peak_sec'] < minute * 60 + 60)
                      for minute in range(10)]
        self.assertTrue(all(count >= 1 for count in per_minute), per_minute)
        # The budget left after every minute's share still goes to the strongest leads.
        self.assertEqual(sum(per_minute[:3]), 20 - 7, per_minute)
        times = sorted(lead['peak_sec'] for lead in found)
        self.assertTrue(all(later - earlier >= 5 for earlier, later in zip(times, times[1:])))

    def test_black_and_white_screens_are_marked_and_looked_at_on_a_real_frame(self):
        def level(time):
            if 20 <= time < 30 or time == 50:
                return 16.0, 16.0   # black
            if 70 <= time < 80:
                return 235.0, 240.0  # white
            return 60.0, 180.0
        frames = [index / 4 for index in range(0, 400)]
        brightness = [(time, *level(time)) for time in frames]
        picture = [(time, 50.0 if time in (20.0, 30.0, 50.0, 50.25, 70.0, 80.0, 90.0) else 1.0) for time in frames[1:]]
        found = {lead['peak_sec']: lead for lead in leads(picture, [], 100, brightness=brightness)}
        self.assertEqual(sorted(found), [20.0, 30.0, 50.0, 70.0, 80.0, 90.0])
        self.assertEqual({time: found[time].get('screen') for time in found},
                         {20.0: 'to_black', 30.0: 'from_black', 50.0: 'through_black', 70.0: 'to_white',
                          80.0: 'from_white', 90.0: None})
        # A peak on a black/white frame is looked at on the last frame of the change that is not.
        self.assertEqual(found[20.0]['sample_sec'], 19.75)
        self.assertEqual(found[50.0]['sample_sec'], 50.25)
        self.assertEqual(found[70.0]['sample_sec'], 69.75)
        self.assertNotIn('sample_sec', found[30.0])
        chosen = sample_times(list(found.values()), {'start_sec': 0, 'end_sec': 100}, 5.0)
        self.assertEqual([item['time'] for item in chosen], [19.75, 30.0, 50.25, 69.75, 80.0, 90.0])
        self.assertEqual(chosen[2]['measured_activity']['screen'], 'through_black')
        # Without brightness (an older measurement) nothing is marked.
        self.assertFalse(any('screen' in lead for lead in leads(picture, [], 100)))

    def test_one_pass_reads_three_values_and_falls_back_without_direct_prints(self):
        printed = ''.join(f'frame:{index} pts:{index} pts_time:{index / 4:g}\nlavfi.signalstats.{key}={value}\n'
                          for index in range(3) for key, value in (('YDIF', index * 2.5), ('YLOW', 16),
                                                                    ('YHIGH', 20 + index)))
        calls = []

        def runner(command, **_):
            graph = command[command.index('-vf') + 1]
            calls.append(graph)
            if 'direct' in graph and len(calls) == 1 and fail_direct:
                return subprocess.CompletedProcess(command, 1, '', "[Parsed_metadata_4] Option 'direct' not found")
            return subprocess.CompletedProcess(command, 0, printed, '')
        for fail_direct in (False, True):
            calls.clear()
            change, brightness = picture_measurements('ffmpeg', 'x.mp4', 10, 20, runner=runner)
            self.assertEqual(change, [(10.25, 2.5), (10.5, 5.0)])
            self.assertEqual(brightness, [(10.0, 16.0, 20.0), (10.25, 16.0, 21.0), (10.5, 16.0, 22.0)])
            self.assertEqual(len(calls), 2 if fail_direct else 1)
            self.assertEqual(calls[0].count(':direct=1'), 3)
            if fail_direct:
                self.assertNotIn('direct', calls[1])
                self.assertIn('metadata=mode=print:file=-', calls[1])

    def test_option_defaults_on_and_must_be_boolean(self):
        self.assertEqual(activity_options({}), {'activity_analysis': True})
        self.assertEqual(activity_options({'activity_analysis': False}), {'activity_analysis': False})
        with self.assertRaises(ValueError):
            activity_options({'activity_analysis': 'yes'})


@unittest.skipUnless(shutil.which('ffmpeg'), 'FFmpeg is missing')
class RealMeasurementTests(unittest.TestCase):
    def test_bursts_in_a_real_clip_are_found_where_they_happen(self):
        with tempfile.TemporaryDirectory() as folder:
            clip = Path(folder) / 'clip.mp4'
            burst_clip(clip)
            parts = [measure('ffmpeg', clip, start, end, audio_sources=[(clip, 0)]) for start, end in ((0, 25), (25, 40))]
            result = combine(parts, 40)
        self.assertEqual(result['version'], VERSION)
        self.assertGreater(result['summary']['picture_samples'], 150)
        kinds = {item['kind']: item for item in result['leads']}
        self.assertEqual(set(kinds), {'picture_change', 'loudness'}, result['leads'])
        self.assertTrue(19.5 <= kinds['picture_change']['start_sec'] <= 20.5 <= kinds['picture_change']['end_sec'] <= 21.5)
        self.assertTrue(29.75 <= kinds['loudness']['start_sec'] and kinds['loudness']['end_sec'] <= 30.75)
        self.assertTrue(all('무슨 일이 있었는지' in item['limitation'] for item in result['leads']))

    def test_a_real_cut_to_black_and_back_is_marked(self):
        with tempfile.TemporaryDirectory() as folder:
            clip = Path(folder) / 'black.mp4'
            subprocess.run(['ffmpeg', '-v', 'error', '-y', '-f', 'lavfi', '-i', 'color=c=0x406080:s=320x180:r=30:d=10',
                            '-f', 'lavfi', '-i', 'color=c=black:s=320x180:r=30:d=6',
                            '-f', 'lavfi', '-i', 'color=c=0x80a040:s=320x180:r=30:d=14',
                            '-filter_complex', '[0][1][2]concat=n=3:v=1:a=0[v]', '-map', '[v]',
                            '-c:v', 'libx264', '-preset', 'ultrafast', '-pix_fmt', 'yuv420p', str(clip)], check=True)
            result = combine([measure('ffmpeg', clip, 0, 30)], 30)
        marked = [(round(lead['peak_sec']), lead.get('screen')) for lead in result['leads']]
        self.assertEqual(marked, [(10, 'to_black'), (16, 'from_black')], result['leads'])
        self.assertTrue(all('로딩·페이드' in lead['limitation'] for lead in result['leads']))
        # The cut into black peaks on a black frame; it is looked at on the frame before.
        self.assertLess(result['leads'][0]['sample_sec'], result['leads'][0]['peak_sec'])

    def test_pipeline_measures_then_looks_at_peaks_between_samples(self):
        with tempfile.TemporaryDirectory() as folder:
            clip = Path(folder) / 'clip.mp4'
            burst_clip(clip)
            database = Database(Path(folder) / 'p.db')
            project = database.create_project({'file_path': str(clip)})['project_id']
            media = {'duration_sec': 40, 'width': 320, 'height': 180, 'audio_tracks': 1}
            manager = PipelineManager(database, probe=lambda _path: SimpleNamespace(to_dict=lambda: media))
            seen = []

            def vision(*args, **kwargs):
                seen.append(kwargs.get('extra_times'))
                return {'observations': []}
            options = {'activity_analysis': True, 'vision_analysis': True, 'coarse_window_sec': 40,
                       'vision_interval_sec': 5.0, 'output_directory': str(Path(folder) / 'work'),
                       'vision_executable': ['python', '/app/backend/local_ai.py', 'vision', '--vision-model', 'v']}
            try:
                with patch.object(manager, '_analyze_vision_chunk', side_effect=vision), \
                        patch('backend.pipeline.get_local_model_digest', return_value='digest'):
                    manager._run(project, options, True, threading.Event())
            finally:
                manager.shutdown()
            found = database.activity_leads(project)
            steps = {item['step'] for item in database.pipeline_steps(project)}
        self.assertIn('ACTIVITY', steps)
        self.assertEqual({item['kind'] for item in found}, {'picture_change', 'loudness'})
        # Regular samples are 2.5, 7.5, ... 37.5 s; both peaks lie between them and are looked at too.
        self.assertEqual(len(seen), 1)
        self.assertEqual(sorted(item['measured_activity']['kind'] for item in seen[0]), ['loudness', 'picture_change'])

    def test_bad_range_and_failed_tool_are_errors(self):
        with self.assertRaises(ActivityError):
            measure('ffmpeg', 'x.mp4', 5, 5)
        with self.assertRaises(ActivityError):
            measure('ffmpeg', '/nonexistent/video.mp4', 0, 5)


class LeadPlumbingTests(unittest.TestCase):
    def test_leads_are_stored_and_reach_the_producer_input(self):
        with tempfile.TemporaryDirectory() as folder:
            database = Database(Path(folder) / 'a.db')
            project = database.create_project({'file_path': str(Path(folder) / 'source.mp4')})['project_id']
            database.set_media_info(project, {'duration_sec': 60, 'audio_tracks': 1, 'frame_rate': 30})
            self.assertNotIn('activity_leads', database.analysis_input(project))
            lead = {'start_sec': 9.9, 'end_sec': 10.4, 'peak_sec': 10.1, 'kind': 'loudness', 'z': 8.0}
            database.save_activity(project, {'version': VERSION, 'leads': [lead], 'summary': {}}, {'size': 1})
            self.assertEqual(database.analysis_input(project)['activity_leads'], [lead])
            database.clear_activity(project)
            self.assertNotIn('activity_leads', database.analysis_input(project))

    def test_vision_worker_gets_extra_times_and_frames_carry_the_measurement(self):
        with tempfile.TemporaryDirectory() as folder:
            output = Path(folder) / 'vision.json'
            seen = {}

            def runner(command, **_):
                seen['command'] = command
                extra = json.loads(Path(command[command.index('--extra-times-file') + 1]).read_text(encoding='utf-8'))
                seen['extra'] = extra
                output.write_text(json.dumps({'observations': [{'kind': 'SAMPLED_VISIBLE_STATE', 'start_sec': 12.0,
                    'end_sec': 12.01, 'payload': {'source_time_sec': 12.0}}]}), encoding='utf-8')
                return subprocess.CompletedProcess(command, 0, '', '')
            extra = [{'time': 12.0, 'measured_activity': {'kind': 'loudness', 'z': 8}}]
            run_vision_analyzer(['python', 'worker.py', 'vision'], Path(folder) / 's.mp4', output, 60,
                                start_sec=0, end_sec=30, interval_sec=5, runner=runner, extra_times=extra)
            self.assertEqual(seen['extra'], extra)
            from backend.vision import VisionAnalyzerError
            with self.assertRaises(VisionAnalyzerError):
                run_vision_analyzer(['python', 'worker.py', 'vision'], Path(folder) / 's.mp4', output, 60,
                                    start_sec=0, end_sec=30, interval_sec=5, runner=runner,
                                    extra_times=[{'time': 45.0, 'measured_activity': {}}])

        def fake_frames(model, ffmpeg, source, story, rows, cache_path=None, progress=None):
            from backend.local_ai import _source_span_bounds
            return [{'source_time_sec': sum(_source_span_bounds(rows, span)) / 2, 'range_index': index,
                     'model': model, 'basis': 'single_sampled_frame', 'visible': '화면', 'uncertain': ''}
                    for index, span in enumerate(story['ranges'])]
        with patch('backend.local_ai.observe_story_frames', side_effect=fake_frames):
            result = observe_broadcast_frames('vlm', 'ffmpeg', 's.mp4', 0, 10, 5,
                                              extra=[{'time': 6.2, 'measured_activity': {'kind': 'picture_change', 'z': 6}}])
        times = sorted(item['payload']['source_time_sec'] for item in result['observations'])
        self.assertEqual(times, [2.5, 6.2, 7.5])
        marked = [item for item in result['observations'] if 'measured_activity' in item['payload']]
        self.assertEqual([item['payload']['source_time_sec'] for item in marked], [6.2])
        observations = [{'modality': 'VISION', **item} for item in result['observations']]
        frames = sampled_visual_context(observations, 'vlm', 0, 10)
        self.assertEqual([frame.get('measured_activity', {}).get('z') for frame in frames], [None, 6, None])

    def test_discovery_payload_carries_leads_near_their_frames(self):
        frames = [{'source_time_sec': time, 'model': 'vlm', 'visible': '게임 화면', 'uncertain': '',
                   'basis': 'single_sampled_frame'} for time in (2.5, 7.5, 12.5)]
        captured = []

        def chat(model, instruction, payload, schema=None, **_):
            captured.append((instruction, payload))
            return {'candidates': []}
        lead = {'start_sec': 11.8, 'end_sec': 12.3, 'peak_sec': 12.0, 'kind': 'loudness', 'z': 7.5,
                'value': -8.0, 'baseline': -40.0, 'unit': 'dBFS', 'limitation': 'x', 'basis': 'measured_activity'}
        with patch('backend.local_ai.chat', side_effect=chat):
            discover_visual_candidates('m', frames, activity_leads=[lead])
            discover_visual_candidates('m', frames)
        (with_leads, payload), (without, plain) = captured
        self.assertEqual(payload['measured_activity_leads'][0]['peak_sec'], 12.0)
        self.assertNotIn('limitation', payload['measured_activity_leads'][0])
        self.assertIn('measured_activity_leads', with_leads)
        self.assertNotIn('measured_activity_leads', plain)
        self.assertNotIn('measured_activity_leads', without)


if __name__ == '__main__':
    unittest.main()
