"""Outils personnalisés : Marc peut fabriquer de nouveaux outils, mais jamais sans ton accord.

Deux sortes d'outils, du plus sûr au plus puissant :

1. **Composites** — une suite d'outils existants avec des paramètres (« ouvre le projet {nom} » → explorateur sur
   documents/{nom}). Aucun code : Marc ne fait que réutiliser des outils déjà éprouvés, avec leurs confirmations.
2. **Python** — une petite fonction `run(...)` de calcul pur (conversions, dates, mise en forme). Le code est contrôlé
   par analyse syntaxique (modules autorisés, pas de fichiers, pas de réseau, pas d'accès « __interne__ ») puis exécuté
   dans un processus séparé, isolé, avec limite de temps. Ce n'est pas un coffre-fort infaillible : c'est pourquoi un
   outil reste un *brouillon* tant que tu ne l'as pas activé, et que son code est lisible dans data/custom_tools/.

Tout est stocké dans data/custom_tools/<nom>.json (+ <nom>.py pour lire le code).
"""
import ast
import difflib
import inspect
import json
import re
import subprocess
import sys
import unicodedata

import httpx

from . import bgllm, config, memory
from . import tools as registry

DIR_NAME = "custom_tools"
PREFIX = "perso_"
ALLOWED_MODULES = {"math", "datetime", "re", "json", "random", "statistics", "string", "textwrap", "collections",
                   "itertools", "functools", "decimal", "fractions", "unicodedata", "calendar", "time"}
FORBIDDEN_NAMES = {"eval", "exec", "compile", "open", "__import__", "input", "breakpoint", "globals", "locals", "vars",
                   "getattr", "setattr", "delattr", "dir", "memoryview", "exit", "quit", "help"}
SAFE_BUILTINS = ["abs", "all", "any", "bin", "bool", "bytes", "chr", "dict", "divmod", "enumerate", "filter", "float",
                 "format", "frozenset", "hex", "int", "isinstance", "iter", "len", "list", "map", "max", "min", "next",
                 "oct", "ord", "pow", "range", "repr", "reversed", "round", "set", "slice", "sorted", "str", "sum",
                 "tuple", "zip", "ValueError", "TypeError", "KeyError", "IndexError", "ZeroDivisionError", "Exception",
                 "StopIteration", "ArithmeticError", "OverflowError", "True", "False", "None"]
MAX_CODE = 4000
TIMEOUT = 8


def dir_():
    d = memory.DATA / DIR_NAME
    d.mkdir(parents=True, exist_ok=True)
    return d


def slug(text: str) -> str:
    t = unicodedata.normalize("NFD", text.lower())
    t = "".join(c for c in t if unicodedata.category(c) != "Mn")
    t = re.sub(r"[^a-z0-9]+", "_", t).strip("_")[:40]
    return PREFIX + t.removeprefix(PREFIX) if t else ""


def _norm(s: str) -> str:
    return memory._norm(s)


# ── stockage ────────────────────────────────────────────────────────────────
def load_spec(name: str) -> dict | None:
    try:
        return json.loads((dir_() / f"{name}.json").read_text(encoding="utf-8"))
    except Exception:
        return None


def save_spec(spec: dict) -> None:
    (dir_() / f"{spec['nom']}.json").write_text(json.dumps(spec, ensure_ascii=False, indent=2), encoding="utf-8")
    if spec.get("type") == "python":
        (dir_() / f"{spec['nom']}.py").write_text(
            f"# Outil « {spec['nom']} » — {spec.get('description', '')}\n# Brouillon généré par Marc : relis ce code avant "
            f"d'activer l'outil.\n\n{spec.get('code', '')}\n", encoding="utf-8")


def all_specs() -> list[dict]:
    out = []
    for f in sorted(dir_().glob("*.json")):
        s = load_spec(f.stem)
        if s:
            out.append(s)
    return out


def delete_spec(name: str) -> bool:
    ok = False
    for ext in ("json", "py"):
        f = dir_() / f"{name}.{ext}"
        if f.exists():
            f.unlink()
            ok = True
    registry.REGISTRY.pop(name, None)
    return ok


def find(nom: str) -> dict | None:
    """Spec dont le nom ressemble à `nom` (« conversion euros » → perso_conversion_euros)."""
    specs = all_specs()
    if not specs:
        return None
    n = slug(nom)
    for s in specs:
        if s["nom"] == n:
            return s
    best = max(specs, key=lambda s: difflib.SequenceMatcher(None, n, s["nom"]).ratio())
    return best if difflib.SequenceMatcher(None, n, best["nom"]).ratio() >= 0.6 else None


