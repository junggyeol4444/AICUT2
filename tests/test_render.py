import json
import re
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch
from pathlib import Path

from backend.render import (
    LoudnessMeasurement, LoudnessTarget, RenderError, RenderPlan,
    build_filter_graph, build_measurement_command, build_render_command,
    export_plan, parse_loudness_measurement, render, verify_rendered_media,
    frame_clock,
)


class RenderPlanTest(unittest.TestCase):
    def test_source_without_audio_builds_finite_silence_and_keeps_selected_music(self):
        with tempfile.TemporaryDirectory() as directory:
            music=Path(directory)/'music.wav'; music.write_bytes(b'audio fixture')
            cuts=({'source_start_sec':5,'source_end_sec':7},
                  {'source_start_sec':1,'source_end_sec':2})
            cue={'path':str(music),'start_sec':0,'end_sec':3,'gain_db':-6}
            plan=RenderPlan('silent-source.mp4','output.mp4',cuts,frame_rate=30,
                            source_has_audio=False,music_cues=(cue,))
            for command in (build_render_command(plan),build_measurement_command(plan,LoudnessTarget())):
                graph=command[command.index('-filter_complex')+1]
                self.assertEqual(graph.count('anullsrc=r=48000:cl=stereo'),2)
                self.assertIn('atrim=duration=2.000000000',graph)
                self.assertIn('atrim=duration=1.000000000',graph)
                self.assertNotIn('[0:a:0]',graph)
                self.assertNotIn('[1:a:0]',graph)
                self.assertIn('[2:a:0]atrim=duration=3.0',graph)
                self.assertIn('amix=inputs=2:duration=first',graph)
            no_music=RenderPlan('silent-source.mp4','output.mp4',cuts,source_has_audio=False)
            graph,_,_=build_filter_graph(no_music,independent_inputs=True)
            self.assertEqual(graph.count('anullsrc=r=48000:cl=stereo'),2)
            with self.assertRaisesRegex(RenderError,'오디오가 없는 원본'):
                build_filter_graph(RenderPlan('source','out',cuts,source_has_audio=False,
                                              audio_mix=({'track_index':0},)))

    def test_learned_audio_uses_actual_non_linear_cut_clock(self):
        cuts=({'source_start_sec':50,'source_end_sec':51.05},
              {'source_start_sec':5,'source_end_sec':6.1})
        first=cuts[0]['source_end_sec']-cuts[0]['source_start_sec']
        total=first+cuts[1]['source_end_sec']-cuts[1]['source_start_sec']
        plan=RenderPlan('source','out',cuts,frame_rate=10,music_cues=(
            {'path':'music.wav','start_sec':first,'end_sec':total,'gain_db':-8,
             'clock_basis':'retained_source_cuts'},
            {'path':'effect.wav','start_sec':first,'end_sec':first+.2,'gain_db':0,
             'cut_index':1,'clock_basis':'retained_source_cuts'}))
        graph,_,_=build_filter_graph(plan)
        self.assertIn('adelay=1000:all=1',graph)
        durations=[float(value) for value in re.findall(r'\[\d+:a:0\]atrim=duration=([0-9.]+)',graph)]
        self.assertEqual(len(durations),2)
        self.assertAlmostEqual(durations[0],1.2)
        self.assertAlmostEqual(durations[1],.2)

    def test_clock_mapping_applies_only_to_learned_audio_and_clips_one_shot_at_end(self):
        from backend.render import _learned_cue_clock, frame_clock
        cuts=({'source_start_sec':50,'source_end_sec':51.05},
              {'source_start_sec':5,'source_end_sec':6.1})
        first=cuts[0]['source_end_sec']-cuts[0]['source_start_sec']
        total=first+cuts[1]['source_end_sec']-cuts[1]['source_start_sec']
        plan=RenderPlan('source','out',cuts,frame_rate=10)
        clock=frame_clock(plan)
        ordinary={'start_sec':first,'end_sec':total}
        self.assertEqual(_learned_cue_clock(ordinary,cuts,clock),(first,total))
        tagged={**ordinary,'clock_basis':'retained_source_cuts'}
        self.assertEqual(_learned_cue_clock(tagged,cuts,None),(first,total))
        self.assertEqual(_learned_cue_clock(tagged,cuts,clock),(1.0,2.2))
        one_shot={'start_sec':first,'end_sec':total,'cut_index':1,'clock_basis':'retained_source_cuts'}
        self.assertAlmostEqual(_learned_cue_clock(one_shot,cuts,clock)[1],2.1)
        with self.assertRaises(RenderError):
            _learned_cue_clock({**tagged,'end_sec':total+1},cuts,clock)

    def test_final_audio_clock_is_rebuilt_after_normalization(self):
        measurement = LoudnessMeasurement(-17.13, -0.34, 12.9, -29.65, -0.11)
        command = build_render_command(self.plan, target=LoudnessTarget(), measurement=measurement)
        graph = command[command.index('-filter_complex')+1]
        self.assertIn('[anorm]aresample=48000,asetpts=N/SR/TB[aclock]', graph)
        self.assertEqual(command[command.index('-ar')+1], '48000')

    def test_motion_video_keeps_original_audio_indices_and_cut_clock(self):
        from dataclasses import replace
        plan = replace(self.plan, frame_rate=60, repaired_video_paths=('repair.mp4', None))
        graph, _, _ = build_filter_graph(plan, independent_inputs=True)
        self.assertIn('[2:v:0]trim=start=0.000:end=10.000', graph)
        self.assertIn('[1:v:0]trim=start=0.000:end=9.000', graph)
        self.assertIn('[0:a:0]atrim=start=0.000:end=10.000', graph)
        self.assertIn('[1:a:0]atrim=start=0.000:end=9.000', graph)
        self.assertIn('trim=end_frame=600', graph)
        command = build_render_command(plan)
        inputs = [command[i+1] for i, value in enumerate(command) if value == '-i']
        self.assertEqual(inputs, [plan.input_path, plan.input_path, 'repair.mp4'])
        repaired_input = command.index('repair.mp4')
        self.assertEqual(command[repaired_input-3], '-threads')

    def test_silent_audio_is_rendered_without_invalid_infinite_gain(self):
        calls = []
        def runner(command, **kwargs):
            calls.append(command)
            if '-c:v' in command:
                Path(command[-1]).write_bytes(b'encoded fixture')
            return SimpleNamespace(returncode=0, stdout=json.dumps({'streams':[{'codec_type':'video','nb_frames':'120','duration_ts':30720,'time_base':'1/15360'},{'codec_type':'audio','codec_name':'aac','profile':'LC','sample_rate':'48000','time_base':'1/48000'}],'packets':[{'pts':-1024},{'pts':0},{'pts':1024}],'format':{'duration':'2'}}), stderr=json.dumps({
                'input_i':'-inf','input_tp':'-inf','input_lra':'0',
                'input_thresh':'-70','target_offset':'inf'}))
        with tempfile.TemporaryDirectory() as directory, patch('backend.render.find_tool', return_value='ffmpeg'):
            plan = RenderPlan('source', f'{directory}/silent.mp4', ({'source_start_sec':0,'source_end_sec':2,'pacing_mode':'KEEP'},), frame_rate=60)
            result = render(plan, runner=runner)
        self.assertNotIn('measured_I=-inf', ' '.join(calls[-1]))
        self.assertEqual(result['normalization'], 'skipped_silent_audio')
        json.dumps(result, allow_nan=False)

    def setUp(self):
        self.plan = RenderPlan(
            input_path="/media/source.mkv", output_path="/output/episode.mp4",
            cuts=(
                {"sequence_order": 1, "source_start_sec": 300, "source_end_sec": 310, "pacing_mode": "KEEP", "visual_effect": {"type": "zoom", "ratio": 1.1}},
                {"sequence_order": 2, "source_start_sec": 20, "source_end_sec": 29, "pacing_mode": "TRIM", "visual_effect": {}},
                {"sequence_order": 3, "source_start_sec": 100, "source_end_sec": 105, "pacing_mode": "CUT", "visual_effect": {}},
            ),
        )

    def test_builds_non_linear_concat_with_per_cut_fades(self):
        graph, video, audio = build_filter_graph(self.plan)
        self.assertIn("trim=start=300.000:end=310.000", graph)
        self.assertIn("trim=start=20.000:end=29.000", graph)
        self.assertNotIn("trim=start=100.000:end=105.000", graph)
        self.assertIn("concat=n=2:v=1:a=1", graph)
        self.assertEqual(graph.count('setsar=1'), 2)
        self.assertIn("afade=t=in", graph)
        self.assertNotIn("acrossfade", graph)
        self.assertEqual((video, audio), ("[vout]", "[aout]"))

    def test_command_uses_argument_list_and_youtube_compatible_codecs(self):
        measurement = LoudnessMeasurement(-20.1, -3.2, 5.4, -30.0, 0.1)
        command = build_render_command(self.plan, target=LoudnessTarget(), measurement=measurement)
        self.assertEqual(command[0], "ffmpeg")
        self.assertIn("libx264", command)
        self.assertIn("aac", command)
        self.assertEqual(command[-1], "/output/episode.mp4")
        self.assertNotIn("shell=True", command)
        self.assertIn("measured_I=-20.1", command[command.index("-filter_complex") + 1])

    def test_ass_subtitles_are_burned_after_non_linear_concat(self):
        with tempfile.TemporaryDirectory() as directory:
            subtitle = f"{directory}/episode.ass"
            with open(subtitle, "w", encoding="utf-8") as target:
                target.write("[Script Info]\n")
            plan = RenderPlan(self.plan.input_path, self.plan.output_path, self.plan.cuts,
                              subtitle_path=subtitle)
            graph, video, _audio = build_filter_graph(plan)
        self.assertIn("concat=n=2:v=1:a=1[vconcat][aout]", graph)
        self.assertIn("[vconcat]subtitles=filename=", graph)
        self.assertEqual(video, "[vout]")

    def test_multitrack_audio_is_trimmed_mixed_and_normalized_as_one_timeline(self):
        plan = RenderPlan(
            self.plan.input_path, self.plan.output_path, self.plan.cuts,
            audio_mix=({"track_index": 0, "volume": 1.0, "role": "MIC"},
                       {"track_index": 2, "volume": 0.35, "role": "GAME"}),
        )
        graph, _video, audio = build_filter_graph(plan)
        self.assertIn("[0:a:0]atrim=start=300.000:end=310.000", graph)
        self.assertIn("[0:a:2]atrim=start=300.000:end=310.000", graph)
        self.assertIn("volume=0.350", graph)
        self.assertIn("amix=inputs=2:duration=longest:normalize=0", graph)
        self.assertEqual(audio, "[aout]")

    def test_multitrack_audio_rejects_duplicate_or_negative_tracks(self):
        with self.assertRaises(RenderError):
            build_filter_graph(RenderPlan("in", "out", self.plan.cuts, audio_mix=(
                {"track_index": 0}, {"track_index": 0},
            )))
        with self.assertRaises(RenderError):
            build_filter_graph(RenderPlan("in", "out", self.plan.cuts, audio_mix=(
                {"track_index": 1, "volume": -1},
            )))

    def test_calibrated_sidechain_ducks_background_under_microphone(self):
        plan = RenderPlan(
            self.plan.input_path, self.plan.output_path, self.plan.cuts,
            audio_mix=({"track_index": 0, "volume": 1, "role": "MIC"},
                       {"track_index": 1, "volume": .5, "role": "GAME"}),
            ducking={"foreground_track_index": 0, "threshold": .08, "ratio": 6,
                     "attack_ms": 20, "release_ms": 350},
        )
        graph, _video, _audio = build_filter_graph(plan)
        self.assertIn("asplit=2[fgsc0][fgmix0]", graph)
        self.assertIn("sidechaincompress=threshold=0.0800:ratio=6.000:attack=20.000:release=350.000", graph)
        self.assertIn("[fgmix0][duck0]amix=inputs=2", graph)

    def test_ducking_requires_external_calibration_and_foreground_track(self):
        mix = ({"track_index": 0}, {"track_index": 1})
        with self.assertRaises(RenderError):
            build_filter_graph(RenderPlan("in", "out", self.plan.cuts, audio_mix=mix,
                                          ducking={"foreground_track_index": 0}))
        with self.assertRaises(RenderError):
            build_filter_graph(RenderPlan(
                "in", "out", self.plan.cuts, audio_mix=mix,
                ducking={"foreground_track_index": 4, "threshold": .1, "ratio": 2,
                         "attack_ms": 10, "release_ms": 100},
            ))

    def test_two_pass_loudness_measurement_is_configurable(self):
        target = LoudnessTarget(integrated_lufs=-16, true_peak_db=-1.5, loudness_range=9)
        command = build_measurement_command(self.plan, target)
        graph = command[command.index("-filter_complex") + 1]
        self.assertIn("loudnorm=I=-16:TP=-1.5:LRA=9", graph)
        self.assertNotIn('[0:v:0]', graph)
        self.assertIn('concat=n=2:v=0:a=1[aout]', graph)
        self.assertEqual(command[-3:], ["-f", "null", "-"])

    def test_parses_ffmpeg_loudness_json(self):
        stderr = '''frame=10\n{\n "input_i" : "-20.10", "input_tp" : "-3.20",
          "input_lra" : "5.40", "input_thresh" : "-30.00", "target_offset" : "0.10"\n}'''
        measured = parse_loudness_measurement(stderr)
        self.assertEqual(measured, LoudnessMeasurement(-20.1, -3.2, 5.4, -30.0, 0.1))

    def test_export_is_human_reviewable_json(self):
        exported = json.loads(export_plan(self.plan))
        self.assertEqual(exported["input_path"], "/media/source.mkv")
        self.assertIn("filter_graph", exported)
        self.assertTrue(exported["final_command_requires_measurement"])

    def test_rejects_empty_and_reversed_cuts(self):
        with self.assertRaises(RenderError):
            build_filter_graph(RenderPlan("in", "out", ()))
        with self.assertRaises(RenderError):
            build_filter_graph(RenderPlan("in", "out", ({"source_start_sec": 5, "source_end_sec": 2, "pacing_mode": "KEEP"},)))

    def test_render_executes_measurement_before_final_encode(self):
        measurement_json = json.dumps({
            "input_i": "-20.1", "input_tp": "-3.2", "input_lra": "5.4",
            "input_thresh": "-30.0", "target_offset": "0.1",
        })
        calls = []
        def runner(command, **kwargs):
            calls.append(command)
            if '-c:v' in command:
                Path(command[-1]).write_bytes(b'encoded fixture')
            return SimpleNamespace(returncode=0, stdout=json.dumps({'streams':[{'codec_type':'video','nb_frames':'1140','duration_ts':291840,'time_base':'1/15360'},{'codec_type':'audio','codec_name':'aac','profile':'LC','sample_rate':'48000','time_base':'1/48000'}],'packets':[{'pts':-1024},{'pts':0},{'pts':1024}],'format':{'duration':'19'}}), stderr=measurement_json if len(calls) == 1 else '')
        with tempfile.TemporaryDirectory() as directory, patch("backend.render.shutil.which", return_value="/usr/bin/ffmpeg"):
            plan = RenderPlan(self.plan.input_path, f"{directory}/episode.mp4", self.plan.cuts, frame_rate=60)
            result = render(plan, runner=runner)
        self.assertEqual(len(calls), 4)
        self.assertEqual(calls[0][-3:], ["-f", "null", "-"])
        self.assertIn("measured_I=-20.1", calls[1][calls[1].index("-filter_complex") + 1])
        self.assertEqual(result["cut_count"], 2)


