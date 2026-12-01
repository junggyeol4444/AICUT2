import { soundRows, soundEffectsPayload } from './sound-effects.js';
const controls='input,textarea,select';
const identity=el=>JSON.stringify([el.tagName,el.type,el.id,el.name,el.className,el.readOnly,
  Object.entries(el.dataset).filter(([name])=>name!=='subtitleTouched').sort(([a],[b])=>a.localeCompare(b))]);
const panels=root=>[...root.querySelectorAll('[data-learning-job],[data-style-editor],.learning-form')];
const key=panel=>panel.dataset.learningJob?'job:'+panel.dataset.learningJob:
  panel.dataset.styleEditor?'style:'+panel.dataset.styleEditor:'new-comparison';

export function discardLearningJobDraft(root, panel, drafts, subtitleDrafts, detailDrafts) {
  const id=panel.dataset.learningJob;
  panel.dataset.discardDraft='true';
  for(const current of root.querySelectorAll('[data-learning-job]'))
    if(current.dataset.learningJob===id)current.dataset.discardDraft='true';
  drafts.delete(`job:${id}`);
  subtitleDrafts.delete(id);
  detailDrafts.delete(id);
}

export function captureLearningDrafts(root, drafts) {
  for(const panel of panels(root)){
    const id=key(panel);
    if(panel.dataset.discardDraft==='true'){drafts.delete(id);continue;}
    drafts.set(id,{
      fields:new Map([...panel.querySelectorAll(controls)].map(el=>[identity(el),{value:el.value,checked:el.checked,subtitleTouched:el.dataset.subtitleTouched}])),
      open:[...panel.querySelectorAll('details')].map(el=>el.open),
      expanded:panel.tagName==='DETAILS'?panel.open:undefined,
      subtitleNote:panel.querySelector('.subtitle-draft-note')?.textContent,
      sounds:panel.querySelector('[data-sound-effects]')?soundEffectsPayload(panel,false):undefined,
    });
  }
}

export function restoreLearningDrafts(root, drafts) {
  for(const panel of panels(root)){
    const saved=drafts.get(key(panel));if(!saved)continue;
    const sounds=panel.querySelector('[data-sound-effects]');
    if(sounds && saved.sounds!==undefined)sounds.innerHTML=soundRows(saved.sounds);
    for(const el of panel.querySelectorAll(controls)){
      const field=saved.fields.get(identity(el));if(!field)continue;
      if(el.tagName==='SELECT'&&![...el.options].some(option=>option.value===field.value))continue;
      el.value=field.value;
      if(field.subtitleTouched)el.dataset.subtitleTouched=field.subtitleTouched;
      if(el.type==='checkbox'||el.type==='radio')el.checked=field.checked;
    }
    [...panel.querySelectorAll('details')].forEach((el,i)=>{if(saved.open[i]!==undefined)el.open=saved.open[i];});
    if(saved.expanded!==undefined)panel.open=saved.expanded;
    const note=panel.querySelector('.subtitle-draft-note');
    if(note&&saved.subtitleNote!==undefined)note.textContent=saved.subtitleNote;
  }
}
