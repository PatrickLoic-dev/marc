"""Outils système (portés de marc_v4) : heure, météo, applications, web, presse-papier, infos."""
import datetime
import os
import shutil
import subprocess
import urllib.parse
import webbrowser

import httpx

from . import tool
from ._paths import HOME, ALIAS

JOURS = ["lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche"]
MOIS = ["janvier", "février", "mars", "avril", "mai", "juin", "juillet", "août", "septembre",
        "octobre", "novembre", "décembre"]


@tool("date_heure", "Donne la date et l'heure actuelles.", {},
      keywords=("quelle heure", "l'heure", "quel jour", "la date", "on est quel", "sommes-nous", "quelle date",
                "heure est-il", "jour sommes"))
def date_heure() -> str:
    n = datetime.datetime.now()
    return f"Nous sommes {JOURS[n.weekday()]} {n.day} {MOIS[n.month - 1]} {n.year}, il est {n.hour} heures {n.minute:02d}."


@tool("meteo", "Donne la météo actuelle d'une ville.",
      {"ville": {"type": "string", "description": "Ville, ex: Douala, Paris"}}, required=("ville",),
      keywords=("météo", "meteo", "quel temps", "il fait quel temps", "température", "temperature", "va-t-il pleuvoir",
                "il pleut", "fait-il chaud", "fait-il froid"))
def meteo(ville: str) -> str:
    r = httpx.get(f"https://wttr.in/{urllib.parse.quote(ville)}?format=j1&lang=fr", timeout=8)
    r.raise_for_status()
    cc = r.json()["current_condition"][0]
    desc = (cc.get("lang_fr") or cc["weatherDesc"])[0]["value"]
    return (f"À {ville} : {desc}, {cc['temp_C']} degrés (ressenti {cc['FeelsLikeC']}), "
            f"humidité {cc['humidity']} pour cent, vent {cc['windspeedKmph']} kilomètres par heure.")


APP_MAP = {
    "notepad": "notepad.exe", "bloc-notes": "notepad.exe", "bloc notes": "notepad.exe",
    "calculatrice": "calc.exe", "calculator": "calc.exe", "paint": "mspaint.exe",
    "explorateur": "explorer.exe", "invite de commandes": "cmd.exe", "cmd": "cmd.exe",
    "powershell": "powershell.exe", "gestionnaire des tâches": "taskmgr.exe", "gestionnaire": "taskmgr.exe",
    "word": r"C:\Program Files\Microsoft Office\root\Office16\WINWORD.EXE",
    "excel": r"C:\Program Files\Microsoft Office\root\Office16\EXCEL.EXE",
    "powerpoint": r"C:\Program Files\Microsoft Office\root\Office16\POWERPNT.EXE",
    "chrome": r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    "firefox": r"C:\Program Files\Mozilla Firefox\firefox.exe",
    "edge": r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    "vscode": os.path.join(HOME, r"AppData\Local\Programs\Microsoft VS Code\Code.exe"),
    "visual studio code": os.path.join(HOME, r"AppData\Local\Programs\Microsoft VS Code\Code.exe"),
    "spotify": os.path.join(HOME, r"AppData\Roaming\Spotify\Spotify.exe"),
    "discord": os.path.join(HOME, r"AppData\Local\Discord\Update.exe"),
    "vlc": r"C:\Program Files\VideoLAN\VLC\vlc.exe",
    "steam": r"C:\Program Files (x86)\Steam\Steam.exe",
}


_START_APPS: list[tuple[str, str]] | None = None


def _start_app(nom: str) -> str | None:
    """Identifiant de l'appli installée dont le nom ressemble à `nom` (liste du menu Démarrer, mise en cache)."""
    global _START_APPS
    import difflib
    import json
    from . import norm
    if _START_APPS is None:
        try:
            r = subprocess.run(["powershell", "-NoProfile", "-Command",
                                "[Console]::OutputEncoding=[Text.Encoding]::UTF8; Get-StartApps | ConvertTo-Json -Compress"],
                               capture_output=True, text=True, timeout=20, creationflags=0x08000000, encoding="utf-8")
            data = json.loads(r.stdout or "[]")
            data = [data] if isinstance(data, dict) else data
            _START_APPS = [(norm(a["Name"]), a["AppID"]) for a in data]
        except Exception:
            _START_APPS = []
    cible = norm(nom)
    best, best_score = None, 0.0
    for name, app_id in _START_APPS:
        score = 1.0 if name == cible else 0.9 if cible in name else difflib.SequenceMatcher(None, cible, name).ratio()
        if score > best_score:
            best, best_score = app_id, score
    return best if best_score >= 0.75 else None


