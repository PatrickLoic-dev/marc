"""Synthèse vocale : edge-tts (voix neuronale, en ligne) avec repli Windows SAPI (hors ligne).

Le sidecar ne joue pas le son : il renvoie les octets audio au renderer, qui les lit
avec Web Audio (ce qui permet aussi de faire réagir l'orbe à l'amplitude).
"""
import asyncio
import io
import os
import re
import tempfile
import threading
import time
import wave

from collections import OrderedDict

from . import config

_edge_down_until = 0.0  # après un échec réseau, on reste sur SAPI un moment


def clean_for_speech(text: str) -> str:
    text = re.sub(r"```.*?```", " ", text, flags=re.S)
    text = re.sub(r"[*_`#>~]+", "", text)
    text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)
    text = re.sub(r"[\U0001F000-\U0001FAFF\u2600-\u27BF]", "", text)  # emojis
    return re.sub(r"\s+", " ", text).strip()


async def _edge(text: str) -> bytes:
    import edge_tts
    comm = edge_tts.Communicate(text, config.TTS_VOICE, rate="+8%")
    data = bytearray()
    async for chunk in comm.stream():
        if chunk["type"] == "audio":
            data += chunk["data"]
    if not data:
        raise RuntimeError("edge-tts : audio vide")
    return bytes(data)


_PS = r"""
Add-Type -AssemblyName System.Speech
$s = New-Object System.Speech.Synthesis.SpeechSynthesizer
try { $s.SelectVoiceByHints([System.Speech.Synthesis.VoiceGender]::NotSet, [System.Speech.Synthesis.VoiceAge]::NotSet, 0, [System.Globalization.CultureInfo]'fr-FR') } catch {}
$s.Rate = 1
$s.SetOutputToWaveFile($env:MARC_TTS_OUT)
$s.Speak($env:MARC_TTS_TEXT)
$s.Dispose()
"""


async def _sapi(text: str) -> bytes:
    fd, path = tempfile.mkstemp(suffix=".wav", prefix="marc_tts_")
    os.close(fd)
    env = {**os.environ, "MARC_TTS_TEXT": text, "MARC_TTS_OUT": path}  # texte via env : pas d'injection
    try:
        proc = await asyncio.create_subprocess_exec(
            "powershell", "-NoProfile", "-NonInteractive", "-Command", _PS,
            env=env, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
        )
        await asyncio.wait_for(proc.wait(), 30)
        with open(path, "rb") as f:
            data = f.read()
        if not data:
            raise RuntimeError("SAPI : audio vide")
        return data
    finally:
        try: os.remove(path)
        except OSError: pass


_piper = None
_piper_name = ""
_piper_lock = threading.Lock()
_piper_failed = False

# Phrases courtes déjà synthétisées : réponse instantanée (0 s au lieu de ~0,5 s de calcul)
_cache: "OrderedDict[tuple, tuple[bytes, str]]" = OrderedDict()
CACHE_MAX = 300
COMMON = ["C'est fait.", "D'accord.", "D'accord, j'annule.", "Oui ?", "Je t'écoute.", "Je m'en occupe.",
          "Je relance la chanson.", "J'ai monté le volume.", "J'ai baissé le volume.", "Son coupé ou rétabli.",
          "Je ne trouve pas cet outil.", "Je n'ai pas compris.", "Tu confirmes ?", "Je suis prêt.",
          *[f"Volume à {n} pour cent." for n in (0, 10, 20, 30, 40, 50, 60, 70, 80, 90, 100)]]


def voices() -> dict[str, str]:
    """{nom court: nom de fichier} des voix Piper installées, ex. {'tom': 'fr_FR-tom-medium'}."""
    out = {}
    for f in sorted(config.PIPER_DIR.glob("*.onnx")):
        parts = f.stem.split("-")
        out[parts[1] if len(parts) > 2 else f.stem] = f.stem
    return out


def current_voice() -> str:
    from . import memory
    chosen = memory.state("piper_voice")
    return chosen if chosen in voices().values() else config.PIPER_VOICE


def set_voice(short: str) -> str | None:
    """Change la voix (mémorisée). Retourne le nom court retenu, ou None si introuvable."""
    from . import memory
    v = voices()
    key = next((k for k in v if k == short.lower().strip()), None)
    if key is None:
        return None
    memory.set_state("piper_voice", v[key])
    return key


