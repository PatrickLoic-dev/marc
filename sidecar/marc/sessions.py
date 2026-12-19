"""Historique résumé : Marc résume ses conversations (avec le modèle local) pour s'en souvenir d'une session à l'autre.

Les résumés vivent dans data/summaries.json et sont injectés dans le prompt (les 3 plus récents). Les commandes banales
(volume, heure, ouvrir une appli…) ne sont pas résumées : seules comptent les vraies conversations et les actions
qui laissent une trace (rappel, souvenir, routine).
"""
import time

import httpx

from . import bgllm, config, memory

TRIVIAL_TOOLS = {"media_volume", "media_commande", "date_heure", "meteo", "lancer_application", "fermer_application",
                 "activer_fenetre", "fenetre_action", "lister_fenetres", "screenshot", "appuyer_touche", "lire_ecran",
                 "lire_texte_ecran", "cliquer_element", "cliquer_texte", "saisir_texte", "lister_disques",
                 "infos_systeme", "lister_dossier", "ouvrir_explorateur", "recherche_web", "ouvrir_url",
                 "spotify_chercher", "lister_rappels", "lister_souvenirs", "lister_routines", "brief", "bilan"}
IDLE_BEFORE_SUMMARY = 180      # secondes sans échange avant de résumer
MIN_NOTABLE = 2                # échanges notables minimum
FORCE_AT = 10                  # ou dès que 10 échanges notables s'accumulent

SYSTEM = (
    "Tu résumes des conversations entre Patrick et son assistant vocal Marc, pour que Marc s'en souvienne plus tard. "
    "Écris 1 à 3 phrases courtes, à la troisième personne (« Patrick a demandé… », « Ils ont décidé… »). "
    "Garde seulement ce qui servira plus tard : sujets abordés, décisions, tâches en cours, informations personnelles. "
    "Ignore les commandes banales. N'invente rien. Si rien ne mérite d'être retenu, réponds exactement : RIEN"
)


def notable(turns: list[dict]) -> list[dict]:
    out = []
    for e in turns:
        tools = set(e.get("tools") or [])
        if e.get("via") == "llm" and not tools:
            out.append(e)                          # vraie conversation
        elif tools - TRIVIAL_TOOLS:
            out.append(e)                          # action qui laisse une trace
    return out


def _clean(e: dict) -> bool:
    return not memory._REFUSE.search(e.get("text", "") + " " + e.get("reply", ""))   # jamais de secrets dans un résumé


def due(force: bool = False) -> bool:
    turns = memory.pending_turns()
    if not turns:
        return False
    nb = len(notable(turns))
    if force:
        return True
    idle = time.time() - max(e["ts"] for e in turns)
    return (nb >= MIN_NOTABLE and idle >= IDLE_BEFORE_SUMMARY) or nb >= FORCE_AT


def summarize(force: bool = False) -> str | None:
    """Résume les échanges en attente. Retourne le résumé (ou None s'il n'y avait rien à retenir / échec)."""
    turns = memory.pending_turns()
    if not turns:
        return None
    last_ts = max(e["ts"] for e in turns)
    keep = [e for e in notable(turns) if _clean(e)]
    if len(keep) < (1 if force else MIN_NOTABLE):
        memory.set_state("summarized_until", last_ts)          # rien à retenir : on ne les relit plus
        return None
    lines = []
    for e in keep[-30:]:
        lines.append(f"Patrick : {e['text']}")
        if e.get("reply"):
            lines.append(f"Marc : {e['reply'][:300]}")
    try:
        text = bgllm.chat([{"role": "system", "content": SYSTEM}, {"role": "user", "content": "\n".join(lines)}],
                          num_predict=160, urgent=force)
    except Exception as e:
        print(f"[sessions] résumé impossible : {e}", flush=True)
        return None                                            # on réessaiera plus tard (rien n'est marqué)
    memory.set_state("summarized_until", last_ts)
    if not text or text.upper().startswith("RIEN") or memory._REFUSE.search(text):
        return None
    memory.add_summary(text, keep[0]["ts"], last_ts)
    print(f"[sessions] résumé enregistré : {text!r}", flush=True)
    return text