# ── validation ──────────────────────────────────────────────────────────────
def validate_python(code: str) -> str | None:
    """Retourne None si le code est acceptable, sinon la raison du refus."""
    if len(code) > MAX_CODE:
        return "code trop long"
    try:
        tree = ast.parse(code)
    except SyntaxError as e:
        return f"erreur de syntaxe : {e.msg}"
    has_run = False
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                if a.name.split(".")[0] not in ALLOWED_MODULES:
                    return f"module interdit : {a.name}"
        elif isinstance(node, ast.ImportFrom):
            if node.level or (node.module or "").split(".")[0] not in ALLOWED_MODULES:
                return f"module interdit : {node.module}"
        elif isinstance(node, ast.Name):
            if node.id in FORBIDDEN_NAMES or node.id.startswith("__"):
                return f"nom interdit : {node.id}"
        elif isinstance(node, ast.Attribute):
            if node.attr.startswith("_"):
                return f"accès interdit : .{node.attr}"
        elif isinstance(node, (ast.ClassDef, ast.AsyncFunctionDef, ast.Await, ast.Global, ast.Nonlocal)):
            return f"construction interdite : {type(node).__name__}"
        elif isinstance(node, ast.Constant) and isinstance(node.value, str) and "__" in node.value:
            return "texte suspect (« __ »)"
        elif isinstance(node, ast.FunctionDef) and node.name == "run":
            has_run = True
    return None if has_run else "il manque une fonction run(...)"


def validate_spec(spec: dict) -> str | None:
    """Contrôle complet d'une spec (au chargement aussi : un fichier édité à la main est revalidé)."""
    if not re.fullmatch(PREFIX + r"[a-z0-9_]{1,40}", spec.get("nom", "")):
        return "nom invalide"
    if not str(spec.get("description", "")).strip():
        return "description manquante"
    params = spec.get("parametres") or {}
    if not all(re.fullmatch(r"[a-z][a-z0-9_]{0,20}", p) for p in params):
        return "nom de paramètre invalide"
    if spec.get("type") == "python":
        return validate_python(spec.get("code", ""))
    if spec.get("type") != "composite":
        return "type inconnu"
    steps = spec.get("etapes") or []
    if not steps or len(steps) > 8:
        return "il faut entre 1 et 8 étapes"
    for st in steps:
        tl = registry.REGISTRY.get(st.get("outil", ""))
        if tl is None:
            return f"outil inconnu : {st.get('outil')}"
        if st["outil"].startswith(PREFIX):
            return "un outil composite ne peut pas appeler un autre outil personnalisé"
        for v in (st.get("arguments") or {}).values():
            for ref in re.findall(r"\{(\w+)\}", str(v)):
                if ref not in params:
                    return f"paramètre {{{ref}}} non déclaré"
    return None


def _trigger_regex(pattern: str, params: dict) -> re.Pattern | None:
    """« ouvre le projet {nom} » -> regex sur le texte normalisé. Refuse les déclencheurs trop larges."""
    norm_p = _norm(pattern).strip()
    literal = re.sub(r"\{\w+\}", "", norm_p)
    if len(literal.strip()) < 6 or norm_p.startswith("{"):
        return None
    out, pos = "", 0
    for m in re.finditer(r"\{(\w+)\}", norm_p):
        if m.group(1) not in params:
            return None
        out += re.escape(norm_p[pos:m.start()]) + f"(?P<{m.group(1)}>.+?)"
        pos = m.end()
    out += re.escape(norm_p[pos:])
    return re.compile(rf"^\s*{out}\s*[.!?]*\s*$")


# ── exécution ───────────────────────────────────────────────────────────────
_RUNNER = r'''
import sys, json, builtins
real_import = builtins.__import__
ALLOWED = set(json.loads(sys.argv[1]))
SAFE = json.loads(sys.argv[2])
def safe_import(name, globals=None, locals=None, fromlist=(), level=0):
    if level or name.split(".")[0] not in ALLOWED:
        raise ImportError("module interdit : " + name)
    return real_import(name, globals, locals, fromlist, level)
b = {k: getattr(builtins, k) for k in SAFE if hasattr(builtins, k)}
b["__import__"] = safe_import
spec = json.loads(sys.stdin.read())
g = {"__builtins__": b, "__name__": "outil_perso"}
try:
    exec(compile(spec["code"], "outil_perso", "exec"), g)
    res = g["run"](**spec["params"])
    print(json.dumps({"ok": True, "result": str(res)[:1000]}, ensure_ascii=False))
except BaseException as e:
    print(json.dumps({"ok": False, "error": type(e).__name__ + ": " + str(e)[:200]}, ensure_ascii=False))
'''


