"""Commandes évidentes reconnues par règles, sans passer par le modèle.

Un 3B local oublie souvent d'appeler l'outil (et affirme « Volume à 100 % » sans rien faire).
Pour les ordres simples, on déclenche donc l'outil directement : instantané et fiable.
Le LLM ne sert plus qu'aux demandes ouvertes ou ambiguës.
"""
import re

from . import fastasr, llm
from . import tools as registry
from .tools import norm


def _num(t: str) -> int | None:
    m = re.search(r"(\d{1,3})\s*(?:%|pour ?cent|pourcent)?", t)
    return min(100, int(m.group(1))) if m else None


def _city(text: str) -> str:
    m = re.search(r"\b(?:à|a|de|pour|sur|en)\s+([A-ZÉÈÀ][\w'\-éèêàç]+(?:\s+[A-ZÉÈÀ][\w'\-éèêàç]+)?)", text)
    return m.group(1) if m else "Douala"


_VOCAB = ["monte", "baisse", "volume", "pause", "suivant", "precedent", "recommence", "rejoue", "relance",
          "ouvre", "lance", "ferme", "quitte", "heure", "meteo", "musique", "chanson", "piste", "spotify"]


_NO_FIX = {"passe", "passer", "pause", "lance", "ouvre", "ferme", "monte", "baisse"}


def _fix(t: str, learn: bool = False) -> str:
    """Corrige les confusions de reconnaissance (montre→monte, baisse-ou→baisse…) sur le vocabulaire des ordres.

    Les confusions déjà vues deux fois sont mémorisées (data/corrections.json) et appliquées en premier :
    Marc s'adapte ainsi à la prononciation de Patrick."""
    import difflib
    from . import memory
    learned = memory.learned_corrections()

    def repl(m: re.Match) -> str:
        w = m.group(0)
        if w in learned:
            return learned[w]
        if len(w) < 4 or w in _VOCAB or w in _NO_FIX:
            return w
        close = difflib.get_close_matches(w, _VOCAB, n=1, cutoff=0.85)
        if close and learn:
            memory.note_correction(w, close[0])
        return close[0] if close else w

    return re.sub(r"[\w']+", repl, t)


def _app(name: str) -> str | None:
    """Nom d'appli le plus proche de ce que Whisper a entendu (« crome » → chrome)."""
    import difflib
    from .tools.system import APP_MAP
    name = name.strip(" .!?")
    if not name:
        return None
    m = difflib.get_close_matches(name, list(APP_MAP), n=1, cutoff=0.6)
    return m[0] if m else None


