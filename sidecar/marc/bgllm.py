"""File d'attente des tâches de fond qui utilisent le modèle local (résumés, revue nocturne, fabrication d'outils).

Le CPU est partagé avec la voix : une seule tâche de fond à la fois, avec moins de threads, et elle s'interrompt dès que
Marc est sollicité (elle redémarre ensuite, quand tout est calme). Les appels `urgent` (Patrick attend la réponse)
passent tout de suite et ne sont jamais interrompus.
"""
import json
import os
import threading
import time

import httpx

from . import config

_lock = threading.Lock()
is_busy = lambda: False          # remplacé par le serveur : Marc parle, réfléchit, ou Patrick est en train de parler


class Preempted(Exception):
    pass


def _once(messages, fmt, num_predict, temperature, urgent) -> str:
    options = {"temperature": temperature, "num_predict": num_predict}
    if not urgent:
        options["num_thread"] = max(2, (os.cpu_count() or 4) // 2)       # laisse des cœurs à la voix
    payload = {"model": config.LOCAL_MODEL, "messages": messages, "stream": True, "keep_alive": "30m", "options": options}
    if fmt:
        payload["format"] = fmt
    out = []
    with httpx.stream("POST", f"{config.OLLAMA_URL}/api/chat", json=payload,
                      timeout=httpx.Timeout(600, connect=10)) as r:
        r.raise_for_status()
        for line in r.iter_lines():
            if not urgent and is_busy():
                raise Preempted()                                          # fermer la connexion arrête Ollama
            if not line:
                continue
            d = json.loads(line)
            out.append(d.get("message", {}).get("content", ""))
            if d.get("done"):
                break
    return "".join(out).strip()


def chat(messages: list[dict], *, fmt: str | None = None, num_predict: int = 300, temperature: float = 0.2,
         urgent: bool = False, max_wait: float = 3600) -> str:
    """Retourne le texte généré. Lève Preempted si Marc est resté occupé pendant `max_wait` secondes."""
    if urgent:
        return _once(messages, fmt, num_predict, temperature, True)
    deadline = time.monotonic() + max_wait
    with _lock:
        while True:
            while is_busy():
                if time.monotonic() > deadline:
                    raise Preempted()
                time.sleep(1)
            try:
                return _once(messages, fmt, num_predict, temperature, False)
            except Preempted:
                print("[bgllm] tâche de fond interrompue : la voix reprend la main", flush=True)
                if time.monotonic() > deadline:
                    raise