@tool("lancer_application", "Lance une application installée (chrome, word, excel, spotify, notepad, vscode...).",
      {"application": {"type": "string", "description": "Nom de l'application, ex: chrome, excel, spotify"}},
      required=("application",),
      keywords=("ouvre", "lance", "démarre", "demarre", "ouvrir", "lancer", "démarrer", "demarrer", "active"))
def lancer_application(application: str) -> str:
    nom = application.lower().strip()
    cible = APP_MAP.get(nom)
    if cible and (os.path.isabs(cible) and not os.path.exists(cible)):
        cible = None   # chemin par défaut absent : on tente la résolution Windows
    try:
        if cible:
            if cible.lower().endswith("update.exe"):                      # Discord
                subprocess.Popen([cible, "--processStart", "Discord.exe"])
            else:
                subprocess.Popen([cible])
        elif shutil.which(nom):
            subprocess.Popen([shutil.which(nom)])
        elif (app_id := _start_app(nom)):                  # n'importe quelle appli installée (même fermée, même Store)
            subprocess.Popen(["explorer.exe", f"shell:AppsFolder\\{app_id}"])
        else:
            return f"Je ne trouve pas d'application {application} installée."
    except Exception:
        return f"Je n'arrive pas à lancer {application}."
    return f"J'ouvre {application}."


@tool("fermer_application", "Ferme une application en cours d'exécution par son nom (chrome, notepad, spotify...).",
      {"nom_processus": {"type": "string", "description": "Nom du programme, ex: chrome, notepad"}},
      required=("nom_processus",),
      keywords=("ferme", "quitte", "arrête", "arrete", "termine l'application", "fermer"),
      confirm=lambda a: f"Je ferme {a.get('nom_processus', 'cette application')}, ce qui n'est pas enregistré sera perdu. Tu confirmes ?")
def fermer_application(nom_processus: str) -> str:
    import psutil
    nom = nom_processus.lower().replace(".exe", "").strip()
    if nom in APP_MAP:                      # « bloc notes » -> notepad, « word » -> winword
        nom = os.path.basename(APP_MAP[nom]).lower().replace(".exe", "")
    n = 0
    for p in psutil.process_iter(["name"]):
        if nom and nom in (p.info["name"] or "").lower():
            try:
                p.terminate()
                n += 1
            except Exception:
                pass
    return f"J'ai fermé {nom_processus}." if n else f"{nom_processus} n'est pas ouvert."


MOTEURS = {
    "google": "https://www.google.com/search?q=",
    "bing": "https://www.bing.com/search?q=",
    "duckduckgo": "https://duckduckgo.com/?q=",
    "youtube": "https://www.youtube.com/results?search_query=",
}


@tool("recherche_web", "Lance une recherche sur le web dans le navigateur.",
      {"requete": {"type": "string", "description": "Ce qu'il faut chercher"},
       "moteur": {"type": "string", "description": "google (défaut), bing, duckduckgo ou youtube"}},
      required=("requete",),
      keywords=("recherche", "cherche sur", "google", "sur internet", "sur le web", "youtube", "cherche-moi"))
def recherche_web(requete: str, moteur: str = "google") -> str:
    url = MOTEURS.get(moteur.lower(), MOTEURS["google"]) + urllib.parse.quote_plus(requete)
    webbrowser.open(url)
    return f"J'ai lancé la recherche {requete}."


@tool("spotify_chercher", "Ouvre Spotify sur la recherche d'un titre, d'un artiste ou d'une playlist.",
      {"requete": {"type": "string", "description": "Titre, artiste ou playlist"}}, required=("requete",),
      keywords=("sur spotify", "spotify"))
def spotify_chercher(requete: str) -> str:
    os.startfile("spotify:search:" + urllib.parse.quote(requete))   # ouvre l'appli Spotify (pas de lecture auto sans API)
    return f"J'ai ouvert Spotify sur {requete}."


