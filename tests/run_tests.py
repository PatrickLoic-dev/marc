"""Tests de Marc. Lancer :  sidecar\\.venv\\Scripts\\python.exe tests\\run_tests.py

Aucun test ne touche à tes vraies données (dossier data/ remplacé par un dossier temporaire), à tes fichiers ou à tes
applications. Ollama n'est pas nécessaire. Les tests audio (voix de synthèse Windows) sont ignorés s'ils ne
peuvent pas tourner.
"""
import asyncio
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import threading
import time
import wave
from http.server import BaseHTTPRequestHandler, HTTPServer

os.environ.setdefault("PYTHONIOENCODING", "utf-8")
ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "sidecar"))

from marc import bgllm, config, custom, intents, memory, review, tts, tools as T  # noqa: E402

memory.DATA = pathlib.Path(tempfile.mkdtemp(prefix="marc_tests_"))       # données jetables
T.load_all()

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(cond), detail))
    print(f"  {'OK ' if cond else 'ÉCHEC'}  {name}" + (f"  — {detail}" if detail and not cond else ""), flush=True)


def names(text: str):
    m = intents.match(text)
    return [c.name for c in m] if m else []


# ── 1. Règles vocales ────────────────────────────────────────────────────────
def test_intents():
    print("Règles vocales")
    check("volume", "media_volume" in names("monte le volume"))
    check("heure", "date_heure" in names("quelle heure est-il"))
    check("ouvrir une application", "lancer_application" in names("ouvre chrome"))
    check("pause", "media_commande" in names("mets en pause"))
    check("« passe sur chrome » n'est pas une pause",
          not any(c.name == "media_commande" for c in (intents.match("passe sur chrome") or [])))
    check("question ouverte -> modèle", names("raconte-moi une blague") == [])
    check("changer de voix", names("change de voix") == ["changer_voix"])
    check("fabriquer un outil", names("crée un outil qui convertit des euros") == ["creer_outil"])
    check("propositions", names("lis les propositions") == ["lire_propositions"])
    check("historique", names("de quoi on a parlé") == ["historique"])


# ── 2. Mémoire ───────────────────────────────────────────────────────────────
def test_memory():
    print("Mémoire")
    memory.add_fact("Patrick préfère le café noir")
    check("souvenir enregistré", any("café" in f for f in memory.facts()))
    check("secret refusé", memory.add_fact("mon mot de passe wifi est abc") == "refus")
    memory.add_reminder(time.time() + 3600, "appeler Paul")
    check("rappel futur non échu", memory.pop_due() == [])
    memory.add_summary("On a parlé de voyage.", 1.0, 2.0)
    check("résumé dans le prompt", "voyage" in memory.prompt_block("bonjour"))
    memory.push_notice("test")
    check("notice lue puis vidée", memory.pop_notices() == ["test"] and memory.pop_notices() == [])


# ── 3. Fabrication d'outils : sécurité ───────────────────────────────────────
def test_forge():
    print("Outils personnalisés")
    bad = {
        "os": "import os\ndef run():\n    return os.getcwd()",
        "open": "def run():\n    return open('x').read()",
        "eval": "def run(x):\n    return eval(x)",
        "dunder": "def run():\n    return ().__class__.__bases__",
        "getattr": "def run():\n    return getattr(str, 'join')",
        "classe": "class A:\n    pass\ndef run():\n    return 1",
        "sans run": "x = 1",
    }
    for k, code in bad.items():
        check(f"code refusé : {k}", custom.validate_python(code) is not None)
    good = "def run(montant):\n    return f'{float(montant) * 655.957:.0f} francs CFA'"
    check("code sain accepté", custom.validate_python(good) is None)
    check("bac à sable : calcul", custom.run_python(good, {"montant": "100"}) == "65596 francs CFA")
    check("bac à sable : boucle infinie coupée",
          custom.run_python("def run():\n    while True:\n        pass", {}).startswith("Erreur"))
    check("bac à sable : print absent", custom.run_python("def run():\n    print(1)\n    return 1", {}).startswith("Erreur"))
    check("nombres dits à la voix", custom._coerce({"m": "1 000,5"}, {"m": {"type": "number"}}) == {"m": 1000.5})
    spec = {"nom": "perso_evil", "description": "x", "type": "python", "parametres": {},
            "code": "import os\ndef run():\n    return 1", "actif": True}
    custom.save_spec(spec)
    check("outil piégé ignoré au chargement", custom.load_active() == 0 and "perso_evil" not in T.REGISTRY)
    check("outil composite inconnu refusé", custom.validate_spec(
        {"nom": "perso_x", "description": "x", "type": "composite", "parametres": {},
         "etapes": [{"outil": "nexiste_pas", "arguments": {}}]}) is not None)


# ── 4. Revue nocturne ────────────────────────────────────────────────────────
def test_review():
    print("Revue nocturne")
    for _ in range(2):
        memory.log({"kind": "turn", "text": "Lance le navigateur", "via": "llm", "offered": ["lancer_application"],
                    "tools": [], "ok": True, "ms": 2000})
    memory.log({"kind": "turn", "text": "monte le volume", "via": "intent", "tools": ["media_volume"], "ok": True, "ms": 500})
    f = review.failures(0)
    check("phrase non exécutée repérée", f["missed"].get("lance le navigateur") == 2)
    check("revue due la nuit", review.due(__import__("datetime").datetime(2026, 12, 20, 2, 30)))


# ── 5. File des tâches de fond ───────────────────────────────────────────────
class _Slow(BaseHTTPRequestHandler):
    calls = 0

    def do_POST(self):
        _Slow.calls += 1
        self.rfile.read(int(self.headers.get("Content-Length", 0)))
        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson")
        self.end_headers()
        try:
            for i in range(6):
                self.wfile.write((json.dumps({"message": {"content": f"m{i} "}, "done": False}) + "\n").encode())
                self.wfile.flush()
                time.sleep(0.15)
            self.wfile.write((json.dumps({"message": {"content": ""}, "done": True}) + "\n").encode())
        except Exception:
            pass

    def log_message(self, *a):
        pass


