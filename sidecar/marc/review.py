"""Revue nocturne : Marc relit ses échecs récents et propose des améliorations que Patrick valide.

Principe : rien ne se modifie tout seul. La revue
  1. relit le journal (demandes qui ont échoué, corrections de Patrick, phrases ignorées, lenteurs) ;
  2. demande au modèle local de faire correspondre chaque phrase en échec à un outil existant (JSON) ;
  3. vérifie chaque proposition (outil réel, arguments valides) et l'écrit dans data/proposals.json ;
  4. rédige data/revue_nocturne.md.
Patrick écoute les propositions (« lis les propositions ») et dit « applique » : elles deviennent des commandes
apprises (data/learned_commands.json), toujours soumises aux confirmations habituelles à l'exécution.
"""
import datetime
import inspect
import json
import re
import time
from collections import Counter

import httpx

from . import bgllm, config, memory
from . import tools as registry

NIGHT_HOURS = range(1, 5)          # la revue tourne entre 1 h et 5 h
CATCH_UP_AFTER = 36 * 3600         # ou au premier moment calme si la dernière date de plus de 36 h
MIN_NEW_TURNS = 3
MAX_PHRASES = 8


def due(now: datetime.datetime | None = None) -> bool:
    now = now or datetime.datetime.now()
    last = float(memory.state("review_ts", 0) or 0)
    if memory.state("review_date") == str(now.date()) and time.time() - last < CATCH_UP_AFTER:
        return False
    return now.hour in NIGHT_HOURS or time.time() - last > CATCH_UP_AFTER


def _norm(s: str) -> str:
    return memory._norm(s).strip(" .!?,;")


def failures(since: float) -> dict:
    """Ce qui a mal tourné depuis `since` (timestamp)."""
    j = [e for e in memory.journal(30) if e.get("ts", 0) > since]
    turns = [e for e in j if e.get("kind") == "turn"]
    known = set(memory.learned_commands())
    missed = Counter(_norm(e["text"]) for e in turns
                     if e.get("via") == "llm" and e.get("offered") and not e.get("tools") and e.get("ok", True))
    corrected = [e for e in turns if e.get("corrected")]
    errors = [e for e in turns if not e.get("ok", True)]
    ignored = [e for e in j if e.get("kind") == "ignored" and len(e.get("text", "").split()) >= 2]
    slow = sorted((e for e in turns if e.get("ms", 0) > 8000), key=lambda e: -e["ms"])[:5]
    return {"turns": turns, "missed": {k: v for k, v in missed.most_common() if k and k not in known},
            "corrected": corrected, "errors": errors, "ignored": ignored, "slow": slow}


def _catalog() -> str:
    lines = []
    for t in registry.REGISTRY.values():
        props = ", ".join(f"{k}: {v.get('description') or v.get('type', '')}" for k, v in t.parameters["properties"].items())
        lines.append(f"- {t.name}({props}) : {t.description}")
    return "\n".join(lines)


SYSTEM = (
    "Tu aides Marc, un assistant vocal en français, à s'améliorer. Voici des phrases de Patrick que Marc n'a pas su "
    "exécuter. Pour chacune, choisis l'outil de la liste qui réalise son intention et remplis ses arguments. "
    "Si aucun outil ne convient clairement, mets \"outil\": null. N'invente aucun outil ni argument. "
    "Réponds uniquement en JSON : {\"resultats\": [{\"phrase\": \"...\", \"outil\": \"nom ou null\", \"arguments\": {}}]}\n\n"
    "Outils disponibles :\n"
)


def _valid(tool: str, args: dict) -> dict | None:
    tl = registry.REGISTRY.get(tool)
    if not tl or not isinstance(args, dict):
        return None
    params = inspect.signature(tl.func).parameters
    clean = {k: v for k, v in args.items() if k in params}
    if any(r not in clean for r in tl.parameters.get("required", [])):
        return None
    return clean


