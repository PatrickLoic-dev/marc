"""Sidecar Marc : agent vocal + WebSocket local vers le renderer Electron."""
import asyncio
import base64
import re
import threading
import time
from contextlib import asynccontextmanager

import uvicorn
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from pydantic import BaseModel

from . import bgllm, config, intents, llm, memory, review, sessions, tools as registry, tts, voice

clients: set[WebSocket] = set()
history: list[dict] = []
listener: voice.Listener | None = None
turn_task: asyncio.Task | None = None
speech_end = asyncio.Event()
confirm_future: asyncio.Future | None = None   # réponse oui/non attendue (action risquée)

awaiting_until = 0.0   # après « Marc » : la prochaine phrase est une commande
engaged_until = 0.0    # après une réponse : on peut enchaîner sans « Marc »
_await_timer: asyncio.TimerHandle | None = None
t_submit = 0.0
last_turn_end = 0.0          # fin du dernier tour (pour repérer un « non, pas ça »)
announce_lock = asyncio.Lock()

CONFIRM_SECONDS = 15
MAX_HISTORY = 16


async def emit(msg: dict) -> None:
    for ws in list(clients):
        try:
            await ws.send_json(msg)
        except Exception:
            clients.discard(ws)


def perf(label: str) -> None:
    print(f"[perf] {label} : +{time.monotonic() - t_submit:.1f}s", flush=True)


# ── Écoute / wake word ──────────────────────────────────────────────────────
async def enter_awaiting() -> None:
    """Marc est réveillé : il attend une commande pendant AWAIT_SECONDS."""
    global awaiting_until, _await_timer
    awaiting_until = time.monotonic() + config.AWAIT_SECONDS
    await emit({"type": "wake"})
    await emit({"type": "state", "value": "listening"})
    if _await_timer:
        _await_timer.cancel()
    loop = asyncio.get_running_loop()
    _await_timer = loop.call_later(config.AWAIT_SECONDS, lambda: asyncio.ensure_future(_await_expired()))


async def _await_expired() -> None:
    busy = turn_task is not None and not turn_task.done()
    if time.monotonic() >= awaiting_until and not busy:
        await emit({"type": "state", "value": "idle"})


def _answer_confirmation(text: str) -> bool:
    """Si une confirmation est attendue et que `text` est un oui/non clair, la résout."""
    if confirm_future is None or confirm_future.done():
        return False
    ans = voice.parse_yes_no(text)
    if ans is None:
        return False
    print(f"[confirm] réponse : {'oui' if ans else 'non'} ({text!r})", flush=True)
    confirm_future.set_result(ans)
    return True


def conversation_open() -> bool:
    """Marc attend une réponse ou une commande sans qu'il faille redire « Marc » (appelé depuis le thread micro)."""
    now = time.monotonic()
    return now < awaiting_until or now < engaged_until or (confirm_future is not None and not confirm_future.done())


async def early_wake() -> None:
    """Vosk a entendu « Marc » en début de phrase : l'orbe apparaît tout de suite, sans attendre la fin de la phrase."""
    if turn_task is not None and not turn_task.done():
        return
    print("[wake] « Marc » entendu (Vosk) -> réveil immédiat", flush=True)
    await enter_awaiting()


async def on_heard(text: str) -> None:
    if _answer_confirmation(text):            # réponse à « Tu confirmes ? » : pas besoin de dire « Marc »
        return
    now = time.monotonic()
    woke, rest = voice.split_wake(text)
    if woke:
        if len(re.sub(r"[^\w]", "", rest)) >= 2:   # « Marc, bonjour » : un seul mot suffit
            print(f"[wake] « Marc » + commande : {rest!r}", flush=True)
            await submit(rest)
        else:
            print("[wake] « Marc » seul -> j'attends la commande", flush=True)
            await enter_awaiting()
    elif now < awaiting_until or now < engaged_until:
        print(f"[wake] commande (conversation en cours) : {text!r}", flush=True)
        await submit(text)
    else:
        print(f"[wake] ignoré (pas de « Marc ») : {text!r}", flush=True)
        memory.log({"kind": "ignored", "text": text})