def match(text: str, routines: bool = True, learn: bool = False) -> list[llm.ToolCall] | None:
    from . import memory
    nt = norm(text)
    t = f" {_fix(fastasr.numbers_to_digits(nt), learn)} "
    C = llm.ToolCall

    def orig(m: re.Match, g: int = 1) -> str:           # même texte avec accents et casse (norm garde les longueurs)
        return text[m.start(g):m.end(g)].strip(" .,;!?")

    # Routines apprises : « mode travail »
    if routines:
        for trig in memory.routines():
            if re.search(rf"\b{re.escape(trig)}\b", nt):
                return [C("lancer_routine", {"nom": trig})]

    # Commandes apprises après une revue nocturne (phrase validée -> outil)
    if routines:
        lc = memory.learned_commands().get(nt.strip(" .!?,;"))
        if lc and lc.get("tool") in registry.REGISTRY:
            return [C(lc["tool"], dict(lc.get("args") or {}))]

    # Voix de Marc
    if re.search(r"\b(change|changer|mets?|prends?|utilise)\b.*\bvoix\b|\bautre voix\b|\bvoix (de|d')\s*(femme|homme)\b", nt):
        v = re.search(r"\b(femme|homme|tom|siwis)\b", nt)
        return [C("changer_voix", {"voix": v.group(1) if v else ""})]

    # Outils personnalisés : déclencheurs des outils activés, puis fabrication / gestion
    if routines:
        from . import custom
        hit = custom.match_trigger(text)
        if hit:
            return [C(hit[0], hit[1])]
    m = re.match(r"\s*(?:cree|fabrique|construis|invente|ajoute|fais)(?:[ -]*moi)?\s+un\s+(?:nouvel\s+)?outil\s*(?:qui|pour|de|d'|:|,)?\s*(.+)", nt)
    if m:
        return [C("creer_outil", {"description": orig(m)})]
    m = re.match(r"\s*(?:active|valide|mets en service)\s+l'outil\s*(.*)", nt)
    if m:
        return [C("activer_outil", {"nom": orig(m)})]
    m = re.match(r"\s*(?:montre|affiche|ouvre|lis)(?:[ -]*moi)?\s+(?:le code de )?l'outil\s*(.*)", nt)
    if m:
        return [C("voir_outil", {"nom": orig(m)})]
    m = re.match(r"\s*(?:supprime|efface|retire)\s+l'outil\s+(.+)", nt)
    if m:
        return [C("supprimer_outil", {"nom": orig(m)})]
    if re.search(r"\bmes outils\b|\boutils (perso|personnalises)\b", nt):
        return [C("lister_outils_perso", {})]

    # Revue nocturne et propositions
    if re.search(r"\b(lis|dis|quelles?|donne)\b.*\bpropositions?\b|\bpropositions? d'amelioration", nt):
        return [C("lire_propositions", {})]
    if re.search(r"\b(accepte|applique|valide)\b.*\bpropositions?\b", nt):
        return [C("appliquer_propositions", {})]
    if re.search(r"\b(refuse|rejette|ignore|supprime|efface)\b.*\bpropositions?\b", nt):
        return [C("refuser_propositions", {})]
    if re.search(r"\b(fais|lance)\b.*\brevue\b|\brevue nocturne\b", nt):
        return [C("revue_nocturne", {})]

    # Mémoire
    m = re.match(r"\s*(?:souviens[ -]*toi|retiens|memorise|rappelle[ -]*toi|n'oublie pas)\s+(?:que |qu'|de |d')?(.+)", nt)
    if m:
        return [C("memoriser", {"fait": orig(m)})]
    if re.search(r"\b(que sais[ -]*tu|qu'est[ -]*ce que tu sais|ce que tu sais|que retiens[ -]*tu)\b.*\b(moi|de moi|sur moi)\b|\btes souvenirs\b", nt):
        return [C("lister_souvenirs", {})]
    if re.match(r"\s*(supprime|oublie|efface)\s+la routine\b", nt):
        m = re.match(r"\s*\w+\s+la routine\s+(.+)", nt)
        return [C("supprimer_routine", {"nom": orig(m)})]
    m = re.match(r"\s*oublie\s+(?:que |qu'|ce que |tout sur |ce que je t'ai dit sur )?(.+)", nt)
    if m:
        return [C("oublier", {"sujet": orig(m)})]

    # Rappels et minuteurs
    m = re.match(r"\s*(?:mets|lance|programme|demarre)\s+(?:moi\s+)?un\s+(?:minuteur|timer|compte a rebours)\s+(?:de|pour)\s+(.+)", nt)
    if m:
        return [C("creer_rappel", {"quand": "dans " + fastasr.numbers_to_digits(orig(m).lower()), "message": "Le minuteur est terminé"})]
    m = re.match(r"\s*(?:rappelle[ -]*moi|previens[ -]*moi|reveille[ -]*moi)\s+(.+)", nt)
    if m:
        return [C("creer_rappel", {"texte": orig(m)})]
    if re.search(r"\b(annule|supprime|efface)\b.*\b(rappels?|minuteurs?)\b", nt):
        return [C("annuler_rappels", {})]
    if re.search(r"\b(mes|quels?|quelles?) (rappels?|minuteurs?)\b", nt):
        return [C("lister_rappels", {})]

    # Routines : « apprends la routine mode travail : ouvre vscode, ouvre spotify »
    m = re.match(r"\s*(?:apprends|cree|enregistre|ajoute)(?:[ -]*moi)?\s+(?:la |une )?(?:nouvelle )?routine\s+(.+?)\s*(?::|,|qui |pour |avec )\s*(.+)", nt)
    if not m:
        m = re.match(r"\s*quand je dis\s+(.+?)\s*(?::|,)\s*(?:tu |marc )?(?:fais |lance |execute )?(.+)", nt)
    if m:
        return [C("creer_routine", {"nom": orig(m, 1), "etapes": orig(m, 2)})]
    if re.search(r"\b(mes|quelles?) routines\b|\broutines apprises\b", nt):
        return [C("lister_routines", {})]

    # Historique entre les sessions
    if re.search(r"\b(efface|supprime|oublie)\b.*\b(historique|nos conversations)\b", nt):
        return [C("effacer_historique", {})]
    if re.search(r"de quoi (a[- ]t[- ]on|on a|avons[- ]nous) parle|resume (notre|la) (derniere )?conversation|"
                 r"qu'est[ -]*ce qu'on s'est dit|ou en etions[ -]*nous|notre derniere conversation", nt):
        return [C("historique", {})]

    # Brief et bilan
    if re.search(r"\bfais[ -]*moi le point\b|\bbrief\b|\bresume de ma journee\b|\bma journee\b", nt):
        return [C("brief", {})]
    if re.search(r"\b(fais )?ton bilan\b|\bcomment (peux|pourrais)[ -]*tu (t')?ameliorer\b|\bauto[ -]*amelioration\b", nt):
        return [C("bilan", {})]

    # Relancer / recommencer la chanson en cours (Spotify, YouTube… : touche « précédent » = retour au début)
    if re.search(r"\b(recommence|rejoue|relance|redemarre|reprends depuis le debut)\b.*\b(chanson|piste|musique|morceau|titre)\b", t):
        return [C("media_commande", {"commande": "restart"})]

    # Spotify : « mets/joue X sur Spotify »
    m = re.search(r"\b(?:joue|mets?|lance|ecoute|cherche)\s+(.+?)\s+sur\s+spotify\b", t)
    if m:
        return [C("spotify_chercher", {"requete": m.group(1)})]

    # Dictée : « écris bonjour à tous » (on garde la casse d'origine)
    m = re.match(r"\s*(?:[ée]cris|tape|saisis|dicte)\s+(.+?)\s*$", text, re.I)
    if m:
        return [C("saisir_texte", {"texte": m.group(1)})]

    # Fenêtres et écran
    if re.search(r"\b(fenetres?|applications?|applis?|programmes?)\b.*\bouvert\w*|\bqu'est[- ]ce qui est ouvert|\bquelles? (fenetres|applications|applis)\b", t):
        return [C("lister_fenetres", {})]
    m = re.match(r"\s*(?:passe|bascule|va|reviens|retourne|affiche|montre(?:-moi)?)\s+(?:sur|a|vers)\s+(?:l'application |l'appli |la fenetre |le |la |mon |ma )?(.+?)\s*$", t)
    if m and not re.search(r"\.(com|fr|org|net|io)\b", m.group(1)):
        return [C("activer_fenetre", {"nom": m.group(1)})]
    m = re.match(r"\s*(minimise|reduis|maximise|agrandis|restaure)\s*(?:la fenetre|cette fenetre|l'ecran|le|la|mon|ma|l')?\s*(.*?)\s*$", t)
    if m and not m.group(2).startswith(("volume", "son")):
        return [C("fenetre_action", {"action": m.group(1), "nom": m.group(2)})]
    if re.search(r"\bferme (cette|la) fenetre\b", t):
        return [C("fenetre_action", {"action": "fermer"})]
    m = re.match(r"\s*(?:clique|cliquer|appuie|appuyer|choisis|selectionne)\s+(?:sur\s+)?(?:le bouton |l'onglet |le lien |le menu |l'|le |la |les )?(.+?)\s*$", t)
    if m and not re.match(r"(entree|echap|tab\b|espace|haut|bas|gauche|droite|ctrl|control|texte |mot |phrase )", m.group(1)):
        return [C("cliquer_element", {"element": m.group(1)})]
    m = re.match(r"\s*appuie sur (?:la touche )?(entree|echap\w*|tab\w*|espace|haut|bas|gauche|droite|ctrl \w|control \w)\s*$", t)
    if m:
        return [C("appuyer_touche", {"touche": m.group(1).replace(" ", "+") if m.group(1).startswith(("ctrl", "control")) else m.group(1)})]
    m = re.match(r"\s*clique\s+sur\s+(?:le texte|le mot|la phrase)\s+(.+?)\s*$", t)
    if m:
        return [C("cliquer_texte", {"texte": m.group(1)})]
    if re.search(r"\b(lis|lire|lit)\b.*\b(ecran|fenetre|page|texte)\b|\bqu'est[ -]*ce qui est ecrit|\bque dit (l'ecran|cette page|la page|la fenetre)|\btexte (a|de|sur) l'ecran", t):
        return [C("lire_texte_ecran", {})]
    if re.search(r"(que vois[ -]*tu|qu'est[ -]*ce que tu vois|(decris|lis|regarde)\b.*\b(ecran|fenetre|page)|(qu'y a[- ]t[- ]il|qu'est[- ]ce qu'il y a|ce qu'il y a) .*\b(ecran|fenetre|page))", t):
        return [C("lire_ecran", {})]

    # Ouvrir / fermer une application (nom approché)
    m = re.match(r"\s*(ouvre|lance|demarre|ferme|quitte)\s+(?:l'application |l'appli |le |la |les |mon |ma )?(.+?)\s*$", t)
    if m:
        app = _app(m.group(2))
        if app:
            if m.group(1) in ("ferme", "quitte"):
                return [C("fermer_application", {"nom_processus": app})]
            return [C("lancer_application", {"application": app})]

    # Volume (Whisper entend souvent « montre » pour « monte »)
    if re.search(r"\b(volume|volumes|son|sons)\b", t):
        n = _num(t)
        if re.search(r"\b(coupe|muet|mute|silence)\b", t):
            return [C("media_volume", {"action": "muet"})]
        if n is not None:
            return [C("media_volume", {"niveau": n})]
        if re.search(r"\b(max|maximum|fond|plein|remets?|retablis\w*|remettre|normal)\b", t):
            return [C("media_volume", {"niveau": 100})]
        if re.search(r"\b(mont\w*|augment\w*|hausse|plus fort)\b", t):
            return [C("media_volume", {"action": "monter"})]
        if re.search(r"\b(baiss\w*|diminu\w*|reduis\w*|moins fort)\b", t):
            return [C("media_volume", {"action": "baisser"})]

    if re.search(r"\b(heure|quel jour|quelle date|la date)\b", t):
        return [C("date_heure", {})]

    if re.search(r"\b(meteo|quel temps|temperature|pleuvoir)\b", t):
        return [C("meteo", {"ville": _city(text)})]

    if re.search(r"\bpause\b", t):
        return [C("media_commande", {"commande": "play_pause"})]
    if re.search(r"\b(piste|chanson|morceau|musique|titre) suivant\w*|\bsuivant\b|\bprochain\w* (piste|chanson|morceau)", t):
        return [C("media_commande", {"commande": "suivant"})]
    if re.search(r"\bprecedent\w*", t):
        return [C("media_commande", {"commande": "precedent"})]
    if re.search(r"\b(reprends|relance|remets|joue)\b.*\b(musique|lecture|video)\b", t):
        return [C("media_commande", {"commande": "play_pause"})]

    if re.search(r"capture d'ecran|screenshot", t):
        return [C("screenshot", {})]
    if re.search(r"\b(espace (disque|libre)|mes disques|stockage)\b", t):
        return [C("lister_disques", {})]
    if re.search(r"\b(etat (de mon|du) (pc|ordinateur|systeme)|processeur|la ram|batterie)\b", t):
        return [C("infos_systeme", {})]

    return None
