import test from 'node:test';
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { api } from '../src/api.js';
import { referenceQueuePanel, referenceQueuePayload, referenceDetailHtml, referenceStatusHtml } from '../src/reference-queue.js';

const { requiredLocalModels } = createRequire(import.meta.url)('../desktop/local-ai.cjs');
const escape = value => String(value ?? '').replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('"','&quot;');
const video = 'a1B-c3D_e5F';
const watch = `https://www.youtube.com/watch?v=${video}`;
const job = {job_id:'a', video_id:video, updated_at:'t', status:'READY', model:'writer', vision_model:'eyes',
  sample_interval_sec:1.5, pattern_count:1, result:{metadata:{title:'<경기>',duration_sec:70.4,sample_count:3,
  missed_sample_count:1},public_metrics:{views:0},patterns:[{pattern_id:'p',title:'재시도',description:'시도 간 차이',
  evidence:[{at_sec:61.4,observation:'<화면에 보이는 변화>'}]}]}};

test('only individual public-video URL forms and an explicit positive interval are sent', () => {
  const short = `https://youtu.be/${video}`;
  assert.deepEqual(referenceQueuePayload(`  ${watch}\r\n\n${short} `, '.25'),
    {urls:[watch,short],sample_interval_sec:.25});
  assert.throws(() => referenceQueuePayload(watch,''),/간격/);
  assert.throws(() => referenceQueuePayload(watch,Infinity),/간격/);
  assert.throws(() => referenceQueuePayload(watch,-5),/간격/);
  assert.throws(() => referenceQueuePayload(watch+'\nhttps://www.youtube.com/playlist?list=foo',2),/2번째/);
  assert.throws(() => referenceQueuePayload('bad',2),/1번째/);
  assert.throws(() => referenceQueuePayload(`https://private@www.youtube.com/watch?v=${video}`,2),/1번째/);
  assert.doesNotMatch(referenceQueuePanel().match(/<input name="interval"[^>]*>/)[0],/value=/);
});

test('review opens the cited video second, retains decimal precision and starts with all patterns unselected', () => {
  const html = referenceDetailHtml(job,escape);
  assert.match(html, /&lt;경기>/);
  assert.match(html, /00:01:01\.4/);
  assert.ok(html.includes(watch + '&amp;t=61'));
  assert.match(html, /&lt;화면에 보이는 변화>/);
  assert.match(html, /조회 0/);
  assert.match(html, /읽지 못한 화면 1개/);
  assert.match(html, /type="checkbox" data-reference-pattern value="p">/);
  assert.doesNotMatch(html,/checked/);
  const reopened = referenceDetailHtml(job,escape,new Set(['p','from-another-job']));
  assert.match(reopened, /value="p" checked/);
  assert.doesNotMatch(reopened, /from-another-job/);
  assert.doesNotMatch(referenceDetailHtml({...job,status:'SAVED'},escape),/checkbox|data-reference-action="approve"/);
  const empty = referenceDetailHtml({...job,result:{...job.result,patterns:[]}},escape);
  assert.match(empty, /추출된 제작 패턴이 없습니다/);
  assert.match(empty, /data-reference-action="approve"/);
});

test('review controls follow the stored status and model startup is limited to analysis actions', () => {
  const actions = status => [...referenceStatusHtml({...job,status},escape)
    .matchAll(/data-reference-action="([^"]+)"/g)].map(match => match[1]);
  assert.deepEqual(actions('READY'),['detail','discard']);
  assert.deepEqual(actions('RUNNING'),[]);
  assert.deepEqual(actions('SAVED'),['detail']);
  assert.deepEqual(actions('FAILED'),['retry','discard']);
  assert.deepEqual(actions('DISCARDED'),['retry']);
  const models = {ollama_model:'writer',vision_model:'eyes'};
  const post = {method:'POST',body:'{}'};
  for (const route of ['/reference-queue','/reference-queue/a/retry']) {
    assert.deepEqual(requiredLocalModels(route,post,models).map(item=>item.name),['writer','eyes']);
  }
  for (const action of ['approve','discard']) {
    assert.deepEqual(requiredLocalModels('/reference-queue/a/'+action,post,models),[]);
  }
  assert.deepEqual(requiredLocalModels('/reference-queue',{method:'GET'},models),[]);
});

