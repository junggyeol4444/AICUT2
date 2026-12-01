import test from 'node:test';
import assert from 'node:assert/strict';
import { evaluationDraft, evaluationFormHtml, evaluationPayload, evaluationSummary } from '../src/discovery-evaluation.js';
import { strategyPanel, strategyVersionsHtml } from '../src/channel-strategy.js';
import { productionKnowledgeHtml } from '../src/production-knowledge.js';

const escape=s=>String(s).replaceAll('<','&lt;');
test('review distinguishes omitted rating, incorrect candidate, duplicate topic and changed source',()=>{
  const candidates=[{candidate_id:'a',summary:'<원인>'},{candidate_id:'b',summary:'다른 후보'}];
  const saved={revision:3,matches:[{candidate_id:'a',reference_id:'r'},{candidate_id:'b',reference_id:null}],
    references:[{id:'r',description:'방송 주제'}]};
  const data={evaluation:saved,snapshot:'original',candidates}, draft=evaluationDraft(data);
  assert.deepEqual(evaluationPayload(draft,candidates).matches,saved.matches);
  assert.match(evaluationFormHtml(data,draft,escape),/&lt;원인>/);
  saved.stale=true;
  assert.throws(()=>evaluationPayload(evaluationDraft(data),candidates),/선택/);
  assert.match(evaluationSummary({...saved,metrics:{true_positive:0,reference_count:1,candidate_count:0,
    recall:0,precision:null,unmatched_count:0,duplicate_count:0,false_negative:1}},escape),/계산 대상 없음/);
});
test('only actionable drafts offer activation, approved channel feedback is identified on the output',()=>{
  assert.match(strategyPanel(['<채널>'],escape),/&lt;채널>/);
  const version={status:'DRAFT',version_number:2,strategy_version_id:'id',strategy:{proposals:[{decision:'HOLD'}]}};
  assert.doesNotMatch(strategyVersionsHtml([version],escape),/data-strategy-action/);
  version.strategy.proposals[0].decision='ROLLBACK';
  assert.match(strategyVersionsHtml([version],escape),/다음 영상 기획에 사용/);
  assert.match(strategyVersionsHtml([{...version,status:'ACTIVE'}],escape),/사용 중지/);
  assert.match(productionKnowledgeHtml([{pattern:{title:'<장면>',source:'approved_channel_strategy',version_number:2},
    action:'SKIP',reason:'행동이 다름'}],escape),/내 채널 성과 전략 · 버전 2/);
});

test('planning decisions show separate source times and only chapters actually cited',()=>{
  const ranges=[{start_sec:4,end_sec:5},{start_sec:801,end_sec:810}];
  const chapter={evidence_id:'e0',summary:'<복구>',source_ranges:ranges};
  const knowledge={pattern:{title:'이유 제시'},action:'APPLY',reason:'복구 상황',source_evidence_ids:['e0']};
  for(const [item,chapters] of [[knowledge,[chapter,{...chapter,evidence_id:'e1',summary:'다른 사건'}]],
      [{...knowledge,source_events:[chapter]},[]]]){
    const html=productionKnowledgeHtml([item],escape,chapters);
    assert.match(html,/&lt;복구>/);
    assert.match(html,/00:00:04–00:00:05/);
    assert.match(html,/00:13:21–00:13:30/);
    assert.doesNotMatch(html,/다른 사건|00:00:04–00:13:30/);
  }
});
