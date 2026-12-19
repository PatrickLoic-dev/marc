"""Outils fichiers (portés de marc_v4). Les actions destructives demandent confirmation."""
import datetime
import fnmatch
import os
import shutil
import subprocess

from . import tool
from ._paths import est_systeme, nom_court, resoudre

SKIP_DIRS = {"$Recycle.Bin", "System Volume Information", "Windows", "node_modules", ".git",
             "__pycache__", "venv", ".venv", "AppData"}


def _taille(n: float) -> str:
    for u in ("octets", "Ko", "Mo", "Go", "To"):
        if n < 1024:
            return f"{n:.0f} {u}" if u == "octets" else f"{n:.1f} {u}"
        n /= 1024
    return f"{n:.1f} Po"


def _liste(noms: list[str], n: int = 8) -> str:
    extra = f" et {len(noms) - n} autres" if len(noms) > n else ""
    return ", ".join(noms[:n]) + extra


@tool("lister_dossier",
      "Liste le contenu d'un dossier (ex: bureau, documents, téléchargements ou un chemin).",
      {"chemin": {"type": "string", "description": "Dossier : bureau, documents, téléchargements, ou un chemin"}},
      keywords=("liste", "contenu", "qu'y a", "quoi dans", "dans mon bureau", "dans mes documents",
                "dans mes telechargements", "dans le dossier", "montre-moi les fichiers"))
def lister_dossier(chemin: str = "bureau") -> str:
    ch = resoudre(chemin)
    if not os.path.isdir(ch):
        return f"Je ne trouve pas le dossier {chemin}."
    try:
        entrees = sorted(os.scandir(ch), key=lambda e: e.name.lower())
    except PermissionError:
        return "Accès refusé à ce dossier."
    dossiers = [e.name for e in entrees if e.is_dir()]
    fichiers = [e.name for e in entrees if not e.is_dir()]
    out = f"Dans {nom_court(ch)} : {len(dossiers)} dossiers et {len(fichiers)} fichiers."
    if dossiers:
        out += f" Dossiers : {_liste(dossiers)}."
    if fichiers:
        out += f" Fichiers : {_liste(fichiers)}."
    return out


@tool("ouvrir_explorateur", "Ouvre l'Explorateur Windows sur un dossier.",
      {"chemin": {"type": "string", "description": "Dossier à ouvrir (bureau, documents, ou un chemin)"}},
      keywords=("explorateur", "ouvre le dossier", "ouvre mon dossier", "ouvre mes documents",
                "ouvre mes telechargements", "ouvre le bureau"))
def ouvrir_explorateur(chemin: str = "") -> str:
    ch = resoudre(chemin) if chemin else resoudre("~")
    if not os.path.exists(ch):
        return f"Je ne trouve pas {chemin}."
    subprocess.Popen(["explorer", ch])
    return f"J'ai ouvert {nom_court(ch)} dans l'explorateur."


@tool("ouvrir_fichier", "Ouvre un fichier avec son application par défaut.",
      {"chemin": {"type": "string", "description": "Chemin ou nom du fichier"}}, required=("chemin",),
      keywords=("ouvre le fichier", "ouvre ce fichier", "ouvre le document", "ouvre la photo", "ouvre le pdf"))
def ouvrir_fichier(chemin: str) -> str:
    ch = resoudre(chemin)
    if not os.path.exists(ch):
        return f"Je ne trouve pas {chemin}."
    os.startfile(ch)
    return f"J'ai ouvert {nom_court(ch)}."


@tool("lire_fichier", "Lit le début d'un fichier texte (.txt, .md, .py, .json, .csv, .log).",
      {"chemin": {"type": "string", "description": "Chemin du fichier"}}, required=("chemin",),
      keywords=("lis le fichier", "lis-moi le fichier", "lire le fichier", "que contient", "contenu du fichier",
                "lis ce fichier", "lis le document"),
      speak=False)   # le modèle résume le contenu