@tool("ouvrir_url", "Ouvre un site web ou une adresse dans le navigateur.",
      {"url": {"type": "string", "description": "Adresse, ex: youtube.com"}}, required=("url",),
      keywords=("site", "ouvre youtube", "ouvre google", "ouvre facebook", "va sur", "adresse", ".com", ".fr", "http"))
def ouvrir_url(url: str) -> str:
    if "://" not in url:
        url = "https://" + url
    if not url.lower().startswith(("http://", "https://")):
        return "Je n'ouvre que des adresses web."
    webbrowser.open(url)
    return f"J'ouvre {urllib.parse.urlparse(url).netloc}."


@tool("infos_systeme", "Donne l'état du PC : processeur, mémoire, disque, batterie.", {},
      keywords=("mon pc", "mon ordinateur", "la ram", "mémoire", "memoire", "processeur", "batterie", "état du système",
                "etat du systeme", "performances"))
def infos_systeme() -> str:
    import psutil
    ram = psutil.virtual_memory()
    disk = psutil.disk_usage("C:\\")
    out = (f"Processeur à {psutil.cpu_percent(interval=0.5):.0f} pour cent, "
           f"mémoire utilisée à {ram.percent:.0f} pour cent, "
           f"disque C utilisé à {disk.percent:.0f} pour cent, {disk.free // 1024 ** 3} gigas libres.")
    b = psutil.sensors_battery()
    if b:
        out += f" Batterie à {b.percent:.0f} pour cent{', en charge' if b.power_plugged else ''}."
    return out


@tool("presse_papier_lire", "Lit le texte actuellement copié dans le presse-papier.", {},
      keywords=("presse-papier", "presse papier", "ce que j'ai copié", "ce que j'ai copie", "colle"),
      speak=False)   # le modèle résume ou traduit le contenu
def presse_papier_lire() -> str:
    import pyperclip
    t = pyperclip.paste().strip()
    return f"Le presse-papier contient : {t[:800]}" if t else "Le presse-papier est vide."


@tool("presse_papier_ecrire", "Copie un texte dans le presse-papier.",
      {"texte": {"type": "string", "description": "Texte à copier"}}, required=("texte",),
      keywords=("copie dans le presse", "copie ce texte", "mets dans le presse", "copie ça", "copie ca"))
def presse_papier_ecrire(texte: str) -> str:
    import pyperclip
    pyperclip.copy(texte)
    return f"C'est copié, {len(texte)} caractères."


@tool("screenshot", "Prend une capture d'écran et l'enregistre sur le bureau.", {},
      keywords=("capture d'écran", "capture d'ecran", "screenshot", "prends une capture", "photo de l'écran"))
def screenshot() -> str:
    from PIL import ImageGrab
    chemin = os.path.join(ALIAS["bureau"], f"marc_capture_{datetime.datetime.now():%Y%m%d_%H%M%S}.png")
    ImageGrab.grab().save(chemin)
    return "Capture d'écran enregistrée sur le bureau."



@tool("changer_voix", "Change la voix de Marc parmi celles installées (ex. tom, siwis) ; sans nom, passe à la suivante.",
      {"voix": {"type": "string", "description": "Nom de la voix ; vide = voix suivante"}},
      keywords=("change de voix", "autre voix", "voix de femme", "voix d'homme"))
def changer_voix(voix: str = "") -> str:
    from .. import tts
    dispo = tts.voices()
    if len(dispo) < 2 and not voix:
        return "Je n'ai qu'une seule voix installée."
    nom = voix.lower().strip()
    if nom in ("femme", "feminine", "féminine"):
        nom = "siwis"
    elif nom in ("homme", "masculine", "masculin"):
        nom = "tom"
    elif not nom:
        cles = list(dispo)
        courant = next((k for k, v in dispo.items() if v == tts.current_voice()), cles[0])
        nom = cles[(cles.index(courant) + 1) % len(cles)]
    retenu = tts.set_voice(nom)
    if not retenu:
        return "Je ne connais pas cette voix. J'ai : " + ", ".join(dispo) + "."
    return f"D'accord, je prends la voix {retenu}. Dis-moi si elle te convient."
