import test from 'node:test';
import assert from 'node:assert/strict';
import { candidateEvidenceHtml } from '../src/candidate-evidence.js';

const escape=value=>String(value??'').replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;');

test('candidate shows separate original evidence without bridging distant times',()=>{
  const candidate={candidate_id:'candidate',related_event_ids:['event']};
  const events=[{event_id:'event',summary:'<후보>',mentions:[
    {start_sec:1,end_sec:3,role:'오디오 트랙 1 · 관찰'},
    {start_sec:90,end_sec:92,role:'다른 관찰'}]},
    {event_id:'other',summary:'관계없음',mentions:[{start_sec:3,end_sec:4,role:'다름'}]}];
  const html=candidateEvidenceHtml(candidate,events,escape);
  assert.ok(html.includes('1.00–3.00초'));
  assert.ok(html.includes('90.00–92.00초'));
  assert.ok(!html.includes('1.00–92.00초'));
  assert.ok(html.includes('&lt;후보&gt;'));
  assert.ok(!html.includes('관계없음'));
  assert.ok(candidateEvidenceHtml(candidate,events,escape,true).includes('data-candidate-evidence="candidate" open'));
});
