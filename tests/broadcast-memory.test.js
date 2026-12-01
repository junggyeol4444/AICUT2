import test from 'node:test';
import assert from 'node:assert/strict';
import { broadcastMemoryHtml } from '../src/broadcast-memory.js';
import { learningApplicationHtml, topicComparisonNotice, audioDiscoveryErrorNotice, understandingContextNotice, understandingContextStatusNotice, pendingStyleEffectStatus, isCurrentVideoSaved, mixedCandidateComparisonNotice, jointSelectionNotice, replayOccurrenceNotice, learnedDialogueReuseNotice, mixedVisualSupportHtml, sourceRetrievalHtml } from '../src/production-knowledge.js';

test('a learned fade shows the measured duration and retained destination boundary only when planned',()=>{
  const item={action:'PLANNED',reference:{observation:{kind:'transition'},
    measured_fade:{transition_type:'fade_out',duration_sec:.24}},
    effects:[{kind:'fade_out_cuts',placement:1,duration_sec:.24}]};
  assert.match(learningApplicationHtml([item],String),/완성본 2번 컷 끝 · 검은 화면으로 어두워짐 · 0.24초/);
  assert.doesNotMatch(learningApplicationHtml([{...item,action:'SKIP'}],String),/완성본 2번 컷/);
});

test('effect replanning never labels an older saved file as containing the new effects',()=>{
  assert.equal(pendingStyleEffectStatus({},'COMPLETE',true),null);
  const planned={style_effect_plan_pending_render:true};
  const old=pendingStyleEffectStatus(planned,'COMPLETE',true);
  assert.equal(old.label,'새 효과 저장 필요');
  assert.match(old.message,/기존 영상에는 반영되지 않았/);
  assert.match(pendingStyleEffectStatus(planned,'RUNNING',false).message,/완료되기 전/);
  assert.equal(pendingStyleEffectStatus(planned,'FAILED',false).label,'새 효과 저장 재시도 필요');
  assert.equal(pendingStyleEffectStatus(planned,'CANCELLED',false).label,'새 효과 저장 재시도 필요');
  assert.match(pendingStyleEffectStatus(planned,'PENDING',false).message,/저장이 완료된 뒤/);
  assert.equal(isCurrentVideoSaved({render_status:'COMPLETE',output_mp4_path:'E:/old.mp4',metadata:planned}),false);
  assert.equal(isCurrentVideoSaved({render_status:'COMPLETE',output_mp4_path:'E:/current.mp4',metadata:{}}),true);
  assert.equal(isCurrentVideoSaved({render_status:'COMPLETE',output_mp4_path:'',metadata:{}}),false);
  assert.equal(isCurrentVideoSaved({render_status:'FAILED',output_mp4_path:'E:/old.mp4',metadata:planned}),false);
});

test('excluded understanding context is visible on the video and current empty-result status only',()=>{
  const escape=value=>String(value).replaceAll('<','&lt;');
  const reason='화면 분석을 꺼서 <이전 요약>을 사용하지 않았습니다. 대사·소리 맥락도 함께 제외됩니다.';
  const notice=understandingContextNotice({understanding_context_exclusion:reason},escape);
  assert.ok(notice.includes('&lt;이전 요약>'));
  assert.ok(notice.includes('대사·소리 맥락'));
  assert.equal(understandingContextNotice({},escape),'');
  const message='새 영상은 없지만 출처를 확인할 수 없는 장기 이해 요약을 제외해 콘텐츠 없음으로 확정하지 않았습니다.';
  const logs=[{stage:'EVALUATING',message}];
  const status=understandingContextStatusNotice('EVALUATING',false,logs);
  assert.ok(status.includes('화면 분석을 꺼서'));
  assert.ok(status.includes('대사·소리 맥락'));
  assert.ok(status.includes('콘텐츠가 없다고 확정하지 않았습니다'));
  assert.equal(understandingContextStatusNotice('EVALUATING',true,logs),'');
  assert.equal(understandingContextStatusNotice('PLANNING',false,logs),'');
  assert.equal(understandingContextStatusNotice('EVALUATING',false,[{stage:'EVALUATING',message:'다른 실행'},...logs]),'');
});

