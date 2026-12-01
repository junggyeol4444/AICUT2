import { formatLearningTime } from './learning-review.js';

// Undefined means the reviewer hasn't looked at the candidate. Null is an
// explicit "no corresponding topic" and must survive saving and reopening.
export function evaluationDraft({snapshot, evaluation}) {
  return {
    snapshot, revision: evaluation?.revision ?? 0,
    references: (evaluation?.references || []).map(reference=>({...reference})),
    matches: new Map((evaluation && !evaluation.stale ? evaluation.matches : [])
      .map(row=>[row.candidate_id,row.reference_id])),
  };
}

export function refreshedDraft(current, previous, draft) {
  const revision=current.evaluation?.revision ?? 0;
  if(revision!==draft.revision)return evaluationDraft(current);
  if(current.snapshot===draft.snapshot)return {...draft};
  const before=new Map(previous.candidates.map(candidate=>[candidate.candidate_id,JSON.stringify(candidate)]));
  const matches=new Map();
  for(const candidate of current.candidates){
    const id=candidate.candidate_id;
    if(draft.matches.has(id) && before.get(id)===JSON.stringify(candidate))matches.set(id,draft.matches.get(id));
  }
  return {...draft,snapshot:current.snapshot,matches};
}

export function evaluationPayload(draft, candidates) {
  const references=draft.references.map(({id,description})=>({id,description:description.trim()}));
  if(references.some(reference=>!reference.description))throw Error('내용이 빈 주제를 입력하거나 삭제해 주세요.');
  const ids=new Set(references.map(reference=>reference.id));
  const matches=candidates.map(({candidate_id,summary})=>{
    const reference_id=draft.matches.get(candidate_id);
    if(reference_id===undefined || (reference_id!==null && !ids.has(reference_id))) {
      throw Error(`‘${summary}’ 후보에 대응하는 주제 또는 ‘해당 주제 없음’을 선택해 주세요.`);
    }
    return {candidate_id,reference_id};
  });
  return {snapshot:draft.snapshot,revision:draft.revision,references,matches};
}

function metric(value, correct, denominator) {
  if(!denominator || value===null)return '계산 대상 없음 (0개)';
  return `${(value*100).toLocaleString('ko-KR',{maximumFractionDigits:1})}% (${correct}/${denominator})`;
}

export function evaluationSummary(evaluation, escape) {
  if(!evaluation)return '';
  const m=evaluation.metrics;
  const covered=new Set(evaluation.matches.map(row=>row.reference_id));
  const omissions=evaluation.references.filter(reference=>!covered.has(reference.id));
  const summary=evaluation.stale?'이전 후보 목록의 평가 결과':'저장된 평가 결과';
  return `<section class="evaluation-result" aria-label="${summary}"><h3>${summary}</h3>
    <dl><div><dt>정밀도 · AI 후보 중 맞은 비율</dt><dd>${metric(m.precision,m.true_positive,m.candidate_count)}</dd></div>
    <div><dt>재현율 · 사람이 찾은 주제 중 발견한 비율</dt><dd>${metric(m.recall,m.true_positive,m.reference_count)}</dd></div></dl>
    <p>해당 주제 없음 ${m.unmatched_count}개 · 중복 후보 ${m.duplicate_count}개 · 놓친 주제 ${m.false_negative}개</p>
    ${omissions.length?`<details><summary>놓친 주제 보기</summary><ul>${omissions.map(r=>`<li>${escape(r.description)}</li>`).join('')}</ul></details>`:''}</section>`;
}

function eventEvidence(events, escape) {
  if(!events?.length)return '';
  return `<details><summary>연결된 원본 사건</summary><ul>${events.map(event=>{
    const mentions=(event.mentions||[]).map(m=>`${formatLearningTime(m.start_sec)}–${formatLearningTime(m.end_sec)}${m.role?' · '+escape(m.role):''}`);
    return `<li>${escape(event.summary)}${mentions.length?`<br>${mentions.join('<br>')}`:''}</li>`;
  }).join('')}</ul></details>`;
}

export function evaluationFormHtml(data, draft, escape) {
  const referenceInputs=draft.references.map(r=>`<div class="evaluation-reference">
    <input aria-label="사람이 찾은 주제" data-reference-id="${escape(r.id)}" value="${escape(r.description)}">
    <button type="button" data-remove-reference="${escape(r.id)}" aria-label="이 주제 삭제">삭제</button></div>`).join('');
  const candidateInputs=data.candidates.map(candidate=>{
    const id=candidate.candidate_id, selected=draft.matches.get(id);
    return `<li><label><strong>${escape(candidate.summary)}</strong>
      <select data-match-candidate="${escape(id)}" aria-label="${escape(candidate.summary)} 후보에 대응하는 주제">
      <option value="" ${selected===undefined?'selected':''}>대응하는 주제 선택</option>
      <option value="none" ${selected===null?'selected':''}>해당 주제 없음</option>
      ${draft.references.map(r=>`<option value="match:${escape(r.id)}" ${selected===r.id?'selected':''}>${escape(r.description)||'내용을 입력할 주제'}</option>`).join('')}
      </select></label>${eventEvidence(candidate.events,escape)}</li>`;
  }).join('');
  return `<section><h3>사람이 찾은 주제</h3><p>방송에서 독립적인 영상이 될 만한 주제를 한 줄씩 입력하세요. 그런 주제가 없으면 비워 두세요.</p>
    ${referenceInputs}<button type="button" data-add-reference>주제 추가</button></section>
    <section><h3>AI가 발견한 후보 · ${data.candidates.length}개</h3>
    ${candidateInputs?`<p>각 후보와 같은 주제를 선택하세요. 같은 주제에 여러 후보를 연결하면 한 개만 정답으로 집계됩니다.</p><ul class="evaluation-candidates">${candidateInputs}</ul>`:'<p>현재 평가할 AI 후보가 없습니다. 입력한 주제는 놓친 주제로 집계됩니다.</p>'}
    </section>`;
}

