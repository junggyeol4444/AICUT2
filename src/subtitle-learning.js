// A block-height fallback is meaningful only for an observed single line.
export function subtitleGlyphHeightRatio(parameters = {}) {
  const ratio = parameters.glyph_height_ratio ?? (parameters.line_count === 1
    ? parameters.height_ratio ?? parameters.approximate_height_ratio : undefined);
  return typeof ratio === 'number' && Number.isFinite(ratio) && ratio > 0 && ratio <= 1 ? ratio : undefined;
}

// These are decoded observation frames, not necessarily the original video's
// stored resolution (rotation or the analysis scale may differ).
export function subtitleReferenceDimensions(analysis) {
  const width=analysis?.coverage?.visual_sample_width;
  const height=analysis?.coverage?.visual_sample_height;
  return Number.isInteger(width)&&width>0&&Number.isInteger(height)&&height>0 ? {width,height} : null;
}

// Reuse an approved style as the starting point; observation coordinates may
// use a different reference frame from the one in which the style was saved.
export function subtitleExistingStyleDraft(style, width, height) {
  if (!style) return null;
  const hasReference = [style.reference_width, style.reference_height].every(v => typeof v === 'number' && Number.isFinite(v) && v > 0);
  const x = hasReference ? width / style.reference_width : 1;
  const y = hasReference ? height / style.reference_height : 1;
  const values = {};
  for (const key of ['font_name','alignment','bold','fade_in_ms','fade_out_ms','max_phrase_characters']) {
    if (style[key] != null) values[key] = style[key];
  }
  for (const [key, ratio] of Object.entries({font_size:y,margin_v:y,margin_l:x,margin_r:x,position_x:x,position_y:y,outline:y,shadow:y})) {
    if (typeof style[key] === 'number' && Number.isFinite(style[key])) {
      const scaled = style[key] * ratio;
      values[key] = ['outline','shadow'].includes(key) ? scaled : Math.max(key === 'font_size' ? 1 : 0, Math.round(scaled));
    }
  }
  for (const key of ['primary_color','outline_color']) {
    const match = /^&H([0-9a-f]{2})([0-9a-f]{2})([0-9a-f]{2})([0-9a-f]{2})$/i.exec(style[key] || '');
    if (match) values[key] = `#${match[4]}${match[3]}${match[2]}`.toLowerCase();
  }
  return {values, hasReference};
}

export function subtitleAssColor(color, previousColor) {
  const alpha = /^&H([0-9a-f]{2})[0-9a-f]{6}$/i.exec(previousColor || '')?.[1] || '00';
  return '&H' + alpha + color.slice(5,7) + color.slice(3,5) + color.slice(1,3);
}

// Additional learning edits only the controls the user actually changed.
// In particular, untouched color/alignment controls contain UI defaults and
// must not replace an already reviewed profile.
export function mergeSubtitleLearningEdits(style, controls) {
  const changed = controls.filter(el => el.dataset.subtitleTouched === 'true');
  if (!changed.length) return null;
  const result = {...style};
  const byName = Object.fromEntries(controls.map(el => [el.dataset.subtitle, el]));
  const referenceChanged = changed.some(el => ['reference_width','reference_height'].includes(el.dataset.subtitle));
  if (referenceChanged) {
    const width=Number(byName.reference_width?.value), height=Number(byName.reference_height?.value);
    if (![width,height].every(v=>Number.isInteger(v)&&v>0)) throw Error('자막 기준 해상도를 양수로 입력하세요.');
    const scaled=subtitleExistingStyleDraft(style,width,height).values;
    for (const key of ['font_size','margin_v','margin_l','margin_r','position_x','position_y','outline','shadow']) {
      if (Object.hasOwn(scaled,key)) result[key]=scaled[key];
    }
    result.reference_width=width;
    result.reference_height=height;
  }
  for (const el of changed) {
    const key=el.dataset.subtitle;
    if (key==='reference_width'||key==='reference_height') continue;
    let value=el.type==='checkbox'?el.checked:el.value;
    if (el.type==='number') {
      if (value==='') { delete result[key]; continue; }
      value=Number(value);
    }
    if (el.type==='color') value=subtitleAssColor(value,style[key]);
    if (el.tagName==='SELECT') value=Number(value);
    result[key]=value;
  }
  if (!String(result.font_name||'').trim()) throw Error('사용할 자막 폰트 이름을 입력하세요.');
  return result;
}

// Convert one reviewed observation, not an average of unrelated caption designs.
export function subtitleObservationDraft(observation, width = 1920, height = 1080) {
  if (![width, height].every(v => Number.isInteger(v) && v > 0)) throw Error('기준 해상도를 양수로 입력하세요.');
  if (observation?.kind !== 'subtitle') throw Error('자막 관찰을 선택하세요.');
  const p = observation.parameters || {};
  const values = {};
  const measured = [];
  // The height of a whole block is usable only when its single line was
  // actually observed. An unknown line count may conceal multiple lines.
  const ratio = subtitleGlyphHeightRatio(p);
  if (ratio !== undefined) {
    values.font_size = Math.max(1, Math.round(ratio * height));
    measured.push('글자 크기 추정');
  }
  for (const [target, candidates] of Object.entries({primary_color: [p.color, p.color_hex, p.primary_color], outline_color: [p.outline_color]})) {
    const color = candidates.find(v => typeof v === 'string' && /^#[0-9a-f]{6}$/i.test(v));
    if (color) { values[target] = color; measured.push(target === 'primary_color' ? '글자 색 추정' : '외곽선 색 추정'); }
  }
  const box = p.bbox ?? p.normalized_bbox ?? p.bbox_normalized ?? p.bbox_2d;
  if (Array.isArray(box) && box.length === 4 && box.every(v => typeof v === 'number' && Number.isFinite(v) && v >= 0 && v <= 1)) {
    const [x, y, w, h] = box;
    if (w > 0 && h > 0 && x + w <= 1 && y + h <= 1) {
      // Keep the chosen anchor's measured coordinate, not just its nearest grid cell.
      const column = Math.round((x + w / 2) * 2);
      const row = Math.round((y + h / 2) * 2);
      values.alignment = (2 - row) * 3 + column + 1;
      values.position_x = Math.round((x + w * column / 2) * width);
      values.position_y = Math.round((y + h * row / 2) * height);
      // The visible text box locates this caption; the next sentence can be longer.
      measured.push('위치 추정');
    }
  }
  if (!measured.length) throw Error('이 관찰에는 설정으로 옮길 수 있는 크기·색상·위치 값이 없습니다. 다른 관찰을 선택하세요.');
  return {values, measured, reference_width: width, reference_height: height};
}