test('audio discovery failure is shown safely to the user',()=>{
  const escape=value=>String(value).replaceAll('<','&lt;');
  assert.ok(audioDiscoveryErrorNotice({audio_discovery_error:'<확인 실패>'},escape).includes('&lt;확인 실패>'));
  assert.equal(audioDiscoveryErrorNotice({},escape),'');
});

test('replay selection distinguishes approved decisions from a held proposal',()=>{
  const escape=value=>String(value).replaceAll('<','&lt;');
  const decisions=[{playback_position:3,source_start_sec:1,action:'REMOVE',reason:'<반복>'}];
  const approved=replayOccurrenceNotice({editorial_review:{replay_occurrence_review:{decision:'APPROVE',decisions}}},escape);
  assert.ok(approved.includes('3번째 등장 · 1차 제외 판단'));
  assert.ok(approved.includes('&lt;반복>'));
  assert.ok(approved.includes('품질 검수 결과는 아닙니다'));
  const held=replayOccurrenceNotice({editorial_review:{replay_occurrence_review:{decision:'UNCERTAIN',decisions,reason:'불명확'}}},escape);
  assert.ok(held.includes('기존 구성을 유지'));
  assert.ok(!held.includes('3번째 등장 · 1차 제외 판단'));
  const partial=replayOccurrenceNotice({editorial_review:{replay_occurrence_review:{decision:'APPROVE',scope:'partial_model_limit',decisions}}},escape);
  assert.ok(partial.includes('전체 맥락을 동시에 보지 못했습니다'));
});

test('learned dialogue shows reviewed utterances still in the chapter plan',()=>{
  const escape = text => text.replaceAll('<','&lt;');
  const placement = {evidence_id:'reprise-1', utterance_id:'u2', after_chapter_id:'e1',
    quote:'<연결> 복구', role:'제안 당시 역할', example_id:'pair-1'};
  const chapter = {evidence_id:'reprise-1', role:'<현재 역할>', anchor_dialogue:[{id:2,text:placement.quote}],
    learned_dialogue_reuse:{source_utterance_id:'u2',after_chapter_id:'e1',example_id:'pair-1'}};
  function render(changes = {}) {
    return learnedDialogueReuseNotice({chapter_plan:[{evidence_id:'e0'},{evidence_id:'e1'}, {...chapter,...changes}],
      learned_dialogue_reuse_review:{decision:'APPROVE',placements:[placement]}},escape);
  }
  assert.match(render(),/대사 구성 3번째 장 · “&lt;연결> 복구”/);
  assert.match(render(),/&lt;현재 역할>/);
  assert.doesNotMatch(render(),/제안 당시 역할|<연결>/);
  for (const changes of [{evidence_id:'other'}, {learned_dialogue_reuse:null},
    {learned_dialogue_reuse:{...chapter.learned_dialogue_reuse,example_id:'other'}},
    {learned_dialogue_reuse:{...chapter.learned_dialogue_reuse,after_chapter_id:'other'}},
    {learned_dialogue_reuse:{...chapter.learned_dialogue_reuse,source_utterance_id:'u8'}},
    {anchor_dialogue:[{id:2,text:'다른 대사'}]}]) {
    assert.equal(render(changes),'');
  }
});

test('learned dialogue fallback explains why the original edit was kept',()=>{
  const escape = text => text.replaceAll('<','&lt;');
  assert.equal(learnedDialogueReuseNotice({},escape),'');
  for (const [decision,label] of [['SKIP','생략'],['REJECT','제외'],['UNCERTAIN','보류']]) {
    const html = learnedDialogueReuseNotice({learned_dialogue_reuse_review:{decision,reason:'<판단 이유>',
      placements:[{quote:'제외된 대사'}]}},escape);
    assert.ok(html.includes(label));
    assert.ok(html.includes('&lt;판단 이유>'));
    assert.doesNotMatch(html,/제외된 대사|다시 배치한 대사/);
  }
});

