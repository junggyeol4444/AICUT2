function evidenceHtml(evidence, escape, time) {
  const payload=evidence.payload||{};
  if(evidence.modality==='STT')return `<p><b>실제 대사 · ${time(evidence.start_sec)}–${time(evidence.end_sec)}</b><br>${escape(payload.text||'')}${evidence.text_fragment?'<br>긴 대사의 일부입니다. 표시된 시각은 원본 대사 전체 범위입니다.':''}</p>`;
  if(evidence.modality==='VISION'&&typeof payload.visible==='string')return `<p><b>관찰한 화면 · ${time(payload.source_time_sec??evidence.start_sec)}</b><br>${escape(payload.visible)}${payload.uncertain?`<br>화면에서 확인하지 못한 점: ${escape(payload.uncertain)}`:''}${payload.coverage==='single_frame_only'?'<br>한 시점의 화면 관찰입니다. 앞뒤 움직임이나 사건 전체를 확인한 것은 아닙니다.':''}</p>`;
  if(evidence.modality==='AUDIO'&&evidence.kind==='AUDIO_COVERAGE_GAP')return `<p><b>소리 분석 누락 · ${time(evidence.start_sec)}–${time(evidence.end_sec)}</b><br>${escape(payload.reason||'이 구간의 소리를 확인하지 못했습니다.')}<br>분석하지 못한 구간을 무음으로 판단하지 않습니다.</p>`;
  if(evidence.modality==='AUDIO'&&Array.isArray(payload.ranked_descriptions)){
    const entries=payload.ranked_descriptions.filter(item=>typeof item?.description==='string'&&Number.isFinite(item?.score));
    return `<p><b>소리 후보 비교${Number.isInteger(evidence.track_index)?` · 트랙 ${evidence.track_index}`:''} · ${time(evidence.start_sec)}–${time(evidence.end_sec)}</b><br>${entries.map(item=>`${escape(item.description)} (${item.score.toFixed(2)})`).join(' · ')}<br>점수는 입력한 소리 설명과의 유사도이며 확률이나 사건의 확정 결과가 아닙니다.${payload.limitation?`<br>${escape(payload.limitation)}`:''}</p>`;
  }
  return `<p>${escape(evidence.modality==='AUDIO'?'소리 분석 수치':'분석 자료')} · ${time(evidence.start_sec)}–${time(evidence.end_sec)}<br>이 수치만으로 행동이나 사건의 의미를 확정하지 않습니다.</p>`;
}

export function broadcastMemoryHtml(steps, escape, time, opened=false, openedEvidence=new Set()) {
  const completed=(steps||[]).filter(s=>/^UNDERSTANDING_\d+$/.test(s.step)&&s.status==='COMPLETE'&&s.output?.summary)
    .sort((a,b)=>a.step.localeCompare(b.step));
  if(!completed.length)return '';
  const records=completed.at(-1).output.memory?.records||{};
  return `<details class="panel" data-broadcast-memory ${opened?'open':''}><summary>방송의 사건과 이어지는 맥락</summary><p>프로그램 AI가 분석 근거에서 정리한 내용입니다. 목표와 실제 결과를 구분하며, 확인하지 못한 내용은 미해결로 남깁니다.</p>
    ${completed.map(s=>`<p>${escape(s.output.summary)}</p>`).join('')}
    ${Object.entries(records).map(([key,r])=>`<article><b>${time(r.start_sec)}–${time(r.end_sec)}</b><p>${escape(r.description)}</p>
      ${r.unresolved?`<p>아직 확인하지 못한 점: ${escape(r.unresolved)}</p>`:''}
      ${(r.evidence||[]).length?`<details data-memory-evidence="${escape(key)}" ${openedEvidence.has(key)?'open':''}><summary>이 판단에 사용한 대사·화면·소리 근거 보기</summary>${r.evidence.map(e=>evidenceHtml(e,escape,time)).join('')}</details>`:''}
      ${(r.connections||[]).map(c=>`<p>앞선 사건과의 연결: ${escape(records[c.record_id]?.description||'이전 기록')} → ${escape(c.relationship)}${c.source_quote?`<br>연결 판단에 사용한 원문: ${escape(c.source_quote)}`:''}</p>`).join('')}
    </article>`).join('')}</details>`;
}
