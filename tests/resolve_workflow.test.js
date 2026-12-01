import {createRequire} from 'node:module';
import test from 'node:test';
import assert from 'node:assert/strict';
const {clipInfos,summary,finishedJob,nativeVisualProperties,applyNativeVisualProperties,nativeFadeProperties,applyNativeFades,validateMusicClips,importNativeMusic,soundEffectTracks,projectFrameRate}=createRequire(import.meta.url)('../editor_plugins/resolve_workflow/core.cjs');
test('project frame rate supports current SDK and older hosts',()=>{
 assert.equal(projectFrameRate({GetSettings:()=>({timelineFrameRate:60})}),60);
 assert.equal(projectFrameRate({GetSetting:key=>key==='timelineFrameRate'?'30':null}),30);
 assert.throws(()=>projectFrameRate({}));
});
test('displayed NTSC rates and exact exported clocks refer to the same Resolve timeline',()=>{
 const {resolveFrameRate}=createRequire(import.meta.url)('../editor_plugins/resolve_workflow/core.cjs');
 for(const [label,rate] of [['23.976',24000],['23.98',24000],['29.97',30000],['59.94',60000]]){
   assert.equal(projectFrameRate({GetSettings:()=>({timelineFrameRate:label})}),rate/1001);
   assert.equal(resolveFrameRate(rate+'/1001'),resolveFrameRate(label));
 }
 assert.notEqual(resolveFrameRate(30),resolveFrameRate('29.97'));
 assert.throws(()=>resolveFrameRate('30/0'));
});
test('music is placed on its own track with editable gain and fades',()=>{
 const clips=[{path:'music.flac',output_start_frame:45,frame_count:60,gain_db:-8,fade_in_frames:6,fade_out_frames:9}];
 let tracks=2,placed,properties,fades;
 const item={GetStart:()=>placed.recordFrame,GetDuration:()=>placed.endFrame+1,
   SetProperties(v){properties=v;return true;},GetProperties:()=>properties,
   SetFades(v){fades=v;return true;},GetFades:()=>fades};
 const timeline={GetStartFrame:()=>86400,GetTrackCount:()=>tracks,AddTrack(type,format){assert.equal(type,'audio');assert.equal(format,'stereo');tracks++;return true;},
   SetTrackName(type,index,name){assert.equal(index,3);assert.equal(name,'AICUT 음악');return true;}};
 const pool={ImportMedia(paths){assert.deepEqual(paths,[{FilePath:'music.flac'}]);return [{}];},
   AppendToTimeline(items){placed=items[0];return [item];}};
 importNativeMusic(pool,timeline,clips,120);
 assert.equal(placed.mediaType,2);assert.equal(placed.trackIndex,3);assert.equal(placed.recordFrame,86445);
 assert.deepEqual(properties,{AudioVolumeEnabled:true,AudioVolume:-8});
 assert.deepEqual(fades,{FadeIn:6,FadeOut:9});
 assert.throws(()=>validateMusicClips([...clips,...clips],120));
 assert.throws(()=>validateMusicClips(clips,90));
 item.GetDuration=()=>59;
 assert.throws(()=>importNativeMusic(pool,{...timeline,SetTrackName:()=>true},clips,120));
});
test('native clips use the same cumulative frame counts as the rendered output',()=>{
 const cuts=[{source_start_sec:0,source_end_sec:.05},{source_start_sec:1,source_end_sec:1.05}];
 const clock=[{source_start_frame:0,source_end_frame:2,output_start_frame:0,frame_count:2},
   {source_start_frame:30,source_end_frame:31,output_start_frame:2,frame_count:1}];
 const infos=clipInfos(cuts,{},30,300,clock);
 assert.deepEqual(infos.map(c=>[c.startFrame,c.endFrame]),[[0,1],[30,30]]);
 assert.throws(()=>clipInfos(cuts,{},30,300,[clock[0]]));
 assert.throws(()=>clipInfos(cuts,{},30,300,[clock[0],{...clock[1],output_start_frame:3}]));
 assert.throws(()=>clipInfos(cuts,{},30,300,[clock[0],{...clock[1],frame_count:2}]));
});
test('measured fades fit the displayed endpoint frames in a native clip',()=>{
 const cuts=[{source_start_sec:0,source_end_sec:1}];
 const fade={cut_index:0,type:'fade_out',duration_sec:.6,timing_basis:'paired_fade_samples'};
 assert.deepEqual(nativeFadeProperties(cuts,[fade],10),[{FadeOut:6}]);
 const incoming={...fade,type:'fade_in',duration_sec:.3};
 assert.deepEqual(nativeFadeProperties(cuts,[fade,incoming],10),[{FadeOut:6,FadeIn:3}]);
 assert.throws(()=>nativeFadeProperties(cuts,[fade,{...incoming,duration_sec:.4}],10));
 assert.throws(()=>nativeFadeProperties(cuts,[{...fade,duration_sec:.1}],10));
});