test('joint selection tells the user whether comparison succeeded',()=>{
  const escape=value=>String(value).replaceAll('<','&lt;');
  const ok=jointSelectionNotice({joint_candidate_selection:{decision:'APPROVE',reason:'근거 검토'}},escape);
  assert.ok(ok.includes('함께 비교했습니다'));
  const held=jointSelectionNotice({joint_candidate_selection:{decision:'UNCERTAIN',reason:'<입력 초과>'}},escape);
  assert.ok(held.includes('확정하지 못해'));
  assert.ok(held.includes('&lt;입력 초과>'));
  const split=jointSelectionNotice({joint_candidate_selection:{decision:'APPROVE',scope:'partial'}},escape);
  assert.ok(split.includes('나누어 비교'));
  const sound=jointSelectionNotice({joint_candidate_selection:{decision:'APPROVE',audio_context_used:true}},escape);
  assert.ok(sound.includes('소리 관찰도 참고'));
  assert.ok(sound.includes('확정하지 않습니다'));
});

test('joint decisions show each repeated occurrence without claiming final review',()=>{
  const escape=value=>String(value).replaceAll('<','&lt;');
  const metadata={joint_candidate_selection:{decision:'APPROVE',
    speech_occurrences:[{id:'0@0',source_id:0,playback_position:1,source_start_sec:3},
                        {id:'0@1',source_id:0,playback_position:3,source_start_sec:3}],
    speech:[{id:'0@0',action:'KEEP',reason:'시작'},
            {id:'0@1',action:'REMOVE',reason:'<반복 제외>'}]}};
  const output=jointSelectionNotice(metadata,escape);
  assert.ok(output.includes('1번째 등장 · 1차 유지 판단'));
  assert.ok(output.includes('3번째 등장 · 1차 제외 판단'));
  assert.ok(output.includes('&lt;반복 제외>'));
  assert.ok(output.includes('후속')||output.includes('이후 반복·장별 검토'));
  const held=jointSelectionNotice({joint_candidate_selection:{...metadata.joint_candidate_selection,
                                   decision:'UNCERTAIN'}},escape);
  assert.ok(!held.includes('1차 제외 판단'));
});

const escape=v=>String(v??'').replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;');

test('partial topic comparisons ask for human review without claiming success',()=>{
  const notice=topicComparisonNotice('partial');
  assert.ok(notice.includes('나누어 비교'));
  assert.ok(notice.includes('놓쳤을 수'));
  assert.ok(notice.includes('검수'));
  assert.equal(topicComparisonNotice('complete'),'');
});

test('mixed candidate comparison states its limits and escapes errors',()=>{
  assert.match(mixedCandidateComparisonNotice({mixed_candidate_comparison_scope:'partial'},escape),/놓쳤을 수/);
  assert.match(mixedCandidateComparisonNotice({mixed_candidate_comparison_scope:'complete'},escape),/가설/);
  assert.equal(mixedCandidateComparisonNotice({},escape),'');
  const notice=mixedCandidateComparisonNotice({mixed_candidate_comparison_error:'<오류>'},escape);
  assert.ok(notice.includes('&lt;오류&gt;'));
  assert.ok(!notice.includes('<오류>'));
});

test('supporting visual evidence is shown as part of the existing footage',()=>{
  const metadata={mixed_visual_support_review:{decision:'APPROVE'},mixed_visual_support:[
    {start_sec:4.5,end_sec:5.5,role:'<대화 중>',connection:'같은 물건'}]};
  const html=mixedVisualSupportHtml(metadata,escape);
  assert.ok(html.includes('별도 장면을 반복 추가하지 않았습니다'));
  assert.ok(html.includes('재생 검수'));
  assert.ok(html.includes('&lt;대화 중&gt;'));
  assert.equal(mixedVisualSupportHtml({...metadata,mixed_visual_support_review:{decision:'REJECT'}},escape),'');
  const single=mixedVisualSupportHtml({...metadata,mixed_visual_support:[{start_sec:5,end_sec:5}]},escape);
  assert.ok(single.includes('원본 5.0초'));
  assert.ok(!single.includes('5.0–5.0'));
});

