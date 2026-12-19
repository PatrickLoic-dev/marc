"""Mémoire locale de Marc : faits sur Patrick, rappels, routines apprises, journal et corrections.

Tout reste dans `data/` (fichiers JSON/JSONL lisibles et modifiables à la main, jamais envoyés ailleurs).
"""
import datetime
import json
import os
import re
import threading
import time
import unicodedata

from . import config

DATA = config.ROOT / "data"
_lock = threading.RLock()

_REFUSE = re.compile(r"mot de passe|password|passwd|code (secret|pin|bancaire)|\bpin\b|cl[ée] (api|secr|priv)|"
                     r"carte (bancaire|bleue)|\biban\b|\bcvv\b|\btoken\b|\bsk-[a-z0-9]", re.I)


def _norm(s: str) -> str:
    s = unicodedata.normalize("NFD", s.lower().replace("’", "'"))
    return "".join(c for c in s if unicodedata.category(c) != "Mn")


_cache: dict = {}


def _read(name: str, default):
    """Lit un fichier JSON ; relu seulement s'il a changé (intents.match tourne à chaque trame de parole)."""
    import copy
    path = DATA / name
    try:
        mtime = path.stat().st_mtime_ns
    except OSError:
        return default
    key = str(path)
    hit = _cache.get(key)
    if hit and hit[0] == mtime:
        return copy.deepcopy(hit[1])
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default
    _cache[key] = (mtime, value)
    return copy.deepcopy(value)


