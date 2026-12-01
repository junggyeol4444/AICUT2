-- AICUT2 native Resolve importer. No external Python or Studio required.
local M = {}
local function source_key(path)
    local key=(path or ''):gsub('\\','/')
    if key:match('^%a:/') or key:match('^//') then key=key:lower() end
    return key
end

local function imported_media(folder, source)
    for _,clip in ipairs(folder:GetClipList() or {}) do
        local path=(clip:GetClipProperty() or {})['File Path']
        if path and path~='' and (not source or source_key(path)==source_key(source)) then return clip end
    end
    for _,child in ipairs(folder:GetSubFolderList() or {}) do
        local clip=imported_media(child,source)
        if clip then return clip end
    end
end

local function request_media()
    print('영상을 가져와 주세요')
    return {status='WAITING_FOR_MEDIA',message='영상을 가져와 주세요',clip_count=0}
end
function M.csv(text)
    text = text:gsub('^\239\187\191', '')
    local rows, row, field, quoted, i = {}, {}, '', false, 1
    while i <= #text do
        local c = text:sub(i,i)
        if quoted then
            if c == '"' then
                if text:sub(i+1,i+1) == '"' then field=field..'"'; i=i+1
                else quoted=false end
            else field=field..c end
        elseif c == '"' then quoted=true
        elseif c == ',' then table.insert(row,field); field=''
        elseif c == '\n' then
            table.insert(row,(field:gsub('\r$', ''))); table.insert(rows,row); row={}; field=''
        else field=field..c end
        i=i+1
    end
    assert(not quoted, 'Unclosed CSV quote')
    if field~='' or #row>0 then table.insert(row,field); table.insert(rows,row) end
    local result, headers = {}, rows[1] or {}
    local columns={}
    for _,key in ipairs(headers) do columns[key]=true end
    assert(columns.source_file and columns.source_in_sec and columns.source_out_sec, 'Missing AICUT CSV columns')
    for n=2,#rows do
        local record={}
        for j,key in ipairs(headers) do record[key]=rows[n][j] end
        if #rows[n]>1 then
            assert(record.source_file and record.source_file~='', 'Missing source file')
            table.insert(result,record)
        end
    end
    return result
end

function M.import(resolve, path)
    assert(io and io.open, 'File reading is unavailable in this execution context. Run from Workspace > Scripts > AICUT2.')
    local file=assert(io.open(path,'rb'), 'Cannot open CSV')
    local text=file:read('*a'); file:close()
    local active, source={}, nil
    for _,row in ipairs(M.csv(text)) do
        if row.pacing_mode~='CUT' then
            assert(not source or source==row.source_file, 'Only single-source edits supported')
            source=row.source_file; table.insert(active,row)
        end
    end
    if #active==0 then return {status='NO_CONTENT',clip_count=0} end
    local project=assert(resolve:GetProjectManager():GetCurrentProject(), 'Open a project first')
    local pool=project:GetMediaPool()
    local item=imported_media(pool:GetRootFolder(),source)
    if not item then return request_media() end
    local media={item}
    local properties=media[1]:GetClipProperty()
    local fps, frames=tonumber(properties.FPS), tonumber(properties.Frames)
    assert(fps and fps>0 and frames and frames>0, 'Unknown source FPS or frame count')
    assert(tonumber(project:GetSetting('timelineFrameRate'))==fps, 'Project FPS must match source FPS')
    local retimed=false
    for _,row in ipairs(active) do
        local rate=tonumber(row.playback_rate or '1')
        assert(rate and rate>0, 'Invalid playback rate')
        if rate~=1 then retimed=true end
    end
    if retimed then return M.import_retimed(project,pool,path,active,fps) end
    local clips,total={},0
    for _,row in ipairs(active) do
        assert(not row.pacing_mode or row.pacing_mode=='' or row.pacing_mode=='KEEP' or row.pacing_mode=='TRIM', 'Speed changes not supported')
        local a,b=tonumber(row.source_in_sec),tonumber(row.source_out_sec)
        assert(a and b and a>=0 and b>a and b<math.huge, 'Invalid cut range')
        local first,stop=math.floor(a*fps+0.5),math.floor(b*fps+0.5)
        assert(stop>first and stop<=frames, 'Cut outside source or shorter than one frame')
        table.insert(clips,{mediaPoolItem=media[1],startFrame=first,endFrame=stop-1})
        total=total+stop-first
    end
    local base='AICUT Timeline'
    local names={}
    for i=1,project:GetTimelineCount() do names[project:GetTimelineByIndex(i):GetName()]=true end
    local name,n=base,1
    while names[name] do name=base..' '..n; n=n+1 end
    local timeline=assert(pool:CreateTimelineFromClips(name,clips), 'Timeline creation failed')
    assert(project:SetCurrentTimeline(timeline), 'Timeline created but activation failed: '..name)
    local actual=timeline:GetItemListInTrack('video',1) or {}
    local duration=0
    for _,clip in ipairs(actual) do duration=duration+clip:GetDuration() end
    assert(#actual==#clips and duration==total, 'Timeline verification failed: '..name)
    return {status='IMPORTED',timeline=name,clip_count=#clips,frames=total}
end

-- Resolve's scripting API has no clip speed setting; a retimed edit is
-- imported from the FCPXML AICUT writes beside the CSV.
function M.import_retimed(project,pool,path,active,fps)
    local fcpxml=path:gsub('[^/\\]+$','aicut-timeline.fcpxml')
    local probe=io.open(fcpxml,'rb')
    assert(probe, 'Speed-changed cuts need aicut-timeline.fcpxml next to the CSV')
    probe:close()
    local expected={}
    for _,row in ipairs(active) do
        local seconds=tonumber(row.output_duration_sec)
        assert(seconds and seconds>0, 'Missing output duration; export again with the latest AICUT')
        table.insert(expected,math.floor(seconds*fps+0.5))
    end
    local name='AICUT Timeline Retimed '..tostring(os.time())
    local timeline=assert(pool:ImportTimelineFromFile(fcpxml,{timelineName=name}), 'Retimed timeline import failed')
    assert(project:SetCurrentTimeline(timeline), 'Timeline created but activation failed: '..name)
    local actual=timeline:GetItemListInTrack('video',1) or {}
    assert(#actual==#expected, 'Timeline verification failed: '..name)
    local total=0
    for index,clip in ipairs(actual) do
        assert(math.abs(clip:GetDuration()-expected[index])<=1, 'Imported clip length does not match playback speed: '..name)
        total=total+clip:GetDuration()
    end
    return {status='IMPORTED',timeline=name,clip_count=#actual,frames=total,retimed=true}
end

function M.run(resolve, fusion)
    local project=resolve:GetProjectManager():GetCurrentProject()
    if not project or not imported_media(project:GetMediaPool():GetRootFolder()) then
        return request_media()
    end
    local path=fusion:RequestFile()
    if not path then return end
    assert(path:lower():match('%.csv$'), 'Select aicut-timeline.csv exported by AICUT')
    local result=M.import(resolve,path)
    if result.status=='WAITING_FOR_MEDIA' then return result end
    print('AICUT2: '..result.status..' | '..(result.timeline or '')..' | clips: '..result.clip_count)
    return result
end
return M
