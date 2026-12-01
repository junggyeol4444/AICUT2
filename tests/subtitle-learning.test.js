import test from 'node:test';
import assert from 'node:assert/strict';
import { subtitleObservationDraft, subtitleReferenceDimensions, mergeSubtitleLearningEdits } from '../src/subtitle-learning.js';

test('additional learning changes only reviewed subtitle fields and preserves existing effects',()=>{
  const original={font_name:'내 폰트',font_size:80,margin_v:120,primary_color:'&H40AABBCC',outline_color:'&H10203040',alignment:8,bold:true,fade_in_ms:240,position_x:800,position_y:120,reference_width:1920,reference_height:1080};
  const field=(key,value,type='text',touched=false)=>({dataset:{subtitle:key,...(touched?{subtitleTouched:'true'}:{})},value,type,tagName:'INPUT'});
  const controls=[field('font_name','새 폰트','text',true),field('primary_color','#ffffff','color'),field('alignment','1'),field('reference_width','1280','number'),field('reference_height','720','number')];
  assert.deepEqual(mergeSubtitleLearningEdits(original,controls),{...original,font_name:'새 폰트'});
  controls[0].dataset.subtitleTouched='false';
  assert.equal(mergeSubtitleLearningEdits(original,controls),null);
});

test('applying a measured draft scales prior coordinates and retains unobserved fields',()=>{
  const original={font_name:'폰트',font_size:80,margin_v:120,primary_color:'&H40AABBCC',outline_color:'&H10203040',alignment:8,bold:true,fade_in_ms:240,position_x:800,position_y:120,reference_width:1920,reference_height:1080};
  const field=(key,value,type='number')=>({dataset:{subtitle:key,subtitleTouched:'true'},value,type,tagName:'INPUT'});
  const result=mergeSubtitleLearningEdits(original,[field('reference_width','960'),field('reference_height','540'),field('position_x','300'),field('primary_color','#ff0000','color')]);
  assert.deepEqual(result,{...original,font_size:40,margin_v:60,position_x:300,position_y:60,reference_width:960,reference_height:540,primary_color:'&H400000ff'});
  assert.equal(original.position_x,800);
  assert.throws(()=>mergeSubtitleLearningEdits(original,[field('reference_width','0'),field('reference_height','540')]),/기준 해상도/);
});

test('multiline block height does not enlarge individual glyphs',()=>{
  const parameters={bbox:[.2,.6,.6,.3],height_ratio:.3,line_count:3};
  const unknown=subtitleObservationDraft({kind:'subtitle',parameters},1920,1080);
  assert.equal(unknown.values.font_size,undefined);
  const measured=subtitleObservationDraft({kind:'subtitle',parameters:{...parameters,glyph_height_ratio:.05}},1920,1080);
  assert.equal(measured.values.font_size,54);
  assert.equal(measured.values.position_y,972);
});

test('one caption observation produces editable estimates, without claiming a font or animation',()=>{
  const result=subtitleObservationDraft({kind:'subtitle',parameters:{
    bbox:[.25,.8,.5,.1],height_ratio:.05,line_count:1,color:'#ffd100',outline_color:'#000000',
    font_family_candidate:'unknown-font',fade_in_ms:200}},1920,1080);
  assert.equal(result.values.font_size,54);
  assert.equal(result.values.alignment,2);
  assert.equal(result.values.margin_v,undefined);
  assert.equal(result.values.margin_l,undefined);
  assert.equal(result.values.margin_r,undefined);
  assert.equal(result.values.position_x,960);
  assert.equal(result.values.position_y,972);
  assert.equal(result.values.primary_color,'#ffd100');
  assert.equal(result.values.font_name,undefined);
  assert.equal(result.values.fade_in_ms,undefined);
});

test('invalid observations cannot become an applied position or size',()=>{
  assert.throws(()=>subtitleObservationDraft({kind:'subtitle',parameters:{bbox:[.8,.8,.5,.5],height_ratio:Infinity}}));
  assert.throws(()=>subtitleObservationDraft({kind:'framing',parameters:{height_ratio:.1}}));
  assert.throws(()=>subtitleObservationDraft({kind:'subtitle',parameters:{height_ratio:.1}},0,1080));
  const result=subtitleObservationDraft({kind:'subtitle',parameters:{bbox:[100,200,300,400],color:'#ff0000'}});
  assert.deepEqual(result.values,{primary_color:'#ff0000'});
});

test('unknown line count does not treat block height as an individual glyph',()=>{
  const result=subtitleObservationDraft({kind:'subtitle',parameters:{height_ratio:.3,color:'#ff0000'}});
  assert.equal(result.values.font_size,undefined);
  assert.equal(result.values.primary_color,'#ff0000');
  assert.throws(()=>subtitleObservationDraft({kind:'subtitle',parameters:{height_ratio:.3}}), /옮길 수 있는/);
});

test('portrait observations use the actual analysis frame as the editable reference',()=>{
  const dimensions=subtitleReferenceDimensions({coverage:{visual_sample_width:960,visual_sample_height:1706}});
  assert.deepEqual(dimensions,{width:960,height:1706});
  const draft=subtitleObservationDraft({kind:'subtitle',parameters:{glyph_height_ratio:.05,bbox:[.25,.8,.5,.1]}},
    dimensions.width,dimensions.height);
  assert.equal(draft.values.font_size,85);
  assert.equal(draft.reference_width,960);
  assert.equal(draft.reference_height,1706);
  assert.equal(subtitleReferenceDimensions({coverage:{visual_sample_width:960}}),null);
  assert.equal(subtitleReferenceDimensions({}),null);
});
