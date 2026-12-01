const {contextBridge,ipcRenderer}=require('electron');
contextBridge.exposeInMainWorld('aicut',{
  command:(action,arg)=>ipcRenderer.invoke('aicut:command',action,arg),
  onBusy:callback=>ipcRenderer.on('aicut:busy',(_event,message)=>callback(message))
});
