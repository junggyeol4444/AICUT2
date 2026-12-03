// Thumbnail drafts for a saved video: the user's text on picture-quality frame candidates.
export const THUMBNAIL_LAYOUTS = [['bottom_band','아래 띠',true],['left_panel','왼쪽 글자판',true],['right_panel','오른쪽 글자판',false],['top_title','위 큰 글자',true]];
const COLOR = /^#[0-9a-f]{6}$/i;

export function thumbnailDesignHtml() {
  return `<details class="thumbnail-design" data-thumbnail-design><summary>썸네일 만들기</summary>
    <p>위에서 고른 저장된 영상에서 선명하고 대비가 뚜렷한 장면을 골라 입력한 문구를 얹습니다. 프로젝트를 만들 때 '인물 위치 찾기'를 켰다면 같은 모델로 시안 장면의 주 인물을 찾아, 글자판이 그 사람(인물 상자 위쪽)을 덮으면 반대쪽 배치(아래↔위, 왼쪽↔오른쪽)로 바꿉니다. 여기서는 모델을 내려받지 않습니다. 사람을 덮지 않을 때는 장면 앞뒤 1초에 움직임이 한쪽에 몰린 곳을 피합니다. 장면 내용은 판단하지 않으니 시안을 보고 고르세요.</p>
    <label>썸네일 문구 (3줄 이하, 한 줄 24자 이하)<textarea name="thumb_text" rows="3" maxlength="80"></textarea></label>
    <label>강조할 말 (선택, 문구 안에 그대로 있는 말)<input name="thumb_highlight" maxlength="24"></label>
    <label>글꼴 이름<input name="thumb_font" value="Malgun Gothic" maxlength="100"></label>
    <label>글자색<input name="thumb_text_color" type="color" value="#ffffff"></label>
    <label>강조색<input name="thumb_highlight_color" type="color" value="#ffe400"></label>
    <fieldset><legend>배치</legend>${THUMBNAIL_LAYOUTS.map(([value,name,checked])=>`<label><input type="checkbox" name="thumb_layout" value="${value}" ${checked?'checked':''}>${name}</label>`).join('')}</fieldset>
    <label>시안 수 (1~6)<input name="thumb_count" type="number" min="1" max="6" step="1" value="3"></label>
    <button type="button" data-thumbnail-action="make">시안 만들기</button>
    <button type="button" data-thumbnail-action="again" hidden>다른 장면으로 다시 만들기</button>
    <div data-thumbnail-drafts></div>
    <button type="button" class="accent-button" data-thumbnail-action="choose" hidden>고른 시안을 썸네일로 사용</button>
    <p data-thumbnail-message aria-live="polite"></p></details>`;
}

export function thumbnailDraftPayload(fields, excludeSec = []) {
  const lines = String(fields.text ?? '').replace(/\r\n/g, '\n').split('\n').map(line => line.trim()).filter(Boolean);
  if (!lines.length) throw Error('썸네일 문구를 입력하세요.');
  if (lines.length > 3 || lines.some(line => [...line].length > 24)) throw Error('썸네일 문구는 3줄 이하, 한 줄 24자 이하로 입력하세요.');
  const highlight = String(fields.highlight ?? '').trim();
  if (highlight && !lines.join('\n').includes(highlight)) throw Error('강조할 말은 썸네일 문구 안에 그대로 있어야 합니다.');
  const font = String(fields.font ?? '').trim();
  if (!font) throw Error('글꼴 이름을 입력하세요.');
  if (!COLOR.test(fields.textColor) || !COLOR.test(fields.highlightColor)) throw Error('글자색과 강조색을 다시 고르세요.');
  const layouts = [...(fields.layouts || [])];
  if (!layouts.length) throw Error('배치를 하나 이상 선택하세요.');
  const count = Number(fields.count);
  if (!Number.isInteger(count) || count < 1 || count > 6) throw Error('시안 수는 1~6개로 입력하세요.');
  return {text: lines.join('\n'), highlight, font_name: font, text_color: fields.textColor.toUpperCase(),
    highlight_color: fields.highlightColor.toUpperCase(), layouts, count, exclude_sec: [...excludeSec]};
}