# ── Parole : une phrase = texte + audio, envoyés ensemble ───────────────────
async def tts_worker(q: asyncio.Queue) -> None:
    """Pour chaque phrase : synthèse puis événement `say` = texte + audio ensemble.

    Le renderer affiche le texte au moment où il joue le son, pour que bulle et voix restent synchrones.
    Sans audio (TTS coupé ou en échec), `data` est nul et le texte s'affiche quand même, dans l'ordre."""
    seq = 0
    while (sentence := await q.get()) is not None:
        data, mime = None, None
        if config.TTS_ENABLED and re.search(r"\w", sentence):   # rien à prononcer pour « ? » seul
            try:
                t0 = time.monotonic()
                audio, mime = await tts.synth(sentence)
                data = base64.b64encode(audio).decode()
                print(f"[perf] TTS {time.monotonic() - t0:.1f}s pour {sentence[:40]!r}", flush=True)
            except Exception as e:
                print(f"[tts] échec : {e}", flush=True)
        if seq == 0:
            perf("1re phrase envoyée")
            await emit({"type": "state", "value": "speaking"})
        await emit({"type": "say", "seq": seq, "text": sentence, "mime": mime, "data": data})
        seq += 1


class Speaker:
    """Reçoit du texte (token par token ou phrases entières) et le fait dire, phrase par phrase."""

    def __init__(self) -> None:
        self.q: asyncio.Queue | None = None
        self.worker: asyncio.Task | None = None
        self.chunker = tts.SentenceChunker()

    def _ensure(self) -> None:
        if self.worker is None:
            self.q = asyncio.Queue()
            self.worker = asyncio.create_task(tts_worker(self.q))

    async def feed(self, token: str) -> None:
        for s in self.chunker.feed(token):
            self._ensure()
            await self.q.put(s)

    async def say(self, text: str) -> None:
        self._ensure()
        await self.q.put(text)

    async def finish(self) -> None:
        """Termine la parole en cours (tout est dit) ; le Speaker reste réutilisable."""
        for s in self.chunker.flush():
            self._ensure()
            await self.q.put(s)
        if self.worker:
            await self.q.put(None)
            await self.worker
        self.q, self.worker, self.chunker = None, None, tts.SentenceChunker()

    def cancel(self) -> None:
        if self.worker:
            self.worker.cancel()


async def stop_all() -> None:
    """« Marc, stop » / Ctrl+Alt+S : coupe la parole, annule le tour en cours et le renderer vide sa file audio."""
    global engaged_until, awaiting_until, last_turn_end
    print("[stop] interruption demandée", flush=True)
    if confirm_future is not None and not confirm_future.done():
        confirm_future.set_result(False)                      # une confirmation en attente = refus
    if turn_task is not None and not turn_task.done():
        turn_task.cancel()
    speech_end.set()
    engaged_until = awaiting_until = 0.0
    last_turn_end = time.monotonic()
    await emit({"type": "stop"})
    await emit({"type": "state", "value": "idle"})
    if listener:
        listener.resume(0.5)


async def say_and_wait(text: str) -> None:
    """Dit une phrase puis attend que le renderer ait fini de la lire (pour enchaîner une écoute)."""
    speech_end.clear()
    await emit({"type": "provider", "name": "outil"})      # nouvelle bulle côté renderer
    sp = Speaker()
    await sp.say(text)
    await sp.finish()
    await emit({"type": "message_done"})
    if clients:
        try:
            await asyncio.wait_for(speech_end.wait(), 30)
        except asyncio.TimeoutError:
            pass


async def ask_confirmation(question: str) -> bool:
    """Pose la question à voix haute et écoute oui/non (refus par défaut après CONFIRM_SECONDS)."""
    global confirm_future
    await say_and_wait(question)
    confirm_future = asyncio.get_running_loop().create_future()
    if listener:
        listener.resume(0.3)
    await emit({"type": "state", "value": "listening"})
    try:
        return await asyncio.wait_for(confirm_future, CONFIRM_SECONDS)
    except asyncio.TimeoutError:
        print("[confirm] pas de réponse -> refus", flush=True)
        return False
    finally:
        confirm_future = None
        if listener:
            listener.pause()
        await emit({"type": "provider", "name": "outil"})   # la suite s'affiche dans une nouvelle bulle
        await emit({"type": "state", "value": "thinking"})


