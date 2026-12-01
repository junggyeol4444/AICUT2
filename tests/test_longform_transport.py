import copy
import json
import unittest

from backend.longform_transport import (extract_longform_evidence, pack_longform_records,
                                        recheck_unquoted_longform_evidence, unpack_longform_records)


class LongformTransportTest(unittest.TestCase):
    @staticmethod
    def no_quotes(instruction,payload,*,schema):
        return {'items':[{'id':entry['id'], 'source_offset':entry['source_offset'],
                          'quotes':[], 'uncertainty':'전체 문맥과 인용 가능 여부는 미확인'}
                         for entry in payload['entries']]}

    def test_recheck_returns_each_unquoted_id_and_separate_decision(self):
        records={'a':{'text':'원본 대화'}, 'empty':{}, 'c':{'text':'일부'}}
        extracted=extract_longform_evidence(records,1000,self.no_quotes)
        calls=[]
        def request(instruction,payload,*,schema):
            entry=payload['entry'];calls.append(copy.deepcopy(entry))
            self.assertEqual(set(payload),{'entry'})
            self.assertIn('never means that an event, video or whole source has NO_CONTENT',instruction)
            self.assertEqual(set(entry),{'id','source_offset','is_fragment','source_text'})
            self.assertEqual(entry['source_text'],json.dumps(records[entry['id']],ensure_ascii=False))
            decisions={'a':('RELEVANT',[{'text':'원본 대화','summary':'원본 대화 언급'}]),
                       'empty':('NO_QUOTABLE',[]), 'c':('UNCERTAIN',[])}
            decision,quotes=decisions[entry['id']]
            return {'id':entry['id'],'source_offset':entry['source_offset'],
                    'decision':decision,'reason':'해당 조각에 대한 판단','quotes':quotes}
        result=recheck_unquoted_longform_evidence(records,1000,extracted,request)
        self.assertEqual(result['records'],records)
        self.assertEqual([item['id'] for item in result['rechecked']],list(records))
        self.assertEqual([item['decision'] for item in result['rechecked']],['RELEVANT','NO_QUOTABLE','UNCERTAIN'])
        self.assertEqual(len(calls),3)
        q=result['rechecked'][0]['quotes'][0]
        raw=json.dumps(records['a'],ensure_ascii=False)
        self.assertEqual(raw[q['quote_start']:q['quote_end']],q['text'])
        self.assertTrue(q['summary_is_hypothesis'])
        self.assertEqual(result['rechecked'][1]['quotes'],[])
        self.assertTrue(all(item['prior_uncertainty'] for item in result['rechecked']))

    def test_scoped_recheck_still_validates_all_evidence_but_calls_only_selected_fragment(self):
        records={'a':{'text':'첫 사건'},'b':{'text':'다른 사건'}}
        extracted=extract_longform_evidence(records,1000,self.no_quotes)
        selected=next(item for item in extracted['evidence'] if item['id']=='b')
        key=(selected['packet_index'],selected['id'],selected['source_offset'])
        calls=[]
        def request(_instruction,payload,*,schema):
            entry=payload['entry'];calls.append(entry['id'])
            return {'id':entry['id'],'source_offset':entry['source_offset'],
                    'decision':'NO_QUOTABLE','reason':'해당 조각 검토','quotes':[]}
        result=recheck_unquoted_longform_evidence(records,1000,extracted,request,only_fragments={key})
        self.assertEqual(calls,['b'])
        self.assertEqual([item['id'] for item in result['rechecked']],['b'])
        damaged=copy.deepcopy(extracted)
        next(item for item in damaged['evidence'] if item['id']=='a')['source_offset']+=1
        with self.assertRaises(ValueError):
            recheck_unquoted_longform_evidence(records,1000,damaged,request,only_fragments={key})
        self.assertEqual(calls,['b'])
        with self.assertRaises(ValueError):
            recheck_unquoted_longform_evidence(records,1000,extracted,request,only_fragments={(999,'b',0)})
        self.assertEqual(calls,['b'])

    def test_rechecks_every_fragment_without_converting_uncertainty_to_no_content(self):
        records={'event':{'text':'가'*600}}
        extracted=extract_longform_evidence(records,150,self.no_quotes)
        seen=[]
        def request(instruction,payload,*,schema):
            entry=payload['entry'];seen.append(copy.deepcopy(entry))
            return {'id':entry['id'],'source_offset':entry['source_offset'],
                    'decision':'UNCERTAIN','reason':'일부 문자열이라 문맥 미확인','quotes':[]}
        result=recheck_unquoted_longform_evidence(records,150,extracted,request)
        original=json.dumps(records['event'],ensure_ascii=False)
        self.assertEqual(len(seen),len(extracted['evidence']))
        self.assertEqual([entry['source_offset'] for entry in seen],
                         [item['source_offset'] for item in extracted['evidence']])
        for entry in seen:
            self.assertTrue(entry['is_fragment'])
            self.assertEqual(original[entry['source_offset']:entry['source_offset']+len(entry['source_text'])],
                             entry['source_text'])
        self.assertTrue(all(item['decision']=='UNCERTAIN' for item in result['rechecked']))

    def test_recheck_skips_quoted_entries_but_never_loses_unquoted_entries(self):
        records={'a':{'text':'원본 대화'},'b':{'text':'다른 기록'}}
        def extract(instruction,payload,*,schema):
            return {'items':[{'id':entry['id'],'source_offset':entry['source_offset'],
                'quotes':[{'text':'원본 대화','summary':'대화 언급'}] if entry['id']=='a' else [],
                'uncertainty':'전체 맥락 미확인'} for entry in payload['entries']]}
        extracted=extract_longform_evidence(records,1000,extract)
        calls=[]
        def request(instruction,payload,*,schema):
            calls.append(payload['entry']['id'])
            return {'id':'b','source_offset':0,'decision':'NO_QUOTABLE','reason':'인용 불가','quotes':[]}
        result=recheck_unquoted_longform_evidence(records,1000,extracted,request)
        self.assertEqual(calls,['b'])
        self.assertEqual([item['id'] for item in result['rechecked']],['b'])

    def test_recheck_rejects_missing_or_corrupt_extraction_before_model_call(self):
        records={'event':{'text':'가'*500}}
        extracted=extract_longform_evidence(records,150,self.no_quotes)
        invalid=[]
        missing=copy.deepcopy(extracted);missing['evidence'].pop();invalid.append(missing)
        duplicate=copy.deepcopy(extracted);duplicate['evidence'].append(copy.deepcopy(duplicate['evidence'][0]));invalid.append(duplicate)
        altered=copy.deepcopy(extracted);altered['evidence'][0]['source_offset']+=1;invalid.append(altered)
        status=copy.deepcopy(extracted);status['evidence'][0]['quote_status']='present';invalid.append(status)
        wrong_source=copy.deepcopy(extracted);wrong_source['records']['event']['text']='다른 자료';invalid.append(wrong_source)
        for data in invalid:
            with self.subTest(data=data),self.assertRaises(ValueError):
                recheck_unquoted_longform_evidence(records,150,data,
                    lambda *args,**kwargs:self.fail('invalid source must not reach model'))

    def test_recheck_validates_decisions_quotes_and_corrective_retry(self):
        records={'a':{'text':'원본 대화'}}
        extracted=extract_longform_evidence(records,1000,self.no_quotes)
        invalid=[{'id':'a','source_offset':0,'decision':'RELEVANT','reason':'인용 없음','quotes':[]},
                 {'id':'a','source_offset':0,'decision':'NO_QUOTABLE','reason':'','quotes':[]},
                 {'id':'a','source_offset':0,'decision':'UNCERTAIN','reason':'불명','quotes':[{'text':'원본','summary':'원본'}]},
                 {'id':'a','source_offset':0,'decision':'RELEVANT','reason':'발견','quotes':[{'text':'없는 내용','summary':'추측'}]},
                 {'id':'a','source_offset':1,'decision':'NO_QUOTABLE','reason':'내용 없음','quotes':[]},
                 {'id':'a','source_offset':0,'decision':'NO_CONTENT','reason':'없음','quotes':[]}]
        for response in invalid:
            with self.subTest(response=response),self.assertRaises(ValueError):
                recheck_unquoted_longform_evidence(records,1000,extracted,lambda *args,**kwargs:response)
        calls=[]
        def request(instruction,payload,*,schema):
            calls.append(payload)
            if len(calls)==1:return invalid[3]
            self.assertIn('source_text',payload['correction'])
            return {'id':'a','source_offset':0,'decision':'RELEVANT','reason':'원문 발견',
                    'quotes':[{'text':'원본 대화','summary':'원문에 대화가 있음'}]}
        result=recheck_unquoted_longform_evidence(records,1000,extracted,request)
        self.assertEqual(len(calls),2)
        self.assertEqual(result['rechecked'][0]['decision'],'RELEVANT')
        self.assertEqual(result['rechecked'][0]['quotes'][0]['text'],'원본 대화')
    @staticmethod
    def respond_to_packet(instruction, payload, *, schema):
        assert schema['properties']['items']['minItems'] == len(payload['entries'])
        items = []
        for entry in payload['entries']:
            source = entry['source_text']
            quote = next(character for character in source if not character.isspace())
            items.append({'id': entry['id'], 'source_offset': entry['source_offset'],
                          'quotes': [{'text':quote,'summary':'원문 일부'}],
                          'uncertainty': '이 조각만으로는 전체 문맥 미확인'})
        return {'items': items}

    def test_extracts_every_id_and_fragment_with_exact_serialized_offsets(self):
        records={'opening':{'start_sec':900,'summary':'시작'},
                 'later':{'start_sec':6000,'summary':'끝'*450},
                 'other':{'start_sec':20,'summary':'별도'}}
        packets=pack_longform_records(records,160)
        calls=[]
        def request(instruction,payload,*,schema):
            calls.append(copy.deepcopy(payload))
            self.assertIn('NEVER\nvideo time',instruction)
            return self.respond_to_packet(instruction,payload,schema=schema)
        result=extract_longform_evidence(records,160,request)
        self.assertEqual(result['records'],records)
        self.assertEqual(len(calls),len(packets))
        self.assertEqual([e['id'] for e in result['evidence']],
                         [entry['id'] for packet in packets for entry in packet])
        self.assertGreater(sum(e['id']=='later' for e in result['evidence']),1)
        for evidence in result['evidence']:
            original=json.dumps(records[evidence['id']],ensure_ascii=False)
            for quote in evidence['quotes']:
                self.assertEqual(original[quote['quote_start']:quote['quote_end']],quote['text'])
            entry=next(item for item in packets[evidence['packet_index']] if item['id']==evidence['id'])
            self.assertEqual(evidence['source_is_fragment'],'fragment' in entry)
            self.assertEqual(evidence['source_offset'],entry['fragment']['offset'] if 'fragment' in entry else 0)

    def test_missing_unknown_duplicate_blank_or_foreign_evidence_is_rejected(self):
        records={'a':{'summary':'A'},'b':{'summary':'B'}}
        good={'items':[{'id':'a','source_offset':0,'quotes':[{'text':'A','summary':'에이'}],'uncertainty':'상황 미확인'},
                       {'id':'b','source_offset':0,'quotes':[{'text':'B','summary':'비'}],'uncertainty':'상황 미확인'}]}
        invalid=[{'items':good['items'][:1]},
                 {'items':[good['items'][0],{**good['items'][1],'id':'unknown'}]},
                 {'items':[good['items'][0],good['items'][0]]},
                 {'items':[good['items'][0],{**good['items'][1],'quotes':[{'text':' ','summary':'빈 인용'}]}]},
                 {'items':[good['items'][0],{**good['items'][1],'uncertainty':''}]},
                 {'items':[good['items'][0],{**good['items'][1],'source_offset':1}]},
                 {'items':[good['items'][0],{**good['items'][1],'quotes':[{'text':'B','summary':'비'},{'text':'A','summary':'에이'}]}]},
                 {'items':[good['items'][0],{**good['items'][1],'quotes':'B'}]},
                 {'items':[good['items'][0],{**good['items'][1],'quotes':[{'text':'B','summary':' '}]}]},
                 {'items':[good['items'][0],{**good['items'][1],'quotes':[{'text':'B','summary':'가'*241}]}]},
                 {'items':[good['items'][0],{**good['items'][1],'quotes':[{'text':'B'}]}]},
                 {'items':[good['items'][0],{k:v for k,v in good['items'][1].items() if k!='quotes'}]}]
        for response in invalid:
            with self.subTest(response=response),self.assertRaises(ValueError):
                extract_longform_evidence(records,1000,lambda *args,**kwargs:response)

    def test_multiple_quotes_are_all_preserved_and_grounded(self):
        records={'story':{'first':'준비한다','second':'실패한다','third':'다시 시도한다'}}
        response={'items':[{'id':'story','source_offset':0,
                            'quotes':[{'text':'준비한다','summary':'준비'},
                                      {'text':'실패한다','summary':'실패'},
                                      {'text':'다시 시도한다','summary':'재시도'}],
                            'uncertainty':'결말은 자료에 없음'}]}
        result=extract_longform_evidence(records,1000,lambda *args,**kwargs:response)
        evidence=result['evidence'][0]
        self.assertEqual(evidence['quote_status'],'present')
        self.assertEqual([q['text'] for q in evidence['quotes']],[q['text'] for q in response['items'][0]['quotes']])
        self.assertEqual([q['summary'] for q in evidence['quotes']],['준비','실패','재시도'])
        self.assertTrue(all(q['summary_is_hypothesis'] for q in evidence['quotes']))
        serialized=json.dumps(records['story'],ensure_ascii=False)
        for quote in evidence['quotes']:
            self.assertEqual(serialized[quote['quote_start']:quote['quote_end']],quote['text'])

    def test_no_quotable_material_retains_id_and_uncertainty_without_no_content(self):
        records={'empty':{},'other':{'text':'자료'}}
        def request(instruction,payload,*,schema):
            return {'items':[{'id':entry['id'],'source_offset':0,'quotes':[],
                              'uncertainty':'이 입력에서 인용할 내용을 찾지 못함'}
                             for entry in payload['entries']]}
        result=extract_longform_evidence(records,1000,request)
        self.assertEqual(result['records'],records)
        self.assertEqual([e['id'] for e in result['evidence']],['empty','other'])
        self.assertTrue(all(e['quote_status']=='not_identified' and e['quotes']==[]
                            and e['uncertainty'] for e in result['evidence']))
        self.assertEqual(extract_longform_evidence({},1000,
                         lambda *args,**kwargs:self.fail('model must not be called')),
                         {'records':{},'evidence':[]})

    def test_empty_quotes_for_partial_fragments_still_preserve_every_fragment(self):
        records={'event':{'text':'가'*500}}
        def request(instruction,payload,*,schema):
            return {'items':[{'id':entry['id'],
                              'source_offset':entry['source_offset'],
                              'quotes':[],
                              'uncertainty':'부분 텍스트의 전체 문맥을 알 수 없음'}
                             for entry in payload['entries']]}
        result=extract_longform_evidence(records,150,request)
        packets=pack_longform_records(records,150)
        self.assertEqual(result['records'],records)
        self.assertEqual(len(result['evidence']),len(packets))
        self.assertEqual([e['source_offset'] for e in result['evidence']],
                         [packet[0]['fragment']['offset'] for packet in packets])
        self.assertTrue(all(e['source_is_fragment'] and e['quote_status']=='not_identified'
                            and e['uncertainty'] for e in result['evidence']))

    def test_callback_cannot_mutate_authoritative_record_to_invent_quote(self):
        records={'id':{'summary':'원래 내용'}}
        def request(instruction,payload,*,schema):
            payload['entries'][0]['source_text']='발명된 사건'
            return {'items':[{'id':'id','source_offset':0,'quotes':[{'text':'발명된 사건','summary':'사건'}],'uncertainty':'미확인'}]}
        with self.assertRaises(ValueError):
            extract_longform_evidence(records,1000,request)
        self.assertEqual(records,{'id':{'summary':'원래 내용'}})

    def test_model_sees_explicit_source_text_and_cannot_quote_request_json(self):
        records={'e0':{'summary':'준비한다','text':'첫 줄\n다음 줄'},
                 'e1':{'summary':'종료한다'}}
        def request(instruction,payload,*,schema):
            self.assertTrue(set(payload).issubset({'entries','correction'}))
            self.assertIn('THAT entry\'s source_text',instruction)
            self.assertIn('Do not quote the surrounding request JSON',instruction)
            entries={entry['id']:entry for entry in payload['entries']}
            self.assertEqual(set(entries),set(records))
            for identity,entry in entries.items():
                self.assertEqual(set(entry),{'id','source_offset','is_fragment','source_text'})
                self.assertEqual(entry['source_text'],json.dumps(records[identity],ensure_ascii=False))
                self.assertEqual(entry['source_offset'],0)
                self.assertFalse(entry['is_fragment'])
            whole_request=json.dumps(payload,ensure_ascii=False)
            return {'items':[{'id':'e0','source_offset':0,'quotes':[{'text':whole_request,'summary':'요청'}],'uncertainty':'미확인'},
                             {'id':'e1','source_offset':0,'quotes':[{'text':'종료한다','summary':'종료'}],'uncertainty':'미확인'}]}
        with self.assertRaises(ValueError):
            extract_longform_evidence(records,1000,request)

    def test_invalid_quote_retries_same_entry_with_feedback_before_checkpoint(self):
        records={'id':{'summary':'근거 문장'}}
        calls=[];saved=[]
        def request(instruction,payload,*,schema):
            calls.append(copy.deepcopy(payload))
            if len(calls)==1:
                self.assertNotIn('correction',payload)
                return {'items':[{'id':'id','source_offset':0,
                    'quotes':[{'text':json.dumps(payload,ensure_ascii=False),'summary':'요청'}],'uncertainty':'미확인'}]}
            self.assertIn('source_text',payload['correction'])
            self.assertEqual(payload['entries'],calls[0]['entries'])
            self.assertEqual(saved,[])
            return {'items':[{'id':'id','source_offset':0,
                'quotes':[{'text':'근거 문장','summary':'근거'}],'uncertainty':'추가 문맥 미확인'}]}
        result=extract_longform_evidence(records,1000,request,cache_identity='model',save_checkpoint=saved.append)
        self.assertEqual(len(calls),2)
        self.assertEqual(len(saved),1)
        self.assertEqual(result['evidence'][0]['quotes'][0]['text'],'근거 문장')

    def test_repeated_invalid_result_or_runtime_failure_is_not_checkpointed(self):
        records={'id':{'text':'원본'}}
        calls=[];saved=[]
        def invalid(instruction,payload,*,schema):
            calls.append(payload)
            return {'items':[{'id':'id','source_offset':0,'quotes':[{'text':'없는 내용','summary':'누락'}],'uncertainty':'미확인'}]}
        with self.assertRaisesRegex(ValueError,'source_text'):
            extract_longform_evidence(records,1000,invalid,cache_identity='model',save_checkpoint=saved.append)
        self.assertEqual(len(calls),2)
        self.assertEqual(saved,[])
        calls.clear()
        def failure(instruction,payload,*,schema):
            calls.append(payload)
            raise RuntimeError('모델 연결 실패')
        with self.assertRaisesRegex(RuntimeError,'모델 연결 실패'):
            extract_longform_evidence(records,1000,failure,cache_identity='model',save_checkpoint=saved.append)
        self.assertEqual(len(calls),1)
        self.assertEqual(saved,[])

    def test_invalid_json_retries_but_model_value_error_does_not(self):
        records={'id':{'text':'원본'}}
        calls=[]
        def request(instruction,payload,*,schema):
            calls.append(payload)
            if len(calls)==1:raise json.JSONDecodeError('malformed','{',1)
            self.assertIn('correction',payload)
            return {'items':[{'id':'id','source_offset':0,'quotes':[{'text':'원본','summary':'원본'}],'uncertainty':'미확인'}]}
        result=extract_longform_evidence(records,1000,request)
        self.assertEqual(len(calls),2)
        self.assertEqual(result['records'],records)
        calls.clear()
        def failure(instruction,payload,*,schema):
            calls.append(payload)
            raise ValueError('모델 입력 길이 초과')
        with self.assertRaisesRegex(ValueError,'입력 길이 초과'):
            extract_longform_evidence(records,1000,failure)
        self.assertEqual(len(calls),1)

    def test_partial_entry_is_explicit_and_retains_character_offset(self):
        records={'e0':{'text':'가'*600}}
        observed=[]
        def request(instruction,payload,*,schema):
            entry=payload['entries'][0]
            self.assertTrue(entry['is_fragment'])
            observed.append(copy.deepcopy(entry))
            return self.respond_to_packet(instruction,payload,schema=schema)
        result=extract_longform_evidence(records,150,request)
        original=json.dumps(records['e0'],ensure_ascii=False)
        self.assertGreater(len(observed),1)
        for entry in observed:
            offset=entry['source_offset']
            self.assertEqual(original[offset:offset+len(entry['source_text'])],entry['source_text'])
        self.assertEqual(result['records'],records)

    def test_resume_uses_only_validated_packets_and_invalidates_changed_model(self):
        records={'a':{'text':'가'*240},'b':{'text':'나'*240}}
        saved=[];calls=[]
        def interrupted(instruction,payload,*,schema):
            calls.append(payload)
            if len(calls)==2:raise RuntimeError('interrupted')
            response=self.respond_to_packet(instruction,payload,schema=schema)
            response['items'][0]['quotes'] *= 2
            return response
        with self.assertRaises(RuntimeError):
            extract_longform_evidence(records,150,interrupted,cache_identity='model-v1',save_checkpoint=saved.append)
        self.assertEqual(len(saved),1)
        resumed=[]
        def request(instruction,payload,*,schema):
            resumed.append(payload)
            return self.respond_to_packet(instruction,payload,schema=schema)
        result=extract_longform_evidence(records,150,request,checkpoint=saved[0],cache_identity='model-v1')
        self.assertEqual(len(resumed),len(pack_longform_records(records,150))-1)
        self.assertEqual(result['records'],records)
        self.assertEqual(len(result['evidence'][0]['quotes']),2)
        resumed.clear()
        extract_longform_evidence(records,150,request,checkpoint=saved[0],cache_identity='different-model')
        self.assertEqual(len(resumed),len(pack_longform_records(records,150)))
        tampered=copy.deepcopy(saved[0]);tampered['packets']['0']['items'][0]['quotes']=[{'text':'존재하지 않는 인용','summary':'잘못된 내용'}]
        with self.assertRaises(ValueError):
            extract_longform_evidence(records,150,request,checkpoint=tampered,cache_identity='model-v1')
        tampered=copy.deepcopy(saved[0]);tampered['packets']['0']['items'][0]['quotes'][0]['summary']=' '
        with self.assertRaisesRegex(ValueError,'summary'):
            extract_longform_evidence(records,150,request,checkpoint=tampered,cache_identity='model-v1')
        with self.assertRaises(ValueError):
            extract_longform_evidence(records,150,request,checkpoint=saved[0])

    def test_multiple_records_preserve_identity_order_and_source_times(self):
        records = {
            'e0': {'start_sec': 7200.25, 'end_sec': 7211, 'summary': '준비'},
            'e1': {'start_sec': 42, 'end_sec': 47, 'summary': '나중에 사용할 원본'},
            'e2': {'start_sec': 18000, 'end_sec': 18001, 'summary': '결과'},
        }
        packets = pack_longform_records(records, 120)
        self.assertGreater(len(packets), 1)
        self.assertTrue(all(len(json.dumps(packet, ensure_ascii=False)) <= 120 for packet in packets))
        restored = unpack_longform_records(json.loads(json.dumps(packets, ensure_ascii=False)))
        self.assertEqual(restored, records)
        self.assertEqual(list(restored), list(records))

    def test_oversized_record_fragments_are_lossless_and_offsets_are_text_positions(self):
        records = {'scene-한국어': {'start_sec': 0.75, 'end_sec': 9999.5,
                   'text': ('줄바꿈\n따옴표 " \\ 게임 ' * 100), 'detail': {'x': [True, None, 5]}}}
        packets = pack_longform_records(records, 200)
        self.assertGreater(len(packets), 1)
        self.assertTrue(all(len(json.dumps(packet, ensure_ascii=False)) <= 200 for packet in packets))
        fragments = [entry['fragment'] for packet in packets for entry in packet]
        self.assertTrue(all(entry['id'] == 'scene-한국어' for packet in packets for entry in packet))
        encoded = json.dumps(records['scene-한국어'], ensure_ascii=False)
        self.assertEqual(''.join(f['serialized_text'] for f in fragments), encoded)
        self.assertEqual([f['offset'] for f in fragments],
                         [sum(len(f['serialized_text']) for f in fragments[:i]) for i in range(len(fragments))])
        self.assertTrue(all(f['total_characters'] == len(encoded) for f in fragments))
        self.assertEqual(unpack_longform_records(packets), records)

    def test_damaged_or_missing_fragments_are_not_accepted(self):
        packets = pack_longform_records({'id': {'text': '가'*800}}, 140)
        with self.assertRaises(ValueError):
            unpack_longform_records(packets[:-1])
        with self.assertRaises(ValueError):
            unpack_longform_records(list(reversed(packets)))
        bad = copy.deepcopy(packets)
        bad[1][0]['fragment']['total_characters'] += 1
        with self.assertRaises(ValueError):
            unpack_longform_records(bad)
        with self.assertRaises(ValueError):
            unpack_longform_records(packets + packets[:1])

    def test_small_limit_and_non_json_record_are_errors_not_empty_content(self):
        with self.assertRaises(ValueError):
            pack_longform_records({'id': {'content': 'x'}}, 1)
        with self.assertRaises(ValueError):
            pack_longform_records({'id': {1: 'value'}}, 1000)
        with self.assertRaises(ValueError):
            pack_longform_records({'id': float('nan')}, 1000)
        self.assertEqual(pack_longform_records({}, 1), [])
        self.assertEqual(unpack_longform_records([]), {})

    def test_packing_takes_snapshot_instead_of_changing_with_original(self):
        source = {'e0': {'times': [1, 2]}}
        packets = pack_longform_records(source, 1000)
        source['e0']['times'][0] = 99
        self.assertEqual(unpack_longform_records(packets), {'e0': {'times': [1, 2]}})


if __name__ == '__main__':
    unittest.main()
