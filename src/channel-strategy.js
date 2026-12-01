const fields=[
  ['min_snapshots','최소 서로 다른 영상 수','1','1'],
  ['min_observations','최소 컷 관찰 수','2','1'],
  ['confidence_z','신뢰구간 계수 (z)','0','any'],
  ['minimum_effect','최소 유지율 차이 (0.01은 1%p)','0','any']
];
const attributionFields=[
  ['min_views','성과를 참고할 영상의 최소 조회수','1','1'],
  ['min_retention_points','영상별 최소 유지율 측정 지점 수','2','1'],
  ['meaningful_change_ratio','컷에서 참고할 최소 변화 (0.01은 1%p)','0','any']
];
const inputs=items=>items.map(([key,label,min,step])=>
  `<label>${label}<input type="number" name="${key}" min="${min}" step="${step}" required></label>`).join('');

export function strategyPanel(channels,escape) {
  if (!channels.length) return '<section class="panel"><h3>내 채널 성과 전략</h3><p>프로젝트에 채널 이름을 입력하면 그 채널의 전략을 관리할 수 있습니다.</p></section>';
  return `<section class="panel profile-settings" data-strategy-panel><h3>내 채널 성과 전략</h3>
    <label>채널<select data-strategy-channel>${channels.map(channel=>`<option value="${escape(channel)}">${escape(channel)}</option>`).join('')}</select></label>
    <div data-strategy-versions aria-live="polite"></div>
    <details><summary>저장된 시청 성과로 전략 초안 만들기</summary>
    <p>같은 컷 안의 시청 유지율 변화를 영상별로 평균낸 뒤 서로 다른 영상끼리 비교합니다. 영상이 하나뿐이면 차이의 범위를 계산할 수 없어 판단을 보류합니다. 어떤 편집이 변화를 일으켰는지는 사람이 판단해야 합니다.</p>
    <form><fieldset><legend>컷별 측정 기준</legend>${inputs(attributionFields)}</fieldset>
    <fieldset><legend>채널 전략 판단 기준</legend>${inputs(fields)}</fieldset>
    <button type="submit">전략 초안 만들기</button></form></details><p data-strategy-message role="status"></p></section>`;
}

export function strategyVersionsHtml(versions,escape) {
  if (!versions.length) return '<p>저장된 전략이 없습니다.</p>';
  return versions.map(version=>{
    const rows=version.strategy?.proposals||[];
    const active=version.status==='ACTIVE';
    const status=active?'사용 중':version.status==='DRAFT'?'검토할 초안':'사용 중지';
    const supported=rows.some(row=>row.decision==='PROMOTE'||row.decision==='ROLLBACK');
    const sampleLabel=version.strategy?.sampling_basis==='latest_attributed_per_edit'?'영상':'측정 기록';
    const coverage=version.strategy?.coverage;
    const counts=coverage?`<p>시청 성과 기록 ${escape(coverage.total_records)}건 중 업로드한 컷과 연결된 기록 ${escape(coverage.matched_clock)}건 · 조회수와 측정 지점 기준을 충족한 기록 ${escape(coverage.adequate_sample)}건 · 컷 안에서 변화가 관찰된 기록 ${escape(coverage.with_observations)}건</p>`:'';
    return `<article><h4>버전 ${escape(version.version_number)} · ${status}</h4>${counts}${rows.map(row=>{
      const action=({PROMOTE:'활용 검토',ROLLBACK:'사용 재검토',HOLD:'근거 부족으로 보류'})[row.decision]||'판단 보류';
      return `<p><b>${escape(row.scene_role)} · ${escape(row.pacing_mode)}</b> · ${action}<br>${sampleLabel} ${escape(row.snapshot_count)}개 · 컷 관찰 ${escape(row.observation_count)}개 · 평균 유지율 변화 ${Number.isFinite(row.mean_retention_change)?(row.mean_retention_change*100).toFixed(1)+'%p':'미측정'}</p>`;
    }).join('')||'<p>컷별 유지율을 비교할 기록이 없습니다.</p>'}
    ${active||supported?`<button data-strategy-version="${escape(version.strategy_version_id)}" data-strategy-action="${active?'stop':'activate'}">${active?'이 전략 사용 중지':'이 버전을 다음 영상 기획에 사용'}</button>`:''}</article>`;
  }).join('');
}

export function bindStrategyPanel(root,api,escape) {
  if (!root || root.dataset.bound) return;
  root.dataset.bound='true';
  const channel=root.querySelector('select'), list=root.querySelector('[data-strategy-versions]');
  const form=root.querySelector('form'), message=root.querySelector('[data-strategy-message]');
  let revision=0;
  async function refresh(){
    const current=++revision;
    list.textContent='전략을 불러오는 중입니다.';
    try {
      const versions=await api.strategies(channel.value);
      if(current===revision)list.innerHTML=strategyVersionsHtml(versions,escape);
    } catch(error){if(current===revision)list.textContent=error.message;}
  }
  async function change(work,notice) {
    if(channel.disabled)return;
    channel.disabled=true;
    for(const button of root.querySelectorAll('button'))button.disabled=true;
    try {
      await work();
      message.textContent=notice;
      await refresh();
    } catch(error){message.textContent=error.message;}
    finally{
      channel.disabled=false;
      for(const button of root.querySelectorAll('button'))button.disabled=false;
    }
  }
  channel.onchange=()=>{message.textContent='';form.reset();refresh();};
  form.onsubmit=event=>{
    event.preventDefault();
    const profile=Object.fromEntries(fields.map(([key])=>[key,form.elements.namedItem(key).valueAsNumber]));
    if (!(profile.confidence_z>0)) {message.textContent='신뢰구간 계수는 0보다 커야 합니다.';return;}
    const attribution=Object.fromEntries(attributionFields.map(([key])=>[key,form.elements.namedItem(key).valueAsNumber]));
    change(()=>api.analyzeStrategy(channel.value,profile,attribution),'새 초안을 저장했습니다.');
  };
  list.onclick=event=>{
    const button=event.target.closest('[data-strategy-action]');
    if(!button)return;
    const id=button.dataset.strategyVersion;
    if(button.dataset.strategyAction==='stop')change(()=>api.stopStrategy(id),'이 전략 사용을 중지했습니다.');
    else change(()=>api.activateStrategy(id),'다음 영상 기획에서 이 전략의 적용 여부를 판단합니다.');
  };
  refresh();
}