def _write(name: str, value) -> None:
    DATA.mkdir(exist_ok=True)
    tmp = DATA / (name + ".tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, DATA / name)                 # écriture atomique : pas de fichier à moitié écrit
    try:
        _cache[str(DATA / name)] = ((DATA / name).stat().st_mtime_ns, json.loads(json.dumps(value)))
    except OSError:
        pass


# ── faits sur Patrick ───────────────────────────────────────────────────────
def add_fact(text: str) -> str:
    text = text.strip().rstrip(".")
    if _REFUSE.search(text):
        return "refus"                           # jamais de mots de passe, codes ou clés en mémoire
    with _lock:
        facts = _read("facts.json", [])
        if any(_norm(f["text"]) == _norm(text) for f in facts):
            return "existe"
        facts.append({"text": text, "ts": time.time()})
        _write("facts.json", facts)
    return "ok"


def forget(query: str) -> int:
    q = [w for w in re.findall(r"\w+", _norm(query)) if len(w) > 2]
    if not q:
        return 0
    with _lock:
        facts = _read("facts.json", [])
        keep = [f for f in facts if not all(w in _norm(f["text"]) for w in q)]
        _write("facts.json", keep)
    return len(facts) - len(keep)


def facts() -> list[str]:
    return [f["text"] for f in _read("facts.json", [])]


def relevant_facts(user_text: str, k: int = 8) -> list[str]:
    allf = facts()
    if len(allf) <= k:
        return allf
    words = {w for w in re.findall(r"\w+", _norm(user_text)) if len(w) > 3}
    scored = sorted(allf, key=lambda f: -len(words & set(re.findall(r"\w+", _norm(f)))))
    return scored[:k]


# ── rappels ─────────────────────────────────────────────────────────────────
def add_reminder(due: float, message: str) -> None:
    with _lock:
        r = _read("reminders.json", [])
        r.append({"due": due, "message": message})
        r.sort(key=lambda x: x["due"])
        _write("reminders.json", r)


def reminders() -> list[dict]:
    return _read("reminders.json", [])


def pop_due(now: float | None = None) -> list[dict]:
    now = now or time.time()
    with _lock:
        r = _read("reminders.json", [])
        due = [x for x in r if x["due"] <= now]
        if due:
            _write("reminders.json", [x for x in r if x["due"] > now])
    return due


def clear_reminders() -> int:
    with _lock:
        n = len(_read("reminders.json", []))
        _write("reminders.json", [])
    return n


# ── routines apprises (« mode travail ») ─────────────────────────────────────
def routines() -> dict:
    return _read("routines.json", {})


def save_routine(trigger: str, steps: list[str]) -> None:
    with _lock:
        r = routines()
        r[_norm(trigger).strip()] = steps
        _write("routines.json", r)


def delete_routine(trigger: str) -> bool:
    with _lock:
        r = routines()
        ok = r.pop(_norm(trigger).strip(), None) is not None
        _write("routines.json", r)
    return ok


# ── état (brief du jour…) ───────────────────────────────────────────────────
def state(key: str, default=None):
    return _read("state.json", {}).get(key, default)


def set_state(key: str, value) -> None:
    with _lock:
        s = _read("state.json", {})
        s[key] = value
        _write("state.json", s)


# ── notices : choses que Marc dira dès qu'il aura un moment (fin d'une tâche de fond) ──
def push_notice(text: str) -> None:
    with _lock:
        n = state("notices", []) or []
        n.append(text)
        set_state("notices", n)


def pop_notices() -> list[str]:
    with _lock:
        n = state("notices", []) or []
        if n:
            set_state("notices", [])
        return n


# ── journal (matière première de l'auto-amélioration) ───────────────────────
def log(entry: dict) -> None:
    entry = {"ts": time.time(), **entry}
    try:
        DATA.mkdir(exist_ok=True)
        with _lock, open(DATA / "journal.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except Exception:
        pass


def journal(days: float = 7) -> list[dict]:
    path = DATA / "journal.jsonl"
    if not path.exists():
        return []
    since = time.time() - days * 86400
    out = []
    with _lock, open(path, encoding="utf-8") as f:
        for line in f:
            try:
                e = json.loads(line)
            except Exception:
                continue
            if e.get("ts", 0) >= since:
                out.append(e)
    return out


def mark_last_corrected() -> None:
    """Patrick vient de dire « non, pas ça » : la dernière action du journal était mauvaise."""
    path = DATA / "journal.jsonl"
    if not path.exists():
        return
    with _lock:
        lines = path.read_text(encoding="utf-8").splitlines()
        for i in range(len(lines) - 1, -1, -1):
            try:
                e = json.loads(lines[i])
            except Exception:
                continue
            if e.get("kind") == "turn":
                e["corrected"] = True
                lines[i] = json.dumps(e, ensure_ascii=False)
                break
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")


# ── commandes apprises et propositions de la revue nocturne ─────────────────
def learned_commands() -> dict:
    """{phrase normalisée: {"tool": ..., "args": {...}}} : phrases que Patrick a validées après une revue."""
    return _read("learned_commands.json", {})


def proposals() -> list[dict]:
    return _read("proposals.json", [])


def save_proposals(items: list[dict]) -> None:
    with _lock:
        _write("proposals.json", items)


def accept_proposals() -> int:
    with _lock:
        items, learned = proposals(), learned_commands()
        for p in items:
            learned[p["norm"]] = {"tool": p["tool"], "args": p["args"]}
        _write("learned_commands.json", learned)
        _write("proposals.json", [])
    return len(items)


def forget_command(phrase: str) -> bool:
    with _lock:
        learned = learned_commands()
        ok = learned.pop(_norm(phrase).strip(" .!?"), None) is not None
        _write("learned_commands.json", learned)
    return ok


# ── corrections apprises : « montre » entendu pour « monte » ────────────────
_LEARN_AFTER = 2


def note_correction(heard: str, fixed: str) -> None:
    """Chaque fois que la correction approximative transforme `heard` en `fixed`, on compte ; à 2 on l'apprend."""
    if heard == fixed:
        return
    with _lock:
        c = _read("corrections.json", {"counts": {}, "learned": {}})
        key = f"{heard}>{fixed}"
        c["counts"][key] = c["counts"].get(key, 0) + 1
        if c["counts"][key] >= _LEARN_AFTER:
            c["learned"][heard] = fixed
        _write("corrections.json", c)


def learned_corrections() -> dict:
    return _read("corrections.json", {"learned": {}}).get("learned", {})


def extra_vocab() -> list[str]:
    """Mots à ajouter à la grammaire de Vosk : déclencheurs de routines, corrections apprises."""
    words = set()
    for trig in routines():
        words.update(re.findall(r"[a-zàâäéèêëîïôöùûüç'-]+", trig))
    words.update(learned_corrections().values())
    for phrase in learned_commands():                       # phrases validées après la revue nocturne
        words.update(re.findall(r"[a-zàâäéèêëîïôöùûüç'-]+", phrase))
    return sorted(w for w in words if len(w) > 1)


# ── historique résumé entre les sessions ───────────────────────────────────
MAX_SUMMARIES = 40


def summaries() -> list[dict]:
    return _read("summaries.json", [])


def add_summary(text: str, ts_from: float, ts_to: float) -> None:
    with _lock:
        s = summaries()
        s.append({"text": text.strip(), "from": ts_from, "to": ts_to})
        _write("summaries.json", s[-MAX_SUMMARIES:])


def clear_summaries() -> int:
    with _lock:
        n = len(summaries())
        _write("summaries.json", [])
        set_state("summarized_until", time.time())
    return n


def summarized_until() -> float:
    return float(state("summarized_until", 0.0) or 0.0)


def pending_turns() -> list[dict]:
    """Échanges du journal pas encore résumés (avec la réponse de Marc)."""
    since = summarized_until()
    return [e for e in journal(30) if e.get("kind") == "turn" and e.get("ts", 0) > since and e.get("text")]


def when_label(ts: float) -> str:
    d = (datetime.date.today() - datetime.date.fromtimestamp(ts)).days
    return "aujourd'hui" if d <= 0 else "hier" if d == 1 else f"il y a {d} jours"


# ── bloc injecté dans le prompt du modèle ───────────────────────────────────
_JOURS = ["lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche"]
_MOIS = ["janvier", "février", "mars", "avril", "mai", "juin", "juillet", "août", "septembre", "octobre",
         "novembre", "décembre"]


def prompt_block(user_text: str = "") -> str:
    n = datetime.datetime.now()
    out = [f"Date et heure actuelles : {_JOURS[n.weekday()]} {n.day} {_MOIS[n.month - 1]} {n.year}, {n.hour} h {n.minute:02d}."]
    fs = relevant_facts(user_text)
    if fs:
        out.append("Ce que tu sais sur Patrick (utilise-le naturellement, sans le réciter) : " + " ; ".join(fs) + ".")
    recent = summaries()[-3:]
    if recent:
        out.append("Conversations récentes (pour la continuité, ne les récite pas) : " +
                   " ".join(f"({when_label(x['to'])}) {x['text']}" for x in recent))
    pend = [r for r in reminders() if r["due"] - time.time() < 86400]
    if pend:
        out.append(f"Rappels en attente aujourd'hui : {len(pend)}.")
    return "\n".join(out)
