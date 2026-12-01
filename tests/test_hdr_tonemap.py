"""HDR (PQ) sources are detected by their colour tags and tone-mapped to SDR."""
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

import numpy as np

from backend.media import probe_media
from backend.pipeline import PipelineManager
from backend.plugin_bridge import InEditorBridge
from backend.render import RenderPlan, build_filter_graph, render


def frame(path, time):
    raw = subprocess.run(['ffmpeg', '-v', 'error', '-ss', str(time), '-i', str(path), '-frames:v', '1',
                          '-f', 'rawvideo', '-pix_fmt', 'rgb24', '-'], capture_output=True, check=True).stdout
    return np.frombuffer(raw, dtype=np.uint8).reshape(180, 320, 3).astype(float)


class HdrPlanTest(unittest.TestCase):
    def test_tone_mapping_runs_before_scaling(self):
        graph, _, _ = build_filter_graph(RenderPlan('/s.mp4', '/o.mp4', ({'source_start_sec': 0, 'source_end_sec': 1},),
                                                    hdr_tonemap=True))
        self.assertLess(graph.index('tonemap=tonemap=hable'), graph.index('scale=1920:1080'))
        plain, _, _ = build_filter_graph(RenderPlan('/s.mp4', '/o.mp4', ({'source_start_sec': 0, 'source_end_sec': 1},)))
        self.assertNotIn('tonemap', plain)

    def test_pipeline_passes_the_source_hdr_flag(self):
        with tempfile.TemporaryDirectory() as root:
            root = Path(root)
            source = root / 'source.mp4'
            source.write_bytes(b'x')
            (root / 'out').mkdir()
            plans = []

            def manager(database):
                return PipelineManager(database, render_episode=lambda plan, **_: plans.append(plan) or {
                    'output_path': plan.output_path}, probe=lambda _: SimpleNamespace(to_dict=lambda: {
                        'duration_sec': 7200, 'audio_tracks': 1, 'frame_rate': 30, 'width': 1920, 'height': 1080,
                        'hdr': True}))
            InEditorBridge(root / 'work', pipeline_factory=manager).analyze_selected_media(
                str(source), fps='30', manifest_path=str(Path(__file__).parent / 'fixtures' / 'analysis-manifest.json'),
                options={'render': True, 'render_output_directory': str(root / 'out')})
            self.assertTrue(plans[-1].hdr_tonemap)


@unittest.skipUnless(shutil.which('ffmpeg') and shutil.which('ffprobe'), 'FFmpeg가 필요합니다.')
class HdrRenderTest(unittest.TestCase):
    def test_pq_source_is_detected_and_tone_mapping_restores_contrast(self):
        with tempfile.TemporaryDirectory() as root:
            root = Path(root)
            hdr, sdr = root / 'hdr.mp4', root / 'sdr.mp4'
            subprocess.run(['ffmpeg', '-v', 'error', '-y', '-f', 'lavfi', '-i', 'testsrc2=s=320x180:r=30:d=3',
                            '-f', 'lavfi', '-i', 'sine=d=3', '-vf',
                            'format=yuv420p,setparams=color_primaries=bt709:color_trc=bt709:colorspace=bt709:range=tv,'
                            'zscale=t=linear:npl=100,format=gbrpf32le,zscale=p=bt2020:t=smpte2084:m=bt2020nc:r=tv:npl=100,'
                            'format=yuv420p10le', '-c:v', 'libx265', '-x265-params',
                            'log-level=error:colorprim=bt2020:transfer=smpte2084:colormatrix=bt2020nc',
                            '-pix_fmt', 'yuv420p10le', '-c:a', 'aac', '-shortest', str(hdr)], check=True)
            subprocess.run(['ffmpeg', '-v', 'error', '-y', '-f', 'lavfi', '-i', 'testsrc2=s=320x180:r=30:d=3',
                            '-c:v', 'libx264', '-pix_fmt', 'yuv420p', str(sdr)], check=True)
            self.assertTrue(probe_media(hdr).hdr)
            self.assertFalse(probe_media(sdr).hdr)
            reference = frame(sdr, 1.5)
            results = {}
            for mapped in (False, True):
                output = root / f'out-{mapped}.mp4'
                render(RenderPlan(str(hdr), str(output), ({'source_start_sec': 1.0, 'source_end_sec': 2.0},),
                                  width=320, height=180, frame_rate=30, hdr_tonemap=mapped))
                picture = frame(output, 0.5)
                results[mapped] = (np.abs(picture - reference).mean(), picture.std())
            # PQ values shown as SDR look washed out; tone mapping brings colours and contrast back closer.
            self.assertLess(results[True][0], results[False][0] * 0.75)
            self.assertGreater(results[True][1], results[False][1] * 1.5)


if __name__ == '__main__':
    unittest.main()
