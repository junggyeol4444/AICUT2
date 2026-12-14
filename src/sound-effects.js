const escape = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
export function soundRows(sounds = []) {
  return sounds.map((sound, index) => `<div data-sound-row>
    ${[['name','효과음 이름'],['description','사용할 상황'],['path','효과음 파일'],['gain_db','음량 조절(dB)']].map(([key,label])=>`<label>${label}<input data-sound-field="${key}" data-sound-index="${index}" ${key==='path'?'readonly':''} type="${key==='gain_db'?'number':'text'}" step="any" value="${escape(sound[key] ?? (key==='gain_db'?0:''))}"></label>`).join('')}
    <button type="button" data-sound-file>파일 선택</button><button type="button" data-sound-remove>목록에서 제거</button>
  </div>`).join('');
}
export function soundEffectsHtml(sounds = []) {
  return `<details><summary>효과음</summary><p>사용할 파일과 상황을 등록하세요. AI가 편집 규칙과 대사 맥락에 맞는 위치를 선택합니다. 필요 없는 장면에는 넣지 않습니다.</p><div data-sound-effects>${soundRows(sounds)}</div><button type="button" data-sound-add>효과음 추가</button></details>`;
}
export function soundEffectPlanHtml(plan) {
  const sounds=plan?.sound_effect_cues || [];
  if(!sounds.length)return '';
  return `<div class="output-path-label">효과음 편집 계획</div>${sounds.map(sound=>`<p><b>${escape(sound.name)}</b> · 완성 영상 ${Number(sound.start_sec).toFixed(2)}–${Number(sound.end_sec).toFixed(2)}초${sound.with_screen_caption?` · 화면 자막 “${escape(sound.with_screen_caption)}”과 함께`:''}${sound.with_subtitle_emphasis?` · 강조 자막 “${escape(sound.with_subtitle_emphasis)}”이 나올 때`:''}<br>${escape(sound.reason)}</p>`).join('')}`;
}
export function soundEffectsPayload(panel, validate = true) {
  return [...panel.querySelectorAll('[data-sound-row]')].map(row=>{
    const sound=Object.fromEntries([...row.querySelectorAll('[data-sound-field]')].map(el=>[el.dataset.soundField,el.value.trim()]));
    if(validate && (!sound.name || !sound.description || !sound.path || sound.gain_db==='' || !Number.isFinite(Number(sound.gain_db))))throw Error('효과음 이름·사용할 상황·파일·음량을 입력하세요.');
    return {...sound,gain_db:validate?Number(sound.gain_db):sound.gain_db};
  });
}
export function bindSoundEffects(root, mutate) {
  for(const container of root.querySelectorAll('[data-sound-effects]')) {
    const panel=container.parentElement;
    const bind=()=>{
      container.querySelectorAll('[data-sound-file]').forEach(button=>button.onclick=()=>mutate(async()=>{
        const path=await globalThis.aicutDesktop.selectAudio();
        if(path)button.closest('[data-sound-row]').querySelector('[data-sound-field="path"]').value=path;
      }));
      container.querySelectorAll('[data-sound-remove]').forEach(button=>button.onclick=()=>{
        button.closest('[data-sound-row]').remove();
        container.querySelectorAll('[data-sound-row]').forEach((row,index)=>row.querySelectorAll('[data-sound-field]').forEach(el=>el.dataset.soundIndex=String(index)));
      });
    };
    panel.querySelector('[data-sound-add]').onclick=()=>{
      const sounds=soundEffectsPayload(container,false);sounds.push({});container.innerHTML=soundRows(sounds);bind();
    };
    bind();
  }
}
