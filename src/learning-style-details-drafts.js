import {soundRows, soundEffectsPayload} from './sound-effects.js';

const selector='.style-name,.style-category,.style-bgm,[data-style-rule],[data-render-setting]';
function fieldKey(el) {
  if(el.dataset.styleRule!==undefined)return `rule:${el.dataset.styleRule}`;
  if(el.dataset.renderSetting!==undefined)return `effect:${el.dataset.renderSetting}`;
  return `field:${el.className}`;
}

export function captureLearningStyleDetails(panel) {
  return {fields:Object.fromEntries([...panel.querySelectorAll(selector)].map(el=>[fieldKey(el),el.value])),
          sounds:soundEffectsPayload(panel,false)};
}

export function restoreLearningStyleDetails(panel,draft) {
  for(const el of panel.querySelectorAll(selector)){
    const key=fieldKey(el);
    if(Object.hasOwn(draft.fields,key))el.value=draft.fields[key];
  }
  const container=panel.querySelector('[data-sound-effects]');
  if(container)container.innerHTML=soundRows(draft.sounds);
}

export function switchLearningStyleDetails(book,oldId,newId,panel) {
  book.profiles.set(oldId,captureLearningStyleDetails(panel));
  if(!book.profiles.has(newId))book.profiles.set(newId,book.defaults);
  book.active=newId;
  restoreLearningStyleDetails(panel,book.profiles.get(newId));
}
