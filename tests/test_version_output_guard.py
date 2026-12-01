import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from backend.render import RenderError, RenderPlan, render


class VersionOutputGuardTest(unittest.TestCase):
    def plan(self, output, *, no_overwrite=True):
        return RenderPlan('source.mp4',str(output),({'source_start_sec':0,'source_end_sec':2},),
                          frame_rate=30,no_overwrite=no_overwrite)

    @staticmethod
    def runner(command, **_kwargs):
        if '-c:v' in command:
            Path(command[-1]).write_bytes(b'new verified video')
        return SimpleNamespace(returncode=0,stderr=json.dumps({'input_i':'-20','input_tp':'-3',
            'input_lra':'5','input_thresh':'-30','target_offset':'0'}))

    def test_new_version_is_published_after_validation_and_existing_file_is_preserved(self):
        with tempfile.TemporaryDirectory() as directory, patch('backend.render.find_tool',return_value='ffmpeg'):
            output=Path(directory)/'version.mp4'
            with patch('backend.render.verify_rendered_media',return_value={'verified':True}):
                result=render(self.plan(output),self.runner)
            self.assertEqual(Path(result['output_path']),output)
            self.assertEqual(output.read_bytes(),b'new verified video')
            with self.assertRaisesRegex(RenderError,'이미 있어'):
                render(self.plan(output),self.runner)
            self.assertEqual(output.read_bytes(),b'new verified video')
            self.assertEqual(list(Path(directory).glob('.aicut-render-*')),[])

    def test_destination_created_during_validation_is_never_overwritten(self):
        with tempfile.TemporaryDirectory() as directory, patch('backend.render.find_tool',return_value='ffmpeg'):
            output=Path(directory)/'version.mp4'
            def someone_else_creates_file(*_args,**_kwargs):
                output.write_bytes(b'other user file')
                return {'verified':True}
            with patch('backend.render.verify_rendered_media',side_effect=someone_else_creates_file):
                with self.assertRaisesRegex(RenderError,'저장 중 같은 이름'):
                    render(self.plan(output),self.runner)
            self.assertEqual(output.read_bytes(),b'other user file')
            self.assertEqual(list(Path(directory).glob('.aicut-render-*')),[])

    def test_unsupported_safe_publication_fails_without_creating_destination(self):
        with tempfile.TemporaryDirectory() as directory, patch('backend.render.find_tool',return_value='ffmpeg'):
            output=Path(directory)/'version.mp4'
            operation='backend.render.os.rename' if os.name=='nt' else 'backend.render.os.link'
            with patch('backend.render.verify_rendered_media',return_value={'verified':True}), \
                 patch(operation,side_effect=OSError('not supported')):
                with self.assertRaisesRegex(RenderError,'안전하게 저장할 수 없습니다'):
                    render(self.plan(output),self.runner)
            self.assertFalse(output.exists())
            self.assertEqual(list(Path(directory).glob('.aicut-render-*')),[])

    def test_normal_render_keeps_existing_explicit_overwrite_behavior(self):
        with tempfile.TemporaryDirectory() as directory, patch('backend.render.find_tool',return_value='ffmpeg'):
            output=Path(directory)/'video.mp4';output.write_bytes(b'previous')
            with patch('backend.render.verify_rendered_media',return_value={'verified':True}):
                render(self.plan(output,no_overwrite=False),self.runner)
            self.assertEqual(output.read_bytes(),b'new verified video')


if __name__ == '__main__':
    unittest.main()
