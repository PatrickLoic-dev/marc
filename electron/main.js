const { app, BrowserWindow, globalShortcut, ipcMain, screen, Tray, Menu, nativeImage } = require('electron');
const { spawn } = require('child_process');
const path = require('path');
const fs = require('fs');

const ROOT = path.join(__dirname, '..');
const PORT = process.env.MARC_PORT || '8765';
const WIN_W = 420;
const WIN_H = 560;
const MARGIN = 12;
let win = null;
let tray = null;
let sidecar = null;
let rendererReady = false;
let micOn = true;

// Une seule instance de Marc à la fois
const gotLock = app.requestSingleInstanceLock();
if (!gotLock) app.quit();

// ── Sidecar Python ──────────────────────────────────────────────────────────
function pythonExe() {
  const venv = path.join(ROOT, 'sidecar', '.venv', 'Scripts', 'python.exe');
  return fs.existsSync(venv) ? venv : 'python';
}

function startSidecar() {
  sidecar = spawn(pythonExe(), ['run.py'], {
    cwd: path.join(ROOT, 'sidecar'),
    env: { ...process.env, MARC_PORT: PORT, PYTHONUNBUFFERED: '1' },
    windowsHide: true,
  });
  sidecar.stdout.on('data', (d) => console.log('[sidecar]', d.toString().trim()));
  sidecar.stderr.on('data', (d) => console.error('[sidecar]', d.toString().trim()));
  sidecar.on('exit', (code) => console.log('[sidecar] exit', code));
}

async function waitForSidecar(timeoutMs = 15000) {
  const start = Date.now();
  while (Date.now() - start < timeoutMs) {
    try {
      const r = await fetch(`http://127.0.0.1:${PORT}/health`);
      if (r.ok) return true;
    } catch {}
    await new Promise((r) => setTimeout(r, 250));
  }
  return false;
}

async function setMic(enabled) {
  micOn = enabled;
  try {
    await fetch(`http://127.0.0.1:${PORT}/mic`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ enabled }),
    });
  } catch {}
  buildTrayMenu();
}

// ── Fenêtre : transparente, coin bas-droit, traversable par la souris ───────
function placeWindow() {
  const { workArea } = screen.getPrimaryDisplay();
  win.setBounds({
    width: WIN_W,
    height: WIN_H,
    x: Math.round(workArea.x + workArea.width - WIN_W - MARGIN),
    y: Math.round(workArea.y + workArea.height - WIN_H - MARGIN),
  });
}

function createWindow() {
  win = new BrowserWindow({
    width: WIN_W,
    height: WIN_H,
    frame: false,
    transparent: true,
    backgroundColor: '#00000000',
    hasShadow: false,
    resizable: false,
    alwaysOnTop: true,
    skipTaskbar: true,      // Marc n'existe que dans le system tray
    focusable: false,
    show: false,
    webPreferences: {
      preload: path.join(__dirname, 'preload.js'),
      contextIsolation: true,
      nodeIntegration: false,
      autoplayPolicy: 'no-user-gesture-required', // Marc doit pouvoir parler sans clic
    },
  });
  placeWindow();
  win.setAlwaysOnTop(true, 'screen-saver');
  win.setIgnoreMouseEvents(true, { forward: true });
  win.loadFile(path.join(ROOT, 'renderer', 'index.html'));
  win.webContents.on('did-finish-load', () => { rendererReady = true; });
  screen.on('display-metrics-changed', placeWindow);
}

function wake() {
  if (!win || !rendererReady) return;
  placeWindow();
  win.showInactive(); // apparaît sans voler le focus
  win.webContents.send('wake');
}

function toggle() {
  if (!win) return;
  if (win.isVisible()) win.webContents.send('dismiss');
  else wake();
}

function openDevInput() {
  // Entrée texte de secours (tests), invisible par défaut : Ctrl+Shift+T
  if (!win) return;
  win.setFocusable(true);
  win.setIgnoreMouseEvents(false);
  win.show();
  win.focus();
  win.webContents.send('wake');
  win.webContents.send('dev-input');
}

// ── Démarrage automatique avec Windows (désactivé par défaut, réglable depuis le tray) ──────────
function autoStart() {
  try { return app.getLoginItemSettings({ path: process.execPath, args: [ROOT] }).openAtLogin; } catch { return false; }
}
function setAutoStart(on) {
  // en développement, process.execPath est electron.exe : il faut lui passer le dossier de l'appli
  app.setLoginItemSettings({ openAtLogin: on, path: process.execPath, args: app.isPackaged ? [] : [ROOT] });
  buildTrayMenu();
}

// ── Tray ────────────────────────────────────────────────────────────────────
function buildTrayMenu() {
  tray.setContextMenu(Menu.buildFromTemplate([
    { label: 'Réveiller Marc', accelerator: 'Ctrl+Alt+M', click: wake },
    { label: 'Micro actif (écoute « Marc »)', type: 'checkbox', checked: micOn, click: (i) => setMic(i.checked) },
    { label: 'Faire taire Marc', accelerator: 'Ctrl+Alt+S', click: () => win && win.webContents.send('stop') },
    { label: 'Entrée texte (tests)', accelerator: 'Ctrl+Shift+T', click: openDevInput },
    { type: 'separator' },
    { label: 'Lancer Marc au démarrage de Windows', type: 'checkbox', checked: autoStart(), click: (i) => setAutoStart(i.checked) },
    { type: 'separator' },
    { label: 'Quitter Marc', click: () => app.quit() },
  ]));
}

// ── IPC ─────────────────────────────────────────────────────────────────────
ipcMain.on('win:hidden', () => { if (win) win.hide(); });
// Le renderer demande l'affichage (réveil par la voix, réponse spontanée...)
ipcMain.on('win:show', () => {
  if (!win) return;
  if (!win.isVisible()) { placeWindow(); win.showInactive(); }
});
ipcMain.on('win:passive', () => {
  if (!win) return;
  win.setIgnoreMouseEvents(true, { forward: true });
  win.setFocusable(false);
});

// ── App ─────────────────────────────────────────────────────────────────────
app.whenReady().then(async () => {
  if (!gotLock) return;
  startSidecar();
  await waitForSidecar();
  createWindow();

  tray = new Tray(nativeImage.createFromPath(path.join(ROOT, 'assets', 'tray.png')));
  tray.setToolTip('Marc — dis « Marc » ou Ctrl+Alt+M');
  buildTrayMenu();
  tray.on('click', toggle);

  globalShortcut.register('Control+Alt+M', toggle);
  globalShortcut.register('Control+Shift+T', openDevInput);
  globalShortcut.register('Control+Alt+Q', () => app.quit());
  globalShortcut.register('Control+Alt+S', () => { if (win) win.webContents.send('stop'); });   // couper Marc

  // Petit salut au lancement, pour confirmer que Marc est vivant
  win.webContents.once('did-finish-load', () => setTimeout(wake, 300));
});

function shutdown() {
  globalShortcut.unregisterAll();
  if (sidecar && !sidecar.killed) sidecar.kill();
}
app.on('will-quit', shutdown);
// L'appli vit dans le tray : fermer la fenêtre ne quitte pas.
app.on('window-all-closed', (e) => e.preventDefault());
