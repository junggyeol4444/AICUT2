import { formatLearningTime } from './learning-review.js';

export function productionKnowledgeHtml(knowledge, escape, chapters = []) {
  if(!Array.isArray(knowledge)||!knowledge.length)return '';
  return `<div class="output-path-label">제작 지식 참고 판단</div><p>현재 콘텐츠를 기획할 때 내린 판단입니다.</p>${knowledge.map(item=>{
    const pattern=item.pattern||{};
    const source=pattern.source==='approved_channel_strategy'
      ? `내 채널 성과 전략 · 버전 ${escape(pattern.version_number)} · ` : '';
    const events=Array.isArray(item.source_events) ? item.source_events :
      chapters.filter(chapter=>item.source_evidence_ids?.includes(chapter.evidence_id));
    const evidence=events.flatMap(event=>(event.source_ranges || []).filter(span=>
      Number.isFinite(span.start_sec) && Number.isFinite(span.end_sec) && span.start_sec>=0 && span.end_sec>span.start_sec
    ).map(span=>`<li>${escape(event.summary || event.role || '원본 장면')} · ${formatLearningTime(span.start_sec)}–${formatLearningTime(span.end_sec)}</li>`));
    return `<p><b>${source}${escape(pattern.title||'제작 패턴')}</b> · ${item.action==='APPLY'?'참고하기로 판단':'적용하지 않기로 판단'}<br>${escape(item.reason||'')}</p>
      ${evidence.length?`<details><summary>기획 판단과 연결된 원본 구간</summary><ul>${evidence.join('')}</ul></details>`:''}`;
  }).join('')}`;
}

export function topicComparisonNotice(scope) {
  if(scope!=='partial')return '';
  return '<p class="warning-text">방송의 사건이 많아 나누어 비교했습니다. 떨어진 사건 사이의 연결을 일부 놓쳤을 수 있으니 영상 검수 때 확인해 주세요.</p>';
}

export function audioDiscoveryErrorNotice(metadata, escape) {
  const reason=metadata?.audio_discovery_error;
  return typeof reason==='string'&&reason.trim()
    ? `<p class="warning-text">${escape(reason)}</p>` : '';
}

export function understandingContextNotice(metadata, escape) {
  const reason=metadata?.understanding_context_exclusion;
  return typeof reason==='string'&&reason.trim()
    ? `<p class="warning-text">${escape(reason)}</p>` : '';
}

export function understandingContextStatusNotice(status, running, logs) {
  const latest=Array.isArray(logs)?logs[0]:null;
  if(running||status!=='EVALUATING'||latest?.stage!=='EVALUATING'||
     latest.message!=='새 영상은 없지만 출처를 확인할 수 없는 장기 이해 요약을 제외해 콘텐츠 없음으로 확정하지 않았습니다.')return '';
  return '<p class="warning-text">화면 분석을 꺼서 출처를 구분할 수 없는 이전 방송 이해 요약을 이번 기획에 사용하지 않았습니다. 그 요약에 포함된 대사·소리 맥락도 함께 제외됐을 수 있습니다. 저장된 자료는 유지됩니다. 새 영상이 없더라도 콘텐츠가 없다고 확정하지 않았습니다.</p>';
}

export function pendingStyleEffectStatus(metadata, renderStatus, hasSavedVideo) {
  if(metadata?.style_effect_plan_pending_render!==true)return null;
  if(renderStatus==='RUNNING')return {label:'새 효과 저장 중',message:'새 효과 계획을 영상에 저장하고 있습니다. 저장이 완료되기 전까지 적용 여부를 확인할 수 없습니다.'};
  if(renderStatus==='FAILED'||renderStatus==='CANCELLED')return {label:'새 효과 저장 재시도 필요',message:'새 효과 계획의 영상 저장이 완료되지 않았습니다. 다시 저장한 뒤 확인해 주세요.'};
  return {label:'새 효과 저장 필요',message:hasSavedVideo
    ?'새 효과가 계획됐습니다. 현재 재생할 수 있는 기존 영상에는 반영되지 않았으므로 이 영상을 다시 저장해 주세요.'
    :'새 효과가 계획됐습니다. 영상 저장이 완료된 뒤 적용 결과를 확인해 주세요.'};
}

