const { contextBridge, ipcRenderer } = require('electron');

contextBridge.exposeInMainWorld('marcSetup', {
  onLine: (cb) => ipcRenderer.on('setup:line', (_e, line) => cb(line)),
  onDone: (cb) => ipcRenderer.on('setup:done', (_e, ok, message) => cb(ok, message)),
  finish: () => ipcRenderer.send('setup:finish'),
});
