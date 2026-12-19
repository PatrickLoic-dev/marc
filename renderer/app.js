import { Orb } from './orb.js';

const PORT = window.marc?.port || '8765';
const IDLE_MS = 6000;        // inactivité avant disparition
const BUBBLE_MIN_MS = 3500;  // durée minimale d'affichage d'une réponse, après la fin de la parole

const orb = new Orb(document.getElementById('orb'));
const bubble = document.getElementById('bubble');
const bubbleText = document.getElementById('bubble-text');
const dev = document.getElementById('dev');

let ws;
let awake = false;
let serverState = 'idle';
let idleTimer = null;
let bubbleTimer = null;

// ── Cycle de vie : apparition ↔ disparition ─────────────────────────────────
async function wake() {
  clearTimeout(idleTimer);
  if (!awake) {
    awake = true;
    window.marc?.show();       // la fenêtre a pu être masquée : on la ré-affiche d'abord
    orb.setState('listening');
    await orb.show();
  }
  armIdle();
}

function armIdle(ms = IDLE_MS) {
  clearTimeout(idleTimer);
  idleTimer = setTimeout(sleep, ms);
}

async function sleep() {
  const busy = serverState !== 'idle' || bubble.classList.contains('show')
    || playing || dev.classList.contains('on');
  if (busy) return armIdle(2000);
  awake = false;
  await orb.hide();
  if (!awake) window.marc?.hidden();
}

// ── Bulle ───────────────────────────────────────────────────────────────────
function showBubble(text, isError = false) {
  clearTimeout(bubbleTimer);
  bubbleText.textContent = text;
  bubble.classList.toggle('err', isError);
  bubble.classList.add('show');
}

function scheduleBubbleHide(text) {
  clearTimeout(bubbleTimer);
  const ms = Math.max(BUBBLE_MIN_MS, text.length * 30);
  bubbleTimer = setTimeout(() => {
    bubble.classList.remove('show');
    armIdle(3000);
  }, ms);
}

// ── Voix : lecture audio + réaction de l'orbe ───────────────────────────────
const actx = new AudioContext();
const analyser = actx.createAnalyser();
analyser.fftSize = 512;
analyser.connect(actx.destination);
const samples = new Uint8Array(analyser.fftSize);

// Chaque « say » du serveur = une phrase (texte + audio). Le texte n'apparaît dans la bulle
// qu'au moment où le son de cette phrase démarre : voix et texte restent synchrones.
let decodeChain = Promise.resolve();
let outstanding = 0;         // phrases en cours de décodage
const queue = [];            // { text, buffer | null } prêtes à être jouées, dans l'ordre
let playing = false;
let levelRunning = false;
let turnDone = false;        // le serveur a fini d'envoyer la réponse
let freshTurn = true;        // la prochaine phrase ouvre une nouvelle bulle
let epoch = 0;               // change à chaque « stop » : les phrases en cours de décodage sont jetées
let currentSrc = null;       // source audio en cours de lecture

function enqueueSay(m) {
  outstanding++;
  const myEpoch = epoch;
  decodeChain = decodeChain.then(async () => {
    let buffer = null;
    try {
      if (m.data) {
        const bytes = Uint8Array.from(atob(m.data), (c) => c.charCodeAt(0));
        buffer = await actx.decodeAudioData(bytes.buffer);
      }
    } catch (e) {
      console.warn('audio illisible', e);   // on affichera quand même le texte
    }
    outstanding--;
    if (myEpoch !== epoch) return;                // interrompu entre-temps
    queue.push({ text: m.text, buffer });
    actx.resume();
    playNext();
    checkSpeechEnd();
  });
}

function appendBubble(text) {
  wake();
  clearTimeout(bubbleTimer);
  if (freshTurn) { bubbleText.textContent = ''; freshTurn = false; }
  // Un <span> par mot, révélé en cascade (opacité + translation seulement : fait par le compositeur, coût GPU quasi nul)
  const words = text.split(/\s+/).filter(Boolean);
  const step = Math.min(70, 1400 / Math.max(words.length, 1));
  words.forEach((w, i) => {
    const s = document.createElement('span');
    s.className = 'w';
    s.textContent = w;
    s.style.animationDelay = `${i * step}ms`;
    bubbleText.append(s, ' ');
  });
  bubble.classList.remove('err');
  bubble.classList.add('show');
}