test('source search distinguishes first review from the final edit',()=>{
  const html=sourceRetrievalHtml({scope:'partial',speech:[{start_sec:1,end_sec:2,decision:'APPROVE',
    quote:'<대사>',reason:'맥락'}],visual:[{source:{source_time_sec:90},quote:'화면',reason:'가능성'}]},escape);
  assert.ok(html.includes('1차 검토'));
  assert.ok(html.includes('일부 놓쳤을 수'));
  assert.ok(html.includes('추가 검토가 필요한 후보'));
  assert.ok(html.includes('&lt;대사&gt;'));
  assert.ok(!html.includes('<대사>'));
});

test('sound evidence explains model scores and missing audio without claiming certainty',()=>{
  const steps=[{step:'UNDERSTANDING_000000',status:'COMPLETE',output:{summary:'맥락',memory:{records:{event:{
    description:'상황',start_sec:1,end_sec:4,evidence:[
      {modality:'AUDIO',kind:'AUDIO_TEXT_SIMILARITY',track_index:1,start_sec:1,end_sec:2,
       payload:{ranked_descriptions:[{description:'<웃음>',score:1.25}],limitation:'후보'}},
      {modality:'AUDIO',kind:'AUDIO_COVERAGE_GAP',start_sec:2,end_sec:4,payload:{reason:'트랙 종료'}}]}}}}}];
  const html=broadcastMemoryHtml(steps,escape,String,true);
  assert.ok(html.includes('&lt;웃음&gt; (1.25)'));
  assert.ok(html.includes('확률이나 사건의 확정 결과가 아닙니다'));
  assert.ok(html.includes('소리 분석 누락'));
  assert.ok(html.includes('무음으로 판단하지 않습니다'));
});

test('broadcast context shows completed evidence and escapes transcript content',()=>{
  const steps=[{step:'UNDERSTANDING_000000',status:'COMPLETE',output:{summary:'<script>bad</script>',memory:{records:{
    old:{description:'준비',start_sec:0,end_sec:1,connections:[]},
    next:{description:'시도',start_sec:9,end_sec:10,unresolved:'결과 미확인',connections:[{record_id:'old',relationship:'후속'}]},
  }}}},{step:'UNDERSTANDING_000001',status:'RUNNING',output:{summary:'아직 완료 안 됨'}}];
  const html=broadcastMemoryHtml(steps,escape,String,true);
  assert.ok(html.includes('data-broadcast-memory open'));
  assert.ok(html.includes('준비 → 후속'));
  assert.ok(html.includes('결과 미확인'));
  assert.ok(!html.includes('<script>'));
  assert.ok(!html.includes('아직 완료 안 됨'));
});

test('learning application distinguishes an unsupported effect from planned output',()=>{
  const html=learningApplicationHtml([{action:'UNAVAILABLE',reason:'<b>없는 효과</b>',reference:{observation:{kind:'transition',description:'전환'}}}],escape);
  assert.ok(html.includes('현재 효과 설정으로 구현할 수 없음'));
  assert.ok(html.includes('&lt;b&gt;없는 효과'));
  assert.ok(!html.includes('효과 계획에 반영'));
  assert.equal(learningApplicationHtml([],escape),'');
});

test('context exposes spoken and sampled visual evidence without claiming continuous coverage',()=>{
  const steps=[{step:'UNDERSTANDING_000000',status:'COMPLETE',output:{summary:'상황',memory:{records:{
    one:{description:'기록',start_sec:1,end_sec:4,evidence:[
      {modality:'STT',start_sec:1,end_sec:3,payload:{text:'<b>대사</b>'},text_fragment:{offset:0}},
      {modality:'VISION',start_sec:4,end_sec:4.00001,payload:{source_time_sec:4,
        visible:'<img>장치',uncertain:'작동 여부 불명',coverage:'single_frame_only'}},
    ]},
  }}}}];
  const html=broadcastMemoryHtml(steps,escape,String,false,new Set(['one']));
  assert.ok(html.includes('data-memory-evidence="one" open'));
  assert.ok(html.includes('실제 대사'));
  assert.ok(html.includes('원본 대사 전체 범위'));
  assert.ok(html.includes('한 시점의 화면 관찰'));
  assert.ok(html.includes('작동 여부 불명'));
  assert.ok(html.includes('&lt;img&gt;'));
  assert.ok(!html.includes('<img>'));
});
