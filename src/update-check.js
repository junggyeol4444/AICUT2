// Update check panel (settings page). The desktop app asks GitHub Releases of
// the repository the user entered; it never downloads or installs anything.
export function updatePanelHtml(settings, escape) {
  const value = settings || {};
  return `<section class="panel" data-update-panel><h2>업데이트 확인</h2>
    <p>입력한 GitHub 저장소의 최신 릴리스와 현재 앱 버전을 비교합니다. 새 버전이 있으면 릴리스 페이지만 열며, 자동으로 내려받거나 설치하지 않습니다. 비공개 저장소는 확인할 수 없습니다.</p>
    <div class="form-grid"><label>GitHub 저장소 (owner/repo)<input name="update_repository" value="${escape(value.repository || '')}" placeholder="예: junggyeol4444/AICUT2"></label>
    <label>앱을 시작할 때 확인<input name="update_check_on_start" type="checkbox" ${value.check_on_start ? 'checked' : ''}></label></div>
    <button type="button" data-update-action="save">저장</button> <button type="button" data-update-action="check">지금 확인</button>
    <div data-update-result aria-live="polite"></div></section>`;
}

export function updateResultHtml(result, escape) {
  if (!result.newer) return `<p>현재 버전 ${escape(result.current)} · 최신 릴리스 ${escape(result.latest)} · 새 버전이 없습니다.</p>`;
  const assets = result.assets.length ? `<p>첨부 파일: ${result.assets.map(asset => `${escape(asset.name)} (${(asset.size / 1048576).toFixed(1)} MB)`).join(', ')}</p>` : '';
  return `<p><strong>새 버전 ${escape(result.latest)}</strong>이 있습니다 (현재 ${escape(result.current)}${result.published_at ? ` · 게시 ${escape(String(result.published_at).slice(0, 10))}` : ''}).</p>
    ${result.notes ? `<pre class="update-notes">${escape(result.notes)}</pre>` : ''}${assets}
    <button type="button" data-update-open="${escape(result.url)}">릴리스 페이지 열기</button>`;
}

export function bindUpdatePanel(root, desktop, escape, onSaved = () => {}) {
  const panel = root.querySelector('[data-update-panel]');
  if (!panel) return;
  const result = panel.querySelector('[data-update-result]');
  panel.onclick = async event => {
    const open = event.target.closest('[data-update-open]');
    const button = event.target.closest('[data-update-action]');
    if (!open && !button) return;
    try {
      if (!desktop?.checkUpdate) throw Error('데스크톱 앱에서 업데이트를 확인하세요.');
      if (open) { await desktop.openRelease(open.dataset.updateOpen); return; }
      const settings = {repository: panel.querySelector('[name="update_repository"]').value.trim(),
        check_on_start: panel.querySelector('[name="update_check_on_start"]').checked};
      onSaved(await desktop.updateSettings(settings));
      if (button.dataset.updateAction === 'save') { result.textContent = '저장했습니다.'; return; }
      result.textContent = '확인하는 중입니다.';
      result.innerHTML = updateResultHtml(await desktop.checkUpdate(), escape);
    } catch (error) { result.textContent = error.message; }
  };
}

// Called once at start-up: only when the user turned the start-up check on.
export async function startupUpdateNotice(desktop) {
  if (!desktop?.updateSettings || !desktop.checkUpdate) return null;
  const settings = await desktop.updateSettings();
  if (!settings?.check_on_start || !settings.repository) return null;
  const result = await desktop.checkUpdate();
  return result.newer ? `새 버전 ${result.latest}이 있습니다. 실행 환경 > 업데이트 확인에서 릴리스 페이지를 열 수 있습니다.` : null;
}
