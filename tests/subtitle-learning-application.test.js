import test from 'node:test';
import assert from 'node:assert/strict';
import { subtitleLearningApplicationHtml as render, learningApplicationHtml, visualSourceComparisonLabel } from '../src/production-knowledge.js';

test('visual observations explain whether a source comparison is only a draft',()=>{
  assert.match(visualSourceComparisonLabel({source_time_sec:4.5,limitation:'대사 대응 초안입니다.'}),/원본 약 4\.50초 · 대사 대응 초안/);
  assert.equal(visualSourceComparisonLabel({status:'unreviewed_match',limitation:'원본 연결은 확인되지 않았습니다.'}),'원본 연결은 확인되지 않았습니다.');
  assert.equal(visualSourceComparisonLabel(null),'');
});

test('subtitle application display follows render completion', () => {
  const application={status:'rendered_with_style'};
  assert.match(render(application,'COMPLETE'), /저장을 완료/);
  assert.match(render(application,'COMPLETE'), /폰트가 설치되어 실제로 표시되는지 확인/);
  for (const status of ['RUNNING','FAILED','CANCELLED','PENDING']) {
    assert.match(render(application,status), /완료되지 않아/);
    assert.doesNotMatch(render(application,status), /저장을 완료/);
  }
  assert.match(render({status:'no_subtitle_cues'},'COMPLETE'), /자막이 없었습니다/);
  assert.match(render({status:'external_subtitles'},'COMPLETE'), /외부 자막/);
  assert.equal(render(null,'COMPLETE'),'');
});

test('legacy subtitle and story decisions are not presented as audio or visual effects', () => {
  const entry=(kind)=>({action:'UNAVAILABLE',reference:{observation:{kind,description:kind}},reason:'reason'});
  assert.equal(learningApplicationHtml([entry('subtitle'),entry('pacing')],String),'');
  const html=learningApplicationHtml([entry('subtitle'),entry('audio')],String);
  assert.match(html,/audio/);
  assert.doesNotMatch(html,/subtitle/);
});

test('counts distinguish matched, unmatched and failed subtitle comparisons on a saved video', () => {
  const application={status:'rendered_with_observations',phrase_count:7,applied_phrase_count:4,
    fallback_phrase_count:2,decision_status:'partial_fallback',selection_error:'<모델 연결 오류>'};
  const escape=text=>text.replaceAll('<','&lt;').replaceAll('>','&gt;');
  const saved=render(application,'COMPLETE',escape);
  assert.match(saved,/7구절 중 4구절/);
  assert.match(saved,/비교를 마치지 못한 2구절/);
  assert.match(saved,/선택되지 않은 1구절/);
  assert.match(saved,/&lt;모델 연결 오류&gt;/);
  assert.doesNotMatch(render(application,'FAILED',escape),/4구절|연결 오류/);
  assert.doesNotMatch(render({...application,fallback_phrase_count:8},'COMPLETE',escape),/4구절|기본 모양/);
  const noReference=render({...application,status:'default_subtitles',applied_phrase_count:0,
    fallback_phrase_count:0,decision_status:'no_observations'},'COMPLETE',escape);
  assert.match(noReference,/적용할 수 있는 자막 예시가 없습니다/);
  assert.doesNotMatch(noReference,/모델 연결 오류|학습 예시에서 관찰한 모양을 적용했습니다/);
});

test('legacy unrelated effect attribution is not displayed as applied', () => {
  const wrong={action:'PLANNED',reference:{observation:{kind:'audio',description:'음악'}},
               effects:[{kind:'zoom_cuts',index:0}],reason:'잘못된 연결'};
  assert.equal(learningApplicationHtml([wrong],String),'');
  const right={...wrong,effects:[{kind:'music_ranges',index:0}]};
  assert.match(learningApplicationHtml([right],String),/효과 계획에 반영/);
});

test('review shows monochrome cut position in retained playback order', () => {
  const entry={action:'PLANNED',reference:{observation:{kind:'color',description:'결과 장면의 흑백'}},
    effects:[{kind:'monochrome_cuts',index:0,placement:3}],reason:'결과를 되돌아보는 대사'};
  assert.match(learningApplicationHtml([entry],String),/흑백으로 기획한 컷 · 4번/);
  assert.doesNotMatch(learningApplicationHtml([{...entry,action:'SKIP',effects:[]}],String),/흑백으로 기획한 컷/);
});
