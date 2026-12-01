import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from backend.planning import PlanningError, run_dynamic_planner


def analysis_input():
    return {
        "events": [{"event_id": "event-1", "summary": "challenge", "mentions": []}],
        "candidates": [{"candidate_id": "candidate-1", "summary": "challenge", "event_ids": ["event-1"],
                        "independence_score": .9, "decision": "MAKE", "decision_reason": "complete"}],
        "retrieved_scenes": [{"candidate_id": "candidate-1", "start_sec": 10, "end_sec": 20}],
    }


class DynamicPlanningTest(unittest.TestCase):
    def test_planner_can_create_non_chronological_timeline(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory)

            def runner(command, **_kwargs):
                Path(command[command.index('--output')+1]).write_text(json.dumps({"episodes": [{
                    "episode_id": "episode-1", "candidate_ids": ["candidate-1"], "target_type": "LONG",
                    "timeline": [
                        {"source_start_sec": 50, "source_end_sec": 55, "scene_role": "result", "pacing_mode": "KEEP"},
                        {"source_start_sec": 10, "source_end_sec": 20, "scene_role": "context", "pacing_mode": "TRIM"},
                    ],
                }]}), encoding="utf-8")
                return SimpleNamespace(returncode=0, stdout="", stderr="")

            result = run_dynamic_planner(["planner"], analysis_input(), output, 100, runner)
            timeline = result["episodes"][0]["timeline"]
            self.assertEqual([item["source_start_sec"] for item in timeline], [50, 10])

    def test_planner_cannot_reference_an_unknown_candidate(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory)

            def runner(command, **_kwargs):
                Path(command[command.index('--output')+1]).write_text(json.dumps({"episodes": [{
                    "episode_id": "episode-1", "candidate_ids": ["missing"], "target_type": "LONG",
                    "timeline": [],
                }]}))
                return SimpleNamespace(returncode=0, stdout="", stderr="")

            with self.assertRaises(PlanningError):
                run_dynamic_planner(["planner"], analysis_input(), output, 100, runner)

    def test_missing_result_cannot_reuse_previous_valid_plan(self):
        with tempfile.TemporaryDirectory() as directory:
            output=Path(directory)
            previous=output/'planning-output.json';previous.write_text('{"episodes": []}',encoding='utf-8')
            previous_input=output/'planning-input.json';previous_input.write_text('{"previous": true}',encoding='utf-8')
            with self.assertRaisesRegex(PlanningError,'생성되지 않았습니다'):
                run_dynamic_planner(['planner'],analysis_input(),output,100,
                    lambda *_args,**_kwargs:SimpleNamespace(returncode=0,stderr=''))
            self.assertEqual(previous.read_text(encoding='utf-8'),'{"episodes": []}')
            self.assertEqual(previous_input.read_text(encoding='utf-8'),'{"previous": true}')
            self.assertFalse(list(output.glob('*.pending.json')))

    def test_invalid_new_plan_preserves_previous_valid_output(self):
        with tempfile.TemporaryDirectory() as directory:
            output=Path(directory)
            previous=output/'planning-output.json';previous.write_text('{"episodes": []}',encoding='utf-8')
            def runner(command,**_kwargs):
                Path(command[command.index('--output')+1]).write_text(json.dumps({'episodes':[
                    {'episode_id':'invalid','candidate_ids':['candidate-1'],'target_type':'LONG',
                     'timeline':[{'source_start_sec':20,'source_end_sec':10,'scene_role':'순서','pacing_mode':'KEEP'}]}]}),encoding='utf-8')
                return SimpleNamespace(returncode=0,stderr='')
            with self.assertRaises(PlanningError):
                run_dynamic_planner(['planner'],analysis_input(),output,100,runner)
            self.assertEqual(previous.read_text(encoding='utf-8'),'{"episodes": []}')
            self.assertFalse(list(output.glob('*.pending.json')))

    def test_changed_evidence_from_planner_is_preserved_for_review_not_silently_discarded(self):
        for change in ('modified','new'):
            with self.subTest(change=change),tempfile.TemporaryDirectory() as directory:
                root=Path(directory)
                old=root/'planning-output.json';old.write_text('{"episodes": []}',encoding='utf-8')
                inputs=analysis_input()
                payload={'episodes':[],'candidates':json.loads(json.dumps(inputs['candidates']))}
                if change=='modified':payload['candidates'][0]['summary']='바뀐 내용'
                else:payload['candidates'].append({**payload['candidates'][0],'candidate_id':'new'})
                def runner(command,**_kwargs):
                    Path(command[command.index('--output')+1]).write_text(json.dumps(payload,ensure_ascii=False),encoding='utf-8')
                    return SimpleNamespace(returncode=0,stderr='')
                with self.assertRaisesRegex(PlanningError,'적용하지 않은 결과') as error:
                    run_dynamic_planner(['planner'],inputs,root,100,runner)
                retained=list(root.glob('planning-output-unapplied-*.json'))
                self.assertEqual(len(retained),1)
                self.assertIn(str(retained[0]),str(error.exception))
                self.assertEqual(json.loads(retained[0].read_text(encoding='utf-8')),payload)
                self.assertEqual(old.read_text(encoding='utf-8'),'{"episodes": []}')

    def test_overlapping_planners_use_separate_requests_and_results(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory); paths=[]
            def result(command,start):
                Path(command[command.index('--output')+1]).write_text(json.dumps({'episodes':[
                    {'episode_id':f'episode-{start}','candidate_ids':['candidate-1'],'target_type':'LONG',
                     'timeline':[{'source_start_sec':start,'source_end_sec':start+1,
                                  'scene_role':'맥락','pacing_mode':'KEEP'}]}]}),encoding='utf-8')
                return SimpleNamespace(returncode=0,stderr='')
            def inner(command,**_kwargs):
                path=Path(command[command.index('--input')+1]);paths.append(path)
                self.assertEqual(json.loads(path.read_text(encoding='utf-8'))['request'],'second')
                return result(command,20)
            def outer(command,**_kwargs):
                path=Path(command[command.index('--input')+1]);paths.append(path)
                nested=run_dynamic_planner(['planner'],{**analysis_input(),'request':'second'},root,100,inner)
                self.assertEqual(nested['episodes'][0]['timeline'][0]['source_start_sec'],20)
                request=json.loads(path.read_text(encoding='utf-8'))
                return result(command,10 if request['request']=='first' else 20)
            planned=run_dynamic_planner(['planner'],{**analysis_input(),'request':'first'},root,100,outer)
            self.assertEqual(planned['episodes'][0]['timeline'][0]['source_start_sec'],10)
            self.assertNotEqual(paths[0],paths[1])
            self.assertFalse(any(path.exists() for path in paths))


if __name__ == "__main__":
    unittest.main()
