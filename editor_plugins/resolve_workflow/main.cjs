'use strict';
const {app,BrowserWindow,ipcMain,dialog,shell}=require('electron');
const {importSubtitleTrack}=require('./caption-track.cjs');
const fs=require('node:fs');
const path=require('node:path');
const {spawn}=require('node:child_process');
const {randomUUID}=require('node:crypto');
const {pathToFileURL}=require('node:url');
const {retimedFrameCuts,importRetimedTimeline,clipInfos,summary,finishedJob,nativeVisualProperties,applyNativeVisualProperties,nativeFadeProperties,applyNativeFades,validateMusicClips,importNativeMusic,soundEffectTracks,projectFrameRate,resolveFrameRate}=require('./core.cjs');
let win, sdk, resolve, child, stateFile, job, context,terminalJob;
function styleLibrary(){
  const config=JSON.parse(fs.readFileSync(path.join(__dirname,'config.json'),'utf8'));
  const candidates=[config.styleLibrary,
    path.join(app.getPath('appData'),'aicut-studio','editing-styles.json'),
    process.env.LOCALAPPDATA && path.join(process.env.LOCALAPPDATA,'Packages','OpenAI.Codex_2p2nqsd0c76g0','LocalCache','Roaming','aicut-studio','editing-styles.json')].filter(p=>p&&fs.existsSync(p));
  if(!candidates.length)return [];
  candidates.sort((a,b)=>fs.statSync(b).mtimeMs-fs.statSync(a).mtimeMs);
  const styles=JSON.parse(fs.readFileSync(candidates[0],'utf8'));
  if(!Array.isArray(styles))throw Error('편집법 라이브러리 형식이 올바르지 않습니다.');
  return styles.filter(s=>s.human_reviewed===true);
}
const page=pathToFileURL(path.join(__dirname,'index.html')).href;
function studioSettings(){
  const paths=[path.join(app.getPath('appData'),'aicut-studio','settings.json'),
    process.env.LOCALAPPDATA && path.join(process.env.LOCALAPPDATA,'Packages','OpenAI.Codex_2p2nqsd0c76g0','LocalCache','Roaming','aicut-studio','settings.json')].filter(p=>p&&fs.existsSync(p));
  return paths.sort((a,b)=>fs.statSync(b).mtimeMs-fs.statSync(a).mtimeMs)[0];
}
function readJob(){
  if(terminalJob)return summary(terminalJob);
  if(stateFile && fs.existsSync(stateFile)) {try{job=JSON.parse(fs.readFileSync(stateFile,'utf8'));}catch{}}
  return summary(job);
}
function selection(){
  if(!resolve) throw Error('DaVinci Resolve Studio의 작업 공간 > Workflow Integrations에서 실행하세요.');
  const project=resolve.GetProjectManager().GetCurrentProject();
  if(!project) throw Error('프로젝트를 열고 영상을 가져와 주세요.');
  const clips=project.GetMediaPool().GetSelectedClips()||[];
  if(clips.length!==1) throw Error('미디어 풀에서 원본 영상 하나를 선택해 주세요.');
  const item=clips[0], props=item.GetClipProperty();
  if(!props['File Path']) throw Error('영상을 가져와 주세요.');
  return {project,item,props};
}
const handlers={
  styles:()=>styleLibrary().map(s=>({style_id:s.style_id,name:s.name,category:s.category})),
  status:()=>({connected:!!resolve,...readJob()}),
  selection:()=>{const c=selection(); return {name:c.props['Clip Name']||path.basename(c.props['File Path']),fps:c.props.FPS,project:c.project.GetName()};},
  'choose-output':async()=>{
    const result=await dialog.showOpenDialog(win,{title:'완성 영상 저장 폴더 선택',properties:['openDirectory','createDirectory']});
    return {path:result.canceled?null:result.filePaths[0]};
  },
  start:request=>{
    if(child) throw Error('분석이 진행 중입니다.');
    const styleId=request?.styleId;
    const output=request?.outputDirectory;
    if(typeof output!=='string'||!path.isAbsolute(output)||!fs.statSync(output,{throwIfNoEntry:false})?.isDirectory())
      throw Error('완성 영상을 저장할 폴더를 선택하세요.');
    const probe=path.join(output,'.aicut-write-'+randomUUID());
    try{const fd=fs.openSync(probe,'wx');fs.closeSync(fd);fs.unlinkSync(probe);}
    catch{throw Error('선택한 폴더에 저장할 수 없습니다. 폴더 접근 권한과 여유 공간을 확인하세요.');}
    const c=selection();
    const fps=resolveFrameRate(c.props.FPS);
    const config=JSON.parse(fs.readFileSync(path.join(__dirname,'config.json'),'utf8'));
    if(!fs.existsSync(config.python)) throw Error('설정된 Python 실행 파일이 없습니다.');
    const workspace=path.join(app.getPath('userData'),'analysis');
    fs.mkdirSync(workspace,{recursive:true});
    const id=randomUUID(); stateFile=path.join(workspace,id+'.json');
    const args=[path.join(config.root,'editor_plugins','run_bridge.py'),'--media',c.props['File Path'],'--workspace',workspace,'--fps',String(fps),'--result-file',stateFile,'--job-id',id];
    const sharedSettings=studioSettings();
    if(sharedSettings)args.push('--studio-settings',sharedSettings);
    const options={...(config.options?JSON.parse(fs.readFileSync(config.options,'utf8')):{}),render:true,render_output_directory:output,editor_subtitles:true};
    delete options.editing_style_snapshot;
    delete options.editing_style_id;
    if(styleId){
      const style=styleLibrary().find(s=>s.style_id===styleId);
      if(!style)throw Error('선택한 편집법을 찾을 수 없습니다.');
      options.editing_style_snapshot=style;
    }
    const optionsPath=path.join(workspace,id+'.options.json');
    fs.writeFileSync(optionsPath,JSON.stringify(options));
    args.push('--options-json',optionsPath);
    const log=fs.openSync(path.join(workspace,id+'.log'),'a');
    job={status:'RUNNING',job_id:id}; context=c;terminalJob=null;
    try{child=spawn(config.python,args,{cwd:config.root,windowsHide:true,stdio:['ignore',log,log],env:{...process.env,PYTHONUTF8:'1'}});}
    catch(e){job={status:'FAILED',error:e.message};terminalJob=job;child=null;throw e;}
    finally{fs.closeSync(log);}
    child.on('error',e=>{job={status:'FAILED',error:e.message};terminalJob=job;child=null;});
    child.on('exit',code=>{readJob();job=finishedJob(code,job);terminalJob=job;child=null;});
    return readJob();
  },
  'reveal-subtitles':episodeId=>{
    const asset=readJob().episodes.find(e=>e.episode_id===episodeId)?.editor_subtitles;
    if(asset?.status!=='ready'||path.extname(asset.path).toLowerCase()!=='.srt'||!fs.existsSync(asset.path))
      throw Error('이 편집 결과의 자막 파일을 찾을 수 없습니다.');
    shell.showItemInFolder(asset.path);
    return {message:'편집 자막 파일 위치를 열었습니다.'};
  },
  'import-rendered':episodeId=>{
    const current=readJob();
    if(current.status!=='COMPLETE')throw Error('영상 생성 완료 후 가져오세요.');
    const result=current.episodes.find(e=>e.episode_id===episodeId);
    if(!result?.rendered_path || !fs.existsSync(result.rendered_path))throw Error('완성된 출력 영상을 찾을 수 없습니다.');
    const project=resolve.GetProjectManager().GetCurrentProject();
    if(!project || !context || project.GetUniqueId()!==context.project.GetUniqueId())throw Error('분석을 시작한 프로젝트로 돌아가 주세요.');
    const items=project.GetMediaPool().ImportMedia([result.rendered_path]);
    if(!items?.length)throw Error('완성 영상 가져오기 실패');
    const timeline=project.GetMediaPool().CreateTimelineFromClips('AICUT 완성 '+randomUUID().slice(0,8),items);
    if(!timeline)throw Error('완성 영상 타임라인 생성 실패');
    project.SetCurrentTimeline(timeline);
    return {message:'효과가 반영된 완성 영상을 가져왔습니다. 효과가 합쳐진 MP4이므로 개별 자막·음악 요소로 분리되지는 않습니다.'};
  },
  import:episodeId=>{
    if(typeof episodeId!=='string') throw Error('잘못된 결과 선택입니다.');
    const current=readJob();
    if(current.status!=='COMPLETE') throw Error('분석 완료 후 결과를 선택하세요.');
    const result=current.episodes.find(e=>e.episode_id===episodeId);
    if(!result || !context) throw Error('편집 결과를 찾을 수 없습니다.');
    const project=resolve.GetProjectManager().GetCurrentProject();
    if(!project || project.GetUniqueId()!==context.project.GetUniqueId()) throw Error('분석을 시작한 프로젝트로 돌아가 주세요.');
    const fps=resolveFrameRate(context.props.FPS);
    if(projectFrameRate(project)!==fps) throw Error('프로젝트와 원본 FPS가 다릅니다.');
    if(result.frame_rate!==undefined && resolveFrameRate(result.frame_rate_fraction ?? result.frame_rate)!==fps)throw Error('편집 결과와 원본 FPS가 다릅니다.');
    const retimed=result.frame_cuts?retimedFrameCuts(result.cuts,result.frame_cuts):null;
    const infos=retimed||clipInfos(result.cuts,context.item,fps,Number(context.props.Frames),result.frame_cuts);
    const visualProperties=nativeVisualProperties(result.cuts);
    const fades=nativeFadeProperties(result.cuts,result.style_edit_plan?.transitions||[],fps,infos);
    const totalFrames=infos.reduce((n,c)=>n+c.endFrame-c.startFrame+1,0);
    const music=result.music_clips||[];
    if(result.style_edit_plan?.music_cues?.length && !music.length)throw Error('음악 트랙 자료가 없습니다. 최신 프로그램으로 편집 결과를 다시 준비하세요.');
    validateMusicClips(music,totalFrames);
    const sounds=result.sound_effect_clips||[];
    if((result.style_edit_plan?.sound_effect_cues||[]).length!==sounds.length)throw Error('효과음 트랙 자료가 편집안과 다릅니다. 최신 프로그램으로 다시 준비하세요.');
    const soundTracks=soundEffectTracks(sounds,totalFrames);
    if(sounds.some(clip=>!fs.existsSync(clip.path)))throw Error('효과음 파일을 찾을 수 없습니다.');
    if(music.some(clip=>!fs.existsSync(clip.path)))throw Error('음악 트랙 파일을 찾을 수 없습니다.');
    if(!infos.length) return {message:'NO_CONTENT: 타임라인을 만들 컷이 없습니다.'};
    const name='AICUT '+randomUUID().slice(0,8);
    let timeline,actual;
    if(retimed){
      ({timeline,actual}=importRetimedTimeline(project.GetMediaPool(),result.fcpxml,name,infos));
    }else{
      timeline=project.GetMediaPool().CreateTimelineFromClips(name,infos);
      if(!timeline) throw Error('타임라인 생성 실패');
      actual=timeline.GetItemListInTrack('video',1)||[];
      if(actual.length!==infos.length || actual.reduce((n,c)=>n+c.GetDuration(),0)!==infos.reduce((n,c)=>n+c.endFrame-c.startFrame+1,0)) throw Error('타임라인 길이 검증 실패: '+name);
    }
    applyNativeVisualProperties(actual,visualProperties);
    applyNativeFades(actual,fades);
    if(!project.SetCurrentTimeline(timeline))throw Error('음악을 배치할 타임라인으로 전환하지 못했습니다.');
    importNativeMusic(project.GetMediaPool(),timeline,music,totalFrames);
    soundTracks.forEach((clips,index)=>importNativeMusic(project.GetMediaPool(),timeline,clips,totalFrames,'AICUT 효과음 '+(index+1)));
    const subtitles=importSubtitleTrack(project.GetMediaPool(),timeline,result.editor_subtitles,fps,totalFrames);
    const grade=result.style_edit_plan?.monochrome_cuts?.length
      ? ' 흑백 연출은 완성 MP4에 적용됩니다. 이 타임라인에서는 해당 컷의 채도를 직접 조정하세요.' : '';
    return {message:name+' 편집 타임라인을 만들었습니다. '+subtitles+grade};
  }
};
app.whenReady().then(()=>{
  try{sdk=require('./WorkflowIntegration.node'); if(sdk.Initialize('com.aicut.resolve.workflow')) resolve=sdk.GetResolve();}catch(e){job={status:'UNAVAILABLE',error:'Studio 플러그인 호스트 연결 실패: '+e.message};}
  win=new BrowserWindow({width:640,height:760,webPreferences:{preload:path.join(__dirname,'preload.cjs'),sandbox:true,contextIsolation:true,nodeIntegration:false}});
  win.setMenu(null);
  win.webContents.setWindowOpenHandler(()=>({action:'deny'}));
  win.webContents.on('will-navigate',(event,url)=>{if(url!==page)event.preventDefault();});
  ipcMain.handle('aicut:command',async(event,action,arg)=>{
    if(event.sender!==win.webContents || event.senderFrame!==win.webContents.mainFrame || event.senderFrame.url!==page) throw Error('Invalid sender');
    try{if(!Object.hasOwn(handlers,action)) throw Error('지원하지 않는 명령'); return {ok:true,data:await handlers[action](arg)};}catch(e){return {ok:false,error:e.message};}
  });
  win.on('close',event=>{if(child){event.preventDefault(); win.webContents.send('aicut:busy','분석 중에는 창을 닫을 수 없습니다.');}});
  win.loadFile(path.join(__dirname,'index.html'));
});
app.on('window-all-closed',()=>app.quit());
app.on('will-quit',()=>{if(sdk && resolve)sdk.CleanUp();});
