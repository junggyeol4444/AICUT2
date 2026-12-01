import { subtitleExistingStyleDraft } from './subtitle-learning.js';

export function captureSubtitleStyleDraft(controls, note='') {
  return {fields:Object.fromEntries(controls.map(el=>[el.dataset.subtitle,{
    value:el.value,checked:el.checked,touched:el.dataset.subtitleTouched==='true'
  }])),note};
}

export function restoreSubtitleStyleDraft(controls, draft) {
  for(const el of controls){
    const field=draft.fields[el.dataset.subtitle];
    if(!field)continue;
    el.value=field.value;
    if(el.type==='checkbox')el.checked=field.checked;
    if(field.touched)el.dataset.subtitleTouched='true';else delete el.dataset.subtitleTouched;
  }
  return draft.note;
}

export function initialSubtitleStyleDraft(defaults, style) {
  const draft={fields:Object.fromEntries(Object.entries(defaults.fields).map(([key,value])=>[key,{...value,touched:false}])),note:''};
  if(!style) return draft;
  const known=[style.reference_width,style.reference_height].every(v=>Number.isInteger(v)&&v>0);
  if(draft.fields.reference_width)draft.fields.reference_width.value=known?String(style.reference_width):'';
  if(draft.fields.reference_height)draft.fields.reference_height.value=known?String(style.reference_height):'';
  const existing=subtitleExistingStyleDraft(style,known?style.reference_width:1,known?style.reference_height:1);
  for(const [key,value] of Object.entries(existing.values)){
    const field=draft.fields[key];if(!field)continue;
    if(key==='bold')field.checked=Boolean(value);else field.value=String(value);
  }
  draft.note=known?'저장된 편집법의 자막 설정과 기준 해상도입니다. 저장되지 않은 항목은 입력 기본값으로 표시하며, 변경한 값만 저장합니다.':'저장된 설정에 기준 해상도가 없습니다. 크기와 위치를 수정하려면 기준을 확인해 입력하세요. 저장되지 않은 항목은 입력 기본값으로 표시합니다.';
  return draft;
}

export function switchSubtitleStyleDraft(book, oldId, newId, controls, note, style) {
  book.profiles.set(oldId,captureSubtitleStyleDraft(controls,note));
  if(!book.profiles.has(newId))book.profiles.set(newId,initialSubtitleStyleDraft(book.defaults,style));
  book.active=newId;
  return restoreSubtitleStyleDraft(controls,book.profiles.get(newId));
}