// A saved older file is not the current edit while a revised effect plan is pending.
export function isCurrentVideoSaved(episode) {
  return Boolean(episode?.render_status==='COMPLETE' && episode.output_mp4_path &&
    episode.metadata?.style_effect_plan_pending_render!==true);
}

export function mixedCandidateComparisonNotice(metadata, escape) {
  if(metadata?.mixed_candidate_comparison_error)
    return `<p class="warning-text">대사·화면 후보 관계 검토: ${escape(metadata.mixed_candidate_comparison_error)}</p>`;
  if(!['partial','complete'].includes(metadata?.mixed_candidate_comparison_scope))return '';
  const limitation=metadata.mixed_candidate_comparison_scope==='partial'
    ? '후보를 나누어 비교해 연결을 일부 놓쳤을 수 있습니다. ' : '';
  return `<p>${limitation}대사와 화면의 관계는 기획을 위한 가설입니다. 화면 장면의 선택과 실제 움직임은 별도로 확인해야 합니다.</p>`;
}

export function jointSelectionNotice(metadata, escape) {
  const selection=metadata?.joint_candidate_selection;
  if(!selection||typeof selection!=='object')return '';
  const approved=selection.decision==='APPROVE';
  const limited=selection.scope==='partial'
    ? ' 후보를 나누어 비교해 전체 맥락을 동시에 보지 못했습니다.' : '';
  const audio=selection.audio_context_used
    ? ' 같은 시각의 소리 관찰도 참고했습니다. 유사도 점수는 소리 종류나 사건을 확정하지 않습니다.' : '';
  const message=approved
    ? '대사와 화면 후보를 함께 비교했습니다. 최종 편집과 화면 경계는 후속 검토 결과를 따릅니다.'
    : '대사와 화면 후보의 공동 선택을 확정하지 못해 기존 편집을 유지했습니다.';
  let repeated='';
  if(approved&&Array.isArray(selection.speech_occurrences)&&Array.isArray(selection.speech)){
    const counts=new Map();
    for(const item of selection.speech_occurrences){
      if(Number.isInteger(item?.source_id))counts.set(item.source_id,(counts.get(item.source_id)||0)+1);
    }
    const decisions=new Map(selection.speech.filter(item=>item&&typeof item.id==='string'&&['KEEP','REMOVE'].includes(item.action))
      .map(item=>[item.id,item]));
    const items=selection.speech_occurrences.filter(item=>(counts.get(item?.source_id)||0)>1&&
      Number.isInteger(item?.playback_position)&&decisions.has(item.id));
    if(items.length)repeated=`<div class="output-path-label">공동 기획의 반복 등장 판단</div><p>대사와 화면을 함께 비교한 1차 판단입니다. 이후 반복·장별 검토에서 결과가 달라질 수 있습니다.</p><ul>${items.map(item=>{
      const decision=decisions.get(item.id);
      const time=Number.isFinite(item.source_start_sec)?`원본 ${item.source_start_sec.toFixed(1)}초 · `:'';
      return `<li>${time}${item.playback_position}번째 등장 · ${decision.action==='KEEP'?'1차 유지 판단':'1차 제외 판단'}<br>${escape(decision.reason||'')}</li>`;
    }).join('')}</ul>`;
  }
  return `<p${approved&&selection.scope!=='partial'?'':' class="warning-text"'}>${message}${limited}${audio} ${escape(selection.reason||'')}</p>${repeated}`;
}

