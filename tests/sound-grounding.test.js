import test from 'node:test';
import assert from 'node:assert/strict';
import { soundGroundingHtml, candidateSoundGroundingHtml } from '../src/sound-grounding.js';

const escape = text => text.replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;');
const record = {candidate_id:'a', summary:'<문이 열림>', reason:'다시 열린 문을 가리킴',
  source_ranges:[{start_sec:2.125,end_sec:4,text:'<닫혔어>'},{start_sec:100,end_sec:101,text:'열렸어'}],
  frame_times:[0,94.5]};

test('separate utterance spans keep their own text and still frames remain instants', () => {
  const html = soundGroundingHtml([record], escape);
  assert.match(html, /&lt;문이 열림&gt;/);
  assert.match(html, /00:00:02.125–00:00:04 · “&lt;닫혔어&gt;”/);
  assert.match(html, /00:01:40–00:01:41 · “열렸어”/);
  assert.match(html, /원본에서 확인한 화면 시각 · 00:00:00, 00:01:34.5/);
  assert.doesNotMatch(html, /00:00:02.125–00:01:41/);
});

test('an older result or an unsupported guess has no source evidence panel', () => {
  for (const records of [undefined, {}, [], [null], [{summary:'소리 유사도만 있음'}],
    [{...record,source_ranges:[{start_sec:-1,end_sec:2},{start_sec:3,end_sec:2}],frame_times:['3', NaN]}]]) {
    assert.equal(soundGroundingHtml(records, escape), '');
  }
});

test('candidate displays only its own evidence from the currently linked episode', () => {
  const episode = {candidate_ids:['a','b'], metadata:{sound_grounding:[record,{...record,candidate_id:'b',summary:'다른 후보의 근거'}]}};
  const html = candidateSoundGroundingHtml('a',episode,escape);
  assert.match(html, /&lt;문이 열림&gt;/);
  assert.doesNotMatch(html, /다른 후보/);
  assert.equal(candidateSoundGroundingHtml('a',{...episode,candidate_ids:['b']},escape), '');
  assert.equal(candidateSoundGroundingHtml('a',undefined,escape), '');
});

test('visual cuts and sampled instants keep distinct labels', () => {
  const html = soundGroundingHtml([{...record,modality:'visual',source_ranges:[{start_sec:4,end_sec:8}],
    frame_times:[4,6]}], escape);
  assert.match(html, /원본 화면 구간/);
  assert.match(html, /00:00:04–00:00:08/);
  assert.match(html, /화면 시각 · 00:00:04, 00:00:06/);
  assert.doesNotMatch(html, /대사/);
});
