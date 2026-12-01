"""Cross transitions (dissolve, wipe) rendered with real FFmpeg.

The source is black for its first 5 seconds and white afterwards. Two cuts are
taken from each half, so every blended frame in the output can only come from
the transition handles. The output keeps the same length as a hard cut.
"""
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import numpy as np

from backend.render import RenderError, RenderPlan, build_filter_graph, render, source_inputs, transition_layout
from backend.visual_effects import VisualEffectError, validate_cross_transitions

FPS = 30


def make_source(path):
    subprocess.run(['ffmpeg', '-v', 'error', '-y',
                    '-f', 'lavfi', '-i', f'color=c=black:s=160x90:r={FPS}:d=5',
                    '-f', 'lavfi', '-i', f'color=c=white:s=160x90:r={FPS}:d=5',
                    '-f', 'lavfi', '-i', 'sine=frequency=1000:sample_rate=48000:duration=10',
                    '-filter_complex', '[0:v][1:v]concat=n=2:v=1:a=0[v]',
                    '-map', '[v]', '-map', '2:a', '-c:v', 'libx264', '-preset', 'ultrafast', '-pix_fmt', 'yuv420p',
                    '-c:a', 'aac', str(path)], check=True)


def frame_luma(path):
    raw = subprocess.run(['ffmpeg', '-v', 'error', '-i', str(path), '-f', 'rawvideo', '-pix_fmt', 'gray', '-'],
                         capture_output=True, check=True).stdout
    frames = np.frombuffer(raw, dtype=np.uint8).reshape(-1, 90, 160).astype(np.float64)
    return frames


def plan(source, output, kind, duration=1.0):
    cuts = ({'source_start_sec': 1.0, 'source_end_sec': 3.0}, {'source_start_sec': 6.0, 'source_end_sec': 8.0})
    return RenderPlan(str(source), str(output), cuts, width=160, height=90, frame_rate=FPS,
                      cross_transitions=({'after_cut': 0, 'type': kind, 'duration_sec': duration},))


class CrossTransitionPlanTest(unittest.TestCase):
    def test_handles_keep_output_length_and_extend_inputs(self):
        current = plan('/source.mp4', '/out.mp4', 'cross_dissolve')
        layout = transition_layout(current)
        self.assertEqual((layout['pre'], layout['post']), ([0, 15], [15, 0]))
        inputs = source_inputs(current)
        self.assertEqual(inputs[inputs.index('-ss') + 1], '1.000000')
        self.assertEqual(inputs[inputs.index('-t') + 1], '2.500000')
        second = inputs[inputs.index('-ss', inputs.index('-i')) + 1]
        self.assertEqual(second, '5.500000')
        graph, _, _ = build_filter_graph(current, independent_inputs=True)
        self.assertIn('xfade=transition=fade:duration=1.000000000:offset=1.500000000', graph)
        self.assertIn('concat=n=2:v=0:a=1', graph)
        # Audio keeps each cut's own boundaries: the second input skips its handle.
        self.assertIn('[1:a:0]atrim=start=0.500:end=2.500', graph)

    def test_missing_source_handles_and_overlong_transitions_are_rejected(self):
        early = RenderPlan('/s.mp4', '/o.mp4', ({'source_start_sec': 0.0, 'source_end_sec': 2.0},
                                                {'source_start_sec': 0.1, 'source_end_sec': 2.0}),
                           frame_rate=FPS, cross_transitions=({'after_cut': 0, 'type': 'wipe_left', 'duration_sec': 1.0},))
        with self.assertRaises(RenderError):
            transition_layout(early)
        late = RenderPlan('/s.mp4', '/o.mp4', ({'source_start_sec': 1.0, 'source_end_sec': 9.8},
                                               {'source_start_sec': 2.0, 'source_end_sec': 3.0}),
                          frame_rate=FPS, source_duration_sec=10.0,
                          cross_transitions=({'after_cut': 0, 'type': 'cross_dissolve', 'duration_sec': 1.0},))
        with self.assertRaises(RenderError):
            transition_layout(late)
        short = RenderPlan('/s.mp4', '/o.mp4', ({'source_start_sec': 1.0, 'source_end_sec': 1.2},
                                                {'source_start_sec': 3.0, 'source_end_sec': 5.0}),
                           frame_rate=FPS, cross_transitions=({'after_cut': 0, 'type': 'cross_dissolve', 'duration_sec': 1.0},))
        with self.assertRaises(RenderError):
            transition_layout(short)
        for bad in ([{'after_cut': 1, 'type': 'cross_dissolve', 'duration_sec': 1}],
                    [{'after_cut': 0, 'type': 'spin', 'duration_sec': 1}],
                    [{'after_cut': 0, 'type': 'cross_dissolve', 'duration_sec': 9}]):
            with self.assertRaises(VisualEffectError):
                validate_cross_transitions(bad, 2)


