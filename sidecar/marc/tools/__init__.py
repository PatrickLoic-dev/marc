"""Registre d'outils de Marc, avec routage par mots-clés.

Un petit modèle local (3B) choisit mal parmi 20 outils. On ne lui en présente donc que
les quelques-uns qui correspondent à la phrase de Patrick (`select`).

Chaque outil :
  - renvoie une courte phrase en français, facile à dire à voix haute (pas de chemins interminables) ;
  - peut exiger une confirmation vocale (`confirm` renvoie la question à poser, ou None).
"""
import asyncio
import inspect
import unicodedata
from dataclasses import dataclass
from typing import Callable

MAX_RESULT = 1200   # caractères renvoyés au modèle


@dataclass
class Tool:
    name: str
    description: str
    parameters: dict
    func: Callable[..., str]
    keywords: tuple[str, ...]
    confirm: Callable[[dict], str | None] | None = None
    speak: bool = True    # True : le résultat est déjà une phrase prête à dire (pas de 2e passage par le modèle)


REGISTRY: dict[str, Tool] = {}


def tool(name: str, description: str, properties: dict | None = None, required: tuple = (),
         keywords: tuple = (), confirm: Callable[[dict], str | None] | None = None, speak: bool = True):
    def deco(fn):
        REGISTRY[name] = Tool(
            name=name, description=description,
            parameters={"type": "object", "properties": properties or {}, "required": list(required)},
            func=fn, keywords=tuple(keywords), confirm=confirm, speak=speak,
        )
        return fn
    return deco


def norm(s: str) -> str:
    s = unicodedata.normalize("NFD", s.lower().replace("’", "'"))
    return "".join(c for c in s if unicodedata.category(c) != "Mn")


def select(text: str, limit: int = 5) -> list[Tool]:
    """Les outils pertinents pour cette phrase (liste vide = simple discussion)."""
    t = f" {norm(text)} "
    scored = []
    for tl in REGISTRY.values():
        score = sum(1 for k in tl.keywords if norm(k) in t)
        if score:
            scored.append((score, tl))
    scored.sort(key=lambda x: -x[0])
    return [tl for _, tl in scored[:limit]]


def schemas(tools: list[Tool]) -> list[dict]:
    return [{"type": "function",
             "function": {"name": t.name, "description": t.description, "parameters": t.parameters}}
            for t in tools]


def needs_confirmation(name: str, args: dict) -> str | None:
    tl = REGISTRY.get(name)
    if not tl or not tl.confirm:
        return None
    try:
        return tl.confirm(args)
    except Exception:
        return f"Je lance {name}. Tu confirmes ?"   # dans le doute, on demande


async def run(name: str, args: dict) -> str:
    tl = REGISTRY.get(name)
    if not tl:
        return f"Outil inconnu : {name}"
    if isinstance(args, str):
        import json
        try:
            args = json.loads(args)
        except Exception:
            args = {}
    params = inspect.signature(tl.func).parameters
    clean = {k: v for k, v in (args or {}).items() if k in params}   # ignore les arguments inventés
    try:
        result = await asyncio.wait_for(asyncio.to_thread(tl.func, **clean), 25)
    except asyncio.TimeoutError:
        return "L'action a pris trop de temps."
    except TypeError as e:
        return f"Arguments invalides : {e}"
    except Exception as e:
        return f"Erreur : {e}"
    return str(result)[:MAX_RESULT]


def load_all() -> None:
    """Importe les modules d'outils (chacun s'enregistre via @tool)."""
    from . import files, forge, media, memoire, screen, system  # noqa: F401
    from .. import custom
    n = custom.load_active()                       # outils personnalisés activés par Patrick
    if n:
        print(f"[outils perso] {n} outil(s) personnalisé(s) chargé(s)", flush=True)