def test_bgllm():
    print("File de tâches de fond")
    srv = HTTPServer(("127.0.0.1", 0), _Slow)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    config.OLLAMA_URL = f"http://127.0.0.1:{srv.server_port}"
    busy_until = [0.0]
    bgllm.is_busy = lambda: time.monotonic() < busy_until[0]
    t0 = time.monotonic()
    check("tâche de fond : réponse complète", bgllm.chat([{"role": "user", "content": "x"}]) == "m0 m1 m2 m3 m4 m5")
    # Marc devient occupé pendant la génération : la tâche s'arrête puis recommence quand c'est calme
    _Slow.calls = 0
    threading.Timer(0.3, lambda: busy_until.__setitem__(0, time.monotonic() + 1.5)).start()
    res = bgllm.chat([{"role": "user", "content": "x"}])
    check("interrompue puis relancée", _Slow.calls >= 2 and res == "m0 m1 m2 m3 m4 m5", f"appels={_Slow.calls}")
    busy_until[0] = time.monotonic() + 30                                    # Marc très occupé
    t = time.monotonic()
    out = bgllm.chat([{"role": "user", "content": "x"}], urgent=True)
    check("appel urgent : passe sans attendre", out.startswith("m0") and time.monotonic() - t < 3)
    try:
        bgllm.chat([{"role": "user", "content": "x"}], max_wait=1.5)
        check("attente bornée", False, "aurait dû lever Preempted")
    except bgllm.Preempted:
        check("attente bornée", True)
    srv.shutdown()
    bgllm.is_busy = lambda: False


# ── 6. Voix : cache et choix ─────────────────────────────────────────────────
def test_tts():
    print("Voix")
    v = tts.voices()
    check("voix installées", len(v) >= 1, str(v))
    tts._cache.clear()
    for i in range(tts.CACHE_MAX + 10):
        tts._cache_put(("v", str(i)), b"x", "audio/wav")
    check("cache borné", len(tts._cache) == tts.CACHE_MAX)
    if config.TTS_ENGINE == "piper":
        tts._cache.clear()
        t = time.monotonic()
        a1 = asyncio.run(tts.synth("C'est fait."))
        t1 = time.monotonic() - t
        t = time.monotonic()
        a2 = asyncio.run(tts.synth("C'est fait."))
        t2 = time.monotonic() - t
        check("2e lecture instantanée (cache)", a1 == a2 and t2 < 0.05 <= t1 + 0.05, f"{t1:.2f}s puis {t2:.3f}s")
    if len(v) >= 2:
        before = tts.current_voice()
        other = next(k for k, f in v.items() if f != before)
        check("changement de voix", tts.set_voice(other) == other and tts.current_voice() == v[other])
        memory.set_state("piper_voice", before)


# ── 7. « Marc, stop » (voix de synthèse Windows) ─────────────────────────────
_PS = r"""
Add-Type -AssemblyName System.Speech
$s = New-Object System.Speech.Synthesis.SpeechSynthesizer
try { $s.SelectVoiceByHints([System.Speech.Synthesis.VoiceGender]::NotSet, [System.Speech.Synthesis.VoiceAge]::NotSet, 0, [System.Globalization.CultureInfo]'fr-FR') } catch {}
$f = New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo(16000, [System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen, [System.Speech.AudioFormat.AudioChannel]::Mono)
$s.SetOutputToWaveFile($env:T_OUT, $f)
$s.Speak($env:T_TEXT)
$s.Dispose()
"""


def _say(text: str):
    import numpy as np
    out = pathlib.Path(tempfile.mkdtemp(prefix="marc_say_")) / "x.wav"
    subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", _PS], timeout=60,
                   env={**os.environ, "T_OUT": str(out), "T_TEXT": text}, capture_output=True)
    with wave.open(str(out)) as w:
        raw = w.readframes(w.getnframes())
    return np.frombuffer(raw, dtype=np.int16).astype("float32") / 32768


def test_stop_word():
    print("Mot d'arrêt « stop »")
    from marc import fastasr
    fastasr.load()
    if not fastasr.ready():
        print("  (Vosk absent : test ignoré)")
        return

    def heard(text: str) -> bool:
        try:
            audio = _say(text)
        except Exception as e:
            print(f"  (synthèse vocale indisponible : {e})")
            return None
        det = fastasr.new_stop_detector()
        pad = __import__("numpy").zeros(8000, dtype="float32")
        audio = __import__("numpy").concatenate([pad, audio, pad])
        return any(det.feed(audio[i:i + 480]) for i in range(0, len(audio) - 480, 480))

    for phrase in ("stop", "Marc, arrête", "tais-toi"):
        r = heard(phrase)
        if r is not None:
            check(f"« {phrase} » interrompt", r)
    for phrase in ("monte le volume", "quelle heure est-il", "ouvre le navigateur"):
        r = heard(phrase)
        if r is not None:
            check(f"« {phrase} » n'interrompt pas", not r)


if __name__ == "__main__":
    for fn in (test_intents, test_memory, test_forge, test_review, test_bgllm, test_tts, test_stop_word):
        try:
            fn()
        except Exception as e:
            import traceback
            traceback.print_exc()
            check(f"{fn.__name__} a planté", False, repr(e))
    bad = [r for r in RESULTS if not r[1]]
    print(f"\n{len(RESULTS) - len(bad)}/{len(RESULTS)} tests réussis")
    sys.exit(1 if bad else 0)