@unittest.skipUnless(shutil.which('ffmpeg') and shutil.which('ffprobe'), 'FFmpeg가 필요합니다.')
class CrossTransitionRenderTest(unittest.TestCase):
    def render_kind(self, kind):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        source, output = root / 'source.mp4', root / 'out.mp4'
        make_source(source)
        result = render(plan(source, output, kind))
        return frame_luma(output), result, output

    def test_dissolve_blends_only_inside_the_transition_and_keeps_length(self):
        frames, result, output = self.render_kind('cross_dissolve')
        self.assertEqual(len(frames), 120)
        means = frames.mean(axis=(1, 2))
        self.assertTrue(np.all(means[:45] < 30), means[:45])
        self.assertTrue(np.all(means[76:] > 225), means[76:])
        ramp = means[45:76]
        self.assertTrue(np.all(np.diff(ramp) > -1), ramp)
        self.assertTrue(60 < means[60] < 190, means[60])
        duration = float(json.loads(subprocess.run(
            ['ffprobe', '-v', 'error', '-show_entries', 'format=duration', '-of', 'json', str(output)],
            capture_output=True, text=True, check=True).stdout)['format']['duration'])
        self.assertAlmostEqual(duration, 4.0, delta=0.05)

    def test_wipe_splits_the_picture_spatially(self):
        frames, _, _ = self.render_kind('wipe_left')
        self.assertEqual(len(frames), 120)
        middle = frames[60]
        left, right = middle[:, :40].mean(), middle[:, -40:].mean()
        # A wipe shows both shots at full strength in different areas, not a blend.
        self.assertGreater(abs(left - right), 150)


if __name__ == '__main__':
    unittest.main()


@unittest.skipUnless(shutil.which('ffmpeg') and shutil.which('ffprobe'), 'FFmpeg가 필요합니다.')
class PlannedTransitionTest(unittest.TestCase):
    def setUp(self):
        self.cuts = [{'cut_id': 'a', 'sequence_order': 1, 'source_start_sec': 1.0, 'source_end_sec': 3.0, 'pacing_mode': 'KEEP'},
                     {'cut_id': 'b', 'sequence_order': 2, 'source_start_sec': 6.0, 'source_end_sec': 8.0, 'pacing_mode': 'KEEP'},
                     {'cut_id': 'c', 'sequence_order': 3, 'source_start_sec': 0.0, 'source_end_sec': 1.0, 'pacing_mode': 'KEEP'}]
        self.transcript = [{'start_sec': 1.2, 'end_sec': 2.0, 'text': '밤 장면'},
                           {'start_sec': 6.5, 'end_sec': 7.0, 'text': '낮 장면'}]
        self.style = {'render_settings': {'cross_transition': {'type': 'cross_dissolve', 'duration_sec': 1.0}}}

    def plan(self, decision, duration=10.0):
        from unittest.mock import patch
        from backend.local_ai import apply_editing_style
        episode = {'timeline': [dict(cut) for cut in self.cuts], 'metadata': {}}
        seen = {}

        def chat(_model, _instruction, data, **kwargs):
            seen['offered'] = data['available_settings'].get('cross_transition_candidate_boundaries')
            seen['schema'] = kwargs['schema']['properties']['cross_transitions']
            return decision
        with patch('backend.local_ai.chat', side_effect=chat):
            apply_editing_style('model', {'episodes': [episode]}, self.transcript, self.style,
                                frame_rate=FPS, source_duration=duration)
        return episode, seen

    def test_planner_offers_only_boundaries_with_source_handles_and_render_uses_them(self):
        decision = {'music_ranges': [], 'fade_in_cuts': [], 'fade_out_cuts': [], 'zoom_cuts': [],
                    'cross_transitions': [{'after_cut': 0, 'reason': '밤에서 낮으로 시간이 바뀜'}]}
        episode, seen = self.plan(decision)
        # Cut c starts at source 0 s: no source before it, so boundary 1 is not offered.
        self.assertEqual(seen['offered'], [0])
        transitions = episode['metadata']['style_edit_plan']['cross_transitions']
        self.assertEqual(transitions, [{'after_cut': 0, 'type': 'cross_dissolve', 'duration_sec': 1.0,
                                        'reason': '밤에서 낮으로 시간이 바뀜'}])
        with tempfile.TemporaryDirectory() as root:
            root = Path(root)
            source, output = root / 'source.mp4', root / 'out.mp4'
            make_source(source)
            render(RenderPlan(str(source), str(output), tuple(episode['timeline']), width=160, height=90,
                              frame_rate=FPS, cross_transitions=tuple(transitions), source_duration_sec=10.0))
            means = frame_luma(output).mean(axis=(1, 2))
            self.assertEqual(len(means), 150)
            self.assertTrue(30 < means[60] < 225, means[60])

    def test_unoffered_boundaries_and_fade_conflicts_are_rejected(self):
        base = {'music_ranges': [], 'fade_in_cuts': [], 'fade_out_cuts': [], 'zoom_cuts': []}
        with self.assertRaises(ValueError):
            self.plan({**base, 'cross_transitions': [{'after_cut': 1, 'reason': '장면 전환'}]})
        self.style['render_settings']['transition_sec'] = 0.2
        with self.assertRaises(ValueError):
            self.plan({**base, 'fade_out_cuts': [0], 'cross_transitions': [{'after_cut': 0, 'reason': '전환'}]})


