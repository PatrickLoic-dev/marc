"""Outils pour fabriquer d'autres outils (voir marc/custom.py pour le détail et les garde-fous)."""
import os
import threading

from .. import custom, memory
from . import tool


def _dire(trigger: str) -> str:
    """« ouvre le projet {nom} » -> « ouvre le projet, suivi du nom »"""
    import re
    return re.sub(r"\s*\{(\w+)\}", r", suivi de \1", trigger).strip()


def _decrire(spec: dict) -> str:
    if spec["type"] == "python":
        out = f"Il calcule avec un petit programme Python isolé. {spec['description']}"
        if spec.get("essai"):
            out += f" Essai à blanc : {spec['essai'][:120]}"
        return out
    from . import REGISTRY
    quoi = []
    for st in spec["etapes"]:
        tl = REGISTRY.get(st["outil"])
        quoi.append((tl.description.split(".")[0].lower() if tl else st["outil"])[:60])
    return f"{spec['description']} Il enchaîne : " + ", puis ".join(quoi) + "."


@tool("creer_outil",
      "Fabrique un nouvel outil à partir d'une description (enchaînement d'outils existants, ou petit calcul). "
      "L'outil reste un brouillon jusqu'à ce que Patrick l'active.",
      {"description": {"type": "string", "description": "Ce que l'outil doit faire, ex: convertir des euros en francs CFA"}},
      required=("description",),
      keywords=("crée un outil", "cree un outil", "fabrique un outil", "construis un outil", "nouvel outil",
                "ajoute un outil", "invente un outil"))
def creer_outil(description: str) -> str:
    def job():
        try:
            r = custom.generate(description)
            spec = r.get("spec")
            if r.get("erreur") or not spec:
                memory.push_notice(f"Je n'ai pas réussi à fabriquer cet outil : {r.get('erreur', 'raison inconnue')}. "
                                   f"Essaie de le décrire autrement, plus simplement.")
                return
            old = custom.load_spec(spec["nom"])
            if old and old.get("actif"):
                spec["nom"] = spec["nom"] + "_2"            # on n'écrase jamais un outil déjà activé
            custom.save_spec(spec)
            trig = f" Tu le lanceras en disant : {_dire(spec['declencheurs'][0])}." if spec.get("declencheurs") else ""
            memory.push_notice(f"L'outil {spec['nom'].removeprefix(custom.PREFIX).replace('_', ' ')} est prêt, "
                               f"en brouillon. {_decrire(spec)}{trig} Dis « montre l'outil » pour le lire, "
                               f"ou « active l'outil » pour l'utiliser.")
        except Exception as e:
            memory.push_notice(f"Erreur pendant la fabrication de l'outil : {e}")

    threading.Thread(target=job, name="marc-forge", daemon=True).start()
    return "Je m'en occupe. La fabrication prend une minute, je te préviens quand c'est prêt."


def _nom(a: dict) -> str:
    s = custom.find(a.get("nom", ""))
    return s["nom"].removeprefix(custom.PREFIX).replace("_", " ") if s else a.get("nom", "")


def _confirm_activer(a: dict) -> str | None:
    s = custom.find(a.get("nom", ""))
    if not s:
        return None
    if s["type"] == "python":
        return (f"L'outil {_nom(a)} exécute un petit programme que j'ai écrit. Tu as relu le code, et tu veux "
                f"l'activer ?")
    return f"Je mets en service l'outil {_nom(a)}. Tu confirmes ?"


@tool("activer_outil", "Active un outil personnalisé en brouillon (après validation par Patrick).",
      {"nom": {"type": "string", "description": "Nom de l'outil ; vide = le dernier brouillon"}},
      keywords=("active l'outil", "valide l'outil", "mets en service l'outil"), confirm=_confirm_activer)
def activer_outil(nom: str = "") -> str:
    spec = custom.find(nom) if nom else next((s for s in reversed(custom.all_specs()) if not s.get("actif")), None)
    if not spec:
        return "Je ne trouve pas cet outil."
    err = custom.register(spec)
    if err:
        return f"Je ne peux pas activer cet outil : {err}."
    spec["actif"] = True
    custom.save_spec(spec)
    trig = f" Dis : {_dire(spec['declencheurs'][0])}." if spec.get("declencheurs") else ""
    return f"L'outil {spec['nom'].removeprefix(custom.PREFIX).replace('_', ' ')} est activé.{trig}"


@tool("voir_outil", "Ouvre le fichier d'un outil personnalisé pour le relire (code ou étapes).",
      {"nom": {"type": "string", "description": "Nom de l'outil ; vide = le plus récent"}},
      keywords=("montre l'outil", "affiche l'outil", "ouvre l'outil", "lis le code de l'outil"))
def voir_outil(nom: str = "") -> str:
    spec = custom.find(nom) if nom else (custom.all_specs() or [None])[-1]
    if not spec:
        return "Je ne trouve pas cet outil."
    f = custom.dir_() / f"{spec['nom']}.{'py' if spec['type'] == 'python' else 'json'}"
    os.startfile(str(f))
    return f"J'ai ouvert le fichier de l'outil {spec['nom'].removeprefix(custom.PREFIX).replace('_', ' ')}."


@tool("lister_outils_perso", "Dit quels outils personnalisés existent (actifs ou en brouillon).", {},
      keywords=("mes outils", "outils perso", "outils personnalisés", "outils personnalises"))
def lister_outils_perso() -> str:
    specs = custom.all_specs()
    if not specs:
        return "Je n'ai fabriqué aucun outil pour l'instant."
    n = lambda s: s["nom"].removeprefix(custom.PREFIX).replace("_", " ")
    actifs = [n(s) for s in specs if s.get("actif")]
    brouillons = [n(s) for s in specs if not s.get("actif")]
    out = []
    if actifs:
        out.append("Actifs : " + ", ".join(actifs))
    if brouillons:
        out.append("En brouillon : " + ", ".join(brouillons))
    return ". ".join(out) + "."


@tool("supprimer_outil", "Supprime un outil personnalisé.",
      {"nom": {"type": "string", "description": "Nom de l'outil"}}, required=("nom",),
      keywords=("supprime l'outil", "efface l'outil", "retire l'outil"),
      confirm=lambda a: f"Je supprime l'outil {_nom(a)}. Tu confirmes ?")
def supprimer_outil(nom: str) -> str:
    s = custom.find(nom)
    if not s:
        return "Je ne trouve pas cet outil."
    custom.delete_spec(s["nom"])
    return f"L'outil {s['nom'].removeprefix(custom.PREFIX).replace('_', ' ')} est supprimé."
