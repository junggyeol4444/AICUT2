import test from 'node:test';
import assert from 'node:assert/strict';
import {formatLearningTime, learningMatchRow, fadeReviewHtml, fadeCoverageHtml} from '../src/learning-review.js';

test('paired fade review lists each saved source/output frame and requires explicit selection', () => {
  const observation = {parameters:{transition_type:'fade_out', duration_sec:.3, frame_samples:[
    {output_time_sec:2, source_time_sec:9.96}, {output_time_sec:2.1, source_time_sec:10.08},
    {output_time_sec:2.3, source_time_sec:10.29}]}, source_comparison:{match:{output_text:'<끝>'}}};
  const html = fadeReviewHtml(observation, 5, text=>text.replace('<','&lt;').replace('>','&gt;'));
  assert.match(html, /검정으로 어두워짐 · 표본 간 0\.3초/);
  assert.match(html, /완성본 00:00:02\.1 · 원본 00:00:10\.08/);
  assert.match(html, /&lt;끝&gt;/);
  assert.match(html, /data-visual-preview="source"/);
  assert.match(html, /data-visual-preview="output"/);
  assert.match(html, /data-style-observation="5"/);
  assert.doesNotMatch(html, /checked/);
  assert.doesNotMatch(fadeReviewHtml({parameters:{}}, 5, String), /checkbox/);
  assert.equal(fadeCoverageHtml({},[]),'');
  assert.match(fadeCoverageHtml({paired_fades:{examined_windows:0}},[]),/비교를 마친 구간이 없습니다/);
  assert.match(fadeCoverageHtml({paired_fades:{examined_windows:2}},[
    {kind:'transition',basis:'sampled_visual_model'}, {kind:'transition',basis:'paired_fade_samples'}]),
    /2곳.*후보 1개/);
});

test('comparison times preserve short segment boundaries and hours',()=>{
  assert.equal(formatLearningTime(1.2),'00:00:01.2');
  assert.equal(formatLearningTime(1.8),'00:00:01.8');
  assert.equal(formatLearningTime(3661.0125),'01:01:01.0125');
  assert.equal(formatLearningTime(0),'00:00:00');
  assert.equal(formatLearningTime(null),'시각 정보 없음');
  assert.equal(formatLearningTime(-1),'시각 정보 없음');
});

test('word-timed speech matches show both observed lengths and keep repeated candidates selectable', () => {
  const match = {source_start_sec: 70.55, source_end_sec: 71.65, output_start_sec: 2, output_end_sec: 2.6,
    source_text: '<원본>', output_text: '완성', similarity: 1, alternative_count: 2,
    word_alignment: [{source_start_sec: 70.55, source_end_sec: 71, output_start_sec: 2, output_end_sec: 2.2},
      {source_start_sec: 71, source_end_sec: 71.65, output_start_sec: 2.2, output_end_sec: 2.6}]};
  const html = learningMatchRow(match, 3, text => text.replaceAll('<', '&lt;').replaceAll('>', '&gt;'));
  assert.match(html, /단어 2개의 발화 시각 대응/);
  assert.match(html, /구간 길이 1\.1초/);
  assert.match(html, /구간 길이 0\.6초/);
  assert.match(html, /원본 후보 2개/);
  assert.match(html, /type="checkbox" data-match="3"/);
  assert.match(html, /&lt;원본&gt;/);
  assert.doesNotMatch(html, /배속|문장 유사도|checked/);
});

test('old and incomplete alignments retain the sentence similarity label', () => {
  const row = {source_text: '대사', output_text: '대사', similarity: 1, alternative_count: 1};
  for (const pairs of [undefined, [], [null]]) {
    const html = learningMatchRow({...row, word_alignment: pairs}, 0, text => text);
    assert.match(html, /문장 유사도 100%/);
    assert.match(html, /시각 정보 없음/);
    assert.doesNotMatch(html, /단어 순서 일치|NaN|원본 후보/);
  }
});