export function replayOccurrenceNotice(metadata, escape) {
  const review=metadata?.editorial_review?.replay_occurrence_review;
  if(!review||typeof review!=='object')return '';
  const limited=review.scope==='partial_model_limit'
    ? ' 반복 등장을 장별 묶음으로 나누어 비교해 전체 맥락을 동시에 보지 못했습니다.' : '';
  if(review.decision!=='APPROVE')
    return `<p class="warning-text">반복 장면의 등장별 판단은 보류하여 기존 구성을 유지했습니다.${limited} ${escape(review.reason||'')}</p>`;
  const decisions=Array.isArray(review.decisions)?review.decisions:[];
  return `<div class="output-path-label">반복 장면의 등장별 판단</div><p>반복 대사에 대한 1차 기획입니다. 이후 장별 검토에서 유지 판단이 달라질 수 있으며 영상 품질 검수 결과는 아닙니다.${limited}</p><ul>${decisions.map(item=>{
    const time=Number.isFinite(item?.source_start_sec)?`원본 ${item.source_start_sec.toFixed(1)}초 · `:'';
    const position=Number.isInteger(item?.playback_position)?`${item.playback_position}번째 등장 · `:'';
    return `<li>${time}${position}${item.action==='KEEP'?'1차 유지 판단':'1차 제외 판단'} · ${escape(item.chapter_summary||'')}<br>${escape(item.reason||'')}</li>`;
  }).join('')}</ul><p>${escape(review.reason||'')}</p>`;
}

export function learnedDialogueReuseNotice(metadata, escape) {
  const review = metadata?.learned_dialogue_reuse_review;
  if (!review) return '';
  if (review.decision !== 'APPROVE') {
    const message = {
      SKIP: '이번 편집에서는 대사 반복을 생략했습니다.',
      REJECT: '대사 반복 제안을 제외하고 기존 구성을 유지했습니다.',
      UNCERTAIN: '대사 반복 판단을 보류하고 기존 구성을 유지했습니다.',
    }[review.decision];
    if (typeof message !== 'string') return '';
    const reason = typeof review.reason === 'string' ? escape(review.reason) : '';
    return `<p>${message}${reason ? ' ' + reason : ''}</p>`;
  }
  if (!Array.isArray(review.placements) || !Array.isArray(metadata.chapter_plan)) return '';
  const placements = new Map(review.placements.filter(p => typeof p?.evidence_id === 'string' && p.evidence_id)
    .map(p => [p.evidence_id, p]));
  const items = [];
  for (const [index, chapter] of metadata.chapter_plan.entries()) {
    const p = placements.get(chapter?.evidence_id);
    const reuse = chapter?.learned_dialogue_reuse;
    if (!p || !reuse || typeof p.example_id !== 'string' || !p.example_id || p.example_id !== reuse.example_id ||
        typeof p.after_chapter_id !== 'string' || !p.after_chapter_id || p.after_chapter_id !== reuse.after_chapter_id ||
        p.utterance_id !== reuse.source_utterance_id || typeof p.quote !== 'string' || !p.quote.trim() ||
        !Array.isArray(chapter.anchor_dialogue) || !chapter.anchor_dialogue.some(line =>
          Number.isInteger(line?.id) && `u${line.id}` === p.utterance_id && line.text === p.quote)) continue;
    const role = typeof chapter.role === 'string' && chapter.role.trim() ? `<br>${escape(chapter.role)}` : '';
    items.push(`<li>대사 구성 ${index + 1}번째 장 · “${escape(p.quote)}”${role}</li>`);
  }
  return items.length ? `<div class="output-path-label">편집법을 적용해 다시 배치한 대사</div><ul>${items.join('')}</ul>` : '';
}

export function mixedVisualSupportHtml(metadata, escape) {
  const support=metadata?.mixed_visual_support;
  if(metadata?.mixed_visual_support_review?.decision!=='APPROVE'||!Array.isArray(support)||!support.length)return '';
  const items=support.filter(item=>Number.isFinite(item?.start_sec)&&Number.isFinite(item?.end_sec)
    &&item.end_sec>=item.start_sec);
  if(!items.length)return '';
  const boundary=items.some(item=>Array.isArray(item.frames)&&item.frames.some(frame=>frame?.boundary_only));
  return `<div class="output-path-label">대사와 함께 남긴 화면 근거</div><p>이미 포함된 영상 구간의 화면을 확인한 것으로, 별도 장면을 반복 추가하지 않았습니다. 샘플 사이의 실제 움직임은 재생 검수가 필요합니다.${boundary?' 끝점의 화면은 경계 관찰이며 출력에 포함됐다는 뜻은 아닙니다.':''}</p><ul>${items.map(item=>`<li>원본 ${item.start_sec.toFixed(1)}${item.end_sec===item.start_sec?'':`–${item.end_sec.toFixed(1)}`}초 · ${escape(item.role||'')}<br>${escape(item.connection||'')}</li>`).join('')}</ul>`;
}

