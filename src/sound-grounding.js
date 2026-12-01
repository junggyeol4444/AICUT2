import { formatLearningTime } from './learning-review.js';

export function soundGroundingHtml(records, escape) {
  if (!Array.isArray(records)) return '';
  const items = [];
  for (const record of records) {
    if (!record || typeof record.summary !== 'string' || !record.summary.trim()) continue;
    const ranges = Array.isArray(record.source_ranges) ? record.source_ranges : [];
    const times = Array.isArray(record.frame_times) ? record.frame_times : [];
    const rangeLabel = record.modality === 'visual' ? '원본 화면 구간' : '원본 대사 구간';
    const sourceRanges = ranges.filter(span => Number.isFinite(span?.start_sec) && Number.isFinite(span.end_sec)
      && span.start_sec >= 0 && span.end_sec > span.start_sec)
      .map(span => {
        const when = `${formatLearningTime(span.start_sec)}–${formatLearningTime(span.end_sec)}`;
        const text = typeof span.text === 'string' ? span.text.trim() : '';
        return `<li>${when}${text ? ` · “${escape(text)}”` : ''}</li>`;
      });
    const frames = times.filter(time => Number.isFinite(time) && time >= 0).map(formatLearningTime);
    if (!sourceRanges.length && !frames.length) continue;
    items.push(`<li><b>${escape(record.summary)}</b>
      ${typeof record.reason === 'string' && record.reason.trim() ? `<p>${escape(record.reason)}</p>` : ''}
      ${sourceRanges.length ? `<p>${rangeLabel}</p><ul>${sourceRanges.join('')}</ul>` : ''}
      ${frames.length ? `<p>원본에서 확인한 화면 시각 · ${frames.join(', ')}</p>` : ''}</li>`);
  }
  return items.length ? `<div class="output-path-label">소리 단서로 찾은 편집 근거</div><ul>${items.join('')}</ul>` : '';
}

export function candidateSoundGroundingHtml(candidateId, episode, escape) {
  const records = episode?.metadata?.sound_grounding;
  if (!candidateId || !episode?.candidate_ids?.includes(candidateId) || !Array.isArray(records)) return '';
  return soundGroundingHtml(records.filter(record => record?.candidate_id === candidateId), escape);
}