test('desktop API can queue multiple links and save explicit pattern IDs or just video information', async t => {
  const calls = [];
  t.after(() => { delete globalThis.aicutDesktop; });
  globalThis.aicutDesktop = {request:async(path,options) => {
    calls.push([path,options.method || 'GET',options.body && JSON.parse(options.body)]);
    return {ok:true,payload:{}};
  }};
  const payload = referenceQueuePayload(watch,1.25);
  await api.enqueueReferences(payload);
  await api.referenceJobs();
  await api.referenceJob('one/two');
  await api.approveReference('a',['p']);
  await api.approveReference('b',[]);
  await api.discardReference('c');
  await api.retryReference('c');
  assert.deepEqual(calls,[
    ['/reference-queue','POST',payload],['/reference-queue','GET',undefined],
    ['/reference-queue/one%2Ftwo','GET',undefined],['/reference-queue/a/approve','POST',{pattern_ids:['p']}],
    ['/reference-queue/b/approve','POST',{pattern_ids:[]}],['/reference-queue/c/discard','POST',{}],
    ['/reference-queue/c/retry','POST',{}],
  ]);
});

test('sound and transition measurement is sent only with explicit user thresholds', async () => {
  const { referenceSignalOptions } = await import('../src/reference-queue.js');
  assert.deepEqual(referenceQueuePayload(watch, 2, {transition_threshold:'', audio_window_sec:'', onset_rise_db:''}),
    {urls:[watch], sample_interval_sec:2});
  assert.deepEqual(referenceQueuePayload(watch, 2, {transition_threshold:'0.3', audio_window_sec:'1.5', onset_rise_db:'9'}),
    {urls:[watch], sample_interval_sec:2, signal_options:{transition_threshold:.3, audio_window_sec:1.5, onset_rise_db:9}});
  assert.throws(() => referenceSignalOptions({transition_threshold:'1'}), /전환 기준/);
  assert.throws(() => referenceSignalOptions({audio_window_sec:'0.001'}), /0\.02/);
  assert.throws(() => referenceSignalOptions({onset_rise_db:'6'}), /간격도/);
  for (const name of ['transition_threshold','audio_window_sec','onset_rise_db']) {
    assert.doesNotMatch(referenceQueuePanel().match(new RegExp(`<input name="${name}"[^>]*>`))[0], /value=/);
  }
  const measured = {...job, result:{...job.result, metadata:{...job.result.metadata, signal_analysis:{
    picture_change:{threshold_scene_score:.3, abrupt_count:4, gradual_count:1, limitation:'<확정하지 않습니다>'},
    sound:{window_sec:1, window_count:70, onset_rise_db:9, onset_count:2, description_model:null}}}}};
  const html = referenceDetailHtml(measured, escape);
  assert.match(html, /한 화면 변화 4곳 · 연속 변화 1곳/);
  assert.match(html, /9 dB 이상 짧은 상승 2곳/);
  assert.doesNotMatch(html, /소리 설명 유사도 포함/);
  assert.match(html, /&lt;확정하지 않습니다>/);
});

import { referenceSearchPayload, referenceSearchResultsHtml } from '../src/reference-queue.js';

test('reference search builds a checked payload and lists public statistics', () => {
  assert.deepEqual(referenceSearchPayload({query:' 마크 ', count:'5', days:'30', order:'viewCount', duration:'long'}),
    {query:'마크', order:'viewCount', video_duration:'long', max_results:5, published_within_days:30});
  assert.throws(() => referenceSearchPayload({query:'', channel:''}), /검색어나 채널/);
  assert.throws(() => referenceSearchPayload({query:'x', channel:'abc'}), /UC로 시작/);
  assert.throws(() => referenceSearchPayload({query:'x', count:'30'}), /1~25/);
  const html = referenceSearchResultsHtml([{url:'https://www.youtube.com/watch?v=aaaaaaaaaaa', title:'<b>제목</b>',
    channel_title:'채널', view_count:1200, like_count:null, comment_count:3, duration_sec:65, published_at:'2026-11-01T00:00:00Z'}],
    value => String(value).replace(/</g,'&lt;'));
  assert.match(html, /조회수 1,200/);
  assert.match(html, /좋아요 비공개/);
  assert.match(html, /&lt;b>제목/);
});
