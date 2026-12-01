import importlib.util
import os
import sys
import unittest
from fractions import Fraction
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch


class BlenderSceneClockTests(unittest.TestCase):
    def test_analyze_operator_passes_scene_clock_without_rounding(self):
        root = Path(__file__).resolve().parents[1]
        spec = importlib.util.spec_from_file_location(
            "aicut_blender", root / "editor_plugins" / "blender" / "aicut_blender.py",
        )
        addon = importlib.util.module_from_spec(spec)
        host = SimpleNamespace(types=SimpleNamespace(Operator=object),
                               path=SimpleNamespace(abspath=lambda path: path))
        with patch.dict(sys.modules, bpy=host), patch.object(sys, "path", list(sys.path)):
            spec.loader.exec_module(addon)
        operator = addon.AICUT_OT_analyze_selected()
        operator.report = Mock()
        launch = Mock(return_value={"job_id": "job", "pid": 123})
        render = SimpleNamespace(fps=30, fps_base=1.0)
        context = SimpleNamespace(selected_sequences=[SimpleNamespace(filepath="video.mkv")],
                                  scene=SimpleNamespace(render=render))
        with patch.dict(os.environ, AICUT_ROOT=str(root)), patch.object(addon, "launch_editor_job", launch):
            for nominal, base, expected in (
                (24, 1.001, Fraction(24000, 1001)),
                (30, 1.0010000467300415, Fraction(30000, 1001)),
                (60, 1.0010000467300415, Fraction(60000, 1001)),
                (30, 1.0, Fraction(30)),
            ):
                with self.subTest(nominal=nominal, base=base):
                    render.fps, render.fps_base = nominal, base
                    self.assertEqual(operator.execute(context), {"FINISHED"})
                    self.assertEqual(launch.call_args.kwargs["fps"], expected)
            launch.reset_mock()
            render.fps_base = 1.002
            self.assertEqual(operator.execute(context), {"CANCELLED"})
            launch.assert_not_called()
            self.assertEqual(operator.report.call_args.args[0], {"ERROR"})