# ── Tour de conversation ────────────────────────────────────────────────────
def trim_history() -> None:
    if len(history) > MAX_HISTORY + 4:
        del history[:-MAX_HISTORY]
        while history and history[0]["role"] != "user":
            history.pop(0)


async def submit(text: str) -> None:
    global turn_task, awaiting_until, t_submit
    if _answer_confirmation(text):            # texte tapé (tests) : « oui » / « non » à une confirmation
        return
    t_submit = time.monotonic()
    if time.monotonic() - last_turn_end < 25 and re.match(r"\s*(non\b|pas ça|pas ca|c'est pas|ce n'est pas|annule)", text, re.I):
        memory.mark_last_corrected()                 # Marc apprend de ses erreurs : bilan() les listera
    awaiting_until = 0.0
    if turn_task and not turn_task.done():
        turn_task.cancel()
    trim_history()
    history.append({"role": "user", "content": text})
    await emit({"type": "heard", "text": text})
    turn_task = asyncio.create_task(run_turn())


async def execute_calls(calls: list[llm.ToolCall], speaker: Speaker) -> tuple[list[str], bool]:
    """Exécute les outils demandés par le modèle. Retourne (résultats, tous_à_dire_tels_quels)."""
    results: list[str] = []
    verbatim = True
    for c in calls:
        tl = registry.REGISTRY.get(c.name)
        print(f"[tool] {c.name}({c.arguments})", flush=True)
        question = registry.needs_confirmation(c.name, c.arguments)
        if question:
            await speaker.finish()                       # on finit de parler avant de demander
            if not await ask_confirmation(question):
                results.append("D'accord, j'annule.")
                continue
        t0 = time.monotonic()
        res = await registry.run(c.name, c.arguments)
        print(f"[tool] {c.name} -> {res[:120]!r} ({time.monotonic() - t0:.1f}s)", flush=True)
        results.append(res)
        verbatim = verbatim and bool(tl and tl.speak)
    return results, verbatim


async def run_turn() -> None:
    global engaged_until
    if listener:
        listener.pause()
    speech_end.clear()
    await emit({"type": "state", "value": "thinking"})
    user_text = next((m["content"] for m in reversed(history) if m["role"] == "user"), "")
    errors: list[str] = []
    ok = False
    called: list[str] = []
    offered_names: list[str] = []
    via = "llm"
    ms = 0
    quick = intents.match(user_text, learn=True)   # ordre évident : l'outil part directement, sans LLM
    if quick:
        speaker = Speaker()
        try:
            print(f"[intent] {[(c.name, c.arguments) for c in quick]}", flush=True)
            via, called = "intent", [c.name for c in quick]
            await emit({"type": "provider", "name": "outil"})
            results, _ = await execute_calls(quick, speaker)
            final = " ".join(results)
            history.append({"role": "assistant", "content": final})
            await speaker.say(final)
            await speaker.finish()
            speech_end.clear()
            await emit({"type": "message_done"})
            ok = True
        except asyncio.CancelledError:
            speaker.cancel()
            raise
    for name in ([] if ok else llm.plan()):
        reply = ""
        speaker = Speaker()
        try:
            await emit({"type": "provider", "name": name})
            offered = registry.select(user_text) if llm.supports_tools(name) else []
            if offered:
                print(f"[tool] proposés : {[t.name for t in offered]}", flush=True)
                offered_names = [t.name for t in offered]
            for step in range(2):                         # étape 0 : outils ; étape 1 : réponse finale
                step_text, calls = "", []
                schemas = registry.schemas(offered) if (offered and step == 0) else None
                async for item in llm.stream(name, history, schemas):
                    if isinstance(item, llm.ToolCall):
                        calls.append(item)
                        continue
                    if not reply and not step_text:
                        perf("1er token LLM")
                    step_text += item
                    reply += item
                    await speaker.feed(item)
                if not calls:
                    history.append({"role": "assistant", "content": step_text})
                    break
                called += [c.name for c in calls]
                history.append({"role": "assistant", "content": step_text, "tool_calls": [
                    {"function": {"name": c.name, "arguments": c.arguments}} for c in calls]})
                results, verbatim = await execute_calls(calls, speaker)
                for c, res in zip(calls, results):
                    history.append({"role": "tool", "tool_name": c.name, "content": res})
                if verbatim:                              # le résultat est déjà une bonne phrase : on la dit
                    final = " ".join(results)
                    await speaker.say(final)
                    history.append({"role": "assistant", "content": final})
                    break
            await speaker.finish()
            speech_end.clear()          # un « fin de lecture » ancien (question de confirmation) ne doit pas compter
            await emit({"type": "message_done"})
            ok = True
            break
        except llm.ProviderError as e:
            speaker.cancel()
            errors.append(str(e))
            if reply:
                history.append({"role": "assistant", "content": reply})
                break
        except asyncio.CancelledError:
            speaker.cancel()
            raise
    ms = int((time.monotonic() - t_submit) * 1000)
    reply_text = next((m["content"] for m in reversed(history)
                       if m["role"] == "assistant" and m.get("content")), "") if ok else ""
    memory.log({"kind": "turn", "text": user_text, "reply": reply_text[:400], "via": via, "tools": called,
                "offered": offered_names, "ok": ok, "ms": ms})
    if ok and clients:
        try:   # le renderer confirme la fin de la lecture audio
            await asyncio.wait_for(speech_end.wait(), 90)
        except asyncio.TimeoutError:
            pass
    elif not ok:
        print(f"[turn] échec : {errors}", flush=True)
        await emit({"type": "error", "message": " | ".join(errors) or "Échec"})
        if clients:   # Marc le dit au lieu de rester muet (texte + voix, comme une réponse normale)
            try:
                apology = "Désolé Patrick, je n'arrive pas à joindre mon moteur de réponse."
                data, mime = None, None
                if config.TTS_ENABLED:
                    audio, mime = await tts.synth(apology)
                    data = base64.b64encode(audio).decode()
                await emit({"type": "say", "seq": 0, "text": apology, "mime": mime, "data": data})
                await emit({"type": "message_done"})
                await asyncio.wait_for(speech_end.wait(), 30)
            except Exception as e:
                print(f"[tts] échec : {e}", flush=True)
    global last_turn_end
    last_turn_end = time.monotonic()
    engaged_until = last_turn_end + config.ENGAGED_SECONDS
    await emit({"type": "state", "value": "idle"})
    if listener:
        listener.resume(0.9)   # laisse mourir l'écho de la voix de Marc avant de réécouter


