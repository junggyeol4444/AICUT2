import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from backend.retrieval import RetrievalError, run_scene_retrieval, scene_retrieval_input


class SceneRetrievalTest(unittest.TestCase):
    def test_signature_tracks_source_content_without_previous_results_or_status(self):
        data={'transcript':[{'text':'첫 대사'}],
              'candidates':[{'candidate_id':'candidate-1','decision':'MAKE'}],
              'scan_windows':[{'start_sec':0,'end_sec':5,'status':'PENDING'}],
              'episodes':[{'episode_id':'episode','render_status':'PENDING','metadata':{'title':'주제'}}],
              'retrieved_scenes':[{'candidate_id':'candidate-1','start_sec':1,'end_sec':2}]}
        payload,signature=scene_retrieval_input(data,['retriever'])
        self.assertEqual(payload['retrieved_scenes'],[])
        self.assertNotIn('status',payload['scan_windows'][0])
        self.assertNotIn('render_status',payload['episodes'][0])
        changed=json.loads(json.dumps(data))
        changed['scan_windows'][0]['status']='COMPLETE'
        changed['episodes'][0]['render_status']='COMPLETE'
        changed['retrieved_scenes']=[]
        self.assertEqual(scene_retrieval_input(changed,['retriever'])[1],signature)
        changed['transcript'][0]['text']='정정한 대사'
        self.assertNotEqual(scene_retrieval_input(changed,['retriever'])[1],signature)
        self.assertEqual(data['scan_windows'][0]['status'],'PENDING')
        changed=json.loads(json.dumps(data))
        changed['episodes'][0]['review_status']='APPROVED'
        self.assertNotEqual(scene_retrieval_input(changed,['retriever'])[1],signature)

    def test_semantic_scene_results_keep_score_role_and_reasons(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory)

            def runner(command, **_kwargs):
                Path(command[command.index('--output')+1]).write_text(json.dumps({"scenes": [{
                    "candidate_id": "candidate-1", "query": "first reaction", "start_sec": 10,
                    "end_sec": 12, "score": .91, "scene_role": "reaction",
                    "reasons": ["speaker_match", "face_reaction"],
                }]}), encoding="utf-8")
                return SimpleNamespace(returncode=0, stdout="", stderr="")

            result = run_scene_retrieval(
                ["retriever"], {"candidates": [{"candidate_id": "candidate-1"}]}, output, 100, runner,
            )
            self.assertEqual(result["scenes"][0]["scene_role"], "reaction")
            self.assertEqual(result["scenes"][0]["reasons"], ["speaker_match", "face_reaction"])

    def test_scene_cannot_reference_an_unknown_candidate(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory)

            def runner(command, **_kwargs):
                Path(command[command.index('--output')+1]).write_text(json.dumps({"scenes": [{
                    "candidate_id": "missing", "start_sec": 1, "end_sec": 2, "score": .5,
                    "reasons": ["keyword"],
                }]}))
                return SimpleNamespace(returncode=0, stdout="", stderr="")

            with self.assertRaises(RetrievalError):
                run_scene_retrieval(
                    ["retriever"], {"candidates": [{"candidate_id": "candidate-1"}]}, output, 100, runner,
                )

    def test_success_without_new_result_does_not_reuse_previous_search(self):
        with tempfile.TemporaryDirectory() as directory:
            output=Path(directory);previous=output/'retrieval-output.json'
            previous.write_text('{"scenes": []}',encoding='utf-8')
            previous_input=output/'retrieval-input.json'
            previous_input.write_text('{"previous": true}',encoding='utf-8')
            with self.assertRaisesRegex(RetrievalError,'생성되지 않았습니다'):
                run_scene_retrieval(['retriever'],{'candidates':[]},output,100,
                    lambda *_args,**_kwargs:SimpleNamespace(returncode=0,stderr=''))
            self.assertEqual(previous.read_text(encoding='utf-8'),'{"scenes": []}')
            self.assertEqual(previous_input.read_text(encoding='utf-8'),'{"previous": true}')
            self.assertFalse(list(output.glob('*.pending.json')))

    def test_overlapping_searches_read_their_own_input(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            inputs = []

            def write_result(command, start):
                Path(command[command.index('--output') + 1]).write_text(json.dumps({'scenes': [{
                    'candidate_id': 'same', 'start_sec': start, 'end_sec': start + 1,
                    'score': .5, 'reasons': ['근거'],
                }]}), encoding='utf-8')
                return SimpleNamespace(returncode=0, stderr='')

            def inner(command, **_kwargs):
                path = Path(command[command.index('--input') + 1])
                inputs.append(path)
                self.assertEqual(json.loads(path.read_text(encoding='utf-8'))['request'], 'second')
                return write_result(command, 20)

            def outer(command, **_kwargs):
                path = Path(command[command.index('--input') + 1])
                inputs.append(path)
                result = run_scene_retrieval(['retriever'], {
                    'candidates': [{'candidate_id': 'same'}], 'request': 'second',
                }, root, 100, inner)
                self.assertEqual(result['scenes'][0]['start_sec'], 20)
                request = json.loads(path.read_text(encoding='utf-8'))
                return write_result(command, 10 if request['request'] == 'first' else 20)

            result = run_scene_retrieval(['retriever'], {
                'candidates': [{'candidate_id': 'same'}], 'request': 'first',
            }, root, 100, outer)
            self.assertNotEqual(inputs[0], inputs[1])
            self.assertEqual(result['scenes'][0]['start_sec'], 10)
            self.assertFalse(any(path.exists() for path in inputs))
            self.assertEqual(json.loads((root / 'retrieval-input.json').read_text(encoding='utf-8'))['request'], 'first')

    def test_invalid_number_does_not_replace_previous_valid_search(self):
        with tempfile.TemporaryDirectory() as directory:
            output=Path(directory);previous=output/'retrieval-output.json'
            previous.write_text('{"scenes": []}',encoding='utf-8')
            def runner(command,**_kwargs):
                Path(command[command.index('--output')+1]).write_text(json.dumps({'scenes':[
                    {'candidate_id':'1','start_sec':float('nan'),'end_sec':2,'score':.5,'reasons':['근거']}]}),encoding='utf-8')
                return SimpleNamespace(returncode=0,stderr='')
            with self.assertRaises(RetrievalError):
                run_scene_retrieval(['retriever'],{'candidates':[{'candidate_id':1}]},output,100,runner)
            self.assertEqual(previous.read_text(encoding='utf-8'),'{"scenes": []}')

    def test_numeric_candidate_identifier_matches_text_result(self):
        with tempfile.TemporaryDirectory() as directory:
            def runner(command,**_kwargs):
                Path(command[command.index('--output')+1]).write_text(json.dumps({'scenes':[
                    {'candidate_id':'1','start_sec':4,'end_sec':6,'score':.5,'reasons':['근거']}]}),encoding='utf-8')
                return SimpleNamespace(returncode=0,stderr='')
            result=run_scene_retrieval(['retriever'],{'candidates':[{'candidate_id':1}]},directory,100,runner)
            self.assertEqual(result['scenes'][0]['candidate_id'],'1')


if __name__ == "__main__":
    unittest.main()
