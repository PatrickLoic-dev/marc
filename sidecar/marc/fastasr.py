"""Reconnaissance rapide des ordres courts (Vosk, grammaire limitée au vocabulaire des commandes).

Vosk répond en ~100 ms sur CPU, contre 1 à 3 s pour Whisper. Comme il est restreint à un petit vocabulaire,
tout ce qu'il ne connaît pas devient « [unk] » : on ne s'en sert que si l'ordre est entièrement reconnu,
sinon l'audio part à Whisper (phrases libres).
"""
import json
import re
import time

import numpy as np

from . import config

VOCAB = """marc marck mark marque
monte monter augmente baisse baisser diminue volume volumes son sons le la les un une à au pour cent pourcent
zéro un deux trois quatre cinq six sept huit neuf dix onze douze treize quatorze quinze seize vingt vingts
trente quarante cinquante soixante quatre-vingt quatre-vingts
maximum max fond plein coupe muet remets remettre mets met rétablis normal
pause suivant suivante précédent précédente chanson piste musique morceau titre relance recommence rejoue reprends
quelle quel heure est il jour date temps fait météo température
ouvre lance démarre ferme quitte chrome spotify excel word powerpoint firefox edge calculatrice paint
bloc notes explorateur discord vlc steam visual studio code vscode
oui ouais non ok stop annule annuler d'accord vas-y confirme
fenêtre fenêtres ouvertes applications minimise maximise réduis agrandis restaure écran passe bascule entrée
bilan brief point rappels minuteur minuteurs routines souvenirs mes quels
capture d'écran espace disque libre batterie processeur mon ma cette ce de du des sur dans
""".split()

_model = None
_rec = None
_grammar = "[]"
error: str | None = None


def load() -> None:
    global _model, _rec, _grammar, error
    try:
        from vosk import KaldiRecognizer, Model, SetLogLevel
        SetLogLevel(-1)
        path = config.ROOT / "models" / "vosk" / "vosk-model-small-fr-0.22"
        if not path.exists():
            error = "modèle Vosk absent"
            return
        t0 = time.monotonic()
        _model = Model(str(path))
        from . import memory
        known = sorted(set(VOCAB) | set(memory.extra_vocab()))   # + mots de tes routines et corrections apprises
        _grammar = json.dumps(known + ["[unk]"], ensure_ascii=False)
        _rec = KaldiRecognizer(_model, 16000, _grammar)
        print(f"[fastasr] Vosk prêt en {time.monotonic() - t0:.1f}s ({len(known)} mots)",
              flush=True)
    except Exception as e:      # Vosk absent : on reste sur Whisper seul
        error = str(e)
        print(f"[fastasr] indisponible : {e}", flush=True)


def ready() -> bool:
    return _rec is not None


class Stream:
    """Reconnaissance en continu : on lui donne les trames du micro au fil de l'eau et on lit le texte partiel."""

    def __init__(self) -> None:
        from vosk import KaldiRecognizer
        self.rec = KaldiRecognizer(_model, 16000, _grammar)
        self.done: list[str] = []      # segments que Vosk a lui-même clôturés (pause interne)

    def reset(self) -> None:
        self.rec.Reset()
        self.done = []

    def feed(self, frame: np.ndarray) -> None:
        pcm = (np.clip(frame, -1, 1) * 32767).astype(np.int16).tobytes()
        if self.rec.AcceptWaveform(pcm):
            t = json.loads(self.rec.Result()).get("text", "").strip()
            if t:
                self.done.append(t)

    def partial(self) -> str:
        p = json.loads(self.rec.PartialResult()).get("partial", "").strip()
        return " ".join([*self.done, p]).strip()

    def final(self) -> str:
        t = json.loads(self.rec.FinalResult()).get("text", "").strip()
        return " ".join([*self.done, t]).strip()


def new_stream() -> "Stream | None":
    return Stream() if _model is not None else None


