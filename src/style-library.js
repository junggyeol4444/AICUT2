import { soundEffectsHtml, soundEffectsPayload } from './sound-effects.js';
import { pictureEffectsHtml, pictureEffectsPayload } from './picture-effects.js';
const animations = [['none','없음'],['pop','작게 시작해 커지기'],['slide_up','아래에서 올라오기 (위치 지정 필요)'],
  ['slide_down','위에서 내려오기 (위치 지정 필요)'],['rotate','기울어진 채 나와 바로 서기(회전, 위치·시작 각도 필요)'],
  ['pop_rotate','작고 기울어진 채 커지며 바로 서기(팝+회전, 위치·시작 크기·시작 각도 필요)'],
  ['shake','흔들리다 멈추기(흔들림, 위치·폭·빠르기·방향 필요)'],
  ['typing','한 글자씩 나타나기(타자, 초당 글자 수 필요)']];
const animationNumbers = {animation_ms:'등장 효과 시간(ms)',pop_scale_percent:'시작 크기(%)',slide_px:'올라오거나 내려오는 거리(px)',
  rotate_degrees:'회전 시작 각도(도, +는 시계 반대 방향)',shake_px:'흔들림 폭(px)',shake_hz:'흔들림 빠르기(초당 번)',
  typing_cps:'타자 속도(초당 글자 수)'};
const subtitleNumbers = {
  max_phrase_characters:'자막 한 묶음의 최대 글자 수 (단어 중간은 나누지 않음)',
  font_size:'글자 크기',margin_v:'상하 여백',margin_l:'왼쪽 여백',margin_r:'오른쪽 여백',
  outline:'외곽선 두께',shadow:'그림자 두께',fade_in_ms:'등장 페이드(ms)',fade_out_ms:'퇴장 페이드(ms)',
  reference_width:'기준 가로 해상도',reference_height:'기준 세로 해상도',
  position_x:'자막 기준점 가로 위치(px)',position_y:'자막 기준점 세로 위치(px)',
};
const effectNumbers = {bgm_gain_db:'BGM 음량(dB)',bgm_fade_in_sec:'BGM 등장 페이드(초)',
  bgm_fade_out_sec:'BGM 퇴장 페이드(초)',transition_sec:'화면 검정 페이드(초)',zoom_ratio:'확대 배율'};
const hexColor = value => /^&H[0-9a-f]{8}$/i.test(value || '') ? '#'+value.slice(8,10)+value.slice(6,8)+value.slice(4,6) : '#ffffff';

const PART_LABELS = {cuts:'컷 편집', captions:'자막', speech:'말 사이 공백', sound_effects:'효과음'};

export function referenceVideosHtml(style, escape) {
  const videos = style.reference_learning || [];
  if (!videos.length) return '';
  return `<details><summary>완성 영상에서 배운 값 (영상 ${videos.length}개)</summary>
    <ul>${(style.reference_application || []).map(line => `<li>${escape(line)}</li>`).join('')}</ul>
    ${videos.map(video => `<p>${escape(video.source?.value || '영상')} · ${escape(String(video.measured_at || '').slice(0, 10))} · ${
      Object.keys(video.parts || {}).map(part => escape(PART_LABELS[part] || part)).join(', ')}
      <button type="button" data-remove-reference="${escape(style.style_id)}" data-reference-job="${escape(video.job_id)}">이 영상 값 빼기</button></p>`).join('')}
  </details>`;
}

