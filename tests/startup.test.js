import test from 'node:test';
import assert from 'node:assert/strict';
import {createRequire} from 'node:module';
import {EventEmitter} from 'node:events';
const {chooseStartup,installedEditors}=createRequire(import.meta.url)('../desktop/editors.cjs');
function dialogFor(responses) {const calls=[]; return {calls,async showMessageBox(options){calls.push(options); return {response:responses.shift()??0};}};}
test('program mode displays project and media guidance without launching an editor',async()=>{
 const dialog=dialogFor([0,0]);
 assert.equal(await chooseStartup({dialog,spawn:()=>assert.fail('unexpected launch')}),true);
 assert.equal(dialog.calls.length,1);
});
test('editor mode launches only the chosen executable and then displays guidance',async()=>{
 const dialog=dialogFor([1,1,0]);let launched;
 const spawn=(exe,args,options)=>{launched={exe,args,options};const p=new EventEmitter();p.unref=()=>{};queueMicrotask(()=>p.emit('spawn'));return p;};
 let guide;
 assert.equal(await chooseStartup({dialog,spawn,showEditorGuide:async editor=>{guide=editor;},discover:()=>[{name:'Resolve',executable:'resolve.exe'},{name:'Blender',executable:'blender.exe'}]}),false);
 assert.equal(launched.exe,'blender.exe');assert.equal(launched.options.shell,false);
 assert.equal(guide.name,'Blender');assert.equal(dialog.calls.length,2);
});
test('editor selection cancel returns to startup and exit launches nothing',async()=>{
 const dialog=dialogFor([1,1,2]);
 assert.equal(await chooseStartup({dialog,spawn:()=>assert.fail(),discover:()=>[{name:'Resolve'}]}),false);
});
test('discovery excludes missing executables',()=>{
 assert.deepEqual(installedEditors('C:/Apps',()=>false,()=>[]),[]);
 const found=installedEditors('C:/Apps',p=>p.endsWith('Resolve.exe'),()=>[]);
 assert.equal(found.length,1);assert.equal(found[0].id,'resolve');
});
test('editor mode stays active until the persistent guide is explicitly closed',async()=>{
 const dialog=dialogFor([1,0]);let closeGuide,finished=false;
 const spawn=()=>{const p=new EventEmitter();p.unref=()=>{};queueMicrotask(()=>p.emit('spawn'));return p;};
 const task=chooseStartup({dialog,spawn,discover:()=>[{name:'Resolve',executable:'resolve.exe'}],showEditorGuide:()=>new Promise(resolve=>{closeGuide=resolve;})}).then(()=>{finished=true;});
 await new Promise(resolve=>setImmediate(resolve));
 assert.equal(finished,false);assert.equal(typeof closeGuide,'function');
 closeGuide();await task;assert.equal(finished,true);
});
