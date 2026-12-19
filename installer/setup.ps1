# Installation des composants de Marc au premier lancement (lancé par l'application, avec ton accord).
# Idempotent : relançable sans risque, saute ce qui est déjà en place, reprend les téléchargements interrompus.
#
# Codes de sortie : 0 ok · 2 Python 3.10 à 3.13 introuvable · 3 échec de pip · 4 échec d'un téléchargement
param(
  [Parameter(Mandatory = $true)][string]$MarcHome,      # ex. %LOCALAPPDATA%\Marc
  [Parameter(Mandatory = $true)][string]$Requirements,  # chemin de sidecar\requirements.txt
  [switch]$SkipOllama
)
# 'Continue' : sous Windows PowerShell 5.1, un avertissement écrit sur stderr par python/pip ne doit pas arrêter le script ;
# les codes de sortie sont vérifiés explicitement.
$ErrorActionPreference = 'Continue'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$ProgressPreference = 'SilentlyContinue'

function Say([string]$m) { Write-Output $m }

$venv    = Join-Path $MarcHome 'venv'
$python  = Join-Path $venv 'Scripts\python.exe'
$models  = Join-Path $MarcHome 'models'
New-Item -ItemType Directory -Force -Path $MarcHome, $models | Out-Null  # échoue franchement si le dossier est inaccessible

# ── 1. Python ────────────────────────────────────────────────────────────────
function Find-Python {
  foreach ($v in '3.13', '3.12', '3.11', '3.10') {
    try {
      $p = & py "-$v" -c "import sys;print(sys.executable)" 2>$null
      if ($LASTEXITCODE -eq 0 -and $p) { return $p.Trim() }
    } catch {}
  }
  $cmd = Get-Command python -ErrorAction SilentlyContinue
  if ($cmd) {
    try {
      $ver = & $cmd.Source -c "import sys;print('%d.%d' % sys.version_info[:2])" 2>$null
      if ($ver -match '^3\.1[0-3]$') { return $cmd.Source }
    } catch {}
  }
  return $null
}

if (-not (Test-Path $python)) {
  Say '[1/5] Recherche de Python…'
  $sys = Find-Python
  if (-not $sys) { Say 'Python 3.10 à 3.13 est introuvable.'; exit 2 }
  Say "Python trouvé : $sys"
  Say '[1/5] Création de l''environnement Python…'
  & $sys -m venv $venv
  if ($LASTEXITCODE -ne 0) { Say 'Création de l''environnement impossible.'; exit 3 }
} else {
  Say '[1/5] Environnement Python déjà présent.'
}

# ── 2. Bibliothèques ─────────────────────────────────────────────────────────
& $python -c "import fastapi, uvicorn, vosk, piper, faster_whisper, sounddevice, uiautomation, winocr" 2>$null
if ($LASTEXITCODE -eq 0) {
  Say '[2/5] Bibliothèques déjà installées.'
} else {
  Say '[2/5] Installation des bibliothèques Python (plusieurs minutes, ~600 Mo)…'
  & $python -m pip install --disable-pip-version-check --retries 10 -r $Requirements 2>&1 | ForEach-Object { Say "  $_" }
  if ($LASTEXITCODE -ne 0) { Say 'L''installation des bibliothèques a échoué.'; exit 3 }
}

# ── 3. Modèles vocaux ────────────────────────────────────────────────────────
# curl.exe (fourni avec Windows) reprend un téléchargement interrompu (-C -) : utile sur une connexion lente.
function Get-File([string]$url, [string]$dest) {
  $part = "$dest.part"
  & curl.exe -L --fail --silent --show-error --retry 8 --retry-delay 5 -C - -o $part $url
  if ($LASTEXITCODE -ne 0) { Say "Téléchargement impossible : $url"; exit 4 }
  Move-Item -ErrorAction Stop -Force $part $dest
}

$voskDir = Join-Path $models 'vosk\vosk-model-small-fr-0.22'
if (-not (Test-Path $voskDir)) {
  Say '[3/5] Téléchargement du modèle de reconnaissance vocale Vosk (42 Mo)…'
  New-Item -ItemType Directory -Force -Path (Join-Path $models 'vosk') | Out-Null
  $zip = Join-Path $models 'vosk.zip'
  Get-File 'https://alphacephei.com/vosk/models/vosk-model-small-fr-0.22.zip' $zip
  Expand-Archive -ErrorAction Stop -Force -Path $zip -DestinationPath (Join-Path $models 'vosk')
  Remove-Item $zip
} else { Say '[3/5] Modèle Vosk déjà présent.' }

$piperDir = Join-Path $models 'piper'
$voice = 'fr_FR-tom-medium'
if (-not (Test-Path (Join-Path $piperDir "$voice.onnx"))) {
  Say '[4/5] Téléchargement de la voix Piper (64 Mo)…'
  New-Item -ItemType Directory -Force -Path $piperDir | Out-Null
  $base = 'https://huggingface.co/rhasspy/piper-voices/resolve/main/fr/fr_FR/tom/medium'
  Get-File "$base/$voice.onnx.json" (Join-Path $piperDir "$voice.onnx.json")
  Get-File "$base/$voice.onnx" (Join-Path $piperDir "$voice.onnx")
} else { Say '[4/5] Voix Piper déjà présente.' }

# ── 4. Ollama (modèle de langage local) ──────────────────────────────────────
if ($SkipOllama) {
  Say '[5/5] Modèle de langage ignoré.'
} else {
  $ollama = Get-Command ollama -ErrorAction SilentlyContinue
  if (-not $ollama) {
    $local = Join-Path $env:LOCALAPPDATA 'Programs\Ollama\ollama.exe'
    if (Test-Path $local) { $ollama = Get-Item $local }
  }
  if (-not $ollama) {
    Say '[5/5] Ollama n''est pas installé : Marc ne pourra répondre qu''aux commandes simples. Installe-le depuis https://ollama.com/download puis lance : ollama pull qwen2.5:3b'
  } else {
    $exe = if ($ollama.Source) { $ollama.Source } else { $ollama.FullName }
    $have = & $exe list 2>$null | Select-String -SimpleMatch 'qwen2.5:3b'
    if ($have) { Say '[5/5] Modèle de langage déjà présent.' }
    else {
      Say '[5/5] Téléchargement du modèle de langage qwen2.5:3b (~2 Go, long)…'
      & $exe pull qwen2.5:3b 2>&1 | ForEach-Object { if ($_ -match '\d+%') { } else { Say "  $_" } }
      if ($LASTEXITCODE -ne 0) { Say 'Le modèle de langage n''a pas pu être téléchargé (Ollama est-il démarré ?). Relance plus tard : ollama pull qwen2.5:3b' }
    }
  }
}
Say 'Installation terminée.'
exit 0