def _piper_synth_sync(text: str) -> bytes:
    global _piper, _piper_name
    with _piper_lock:
        name = current_voice()
        if _piper is None or _piper_name != name:
            from piper import PiperVoice
            _piper = PiperVoice.load(str(config.PIPER_DIR / f"{name}.onnx"))
            _piper_name = name
        buf = io.BytesIO()
        with wave.open(buf, "wb") as w:
            _piper.synthesize_wav(text, w)
        return buf.getvalue()


def warmup() -> None:
    """Charge le modèle Piper et fait une première synthèse (la 1re coûte ~3 s)."""
    global _piper_failed
    if config.TTS_ENGINE != "piper" or not config.TTS_ENABLED:
        return
    try:
        t0 = time.monotonic()
        _piper_synth_sync("Je suis prêt, Patrick. Dis mon nom quand tu veux.")
        print(f"[tts] Piper prêt ({current_voice()}) en {time.monotonic() - t0:.1f}s", flush=True)
        t1, n = time.monotonic(), 0
        for phrase in COMMON:                       # phrases fréquentes : synthétisées une fois pour toutes
            key = (current_voice(), phrase)
            if key not in _cache:
                _cache_put(key, _piper_synth_sync(phrase), "audio/wav")
                n += 1
        print(f"[tts] {n} réponses courtes pré-synthétisées en {time.monotonic() - t1:.1f}s", flush=True)
    except Exception as e:
        _piper_failed = True
        print(f"[tts] Piper indisponible ({e}) -> repli SAPI", flush=True)


def _cache_put(key: tuple, data: bytes, mime: str) -> None:
    _cache[key] = (data, mime)
    _cache.move_to_end(key)
    while len(_cache) > CACHE_MAX:
        _cache.popitem(last=False)


async def synth(text: str) -> tuple[bytes, str]:
    """Retourne (octets, mime)."""
    global _edge_down_until, _piper_failed
    text = clean_for_speech(text)
    if not text:
        raise ValueError("texte vide")
    if config.TTS_ENGINE == "piper" and not _piper_failed:
        key = (current_voice(), text)
        if len(text) <= 90 and key in _cache:
            _cache.move_to_end(key)
            return _cache[key]                                  # déjà prononcée : instantané
        try:
            data = await asyncio.to_thread(_piper_synth_sync, text)
            if len(text) <= 90:
                _cache_put(key, data, "audio/wav")
            return data, "audio/wav"
        except Exception as e:
            _piper_failed = True
            print(f"[tts] Piper KO ({e}) -> repli SAPI", flush=True)
    elif config.TTS_ENGINE == "edge" and time.monotonic() >= _edge_down_until:
        try:
            return await asyncio.wait_for(_edge(text), 8), "audio/mpeg"
        except Exception as e:
            print(f"[tts] edge-tts KO ({e}) -> repli SAPI", flush=True)
            _edge_down_until = time.monotonic() + 60
    return await _sapi(text), "audio/wav"


class SentenceChunker:
    """Découpe le flux de tokens en phrases prêtes à être prononcées (faible latence)."""

    _END = re.compile(r"(?<=[\.\!\?…])\s+|\n+")

    _CLAUSE = re.compile(r"[,;:]\s")

    def __init__(self) -> None:
        self.buf = ""
        self.first = True   # la 1re chunk part vite (à la virgule) pour réduire l'attente avant la voix

    def feed(self, token: str) -> list[str]:
        self.buf += token
        out: list[str] = []
        while True:
            if self.first and not self._END.search(self.buf):
                m = self._CLAUSE.search(self.buf, 16)        # 1re proposition : virgule après >= 16 caractères
                if m:
                    out.append(self.buf[: m.start() + 1].strip())
                    self.buf = self.buf[m.end():]
                    self.first = False
                    continue
                if len(self.buf) >= 55 and (cut := self.buf.rfind(" ", 20)) > 0:   # sinon, coupe sur un espace
                    out.append(self.buf[:cut].strip())
                    self.buf = self.buf[cut + 1:]
                    self.first = False
                    continue
            m = self._END.search(self.buf)
            if m and m.start() >= 12:           # évite les « M. », « 1. » trop courts
                out.append(self.buf[: m.start() + 1].strip())
                self.buf = self.buf[m.end():]
                self.first = False
                continue
            if len(self.buf) > 140:              # phrase très longue : coupe à la dernière virgule
                cut = self.buf.rfind(",", 40)
                if cut > 0:
                    out.append(self.buf[: cut + 1].strip())
                    self.buf = self.buf[cut + 1:]
                    continue
            break
        return [s for s in out if s]

    def flush(self) -> list[str]:
        rest, self.buf = self.buf.strip(), ""
        return [rest] if rest else []