class OutputVerificationTest(unittest.TestCase):
    def test_short_encoded_video_preserves_previous_complete_file(self):
        measurement = json.dumps({'input_i': '-20', 'input_tp': '-3', 'input_lra': '5',
                                 'input_thresh': '-30', 'target_offset': '0'})
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory)/'saved.mp4'
            output.write_bytes(b'previous complete file')
            def runner(command, **kwargs):
                if '-c:v' in command:
                    Path(command[-1]).write_bytes(b'short output')
                return SimpleNamespace(returncode=0, stderr=measurement, stdout=json.dumps({
                    'streams': [
                        {'codec_type': 'video', 'nb_frames': '60', 'duration_ts': 15360, 'time_base': '1/15360'},
                        {'codec_type': 'audio', 'codec_name': 'aac', 'profile': 'LC',
                         'sample_rate': '48000', 'time_base': '1/48000'}],
                    'format': {'duration': '1'},
                    'packets': [{'pts': -1024}, {'pts': 0}, {'pts': 1024}]}))
            with patch('backend.render.find_tool', return_value='tool'), self.assertRaisesRegex(RenderError, '영상 프레임'):
                render(RenderPlan('source', str(output),
                    ({'source_start_sec': 0, 'source_end_sec': 2},), frame_rate=60), runner)
            self.assertEqual(output.read_bytes(), b'previous complete file')
            self.assertEqual(list(Path(directory).glob('.aicut-render-*')), [])

    def test_truncated_video_is_not_accepted_just_because_both_streams_exist(self):
        plan = RenderPlan('source', 'output', ({'source_start_sec': 0, 'source_end_sec': 2},), frame_rate=60)
        media = {'streams': [
            {'codec_type': 'video', 'nb_frames': '60', 'time_base': '1/15360', 'duration_ts': 15360},
            {'codec_type': 'audio', 'codec_name': 'aac', 'profile': 'LC', 'sample_rate': '48000', 'time_base': '1/48000'}],
            'format': {'duration': '1'}, 'packets': [{'pts': -1024}, {'pts': 0}, {'pts': 1024}]}
        with patch('backend.render.find_tool', return_value='ffprobe'), self.assertRaisesRegex(RenderError, '영상 프레임'):
            verify_rendered_media(plan, lambda *a, **kw: SimpleNamespace(returncode=0, stdout=json.dumps(media)))

    def test_bad_audio_clock_preserves_existing_output(self):
        measurement = json.dumps({'input_i': '-20', 'input_tp': '-3', 'input_lra': '5',
                                  'input_thresh': '-30', 'target_offset': '0'})
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / 'saved.mp4'
            output.write_bytes(b'previous good video')
            def runner(command, **kwargs):
                if '-c:v' in command:
                    Path(command[-1]).write_bytes(b'encoded but broken clock')
                if '-show_packets' in command:
                    return SimpleNamespace(returncode=0, stdout=json.dumps({
                        'packets': [{'pts': -1024}, {'pts': 0}, {'pts': 1}, {'pts': 113000}]}))
                return SimpleNamespace(returncode=0, stderr=measurement, stdout=json.dumps({
                    'streams': [{'codec_type': 'video'}, {'codec_type': 'audio', 'codec_name': 'aac',
                        'profile': 'LC', 'sample_rate': '48000', 'time_base': '1/48000'}],
                    'format': {'duration': '2'}}))
            with patch('backend.render.find_tool', return_value='tool'), self.assertRaisesRegex(RenderError, '오디오 재생 시간'):
                render(RenderPlan('source', str(output), ({'source_start_sec': 0, 'source_end_sec': 2},), frame_rate=60), runner)
            self.assertEqual(output.read_bytes(), b'previous good video')
            self.assertEqual(list(Path(directory).glob('.aicut-render-*')), [])

    def test_cumulative_frame_rounding_does_not_accumulate_per_cut_error(self):
        from fractions import Fraction
        for fps in (24, 60, 30000/1001):
            cuts = tuple({'source_start_sec': 0, 'source_end_sec': .127} for _ in range(137))
            rate, counts = frame_clock(RenderPlan('in', 'out', cuts, frame_rate=fps))
            total = 0
            for index, count in enumerate(counts, 1):
                total += count
                self.assertLessEqual(abs(Fraction(total, 1)/rate - Fraction(127*index, 1000)), Fraction(1, 2)/rate)

    def test_nonfinite_source_times_and_audio_gain_are_rejected(self):
        for value in (float('nan'), float('inf')):
            with self.subTest(value=value):
                with self.assertRaises(RenderError):
                    build_render_command(RenderPlan('in', 'out', ({'source_start_sec': 0, 'source_end_sec': value},)))
                with self.assertRaises(RenderError):
                    build_render_command(RenderPlan('in', 'out', ({'source_start_sec': 0, 'source_end_sec': 2},),
                                                    audio_mix=({'track_index': 0, 'volume': value},)))

    def test_failed_or_unverified_render_preserves_previous_video(self):
        measurement = json.dumps({'input_i': '-20', 'input_tp': '-3', 'input_lra': '5',
                                  'input_thresh': '-30', 'target_offset': '0'})
        for failure in ('encode', 'verify', 'empty'):
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as directory:
                output = Path(directory)/'saved.mp4'
                output.write_bytes(b'previous good video')
                def runner(command, **kwargs):
                    if '-c:v' in command:
                        if failure != 'empty':
                            Path(command[-1]).write_bytes(b'partial or silent video')
                        return SimpleNamespace(returncode=1 if failure == 'encode' else 0, stderr='encode failed')
                    if '-show_streams' in command or '-show_entries' in command:
                        return SimpleNamespace(returncode=0, stdout=json.dumps({
                            'streams': [{'codec_type': 'video'}], 'format': {'duration': '2'}}))
                    return SimpleNamespace(returncode=0, stderr=measurement)
                with patch('backend.render.find_tool', return_value='tool'), self.assertRaises(RenderError):
                    render(RenderPlan('source', str(output), ({'source_start_sec': 0, 'source_end_sec': 2},), frame_rate=60), runner)
                self.assertEqual(output.read_bytes(), b'previous good video')
                self.assertEqual(list(Path(directory).glob('.aicut-render-*')), [])

    def test_video_without_audio_is_not_success(self):
        with patch('backend.render.find_tool', return_value='ffprobe'):
            with self.assertRaises(RenderError):
                verify_rendered_media(RenderPlan('in','out',()), lambda *a,**kw: SimpleNamespace(returncode=0,stdout=json.dumps({'streams':[{'codec_type':'video'}],'format':{'duration':572.4}})))

    def test_seek_preserves_distant_nonlinear_cut_order(self):
        plan=RenderPlan('source','output',({'source_start_sec':300,'source_end_sec':310}, {'source_start_sec':20,'source_end_sec':29}))
        for cmd in [build_render_command(plan), build_measurement_command(plan,LoudnessTarget())]:
            self.assertEqual([cmd[i+1] for i,x in enumerate(cmd) if x=='-ss'],['300.000000','20.000000'])
            self.assertEqual([cmd[i+1] for i,x in enumerate(cmd) if x=='-t'],['10.000000','9.000000'])
            graph=cmd[cmd.index('-filter_complex')+1]
            self.assertLess(graph.index('trim=start=0.000:end=10.000'),graph.index('trim=start=0.000:end=9.000'))
            self.assertIn('[1:a:0]atrim=start=0.000:end=9.000',graph)
