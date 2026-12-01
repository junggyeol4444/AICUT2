export function candidateEvidenceHtml(candidate, events, escape, opened=false) {
  const ids=new Set(Array.isArray(candidate?.related_event_ids)?candidate.related_event_ids:[]);
  const selected=(Array.isArray(events)?events:[]).filter(event=>ids.has(event?.event_id));
  const mentions=selected.flatMap(event=>(Array.isArray(event.mentions)?event.mentions:[])
    .filter(item=>Number.isFinite(item?.start_sec)&&Number.isFinite(item?.end_sec)&&item.end_sec>item.start_sec)
    .map(item=>({event,item})));
  if(!mentions.length)return '';
  return `<details data-candidate-evidence="${escape(candidate.candidate_id||'')}" ${opened?'open':''}><summary>원본 근거 ${mentions.length}개 보기</summary><p>각 시점과 구간은 따로 표시합니다. 떨어진 구간 사이가 모두 선택된 것은 아닙니다.</p><ul>${mentions.map(({event,item})=>{
    const start=item.start_sec.toFixed(2),end=item.end_sec.toFixed(2);
    const when=start===end?`${start}초`:`${start}–${end}초`;
    return `<li><b>원본 ${when}</b> · ${escape(event.summary||'')}<br>${escape(item.role||'')}</li>`;
  }).join('')}</ul></details>`;
}
