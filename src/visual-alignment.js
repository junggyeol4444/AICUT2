export function visualSearchOptions(enabled, intervalValue, countValue) {
  if (!enabled) return {search_visual_alignment:false};
  const interval=Number(intervalValue), count=Number(countValue);
  if (String(intervalValue).trim()==='' || !Number.isFinite(interval) || interval<=0 ||
      String(countValue).trim()==='' || !Number.isSafeInteger(count) || count<1)
    throw Error('원본 화면 검색 간격과 표시할 후보 수를 입력하세요.');
  return {search_visual_alignment:true,source_visual_interval_sec:interval,
          visual_candidates_per_frame:count};
}

export function visualAlignmentCoverageHtml(coverage, escape) {
  const data=coverage?.visual_alignment_search;
  if(!data || data.status!=='candidate_only')return '';
  return `<p>원본 화면 ${escape(data.sampled_source_frames)}개를 샘플링했습니다. 읽지 못했거나 무늬가 없는 화면 ${escape(data.unusable_source_frames)}개는 비교하지 않았습니다. 유사한 화면이 실제로는 없을 수 있습니다.</p>`;
}

export function visualAlignmentCandidateHtml(item, index, escape, formatDuration) {
  if(item?.kind!=='visual_alignment_candidate')return '';
  const params=item.parameters||{};
  if(!Number.isFinite(params.output_time_sec)||!Number.isFinite(params.source_time_sec)||
     !Number.isFinite(params.similarity)||!Number.isInteger(params.rank))return '';
  return `<div class="visual-candidate"><label><input type="checkbox" data-style-observation="${index}"> 확인한 후보를 미확정 참고 예시로 보관</label><b>완성본 ${escape(formatDuration(params.output_time_sec))} (${escape(params.output_time_sec)}초) · 원본 ${escape(formatDuration(params.source_time_sec))} (${escape(params.source_time_sec)}초)</b><br>흑백 화면 무늬 비교 ${escape(params.rank)}순위 · 상대 점수 ${escape(params.similarity.toFixed(3))}<br>단일 화면의 유사도이며 일치 확률이 아닙니다. 두 영상의 각 시각을 직접 확인하세요. 같은 장면이나 연속 구간이라고 확정하지 않습니다.<div class="visual-candidate-previews"><div><button type="button" data-visual-preview="source" data-observation-index="${index}">원본 화면 보기</button><div data-visual-result="source" aria-live="polite"></div></div><div><button type="button" data-visual-preview="output" data-observation-index="${index}">완성본 화면 보기</button><div data-visual-result="output" aria-live="polite"></div></div></div></div>`;
}