def lire_fichier(chemin: str) -> str:
    ch = resoudre(chemin)
    if not os.path.isfile(ch):
        return f"Je ne trouve pas le fichier {chemin}."
    for enc in ("utf-8", "cp1252", "latin-1"):
        try:
            with open(ch, "r", encoding=enc) as f:
                texte = f.read(1500)
            suite = " (début du fichier seulement)" if os.path.getsize(ch) > 1500 else ""
            return f"Contenu de {nom_court(ch)}{suite} : {texte.strip()}"
        except UnicodeDecodeError:
            continue
        except PermissionError:
            return "Accès refusé à ce fichier."
    return "Ce fichier n'est pas du texte lisible."


def _confirm_ecrire(a: dict) -> str | None:
    ch = resoudre(a.get("chemin", ""))
    if os.path.exists(ch) and a.get("mode", "ecraser") != "ajouter":
        return f"Le fichier {nom_court(ch)} existe déjà, je l'écrase. Tu confirmes ?"
    return None


@tool("ecrire_fichier", "Crée ou modifie un fichier texte avec le contenu fourni.",
      {"chemin": {"type": "string"}, "contenu": {"type": "string"},
       "mode": {"type": "string", "description": "ecraser (défaut) ou ajouter"}},
      required=("chemin", "contenu"),
      keywords=("crée un fichier", "cree un fichier", "écris dans", "ecris dans", "ecris un fichier",
                "note dans un fichier", "sauvegarde dans un fichier"),
      confirm=_confirm_ecrire)
def ecrire_fichier(chemin: str, contenu: str, mode: str = "ecraser") -> str:
    ch = resoudre(chemin)
    if est_systeme(ch):
        return "Ce dossier est protégé, je ne peux pas y écrire."
    os.makedirs(os.path.dirname(ch) or ".", exist_ok=True)
    with open(ch, "a" if mode == "ajouter" else "w", encoding="utf-8") as f:
        f.write(contenu)
    return f"C'est fait, {nom_court(ch)} est enregistré."


@tool("creer_dossier", "Crée un dossier.", {"chemin": {"type": "string"}}, required=("chemin",),
      keywords=("crée un dossier", "cree un dossier", "nouveau dossier", "crée le dossier", "cree le dossier"))
def creer_dossier(chemin: str) -> str:
    ch = resoudre(chemin)
    if est_systeme(ch):
        return "Ce dossier est protégé."
    os.makedirs(ch, exist_ok=True)
    return f"Le dossier {nom_court(ch)} est créé."


@tool("rechercher_fichiers",
      "Cherche des fichiers ou dossiers par nom dans un dossier (ex: facture, *.pdf).",
      {"motcle": {"type": "string", "description": "Mot du nom ou motif, ex: facture ou *.pdf"},
       "dossier_base": {"type": "string", "description": "Où chercher (défaut: dossier personnel)"}},
      required=("motcle",),
      keywords=("cherche le fichier", "cherche un fichier", "trouve le fichier", "trouve mon fichier",
                "retrouve le fichier", "où est le fichier", "ou est le fichier", "cherche mes fichiers",
                "recherche le fichier", "cherche le document", "trouve le document"))
def rechercher_fichiers(motcle: str, dossier_base: str = "") -> str:
    base = resoudre(dossier_base) if dossier_base else resoudre("~")
    pattern = motcle.lower()
    trouves: list[str] = []
    for racine, dossiers, fichiers in os.walk(base):
        dossiers[:] = [d for d in dossiers if d not in SKIP_DIRS]
        for nom in dossiers + fichiers:
            if fnmatch.fnmatch(nom.lower(), pattern) or pattern.strip("*") in nom.lower():
                trouves.append(os.path.join(racine, nom))
                if len(trouves) >= 20:
                    break
        if len(trouves) >= 20:
            break
    if not trouves:
        return f"Je n'ai rien trouvé pour {motcle}."
    noms = [f"{nom_court(p)} (dans {nom_court(os.path.dirname(p))})" for p in trouves]
    return f"J'ai trouvé {len(trouves)} résultats : {_liste(noms, 5)}."


@tool("infos_fichier", "Donne la taille et les dates d'un fichier ou d'un dossier.",
      {"chemin": {"type": "string"}}, required=("chemin",),
      keywords=("taille du fichier", "taille du dossier", "quelle taille", "modifié le", "infos sur le fichier"))
