-- Run from repository root with Resolve's fuscript.exe.
local importer=dofile('editor_plugins/davinci_resolve/import_timeline.lua')
local rows=importer.csv('\239\187\191source_file,source_in_sec,source_out_sec,reason\r\n"E:/한글, video.mp4",1,2,"quote ""and""\nnewline"\r\n')
assert(#rows==1)
assert(rows[1].source_file=='E:/한글, video.mp4')
assert(rows[1].reason=='quote "and"\nnewline')
assert(#importer.csv('source_file,source_in_sec,source_out_sec\n')==0)
assert(not pcall(importer.csv,'source_file\n"unclosed'))
assert(not pcall(importer.csv,'wrong,columns\n1,2\n'))
local item={GetClipProperty=function() return {FPS='24',Frames='48',['File Path']='source.mp4'} end}
local captured
local timeline={GetItemListInTrack=function() return {{GetDuration=function() return 12 end},{GetDuration=function() return 12 end}} end}
local folder={GetClipList=function() return {item} end,GetSubFolderList=function() return {} end}
local pool={GetRootFolder=function() return folder end,
    ImportMedia=function() error('Media must be imported by the user') end,
    CreateTimelineFromClips=function(_,name,clips) captured=clips; return timeline end}
local project={GetMediaPool=function() return pool end,GetSetting=function() return '24' end,
    GetTimelineCount=function() return 0 end,SetCurrentTimeline=function() return true end}
local resolve={GetProjectManager=function() return {GetCurrentProject=function() return project end} end}
local fixture=os.tmpname()
local file=assert(io.open(fixture,'w'))
file:write('source_file,source_in_sec,source_out_sec,pacing_mode\nsource.mp4,1,1.5,KEEP\nsource.mp4,0,1,CUT\nsource.mp4,0,0.5,TRIM\n')
file:close()
local result=importer.import(resolve,fixture)
os.remove(fixture)
assert(result.frames==24 and result.clip_count==2)
assert(captured[1].startFrame==24 and captured[1].endFrame==35)
assert(captured[2].startFrame==0 and captured[2].endFrame==11)
folder.GetClipList=function() return {} end
local waiting=importer.run(resolve,{RequestFile=function() error('Do not open CSV picker without media') end})
assert(waiting.status=='WAITING_FOR_MEDIA' and waiting.message=='영상을 가져와 주세요')
print('AICUT2 CSV tests PASS')

-- Speed-changed cuts: imported from the FCPXML beside the CSV and checked by output length.
local directory=os.tmpname(); os.remove(directory)
local csv_path=directory..'-aicut-timeline.csv'
local fcpxml=csv_path:gsub('[^/\\]+$','aicut-timeline.fcpxml')
folder.GetClipList=function() return {item} end
assert(io.open(fcpxml,'w')):close()
file=assert(io.open(csv_path,'w'))
file:write('source_file,source_in_sec,source_out_sec,pacing_mode,playback_rate,output_duration_sec\nsource.mp4,0,0.5,KEEP,0.5,1\nsource.mp4,1,1.5,KEEP,1,0.5\n')
file:close()
local imported
pool.ImportTimelineFromFile=function(_,path,options) imported={path,options.timelineName}; return {GetItemListInTrack=function()
    return {{GetDuration=function() return 24 end},{GetDuration=function() return 12 end}} end} end
pool.CreateTimelineFromClips=function() error('Speed changes must not use CreateTimelineFromClips') end
local retimed=importer.import(resolve,csv_path)
assert(retimed.retimed and retimed.frames==36 and imported[1]==fcpxml)
pool.ImportTimelineFromFile=function() return {GetItemListInTrack=function()
    return {{GetDuration=function() return 12 end},{GetDuration=function() return 12 end}} end} end
assert(not pcall(importer.import,resolve,csv_path))
os.remove(csv_path); os.remove(fcpxml)
