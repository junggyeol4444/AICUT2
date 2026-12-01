// A request is kept until the run is accepted, so a lost response or a busy
// project does not create another draft when the user retries the same choice.
export async function createEpisodeVersion({project, source, style, directory, storage, newId, create, run}) {
  const key='aicut-version:'+JSON.stringify([project,source,style,directory]);
  const requestId=storage.getItem(key)||newId();
  storage.setItem(key,requestId);
  const version=await create(source,{request_id:requestId,editing_style_id:style,output_directory:directory});
  try {
    await run(project,{render_only:true,only_incomplete:true,options:{editing_style_id:style,
      editing_style_snapshot:null,render:true,compose_longform:false,ensure_basic_edit:true,
      render_output_directory:directory,render_episode_ids:[version.episode_id],basic_subtitles:true}});
  } catch(error) {
    const pending=new Error('새 버전 초안은 보존했습니다. 다시 시도하거나 해당 영상에서 저장을 눌러 주세요. '+error.message);
    pending.versionId=version.episode_id;
    throw pending;
  }
  storage.removeItem(key);
  return version;
}
