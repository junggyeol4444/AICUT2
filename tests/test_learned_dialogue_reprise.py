import copy
import unittest

from backend.learned_dialogue_reprise import propose_learned_reprises
from backend.local_ai import ModelInputTooLarge, _chapter_playback_spans, build_manifest


class LearnedDialogueRepriseTest(unittest.TestCase):
    def setUp(self):
        self.rows = [{'start_sec':a,'end_sec':b,'text':t} for a,b,t in
                     [(1,3,'연결을 다시 확인해 볼게.'),(3,4,'어제 얘기야.'),(50,52,'화면이 돌아왔어.'),
                      (90,92,'예비 회선으로 연결했어.')]]
        self.spans = [{'first':i,'last':i,'reason':r} for i,r in [(0,'설정'),(2,'확인'),(3,'복구 설명')]]
        self.chapters = [{'evidence_id':f'e{i}','summary':self.rows[s['first']]['text'],
                          'role':'상태 확인','connection':'원인 점검','ranges':[s],'anchor_dialogue':['기존 검토']}
                         for i,s in enumerate(self.spans)]
        self.story = {'summary':'방송 회선 복구','reason':'복구 과정','context':'시간 흐름',
                      'composition_mode':'longform','chapter_plan':self.chapters,'ranges':self.spans,
                      'independence_score':0.7,'editorial_focus':{'event':'회선 복구','chapters':self.chapters}}
        self.examples = [{'pair_id':'my-example','instruction':'처음의 질문으로 돌아가 변화를 보여 준다.',
                          'alignment_scope':'partial_matches','reviewed_dialogue_reuse':[
                              {'source_text':'확인해 보자.','source_start_sec':10,'source_end_sec':12,
                               'output_occurrences':[{'output_start_sec':1,'output_end_sec':3},
                                                     {'output_start_sec':8,'output_end_sec':10}]}]}]
        self.placement = {'utterance_id':'u0','quote':self.rows[0]['text'],'example_id':'my-example',
                          'after_chapter_id':'e1','role':'처음의 점검 발언을 다시 들려준다',
                          'connection':'화면 복구를 본 뒤 어떤 연결을 확인했는지 설명으로 넘어간다'}

    def run_proposal(self, placements=None, review='APPROVE', **kwargs):
        self.calls = []
        def ask(_instruction,payload,*,schema):
            self.calls.append(payload)
            if payload['phase']=='propose_dialogue_reuse':
                return {'placements':placements if placements is not None else [self.placement]}
            self.assertEqual(payload['phase'],'review_dialogue_reuse')
            return {'decision':review,'reason':'현재 영상에서 돌아보는 위치와 발화 의미를 검토'}
        return propose_learned_reprises(self.story,self.rows,self.examples,ask,**kwargs)

    def test_reprise_preserves_original_and_is_a_separate_playback_occurrence(self):
        before = copy.deepcopy(self.story)
        revised, assessment = self.run_proposal()
        self.assertEqual(assessment['decision'],'PROPOSED')
        self.assertEqual(self.story,before)
        self.assertEqual([s['first'] for s in revised['ranges']],[0,2,0,3])
        inserted = revised['chapter_plan'][2]
        self.assertNotIn('anchor_dialogue',inserted)
        self.assertEqual(inserted['source_ranges'],[{'start_sec':1,'end_sec':3}])
        self.assertEqual(inserted['learned_dialogue_reuse']['example_id'],'my-example')
        self.assertEqual(self.calls[1]['proposed_chapter_order'],[c['evidence_id'] for c in revised['chapter_plan']])
        self.assertEqual(revised['editorial_focus']['chapters'],revised['chapter_plan'])
        rebuilt = _chapter_playback_spans(revised['chapter_plan'],revised['ranges'])
        self.assertEqual([group[0]['first'] for group in rebuilt],[0,2,0,3])
        episode, = build_manifest([revised],self.rows)['episodes']
        self.assertEqual([c['source_start_sec'] for c in episode['timeline']],[1,50,1,90])
        self.assertEqual(self.run_proposal()[0],revised)

    def test_invalid_quotes_ids_early_or_duplicate_placements_keep_entire_original(self):
        for changes in ({'quote':'확인해 볼게.'},{'utterance_id':'u1'},{'after_chapter_id':'e0'},
                        {'after_chapter_id':'unknown'},{'example_id':'wrong'}):
            with self.subTest(changes=changes):
                revised,assessment = self.run_proposal([dict(self.placement,**changes)])
                self.assertIs(revised,self.story)
                self.assertEqual((assessment['decision'],len(self.calls)),('UNCERTAIN',1))
        revised,assessment = self.run_proposal([self.placement,self.placement])
        self.assertIs(revised,self.story)
        self.assertEqual(assessment['decision'],'UNCERTAIN')

    def test_no_model_calls_without_evidence_or_when_complete_context_exceeds_budget(self):
        self.assertIs(self.run_proposal(input_characters=50)[0],self.story)
        self.assertEqual(self.calls,[])
        self.examples[0]['reviewed_dialogue_reuse'][0]['output_occurrences'][1]['output_start_sec']=2
        result, assessment = self.run_proposal()
        self.assertIs(result,self.story)
        self.assertIsNone(assessment)
        self.assertEqual(self.calls,[])

    def test_large_but_supported_model_input_preserves_the_full_spoken_context(self):
        self.rows[2]['text'] = '방송 회선이 복구되는 과정을 설명했다. ' * 1000
        _, assessment = self.run_proposal()
        self.assertGreater(len(self.rows[2]['text']),12000)
        self.assertEqual(assessment['decision'],'PROPOSED')
        self.assertEqual(len(self.calls),2)
        for data in self.calls:
            self.assertEqual(data['current_utterances']['u2']['text'],self.rows[2]['text'])

    def test_measured_overflow_repacks_all_chapters_and_utterances_once(self):
        calls = []
        def ask(instruction,data,*,schema):
            calls.append(data)
            if len(calls) == 1:
                raise ModelInputTooLarge('context exceeded')
            original = calls[0]
            self.assertEqual([dict(zip(data['chapter_columns'],r)) for r in data['chapters']],original['chapters'])
            decoded = {r[0]:dict(zip(data['utterance_columns'][1:],r[1:])) for r in data['current_utterances']}
            self.assertEqual(decoded,original['current_utterances'])
            if data['phase'] == 'propose_dialogue_reuse':
                return {'placements':[self.placement]}
            self.assertEqual(data['placements'][0]['quote'],self.rows[0]['text'])
            self.assertEqual(len(data['proposed_chapter_order']),len(self.chapters)+1)
            return {'decision':'APPROVE','reason':'전체 순서 검토'}
        revised, assessment = propose_learned_reprises(self.story,self.rows,self.examples,ask,
                                                       context_error=ModelInputTooLarge)
        self.assertEqual(len(calls),3)
        self.assertEqual(assessment['decision'],'PROPOSED')
        self.assertEqual([s['first'] for s in revised['ranges']],[0,2,0,3])

    def test_if_entire_final_review_still_overflows_base_edit_survives(self):
        calls = []
        def ask(instruction,data,*,schema):
            calls.append(data['phase'])
            if data['phase'] == 'propose_dialogue_reuse':
                return {'placements':[self.placement]}
            raise ModelInputTooLarge('context exceeded')
        revised, assessment = propose_learned_reprises(self.story,self.rows,self.examples,ask,
                                                       context_error=ModelInputTooLarge)
        self.assertEqual(calls,['propose_dialogue_reuse','review_dialogue_reuse','review_dialogue_reuse'])
        self.assertIs(revised,self.story)
        self.assertEqual(assessment['decision'],'UNCERTAIN')

    def test_empty_proposal_or_independent_rejection_or_uncertainty_preserves_edit(self):
        for placements,review,expected in (([],None,'SKIP'),([self.placement],'REJECT','REJECT'),
                                            ([self.placement],'UNCERTAIN','UNCERTAIN')):
            revised,assessment = self.run_proposal(placements,review)
            self.assertIs(revised,self.story)
            self.assertEqual(assessment['decision'],expected)
        def offline(*args,**kwargs):
            raise OSError('local model unavailable')
        revised,assessment = propose_learned_reprises(self.story,self.rows,self.examples,offline)
        self.assertIs(revised,self.story)
        self.assertEqual(assessment['decision'],'UNCERTAIN')

    def test_discarded_speech_and_overlapping_voices_are_not_replayed(self):
        self.story['ranges'] = self.spans[1:]
        revised,assessment = self.run_proposal()
        self.assertIs(revised,self.story)
        self.assertNotIn('u0',self.calls[0]['current_utterances'])
        self.assertEqual(assessment['decision'],'UNCERTAIN')
        self.story['ranges'] = self.spans
        self.rows[1] = {**self.rows[1],'start_sec':2}
        revised,assessment = self.run_proposal()
        self.assertIs(revised,self.story)
        self.assertEqual(assessment['decision'],'UNCERTAIN')