# ── Proactivité : rappels, brief du matin, alertes ──────────────────────────
def busy() -> bool:
    """Marc est en conversation (ou attend une réponse) : il ne doit pas l'interrompre."""
    return bool((turn_task is not None and not turn_task.done()) or
                (confirm_future is not None and not confirm_future.done()) or
                time.monotonic() < awaiting_until)


async def announce(text: str) -> None:
    """Marc prend la parole de lui-même (rappel, brief, alerte), sans interrompre une conversation."""
    global engaged_until
    async with announce_lock:
        for _ in range(120):                      # on attend la fin d'une éventuelle conversation (2 min max)
            if not busy():
                break
            await asyncio.sleep(1)
        print(f"[proactif] {text!r}", flush=True)
        if listener:
            listener.pause()
        await emit({"type": "wake"})
        await say_and_wait(text)
        engaged_until = time.monotonic() + config.ENGAGED_SECONDS   # Patrick peut répondre sans dire « Marc »
        await emit({"type": "state", "value": "idle"})
        if listener:
            listener.resume(0.9)
        memory.log({"kind": "announce", "text": text})


async def maybe_brief() -> None:
    """Brief du matin : une fois par jour, au premier lancement entre 5 h et 12 h."""
    import datetime
    now = datetime.datetime.now()
    if not (5 <= now.hour < 12) or memory.state("brief_date") == str(now.date()):
        return
    memory.set_state("brief_date", str(now.date()))
    from .tools import memoire
    text = await asyncio.to_thread(memoire.compose_brief)
    await announce(text)


async def summary_loop() -> None:
    """Résume les conversations terminées, quand Marc est tranquille (le modèle local ne doit pas gêner une réponse)."""
    await asyncio.sleep(30)
    while True:
        try:
            if "local" in llm.plan() and not busy() and sessions.due():
                await asyncio.to_thread(sessions.summarize)
        except Exception as e:
            print(f"[sessions] erreur : {e}", flush=True)
        await asyncio.sleep(30)


