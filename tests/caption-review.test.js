import test from 'node:test';
import assert from 'node:assert/strict';
import { captionReviewPageHtml } from '../src/caption-review.js';
import { subtitleLearningApplicationHtml } from '../src/production-knowledge.js';

test('only a saved caption snapshot opens the review, and reference text stays escaped',()=>{
  const escape=value=>String(value).replaceAll('<','&lt;');
  const application={status:'rendered_with_observations', phrase_count:2, applied_phrase_count:1,
    fallback_phrase_count:0, review_id:'a'.repeat(32)};
  assert.match(subtitleLearningApplicationHtml(application,'COMPLETE',escape),/data-caption-review/);
  assert.doesNotMatch(subtitleLearningApplicationHtml(application,'RUNNING',escape),/data-caption-review/);
  const html=captionReviewPageHtml({items:[
    {text:'<대사>', applied:true, reason:'<강조>', reference_caption:'<다른 영상>', start_sec:1.25,end_sec:2}
  ], offset:0,total:2,next_offset:1,previous_offset:null},escape);
  assert.match(html,/00:00:01.25/);
  assert.match(html,/data-caption-offset="1"/);
  assert.doesNotMatch(html,/<대사>|<강조>|<다른 영상>|이전 구절/);
  assert.match(html,/&lt;다른 영상>/);
});
