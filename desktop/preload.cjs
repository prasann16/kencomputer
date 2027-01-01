const { contextBridge, ipcRenderer } = require('electron');
contextBridge.exposeInMainWorld('kenDesktop', {
  platform: process.platform,
  setTheme: (preference) => ipcRenderer.invoke('theme:set', preference),
  microphonePermission: () => ipcRenderer.invoke('microphone:permission'),
  microphoneSettings: (kind) => ipcRenderer.invoke('microphone:settings', kind),
  pickFolder: () => ipcRenderer.invoke('folder:pick'),
  pickFiles: () => ipcRenderer.invoke('files:pick'),
  openFolder: (folder) => ipcRenderer.invoke('folder:open', folder),
  openFile: (file) => ipcRenderer.invoke('file:open', file),
  showFile: (file) => ipcRenderer.invoke('file:show', file),
  popupMenu: (items) => ipcRenderer.invoke('menu:popup', items),
  connectBrowser: (id) => ipcRenderer.invoke('browser:connect', id),
  connectChrome: () => ipcRenderer.invoke('browser:connect', 'chrome'), // pages from an engine older than the browser picker
  botTokenFromClipboard: () => ipcRenderer.invoke('clipboard:bot-token'),
  copyText: (text) => ipcRenderer.invoke('clipboard:write', text),
  updateFailed: () => ipcRenderer.invoke('update:failed'),
  updateStatus: () => ipcRenderer.invoke('update:status'),
  checkForUpdates: () => ipcRenderer.invoke('update:check'),
  installUpdate: () => ipcRenderer.invoke('update:install'),
  coffeeChanged: () => ipcRenderer.invoke('coffee:check'),
  onUpdateState: (callback) => { const listener = (_event, state) => callback(state); ipcRenderer.on('update:state', listener); return () => ipcRenderer.removeListener('update:state', listener); },
});
