import test from 'node:test';
import assert from 'node:assert/strict';
import { audioCoverageNotice, failedPrincipleRangesHtml } from '../src/learning-inference.js';

test('shows incomplete audio windows without claiming where samples were missing', () => {
  const escape=value=>String(value).replaceAll('<','&lt;').replaceAll('>','&gt;');
  const format=value=>`${value}초`;
  const html=audioCoverageNotice({coverage:{audio_missing_output:[
    {start_sec:1,end_sec:2,track_index:1,sample_duration_sec:.5}],audio_missing_source:[
    {start_sec:10,end_sec:12,track_index:0,sample_duration_sec:0}]}},escape,format);
  assert.ok(html.includes('구간 2개'));
  assert.ok(html.includes('완성본 1초–2초 · 트랙 1'));
  assert.ok(html.includes('원본 10초–12초 · 트랙 0'));
  assert.ok(html.includes('빠진 위치는 확정할 수 없으며'));
  assert.equal(audioCoverageNotice({coverage:{audio_analysis:'completed'}},escape,format),'');
});

test('shows each failed inference range without presenting it as learned', () => {
  const escape = value => String(value).replaceAll('<', '&lt;').replaceAll('>', '&gt;');
  const format = value => `${value}초`;
  const html = failedPrincipleRangesHtml({status:'partial', failed_ranges:[
    {start_sec:1,end_sec:2,reason:'<모델 오류>'},
    {start_sec:10,end_sec:12,reason:'연결 실패'},
    {start_sec:2,end_sec:1,reason:'잘못된 시간'},
  ]},escape,format);
  assert.ok(html.includes('구간 2개'));
  assert.ok(html.includes('1초–2초'));
  assert.ok(html.includes('10초–12초'));
  assert.ok(html.includes('&lt;모델 오류&gt;'));
  assert.ok(html.includes('학습했다고 판단할 수 없습니다'));
  assert.equal(failedPrincipleRangesHtml({status:'completed'},escape,format),'');
});