def recognize(audio: np.ndarray) -> str:
    """audio : float32 mono 16 kHz. Retourne le texte (avec « [unk] » pour les mots hors vocabulaire)."""
    if _rec is None:
        return ""
    pcm = (np.clip(audio, -1, 1) * 32767).astype(np.int16).tobytes()
    _rec.Reset()
    _rec.AcceptWaveform(pcm)
    return json.loads(_rec.FinalResult()).get("text", "").strip()


# ── nombres français -> chiffres (« soixante pour cent » → 60) ──────────────
_UNITS = {"zero": 0, "un": 1, "une": 1, "deux": 2, "trois": 3, "quatre": 4, "cinq": 5, "six": 6, "sept": 7,
          "huit": 8, "neuf": 9, "dix": 10, "onze": 11, "douze": 12, "treize": 13, "quatorze": 14, "quinze": 15,
          "seize": 16}
_TENS = {"vingt": 20, "vingts": 20, "trente": 30, "quarante": 40, "cinquante": 50, "soixante": 60}


def numbers_to_digits(t: str) -> str:
    """Remplace les nombres en lettres par des chiffres, sur du texte déjà sans accents."""
    t = t.replace("quatre-vingts", "quatre vingt").replace("quatre-vingt", "quatre vingt")
    words, out, i = t.split(), [], 0
    while i < len(words):
        w = words[i]
        if w == "cent":
            out.append("100"); i += 1
        elif w == "quatre" and i + 1 < len(words) and words[i + 1] in ("vingt", "vingts"):
            n, i = 80, i + 2
            if i < len(words) and words[i] in _UNITS and 1 <= _UNITS[words[i]] <= 19:
                n += _UNITS[words[i]]; i += 1
            out.append(str(n))
        elif w in _TENS:
            n, i = _TENS[w], i + 1
            if i < len(words) and words[i] in ("et",):
                i += 1
            if i < len(words) and words[i] in _UNITS and 1 <= _UNITS[words[i]] <= (19 if n in (60,) else 9):
                n += _UNITS[words[i]]; i += 1
            out.append(str(n))
        elif w in _UNITS:
            out.append(str(_UNITS[w])); i += 1
        else:
            out.append(w); i += 1
    return " ".join(out)


def clean(text: str) -> str:
    return re.sub(r"\s+", " ", text.replace("[unk]", " ")).strip()


# ── « Marc, stop » : détecteur minuscule, actif seulement pendant que Marc parle ─────────────────
STOP_WORDS = {"stop", "arrête", "arrete", "silence", "chut", "tais", "assez", "suffit"}


_STOP_RX = re.compile(r"(?:marc )?(?:stop|arrête|arrete|silence|chut|tais toi|ça suffit|ca suffit|assez|suffit)(?: s'il te plaît)?")


class StopDetector:
    """Reconnaissance à grammaire minuscule (stop, arrête, tais-toi, silence…) : quasi gratuite en CPU."""

    def __init__(self) -> None:
        from vosk import KaldiRecognizer
        words = sorted(STOP_WORDS | {"marc", "toi", "s'il", "te", "plaît", "ça", "ca"})
        self.rec = KaldiRecognizer(_model, 16000, json.dumps(words + ["[unk]"], ensure_ascii=False))

    def reset(self) -> None:
        self.rec.Reset()

    def feed(self, frame: np.ndarray) -> bool:
        """True dès qu'un mot d'arrêt est entendu (texte partiel : réaction en ~300 ms)."""
        pcm = (np.clip(frame, -1, 1) * 32767).astype(np.int16).tobytes()
        if self.rec.AcceptWaveform(pcm):
            text = json.loads(self.rec.Result()).get("text", "")
        else:
            text = json.loads(self.rec.PartialResult()).get("partial", "")
        hit = bool(_STOP_RX.fullmatch(text.strip()))       # la phrase entière doit être un ordre d'arrêt : pas de faux départs
        if hit:
            self.rec.Reset()
        return hit


def new_stop_detector() -> "StopDetector | None":
    return StopDetector() if _model is not None else None
