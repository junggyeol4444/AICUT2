import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from backend.editing_styles import validate_style
from backend.editor_export import EditorExportError, export_editor_bundle
from backend.local_ai import apply_editing_style
from backend.render import RenderError, RenderPlan, build_filter_graph, build_render_command, render
from backend.subtitles import build_output_cues, write_ass_subtitles
from backend.timeline_clock import cut_frame_clock
from backend.visual_effects import (VisualEffectError, atempo_chain, color_filter, derive_color_grade,
                                    frame_statistics, output_span, validate_visual_effect)


class VisualEffectValidationTest(unittest.TestCase):
    def test_effects_are_explicit_and_bounded(self):
        self.assertEqual(validate_visual_effect(None), {})
        self.assertEqual(validate_visual_effect({'type': 'zoom', 'ratio': 1.2}), {'type': 'zoom', 'ratio': 1.2})
        self.assertEqual(validate_visual_effect({'playback_rate': 1}), {})
        self.assertEqual(validate_visual_effect({'playback_rate': .5, 'replay': True}),
                         {'type': 'effects', 'playback_rate': .5, 'replay': True})
        for bad in [{'playback_rate': .1}, {'playback_rate': float('nan')}, {'color': {'contrast': 5}},
                    {'color': {'hue': 1}}, {'type': 'blur'}, {'ratio': 1.2}, {'overlays': [{'path': 'a.gif'}]},
                    {'overlays': [{'path': 'missing.png', 'x': 0, 'y': 0, 'width_ratio': .2}]}, {'unknown': 1}]:
            with self.subTest(bad=bad), self.assertRaises(VisualEffectError):
                validate_visual_effect(bad)

    def test_rate_changes_output_clock_and_chained_tempo(self):
        cuts = [{'source_start_sec': 0, 'source_end_sec': 2, 'visual_effect': {'playback_rate': .5}},
                {'source_start_sec': 5, 'source_end_sec': 7, 'visual_effect': {'playback_rate': 2}}]
        self.assertEqual([output_span(c) for c in cuts], [4, 1])
        self.assertEqual(cut_frame_clock(cuts, 30)[1], [120, 30])
        self.assertEqual(atempo_chain(.25), 'atempo=0.5,atempo=0.5')
        self.assertEqual(atempo_chain(2), 'atempo=2')
        self.assertEqual(color_filter({'saturation': 0}), 'eq=brightness=0:contrast=1:saturation=0:gamma=1')

    def test_color_grade_estimate_requires_varied_pairs_and_reports_spread(self):
        def stats(mean, std, sat):
            return {'luma_mean': mean, 'luma_std': std, 'saturation_mean': sat}
        estimate = derive_color_grade([(stats(.4, .1, .2), stats(.5, .12, .3)), (stats(.6, .2, .4), stats(.74, .24, .6))])
        self.assertAlmostEqual(estimate['color']['contrast'], 1.2)
        self.assertAlmostEqual(estimate['color']['saturation'], 1.5)
        self.assertAlmostEqual(estimate['color']['brightness'], .12, places=3)
        self.assertIn('spread', estimate)
        with self.assertRaises(VisualEffectError):
            derive_color_grade([(stats(.4, .1, .2), stats(.5, .1, .3))])