def run_python(code: str, params: dict) -> str:
    """Exécute `run(**params)` dans un processus Python isolé (-I), sans variables d'environnement, 8 s maximum."""
    try:
        p = subprocess.run([sys.executable, "-I", "-c", _RUNNER, json.dumps(sorted(ALLOWED_MODULES)), json.dumps(SAFE_BUILTINS)],
                           input=json.dumps({"code": code, "params": params}), capture_output=True, text=True,
                           timeout=TIMEOUT, env={"SYSTEMROOT": "C:\\Windows"}, cwd=str(dir_()),
                           creationflags=0x08000000, encoding="utf-8")
    except subprocess.TimeoutExpired:
        return "Erreur : l'outil a pris trop de temps."
    try:
        out = json.loads(p.stdout.strip().splitlines()[-1])
    except Exception:
        return "Erreur : l'outil n'a rien renvoyé."
    return out["result"] if out.get("ok") else f"Erreur : {out.get('error')}"


def _coerce(kw: dict, params: dict) -> dict:
    """La voix donne du texte : « 100 » devient 100.0 pour un paramètre déclaré number."""
    out = {}
    for k, v in kw.items():
        if (params.get(k) or {}).get("type") == "number" and isinstance(v, str):
            try:
                v = float(v.replace(",", ".").replace(" ", ""))
            except ValueError:
                pass
        out[k] = v
    return out


def _fill(value, params: dict):
    if isinstance(value, str):
        return re.sub(r"\{(\w+)\}", lambda m: str(params.get(m.group(1), "")), value)
    return value


def _composite_calls(spec: dict, params: dict) -> list[tuple[str, dict]]:
    return [(st["outil"], {k: _fill(v, params) for k, v in (st.get("arguments") or {}).items()}) for st in spec["etapes"]]


# ── enregistrement dans le registre d'outils ────────────────────────────────
def register(spec: dict) -> str | None:
    """Rend l'outil disponible pour Marc. Retourne une raison d'échec, ou None."""
    err = validate_spec(spec)
    if err:
        return err
    params = spec.get("parametres") or {}
    name = spec["nom"]

    if spec["type"] == "python":
        code = spec["code"]

        def func(**kw):
            return run_python(code, _coerce(kw, params))
        confirm = None
    else:
        def func(**kw):
            res = []
            for tool, args in _composite_calls(spec, kw):
                tl = registry.REGISTRY[tool]
                p = inspect.signature(tl.func).parameters
                res.append(str(tl.func(**{k: v for k, v in args.items() if k in p})))
            return " ".join(res)

        def confirm(a: dict):
            qs = [registry.needs_confirmation(t, args) for t, args in _composite_calls(spec, a)]
            qs = [q for q in qs if q]
            return (qs[0] + " (cet outil enchaîne plusieurs actions)") if qs else None

    func.__signature__ = inspect.Signature(
        [inspect.Parameter(p, inspect.Parameter.KEYWORD_ONLY, default="") for p in params])
    func.__name__ = name
    words = [w for w in re.findall(r"[a-zà-ÿ]{4,}", _norm(spec["description"]))][:6]
    kws = tuple(spec.get("mots_cles") or words)
    registry.REGISTRY[name] = registry.Tool(
        name=name, description=spec["description"],
        parameters={"type": "object", "properties": {p: {"type": d.get("type", "string"), "description": d.get("description", "")}
                                                      for p, d in params.items()}, "required": list(params)},
        func=func, keywords=kws, confirm=confirm, speak=True)
    return None


def load_active() -> int:
    """Au démarrage : enregistre les outils activés (revalidés : un fichier modifié à la main est contrôlé)."""
    n = 0
    for spec in all_specs():
        if spec.get("actif"):
            err = register(spec)
            if err:
                print(f"[outils perso] {spec['nom']} ignoré : {err}", flush=True)
            else:
                n += 1
    return n