export function sourceRetrievalHtml(retrieval, escape) {
  if(!retrieval||typeof retrieval!=='object')return '';
  if(retrieval.error)return `<p class="warning-text">원본 장면 검색: ${escape(retrieval.error)}</p>`;
  const speech=Array.isArray(retrieval.speech)?retrieval.speech:[];
  const visual=Array.isArray(retrieval.visual)?retrieval.visual:[];
  const partial=retrieval.scope==='partial'
    ?'<p class="warning-text">원본 자료를 나누어 검색해 장면 사이의 관계를 일부 놓쳤을 수 있습니다.</p>':'';
  const lines=speech.filter(item=>Number.isFinite(item?.start_sec)&&Number.isFinite(item?.end_sec))
    .map(item=>`<li>대사 ${item.start_sec.toFixed(1)}–${item.end_sec.toFixed(1)}초 · ${item.decision==='APPROVE'?'1차 검토 통과':'보류 또는 제외'}<br>${escape(item.quote||'')} · ${escape(item.reason||'')}</li>`);
  const frames=visual.filter(item=>Number.isFinite(item?.source?.source_time_sec))
    .map(item=>`<li>화면 샘플 ${item.source.source_time_sec.toFixed(1)}초 · 추가 검토가 필요한 후보<br>${escape(item.quote||'')} · ${escape(item.reason||'')}</li>`);
  return `<div class="output-path-label">원본 장면 검색</div><p>검색과 1차 검토 결과입니다. 최종으로 남긴 장면은 아래 편집 이유에서 확인하세요.</p>${partial}${lines.length||frames.length?`<ul>${lines.concat(frames).join('')}</ul>`:'<p>추가로 연결할 근거를 찾지 못했습니다.</p>'}`;
}

export function learningApplicationHtml(application, escape) {
  if(!Array.isArray(application)||!application.length)return '';
  // Older plans could mislabel subtitle or story observations as screen/audio effects.
  const supported={audio:['music_ranges','sound_effects'],transition:['fade_in_cuts','fade_out_cuts'],framing:['zoom_cuts'],overlay:[],color:['monochrome_cuts']};
  const effects=application.filter(item=>{
    const allowed=supported[item.reference?.observation?.kind];
    if(!allowed)return false;
    return item.action!=='PLANNED' || (Array.isArray(item.effects) && item.effects.length>0 && item.effects.every(effect=>allowed.includes(effect.kind)));
  });
  if(!effects.length)return '';
  const labels={PLANNED:'효과 계획에 반영',SKIP:'현재 영상에는 사용하지 않음',UNAVAILABLE:'현재 효과 설정으로 구현할 수 없음'};
  return `<div class="output-path-label">학습한 화면·소리 편집법 적용</div><p>새 영상의 각 장면에 사용할 효과를 기획한 결과입니다.</p>${effects.map(item=>{
    const selected=(item.effects||[]).filter(effect=>effect.kind==='monochrome_cuts' &&
      Number.isSafeInteger(effect.placement) && effect.placement>=0);
    const targets=selected.length?`<br>흑백으로 기획한 컷 · ${selected.map(effect=>effect.placement+1).join(', ')}번 (완성본 재생 순서)`:'';
    const fade=item.reference?.measured_fade;
    const boundaries=item.action==='PLANNED' && ['fade_in','fade_out'].includes(fade?.transition_type)
      ? (item.effects||[]).filter(e=>e.kind===fade.transition_type+'_cuts' && Number.isSafeInteger(e.placement)
          && e.placement>=0 && Number.isFinite(e.duration_sec) && e.duration_sec>0 && e.duration_sec===fade.duration_sec)
        .map(e=>`<br>완성본 ${e.placement+1}번 컷 ${fade.transition_type==='fade_in'?'시작 · 검은 화면에서 밝아짐':'끝 · 검은 화면으로 어두워짐'} · ${e.duration_sec.toLocaleString('ko-KR',{maximumFractionDigits:6})}초`).join('')
      : '';
    return `<p><b>${escape(item.reference?.observation?.description||'학습 관찰')}</b> · ${escape(labels[item.action]||'확인 필요')}<br>${escape(item.reason||'')}${targets}${boundaries}</p>`;
  }).join('')}`;
}