class VisualEffectRenderTest(unittest.TestCase):
    def test_overlay_inputs_follow_music_and_graph_composites_before_frame_clock(self):
        with tempfile.TemporaryDirectory() as root:
            logo = Path(root) / 'logo.png'
            Image.new('RGBA', (8, 8), (255, 0, 0, 255)).save(logo)
            music = Path(root) / 'music.wav'
            music.write_bytes(b'RIFF')
            cuts = ({'source_start_sec': 0, 'source_end_sec': 1, 'visual_effect': {
                'type': 'effects', 'overlays': [{'path': str(logo), 'x': 1, 'y': 0, 'width_ratio': .1}]}},)
            plan = RenderPlan('in.mp4', 'out.mp4', cuts, frame_rate=10, music_cues=(
                {'path': str(music), 'start_sec': 0, 'end_sec': 1, 'gain_db': 0},))
            command = build_render_command(plan)
            self.assertEqual(command[command.index(str(logo.resolve())) - 3:command.index(str(logo.resolve()))],
                             ['-loop', '1', '-i'])
            self.assertLess(command.index(str(music.resolve())), command.index(str(logo.resolve())))
            graph = command[command.index('-filter_complex') + 1]
            self.assertIn('[2:v:0]format=rgba', graph)
            self.assertLess(graph.index('overlay=x='), graph.index('fps=fps=10'))
            missing = RenderPlan('in.mp4', 'out.mp4', ({'source_start_sec': 0, 'source_end_sec': 1,
                'visual_effect': {'overlays': [{'path': str(Path(root) / 'gone.png'), 'x': 0, 'y': 0, 'width_ratio': .1}]}},))
            with self.assertRaises(RenderError):
                build_filter_graph(missing)

    @unittest.skipUnless(shutil.which('ffmpeg') and shutil.which('ffprobe'), 'FFmpeg가 필요합니다.')
    def test_real_render_applies_speed_grade_and_overlay(self):
        with tempfile.TemporaryDirectory() as root:
            root = Path(root)
            source, output, logo = root / 's.mp4', root / 'o.mp4', root / 'logo.png'
            subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'testsrc=s=320x180:r=30:d=6', '-f', 'lavfi',
                            '-i', 'sine=f=440:r=48000:d=6', '-c:v', 'libx264', '-preset', 'ultrafast', '-c:a', 'aac',
                            str(source)], check=True)
            Image.new('RGBA', (40, 20), (255, 0, 0, 255)).save(logo)
            cuts = ({'source_start_sec': 0, 'source_end_sec': 2, 'visual_effect': {'playback_rate': .5, 'replay': True}},
                    {'source_start_sec': 2, 'source_end_sec': 4, 'visual_effect': {
                        'type': 'zoom', 'ratio': 1.2, 'color': {'saturation': 0},
                        'overlays': [{'path': str(logo), 'x': 1, 'y': 0, 'width_ratio': .25, 'start_sec': .5}]}},
                    {'source_start_sec': 4, 'source_end_sec': 6, 'visual_effect': {'playback_rate': 2}})
            render(RenderPlan(str(source), str(output), cuts, width=320, height=180, frame_rate=30))
            probe = json.loads(subprocess.run(['ffprobe', '-v', 'error', '-count_frames', '-show_entries',
                                               'stream=codec_type,nb_read_frames', '-of', 'json', str(output)],
                                              capture_output=True, check=True).stdout)
            video = next(s for s in probe['streams'] if s['codec_type'] == 'video')
            self.assertEqual(int(video['nb_read_frames']), 7 * 30)
            frame = root / 'f.png'
            subprocess.run(['ffmpeg', '-v', 'error', '-ss', '4.8', '-i', str(output), '-frames:v', '1', str(frame)], check=True)
            with Image.open(frame) as image:
                red, green, blue = image.convert('RGB').getpixel((300, 5))
                self.assertGreater(red, 200)
                self.assertLess(green, 80)
                center = image.convert('RGB').getpixel((100, 100))
                self.assertLess(max(center) - min(center), 12)