function playNext() {
  if (playing || !queue.length) return;
  const item = queue.shift();
  playing = true;
  appendBubble(item.text);                      // le texte apparaît pile quand le son démarre
  const done = () => {
    playing = false;
    if (queue.length) playNext();
    else { orb.setLevel(0); checkSpeechEnd(); }
  };
  if (!item.buffer) {                           // pas d'audio : temps de lecture estimé
    setTimeout(done, Math.max(500, item.text.length * 45));
    return;
  }
  const src = actx.createBufferSource();
  src.buffer = item.buffer;
  src.connect(analyser);
  src.onended = () => { if (currentSrc === src) currentSrc = null; done(); };
  currentSrc = src;
  src.start();
  levelLoop();
}

function levelLoop() {
  if (levelRunning) return;
  levelRunning = true;
  const tick = () => {
    if (!playing) { levelRunning = false; return; }
    analyser.getByteTimeDomainData(samples);
    let sum = 0;
    for (const v of samples) { const x = (v - 128) / 128; sum += x * x; }
    orb.setLevel(Math.sqrt(sum / samples.length) * 4);
    requestAnimationFrame(tick);
  };
  tick();
}

function checkSpeechEnd() {
  if (!turnDone || outstanding > 0 || playing || queue.length) return;
  turnDone = false;
  if (ws?.readyState === WebSocket.OPEN) ws.send(JSON.stringify({ type: 'speech_end' }));
  scheduleBubbleHide(bubbleText.textContent);
}

// « Marc, stop » : on coupe le son, on vide la file et on efface la bulle
function stopSpeaking() {
  epoch++;
  queue.length = 0;
  if (currentSrc) { currentSrc.onended = null; try { currentSrc.stop(); } catch {} currentSrc = null; }
  playing = false;
  turnDone = false;
  freshTurn = true;
  clearTimeout(bubbleTimer);
  bubble.classList.remove('show');
  orb.setLevel(0);
  armIdle(1500);
}

// ── Serveur ─────────────────────────────────────────────────────────────────
function connect() {
  ws = new WebSocket(`ws://127.0.0.1:${PORT}/ws`);
  ws.onclose = () => setTimeout(connect, 1500);
  ws.onmessage = (e) => {
    const m = JSON.parse(e.data);
    switch (m.type) {
      case 'state':
        serverState = m.value;
        orb.setState(m.value);
        if (m.value !== 'idle') wake(); else armIdle();
        break;
      case 'wake':               // « Marc » entendu par le micro
        wake();
        break;
      case 'provider':           // nouveau tour de réponse
        turnDone = false;
        freshTurn = true;
        break;
      case 'say':                // une phrase à dire : texte + audio
        enqueueSay(m);
        break;
      case 'stop':
        stopSpeaking();
        break;
      case 'message_done':
        turnDone = true;
        checkSpeechEnd();
        break;
      case 'error':
        wake();
        showBubble(m.message, true);
        scheduleBubbleHide(m.message);
        freshTurn = true;        // la phrase suivante (excuse parlée) remplace le message d'erreur
        break;
      case 'heard':
        console.log('entendu :', m.text);
        break;
    }
  };
}

function send(obj) {
  if (ws?.readyState === WebSocket.OPEN) ws.send(JSON.stringify(obj));
}

// ── Événements d'Electron ───────────────────────────────────────────────────
window.marc?.onWake(() => { wake(); send({ type: 'wake' }); });   // raccourci / tray : écoute la commande
window.marc?.onStop(() => { stopSpeaking(); send({ type: 'cancel' }); });   // Ctrl+Alt+S
window.marc?.onDismiss(() => {
  clearTimeout(bubbleTimer);
  bubble.classList.remove('show');
  serverState = 'idle';
  armIdle(0);
});

// ── Entrée texte de secours (Ctrl+Shift+T) — tests uniquement ───────────────
window.marc?.onDevInput(() => { dev.classList.add('on'); dev.value = ''; dev.focus(); });
function closeDev() { dev.classList.remove('on'); window.marc?.passive(); armIdle(); }
dev.addEventListener('keydown', (e) => {
  if (e.key === 'Escape') closeDev();
  if (e.key === 'Enter' && dev.value.trim()) { send({ type: 'user_message', text: dev.value.trim() }); closeDev(); }
});
dev.addEventListener('blur', () => { if (dev.classList.contains('on')) closeDev(); });

connect();
