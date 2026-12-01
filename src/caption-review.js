import { formatLearningTime } from './learning-review.js';

export function captionReviewPageHtml(page, escape) {
  const items=page.items.map(item=>{
    const reference=item.applied && (item.reference_caption || item.reference_description)
      ? `<p>편집법 예시 · ${escape([item.reference_caption,item.reference_description].filter(Boolean).join(' · '))}</p>` : '';
    return `<li><time>${formatLearningTime(item.start_sec)} – ${formatLearningTime(item.end_sec)}</time>
      <p><strong>${escape(item.text)}</strong></p><p>${item.applied?'예시의 모양 적용':'기본 모양'} · ${escape(item.reason)}</p>${reference}</li>`;
  }).join('');
  const button=(offset,label)=>Number.isSafeInteger(offset)
    ? `<button type="button" data-caption-offset="${offset}">${label}</button>` : '';
  return `<ol class="caption-decisions" start="${page.offset+1}">${items}</ol>
    <nav aria-label="자막 목록 페이지">${button(page.previous_offset,'이전 구절')}
    <span>${page.total}구절 중 ${page.offset+1}–${page.offset+page.items.length}</span>
    ${button(page.next_offset,'다음 구절')}</nav>`;
}
