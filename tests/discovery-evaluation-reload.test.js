import test from 'node:test';
import assert from 'node:assert/strict';
import { evaluationDraft, evaluationPayload, refreshedDraft } from '../src/discovery-evaluation.js';

test('reloading a changed discovery preserves handwritten topics and only unchanged judgments',()=>{
  const first={candidate_id:'a',summary:'작전 성공',events:[]};
  const second={candidate_id:'b',summary:'경기 결과',events:[{event_id:'s',summary:'승리'}]};
  const old={snapshot:'old',evaluation:null,candidates:[first,second]};
  const draft=evaluationDraft(old);
  draft.references.push({id:'mine',description:'직접 찾은 결말'});
  draft.matches.set('a','mine');
  draft.matches.set('b',null);
  const refreshed={snapshot:'new',evaluation:null,candidates:[
    first,{...second,events:[{event_id:'s',summary:'반칙 확인 후 무승부'}]}]};
  const next=refreshedDraft(refreshed,old,draft);
  assert.deepEqual(next.references,draft.references);
  assert.deepEqual([...next.matches],[['a','mine']]);
  assert.throws(()=>evaluationPayload(next,refreshed.candidates),/경기 결과/);
  next.matches.set('b',null);
  const payload=evaluationPayload(next,refreshed.candidates);
  assert.equal(payload.snapshot,'new');
  assert.equal(payload.references[0].description,'직접 찾은 결말');
  assert.deepEqual(payload.matches,[{candidate_id:'a',reference_id:'mine'},{candidate_id:'b',reference_id:null}]);
});

test('reopening another saved revision uses its own labels and current choices',()=>{
  const old={snapshot:'s',evaluation:null,candidates:[]};
  const draft=evaluationDraft(old);
  draft.references.push({id:'discarded',description:'저장 전 수정'});
  const current={...old,evaluation:{references:[{id:'saved',description:'다른 창의 평가'}],revision:1,matches:[]}};
  assert.deepEqual(refreshedDraft(current,old,draft),evaluationDraft(current));
});
