// Keep the supplied fractional seconds so separate short utterances do not
// appear to have identical start and end times during human review.
export function formatLearningTime(value) {
  if(typeof value!=='number'||!Number.isFinite(value)||value<0)return '시각 정보 없음';
  const text=String(value);
  if(text.includes('e'))return `${text}초`;
  const [whole,fraction]=text.split('.');
  const seconds=Number(whole);
  const clock=[Math.floor(seconds/3600),Math.floor(seconds%3600/60),seconds%60]
    .map(part=>String(part).padStart(2,'0')).join(':');
  return fraction?`${clock}.${fraction}`:clock;
}

const secondsFormat = new Intl.NumberFormat('ko-KR', { maximumSignificantDigits: 6 });

function hasTimedSpan(start, end) {
  return Number.isFinite(start) && Number.isFinite(end) && start >= 0 && end > start;
}

function matchInterval(start, end) {
  if (!hasTimedSpan(start, end)) return '시각 정보 없음';
  return `${formatLearningTime(start)}–${formatLearningTime(end)}<br>구간 길이 ${secondsFormat.format(end - start)}초`;
}

export function fadeReviewHtml(observation, index, escapeHtml) {
  const params = observation.parameters || {};
  const frames = params.frame_samples;
  if (!['fade_in','fade_out'].includes(params.transition_type) || !Array.isArray(frames) || frames.length < 3 ||
      !Number.isFinite(params.duration_sec) || params.duration_sec <= 0 ||
      !frames.every(f => f && Number.isFinite(f.source_time_sec) && Number.isFinite(f.output_time_sec)))
    return '<p>페이드의 측정 표본을 확인할 수 없습니다.</p>';
  const direction = params.transition_type === 'fade_in' ? '검정에서 밝아짐' : '검정으로 어두워짐';
  const first = frames[0], last = frames[frames.length-1];
  const match = observation.source_comparison?.match || {};
  const options = frames.map((f,i) => `<option value="${i}">완성본 ${formatLearningTime(f.output_time_sec)} · 원본 ${formatLearningTime(f.source_time_sec)}</option>`).join('');
  return `<div class="visual-candidate" data-fade-review><b>${direction} · 표본 간 ${secondsFormat.format(params.duration_sec)}초</b>
    <p>완성본 ${formatLearningTime(first.output_time_sec)}–${formatLearningTime(last.output_time_sec)} · 원본 표본 ${formatLearningTime(first.source_time_sec)}–${formatLearningTime(last.source_time_sec)}</p>
    <label>비교할 화면<select data-fade-sample="${index}">${options}</select></label>
    <div class="visual-candidate-previews">${['source','output'].map(role => `<div><button type="button" data-visual-preview="${role}" data-observation-index="${index}">${role === 'source' ? '원본' : '완성본'} 화면 보기</button><div data-visual-result aria-live="polite"></div></div>`).join('')}</div>
    <p>원본 시각은 대사로 추정했습니다. 아래 대사 대응표에서 “${escapeHtml(match.output_text || match.source_text || '해당 대사')}”의 원본 구간도 확인해 선택하세요.</p>
    <label><input type="checkbox" data-style-observation="${index}"> 이 방향과 길이를 편집법의 예시로 사용</label></div>`;
}

export function fadeCoverageHtml(coverage, observations) {
  const windows = coverage?.paired_fades?.examined_windows;
  if (!Number.isSafeInteger(windows) || windows < 0) return '';
  if (!windows) return '<p>검정 페이드의 밝기 비교를 마친 구간이 없습니다.</p>';
  const count = observations.filter(o => o?.kind === 'transition' && o.basis === 'paired_fade_samples').length;
  return `<p>두 영상에서 전환 단서가 있는 구간 ${windows}곳의 밝기를 비교해 검정 페이드 후보 ${count}개를 찾았습니다.</p>`;
}

export function learningMatchRow(match, index, escapeHtml) {
  const pairs = match.word_alignment;
  const timedWords = Array.isArray(pairs) && pairs.length > 0 && pairs.every(pair =>
    hasTimedSpan(pair?.source_start_sec, pair?.source_end_sec) &&
    hasTimedSpan(pair?.output_start_sec, pair?.output_end_sec));
  let basis = '문장 유사도 정보 없음';
  if (timedWords) {
    basis = `단어 순서 일치<br>단어 ${pairs.length}개의 발화 시각 대응`;
    if (pairs.some((pair, i) => i > 0 && (pairs[i-1].source_end_sec < pair.source_start_sec ||
        pairs[i-1].output_end_sec < pair.output_start_sec))) {
      basis += '<br>단어 사이 빈 시간은 확인 구간에서 제외';
    }
  }
  else if (Number.isFinite(match.similarity)) basis = `문장 유사도 ${Math.round(match.similarity * 100)}%`;
  const alternatives = Number.isInteger(match.alternative_count) && match.alternative_count > 1
    ? `<br>원본 후보 ${match.alternative_count}개 · 실제로 사용된 구간 하나만 선택` : '';
  return `<tr><td><input type="checkbox" data-match="${index}" aria-label="대사 대응 후보 ${index + 1} 선택"></td>
    <td>${matchInterval(match.source_start_sec, match.source_end_sec)}<br>${escapeHtml(match.source_text)}</td>
    <td>${matchInterval(match.output_start_sec, match.output_end_sec)}<br>${escapeHtml(match.output_text)}</td>
    <td>${basis}${alternatives}</td></tr>`;
}
