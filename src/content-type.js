// Video categories: chosen per project or estimated by the model, and managed on the learning page.
// The default edit is a plain edit; a category adds only the minimal rules the user keeps for it.
const plain = value => String(value ?? '').replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('"', '&quot;');

export function contentTypeSelectHtml(id, categories = [], value = 'auto', disabled = false, escape = plain) {
  const known = categories.some(item => item.category_id === value);
  const missing = value !== 'auto' && !known ? `<option value="${escape(value)}" selected>지워진 카테고리 · 다시 고르세요</option>` : '';
  return `<select id="${id}" ${disabled ? 'disabled' : ''}><option value="auto" ${value === 'auto' ? 'selected' : ''}>자동 (AI가 추정)</option>${missing}${
    categories.map(item => `<option value="${escape(item.category_id)}" ${item.category_id === value ? 'selected' : ''}>${escape(item.name)}</option>`).join('')}</select>`;
}

export function rulesText(rules = {}) {
  return Object.entries(rules).map(([key, text]) => `${key}: ${text}`).join('\n');
}

export function parseRulesText(text) {
  const rules = {};
  for (const line of String(text || '').split(/\r?\n/)) {
    if (!line.trim()) continue;
    const at = line.indexOf(':');
    const key = at > 0 ? line.slice(0, at).trim() : '';
    const value = at > 0 ? line.slice(at + 1).trim() : '';
    if (!key || !value) throw Error(`기본 규칙은 한 줄에 '항목: 내용'으로 입력하세요: ${line.trim()}`);
    rules[key] = value;
  }
  return rules;
}

const sameName = (a, b) => String(a ?? '').trim().toLowerCase() === String(b ?? '').trim().toLowerCase();

function describeResolved(resolved, escape) {
  if (!resolved) return '아직 정해지지 않았습니다. 다음 기획 때 정해집니다.';
  const source = {user: '직접 지정', ai: 'AI 추정', fallback: '근거 부족으로 일반'}[resolved.source] || resolved.source;
  const confidence = typeof resolved.confidence === 'number' ? ` · 모델 스스로 매긴 확신 ${Math.round(resolved.confidence * 100)}%` : '';
  const reasons = (resolved.reasons || []).length ? `<ul>${resolved.reasons.map(item => `<li>${escape(item)}</li>`).join('')}</ul>` : '';
  const rules = resolved.rules && Object.keys(resolved.rules).length
    ? `<p>기획에 쓴 기본 규칙: ${Object.entries(resolved.rules).map(([key, text]) => `${escape(key)} — ${escape(text)}`).join(' / ')}</p>` : '';
  return `<strong>${escape(resolved.label)}</strong> (${escape(source)}${confidence})${reasons}${rules}`;
}

export function contentTypePanelHtml(info, styles, escape) {
  const resolved = info?.resolved;
  const matching = resolved ? styles.filter(style => sameName(style.category, resolved.label)) : [];
  return `<label for="project-content-type">영상 카테고리</label>
    <div data-content-current>마지막 기획에 쓴 카테고리: ${describeResolved(resolved, escape)}</div>
    ${matching.length ? `<p>이 카테고리로 학습한 편집법: ${matching.map(style => escape(style.name)).join(', ')} · 위 '이번 편집에 적용할 편집법'에서 고를 수 있습니다.</p>` : ''}
    ${contentTypeSelectHtml('project-content-type', info?.categories || [], info?.requested || 'auto', false, escape)}
    <button type="button" data-action="save-content-type">다음 편집에 이 카테고리 쓰기</button>
    <small>기본 편집은 유튜브에 올릴 수 있는 기본 편집이고, 카테고리는 그 종류에서 지키지 않으면 영상이 망가지는 기본 규칙만 더합니다(편집법 학습 화면에서 고칠 수 있음). 학습한 편집법을 고르면 그 편집법이 우선합니다. 바꾼 카테고리는 다시 기획할 때 적용됩니다.</small>
    <p data-content-message aria-live="polite"></p>`;
}

export async function bindContentTypePanel(root, api, projectId, styles, escape) {
  const panel = root.querySelector('[data-content-type-panel]');
  if (!panel || !projectId) return;
  let info;
  try {
    info = await api.contentType(projectId);
    panel.innerHTML = contentTypePanelHtml(info, styles, escape);
  } catch (error) {
    panel.textContent = `영상 카테고리를 불러오지 못했습니다: ${error.message}`;
    return;
  }
  const button = panel.querySelector('[data-action="save-content-type"]');
  button.onclick = async () => {
    const message = panel.querySelector('[data-content-message]');
    try {
      const result = await api.setContentType(projectId, panel.querySelector('#project-content-type').value);
      const name = (info.categories || []).find(item => item.category_id === result.requested)?.name;
      message.textContent = result.requested === 'auto' ? '다음 기획 때 AI가 카테고리를 추정합니다.'
        : `다음 기획부터 '${name}' 카테고리로 편집합니다.`;
    } catch (error) { message.textContent = error.message; }
  };
}

