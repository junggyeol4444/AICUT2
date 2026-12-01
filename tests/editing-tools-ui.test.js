import test from 'node:test';
import assert from 'node:assert/strict';
import { alignmentReferencePayload, alignmentResultSummary } from '../src/alignment-reference.js';
import { colorGradePayload, fontCandidatesPayload, fontCandidatesHtml } from '../src/font-candidates.js';
import { pictureEffectsHtml, pictureEffectsPayload } from '../src/picture-effects.js';

const escape = value => String(value ?? '').replaceAll('&','&amp;').replaceAll('<','&lt;');
function fakeRoot(values) {
  // Minimal element lookup for [data-*="key"] selectors used by the payload readers.
  return {querySelector(selector) {
    const match = selector.match(/\[([a-z-]+)="([^"]+)"\]/);
    const key = match && `${match[1]}:${match[2]}`;
    return key in values ? {value: values[key]} : null;
  }, querySelectorAll(selector) {
    const attribute = selector.match(/\[([a-z-]+)\]/)?.[1];
    return Object.entries(values).filter(([key]) => key.startsWith(attribute + ':'))
      .map(([key, value]) => ({value, dataset: {[attribute.replace(/^data-/, '').replace(/-([a-z])/g, (_, c) => c.toUpperCase())]: key.split(':')[1]}}));
  }};
}

test('word boundaries are parsed from user lines and left out when empty', () => {
  assert.equal(alignmentReferencePayload('', '', '0'), null);
  assert.deepEqual(alignmentReferencePayload('/clip.wav', '안녕하세요,0.4,1\n 여러분 ,1.1,1.5', '1'), {
    alignment_audio:'/clip.wav', alignment_track_index:1,
    alignment_reference:{words:[{text:'안녕하세요',start_sec:.4,end_sec:1},{text:'여러분',start_sec:1.1,end_sec:1.5}]}});
  assert.throws(() => alignmentReferencePayload('/clip.wav', '두 단어,0,1'), /1번째/);
  assert.throws(() => alignmentReferencePayload('/clip.wav', 'a,0,1\nb,0.5,2'), /겹치지/);
  assert.throws(() => alignmentReferencePayload('', 'a,0,1'), /음성 파일/);
  assert.match(alignmentResultSummary({compared_word_count:2,word_count:2,mean_boundary_error_ms:30,max_boundary_error_ms:60}), /평균 경계 오차 30ms/);
  assert.match(alignmentResultSummary({compared_word_count:1,word_count:2}), /정렬 1\/2단어/);
});

test('color pairs and font regions are validated before any request', () => {
  const color = fakeRoot({'data-color-field:source_path':'/a.mp4','data-color-field:output_path':'/b.mp4',
    'data-color-field:pairs':'1,2\n3.5, 4'});
  assert.deepEqual(colorGradePayload(color).pairs, [{source_sec:1,output_sec:2},{source_sec:3.5,output_sec:4}]);
  const single = fakeRoot({'data-color-field:source_path':'/a.mp4','data-color-field:output_path':'/b.mp4',
    'data-color-field:pairs':'1,2'});
  assert.throws(() => colorGradePayload(single), /두 개 이상/);
  const font = fakeRoot({'data-font-field:video_path':'/b.mp4','data-font-field:time_sec':'4','data-font-field:text':'자막',
    'data-font-box:x':'10','data-font-box:y':'900','data-font-box:width':'400','data-font-box:height':'80'});
  assert.deepEqual(fontCandidatesPayload(font), {video_path:'/b.mp4',time_sec:4,text:'자막',box:{x:10,y:900,width:400,height:80}});
  const html = fontCandidatesHtml({compared_font_count:3,candidates:[{font_name:'<글꼴>',shape_similarity:.8}],limitation:'확정 아님'}, escape);
  assert.match(html, /&lt;글꼴>/);
  assert.match(html, /확률이 아닙니다/);
});

test('picture options only include values the user typed', () => {
  assert.match(pictureEffectsHtml({playback_rate:.5,color_grade:{contrast:1.1}}, escape), /value="1.1"/);
  const empty = {querySelectorAll: () => [], querySelector: () => ({value:''})};
  assert.deepEqual(pictureEffectsPayload(empty), {});
  const rate = {querySelectorAll: () => [], querySelector: () => ({value:'1'})};
  assert.throws(() => pictureEffectsPayload(rate), /0\.25 이상 1 미만/);
});

test('a style transition needs a supported type and a duration', () => {
  const panel = values => ({querySelectorAll: () => [], querySelector: selector => ({value: values[selector] ?? ''})});
  assert.deepEqual(pictureEffectsPayload(panel({'[data-cross-transition-type]':'cross_dissolve',
    '[data-cross-transition-duration]':'0.5'})), {cross_transition:{type:'cross_dissolve', duration_sec:0.5}});
  assert.throws(() => pictureEffectsPayload(panel({'[data-cross-transition-type]':'wipe_left'})), /0\.04~3초/);
  assert.throws(() => pictureEffectsPayload(panel({'[data-cross-transition-duration]':'1'})), /전환 종류를 선택/);
  assert.match(pictureEffectsHtml({cross_transition:{type:'wipe_left', duration_sec:0.4}}, escape),
    /value="wipe_left" selected/);
});

test('social uploads require review, a target and Instagram public consent', async () => {
  const { socialUploadPayload, socialAccountsHtml } = await import('../src/social-accounts.js');
  const base = {episode_id:'e', platform:'tiktok', caption:'c', reviewed:true};
  assert.deepEqual(socialUploadPayload(base), {episode_id:'e', platform:'tiktok', caption:'c'});
  assert.throws(() => socialUploadPayload({...base, reviewed:false}), /검수/);
  assert.throws(() => socialUploadPayload({...base, platform:'facebook'}), /페이지 또는 계정/);
  assert.deepEqual(socialUploadPayload({...base, platform:'facebook', target_id:'1', publish:false}),
    {episode_id:'e', platform:'facebook', caption:'c', target_id:'1', publish:false});
  assert.throws(() => socialUploadPayload({...base, platform:'instagram', target_id:'178'}), /공개 게시/);
  assert.equal(socialUploadPayload({...base, platform:'instagram', target_id:'178', confirm_public:true}).confirm_public, true);
  assert.match(socialAccountsHtml({tiktok:{configured:true}}, escape), /data-social-connect="tiktok" >/);
  assert.doesNotMatch(socialAccountsHtml({}, escape), /연동 미완료/);
});
