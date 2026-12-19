"""Écoute : micro -> segmentation (VAD à énergie) -> faster-whisper (local, CPU).

Rien ne quitte la machine ici : tout est transcrit en local. Seul le texte
qui suit le mot « Marc » est ensuite envoyé au moteur LLM.
"""
import asyncio
import math
import os
import queue
import re
import threading
import time
import unicodedata
from collections import deque
from typing import Awaitable, Callable

import numpy as np

from . import config

SR = 16000
FRAME = 480  # 30 ms

# Variantes que Whisper produit souvent pour « Marc »
_WAKE = r"(?:marc|marck|marcq|mark|marque|mars)"
_HALLUCINATIONS = ("sous-titres", "sous titres", "merci d'avoir regardé", "amara.org", "abonnez-vous")


def _norm(s: str) -> str:
    s = unicodedata.normalize("NFD", s.lower())
    return "".join(c for c in s if unicodedata.category(c) != "Mn")


def split_wake(text: str) -> tuple[bool, str]:
    """Détecte « Marc » en début (2 premiers mots) ou en toute fin de phrase.

    Retourne (réveillé, reste_de_la_phrase)."""
    words = text.strip().split()
    if not words:
        return False, ""
    clean = [re.sub(r"[^\w]", "", _norm(w)) for w in words]
    for i in range(min(2, len(words))):
        if re.fullmatch(_WAKE, clean[i]) and (i == 0 or clean[0] in ("hey", "ok", "dis", "salut", "oh", "ah", "eh")):
            return True, " ".join(words[i + 1:]).lstrip(" ,.!?;:-")
    if len(words) > 1 and re.fullmatch(r"(?:marc|marck|marcq|mark)", clean[-1]):
        return True, " ".join(words[:-1]).rstrip(" ,.!?;:-")
    return False, text.strip()


_OUI = {"oui", "ouais", "ok", "okay", "daccord", "d'accord", "vasy", "go", "confirme", "confirmer", "exactement",
        "yes", "affirmatif", "bien", "parfait", "volontiers", "allez", "carrement", "evidemment"}
_NON = {"non", "nan", "annule", "annuler", "stop", "arrete", "laisse", "surtout", "jamais", "negatif"}


def parse_yes_no(text: str) -> bool | None:
    """Réponse à une demande de confirmation : True (oui), False (non) ou None (pas clair)."""
    mots = [re.sub(r"[^\w']", "", _norm(w)) for w in text.split()]
    mots = [m for m in mots if m]
    if not mots:
        return None
    if any(m in _NON for m in mots):      # « non » l'emporte : « oui mais non » = refus
        return False
    if any(m in _OUI or m.replace("'", "") in _OUI for m in mots) or "vas-y" in _norm(text):
        return True
    return None


def mic_signature() -> tuple:
    """Noms des périphériques d'entrée actifs, lus directement dans Windows (winmm) : change quand on branche ou
    débranche un casque, un micro USB, un appareil Bluetooth…"""
    try:
        import ctypes
        from ctypes import wintypes

        class WAVEINCAPSW(ctypes.Structure):
            _fields_ = [("wMid", wintypes.WORD), ("wPid", wintypes.WORD), ("vDriverVersion", wintypes.UINT),
                        ("szPname", ctypes.c_wchar * 32), ("dwFormats", wintypes.DWORD),
                        ("wChannels", wintypes.WORD), ("wReserved1", wintypes.WORD)]

        winmm = ctypes.windll.winmm
        names = []
        for i in range(winmm.waveInGetNumDevs()):
            caps = WAVEINCAPSW()
            winmm.waveInGetDevCapsW(i, ctypes.byref(caps), ctypes.sizeof(caps))
            names.append(caps.szPname)
        return tuple(names)
    except Exception:
        return ()