export function visualSourceComparisonLabel(comparison) {
  if(!comparison || typeof comparison!=='object')return '';
  const prefix=typeof comparison.source_time_sec==='number' && Number.isFinite(comparison.source_time_sec)
    ? `원본 약 ${comparison.source_time_sec.toFixed(2)}초 · ` : '';
  return prefix+(typeof comparison.limitation==='string'?comparison.limitation:'');
}

export function subtitleLearningApplicationHtml(application, renderStatus, escape) {
  if (!application) return '';
  const heading='<div class="output-path-label">학습 자막 설정</div>';
  if (renderStatus !== 'COMPLETE') {
    return heading+'<p>영상 저장이 완료되지 않아 이번 자막 적용 결과를 확인할 수 없습니다.</p>';
  }
  if (['rendered_with_observations','default_subtitles'].includes(application.status)) {
    const {phrase_count:total, applied_phrase_count:applied, fallback_phrase_count:fallback} = application;
    if (![total,applied,fallback].every(n=>Number.isSafeInteger(n) && n>=0) || applied+fallback>total) {
      return heading+'<p>학습 자막의 적용 구절 수를 확인할 수 없습니다.</p>';
    }
    if (!total) return heading+'<p>이번 영상에 표시할 자막 구절이 없었습니다.</p>';
    const messages=[];
    if (applied) {
      messages.push(`자막 ${total}구절 중 ${applied}구절에 학습 예시에서 관찰한 모양을 적용했습니다. 글꼴은 기본 글꼴을 사용했습니다.`);
    } else {
      messages.push(`자막 ${total}구절을 기본 모양으로 저장했습니다.`);
    }
    if (fallback) messages.push(`모델이 비교를 마치지 못한 ${fallback}구절은 기본 모양으로 표시합니다.`);
    if (application.decision_status==='no_observations') {
      messages.push('선택한 편집법에 크기·위치·색상을 적용할 수 있는 자막 예시가 없습니다.');
    } else if (total>applied+fallback) {
      messages.push(`편집법과 어울리는 예시가 선택되지 않은 ${total-applied-fallback}구절은 기본 모양을 사용했습니다.`);
    }
    const details=fallback && typeof escape==='function' && typeof application.selection_error==='string'
      ? '<details><summary>기본 자막을 사용한 이유</summary><p>'+escape(application.selection_error)+'</p></details>' : '';
    const review=typeof application.review_id==='string' && /^[a-f0-9]{32}$/.test(application.review_id)
      ? `<button class="secondary-button" data-caption-review="${application.review_id}">구절별 자막과 선택 이유 보기</button>` : '';
    return heading+'<p>'+messages.join(' ')+'</p>'+details+review;
  }
  const labels={
    rendered_with_style:'선택한 자막 설정으로 자막이 포함된 영상 저장을 완료했습니다. 지정한 폰트가 설치되어 실제로 표시되는지 확인해 주세요.',
    no_subtitle_cues:'해당 자막 설정을 선택했지만 영상에 넣을 자막이 없었습니다.',
    external_subtitles:'외부 자막을 사용해 학습한 자막 설정의 적용 여부를 확인할 수 없습니다.',
    style_not_used:'이번 영상에는 학습한 자막 설정이 선택되지 않았습니다.',
  };
  return heading+`<p>${labels[application.status] || '자막 설정 적용 여부를 확인할 수 없습니다.'}</p>`;
}