def propose(phrases: list[str]) -> list[dict]:
    """Demande au modèle local de relier chaque phrase à un outil ; ne garde que les propositions valides."""
    if not phrases:
        return []
    data = json.loads(bgllm.chat(
        [{"role": "system", "content": SYSTEM + _catalog()},
         {"role": "user", "content": json.dumps({"phrases": phrases}, ensure_ascii=False)}],
        fmt="json", num_predict=700, temperature=0.1))   # lève une exception si le modèle échoue : la revue sera refaite
    out = []
    for item in data.get("resultats", []):
        phrase, tool = str(item.get("phrase", "")).strip(), item.get("outil")
        args = _valid(tool, item.get("arguments") or {}) if tool else None
        if phrase and args is not None and _norm(phrase) in {_norm(p) for p in phrases}:
            out.append({"phrase": phrase, "norm": _norm(phrase), "tool": tool, "args": args})
    return out


def run() -> dict:
    """Lance la revue. Retourne un petit résumé {propositions, echecs}."""
    since = float(memory.state("review_ts", 0) or 0) or (time.time() - 7 * 86400)
    f = failures(since)
    now = time.time()
    if len(f["turns"]) < MIN_NEW_TURNS:
        memory.set_state("review_ts", now)
        memory.set_state("review_date", str(datetime.date.today()))
        return {"propositions": 0, "echecs": 0, "tours": len(f["turns"])}

    phrases = list(f["missed"])[:MAX_PHRASES]
    props = propose(phrases)             # peut lever une exception (modèle occupé ou arrêté) : on réessaiera
    memory.set_state("review_ts", now)
    memory.set_state("review_date", str(datetime.date.today()))
    counts = f["missed"]
    for p in props:
        p["count"] = counts.get(p["norm"], 1)
        p["created"] = now
    old = {p["norm"]: p for p in memory.proposals()}
    old.update({p["norm"]: p for p in props})            # une phrase déjà proposée est simplement mise à jour
    memory.save_proposals(list(old.values()))

    L = [f"# Revue nocturne — {datetime.datetime.now():%d/%m/%Y %H:%M}", "",
         f"- {len(f['turns'])} demandes depuis la dernière revue.",
         f"- {len(f['missed'])} phrases d'action non exécutées, {len(f['corrected'])} corrections de Patrick, "
         f"{len(f['errors'])} erreurs techniques, {len(f['ignored'])} phrases ignorées faute de « Marc »."]
    if props:
        L += ["", "## Propositions (à valider : « Marc, lis les propositions » puis « applique les propositions »)", ""]
        L += [f"- « {p['phrase']} » ({p['count']}×) → {p['tool']}({', '.join(f'{k}={v!r}' for k, v in p['args'].items())})"
              for p in props]
    rest = [p for p in phrases if _norm(p) not in {x['norm'] for x in props}]
    if rest or len(f["missed"]) > len(phrases):
        L += ["", "## Phrases sans outil adapté (peut-être un outil à créer)", ""]
        L += [f"- « {p} » ({counts[p]}×)" for p in rest + list(f["missed"])[MAX_PHRASES:MAX_PHRASES + 8]]
    if f["corrected"]:
        L += ["", "## Actions que Patrick a corrigées", ""]
        L += [f"- « {e['text']} » → {', '.join(e.get('tools') or ['réponse du modèle'])}" for e in f["corrected"][:10]]
    if f["ignored"]:
        L += ["", "## Phrases entendues sans « Marc » (réveil manqué ?)", ""]
        L += [f"- « {e['text']} »" for e in f["ignored"][:10]]
    if f["slow"]:
        L += ["", "## Réponses les plus lentes", ""]
        L += [f"- « {e['text'][:60]} » : {e['ms'] / 1000:.1f} s ({e.get('via')})" for e in f["slow"]]
    (memory.DATA / "revue_nocturne.md").write_text("\n".join(L) + "\n", encoding="utf-8")
    print(f"[revue] {len(props)} proposition(s) sur {len(f['missed'])} échec(s)", flush=True)
    return {"propositions": len(props), "echecs": len(f["missed"]), "tours": len(f["turns"])}


def describe(p: dict) -> str:
    """Phrase parlée courte : « ouvre le navigateur » -> lancer une application (chrome)."""
    tl = registry.REGISTRY.get(p["tool"])
    quoi = re.split(r"[.:,(]", tl.description)[0].strip().lower() if tl else p["tool"]
    quoi = " ".join(quoi.split()[:9])
    args = [str(v) for v in p["args"].values() if v not in ("", None)]
    return f"« {p['phrase']} » lancerait : {quoi}" + (f" ({', '.join(args)})" if args else "")
