"""Mémoire, rappels, routines apprises, brief du matin et bilan d'auto-amélioration."""
import datetime
import inspect
import re
import time
from collections import Counter

from .. import config, memory
from . import REGISTRY, needs_confirmation, norm, tool

_JOURS = ["lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche"]


# ── faits ───────────────────────────────────────────────────────────────────
@tool("memoriser", "Retient durablement une information sur Patrick (préférence, fait, habitude, personne).",
      {"fait": {"type": "string", "description": "L'information à retenir, en une phrase"}}, required=("fait",),
      keywords=("souviens-toi", "souviens toi", "retiens que", "retiens ça", "mémorise", "memorise", "n'oublie pas que",
                "rappelle-toi", "rappelle toi"))
def memoriser(fait: str) -> str:
    r = memory.add_fact(fait)
    if r == "refus":
        return "Je ne garde pas de mots de passe, codes ou clés. Mets-les dans un gestionnaire de mots de passe."
    return "Je le savais déjà." if r == "existe" else "C'est noté, je m'en souviendrai."


@tool("oublier", "Oublie une information mémorisée (par mots-clés).",
      {"sujet": {"type": "string", "description": "Mots-clés du souvenir à effacer"}}, required=("sujet",),
      keywords=("oublie que", "oublie ça", "oublie ce que", "efface le souvenir", "supprime le souvenir"),
      confirm=lambda a: f"J'efface ce que je sais sur {a.get('sujet', '')}. Tu confirmes ?")
def oublier(sujet: str) -> str:
    n = memory.forget(sujet)
    return f"J'ai oublié {n} souvenir{'s' if n > 1 else ''}." if n else "Je n'ai rien trouvé là-dessus."


@tool("lister_souvenirs", "Dit ce que Marc a retenu sur Patrick.", {},
      keywords=("que sais-tu de moi", "que sais tu de moi", "qu'est-ce que tu sais de moi", "tes souvenirs",
                "ce que tu sais sur moi", "que retiens-tu"))
def lister_souvenirs() -> str:
    fs = memory.facts()
    if not fs:
        return "Je ne sais encore rien de précis. Dis-moi « souviens-toi que… »."
    return f"Je sais {len(fs)} choses : " + " ; ".join(fs[-6:]) + ("." if len(fs) <= 6 else f", et {len(fs) - 6} autres.")


# ── rappels ─────────────────────────────────────────────────────────────────
def _num(s: str) -> int | None:
    from ..fastasr import numbers_to_digits
    m = re.search(r"\d+", numbers_to_digits(norm(s)))
    return int(m.group()) if m else None


def parse_when(texte: str, now: datetime.datetime | None = None) -> datetime.datetime | None:
    """« dans dix minutes », « à 15h30 », « demain à 8 heures », « ce soir »… -> date précise (ou None)."""
    now = now or datetime.datetime.now()
    t = norm(texte)
    from ..fastasr import numbers_to_digits
    t = numbers_to_digits(t)
    if "demi-heure" in t or "demi heure" in t:
        return now + datetime.timedelta(minutes=30)
    m = re.search(r"dans (?:une?|\d+)\s*(seconde|minute|min|heure|h|jour)s?(?: et demie?| et quart)?", t)
    if m:
        n_match = re.search(r"dans (\d+)", t)
        n = int(n_match.group(1)) if n_match else 1
        unit = m.group(1)
        delta = {"seconde": "seconds", "minute": "minutes", "min": "minutes", "heure": "hours", "h": "hours",
                 "jour": "days"}[unit]
        when = now + datetime.timedelta(**{delta: n})
        if "et demi" in t:
            when += datetime.timedelta(minutes=30)
        elif "et quart" in t:
            when += datetime.timedelta(minutes=15)
        return when
    day = now.date()
    if re.search(r"\bdemain\b", t):
        day += datetime.timedelta(days=1)
    elif re.search(r"apres[- ]demain", t):
        day += datetime.timedelta(days=2)
    for i, j in enumerate(_JOURS):
        if re.search(rf"\b{norm(j)}\b", t):
            delta_days = (i - now.weekday()) % 7 or 7
            day = now.date() + datetime.timedelta(days=delta_days)
    m = re.search(r"\b(\d{1,2})\s*(?:h|heures?|:)\s*(\d{2})?", t)
    if m:
        h, mi = int(m.group(1)), int(m.group(2) or 0)
        if h > 23 or mi > 59:
            return None
        when = datetime.datetime.combine(day, datetime.time(h, mi))
        if when <= now and day == now.date():
            if h < 12 and re.search(r"\b(soir|apres-midi)\b", t):
                when += datetime.timedelta(hours=12)
            else:
                when += datetime.timedelta(days=1)
        elif re.search(r"\b(soir|apres[- ]midi)\b", t) and h < 12:
            when += datetime.timedelta(hours=12)
        return when
    for word, hour in (("ce soir", 19), ("ce matin", 9), ("demain matin", 8), ("midi", 12), ("ce midi", 12)):
        if word in t:
            when = datetime.datetime.combine(day, datetime.time(hour, 0))
            return when if when > now else when + datetime.timedelta(days=1)
    return None


