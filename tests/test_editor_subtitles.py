from fractions import Fraction
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

from backend.editor_subtitles import prepare_editor_subtitles
from backend.pipeline import PipelineManager
from backend.plugin_bridge import InEditorBridge


class EditorSubtitlesTest(unittest.TestCase):
    def test_bridge_exports_only_visible_words_from_the_saved_render(self):
        with TemporaryDirectory() as root:
            source = Path(root) / '원본.mp4'
            source.write_bytes(b'source')
            output = Path(root) / '내 편집'
            output.mkdir()
            captured = []
            def render(plan, **kwargs):
                captured.append(Path(plan.subtitle_path).read_text(encoding='utf-8-sig'))
                return {'output_path':plan.output_path}
            def manager(database):
                project = database.list_projects()[0]['project_id']
                database.replace_transcript(project, [{'track_index':0, 'start_sec':2581.13, 'end_sec':2582, 'speaker_tag':'JUNE',
                    'text':'첫 단어', 'confidence':1, 'words':[
                        {'word':'첫', 'start_sec':2581.13, 'end_sec':2581.3},
                        {'word':'단어', 'start_sec':2581.55, 'end_sec':2582}]}])
                return PipelineManager(database, render_episode=render, probe=lambda _:SimpleNamespace(to_dict=lambda:{
                    'duration_sec':7200, 'audio_tracks':1, 'frame_rate':30000/1001, 'width':1920, 'height':1080}))
            bridge = InEditorBridge(Path(root)/'작업', pipeline_factory=manager)
            result = bridge.analyze_selected_media(str(source), fps='29.97',
                manifest_path=str(Path(__file__).parent/'fixtures'/'analysis-manifest.json'),
                options={'render':True, 'basic_subtitles':True, 'editor_subtitles':True, 'render_output_directory':str(output)})
            export = result['editor_exports'][0]
            asset = export['editor_subtitles']
            self.assertEqual(asset['status'], 'ready', asset)
            self.assertEqual(asset['count'], 2)
            srt = Path(asset['path'])
            self.assertTrue(srt.is_relative_to(output))
            first, second = srt.read_text(encoding='utf-8-sig').strip().split('\n\n')
            self.assertEqual(first.splitlines()[1:], ['00:00:00,133 --> 00:00:00,567', '첫'])
            self.assertEqual(second.splitlines()[-1], '첫 단어')
            self.assertIn(r'{\alpha&HFF&}', captured[0])
            episode = bridge.database.get_episode(export['episode_id'])
            Path(episode['metadata']['editor_subtitle_cues']['path']).write_text('[]', encoding='utf-8')
            failed = prepare_editor_subtitles(episode, output, Fraction(30000,1001), 3267)
            self.assertEqual(failed['status'], 'unavailable')
            self.assertEqual(prepare_editor_subtitles({**episode,'render_status':'PENDING'}, output, 30, 10)['status'], 'none')
