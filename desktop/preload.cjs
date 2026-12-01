const { contextBridge, ipcRenderer } = require('electron');
contextBridge.exposeInMainWorld('aicutDesktop', {
  request: (path, options) => ipcRenderer.invoke('aicut:request', path, options),
  selectMedia: () => ipcRenderer.invoke('aicut:select-media'),
  selectAudio: () => ipcRenderer.invoke('aicut:select-audio'),
  selectOutput: () => ipcRenderer.invoke('aicut:select-output'),
  openOutput: (project, episode) => ipcRenderer.invoke('aicut:open-output', project, episode),
  profile: changes => ipcRenderer.invoke('aicut:profile', changes),
  openAccountUrl: url => ipcRenderer.invoke('aicut:open-account-url',url),
  openLearningYoutube: url => ipcRenderer.invoke('aicut:open-learning-youtube',url),
  updateSettings: changes => ipcRenderer.invoke('aicut:update-settings', changes),
  checkUpdate: () => ipcRenderer.invoke('aicut:check-update'),
  openRelease: url => ipcRenderer.invoke('aicut:open-release', url),
  onNavigate: callback => {const listener=(_event,view)=>callback(view);ipcRenderer.on('aicut:navigate',listener);return ()=>ipcRenderer.removeListener('aicut:navigate',listener);},
});