def _split_rappel(texte: str) -> tuple[str, str]:
    """« dans 10 minutes d'appeler Paul » ou « d'appeler Paul dans 10 minutes » -> (quand, message)."""
    t = texte.strip()
    when_re = r"(dans .+?|a \d{1,2}\s*(?:h|heures?|:)\s*\d{0,2}.*?|à \d{1,2}\s*(?:h|heures?|:)\s*\d{0,2}.*?|demain.*?|ce soir|ce matin|ce midi)"
    m = re.match(rf"^{when_re}\s+(?:de |d'|que |qu'|pour |:)\s*(.+)$", t, re.I)
    if m:
        return m.group(1), m.group(2)
    m = re.match(rf"^(?:de |d'|que |qu')\s*(.+?)\s+{when_re}$", t, re.I)
    if m:
        return m.group(2), m.group(1)
    return "", t


@tool("creer_rappel", "Programme un rappel ou un minuteur : Marc préviendra Patrick à voix haute à l'heure dite.",
      {"quand": {"type": "string", "description": "Ex: dans 10 minutes, à 15h30, demain à 8h, ce soir"},
       "message": {"type": "string", "description": "De quoi rappeler, ex: appeler Paul"},
       "texte": {"type": "string", "description": "Phrase complète (alternative à quand + message)"}},
      keywords=("rappelle-moi", "rappelle moi", "rappel", "minuteur", "timer", "préviens-moi", "previens-moi",
                "réveille-moi", "reveille-moi"))
