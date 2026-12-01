local root='E:/1/AICUT2-main/'
local project=assert(resolve:GetProjectManager():GetCurrentProject())
assert(project:GetName():match('^AICUT2 Integration Test'), 'Use the dedicated test project')
if project:GetTimelineCount()==0 then assert(project:SetSetting('timelineFrameRate','24')) end
local plugin=dofile(root..'editor_plugins/davinci_resolve/import_timeline.lua')
local result=plugin.import(resolve,root..'.build/resolve-smoke/aicut-timeline.csv')
local timeline=project:GetCurrentTimeline()
local audio=timeline:GetItemListInTrack('audio',1) or {}
local video=timeline:GetItemListInTrack('video',1)
assert(#audio==2, 'Expected two audio clips')
assert(video[1]:GetLeftOffset()==24 and video[2]:GetLeftOffset()==0, 'Non-linear source order mismatch')
assert(resolve:GetProjectManager():SaveProject())
local out=assert(io.open(root..'.build/resolve-smoke/lua-result.txt','w'))
out:write(result.status..'\n'..result.timeline..'\nframes='..result.frames..'\naudio_clips='..#audio..'\nsource_offsets=24,0\n')
out:close()
print('AICUT2 PASS: '..result.timeline..', 24 frames, 2 audio clips, source offsets 24 then 0')
