"""Chemins : alias français (« bureau », « téléchargements »…) et protection des dossiers système."""
import os

from . import norm

HOME = os.path.expanduser("~")

PROTEGES = (
    "c:\\windows", "c:\\program files", "c:\\program files (x86)", "c:\\programdata", "c:\\boot",
)

ALIAS = {
    "documents": os.path.join(HOME, "Documents"),
    "bureau": os.path.join(HOME, "Desktop"),
    "desktop": os.path.join(HOME, "Desktop"),
    "telechargements": os.path.join(HOME, "Downloads"),
    "downloads": os.path.join(HOME, "Downloads"),
    "images": os.path.join(HOME, "Pictures"),
    "photos": os.path.join(HOME, "Pictures"),
    "pictures": os.path.join(HOME, "Pictures"),
    "musique": os.path.join(HOME, "Music"),
    "music": os.path.join(HOME, "Music"),
    "videos": os.path.join(HOME, "Videos"),
    "home": HOME,
    "utilisateur": HOME,
    "~": HOME,
    "disque c": "C:\\",
    "c:": "C:\\",
    "temp": os.environ.get("TEMP", os.path.join(HOME, "AppData", "Local", "Temp")),
}


def resoudre(chemin: str) -> str:
    """« bureau », « documents/cv.docx », « C:\\... » -> chemin absolu."""
    if not chemin or chemin.strip() in ("", ".", "/", "\\"):
        return HOME
    c = os.path.expanduser(os.path.expandvars(chemin.strip().strip('"')))
    cle = norm(c).rstrip("\\/")
    if cle in ALIAS:
        return ALIAS[cle]
    # « bureau/projet » : l'alias est le premier segment
    premier, _, reste = c.replace("\\", "/").partition("/")
    if reste and norm(premier) in ALIAS:
        return os.path.normpath(os.path.join(ALIAS[norm(premier)], reste))
    if not os.path.isabs(c):
        candidat = os.path.join(HOME, c)
        if os.path.exists(candidat):
            return candidat
        bureau = os.path.join(ALIAS["bureau"], c)
        if os.path.exists(bureau):
            return bureau
    return c


def est_systeme(chemin: str) -> bool:
    c = os.path.abspath(chemin).lower()
    return any(c == p or c.startswith(p + os.sep) for p in PROTEGES)


_NOMS_FR = {os.path.normcase(os.path.join(HOME, d)): n for d, n in
            (("Desktop", "le bureau"), ("Documents", "les documents"), ("Downloads", "les téléchargements"),
             ("Pictures", "les images"), ("Music", "la musique"), ("Videos", "les vidéos"))}


def nom_court(chemin: str) -> str:
    """Nom à dire à voix haute : « le bureau » plutôt que « Desktop », sans chemin complet."""
    c = chemin.rstrip("\\/")
    return _NOMS_FR.get(os.path.normcase(c)) or os.path.basename(c) or chemin
