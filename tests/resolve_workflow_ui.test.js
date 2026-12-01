import test from 'node:test';
import assert from 'node:assert/strict';
import vm from 'node:vm';
import fs from 'node:fs';

test('workflow requires user source and output choices, preserves cancelled choice and allows retry', async()=>{
  const elements=new Map();
  const element=id=>{
    if(!elements.has(id))elements.set(id,{value:'',disabled:true,textContent:'',children:[],replaceChildren(...items){this.children=items;},append(...items){this.children.push(...items);}});
    return elements.get(id);
  };
  const requests=[];
  let chosen='E:\\사용자 출력',failStart=true;
  const context={document:{querySelector:element,createElement:()=>element(Symbol())},
    Option:function(text,value){this.text=text;this.value=value;},setTimeout:()=>{},
    window:{aicut:{onBusy:()=>{},command:async(action,arg)=>{
      requests.push([action,arg]);
      if(action==='styles')return {ok:true,data:[]};
      if(action==='status')return {ok:true,data:{status:'IDLE',episodes:[]}};
      if(action==='selection')return {ok:true,data:{name:'원본',fps:60}};
      if(action==='choose-output')return {ok:true,data:{path:chosen}};
      if(action==='start')return failStart?{ok:false,error:'재시도 가능'}:{ok:true,data:{status:'RUNNING'}};
      throw Error(action);
    }}}};
  vm.runInNewContext(fs.readFileSync(new URL('../editor_plugins/resolve_workflow/renderer.js',import.meta.url),'utf8'),context);
  await new Promise(resolve=>setImmediate(resolve));
  await element('#select').onclick();
  assert.equal(element('#start').disabled,true);
  await element('#choose-output').onclick();
  assert.equal(element('#start').disabled,false);
  chosen=null;
  await element('#choose-output').onclick();
  assert.equal(element('#output').textContent,'E:\\사용자 출력');
  element('#editing-style').value='user-style';
  await element('#start').onclick();
  const request=requests.find(([action])=>action==='start')[1];
  assert.equal(request.outputDirectory,'E:\\사용자 출력');
  assert.equal(request.styleId,'user-style');
  assert.equal(element('#start').disabled,false);
  failStart=false;
  await element('#start').onclick();
  assert.equal(element('#start').disabled,true);
});