def infos_fichier(chemin: str) -> str:
    ch = resoudre(chemin)
    if not os.path.exists(ch):
        return f"Je ne trouve pas {chemin}."
    s = os.stat(ch)
    if os.path.isdir(ch):
        total = sum(f.stat().st_size for f in os.scandir(ch) if f.is_file())
        taille = f"{_taille(total)} (fichiers directs)"
    else:
        taille = _taille(s.st_size)
    modif = datetime.datetime.fromtimestamp(s.st_mtime).strftime("%d/%m/%Y à %H:%M")
    return f"{nom_court(ch)} : {taille}, modifié le {modif}."


@tool("lister_disques", "Donne l'espace libre sur chaque disque.", {},
      keywords=("espace disque", "espace libre", "mes disques", "place sur le disque", "stockage"))
def lister_disques() -> str:
    import psutil
    out = []
    for p in psutil.disk_partitions():
        try:
            u = psutil.disk_usage(p.mountpoint)
            out.append(f"{p.device.rstrip(chr(92))} : {_taille(u.free)} libres sur {_taille(u.total)}")
        except Exception:
            pass
    return "; ".join(out) or "Je ne peux pas lire les disques."


def _confirm_copier(a: dict) -> str | None:
    dst = resoudre(a.get("destination", ""))
    if os.path.exists(dst):
        return f"{nom_court(dst)} existe déjà, je le remplace. Tu confirmes ?"
    return None


@tool("copier", "Copie un fichier ou un dossier vers une destination.",
      {"source": {"type": "string"}, "destination": {"type": "string"}}, required=("source", "destination"),
      keywords=("copie le fichier", "copie le dossier", "copie ce fichier", "copier le fichier", "duplique"),
      confirm=_confirm_copier)
def copier(source: str, destination: str) -> str:
    src, dst = resoudre(source), resoudre(destination)
    if not os.path.exists(src):
        return f"Je ne trouve pas {source}."
    if est_systeme(dst):
        return "La destination est protégée."
    os.makedirs(os.path.dirname(dst) or ".", exist_ok=True)
    if os.path.isdir(src):
        shutil.copytree(src, dst, dirs_exist_ok=True)
    else:
        shutil.copy2(src, dst)
    return f"J'ai copié {nom_court(src)} vers {nom_court(dst)}."


@tool("deplacer", "Déplace ou renomme un fichier ou un dossier.",
      {"source": {"type": "string"}, "destination": {"type": "string"}}, required=("source", "destination"),
      keywords=("déplace", "deplace", "renomme", "déplacer", "deplacer", "range le fichier"),
      confirm=lambda a: f"Je déplace {nom_court(resoudre(a.get('source', '')))} vers "
                        f"{nom_court(resoudre(a.get('destination', '')))}. Tu confirmes ?")
def deplacer(source: str, destination: str) -> str:
    src, dst = resoudre(source), resoudre(destination)
    if not os.path.exists(src):
        return f"Je ne trouve pas {source}."
    if est_systeme(src) or est_systeme(dst):
        return "Ce chemin est protégé, je ne touche pas aux fichiers système."
    os.makedirs(os.path.dirname(dst) or ".", exist_ok=True)
    shutil.move(src, dst)
    return f"C'est fait : {nom_court(src)} est maintenant {nom_court(dst)}."


@tool("supprimer", "Supprime un fichier ou un dossier (il part à la corbeille, récupérable).",
      {"chemin": {"type": "string"}}, required=("chemin",),
      keywords=("supprime", "efface", "jette", "mets à la corbeille", "mets a la corbeille", "supprimer", "enlève le fichier"),
      confirm=lambda a: f"Je mets {nom_court(resoudre(a.get('chemin', '')))} à la corbeille. Tu confirmes ?")
def supprimer(chemin: str) -> str:
    ch = resoudre(chemin)
    if not os.path.exists(ch):
        return f"Je ne trouve pas {chemin}."
    if est_systeme(ch) or os.path.abspath(ch).rstrip("\\") in ("C:", resoudre("~")):
        return "Je refuse de supprimer ce dossier protégé."
    from send2trash import send2trash
    send2trash(ch)   # corbeille : jamais de suppression définitive
    return f"{nom_court(ch)} est à la corbeille. Tu peux le récupérer depuis la corbeille."