def match_trigger(text: str):
    """Déclencheur vocal d'un outil actif : « ouvre le projet marc » -> (outil, {nom: 'marc'}) ou None."""
    nt = _norm(text)
    for spec in all_specs():
        if not spec.get("actif") or spec["nom"] not in registry.REGISTRY:
            continue
        params = spec.get("parametres") or {}
        for pat in spec.get("declencheurs") or []:
            rx = _trigger_regex(pat, params)
            m = rx.match(nt) if rx else None
            if m:
                return spec["nom"], {k: text[m.start(k):m.end(k)].strip(" .,!?") for k in params if k in m.groupdict()}
    return None


# ── génération par le modèle local ──────────────────────────────────────────
def _catalog() -> str:
    lines = []
    for t in registry.REGISTRY.values():
        if t.name.startswith(PREFIX):
            continue
        props = ", ".join(t.parameters["properties"])
        lines.append(f"- {t.name}({props}) : {' '.join(t.description.split()[:7])}")
    return "\n".join(lines)


GEN_SYSTEM = """Tu fabriques un nouvel outil pour Marc, un assistant vocal en français. Réponds uniquement en JSON :
{"nom": "nom court", "description": "ce que fait l'outil, une phrase",
 "type": "composite" ou "python",
 "parametres": {"param": {"type": "string|number", "description": "..."}},
 "declencheurs": ["phrases que Patrick dira, avec {param} à la place de la valeur, ex: ouvre le projet {nom}"],
 "etapes": [{"outil": "nom d'un outil existant", "arguments": {"cle": "valeur ou {param}"}}],
 "code": "def run(param): ... return 'phrase courte en français'",
 "exemple": {"param": "valeur de test"}}
Règles :
- Préfère "composite" (enchaîner des outils existants) dès que c'est possible. Utilise "python" seulement pour du calcul
  pur (conversions, dates, texte) : seulement les modules math, datetime, re, json, random, statistics, string, textwrap,
  collections, itertools, decimal, fractions, calendar ; pas de fichiers, pas de réseau, pas de classes.
- Pour "composite", mets "etapes" (pas de "code"). Pour "python", mets "code" (pas d'"etapes") ; run() renvoie une phrase
  courte en français prête à être dite.
- N'invente jamais une valeur qui change (taux de change, prix) : prends-la en paramètre ou renonce.
- Les déclencheurs contiennent au moins deux mots fixes avant le premier {param}.
Outils existants (pour "composite") :
"""


def generate(description: str) -> dict:
    """Demande au modèle local un brouillon d'outil. Retourne {"spec": ..., "erreur": ...}."""
    try:
        raw = json.loads(bgllm.chat(
            [{"role": "system", "content": GEN_SYSTEM + _catalog()},
             {"role": "user", "content": f"Outil demandé par Patrick : {description}"}],
            fmt="json", num_predict=600, temperature=0.2))
    except Exception as e:
        return {"erreur": f"le modèle n'a pas répondu ({e})"}
    nom = slug(str(raw.get("nom") or description[:30]))
    spec = {"nom": nom, "description": str(raw.get("description") or description).strip(), "type": raw.get("type"),
            "parametres": {k: v for k, v in (raw.get("parametres") or {}).items() if isinstance(v, dict)},
            "declencheurs": [d for d in raw.get("declencheurs") or [] if isinstance(d, str)][:4],
            "demande": description, "actif": False}
    if spec["type"] == "python":
        spec["code"] = str(raw.get("code", ""))
        spec["exemple"] = raw.get("exemple") or {}
    else:
        spec["type"] = "composite"
        spec["etapes"] = [{"outil": s.get("outil"), "arguments": s.get("arguments") or {}}
                          for s in raw.get("etapes") or [] if isinstance(s, dict)]
    err = validate_spec(spec)
    if err:
        return {"erreur": err, "spec": spec}
    spec["declencheurs"] = [d for d in spec["declencheurs"] if _trigger_regex(d, spec["parametres"])]
    if spec["type"] == "python":                              # essai à blanc dans le bac à sable
        ex = {k: (spec.get("exemple") or {}).get(k, 1) for k in spec["parametres"]}
        spec["essai"] = run_python(spec["code"], _coerce({k: str(v) for k, v in ex.items()}, spec["parametres"]))
        if spec["essai"].startswith("Erreur"):
            return {"erreur": "l'essai a échoué : " + spec["essai"], "spec": spec}
    return {"spec": spec}
