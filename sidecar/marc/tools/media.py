"""Contrôle média (porté de marc_v4) : touches multimédia Windows, valables pour toute appli."""
import ctypes
import time
from ctypes import wintypes

from . import tool

VK = {"play_pause": 0xB3, "stop": 0xB2, "suivant": 0xB0, "precedent": 0xB1,
      "volume_up": 0xAF, "volume_down": 0xAE, "mute": 0xAD}
KEYEVENTF_KEYUP = 0x0002


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]


class _MOUSEINPUT(ctypes.Structure):   # sert à donner à l'union la bonne taille (40 octets en 64 bits)
    _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD),
                ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]


class _INPUT(ctypes.Structure):
    class _U(ctypes.Union):
        _fields_ = [("ki", _KEYBDINPUT), ("mi", _MOUSEINPUT)]
    _anonymous_ = ("u",)
    _fields_ = [("type", wintypes.DWORD), ("u", _U)]


def _press(vk: int, times: int = 1) -> None:
    for _ in range(times):
        for flags in (0, KEYEVENTF_KEYUP):
            inp = _INPUT(type=1, ki=_KEYBDINPUT(wVk=vk, dwFlags=flags))
            ctypes.windll.user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(_INPUT))
        time.sleep(0.01)


@tool("media_commande",
      "Contrôle la musique ou la vidéo en cours : pause/lecture, piste suivante, piste précédente, stop.",
      {"commande": {"type": "string", "description": "play_pause, suivant, precedent ou stop"}},
      required=("commande",),
      keywords=("pause", "mets en pause", "relance la musique", "reprends la lecture", "lecture", "piste suivante",
                "chanson suivante", "morceau suivant", "suivant", "précédent", "precedent", "musique", "mets la musique",
                "stoppe la musique", "arrête la musique", "arrete la musique", "vidéo", "video"))
def media_commande(commande: str) -> str:
    c = commande.lower().strip().replace("-", "_").replace(" ", "_")
    alias = {"pause": "play_pause", "play": "play_pause", "lecture": "play_pause", "next": "suivant",
             "prev": "precedent", "previous": "precedent", "precedente": "precedent"}
    c = alias.get(c, c)
    if c == "restart":          # un appui sur « précédent » après quelques secondes de lecture = retour au début
        _press(VK["precedent"])
        return "Je relance la chanson."
    if c not in ("play_pause", "stop", "suivant", "precedent"):
        return "Je sais mettre en pause, passer au suivant, revenir au précédent ou arrêter."
    _press(VK[c])
    return {"play_pause": "C'est fait, lecture ou pause.", "stop": "J'ai arrêté la lecture.",
            "suivant": "Piste suivante.", "precedent": "Piste précédente."}[c]


@tool("media_volume",
      "Règle le volume du PC : un niveau précis (0 à 100), plus fort, moins fort, ou coupe le son (muet).",
      {"niveau": {"type": "integer", "description": "Volume exact de 0 à 100"},
       "action": {"type": "string", "description": "monter, baisser ou muet"}},
      keywords=("volume", "plus fort", "moins fort", "monte le son", "baisse le son", "coupe le son", "mets le son",
                "mute", "muet", "le son", "monte le volume", "baisse le volume"))
def media_volume(niveau: int | None = None, action: str = "") -> str:
    a = (action or "").lower()
    if niveau is not None:
        try:
            n = max(0, min(100, int(niveau)))
        except (TypeError, ValueError):
            return "Dis-moi un niveau entre 0 et 100."
        _press(VK["volume_down"], 50)         # chaque touche vaut 2 % : on descend à 0 puis on remonte
        _press(VK["volume_up"], round(n / 2))
        return f"Volume à {n} pour cent."
    if a.startswith("mon") or "fort" in a or "up" in a:
        _press(VK["volume_up"], 5)
        return "J'ai monté le volume."
    if a.startswith("bais") or "moins" in a or "down" in a:
        _press(VK["volume_down"], 5)
        return "J'ai baissé le volume."
    if "mu" in a or "coupe" in a:
        _press(VK["mute"])
        return "Son coupé ou rétabli."
    return "Dis-moi si je monte, je baisse ou je coupe le son, ou un niveau précis."
