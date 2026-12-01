const status=document.querySelector('#status'), start=document.querySelector('#start');
let signature='',busy=false,sourceSelected=false,outputDirectory='';
function updateStart(){start.disabled=busy||!sourceSelected||!outputDirectory;}
async function command(action,arg){const response=await window.aicut.command(action,arg); if(!response.ok)throw Error(response.error);return response.data;}
document.querySelector('#select').onclick=async()=>{try{const info=await command('selection');document.querySelector('#source').textContent=info.name+' · '+info.fps+' FPS';sourceSelected=true;}catch(e){status.textContent=e.message;sourceSelected=false;}updateStart();};
document.querySelector('#choose-output').onclick=async()=>{try{const result=await command('choose-output');if(result.path){outputDirectory=result.path;document.querySelector('#output').textContent=result.path;}}catch(e){status.textContent=e.message;}updateStart();};
start.onclick=async()=>{busy=true;updateStart();try{await command('start',{styleId:document.querySelector('#editing-style').value,outputDirectory});status.textContent='분석과 영상 저장을 시작했습니다.';}catch(e){busy=false;status.textContent=e.message;}updateStart();};
async function loadStyles(){try{const styles=await command('styles');const select=document.querySelector('#editing-style');select.replaceChildren(new Option('선택 안 함',''));for(const s of styles)select.append(new Option(s.category+' / '+s.name,s.style_id));}catch(e){status.textContent=e.message;}}
document.querySelector('#refresh-styles').onclick=loadStyles;
loadStyles();
window.aicut.onBusy(message=>{status.textContent=message;});
async function refresh(){try{
 const data=await command('status');busy=data.status==='RUNNING';updateStart();
 const next=JSON.stringify(data);
 if(next!==signature){signature=next;status.textContent=data.error||data.message||({IDLE:'영상을 가져와 주세요',RUNNING:'영상 분석 중',COMPLETE:'분석 작업 종료',UNAVAILABLE:'Studio 연결 필요'}[data.status]||data.status);
 const container=document.querySelector('#results');container.replaceChildren();
 for(const episode of data.episodes||[]){
   const row=document.createElement('div');row.className='result';
   const text=document.createElement('p');text.textContent=episode.episode_id+' · '+episode.active_cut_count+'개 컷';
   const button=document.createElement('button');button.textContent='편집 가능한 타임라인 만들기';
   button.onclick=async()=>{button.disabled=true;try{status.textContent=(await command('import',episode.episode_id)).message;}catch(e){status.textContent=e.message;button.disabled=false;}};
   row.append(text,button);
   if(episode.editor_subtitles?.status==='ready'){
     const captions=document.createElement('button');captions.textContent='편집 자막 파일 위치 보기';
     captions.onclick=async()=>{try{status.textContent=(await command('reveal-subtitles',episode.episode_id)).message;}catch(e){status.textContent=e.message;}};
     row.append(captions);
   }
   if(episode.rendered_path){const rendered=document.createElement('button');rendered.textContent='효과가 반영된 완성 영상 가져오기';rendered.onclick=async()=>{try{status.textContent=(await command('import-rendered',episode.episode_id)).message;}catch(e){status.textContent=e.message;}};row.append(rendered);}
   container.append(row);
 }
 if(!container.children.length)container.textContent='아직 편집 결과가 없습니다.';
 }
 }catch(e){status.textContent=e.message;}finally{setTimeout(refresh,1500);}}
refresh();
