const log = document.getElementById('log');
const status = document.getElementById('status');
const closeBtn = document.getElementById('close');

window.marcSetup.onLine((line) => {
  log.textContent += line + '\n';
  log.scrollTop = log.scrollHeight;
  if (/^\[\d\/5\]/.test(line)) status.textContent = line;
});
window.marcSetup.onDone((ok, message) => {
  status.textContent = message;
  closeBtn.disabled = false;
  closeBtn.textContent = ok ? 'Lancer Marc' : 'Fermer';
});
closeBtn.addEventListener('click', () => window.marcSetup.finish());
