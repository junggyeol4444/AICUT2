"""Shorts episodes render as portrait videos with the run's layout and measured focus."""
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from backend.pipeline import PipelineManager
from backend.plugin_bridge import InEditorBridge

FIXTURE = Path(__file__).parent / 'fixtures' / 'analysis-manifest.json'


class ShortsRenderPipelineTest(unittest.TestCase):
    def run_bridge(self, target_type, options):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        root = Path(root.name)
        source = root / 'source.mp4'
        source.write_bytes(b'source')
        manifest = json.loads(FIXTURE.read_text(encoding='utf-8'))
        for episode in manifest['episodes']:
            episode['target_type'] = target_type
        manifest_path = root / 'manifest.json'
        manifest_path.write_text(json.dumps(manifest, ensure_ascii=False), encoding='utf-8')
        (root / 'out').mkdir()
        plans, framing_calls = [], []

        def render(plan, **_):
            plans.append(plan)
            return {'output_path': plan.output_path}

        def framing(command, video, timeline, output, runner):
            framing_calls.append([cut['source_start_sec'] for cut in timeline])
            return {'focus': {'0': {'x': 0.75, 'y': 0.4, 'basis': 'person_detection'}}, 'measured_cuts': 1,
                    'cuts_with_person': 1}

        def manager(database):
            return PipelineManager(database, render_episode=render, probe=lambda _: SimpleNamespace(to_dict=lambda: {
                'duration_sec': 7200, 'audio_tracks': 1, 'frame_rate': 30, 'width': 1920, 'height': 1080}))
        bridge = InEditorBridge(root / 'work', pipeline_factory=manager)
        with patch('backend.pipeline.measure_framing', side_effect=framing):
            bridge.analyze_selected_media(str(source), fps='30', manifest_path=str(manifest_path),
                                          options={'render': True, 'render_output_directory': str(root / 'out'),
                                                   **options})
        return plans, framing_calls

    def test_shorts_are_portrait_and_use_measured_focus(self):
        plans, calls = self.run_bridge('SHORTS', {
            'framing_executable': ['python', 'framing_worker.py'], 'shorts_vertical_mode': 'split_facecam',
            'shorts_facecam_region': {'x': 0, 'y': 0, 'width': .25, 'height': .25}})
        self.assertEqual(len(calls), 1)
        plan = plans[-1]
        self.assertEqual((plan.width, plan.height), (1080, 1920))
        self.assertEqual(plan.vertical_mode, 'split_facecam')
        self.assertEqual(plan.facecam_region, {'x': 0, 'y': 0, 'width': .25, 'height': .25})
        self.assertEqual(plan.cuts[0]['visual_effect']['focus']['x'], 0.75)

    def test_long_form_keeps_the_render_size_and_runs_without_framing(self):
        plans, calls = self.run_bridge('LONG', {'shorts_vertical_mode': 'blur_fill'})
        self.assertEqual(calls, [])
        self.assertEqual((plans[-1].width, plans[-1].height), (1920, 1080))
        self.assertEqual(plans[-1].vertical_mode, 'auto')


if __name__ == '__main__':
    unittest.main()