class Listener:
    def __init__(self, loop: asyncio.AbstractEventLoop, on_text: Callable[[str], Awaitable[None]]):
        self.loop = loop
        self.on_text = on_text
        self.enabled = True
        self.ready = False
        self.error: str | None = None
        self._paused_until = 0.0           # monotonic ; inf = en pause tant qu'on n'a pas repris
        self._frames: queue.Queue = queue.Queue(maxsize=400)
        self._utts: queue.Queue = queue.Queue(maxsize=3)
        self._stop = threading.Event()
        self.level = 0.0
        self.gate = None             # callable -> True si Marc attend une commande sans « Marc »
        self.on_early_wake = None    # coroutine : « Marc » entendu, l'orbe peut apparaître
        self.on_stop = None          # coroutine : « stop » entendu pendant que Marc parle
        self.last_voice = 0.0        # dernière fois que Patrick parlait (les tâches de fond s'effacent)
        self._whisper = None
        self._wloading = False
        self._wlock = threading.Lock()
        self._whisper_used = time.monotonic()

    # ── contrôle ──────────────────────────────────────────────────────────────
    def start(self) -> None:
        threading.Thread(target=self._capture, name="marc-mic", daemon=True).start()
        threading.Thread(target=self._transcribe, name="marc-stt", daemon=True).start()

    def stop(self) -> None:
        self._stop.set()

    def pause(self) -> None:
        self._paused_until = math.inf

    def resume(self, after: float = 0.6) -> None:
        self._paused_until = time.monotonic() + after

    @property
    def paused(self) -> bool:
        return not self.enabled or time.monotonic() < self._paused_until

    # ── capture + segmentation ───────────────────────────────────────────────
    def _capture(self) -> None:
        import sounddevice as sd

        def cb(indata, frames, t, status):
            try:
                self._frames.put_nowait(indata[:, 0].copy())
            except queue.Full:
                pass

        def open_mic():
            """Ouvre le micro par défaut de Windows (ou celui imposé par MARC_MIC_DEVICE). None si aucun."""
            try:
                device = int(config.MIC_DEVICE) if config.MIC_DEVICE and config.MIC_DEVICE.isdigit() else config.MIC_DEVICE
                try:
                    stream = sd.InputStream(samplerate=SR, channels=1, dtype="float32",
                                            blocksize=FRAME, device=device, callback=cb)
                except Exception:
                    if device is None:
                        raise
                    stream = sd.InputStream(samplerate=SR, channels=1, dtype="float32",    # appareil imposé absent
                                            blocksize=FRAME, device=None, callback=cb)
                stream.start()
                name = sd.query_devices(stream.device)["name"]
                self.error = None
                print(f"[voice] micro ouvert : {name}", flush=True)
                return stream
            except Exception as e:
                self.error = f"Micro indisponible : {e}"
                print("[voice]", self.error, flush=True)
                return None

        def reopen_mic(old):
            """Un appareil a été branché/débranché : on ferme, on rafraîchit la liste PortAudio, on rouvre."""
            if old is not None:
                try:
                    old.stop(); old.close()
                except Exception:
                    pass
            time.sleep(1.0)                      # laisse Windows finir de basculer son micro par défaut
            try:
                sd._terminate(); sd._initialize()   # PortAudio ne relit la liste des appareils qu'ainsi
            except Exception as e:
                print(f"[voice] rafraîchissement des appareils impossible : {e}", flush=True)
            while not self._frames.empty():
                try: self._frames.get_nowait()
                except queue.Empty: break
            return open_mic()

        stream = open_mic()
        mics = mic_signature()
        next_watch = time.monotonic() + 2.0

        noise = 0.004
        dbg_max, dbg_n = 0.0, 0
        preroll: deque = deque(maxlen=10)   # 300 ms avant le début de la parole
        buf: list = []
        speaking = False
        voiced = 0
        silence = 0
        vs = None                          # flux Vosk (créé quand le modèle est prêt)
        stopdet, stop_tried, stop_armed, stop_cool = None, False, False, 0.0
        st = {"fired": False}              # état de l'énoncé en cours pour la voie rapide

        def new_utt(frames):
            nonlocal vs
            if vs is None:
                from . import fastasr
                vs = fastasr.new_stream()
            st.clear()
            st.update(last="", stable=0, woke=False, fired=False)
            if vs:
                vs.reset()
                for f in frames:
                    vs.feed(f)

        while not self._stop.is_set():
            if time.monotonic() >= next_watch and not speaking:
                next_watch = time.monotonic() + 2.0
                sig = mic_signature()
                dead = stream is None or not stream.active
                if sig != mics or dead:
                    if sig != mics:
                        print(f"[voice] appareils audio modifiés -> changement de micro", flush=True)
                    mics = sig
                    stream = reopen_mic(stream)
                    preroll.clear()
                    continue
            try:
                frame = self._frames.get(timeout=0.5)
            except queue.Empty:
                continue
            rms = float(np.sqrt(np.mean(frame * frame)))
            self.level = rms
            if config.DEBUG:
                dbg_max, dbg_n = max(dbg_max, rms), dbg_n + 1
                if dbg_n >= 100:   # ~3 s
                    print(f"[voice] niveau micro max={dbg_max:.4f} seuil={max(config.VAD_THRESHOLD, noise * 3.5):.4f} "
                          f"pause={self.paused}", flush=True)
                    dbg_max, dbg_n = 0.0, 0
            if self.paused:
                speaking, buf, voiced, silence = False, [], 0, 0
                preroll.clear()
                if config.BARGE_IN and self.enabled and self._paused_until == math.inf:     # Marc parle ou réfléchit
                    if stopdet is None and not stop_tried:
                        from . import fastasr
                        stopdet, stop_tried = fastasr.new_stop_detector(), True
                    if stopdet is not None:
                        if not stop_armed:
                            stopdet.reset()
                            stop_armed = True
                        if stopdet.feed(frame) and time.monotonic() > stop_cool and self.on_stop:
                            stop_cool = time.monotonic() + 1.5
                            print("[voice] « stop » entendu pendant que Marc parle", flush=True)
                            asyncio.run_coroutine_threadsafe(self.on_stop(), self.loop)
                else:
                    stop_armed = False
                continue
            stop_armed = False
            if not speaking:
                noise = max(0.002, 0.97 * noise + 0.03 * rms)
            is_voice = rms > max(config.VAD_THRESHOLD, noise * 3.5)
            if not speaking:
                preroll.append(frame)
                voiced = voiced + 1 if is_voice else 0
                if voiced >= 3:
                    speaking, buf, silence = True, list(preroll), 0
                    self.last_voice = time.monotonic()
                    new_utt(buf)
            else:
                buf.append(frame)
                silence = 0 if is_voice else silence + 1
                self.last_voice = time.monotonic()
                if vs and not st["fired"]:
                    vs.feed(frame)
                    self._live(vs, st)                       # mot de réveil immédiat + exécution anticipée
                if silence >= 13 or len(buf) >= 500:      # 390 ms de silence ou 15 s max
                    if st["fired"]:
                        pass                                 # ordre déjà exécuté en avance : rien à transcrire
                    elif len(buf) * FRAME / SR >= 0.6:
                        audio = np.concatenate(buf)
                        vtext = vs.final() if vs else ""
                        if self._utts.full():
                            try: self._utts.get_nowait()
                            except queue.Empty: pass
                        self._utts.put((audio, vtext, st["woke"]))
                    speaking, buf, voiced, silence = False, [], 0, 0
                    preroll.clear()
        if stream is not None:
            stream.stop(); stream.close()

    def _live(self, vs, st: dict) -> None:
        """Appelé à chaque trame de parole : lit le texte partiel de Vosk.

        1. « Marc » en tête de phrase -> réveil immédiat (l'orbe apparaît avant la fin de la phrase).
        2. Ordre complet et stable (texte inchangé ~200 ms) -> exécution sans attendre le silence ni Whisper."""
        from . import intents
        text = re.sub(r"\s+", " ", vs.partial().replace("[unk]", " ")).strip()
        if not text:
            return
        st["stable"] = st["stable"] + 1 if text == st["last"] else 0
        st["last"] = text
        words = text.split()
        starts = bool(re.fullmatch(_WAKE, re.sub(r"[^\w]", "", _norm(words[0]))))
        if starts and not st["woke"] and st["stable"] >= 2:
            st["woke"] = True
            self.ensure_whisper()                     # Whisper se charge pendant que Patrick finit sa phrase
            if self.on_early_wake:
                asyncio.run_coroutine_threadsafe(self.on_early_wake(), self.loop)
        if st["fired"] or len(words) > 8:
            return
        gate_open = bool(self.gate and self.gate())
        if not (starts or gate_open):
            return
        woke, rest = split_wake(text)
        calls = intents.match(rest if woke else text)
        if not calls:
            return
        # un « baisse le volume » pourrait être suivi de « à trente » : on attend un peu plus longtemps
        need = 9 if any(c.name == "media_volume" and "niveau" not in c.arguments for c in calls) else 6
        if st["stable"] >= need:
            st["fired"] = True
            print(f"[voice] ordre anticipé : {text!r}", flush=True)
            asyncio.run_coroutine_threadsafe(self.on_text(text), self.loop)

    # ── transcription ────────────────────────────────────────────────────────
    def _load_whisper(self) -> None:
        try:
            from faster_whisper import WhisperModel
            t0 = time.monotonic()
            print(f"[voice] chargement du modèle STT « {config.STT_MODEL} »…", flush=True)
            self._whisper = WhisperModel(config.STT_MODEL, device="cpu", compute_type="int8",
                                         cpu_threads=min(8, os.cpu_count() or 4))
            self._whisper_used = time.monotonic()
            print(f"[voice] STT prêt en {time.monotonic() - t0:.1f}s", flush=True)
        except Exception as e:
            self.error = f"STT indisponible : {e}"
            print("[voice]", self.error, flush=True)
        finally:
            self._wloading = False

    def ensure_whisper(self) -> None:
        """Lance le chargement de Whisper s'il n'est pas déjà en mémoire (appelé dès qu'on entend « Marc »)."""
        self._whisper_used = time.monotonic()
        with self._wlock:
            if self._whisper is None and not self._wloading:
                self._wloading = True
                threading.Thread(target=self._load_whisper, name="marc-whisper-load", daemon=True).start()

    def _maybe_unload_whisper(self) -> None:
        idle = config.WHISPER_IDLE_S
        if idle > 0 and self._whisper is not None and time.monotonic() - self._whisper_used > idle:
            self._whisper = None
            import gc
            gc.collect()
            print(f"[voice] Whisper déchargé de la mémoire (inutilisé depuis {idle / 60:.0f} min)", flush=True)

    def _transcribe(self) -> None:
        from . import fastasr
        fastasr.load()                                  # Vosk : prêt en <1 s, ordres courts en ~100 ms
        self.ready = fastasr.ready()
        if config.WHISPER_IDLE_S <= 0:                  # ancien comportement : Whisper toujours chargé
            self.ensure_whisper()
        while not self._stop.is_set():
            try:
                audio, vtext, woke_hint = self._utts.get(timeout=0.5)
            except queue.Empty:
                self._maybe_unload_whisper()
                continue
            if self.paused:       # Marc parle ou réfléchit : on ignore
                continue
            t0 = time.monotonic()
            text = fast_command(vtext, len(audio) / SR)   # voie rapide : ordre connu, entièrement reconnu
            if text:
                print(f"[voice] ordre rapide : {text!r}  (Vosk, {len(audio) / SR:.1f}s d'audio)", flush=True)
                asyncio.run_coroutine_threadsafe(self.on_text(text), self.loop)
                continue
            # Whisper (lent) seulement si « Marc » a été entendu par Vosk, ou si une conversation est ouverte
            if config.WAKE_GATE and not woke_hint and not (self.gate and self.gate()):
                print(f"[voice] ignoré (Vosk n'a pas entendu « Marc ») : {vtext!r}", flush=True)
                continue
            self.ensure_whisper()
            while self._whisper is None and self._wloading and time.monotonic() - t0 < 30:
                time.sleep(0.1)                         # chargement en cours (2 à 4 s la première fois)
            if self._whisper is None:
                continue
            text = transcribe_audio(self._whisper, audio)
            self._whisper_used = time.monotonic()
            if text:
                print(f"[voice] entendu : {text!r}  (STT {time.monotonic() - t0:.1f}s pour {len(audio) / SR:.1f}s d'audio)",
                      flush=True)
                asyncio.run_coroutine_threadsafe(self.on_text(text), self.loop)