class EditorExportTransitionTest(unittest.TestCase):
    def test_transitions_are_written_as_notes_without_changing_cuts(self):
        import csv
        import xml.etree.ElementTree as ET
        from backend.editor_export import export_editor_bundle
        with tempfile.TemporaryDirectory() as root:
            root = Path(root)
            source = root / 'source.mp4'
            source.write_bytes(b'x')
            cuts = [{'cut_id': 'a', 'source_start_sec': 1.0, 'source_end_sec': 3.0},
                    {'cut_id': 'b', 'source_start_sec': 6.0, 'source_end_sec': 8.0}]
            plain = export_editor_bundle(str(source), cuts, root / 'plain', fps=30)
            result = export_editor_bundle(str(source), cuts, root / 'with', fps=30, cross_transitions=[
                {'after_cut': 0, 'type': 'cross_dissolve', 'duration_sec': 1.0, 'reason': '전환'}])
            self.assertEqual(plain['frame_cuts'], result['frame_cuts'])
            self.assertEqual(result['transitions'][0]['frames'], 30)
            markers = ET.parse(result['fcpxml']).getroot().findall('.//asset-clip/marker')
            self.assertEqual(len(markers), 1)
            # Clip a covers source 1–3 s; the transition starts 15 frames (0.5 s) before its end.
            self.assertEqual(markers[0].get('start'), '5/2s')
            self.assertIn('디졸브', markers[0].get('value'))
            edl = Path(result['edl']).read_text(encoding='utf-8')
            self.assertIn('* AICUT TRANSITION TO NEXT: CROSS_DISSOLVE 30 FRAMES CENTERED', edl)
            rows = list(csv.DictReader(Path(result['csv']).open(encoding='utf-8-sig')))
            self.assertEqual((rows[0]['transition_to_next'], rows[0]['transition_sec']), ('디졸브(교차 페이드)', '1.0'))
            self.assertEqual(rows[1]['transition_to_next'], '')


@unittest.skipUnless(shutil.which('ffmpeg') and shutil.which('ffprobe'), 'FFmpeg가 필요합니다.')
class LearnTransitionTest(unittest.TestCase):
    """Render known transitions from a textured source, then measure them back."""

    def test_measures_dissolves_and_wipes_but_not_cuts_or_slides(self):
        from backend.paired_cross_transitions import measure_cross_transitions
        with tempfile.TemporaryDirectory() as root:
            root = Path(root)
            source = root / 'source.mp4'
            subprocess.run(['ffmpeg', '-v', 'error', '-y', '-f', 'lavfi', '-i', f'testsrc2=s=320x180:r={FPS}:d=5',
                            '-f', 'lavfi', '-i', f'mandelbrot=s=320x180:r={FPS}', '-f', 'lavfi', '-i', 'sine=d=10',
                            '-filter_complex', '[1:v]trim=duration=5,setpts=PTS-STARTPTS[m];[0:v][m]concat=n=2:v=1:a=0[v]',
                            '-map', '[v]', '-map', '2:a', '-c:v', 'libx264', '-preset', 'ultrafast', '-pix_fmt', 'yuv420p',
                            '-c:a', 'aac', str(source)], check=True)
            cuts = ({'source_start_sec': 1.0, 'source_end_sec': 3.0}, {'source_start_sec': 6.0, 'source_end_sec': 8.0})
            matches = [{'output_start_sec': .2, 'output_end_sec': 1.0, 'source_start_sec': 1.2, 'source_end_sec': 2.0},
                       {'output_start_sec': 2.5, 'output_end_sec': 3.0, 'source_start_sec': 6.5, 'source_end_sec': 7.0}]
            found = {}
            for kind in (None, 'cross_dissolve', 'wipe_up', 'slide_left'):
                output = root / f'{kind}.mp4'
                render(RenderPlan(str(source), str(output), cuts, width=320, height=180, frame_rate=FPS,
                                  cross_transitions=(({'after_cut': 0, 'type': kind, 'duration_sec': .6},) if kind else ())))
                observations, coverage = measure_cross_transitions({
                    'ffmpeg': shutil.which('ffmpeg'), 'output': str(output), 'source': str(source),
                    'matches': matches, 'output_frame_rate': FPS})
                self.assertEqual(coverage['examined_junctions'], 1)
                found[kind] = observations
            self.assertEqual(found[None], [])
            self.assertEqual(found['slide_left'], [])
            for kind in ('cross_dissolve', 'wipe_up'):
                self.assertEqual(len(found[kind]), 1)
                measured = found[kind][0]
                self.assertEqual(measured['parameters']['transition_type'], kind)
                self.assertAlmostEqual(measured['parameters']['duration_sec'], .6, delta=.05)
                self.assertAlmostEqual(measured['start_sec'], 1.7, delta=.05)
                self.assertEqual(measured['basis'], 'paired_cross_samples')
