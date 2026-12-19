const { contextBridge, ipcRenderer } = require('electron');

contextBridge.exposeInMainWorld('marc', {
  port: '8765',
  onWake: (cb) => ipcRenderer.on('wake', () => cb()),
  onStop: (cb) => ipcRenderer.on('stop', () => cb()),
  onDismiss: (cb) => ipcRenderer.on('dismiss', () => cb()),
  onDevInput: (cb) => ipcRenderer.on('dev-input', () => cb()),
  hidden: () => ipcRenderer.send('win:hidden'),
  show: () => ipcRenderer.send('win:show'),
  passive: () => ipcRenderer.send('win:passive'),
});
