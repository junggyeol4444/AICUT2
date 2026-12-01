'use strict';
function sameHostFloat(actual,expected){
  return Number.isFinite(Number(actual)) && Math.fround(Number(actual))===Math.fround(expected);
}
function projectFrameRate(project){
  const value=typeof project.GetSettings==='function'?project.GetSettings()?.timelineFrameRate:
    typeof project.GetSetting==='function'?project.GetSetting('timelineFrameRate'):undefined;
  return resolveFrameRate(value);
}
function resolveFrameRate(value){
  const ratio=typeof value==='string' && /^(\d+)\/([1-9]\d*)$/.exec(value.trim());
  const fps=ratio ? Number(ratio[1])/Number(ratio[2]) : Number(value);
  if([24,25,30,50,60].includes(fps))return fps;
  for(const [rate,labels] of [[24000/1001,[23.976,23.98]], [30000/1001,[29.97]], [60000/1001,[59.94]]]){
    if(labels.includes(fps)||sameHostFloat(fps,rate))return rate;
  }
  throw Error('편집기에서 지원하는 프레임 속도는 23.976/24/25/29.97/30/50/59.94/60 FPS입니다.');
}
function clipInfos(cuts, item, fps, frames, frameCuts) {
  if (!Number.isFinite(fps) || fps <= 0 || !Number.isInteger(frames) || frames <= 0) throw Error('원본 FPS와 길이를 확인할 수 없습니다.');
  const active=cuts.filter(c => c.pacing_mode !== 'CUT');
  if(frameCuts!==undefined && (!Array.isArray(frameCuts)||frameCuts.length!==active.length))throw Error('출력과 편집기의 컷 시간표가 일치하지 않습니다.');
  let offset=0;
  return active.map((c,index) => {
    if (!['KEEP','TRIM',undefined,null].includes(c.pacing_mode)) throw Error('속도 변경 컷은 아직 지원하지 않습니다.');
    const a=Number(c.source_start_sec), b=Number(c.source_end_sec);
    const timing=frameCuts?.[index];
    if(frameCuts && (!timing || !['source_start_frame','source_end_frame','output_start_frame','frame_count'].every(k=>Number.isInteger(timing[k]))
      || timing.output_start_frame!==offset || timing.frame_count<=0 || timing.source_end_frame-timing.source_start_frame!==timing.frame_count))
      throw Error('출력과 편집기의 프레임 시간표가 올바르지 않습니다.');
    const startFrame=timing?timing.source_start_frame:Math.round(a*fps), stop=timing?timing.source_end_frame:Math.round(b*fps);
    if(startFrame<0)throw Error('잘못된 원본 프레임입니다.');
    if (![a,b].every(Number.isFinite) || a<0 || b<=a || stop<=startFrame || stop>frames) throw Error('잘못된 원본 구간입니다.');
    offset+=stop-startFrame;
    return {mediaPoolItem:item,startFrame,endFrame:stop-1};
  });
}
function summary(job) {
  if (!job) return {status:'IDLE',message:'미디어 풀에서 영상 하나를 선택해 주세요.',episodes:[]};
  const episodes=job.result?.editor_exports || [];
  if(job.status==='COMPLETE' && !episodes.length) return {...job,message:'분석 작업이 종료됐지만 편집 결과가 없습니다. 분석 실행기 설정 또는 NO_CONTENT 결과를 확인하세요.',episodes};
  return {...job,episodes};
}
function finishedJob(code,job){
  if(code===0 && ['COMPLETE','FAILED','CANCELLED'].includes(job?.status))return job;
  return {...job,status:'FAILED',error:job?.error||'분석 프로세스가 완료 결과를 남기지 못했습니다. 실행 환경과 작업 로그를 확인하세요.'};
}
function nativeVisualProperties(cuts){
  return cuts.filter(c=>c.pacing_mode!=='CUT').map(c=>{
    const effect=c.visual_effect;
    // Playback speed travels in the imported FCPXML, not as a clip property.
    const picture=Object.keys(effect||{}).filter(key=>!['playback_rate','replay','reason','type'].includes(key));
    if(!effect || !picture.length)return null;
    const ratio=Number(effect.ratio);
    if(effect.type!=='zoom' || picture.some(key=>key!=='ratio') || !Number.isFinite(ratio) || ratio<1 || ratio>1.5)
      throw Error('이 화면 효과는 다빈치 클립 속성으로 옮길 수 없습니다. 효과가 반영된 완성 영상 가져오기를 사용하세요.');
    return {ZoomX:ratio,ZoomY:ratio};
  });
}
function applyNativeVisualProperties(items,properties){
  if(items.length!==properties.length)throw Error('화면 효과를 적용할 컷 개수가 맞지 않습니다.');
  for(let index=0;index<items.length;index++){
    const values=properties[index];
    if(!values)continue;
    const item=items[index];
    const saved=typeof item.SetProperties==='function'?item.SetProperties(values):
      typeof item.SetProperty==='function'?item.SetProperty(values):false;
    if(!saved)throw Error((index+1)+'번 컷 확대 적용에 실패했습니다. 생성된 타임라인을 확인하세요.');
    const actual=typeof item.GetProperties==='function'?item.GetProperties():
      typeof item.GetProperty==='function'?item.GetProperty():null;
    if(!actual || !sameHostFloat(actual.ZoomX,values.ZoomX) || !sameHostFloat(actual.ZoomY,values.ZoomY))
      throw Error((index+1)+'번 컷 확대 값을 확인하지 못했습니다. 생성된 타임라인을 확인하세요.');
  }
}
function validateMusicClips(clips,totalFrames){
  if(!Array.isArray(clips))throw Error('음악 트랙 계획이 올바르지 않습니다.');
  let previousEnd=0;
  for(const clip of [...clips].sort((a,b)=>a.output_start_frame-b.output_start_frame)){
    if(!clip || typeof clip.path!=='string' || !clip.path ||
      !['output_start_frame','frame_count','fade_in_frames','fade_out_frames'].every(k=>Number.isInteger(clip[k])) ||
      clip.output_start_frame<previousEnd || clip.frame_count<1 || clip.output_start_frame+clip.frame_count>totalFrames ||
      clip.fade_in_frames<0 || clip.fade_out_frames<0 || clip.fade_in_frames+clip.fade_out_frames>clip.frame_count ||
      !Number.isFinite(clip.gain_db) || clip.gain_db < -100 || clip.gain_db > 30)
      throw Error('음악 트랙 구간·음량·페이드가 올바르지 않습니다.');
    previousEnd=clip.output_start_frame+clip.frame_count;
  }
}
function importNativeMusic(pool,timeline,clips,totalFrames,trackName='AICUT 음악'){
  validateMusicClips(clips,totalFrames);
  if(!clips.length)return;
  const base=Number(timeline.GetStartFrame());
  if(!Number.isInteger(base))throw Error('타임라인 시작 프레임을 확인할 수 없습니다.');
  const previousTracks=timeline.GetTrackCount('audio');
  if(!timeline.AddTrack('audio','stereo'))throw Error('음악 트랙을 만들지 못했습니다.');
  const track=timeline.GetTrackCount('audio');
  if(track!==previousTracks+1 || !timeline.SetTrackName('audio',track,trackName))throw Error('새 음악 트랙을 확인하지 못했습니다.');
  for(const clip of clips){
    const media=pool.ImportMedia([{FilePath:clip.path}]);
    if(!media||media.length!==1)throw Error('음악 파일을 가져오지 못했습니다.');
    const items=pool.AppendToTimeline([{mediaPoolItem:media[0],startFrame:0,endFrame:clip.frame_count-1,
      mediaType:2,trackIndex:track,recordFrame:base+clip.output_start_frame}]);
    if(!items||items.length!==1)throw Error('음악 클립 배치에 실패했습니다.');
    const item=items[0];
    if(Number(item.GetStart())!==base+clip.output_start_frame || Number(item.GetDuration())!==clip.frame_count)
      throw Error('음악 클립의 시작 위치나 길이가 편집안과 다릅니다.');
    if(typeof item.SetProperties!=='function'||typeof item.GetProperties!=='function' ||
      !item.SetProperties({AudioVolumeEnabled:true,AudioVolume:clip.gain_db}))throw Error('음악 클립 음량 적용에 실패했습니다.');
    const actual=item.GetProperties();
    if(!actual || !actual.AudioVolumeEnabled || !sameHostFloat(actual.AudioVolume,clip.gain_db))
      throw Error('음악 클립 음량을 확인하지 못했습니다.');
    applyNativeFades([item],[{FadeIn:clip.fade_in_frames,FadeOut:clip.fade_out_frames}],'음악');
  }
}
function soundEffectTracks(clips,totalFrames){
  if(!Array.isArray(clips))throw Error('효과음 트랙 계획이 올바르지 않습니다.');
  for(const clip of clips)validateMusicClips([clip],totalFrames);
  const tracks=[];
  for(const clip of [...clips].sort((a,b)=>a.output_start_frame-b.output_start_frame)){
    const track=tracks.find(items=>items.at(-1).output_start_frame+items.at(-1).frame_count<=clip.output_start_frame);
    if(track)track.push(clip);else tracks.push([clip]);
  }
  return tracks;
}
function nativeFadeProperties(cuts,transitions,fps,infos){
  if(!Array.isArray(transitions)||!Number.isFinite(fps)||fps<=0)throw Error('화면 페이드 계획이 올바르지 않습니다.');
  const active=cuts.filter(c=>c.pacing_mode!=='CUT');
  const properties=active.map(()=>null);
  for(const transition of transitions){
    const index=transition.cut_index,seconds=Number(transition.duration_sec);
    if(!Number.isInteger(index)||index<0||index>=active.length||!['fade_in','fade_out'].includes(transition.type))
      throw Error('다빈치로 옮길 화면 페이드의 컷 번호나 종류가 올바르지 않습니다.');
    const frames=Math.round(seconds*fps),cut=active[index];
    const duration=infos?infos[index].endFrame-infos[index].startFrame+1:
      Math.round(Number(cut.source_end_sec)*fps)-Math.round(Number(cut.source_start_sec)*fps);
    const measured=transition.timing_basis==='paired_fade_samples';
    const other=properties[index]?.[transition.type==='fade_in'?'FadeOut':'FadeIn']||0;
    if(!Number.isFinite(seconds)||seconds<=0||(measured ? frames<2||frames+other>=duration : frames<1||frames*2>duration))
      throw Error('화면 페이드 길이가 선택한 컷에 맞지 않습니다.');
    const key=transition.type==='fade_in'?'FadeIn':'FadeOut';
    if(properties[index]?.[key]!==undefined)throw Error('화면 페이드 계획이 중복됐습니다.');
    properties[index]={...properties[index],[key]:frames};
  }
  return properties;
}
function applyNativeFades(items,properties,label='화면'){
  if(items.length!==properties.length)throw Error(label+' 페이드를 적용할 컷 개수가 맞지 않습니다.');
  for(let index=0;index<items.length;index++){
    if(!properties[index])continue;
    const item=items[index];
    if(typeof item.SetFades!=='function'||typeof item.GetFades!=='function')
      throw Error('설치된 다빈치에서 '+label+' 페이드 API를 사용할 수 없습니다. 효과가 반영된 완성 영상 가져오기를 사용하세요.');
    if(!item.SetFades(properties[index]))throw Error((index+1)+'번 컷 '+label+' 페이드 적용에 실패했습니다.');
    const actual=item.GetFades();
    if(!actual||Object.entries(properties[index]).some(([key,value])=>Number(actual[key])!==value))
      throw Error((index+1)+'번 컷 '+label+' 페이드 값을 확인하지 못했습니다.');
  }
}
function retimedFrameCuts(cuts,frameCuts){
  // Resolve's scripting API has no clip speed setting, so a retimed edit is
  // built by importing AICUT's FCPXML (constant-speed timeMap) instead.
  const active=cuts.filter(c=>c.pacing_mode!=='CUT');
  if(!Array.isArray(frameCuts)||frameCuts.length!==active.length)throw Error('출력과 편집기의 컷 시간표가 일치하지 않습니다.');
  if(!frameCuts.some(timing=>timing.playback_rate!==undefined))return null;
  let offset=0;
  return frameCuts.map(timing=>{
    const rate=timing.playback_rate??1;
    if(!['source_start_frame','source_end_frame','output_start_frame','frame_count'].every(k=>Number.isInteger(timing[k]))
      || timing.output_start_frame!==offset || timing.frame_count<=0 || !(rate>0)
      || timing.source_end_frame-timing.source_start_frame!==Math.round(timing.frame_count*rate))
      throw Error('출력과 편집기의 프레임 시간표가 올바르지 않습니다.');
    offset+=timing.frame_count;
    // Output-timeline span; used for fades, music and subtitle placement.
    return {startFrame:0,endFrame:timing.frame_count-1,playbackRate:rate};
  });
}
function importRetimedTimeline(pool,fcpxml,name,infos){
  if(typeof fcpxml!=='string'||!fcpxml.toLowerCase().endsWith('.fcpxml'))throw Error('속도 변경 컷을 담은 FCPXML 파일이 없습니다. 최신 프로그램으로 다시 준비하세요.');
  if(typeof pool.ImportTimelineFromFile!=='function')throw Error('이 Resolve 버전은 타임라인 파일 가져오기를 지원하지 않습니다.');
  const timeline=pool.ImportTimelineFromFile(fcpxml,{timelineName:name});
  if(!timeline)throw Error('속도 변경 타임라인 가져오기 실패');
  const actual=timeline.GetItemListInTrack('video',1)||[];
  // A clip whose speed was not applied keeps its source length and fails here.
  if(actual.length!==infos.length || actual.some((item,index)=>item.GetDuration()!==infos[index].endFrame+1))
    throw Error('가져온 타임라인의 컷 길이가 재생 속도와 맞지 않습니다: '+name);
  return {timeline,actual};
}
module.exports={retimedFrameCuts,importRetimedTimeline,clipInfos,summary,finishedJob,nativeVisualProperties,applyNativeVisualProperties,nativeFadeProperties,applyNativeFades,validateMusicClips,importNativeMusic,soundEffectTracks,projectFrameRate,resolveFrameRate};
