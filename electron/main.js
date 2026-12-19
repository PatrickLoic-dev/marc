const { app, BrowserWindow, dialog, globalShortcut, ipcMain, screen, shell, Tray, Menu, nativeImage } = require('electron');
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

// ── Emplacements : développement (dossier du projet) ou installé (%LOCALAPPDATA%\Marc) ─────────
// Installé : le code est en lecture seule dans le dossier d'installation ; données, modèles, .env et
// environnement Python vivent dans le dossier utilisateur, donc une mise à jour ne les touche pas.
const PACKAGED = app.isPackaged;
const HOME = process.env.MARC_HOME
  || (PACKAGED ? path.join(process.env.LOCALAPPDATA || app.getPath('userData'), 'Marc') : null);
const SIDECAR_DIR = PACKAGED ? path.join(process.resourcesPath, 'sidecar') : path.join(ROOT, 'sidecar');
const SETUP_SCRIPT = PACKAGED ? path.join(process.resourcesPath, 'installer', 'setup.ps1')
                              : path.join(ROOT, 'installer', 'setup.ps1');

// ── Sidecar Python ──────────────────────────────────────────────────────────
function pythonExe() {
  const candidates = [];
  if (HOME) candidates.push(path.join(HOME, 'venv', 'Scripts', 'python.exe'));
  if (!PACKAGED) candidates.push(path.join(ROOT, 'sidecar', '.venv', 'Scripts', 'python.exe'));
  return candidates.find((p) => fs.existsSync(p)) || 'python';
}

function needsSetup() {
  if (!HOME) return false;   // développement classique : on utilise sidecar/.venv et models/ du projet
  return !fs.existsSync(path.join(HOME, 'venv', 'Scripts', 'python.exe'))
    || !fs.existsSync(path.join(HOME, 'models', 'vosk', 'vosk-model-small-fr-0.22'))
    || !fs.existsSync(path.join(HOME, 'models', 'piper', 'fr_FR-tom-medium.onnx'));
}

// Premier lancement : installe Python (venv), les bibliothèques et les modèles — avec l'accord de l'utilisateur.
async function firstRunSetup() {
  const { response } = await dialog.showMessageBox({
    type: 'question', title: 'Marc — première installation', noLink: true, cancelId: 2, defaultId: 0,
    buttons: ['Installer', 'Installer sans le modèle de langage', 'Annuler'],
    message: 'Marc doit télécharger ses composants (une seule fois).',
    detail: 'Bibliothèques Python (~600 Mo), reconnaissance vocale Vosk (42 Mo), voix Piper (64 Mo), puis, si Ollama '
      + 'est installé, le modèle de langage qwen2.5:3b (~2 Go).\n\nPrérequis : Python 3.10 à 3.13 installé sur ce PC. '
      + 'Les téléchargements interrompus reprennent au lancement suivant.\n\nDossier : ' + HOME,
  });
  if (response === 2) return false;

  const w = new BrowserWindow({
    width: 660, height: 470, resizable: false, minimizable: true, autoHideMenuBar: true, title: 'Installation de Marc',
    icon: path.join(ROOT, 'assets', 'icon.png'),
    webPreferences: { preload: path.join(__dirname, 'setup-preload.js'), contextIsolation: true, nodeIntegration: false },
  });
  w.setMenu(null);
  w.loadFile(path.join(ROOT, 'renderer', 'setup.html'));
  await new Promise((r) => w.webContents.once('did-finish-load', r));

  const args = ['-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', SETUP_SCRIPT, '-MarcHome', HOME,
    '-Requirements', path.join(SIDECAR_DIR, 'requirements.txt')];
  if (response === 1) args.push('-SkipOllama');
  const child = spawn('powershell.exe', args, { windowsHide: true });
  const send = (line) => { if (!w.isDestroyed()) w.webContents.send('setup:line', line); };
  const pipe = (stream) => {
    let buf = '';
    stream.on('data', (d) => {
      buf += d.toString('utf8');
      const lines = buf.split(/\r?\n/);
      buf = lines.pop();
      lines.filter(Boolean).forEach(send);
    });
  };
  pipe(child.stdout);
  pipe(child.stderr);

  return await new Promise((resolve) => {
    let finished = false;
    let ok = false;
    const finish = () => { if (!finished) { finished = true; resolve(ok); if (!w.isDestroyed()) w.destroy(); } };
    ipcMain.once('setup:finish', finish);
    w.on('closed', () => { if (!finished) { child.kill(); finished = true; resolve(false); } });
    child.on('error', (e) => { send('Impossible de lancer PowerShell : ' + e.message); w.webContents.send('setup:done', false, 'Échec'); });
    child.on('exit', (code) => {
      ok = code === 0;
      const messages = {
        0: 'Installation terminée. Marc est prêt.',
        2: 'Python 3.10 à 3.13 est introuvable. Installe-le (python.org), puis relance Marc.',
        3: 'L\'installation des bibliothèques Python a échoué. Vérifie ta connexion et relance Marc.',
        4: 'Un téléchargement a échoué. Vérifie ta connexion et relance Marc : il reprendra où il s\'est arrêté.',
      };
      if (code === 2) shell.openExternal('https://www.python.org/downloads/');
      if (!w.isDestroyed()) w.webContents.send('setup:done', ok, messages[code] || `Échec (code ${code}).`);
    });
  });
}

function startSidecar() {
  sidecar = spawn(pythonExe(), ['run.py'], {
    cwd: SIDECAR_DIR,
    env: { ...process.env, MARC_PORT: PORT, PYTHONUNBUFFERED: '1', ...(HOME ? { MARC_HOME: HOME } : {}) },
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
  if (needsSetup() && !(await firstRunSetup())) { app.quit(); return; }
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
