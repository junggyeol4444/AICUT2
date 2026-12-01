export function failedPrincipleRangesHtml(status, escape, formatDuration) {
  if (!status || !['partial', 'failed'].includes(status.status)) return '';
  const ranges = Array.isArray(status.failed_ranges) ? status.failed_ranges.filter(item =>
    Number.isFinite(item?.start_sec) && Number.isFinite(item?.end_sec) && item.end_sec > item.start_sec) : [];
  if (!ranges.length) return '';
  return `<details><summary>제작 의도 추론을 완료하지 못한 구간 ${ranges.length}개</summary><p>화면과 소리 관찰은 보존됩니다. 이 구간은 편집 의도를 학습했다고 판단할 수 없습니다.</p><ul>${ranges.map(item =>
    `<li>완성본 ${escape(formatDuration(item.start_sec))}–${escape(formatDuration(item.end_sec))} · ${escape(item.reason || '추론 실패')}</li>`).join('')}</ul></details>`;
}
export function audioCoverageNotice(analysis, escape, formatDuration) {
  const coverage=analysis?.coverage;
  if(!coverage||typeof coverage!=='object')return '';
  const ranges=[...((Array.isArray(coverage.audio_missing_output)?coverage.audio_missing_output:[])
    .map(item=>({item,label:'완성본'}))),
    ...((Array.isArray(coverage.audio_missing_source)?coverage.audio_missing_source:[])
    .map(item=>({item,label:'원본'})))].filter(({item})=>Number.isFinite(item?.start_sec)
      &&Number.isFinite(item?.end_sec)&&item.end_sec>item.start_sec);
  if(!ranges.length)return '';
  return `<details><summary>소리를 전부 추출하지 못한 구간 ${ranges.length}개</summary><p>표시된 범위 안에서 일부 또는 전체가 빠졌습니다. 빠진 위치는 확정할 수 없으며, 무음으로 판단하지 않습니다. 불완전한 구간의 원본 비교는 보류했습니다.</p><ul>${ranges.map(({item,label})=>`<li>${label} ${escape(formatDuration(item.start_sec))}–${escape(formatDuration(item.end_sec))} · 트랙 ${Number.isInteger(item.track_index)?item.track_index:'확인 필요'}${Number.isFinite(item.sample_duration_sec)?` · 추출된 소리 ${item.sample_duration_sec.toFixed(2)}초`:''}</li>`).join('')}</ul></details>`;
}

