// Kind of video for the default edit: game / vlog / ASMR / general, estimated by the model or chosen.
export const CONTENT_KINDS = [['auto', '자동 (AI가 추정)'], ['game', '게임'], ['vlog', '브이로그'], ['asmr', 'ASMR'], ['general', '일반']];
export const STYLE_CATEGORIES = ['게임', '브이로그', 'ASMR', '일반'];

export function contentTypeSelectHtml(id, value = 'auto', disabled = false) {
  return `<select id="${id}" ${disabled ? 'disabled' : ''}>${CONTENT_KINDS.map(([kind, label]) =>
    `<option value="${kind}" ${kind === value ? 'selected' : ''}>${label}</option>`).join('')}</select>`;
}

function describeResolved(resolved, escape) {
  if (!resolved) return '아직 정해지지 않았습니다. 다음 기획 때 정해집니다.';
  const source = {user: '직접 지정', ai: 'AI 추정', fallback: '근거 부족으로 일반'}[resolved.source] || resolved.source;
  const confidence = typeof resolved.confidence === 'number' ? ` · 모델 스스로 매긴 확신 ${Math.round(resolved.confidence * 100)}%` : '';
  const reasons = (resolved.reasons || []).length ? `<ul>${resolved.reasons.map(item => `<li>${escape(item)}</li>`).join('')}</ul>` : '';
  return `<strong>${escape(resolved.label)}</strong> (${escape(source)}${confidence})${reasons}`;
}

export function contentTypePanelHtml(info, styles, escape) {
  const resolved = info?.resolved;
  const matching = resolved ? styles.filter(style => style.category === resolved.label) : [];
  return `<label for="project-content-type">영상 종류 (기본 편집 규칙)</label>
    <div data-content-current>마지막 기획에 쓴 종류: ${describeResolved(resolved, escape)}</div>
    ${matching.length ? `<p>이 종류로 학습한 편집법: ${matching.map(style => escape(style.name)).join(', ')} · 위 '적용할 편집법'에서 고를 수 있습니다.</p>` : ''}
    ${contentTypeSelectHtml('project-content-type', info?.requested || 'auto')}
    <button type="button" data-action="save-content-type">다음 편집에 이 종류 쓰기</button>
    <small>종류마다 기본 편집 규칙이 다릅니다(게임: 결정적 순간과 반응, 브이로그: 시간 순서·장소 전환, ASMR: 긴 구간 유지·연출 없음). 학습한 편집법을 고르면 그 규칙이 우선합니다. 바꾼 종류는 다시 기획할 때 적용됩니다.</small>
    <p data-content-message aria-live="polite"></p>`;
}

export async function bindContentTypePanel(root, api, projectId, styles, escape) {
  const panel = root.querySelector('[data-content-type-panel]');
  if (!panel || !projectId) return;
  try {
    const info = await api.contentType(projectId);
    panel.innerHTML = contentTypePanelHtml(info, styles, escape);
  } catch (error) {
    panel.textContent = `영상 종류를 불러오지 못했습니다: ${error.message}`;
    return;
  }
  const button = panel.querySelector('[data-action="save-content-type"]');
  button.onclick = async () => {
    const message = panel.querySelector('[data-content-message]');
    try {
      const result = await api.setContentType(projectId, panel.querySelector('#project-content-type').value);
      message.textContent = result.requested === 'auto' ? '다음 기획 때 AI가 종류를 추정합니다.'
        : `다음 기획부터 '${CONTENT_KINDS.find(([kind]) => kind === result.requested)?.[1]}' 규칙으로 편집합니다.`;
    } catch (error) { message.textContent = error.message; }
  };
}