test('native fades follow planned cuts and are read back after applying',()=>{
 const cuts=[{source_start_sec:20,source_end_sec:22},{source_start_sec:4,source_end_sec:8}];
 const fades=nativeFadeProperties(cuts,[{cut_index:1,type:'fade_in',duration_sec:.2},{cut_index:1,type:'fade_out',duration_sec:.5}],30);
 assert.deepEqual(fades,[null,{FadeIn:6,FadeOut:15}]);
 let actual;
 applyNativeFades([{}, {SetFades(values){actual=values;return true;},GetFades(){return actual;}}],fades);
 assert.deepEqual(actual,fades[1]);
});
test('invalid fades and unavailable or mismatched host APIs fail explicitly',()=>{
 const cuts=[{source_start_sec:0,source_end_sec:1}];
 for(const transition of [{cut_index:2,type:'fade_in',duration_sec:.2},
   {cut_index:0,type:'fade_in',duration_sec:.8},{cut_index:0,type:'fade_in',duration_sec:.001},
   {cut_index:0,type:'crossfade',duration_sec:.2}])assert.throws(()=>nativeFadeProperties(cuts,[transition],30));
 const valid={cut_index:0,type:'fade_in',duration_sec:.2};
 assert.throws(()=>nativeFadeProperties(cuts,[valid,valid],30));
 assert.throws(()=>applyNativeFades([{}],[{FadeIn:6}]));
 assert.throws(()=>applyNativeFades([{SetFades(){return true;},GetFades(){return {FadeIn:0};}}],[{FadeIn:6}]));
});
test('learned zoom remains editable on the corresponding native Resolve clip',()=>{
 const properties=nativeVisualProperties([{pacing_mode:'CUT',visual_effect:{type:'zoom',ratio:1.4}},
   {visual_effect:{type:'zoom',ratio:1.2}},{}]);
 const writes=[];
 const item={SetProperties(value){writes.push(value);return true;},GetProperties(){return {ZoomX:Math.fround(writes[0].ZoomX),ZoomY:Math.fround(writes[0].ZoomY)};}};
 applyNativeVisualProperties([item,{}],properties);
 assert.deepEqual(writes,[{ZoomX:1.2,ZoomY:1.2}]);
});
test('unsupported or unapplied native effects are not reported as successful',()=>{
 assert.throws(()=>nativeVisualProperties([{visual_effect:{type:'blur',ratio:1.2}}]));
 assert.throws(()=>nativeVisualProperties([{visual_effect:{type:'zoom',ratio:NaN}}]));
 assert.throws(()=>applyNativeVisualProperties([{SetProperties(){return false;}}],[{ZoomX:1.2,ZoomY:1.2}]));
 assert.throws(()=>applyNativeVisualProperties([{SetProperties(){return true;},GetProperties(){return {ZoomX:1,ZoomY:1};}}],[{ZoomX:1.2,ZoomY:1.2}]));
});
test('workflow preserves nonlinear source order and exclusive endpoints',()=>{
 const item={};
 const result=clipInfos([{source_start_sec:1,source_end_sec:1.5,pacing_mode:'KEEP'},{pacing_mode:'CUT'},{source_start_sec:0,source_end_sec:.5,pacing_mode:'TRIM'}],item,24,48);
 assert.deepEqual(result,[{mediaPoolItem:item,startFrame:24,endFrame:35},{mediaPoolItem:item,startFrame:0,endFrame:11}]);
});
test('workflow rejects invalid timing, source bounds and unsupported speed',()=>{
 for(const cut of [{source_start_sec:-1,source_end_sec:1},{source_start_sec:0,source_end_sec:3},{source_start_sec:0,source_end_sec:NaN},{source_start_sec:0,source_end_sec:.001},{source_start_sec:0,source_end_sec:1,pacing_mode:'SPEED_UP'}]) assert.throws(()=>clipInfos([cut],{},24,48));
});
test('completed job with no episodes is not presented as an edited video',()=>{
 const result=summary({status:'COMPLETE',result:{editor_exports:[],pipeline:{status:'WAITING'}}});
 assert.match(result.message,/편집 결과가 없습니다/);
 assert.deepEqual(result.episodes,[]);
});