def fast_command(vosk_text: str, seconds: float) -> str | None:
    """Voie rapide : texte Vosk d'un énoncé. Retourne le texte seulement si Marc sait exécuter cet ordre ; sinon None."""
    from . import fastasr, intents
    if seconds > 5:
        return None
    text = fastasr.clean(vosk_text)
    words = text.split()
    if not words or len(words) > 8:
        return None
    if len(words) <= 2 and parse_yes_no(text) is not None:     # réponse à « Tu confirmes ? »
        return text
    woke, rest = split_wake(text)
    if intents.match(rest if woke else text):                  # ordre complet reconnu, avec ou sans « Marc »
        return text
    return None


def transcribe_audio(model, audio: np.ndarray) -> str:
    segments, _ = model.transcribe(
        audio, language="fr", beam_size=1, temperature=0.0,
        condition_on_previous_text=False, vad_filter=False, without_timestamps=True,
        initial_prompt="Marc, monte le volume. Baisse le volume à 30 %. Quelle heure est-il ? Mets en pause. "
                       "Quel temps fait-il à Douala ? Ouvre Chrome. Piste suivante.",
    )
    parts = [s.text.strip() for s in segments if s.no_speech_prob < 0.6 and s.avg_logprob > -1.2]
    text = " ".join(p for p in parts if p).strip()
    low = text.lower()
    if any(h in low for h in _HALLUCINATIONS) or len(text) < 2:
        return ""
    return text
