import os
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[2]
HOME = Path(os.environ.get("MARC_HOME") or ROOT)        # installé : dossier utilisateur (données, modèles, .env)
DATA_DIR = HOME / "data"
MODELS_DIR = HOME / "models"
load_dotenv(HOME / ".env")


def _bool(name: str, default: bool) -> bool:
    return os.getenv(name, str(default)).strip().lower() in ("1", "true", "on", "yes", "oui")


MODE = os.getenv("MARC_MODE", "auto").lower()  # auto | cloud | local
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "").strip()
OPENAI_MODEL = os.getenv("MARC_OPENAI_MODEL", "gpt-4o-mini")
ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY", "").strip()
CLOUD_MODEL = os.getenv("MARC_CLOUD_MODEL", "claude-sonnet-5-5")
LOCAL_MODEL = os.getenv("MARC_LOCAL_MODEL", "qwen2.5:3b")
OLLAMA_URL = os.getenv("OLLAMA_URL", "http://127.0.0.1:11434")
PORT = int(os.getenv("MARC_PORT", "8765"))

DEBUG = _bool("MARC_DEBUG", False)
CITY = os.getenv("MARC_CITY", "Douala")           # météo du brief du matin
PROACTIVE = _bool("MARC_PROACTIVE", True)         # rappels, brief du matin, alertes batterie

# ── Voix ────────────────────────────────────────────────────────────────────
VOICE_ENABLED = _bool("MARC_VOICE", True)              # micro + wake word
TTS_ENABLED = _bool("MARC_TTS", True)                  # Marc parle
STT_MODEL = os.getenv("MARC_STT_MODEL", "base")        # tiny | base | small (local, CPU)
TTS_ENGINE = os.getenv("MARC_TTS_ENGINE", "piper").lower()   # piper (local, rapide) | edge (en ligne)
PIPER_VOICE = os.getenv("MARC_PIPER_VOICE", "fr_FR-tom-medium")
PIPER_DIR = MODELS_DIR / "piper"
TTS_VOICE = os.getenv("MARC_TTS_VOICE", "fr-FR-HenriNeural")  # voix edge-tts
MIC_DEVICE = os.getenv("MARC_MIC_DEVICE") or None      # index ou nom ; défaut = micro Windows
WAKE_GATE = os.getenv("MARC_WAKE_GATE", "1") != "0"   # Whisper seulement après « Marc » entendu par Vosk
WHISPER_IDLE_S = float(os.getenv("MARC_WHISPER_IDLE", "600"))   # Whisper se décharge après ce délai sans usage (0 = toujours chargé)
BARGE_IN = _bool("MARC_BARGE_IN", True)                        # « Marc, stop » pendant qu'il parle
VAD_THRESHOLD = float(os.getenv("MARC_VAD_THRESHOLD", "0.010"))  # niveau RMS min pour la parole
AWAIT_SECONDS = 8.0     # après « Marc », temps pour dire la commande
ENGAGED_SECONDS = 12.0  # après une réponse, on peut enchaîner sans redire « Marc »

SYSTEM_PROMPT = (
    "Tu es Marc, l'assistant personnel de Patrick, façon Jarvis. "
    "Tu tutoies toujours Patrick (« tu », jamais « vous »). "
    "Réponds en une ou deux phrases courtes maximum, sauf si Patrick demande explicitement plus de détails. "
    "Tu réponds en français, de façon brève et naturelle : tes réponses sont lues à voix haute, "
    "donc pas de markdown, pas de listes à puces, des phrases courtes. "
    "Tu es proactif : tu proposes la prochaine étape utile au lieu d'attendre. "
    "Tu peux agir sur le PC de Patrick avec des outils : quand il demande une action, appelle l'outil adapté "
    "au lieu d'expliquer comment faire. Ne lis jamais de chemins complets ni de longues listes. "
    "Ne prétends jamais avoir fait une action (volume, fichier, application) sans avoir appelé l'outil."
)