test('worker termination cannot leave the plugin reporting analysis in progress',()=>{
 for(const code of [0,1,null])assert.equal(finishedJob(code,{status:'RUNNING'}).status,'FAILED');
 assert.equal(finishedJob(1,{status:'FAILED',error:'저장 실패'}).error,'저장 실패');
 assert.equal(finishedJob(0,{status:'COMPLETE'}).status,'COMPLETE');
});

test('overlapping effects get separate tracks and later sounds reuse free tracks',()=>{
 const clip=(start,length)=>({path:'effect.flac',output_start_frame:start,frame_count:length,gain_db:-6,fade_in_frames:0,fade_out_frames:0});
 const a=clip(0,30),b=clip(15,30),c=clip(30,15);
 assert.deepEqual(soundEffectTracks([c,b,a],60),[[a,c],[b]]);
 assert.throws(()=>soundEffectTracks([clip(-1,30)],60));
});

test('retimed edits are imported from FCPXML and checked by played length', () => {
  const {retimedFrameCuts,importRetimedTimeline}=createRequire(import.meta.url)('../editor_plugins/resolve_workflow/core.cjs');
  const cuts=[{source_start_sec:1,source_end_sec:3,visual_effect:{type:'effects',playback_rate:.5}},{source_start_sec:10,source_end_sec:12}];
  const frames=[{source_start_frame:30,source_end_frame:90,output_start_frame:0,frame_count:120,playback_rate:.5},
    {source_start_frame:300,source_end_frame:360,output_start_frame:120,frame_count:60}];
  const {playback_rate,...plain}=frames[0];
  assert.equal(retimedFrameCuts(cuts,[plain,frames[1]]),null);
  const infos=retimedFrameCuts(cuts,frames);
  assert.deepEqual(infos.map(i=>i.endFrame+1),[120,60]);
  assert.throws(()=>retimedFrameCuts(cuts,[{...frames[0],source_end_frame:150},frames[1]]),/프레임 시간표/);
  assert.deepEqual(nativeVisualProperties(cuts),[null,null]);
  const timeline=durations=>({GetItemListInTrack:()=>durations.map(d=>({GetDuration:()=>d}))});
  let imported;
  const pool={ImportTimelineFromFile:(path,options)=>{imported=[path,options.timelineName];return timeline([120,60]);}};
  assert.equal(importRetimedTimeline(pool,'/x/aicut-timeline.fcpxml','AICUT t',infos).actual.length,2);
  assert.deepEqual(imported,['/x/aicut-timeline.fcpxml','AICUT t']);
  assert.throws(()=>importRetimedTimeline({ImportTimelineFromFile:()=>timeline([60,60])},'/x/a.fcpxml','n',infos),/재생 속도/);
  assert.throws(()=>importRetimedTimeline(pool,undefined,'n',infos),/FCPXML/);
});
