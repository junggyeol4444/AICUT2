import json
import tempfile
import unittest
from pathlib import Path
from fractions import Fraction
from types import SimpleNamespace
from unittest.mock import patch

from backend.plugin_bridge import InEditorBridge
from backend.pipeline import PipelineManager


class PluginBridgeTest(unittest.TestCase):
    def test_failed_pipeline_is_reported_as_failure_instead_of_completed_editor_job(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory)/'source.mp4'
            source.write_bytes(b'video')
            def fail_probe(_path):
                raise ValueError('원본을 읽을 수 없습니다')
            bridge = InEditorBridge(Path(directory)/'workspace', pipeline_factory=lambda database:
                PipelineManager(database, probe=fail_probe))
            with self.assertRaisesRegex(RuntimeError, '원본을 읽을 수 없습니다'):
                bridge.analyze_selected_media(str(source))

    def test_embedded_bridge_analyzes_manifest_and_exports_editor_timelines(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "selected.mp4"
            source.write_bytes(b"video")
            manifest=json.loads((Path(__file__).parent/'fixtures'/'analysis-manifest.json').read_text(encoding='utf-8'))
            plan={'transitions':[{'cut_index':0,'type':'fade_in','duration_sec':0.2}],
                  'music_cues':[{'path':'chosen.wav','start_sec':19,'end_sec':58,'gain_db':-8,'fade_in_sec':.1,'fade_out_sec':.1}],
                  'sound_effect_cues':[{'path':'effect.wav','start_sec':19.01,'end_sec':19.06,'gain_db':-6,'fade_in_sec':0,'fade_out_sec':0,
                                        'loop':False,'cut_index':1,'asset_duration_sec':0.05}]}
            manifest['episodes'][0].setdefault('metadata',{})['style_edit_plan']=plan
            learning=[{'action':'PLANNED','reason':'학습 참고','effects':[{'kind':'music_ranges','index':0}]}]
            manifest['episodes'][0]['metadata']['learning_effect_application']=learning
            manifest_path=Path(directory)/'manifest.json'
            manifest_path.write_text(json.dumps(manifest),encoding='utf-8')
            selected_output=Path(directory)/'chosen-output'
            selected_output.mkdir()
            bridge = InEditorBridge(
                Path(directory) / "workspace",
                pipeline_factory=lambda database: PipelineManager(
                    database, probe=lambda _path: SimpleNamespace(to_dict=lambda: {
                        "duration_sec": 7200, "width": 1920, "height": 1080, "audio_tracks": 1,
                    }),
                ),
            )
            with patch('backend.plugin_bridge.prepare_editor_music',return_value=[{'path':'prepared.flac'}]) as prepare, \
                    patch('backend.plugin_bridge.prepare_editor_sound_effects',return_value=[{'path':'effect.flac'}]) as effects:
                result = bridge.analyze_selected_media(str(source), manifest_path=str(manifest_path), fps='29.97',
                    options={'render_output_directory':str(selected_output)})
            rate = Fraction(30000, 1001)
            music = prepare.call_args.args[0][0]
            second_cut = result['editor_exports'][0]['frame_cuts'][1]
            self.assertEqual(round(music['start_sec'] * rate), second_cut['output_start_frame'])
            self.assertEqual(round(music['end_sec'] * rate),
                             second_cut['output_start_frame'] + second_cut['frame_count'])
            self.assertTrue(prepare.call_args_list[0].args[1].is_relative_to(selected_output))
            effect = effects.call_args.args[0][0]
            self.assertEqual(round(effect['start_sec'] * rate), second_cut['output_start_frame'])
            self.assertNotEqual(round(plan['sound_effect_cues'][0]['start_sec'] * rate),
                                round(effect['start_sec'] * rate))
            self.assertAlmostEqual(effect['end_sec'] - effect['start_sec'], 0.05)
            self.assertEqual(result['editor_exports'][0]['sound_effect_clips'],[{'path':'effect.flac'}])
        self.assertEqual(result["project"]["status"], "PLANNING")
        self.assertTrue(result["pipeline"]["done"])
        self.assertTrue(result["editor_exports"])
        self.assertEqual(result['editor_exports'][0]['style_edit_plan'],plan)
        self.assertEqual(result['editor_exports'][0]['learning_effect_application'],learning)
        self.assertEqual(result['editor_exports'][0]['music_clips'],[{'path':'prepared.flac'}])
        self.assertTrue(Path(result["editor_exports"][0]["fcpxml"]).name.endswith(".fcpxml"))

    def test_host_registry_is_explicit_about_native_and_interchange_support(self):
        root = Path(__file__).parents[1]
        registry = json.loads((root / "editor_plugins" / "hosts.json").read_text())
        hosts = {item["id"]: item for item in registry["hosts"]}
        self.assertEqual(hosts["davinci_resolve"]["mode"], "embedded_python")
        self.assertEqual(hosts["adobe_premiere_pro"]["mode"], "cep_panel")
        self.assertTrue(all(
            hosts[host]["execution"] == "background_bridge"
            for host in ("davinci_resolve", "blender_vse", "adobe_premiere_pro")
        ))
        self.assertEqual(hosts["capcut"]["mode"], "render_and_caption")
        for host in registry["hosts"]:
            if host.get("adapter"):
                self.assertTrue((root / "editor_plugins" / host["adapter"]).is_file())


if __name__ == "__main__":
    unittest.main()
