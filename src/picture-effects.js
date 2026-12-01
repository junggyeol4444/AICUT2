// Picture options an editing style may offer to the effect planner. Values are
// always typed by the user; nothing here guesses a grade, asset or speed.
const colorFields = {brightness:'밝기 (-1~1, 0=변화 없음)', contrast:'대비 (0~3, 1=변화 없음)',
  saturation:'채도 (0~3, 1=변화 없음)', gamma:'감마 (0.1~10, 1=변화 없음)'};
const overlayNumbers = {x:'가로 위치 (0=왼쪽, 1=오른쪽)', y:'세로 위치 (0=위, 1=아래)',
  width_ratio:'너비 (화면 너비 대비 0~1)', opacity:'불투명도 (0~1)'};

// Keys match backend/visual_effects.py CROSS_TRANSITIONS.
export const crossTransitionTypes = {cross_dissolve:'디졸브(교차 페이드)', dip_to_black:'검은 화면 거쳐 전환',
  dip_to_white:'흰 화면 거쳐 전환', wipe_left:'왼쪽으로 닦아내기', wipe_right:'오른쪽으로 닦아내기',
  wipe_up:'위로 닦아내기', wipe_down:'아래로 닦아내기', slide_left:'왼쪽으로 밀기', slide_right:'오른쪽으로 밀기',
  slide_up:'위로 밀기', slide_down:'아래로 밀기', circle_open:'원형으로 열기', circle_close:'원형으로 닫기',
  zoom_in:'확대하며 전환'};

function overlayRow(overlay, escape) {
  return `<fieldset data-overlay-row><legend>그래픽</legend>
    <label>이름<input data-overlay="name" value="${escape(overlay.name ?? '')}"></label>
    <label>용도 (어떤 장면에 쓰는지)<input data-overlay="description" value="${escape(overlay.description ?? '')}"></label>
    <label>이미지 파일 경로 (PNG·WEBP·JPG)<input data-overlay="path" value="${escape(overlay.path ?? '')}"></label>
    ${Object.entries(overlayNumbers).map(([key,label]) =>
      `<label>${label}<input type="number" step="any" data-overlay="${key}" value="${escape(overlay[key] ?? '')}"></label>`).join('')}
    <button type="button" data-overlay-remove>이 그래픽 삭제</button></fieldset>`;
}

export function pictureEffectsHtml(settings = {}, escape) {
  const color = settings.color_grade || {};
  const transition = settings.cross_transition || {};
  return `<details data-picture-effects><summary>색보정·그래픽·느린 재생·화면 전환</summary>
    <p>AI는 아래에 직접 지정한 값만 적용할 컷을 고릅니다. 색보정은 화면 전체에 같은 값으로 적용하며 원본의 곡선·LUT를 재현하지 않습니다.</p>
    ${Object.entries(colorFields).map(([key,label]) =>
      `<label>${label}<input type="number" step="any" data-color-grade="${key}" value="${escape(color[key] ?? '')}"></label>`).join('')}
    <label>느린 재생·리플레이 속도 (0.25~1 미만, 비우면 사용 안 함)<input type="number" step="any" min="0.25" max="0.99"
      data-playback-rate value="${escape(settings.playback_rate ?? '')}"></label>
    <label>자막 강조 색 (비우면 사용 안 함)<input type="text" placeholder="#FFD400" data-emphasis-color
      value="${escape(settings.subtitle_emphasis?.color ?? '')}"></label>
    <label>자막 강조 크기 (%, 100~200)<input type="number" min="100" max="200" step="1" data-emphasis-scale
      value="${escape(settings.subtitle_emphasis?.scale_percent ?? '')}"></label>
    <label>확대 움직임<select data-zoom-motion><option value="">고정 확대</option>
      <option value="push_in"${settings.zoom_motion === 'push_in' ? ' selected' : ''}>컷 동안 점점 확대</option></select></label>
    <label>컷 사이 화면 전환 (비우면 사용 안 함)<select data-cross-transition-type><option value="">사용 안 함</option>
      ${Object.entries(crossTransitionTypes).map(([key,label]) =>
        `<option value="${key}"${transition.type === key ? ' selected' : ''}>${label}</option>`).join('')}</select></label>
    <label>화면 전환 길이 (초, 0.04~3)<input type="number" step="any" min="0.04" max="3"
      data-cross-transition-duration value="${escape(transition.duration_sec ?? '')}"></label>
    <p>화면 전환은 두 컷의 앞뒤 원본을 조금 더 사용해 겹치므로 완성 영상 길이는 바뀌지 않습니다. 앞뒤 원본 여유가 없는 경계에는 적용하지 않습니다.</p>
    <div data-overlay-list>${(settings.overlays || []).map(item => overlayRow(item, escape)).join('')}</div>
    <button type="button" data-overlay-add>그래픽 추가</button></details>`;
}

