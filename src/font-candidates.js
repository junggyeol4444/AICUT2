// Rank installed fonts against a caption the user points at in a video frame.
export function fontCandidatesPanel() {
  return `<details class="panel" data-font-candidates><summary>자막 글꼴 후보 찾기</summary>
    <p>완성 영상의 한 화면에서 자막 영역을 지정하고 보이는 글자를 그대로 입력하면, 설치된 글꼴로 같은 글자를 그려 모양이 비슷한 순서로 보여 줍니다. 원본 글꼴을 확정하지 않습니다.</p>
    <label>영상 파일 경로<input data-font-field="video_path"></label>
    <label>화면 시각(초)<input type="number" min="0" step="any" data-font-field="time_sec"></label>
    ${[['x','영역 왼쪽(px)'],['y','영역 위쪽(px)'],['width','영역 너비(px)'],['height','영역 높이(px)']].map(([key,label]) =>
      `<label>${label}<input type="number" min="0" step="1" data-font-box="${key}"></label>`).join('')}
    <label>영역에 보이는 글자 (한 줄)<input data-font-field="text"></label>
    <button type="button" data-font-search>글꼴 후보 비교</button>
    <div data-font-result role="status"></div></details>`;
}

export function fontCandidatesPayload(root) {
  const field = name => root.querySelector(`[data-font-field="${name}"]`).value.trim();
  const box = {};
  for (const input of root.querySelectorAll('[data-font-box]')) {
    const value = Number(input.value);
    if (input.value === '' || !Number.isInteger(value) || value < 0) throw Error('자막 영역을 0 이상의 정수 픽셀로 입력하세요.');
    box[input.dataset.fontBox] = value;
  }
  const time = Number(field('time_sec'));
  if (!field('video_path')) throw Error('영상 파일 경로를 입력하세요.');
  if (field('time_sec') === '' || !Number.isFinite(time) || time < 0) throw Error('화면 시각을 0 이상의 초로 입력하세요.');
  if (!field('text')) throw Error('영역에 보이는 글자를 입력하세요.');
  return {video_path: field('video_path'), time_sec: time, box, text: field('text')};
}

export function fontCandidatesHtml(result, escape) {
  return `<p>비교한 글꼴 ${escape(result.compared_font_count)}개 · 모양 유사도는 확률이 아닙니다.</p>
    <ol>${result.candidates.map(item => `<li>${escape(item.font_name)} · ${escape(item.shape_similarity)}</li>`).join('')}</ol>
    <p class="warning-text">${escape(result.limitation)}</p>`;
}

export function bindFontCandidates(root, api, escape) {
  if (!root || root.dataset.bound) return;
  root.dataset.bound = 'true';
  root.querySelector('[data-font-search]').onclick = async () => {
    const output = root.querySelector('[data-font-result]');
    try {
      output.textContent = '비교 중입니다…';
      output.innerHTML = fontCandidatesHtml(await api.fontCandidates(fontCandidatesPayload(root)), escape);
    } catch (error) { output.textContent = error.message; }
  };
}

export function colorGradePanel() {
  return `<details class="panel" data-color-grade-panel><summary>원본·완성본 화면으로 색보정 값 추정</summary>
    <p>같은 장면의 원본과 완성본 시각을 한 줄에 하나씩 "원본초,완성본초"로 입력하세요. 화면 전체의 밝기·대비·채도 차이로 하나의 보정값을 계산합니다. 결과를 확인한 뒤 편집법의 색보정 칸에 직접 입력하세요.</p>
    <label>원본 영상 경로<input data-color-field="source_path"></label>
    <label>완성 영상 경로<input data-color-field="output_path"></label>
    <label>화면 시각 쌍<textarea rows="3" data-color-field="pairs"></textarea></label>
    <button type="button" data-color-measure>색보정 값 계산</button><div data-color-result role="status"></div></details>`;
}

export function colorGradePayload(root) {
  const field = name => root.querySelector(`[data-color-field="${name}"]`).value.trim();
  const pairs = field('pairs').split(/\r?\n/).map(line => line.trim()).filter(Boolean).map((line, index) => {
    const [source, output, extra] = line.split(',').map(part => part.trim());
    const values = [Number(source), Number(output)];
    if (extra !== undefined || source === '' || output === '' || values.some(value => !Number.isFinite(value) || value < 0)) {
      throw Error(`${index + 1}번째 줄을 "원본초,완성본초" 형식으로 입력하세요.`);
    }
    return {source_sec: values[0], output_sec: values[1]};
  });
  if (!field('source_path') || !field('output_path')) throw Error('원본과 완성 영상 경로를 입력하세요.');
  if (pairs.length < 2) throw Error('화면 시각 쌍을 두 개 이상 입력하세요.');
  return {source_path: field('source_path'), output_path: field('output_path'), pairs};
}

export function bindColorGrade(root, api, escape) {
  if (!root || root.dataset.bound) return;
  root.dataset.bound = 'true';
  root.querySelector('[data-color-measure]').onclick = async () => {
    const output = root.querySelector('[data-color-result]');
    try {
      output.textContent = '계산 중입니다…';
      const result = await api.colorGrade(colorGradePayload(root));
      const color = result.color;
      output.innerHTML = `<p>밝기 ${escape(color.brightness)} · 대비 ${escape(color.contrast)} · 채도 ${escape(color.saturation)} (화면 쌍 ${escape(result.pair_count)}개)</p>
        <p>쌍 사이 차이 · 대비 ${escape(result.spread.contrast.toFixed(3))} · 밝기 ${escape(result.spread.brightness.toFixed(3))} · 채도 ${escape(result.spread.saturation.toFixed(3))}</p>
        <p class="warning-text">${escape(result.limitation)}</p>`;
    } catch (error) { output.textContent = error.message; }
  };
}