export function styleEditorHtml(style, labels, escape) {
  const sub=style.subtitle_style||{}, effects=style.render_settings||{};
  const numberFields=(fields,values,kind)=>Object.entries(fields).map(([key,label])=>
    `<label>${label}<input type="number" step="any" data-editor-${kind}="${key}" value="${escape(values[key]??'')}"></label>`).join('');
  return `<details data-style-editor="${escape(style.style_id)}"><summary>${escape(style.category)} / ${escape(style.name)}</summary>
    <p>여기서 저장하면 다음 편집부터 적용합니다. 이미 저장한 영상은 다시 저장할 때 반영됩니다.</p>
    <label>편집법 이름<input data-editor-name value="${escape(style.name)}"></label>
    <label>카테고리<input data-editor-category value="${escape(style.category)}"></label>
    ${Object.entries({...labels,...Object.fromEntries(Object.keys(style.rules||{}).filter(k=>!labels[k]).map(k=>[k,k]))}).map(([key,label])=>
      `<label>${escape(label)}<textarea data-editor-rule="${escape(key)}">${escape(style.rules?.[key]||'')}</textarea></label>`).join('')}
    <details><summary>이 편집법의 학습 예시</summary><p>잘못 확인한 예시는 선택을 해제하고 저장하세요. 자료를 삭제하지 않으며, 다시 선택할 수 있습니다.</p>
    ${(style.learning_examples||[]).map(e=>`<label><input type="checkbox" data-editor-example="${escape(e.pair_id)}" ${e.enabled?'checked':''}>${escape(e.instruction||'확인한 편집 예시')}</label>
      ${(e.style_observations||[]).length?`<details><summary>함께 저장한 편집 관찰 ${e.style_observations.length}개</summary>
      ${e.style_observations.map(o=>`<p><b>${escape(o.kind==='production_principle'?'상황별 제작 의도 추정':labels[o.kind]||o.kind)}</b> · ${escape(o.start_sec??'')}–${escape(o.end_sec??'')}초<br>${escape(o.description||o.evidence||'확인한 측정값')}${o.kind==='production_principle'?`<br>사용된 상황: ${escape(o.parameters?.situation||'')}<br>추정 목적: ${escape(o.parameters?.possible_purpose||'')}<br>적용하지 않을 상황: ${escape(o.parameters?.when_not_to_apply||'')}<br>제작 의도는 추론이며 효과가 검증된 규칙이 아닙니다.<br>${escape((o.parameters?.limitations||[]).join(' · '))}`:''}</p>`).join('')}
      <p>${escape((e.observation_limitations||[]).join(' · '))}</p></details>`:''}`).join('')||'<p>연결된 편집 예시가 없습니다.</p>'}</details>
    ${referenceVideosHtml(style, escape)}
    <details><summary>자막 설정</summary><label><input type="checkbox" data-editor-subtitle-enabled ${style.subtitle_style?'checked':''}>이 편집법의 자막 설정 사용</label>
    <label>폰트 이름<input data-editor-subtitle="font_name" value="${escape(sub.font_name||'')}"></label>
    ${numberFields(subtitleNumbers,sub,'subtitle')}
    <label>위치<select data-editor-subtitle="alignment">${['왼쪽 아래','아래 가운데','오른쪽 아래','왼쪽 중앙','정중앙','오른쪽 중앙','왼쪽 위','위 가운데','오른쪽 위'].map((s,i)=>`<option value="${i+1}" ${(sub.alignment??2)===i+1?'selected':''}>${s}</option>`).join('')}</select></label>
    ${['primary_color','outline_color'].map((key,i)=>`<label>${i?'외곽선 색':'글자 색'}<input type="color" data-editor-subtitle="${key}" data-editor-alpha="${escape(sub[key]?.slice(2,4)||'00')}" value="${hexColor(sub[key]||(i?'&H00000000':'&H00FFFFFF'))}"></label>`).join('')}
    <label><input type="checkbox" data-editor-subtitle="bold" ${sub.bold?'checked':''}>굵게</label>
    <label>구절 등장 효과<select data-editor-subtitle-animation>${animations.map(([value,label])=>`<option value="${value}" ${(sub.animation||'none')===value?'selected':''}>${label}</option>`).join('')}</select></label>
    <label>흔들림 방향<select data-editor-subtitle-shake-axis>${[['x','좌우'],['y','위아래']].map(([value,label])=>`<option value="${value}" ${(sub.shake_axis||'x')===value?'selected':''}>${label}</option>`).join('')}</select></label>
    ${numberFields(animationNumbers,sub,'subtitle')}</details>
    <details><summary>음악·화면 효과 설정</summary><p>화면 페이드 시간을 비우면 승인한 학습 예시의 방향과 길이를 참고합니다. 직접 길이를 지정할 수 있고, 0을 입력하면 화면 페이드를 끕니다.</p>
    <label>BGM 파일<input data-editor-bgm readonly value="${escape(effects.bgm_path||'')}"></label>
    <button data-editor-audio>음악 선택</button><button data-editor-clear-audio>음악 사용 안 함</button>
    ${numberFields(effectNumbers,effects,'effect')}</details>${pictureEffectsHtml(effects, escape)}${soundEffectsHtml(effects.sound_effects)}
    <button data-save-style="${escape(style.style_id)}">편집법 수정 저장</button></details>`;
}

export function styleEditorPayload(panel) {
  const one=s=>panel.querySelector(s), all=s=>[...panel.querySelectorAll(s)];
  const name=one('[data-editor-name]').value.trim(),category=one('[data-editor-category]').value.trim();
  if(!name||!category)throw Error('편집법 이름과 카테고리를 입력하세요.');
  const rules=Object.fromEntries(all('[data-editor-rule]').map(e=>[e.dataset.editorRule,e.value.trim()]));
  let subtitle_style=null;
  if(one('[data-editor-subtitle-enabled]').checked){
    subtitle_style={};
    for(const el of all('[data-editor-subtitle]')){
      let value=el.type==='checkbox'?el.checked:el.value;
      if(el.type==='number') {if(value==='')continue;value=Number(value);}
      if(el.tagName==='SELECT')value=Number(value);
      if(el.type==='color')value='&H'+(/^[0-9a-f]{2}$/i.test(el.dataset.editorAlpha||'')?el.dataset.editorAlpha:'00')+value.slice(5,7)+value.slice(3,5)+value.slice(1,3);
      subtitle_style[el.dataset.editorSubtitle]=value;
    }
    const animation=one('[data-editor-subtitle-animation]')?.value;
    if(animation&&animation!=='none')subtitle_style.animation=animation;
    else for(const key of ['animation','animation_ms','pop_scale_percent','slide_px','rotate_degrees','shake_px','shake_hz','shake_axis','typing_cps'])delete subtitle_style[key];
    if(subtitle_style.animation==='shake')subtitle_style.shake_axis=one('[data-editor-subtitle-shake-axis]')?.value==='y'?'y':'x';
    else delete subtitle_style.shake_axis;
    if(subtitle_style.animation_ms!==undefined)subtitle_style.animation_ms=Math.round(subtitle_style.animation_ms);
  }
  const render_settings=Object.fromEntries(all('[data-editor-effect]').filter(e=>e.value!=='').map(e=>[e.dataset.editorEffect,Number(e.value)]));
  const bgm=one('[data-editor-bgm]').value.trim();if(bgm)render_settings.bgm_path=bgm;
  const sounds=soundEffectsPayload(panel);if(sounds.length)render_settings.sound_effects=sounds;
  Object.assign(render_settings,pictureEffectsPayload(panel));
  return {name,category,rules,subtitle_style,render_settings,
    pair_ids:all('[data-editor-example]').filter(e=>e.checked).map(e=>e.dataset.editorExample)};
}