def creer_rappel(quand: str = "", message: str = "", texte: str = "") -> str:
    if texte and not (quand and message):
        quand2, message2 = _split_rappel(texte)
        quand, message = quand or quand2, message or message2
    when = parse_when(quand) if quand else None
    if when is None and texte:
        when = parse_when(texte)
    if when is None:
        return "Dis-moi quand : par exemple dans dix minutes, ou à quinze heures trente."
    message = (message or "Ton rappel").strip().rstrip(".")
    memory.add_reminder(when.timestamp(), message)
    delta = when - datetime.datetime.now()
    mins = int(delta.total_seconds() // 60)
    if mins < 1:
        quand_txt = "dans moins d'une minute"
    elif mins < 90:
        quand_txt = f"dans {mins} minutes"
    else:
        quand_txt = f"à {when.hour} heures {when.minute:02d}" if when.date() == datetime.date.today() else \
            f"{_JOURS[when.weekday()]} à {when.hour} heures {when.minute:02d}"
    return f"C'est noté, je te préviens {quand_txt}."


@tool("lister_rappels", "Dit les rappels et minuteurs en attente.", {},
      keywords=("mes rappels", "quels rappels", "rappels prévus", "rappels prevus", "mes minuteurs"))
def lister_rappels() -> str:
    rs = memory.reminders()
    if not rs:
        return "Tu n'as aucun rappel en attente."
    out = []
    for r in rs[:4]:
        d = datetime.datetime.fromtimestamp(r["due"])
        out.append(f"{r['message']} à {d.hour} heures {d.minute:02d}")
    return f"{len(rs)} rappel{'s' if len(rs) > 1 else ''} : " + " ; ".join(out) + "."


@tool("annuler_rappels", "Annule tous les rappels et minuteurs en attente.", {},
      keywords=("annule les rappels", "annule mes rappels", "supprime les rappels", "efface les rappels",
                "annule le minuteur"),
      confirm=lambda a: "J'annule tous tes rappels. Tu confirmes ?")
def annuler_rappels() -> str:
    n = memory.clear_reminders()
    return f"J'ai annulé {n} rappel{'s' if n > 1 else ''}." if n else "Il n'y avait aucun rappel."


# ── routines apprises ───────────────────────────────────────────────────────
def _steps_calls(steps: list[str]):
    from .. import intents
    calls, inconnus = [], []
    for st in steps:
        c = intents.match(st, routines=False) or (intents.match("ouvre " + st, routines=False) if len(st.split()) <= 2 else None)
        if c:
            calls.extend(c)
        else:
            inconnus.append(st)
    return calls, inconnus


@tool("creer_routine",
      "Apprend une routine : une phrase déclencheur qui enchaîne plusieurs commandes (ex: « mode travail » ouvre vscode puis spotify).",
      {"nom": {"type": "string", "description": "Phrase déclencheur, ex: mode travail"},
       "etapes": {"type": "string", "description": "Commandes séparées par des virgules ou « puis »"}},
      required=("nom", "etapes"),
      keywords=("apprends la routine", "crée une routine", "cree une routine", "nouvelle routine", "enregistre la routine",
                "quand je dis"))
def creer_routine(nom: str, etapes: str) -> str:
    steps = [s.strip() for s in re.split(r",|;|\bpuis\b|\bensuite\b|\bet puis\b|\bet\b", etapes) if s.strip()]
    if not steps:
        return "Dis-moi les étapes : par exemple ouvre vscode, ouvre spotify."
    calls, inconnus = _steps_calls(steps)
    if inconnus:
        return f"Je ne sais pas encore faire : {inconnus[0]}. Reformule cette étape."
    risques = [c.name for c in calls if needs_confirmation(c.name, c.arguments)]
    if risques:
        return "Une routine ne peut pas contenir d'action risquée comme fermer ou supprimer."
    memory.save_routine(nom, steps)
    return f"Routine {nom} enregistrée, {len(steps)} étapes. Dis simplement « {nom} » pour la lancer."


@tool("lancer_routine", "Exécute une routine apprise.",
      {"nom": {"type": "string"}}, required=("nom",), keywords=("lance la routine",))
def lancer_routine(nom: str) -> str:
    steps = memory.routines().get(norm(nom).strip())
    if not steps:
        return f"Je ne connais pas la routine {nom}."
    calls, _ = _steps_calls(steps)
    faits = 0
    for c in calls:
        tl = REGISTRY.get(c.name)
        if tl is None or needs_confirmation(c.name, c.arguments):    # jamais d'action risquée sans confirmation
            continue
        params = inspect.signature(tl.func).parameters
        try:
            tl.func(**{k: v for k, v in c.arguments.items() if k in params})
            faits += 1
            time.sleep(0.8)                                           # laisse l'appli s'ouvrir avant la suivante
        except Exception:
            pass
    return f"Routine {nom} lancée, {faits} étapes."


@tool("supprimer_routine", "Supprime une routine apprise.", {"nom": {"type": "string"}}, required=("nom",),
      keywords=("supprime la routine", "oublie la routine"),
      confirm=lambda a: f"Je supprime la routine {a.get('nom', '')}. Tu confirmes ?")
def supprimer_routine(nom: str) -> str:
    return f"Routine {nom} supprimée." if memory.delete_routine(nom) else f"Je ne connais pas la routine {nom}."


@tool("lister_routines", "Dit les routines que Marc a apprises.", {},
      keywords=("mes routines", "quelles routines", "routines apprises"))
def lister_routines() -> str:
    r = memory.routines()
    return ("Mes routines : " + ", ".join(r) + ".") if r else "Je n'ai encore appris aucune routine."


# ── brief ───────────────────────────────────────────────────────────────────
def compose_brief(avec_salut: bool = True) -> str:
    from . import system
    n = datetime.datetime.now()
    parts = []
    if avec_salut:
        parts.append("Bonjour Patrick." if n.hour < 18 else "Bonsoir Patrick.")
    parts.append(f"Nous sommes {_JOURS[n.weekday()]} {n.day}.")
    try:
        m = system.meteo(config.CITY)
        parts.append(m.split(", humidité")[0].replace("À ", "À ", 1) + ".")
    except Exception:
        pass
    props = memory.proposals()
    if props:
        parts.append(f"La revue de cette nuit a produit {len(props)} proposition{'s' if len(props) > 1 else ''} "
                     f"d'amélioration. Dis « lis les propositions » quand tu veux.")
    rs = [r for r in memory.reminders() if r["due"] - time.time() < 86400]
    if rs:
        d = datetime.datetime.fromtimestamp(rs[0]["due"])
        parts.append(f"Tu as {len(rs)} rappel{'s' if len(rs) > 1 else ''} aujourd'hui, le premier à {d.hour} heures {d.minute:02d} : {rs[0]['message']}.")
    return " ".join(parts)


@tool("brief", "Fait le point : date, météo et rappels du jour.", {},
      keywords=("fais-moi le point", "fais moi le point", "brief", "résumé de ma journée", "resume de ma journee",
                "ma journée", "ma journee", "le point sur"))
def brief() -> str:
    return compose_brief(avec_salut=False)


# ── bilan : Marc analyse son propre journal ─────────────────────────────────
@tool("bilan", "Marc analyse ses propres échecs de la semaine et propose comment s'améliorer.", {},
      keywords=("fais ton bilan", "ton bilan", "comment t'améliorer", "comment t'ameliorer", "bilan de la semaine",
                "tes erreurs", "auto-amélioration", "auto amelioration"))
def bilan() -> str:
    j = memory.journal(7)
    turns = [e for e in j if e.get("kind") == "turn"]
    if len(turns) < 3:
        return "Je n'ai pas encore assez d'historique pour faire un bilan utile."
    instant = [e for e in turns if e.get("via") == "intent"]
    llm_turns = [e for e in turns if e.get("via") == "llm"]
    ratees = [e for e in llm_turns if e.get("offered") and not e.get("tools")]       # action demandée, outil non appelé
    corrigees = [e for e in turns if e.get("corrected")]
    erreurs = [e for e in turns if not e.get("ok", True)]
    ignorees = [e for e in j if e.get("kind") == "ignored" and len(e.get("text", "")) > 6]
    lents = sorted((e for e in turns if e.get("ms")), key=lambda e: -e["ms"])[:3]
    moy = sum(e["ms"] for e in instant if e.get("ms")) / max(1, len([e for e in instant if e.get("ms")]))

    lignes = ["# Bilan de Marc (7 derniers jours)", "",
              f"- {len(turns)} demandes : {len(instant)} traitées instantanément par règles, {len(llm_turns)} par le modèle.",
              f"- Latence moyenne des ordres instantanés : {moy / 1000:.1f} s.",
              f"- Corrections de Patrick (« non, pas ça ») : {len(corrigees)}.",
              f"- Erreurs techniques : {len(erreurs)}.",
              f"- Phrases entendues mais ignorées (pas de « Marc ») : {len(ignorees)}.", ""]
    if ratees:
        lignes += ["## Demandes d'action que je n'ai pas su exécuter", ""]
        lignes += [f"- « {t} » ({n}×)" for t, n in Counter(e["text"] for e in ratees).most_common(8)]
        lignes += ["", "→ À transformer en règles dans `intents.py` (ou à enseigner comme routine)."]
    if corrigees:
        lignes += ["", "## Actions corrigées par Patrick", ""]
        lignes += [f"- « {e['text']} » → {', '.join(e.get('tools') or ['réponse du modèle'])}" for e in corrigees[:8]]
    if lents:
        lignes += ["", "## Demandes les plus lentes", ""]
        lignes += [f"- « {e['text'][:60]} » : {e['ms'] / 1000:.1f} s" for e in lents]
    learned = memory.learned_corrections()
    if learned:
        lignes += ["", "## Confusions de reconnaissance déjà apprises", ""]
        lignes += [f"- « {a} » corrigé en « {b} »" for a, b in learned.items()]
    (memory.DATA / "ameliorations.md").write_text("\n".join(lignes) + "\n", encoding="utf-8")

    phrase = f"Sur {len(turns)} demandes, {len(instant)} étaient instantanées."
    if ratees:
        phrase += f" Je n'ai pas su exécuter {len(ratees)} demande{'s' if len(ratees) > 1 else ''} d'action."
    if corrigees:
        phrase += f" Tu m'as corrigé {len(corrigees)} fois."
    phrase += " Le détail est dans le fichier améliorations."
    return phrase


# ── historique entre les sessions ───────────────────────────────────────────
@tool("historique", "Rappelle de quoi Patrick et Marc ont parlé récemment (résumés des conversations passées).", {},
      keywords=("de quoi on a parlé", "de quoi a-t-on parlé", "qu'est-ce qu'on s'est dit", "résume notre conversation",
                "resume notre conversation", "où en étions-nous", "ou en etions-nous", "notre dernière conversation",
                "notre derniere conversation", "hier on a"))
def historique() -> str:
    from .. import sessions
    if sessions.memory.pending_turns():
        sessions.summarize(force=True)               # inclut la conversation en cours
    rs = memory.summaries()[-3:]
    if not rs:
        return "On n'a pas encore de conversation à résumer."
    return " ".join(f"{memory.when_label(r['to']).capitalize()} : {r['text']}" for r in rs)


@tool("effacer_historique", "Efface les résumés des conversations passées.", {},
      keywords=("efface l'historique", "efface notre historique", "oublie nos conversations", "supprime l'historique"),
      confirm=lambda a: "J'efface le résumé de toutes nos conversations. Tu confirmes ?")
def effacer_historique() -> str:
    n = memory.clear_summaries()
    return f"J'ai effacé {n} résumé{'s' if n > 1 else ''}." if n else "Il n'y avait rien à effacer."


# ── revue nocturne : propositions à valider ─────────────────────────────────
@tool("lire_propositions", "Lit les propositions d'amélioration issues de la revue nocturne.", {},
      keywords=("propositions", "proposition d'amélioration"))
def lire_propositions() -> str:
    from .. import review
    ps = memory.proposals()
    if not ps:
        return "Je n'ai aucune proposition en attente."
    parts = [review.describe(p) for p in ps[:3]]
    reste = f" Et {len(ps) - 3} autres." if len(ps) > 3 else ""
    return (f"J'ai {len(ps)} proposition{'s' if len(ps) > 1 else ''} : " + " ; ".join(parts) +
            f".{reste} Dis « applique les propositions » pour les valider.")


@tool("appliquer_propositions", "Valide les propositions de la revue : ces phrases deviennent des commandes que Marc comprend.",
      {}, keywords=("applique les propositions", "accepte les propositions", "valide les propositions"),
      confirm=lambda a: (f"J'apprends {len(memory.proposals())} nouvelle(s) commande(s). Tu confirmes ?"
                         if memory.proposals() else None))
def appliquer_propositions() -> str:
    n = memory.accept_proposals()
    return (f"C'est fait, j'ai appris {n} nouvelle{'s' if n > 1 else ''} commande{'s' if n > 1 else ''}."
            if n else "Je n'ai aucune proposition à appliquer.")


@tool("refuser_propositions", "Rejette les propositions de la revue sans rien apprendre.", {},
      keywords=("refuse les propositions", "rejette les propositions", "ignore les propositions"))
def refuser_propositions() -> str:
    n = len(memory.proposals())
    memory.save_proposals([])
    return f"J'ai écarté {n} proposition{'s' if n > 1 else ''}." if n else "Il n'y avait aucune proposition."


@tool("revue_nocturne", "Lance maintenant la revue des échecs récents (normalement faite la nuit).", {},
      keywords=("fais ta revue", "lance la revue", "revue nocturne"))
def revue_nocturne() -> str:
    import threading
    from .. import review

    def job():
        try:
            r = review.run()
            print(f"[revue] terminée : {r}", flush=True)
        except Exception as e:
            print(f"[revue] erreur : {e}", flush=True)

    threading.Thread(target=job, name="marc-review", daemon=True).start()     # le modèle local met 20 à 60 s
    return "Je lance la revue en arrière-plan. Dis-moi « lis les propositions » dans une minute."