function categoryFieldsHtml(item, escape) {
  return `<label>이름<input data-category-field="name" value="${escape(item.name || '')}" maxlength="40"></label>
    <label>설명 (AI가 카테고리를 고를 때 읽음)<textarea data-category-field="description" maxlength="300">${escape(item.description || '')}</textarea></label>
    <label>기본 규칙 (한 줄에 '항목: 내용', 지키지 않으면 영상이 망가지는 것만)<textarea data-category-field="rules">${escape(rulesText(item.rules))}</textarea></label>`;
}

export function categoryManagerHtml(categories, escape) {
  return `<section class="panel content-categories"><h3>영상 카테고리</h3>
    <p>새 영상의 카테고리는 AI가 이 목록에서 추정하고 프로젝트 화면에서 고칠 수 있습니다. 편집법을 학습할 때 고른 카테고리별로 사람마다 다른 편집법을 저장합니다. 기본 편집은 유튜브에 올릴 수 있는 기본 편집이고, 카테고리의 기본 규칙에는 그 종류에서 지키지 않으면 영상이 망가지는 것만 적습니다(확대·효과 같은 연출은 학습한 편집법에서 옵니다). 기본 목록의 규칙은 일반적인 편집 관례로 쓴 초안이며 영상에서 학습한 값이 아닙니다.</p>
    <div data-category-list>${categories.map(item => `<details data-category="${escape(item.category_id)}" data-category-name="${escape(item.name)}" data-style-count="${item.style_count || 0}"><summary>${escape(item.name)} · 기본 규칙 ${Object.keys(item.rules || {}).length}개 · 학습한 편집법 ${item.style_count || 0}개${item.builtin ? ' · 기본 목록' : ''}</summary>
      ${categoryFieldsHtml(item, escape)}
      <button type="button" data-category-save="${escape(item.category_id)}">저장</button>
      ${item.category_id === 'general' ? '<small>다른 카테고리에 맞지 않는 영상에 쓰므로 지울 수 없습니다.</small>' : `<button type="button" data-category-delete="${escape(item.category_id)}">삭제</button>`}
    </details>`).join('')}</div>
    <details data-category-new><summary>카테고리 추가</summary>${categoryFieldsHtml({}, escape)}<button type="button" data-action="add-category">추가</button></details>
    <button type="button" data-action="restore-categories">지운 기본 카테고리 다시 넣기</button>
    <p data-category-message aria-live="polite"></p></section>`;
}

function categoryPayload(box) {
  const field = name => box.querySelector(`[data-category-field="${name}"]`).value;
  return {name: field('name').trim(), description: field('description').trim(), rules: parseRulesText(field('rules'))};
}

export function bindCategoryManager(root, api, onChanged, confirmAction = text => globalThis.confirm?.(text) ?? true) {
  const section = root.querySelector('.content-categories');
  if (!section) return;
  const message = section.querySelector('[data-category-message]');
  const run = async (action, done) => {
    try {
      const result = await action();
      message.textContent = done(result);
      await onChanged?.(message.textContent);
    } catch (error) { message.textContent = error.message; }
  };
  section.querySelectorAll('[data-category-save]').forEach(button => button.onclick = () => {
    const box = button.closest('[data-category]');
    let payload;
    try { payload = categoryPayload(box); } catch (error) { message.textContent = error.message; return; }
    const styles = Number(box.dataset.styleCount || 0);
    if (styles && payload.name !== box.dataset.categoryName && !confirmAction(
      `이 카테고리로 학습한 편집법 ${styles}개의 카테고리도 새 이름으로 바뀝니다. 편집법 기록에 카테고리 이름이 들어 있어, 그 편집법으로 이미 만든 편집본은 편집법이 바뀐 것으로 처리될 수 있습니다. 바꿀까요?`)) return;
    return run(() => api.updateContentCategory(button.dataset.categorySave, payload),
      result => `'${result.category.name}' 카테고리를 저장했습니다.${result.renamed_styles ? ` 이 카테고리의 편집법 ${result.renamed_styles}개도 새 이름으로 바꿨습니다.` : ''}`);
  });
  section.querySelectorAll('[data-category-delete]').forEach(button => button.onclick = () => {
    if (!confirmAction('이 카테고리를 지울까요? 이 카테고리를 고른 프로젝트는 자동(AI 추정)으로 바뀝니다.')) return;
    return run(() => api.deleteContentCategory(button.dataset.categoryDelete),
      result => `카테고리를 지웠습니다.${result.reset_projects ? ` 이 카테고리를 고른 프로젝트 ${result.reset_projects}개는 자동(AI 추정)으로 바꿨습니다.` : ''}`);
  });
  const add = section.querySelector('[data-action="add-category"]');
  if (add) add.onclick = () => run(() => api.createContentCategory(categoryPayload(section.querySelector('[data-category-new]'))),
    result => `'${result.name}' 카테고리를 추가했습니다.`);
  const restore = section.querySelector('[data-action="restore-categories"]');
  if (restore) restore.onclick = () => run(() => api.restoreContentCategories(),
    result => result.added ? `기본 카테고리 ${result.added}개를 다시 넣었습니다.` : '다시 넣을 기본 카테고리가 없습니다.');
}