function adjustedText(draft) {
  const moved = !draft.layout_adjusted_from ? ''
    : draft.layout_adjusted_basis === 'person' ? ' · 인물을 피해 배치를 바꿈' : ' · 움직이는 곳을 피해 배치를 바꿈';
  const people = Array.isArray(draft.people) ? draft.people.length : 0;
  const covered = Number(draft.people_covered) || 0;
  return moved + (covered ? ` · 찾은 인물 ${people}명 중 ${covered}명은 글자판 아래` : '');
}

export function thumbnailDraftsHtml(drafts, escape) {
  return `<div class="thumbnail-drafts">${drafts.map((draft, index) => `<label class="thumbnail-draft">
    <input type="radio" name="thumb_choice" value="${index}" ${index === 0 ? 'checked' : ''}>
    <img src="${escape(draft.data_url)}" alt="썸네일 시안 ${index + 1}" width="320" height="180">
    <span>${index + 1}. ${escape(draft.layout_name)} · 영상 ${escape(Number(draft.time_sec).toFixed(1))}초 장면${adjustedText(draft)}</span></label>`).join('')}</div>`;
}

// What the person check did for these drafts (plain text; shown in the panel message).
export function personCheckText(check) {
  if (!check) return '';
  if (!check.used) return String(check.reason || '');
  return `인물 위치: 장면 ${Number(check.frames) || 0}곳 중 ${Number(check.frames_with_person) || 0}곳에서 사람을 찾았습니다.`;
}

export function thumbnailUploadButton(job) {
  if (job.status !== 'COMPLETE' || !job.youtube_video_id || !job.thumbnail_path) return '';
  return `<button type="button" data-upload-thumbnail="${String(job.upload_id).replace(/"/g, '&quot;')}">${job.thumbnail_uploaded_at ? '썸네일 다시 올리기' : '썸네일 올리기'}</button>`;
}

export function bindThumbnailDesign(root, api, episodeId, escape, onChosen = () => {}) {
  const panel = root.querySelector('[data-thumbnail-design]');
  if (!panel) return;
  const field = name => panel.querySelector(`[name="${name}"]`);
  const message = panel.querySelector('[data-thumbnail-message]');
  const list = panel.querySelector('[data-thumbnail-drafts]');
  const again = panel.querySelector('[data-thumbnail-action="again"]');
  const choose = panel.querySelector('[data-thumbnail-action="choose"]');
  let drafts = [], used = [], busy = false;
  panel.onclick = async event => {
    const button = event.target.closest('[data-thumbnail-action]');
    if (!button || busy) return;
    const id = episodeId();
    if (!id) { message.textContent = '먼저 저장된 영상을 선택하세요.'; return; }
    busy = true;
    try {
      if (button.dataset.thumbnailAction === 'choose') {
        const index = Number(panel.querySelector('[name="thumb_choice"]:checked')?.value);
        if (!drafts[index]) throw Error('사용할 시안을 고르세요.');
        const result = await api.chooseThumbnail(id, drafts[index].path);
        message.textContent = `썸네일로 정했습니다: ${result.thumbnail_path}`;
        onChosen(result);
        return;
      }
      if (button.dataset.thumbnailAction === 'make') used = [];
      const payload = thumbnailDraftPayload({text: field('thumb_text').value, highlight: field('thumb_highlight').value,
        font: field('thumb_font').value, textColor: field('thumb_text_color').value,
        highlightColor: field('thumb_highlight_color').value,
        layouts: [...panel.querySelectorAll('[name="thumb_layout"]:checked')].map(input => input.value),
        count: field('thumb_count').value}, used);
      message.textContent = '시안을 만드는 중입니다.';
      const result = await api.thumbnailDrafts(id, payload);
      drafts = result.drafts;
      used = [...used, ...drafts.map(draft => draft.time_sec)];
      list.innerHTML = thumbnailDraftsHtml(drafts, escape);
      again.hidden = choose.hidden = !drafts.length;
      message.textContent = `시안 ${drafts.length}개를 만들었습니다. 화면 선명도·대비 기준으로 고른 장면이며 내용 판단은 아닙니다. ${personCheckText(result.person_check)}`.trim();
    } catch (error) { message.textContent = error.message; }
    finally { busy = false; }
  };
}
