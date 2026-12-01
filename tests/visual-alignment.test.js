import test from 'node:test';
import assert from 'node:assert/strict';
import {visualSearchOptions, visualAlignmentCoverageHtml, visualAlignmentCandidateHtml} from '../src/visual-alignment.js';

test('source frame search requires explicit user settings only when enabled',()=>{
  assert.deepEqual(visualSearchOptions(false,'',''),{search_visual_alignment:false});
  assert.throws(()=>visualSearchOptions(true,'','2'),/간격/);
  assert.throws(()=>visualSearchOptions(true,'5','1.5'),/후보/);
  assert.deepEqual(visualSearchOptions(true,'12.5','3'),{
    search_visual_alignment:true,source_visual_interval_sec:12.5,visual_candidates_per_frame:3});
});

test('candidate UI shows separate sampled times and does not claim an exact match',()=>{
  const escape=value=>String(value).replaceAll('<','&lt;');
  const coverage=visualAlignmentCoverageHtml({visual_alignment_search:{status:'candidate_only',
    sampled_source_frames:12,unusable_source_frames:2}},escape);
  assert.ok(coverage.includes('원본 화면 12개'));
  const html=visualAlignmentCandidateHtml({kind:'visual_alignment_candidate',parameters:{
    output_time_sec:10,source_time_sec:900,rank:1,similarity:.7}},4,escape,value=>`${value}초`);
  assert.ok(html.includes('완성본 10초 (10초) · 원본 900초 (900초)'));
  assert.ok(html.includes('일치 확률이 아닙니다'));
  assert.ok(html.includes('data-style-observation="4"'));
  assert.ok(html.includes('data-visual-preview="source"'));
  assert.ok(html.includes('data-visual-preview="output"'));
  assert.ok(html.includes('data-observation-index="4"'));
});