export function openDiscoveryEvaluation(root, project, api, escape, onClose) {
  root.innerHTML='<div class="modal-backdrop"><section class="modal discovery-evaluation" role="dialog" aria-modal="true" aria-labelledby="evaluation-title"><header><h2 id="evaluation-title">콘텐츠 발견 평가</h2><button type="button" class="close" aria-label="닫기">×</button></header><div class="evaluation-body"></div><footer><span role="status"></span><button type="button" data-reload hidden>최신 평가 다시 열기</button><button type="button" data-save disabled>평가 저장</button></footer></section></div>';
  let data, draft, busy=false;
  const modal=root.querySelector('section'), body=modal.querySelector('.evaluation-body');
  const save=modal.querySelector('[data-save]'), reload=modal.querySelector('[data-reload]');
  const status=modal.querySelector('[role="status"]'), close=modal.querySelector('.close');
  close.onclick=onClose;
  close.focus();
  function paint() {
    body.innerHTML=evaluationSummary(data.evaluation,escape)+(data.can_evaluate
      ? evaluationFormHtml(data,draft,escape)
      : '<p>방송 분석에서 후보를 발견하거나 콘텐츠 없음으로 판단한 뒤 평가할 수 있습니다.</p>');
  }
  async function request(operation, message, refreshing=false) {
    if(busy)return;
    busy=true;
    save.disabled=true;
    reload.hidden=true;
    body.inert=true;
    status.textContent='불러오는 중입니다.';
    try {
      const response=await operation();
      if(!modal.isConnected)return;
      let nextDraft=evaluationDraft(response);
      if(refreshing && draft){
        if(nextDraft.revision!==draft.revision &&
            !window.confirm('다른 창에서 평가를 저장했습니다. 이 창에 입력한 내용을 저장된 평가로 교체할까요?')){
          reload.hidden=false;
          status.textContent='현재 입력을 유지했습니다. 최신 평가를 다시 열기 전에 필요한 내용을 복사하세요.';
          return;
        }
        nextDraft=refreshedDraft(response,data,draft);
        if(nextDraft.revision===draft.revision && response.snapshot!==draft.snapshot){
          message='입력한 주제를 유지했습니다. 새로 발견되거나 근거가 바뀐 후보를 확인하세요.';
        }
      }
      data=response;draft=nextDraft;paint();
      status.textContent=message;save.disabled=!data.can_evaluate;
      reload.hidden=data.can_evaluate;
    } catch(error) {
      status.textContent=error.message;reload.hidden=false;save.disabled=!data?.can_evaluate;
    } finally {busy=false;body.inert=false;}
  }
  body.oninput=event=>{
    const id=event.target.dataset.referenceId;
    if(!id)return;
    draft.references.find(row=>row.id===id).description=event.target.value;
    for(const option of body.querySelectorAll('select option')) {
      if(option.value==='match:'+id)option.textContent=event.target.value || '내용을 입력할 주제';
    }
  };
  body.onchange=event=>{
    const id=event.target.dataset.matchCandidate;
    if(!id)return;
    const value=event.target.value;
    if(!value)draft.matches.delete(id);
    else draft.matches.set(id,value==='none'?null:value.slice('match:'.length));
  };
  body.onclick=event=>{
    const add=event.target.closest('[data-add-reference]'), remove=event.target.closest('[data-remove-reference]');
    if(add){
      draft.references.push({id:crypto.randomUUID(),description:''});
      paint();Array.from(body.querySelectorAll('[data-reference-id]')).at(-1).focus();
    } else if(remove) {
      const id=remove.dataset.removeReference;
      draft.references=draft.references.filter(row=>row.id!==id);
      for(const [candidate,reference] of draft.matches)if(reference===id)draft.matches.delete(candidate);
      paint();
    }
  };
  save.onclick=()=>{
    try {
      const value=evaluationPayload(draft,data.candidates);
      request(()=>api.saveDiscoveryEvaluation(project,value),'평가를 저장했습니다.');
    } catch(error){status.textContent=error.message;}
  };
  reload.onclick=()=>request(()=>api.discoveryEvaluation(project),'최신 평가를 열었습니다.',true);
  request(()=>api.discoveryEvaluation(project),'');
}