async def review_loop() -> None:
    """Revue nocturne : la nuit (ou au premier moment calme si le PC était éteint), sans gêner une conversation."""
    await asyncio.sleep(120)
    while True:
        try:
            quiet = time.monotonic() - max(last_turn_end, t_submit) > 600 and not busy()
            if "local" in llm.plan() and quiet and review.due():
                print("[revue] début de la revue nocturne", flush=True)
                await asyncio.to_thread(review.run)
        except Exception as e:
            print(f"[revue] erreur : {e}", flush=True)
        await asyncio.sleep(300)


async def proactive_loop() -> None:
    await asyncio.sleep(10)                       # laisse Piper et les modèles se charger
    try:
        await maybe_brief()
    except Exception as e:
        print(f"[proactif] brief impossible : {e}", flush=True)
    batt_alerted, tick = False, 0
    while True:
        await asyncio.sleep(1)
        tick += 1
        try:
            for r in memory.pop_due():
                await announce(f"Rappel : {r['message']}.")
            for notice in memory.pop_notices():           # fin d'une tâche de fond (fabrication d'un outil…)
                await announce(notice)
            if tick % 60 == 0:                    # batterie : une alerte quand elle passe sous 20 % sur batterie
                import psutil
                b = psutil.sensors_battery()
                if b and not b.power_plugged and b.percent <= 20 and not batt_alerted:
                    batt_alerted = True
                    await announce(f"Attention, la batterie est à {b.percent:.0f} pour cent. Branche le chargeur.")
                elif b and (b.power_plugged or b.percent > 30):
                    batt_alerted = False
        except Exception as e:
            print(f"[proactif] erreur : {e}", flush=True)


def _foreground_active() -> bool:
    """Les tâches de fond (modèle local) s'effacent dès que Marc travaille ou que Patrick parle."""
    return busy() or (listener is not None and time.monotonic() - listener.last_voice < 4.0)


bgllm.is_busy = _foreground_active


# ── App ─────────────────────────────────────────────────────────────────────
@asynccontextmanager
async def lifespan(app: FastAPI):
    global listener
    registry.load_all()
    print(f"[tool] {len(registry.REGISTRY)} outils chargés", flush=True)
    threading.Thread(target=tts.warmup, name="marc-tts-warmup", daemon=True).start()
    if "local" in llm.plan():
        asyncio.create_task(llm.preload_local())   # charge le modèle en RAM avant la 1re question
    asyncio.create_task(summary_loop())
    asyncio.create_task(review_loop())
    if config.PROACTIVE:
        asyncio.create_task(proactive_loop())
    if config.VOICE_ENABLED:
        listener = voice.Listener(asyncio.get_running_loop(), on_heard)
        listener.gate = conversation_open
        listener.on_early_wake = early_wake
        listener.on_stop = stop_all
        listener.start()
    yield
    if listener:
        listener.stop()


app = FastAPI(title="Marc sidecar", lifespan=lifespan)


@app.get("/health")
async def health():
    return {
        "ok": True,
        "plan": llm.plan(),
        "tools": len(registry.REGISTRY),
        "voice": {
            "enabled": bool(listener and listener.enabled),
            "stt_ready": bool(listener and listener.ready),
            "error": listener.error if listener else None,
        },
    }


class MicBody(BaseModel):
    enabled: bool


@app.post("/mic")
async def set_mic(body: MicBody):
    if listener:
        listener.enabled = body.enabled
    return {"enabled": body.enabled}


@app.websocket("/ws")
async def ws_endpoint(ws: WebSocket):
    await ws.accept()
    clients.add(ws)
    await ws.send_json({"type": "state", "value": "idle"})
    await ws.send_json({"type": "ready", "plan": llm.plan(), "voice": bool(listener)})
    try:
        while True:
            msg = await ws.receive_json()
            kind = msg.get("type")
            if kind == "user_message" and (text := msg.get("text", "").strip()):
                await submit(text)
            elif kind == "wake":                 # réveil par raccourci : on attend une commande
                await enter_awaiting()
            elif kind == "speech_end":
                print("[turn] lecture audio terminée", flush=True)
                speech_end.set()
            elif kind == "cancel":
                await stop_all()
    except WebSocketDisconnect:
        pass
    finally:
        clients.discard(ws)


def main() -> None:
    uvicorn.run(app, host="127.0.0.1", port=config.PORT, log_level="warning")


if __name__ == "__main__":
    main()