export function bindPictureEffects(root, escape) {
  root.addEventListener('click', event => {
    const add = event.target.closest('[data-overlay-add]');
    if (add) {
      add.closest('[data-picture-effects]').querySelector('[data-overlay-list]')
        .insertAdjacentHTML('beforeend', overlayRow({opacity: 1}, escape));
    }
    const remove = event.target.closest('[data-overlay-remove]');
    if (remove) remove.closest('[data-overlay-row]').remove();
  });
}

export function pictureEffectsPayload(panel) {
  const result = {};
  const color = {};
  for (const input of panel.querySelectorAll('[data-color-grade]')) {
    if (input.value === '') continue;
    const value = Number(input.value);
    if (!Number.isFinite(value)) throw Error('색보정 값을 숫자로 입력하세요.');
    color[input.dataset.colorGrade] = value;
  }
  if (Object.keys(color).length) result.color_grade = color;
  const rate = panel.querySelector('[data-playback-rate]')?.value ?? '';
  if (rate !== '') {
    const value = Number(rate);
    if (!Number.isFinite(value) || value < 0.25 || value >= 1) throw Error('느린 재생 속도는 0.25 이상 1 미만으로 입력하세요.');
    result.playback_rate = value;
  }
  const emphasisColor = (panel.querySelector('[data-emphasis-color]')?.value ?? '').trim();
  const emphasisScale = (panel.querySelector('[data-emphasis-scale]')?.value ?? '').trim();
  if (emphasisColor) {
    if (!/^#[0-9A-Fa-f]{6}$/.test(emphasisColor)) throw Error('자막 강조 색은 #RRGGBB 형식으로 입력하세요.');
    const scale = emphasisScale === '' ? 100 : Number(emphasisScale);
    if (!Number.isFinite(scale) || scale < 100 || scale > 200) throw Error('자막 강조 크기는 100~200%로 입력하세요.');
    result.subtitle_emphasis = {color: emphasisColor.toUpperCase(), scale_percent: scale};
  } else if (emphasisScale !== '') {
    throw Error('자막 강조 크기를 쓰려면 강조 색을 입력하세요.');
  }
  const zoomMotion = panel.querySelector('[data-zoom-motion]')?.value ?? '';
  if (zoomMotion && zoomMotion !== 'push_in') throw Error('확대 움직임을 다시 선택하세요.');
  if (zoomMotion) result.zoom_motion = zoomMotion;
  const transitionType = panel.querySelector('[data-cross-transition-type]')?.value ?? '';
  const transitionDuration = panel.querySelector('[data-cross-transition-duration]')?.value ?? '';
  if (transitionType) {
    const value = Number(transitionDuration);
    if (!(transitionType in crossTransitionTypes)) throw Error('지원하지 않는 화면 전환입니다.');
    if (transitionDuration === '' || !Number.isFinite(value) || value < 0.04 || value > 3)
      throw Error('화면 전환 길이는 0.04~3초로 입력하세요.');
    result.cross_transition = {type: transitionType, duration_sec: value};
  } else if (transitionDuration !== '') {
    throw Error('화면 전환 길이를 쓰려면 전환 종류를 선택하세요.');
  }
  const overlays = [...panel.querySelectorAll('[data-overlay-row]')].map(row => {
    const field = key => row.querySelector(`[data-overlay="${key}"]`).value.trim();
    const overlay = {name: field('name'), description: field('description'), path: field('path')};
    if (!overlay.name || !overlay.description || !overlay.path) throw Error('그래픽마다 이름·용도·이미지 파일을 입력하세요.');
    for (const key of Object.keys(overlayNumbers)) {
      const raw = field(key);
      if (raw === '' && key === 'opacity') continue;
      const value = Number(raw);
      if (raw === '' || !Number.isFinite(value)) throw Error('그래픽의 위치와 너비를 숫자로 입력하세요.');
      overlay[key] = value;
    }
    return overlay;
  });
  if (overlays.length) result.overlays = overlays;
  return result;
}
