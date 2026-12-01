import test from 'node:test';
import assert from 'node:assert/strict';
import { thumbnailDesignHtml, thumbnailDraftPayload, thumbnailDraftsHtml, thumbnailUploadButton } from '../src/thumbnail-design.js';
import { api } from '../src/api.js';

const escape = value => String(value ?? '').replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('"','&quot;');
const fields = {text:' 역대급 \r\n\n반전 엔딩 ', highlight:'반전', font:'Malgun Gothic', textColor:'#ffffff',
  highlightColor:'#ffe400', layouts:['bottom_band','top_title'], count:'2'};

test('thumbnail payload keeps the user text and checks the same limits as the backend', () => {
  assert.deepEqual(thumbnailDraftPayload(fields, [3.5]), {text:'역대급\n반전 엔딩', highlight:'반전', font_name:'Malgun Gothic',
    text_color:'#FFFFFF', highlight_color:'#FFE400', layouts:['bottom_band','top_title'], count:2, exclude_sec:[3.5]});
  assert.throws(() => thumbnailDraftPayload({...fields, text:''}), /문구를 입력/);
  assert.throws(() => thumbnailDraftPayload({...fields, text:'a\nb\nc\nd'}), /3줄/);
  assert.throws(() => thumbnailDraftPayload({...fields, text:'가'.repeat(25)}), /24자/);
  assert.throws(() => thumbnailDraftPayload({...fields, highlight:'없는말'}), /그대로/);
  assert.throws(() => thumbnailDraftPayload({...fields, layouts:[]}), /배치/);
  assert.throws(() => thumbnailDraftPayload({...fields, count:'7'}), /1~6/);
});

test('drafts list escapes labels, the panel starts with every layout and upload button needs a finished upload', () => {
  const html = thumbnailDraftsHtml([{data_url:'data:image/jpeg;base64,AAA', layout_name:'<아래 띠>', time_sec:4.46, path:'x'}], escape);
  assert.match(html, /&lt;아래 띠>/);
  assert.match(html, /4\.5초 장면/);
  assert.match(html, /value="0" checked/);
  assert.equal((thumbnailDesignHtml().match(/name="thumb_layout"[^>]*checked/g) || []).length, 3);
  assert.equal(thumbnailUploadButton({status:'UPLOADING', youtube_video_id:'v', thumbnail_path:'t', upload_id:'u'}), '');
  assert.equal(thumbnailUploadButton({status:'COMPLETE', youtube_video_id:'v', thumbnail_path:null, upload_id:'u'}), '');
  assert.match(thumbnailUploadButton({status:'COMPLETE', youtube_video_id:'v', thumbnail_path:'t', upload_id:'u'}), /썸네일 올리기/);
  assert.match(thumbnailUploadButton({status:'COMPLETE', youtube_video_id:'v', thumbnail_path:'t', upload_id:'u', thumbnail_uploaded_at:'x'}), /다시 올리기/);
  assert.equal(typeof api.thumbnailDrafts, 'function');
  assert.equal(typeof api.chooseThumbnail, 'function');
  assert.equal(typeof api.uploadThumbnail, 'function');
});