class SpeedAwareTimelineTest(unittest.TestCase):
    def test_subtitles_follow_the_slowed_playback(self):
        cuts = [{'sequence_order': 1, 'source_start_sec': 10, 'source_end_sec': 12, 'visual_effect': {'playback_rate': .5}},
                {'sequence_order': 2, 'source_start_sec': 20, 'source_end_sec': 21}]
        transcript = [{'start_sec': 11, 'end_sec': 11.5, 'text': '느리게'}, {'start_sec': 20.2, 'end_sec': 20.4, 'text': '보통'}]
        cues, total = build_output_cues(cuts, transcript)
        self.assertEqual(total, 5)
        for cue, expected in zip(cues, [(2.0, 3.0), (4.2, 4.4)], strict=True):
            self.assertAlmostEqual(cue['start_sec'], expected[0])
            self.assertAlmostEqual(cue['end_sec'], expected[1])
        cues, total = build_output_cues(cuts, transcript, frame_rate=10)
        self.assertEqual(total, 5)

    def test_ass_pop_and_slide_continue_across_a_growing_phrase(self):
        cues = [{'start_sec': 0, 'end_sec': .1, 'text': '안녕', 'layout_text': '안녕하세요', 'cut_id': 1},
                {'start_sec': .1, 'end_sec': 1, 'text': '안녕하세요', 'layout_text': '안녕하세요', 'cut_id': 1}]
        style = {'font_name': 'F', 'font_size': 40, 'primary_color': '&H00FFFFFF', 'outline_color': '&H00000000',
                 'margin_v': 40, 'animation': 'pop', 'animation_ms': 300, 'pop_scale_percent': 60}
        with tempfile.TemporaryDirectory() as root:
            text = Path(write_ass_subtitles(cues, style, Path(root) / 'a.ass', 2)).read_text(encoding='utf-8-sig')
            self.assertIn(r'{\fscx60\fscy60\t(0,300,\fscx100\fscy100)}안녕', text)
            self.assertIn(r'{\fscx73.33\fscy73.33\t(0,200,\fscx100\fscy100)}안녕하세요', text)
            with self.assertRaises(Exception):
                write_ass_subtitles(cues, {**style, 'animation': 'slide_up', 'slide_px': 20}, Path(root) / 'b.ass', 2)
            slide = {**style, 'animation': 'slide_up', 'slide_px': 30, 'position_x': 960, 'position_y': 900}
            text = Path(write_ass_subtitles(cues, slide, Path(root) / 'c.ass', 2)).read_text(encoding='utf-8-sig')
            self.assertIn(r'{\move(960,930,960,900,0,300)}', text)
            self.assertNotIn(r'\pos(', text)

    def test_editor_export_carries_speed_in_fcpxml_edl_and_csv(self):
        import csv
        import xml.etree.ElementTree as ET
        from fractions import Fraction
        with tempfile.TemporaryDirectory() as root:
            source = Path(root) / 'source.mp4'
            source.write_bytes(b'')
            result = export_editor_bundle(str(source), [
                {'source_start_sec': 1, 'source_end_sec': 3, 'visual_effect': {'playback_rate': .5}},
                {'source_start_sec': 10, 'source_end_sec': 12}], root, fps=30)
            self.assertEqual(result['frame_cuts'][0], {'source_start_frame': 30, 'source_end_frame': 90,
                                                       'output_start_frame': 0, 'frame_count': 120, 'playback_rate': .5})
            self.assertEqual((result['duration_sec'], result['retimed_cut_count']), (6.0, 1))
            clip = ET.parse(result['fcpxml']).getroot().find('.//asset-clip')
            seconds = lambda text: Fraction(text[:-1])
            points = [(seconds(p.get('time')), seconds(p.get('value'))) for p in clip.find('timeMap')]
            self.assertEqual(points, [(2, 1), (6, 3)])
            self.assertEqual(seconds(clip.get('start')), 2)
            self.assertEqual(seconds(clip.get('duration')), 4)
            second = ET.parse(result['fcpxml']).getroot().findall('.//asset-clip')[1]
            self.assertEqual((second.get('start'), second.find('timeMap')), ('300/30s', None))
            edl = Path(result['edl']).read_text(encoding='utf-8').splitlines()
            self.assertIn('001  AX       V     C        00:00:01:00 00:00:05:00 00:00:00:00 00:00:04:00', edl)
            self.assertIn('M2   AX       015.0                00:00:01:00', edl)
            with open(result['csv'], encoding='utf-8-sig') as stream:
                rows = list(csv.DictReader(stream))
            self.assertEqual([(r['playback_rate'], r['output_duration_sec']) for r in rows], [('0.5', '4.0'), ('1.0', '2.0')])

    def test_resolve_csv_import_uses_the_fcpxml_for_speed_changes(self):
        from backend.resolve_import import import_csv
        with tempfile.TemporaryDirectory() as root:
            source = Path(root) / 'source.mp4'
            source.write_bytes(b'')
            result = export_editor_bundle(str(source), [
                {'source_start_sec': 1, 'source_end_sec': 3, 'visual_effect': {'playback_rate': .5}},
                {'source_start_sec': 10, 'source_end_sec': 12}], root, fps=30)
            calls = []
            class Item:
                def __init__(self, frames): self.frames = frames
                def GetDuration(self): return self.frames
            class Timeline:
                def __init__(self, frames): self.frames = frames
                def GetItemListInTrack(self, kind, track): return [Item(f) for f in self.frames]
            class Pool:
                frames = [120, 60]
                def ImportMedia(self, paths): raise AssertionError('speed path imports the timeline file')
                def ImportTimelineFromFile(self, path, options):
                    calls.append(path)
                    return Timeline(self.frames)
            pool = Pool()
            class Project:
                def GetMediaPool(self): return pool
                def GetSetting(self, key): return '30'
                def SetCurrentTimeline(self, timeline): return True
            resolve = type('R', (), {'GetProjectManager': lambda self: type('M', (), {
                'GetCurrentProject': lambda self: Project()})()})()
            imported = import_csv(resolve, result['csv'])
            self.assertEqual((imported['retimed'], imported['frames'], calls), (True, 180, [result['fcpxml']]))
            pool.frames = [60, 60]
            with self.assertRaisesRegex(RuntimeError, '재생 속도'):
                import_csv(resolve, result['csv'])


class PictureEffectPlanningTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.logo = Path(folder.name) / 'logo.png'
        Image.new('RGBA', (8, 8)).save(self.logo)
        self.settings = {'color_grade': {'saturation': 1.3}, 'playback_rate': .5,
                         'overlays': [{'name': '강조 스티커', 'description': '놀라는 반응', 'path': str(self.logo),
                                       'x': 1, 'y': 0, 'width_ratio': .2, 'opacity': 1}],
                         'sound_effects': []}

    def plan(self, answer):
        cuts = [{'source_start_sec': 0, 'source_end_sec': 2, 'pacing_mode': 'KEEP'},
                {'source_start_sec': 5, 'source_end_sec': 6, 'pacing_mode': 'KEEP'},
                {'source_start_sec': 1, 'source_end_sec': 2, 'pacing_mode': 'KEEP'}]
        episode = {'timeline': cuts, 'metadata': {}}
        with patch('backend.local_ai.chat', return_value=answer) as model:
            apply_editing_style('model', {'episodes': [episode]}, [{'start_sec': 1, 'end_sec': 1.5, 'text': '와'}],
                                {'render_settings': self.settings}, frame_rate=10)
        return episode, model

    def base(self, **changes):
        return {'music_ranges': [], 'fade_in_cuts': [], 'fade_out_cuts': [], 'zoom_cuts': [],
                'color_cuts': [], 'slow_motion_cuts': [], 'overlay_placements': [], **changes}

    def test_planner_applies_only_user_configured_picture_options(self):
        episode, model = self.plan(self.base(color_cuts=[1], slow_motion_cuts=[
            {'cut_index': 2, 'replay': True, 'reason': '앞의 반응을 다시 보여 줌'}],
            overlay_placements=[{'asset_index': 0, 'cut_index': 2, 'reason': '놀라는 반응'}]))
        schema = model.call_args.kwargs['schema']
        self.assertTrue({'color_cuts', 'slow_motion_cuts', 'overlay_placements'} <= set(schema['required']))
        offered = model.call_args.args[2]['available_settings']
        self.assertNotIn('path', json.dumps(offered.get('overlays')))
        cuts = episode['timeline']
        self.assertEqual(cuts[1]['visual_effect']['color'], {'saturation': 1.3})
        self.assertEqual(cuts[2]['visual_effect']['playback_rate'], .5)
        self.assertTrue(cuts[2]['visual_effect']['replay'])
        self.assertEqual(cuts[2]['visual_effect']['overlays'][0]['path'], str(self.logo))
        self.assertNotIn('visual_effect', cuts[0])
        plan = episode['metadata']['style_edit_plan']['picture_effects']
        self.assertEqual([item['cut_index'] for item in plan], [1, 2])
        self.assertEqual(cut_frame_clock(cuts, 10)[1], [20, 10, 20])

    def test_replay_requires_an_earlier_occurrence_and_offers_are_not_exceeded(self):
        with self.assertRaisesRegex(ValueError, '리플레이'):
            self.plan(self.base(slow_motion_cuts=[{'cut_index': 1, 'replay': True, 'reason': '처음 등장'}]))
        self.settings = {'color_grade': {'saturation': 1.3}}
        with self.assertRaisesRegex(ValueError, '없는 화면 효과'):
            self.plan({'music_ranges': [], 'fade_in_cuts': [], 'fade_out_cuts': [], 'zoom_cuts': [], 'color_cuts': [],
                       'slow_motion_cuts': [{'cut_index': 0, 'replay': False, 'reason': 'x'}]})

    def test_style_settings_validate_assets_and_speed(self):
        base = {'name': 'n', 'category': 'c', 'rules': {}}
        valid = validate_style({**base, 'render_settings': self.settings})
        self.assertEqual(valid['render_settings']['overlays'][0]['opacity'], 1.0)
        for bad in [{'playback_rate': 1}, {'playback_rate': 2}, {'color_grade': {'saturation': 9}},
                    {'overlays': [{**self.settings['overlays'][0], 'name': ''}]}]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                validate_style({**base, 'render_settings': bad})


if __name__ == '__main__':
    unittest.main()
