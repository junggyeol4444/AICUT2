import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import {createHash} from 'node:crypto';
import api from '../editor_plugins/resolve_workflow/caption-track.cjs';

function file(t) {
  const dir=fs.mkdtempSync(path.join(os.tmpdir(),'aicut-captions-'));
  const filename=path.join(dir,'편집 자막.srt');
  const content='\uFEFF1\n00:00:00,133 --> 00:00:00,567\n첫\n\n2\n00:00:00,567 --> 00:00:01,001\n첫 단어\n';
  fs.writeFileSync(filename,content);
  t.after(()=>{fs.unlinkSync(filename);fs.rmdirSync(dir);});
  return {status:'ready',path:filename,count:2,sha256:createHash('sha256').update(content).digest('hex')};
}

test('Resolve verifies both editable cue boundaries against the timeline origin at NTSC rate',t=>{
  const asset=file(t),fps=30000/1001,base=107892,media={};
  let placed=false,tracks=0;
  const createItem=(offset,duration)=>({GetStart:()=>base+offset,GetDuration:()=>duration});
  const timeline={GetStartFrame:()=>base, GetTrackCount:()=>tracks,
    AddTrack:type=>{assert.equal(type,'subtitle');tracks++;return true;},
    GetItemListInTrack:()=>placed?[createItem(17,13),createItem(4,13)]:[]};
  const pool={ImportMedia:args=>{assert.deepEqual(args,[{FilePath:asset.path}]);return [media];},
    AppendToTimeline:args=>{assert.deepEqual(args,[{mediaPoolItem:media,trackIndex:1,recordFrame:base}]);placed=true;}};
  assert.match(api.importSubtitleTrack(pool,timeline,asset,fps,40),/자막 2개의 시작 프레임과 길이/);
});

test('rejected or mistimed subtitle placement keeps SRT available and does not claim success',t=>{
  const asset=file(t),fps=30000/1001;
  const pool={ImportMedia:()=>[{}],AppendToTimeline:()=>[]};
  const timeline={GetStartFrame:()=>10000, GetTrackCount:()=>1, GetItemListInTrack:()=>[]};
  assert.match(api.importSubtitleTrack(pool,timeline,asset,fps,40),/시각을 확인하지 못했습니다/);
  pool.AppendToTimeline=()=>{throw Error('unsupported');};
  assert.match(api.importSubtitleTrack(pool,timeline,asset,fps,40),/자동 배치를 확인하지 못했습니다/);
  pool.ImportMedia=()=>[];
  assert.match(api.importSubtitleTrack(pool,timeline,asset,fps,40),/자막 가져오기/);
  fs.appendFileSync(asset.path,'편집');
  assert.match(api.importSubtitleTrack(pool,timeline,asset,fps,40),/변경됐습니다/);
});
