"""Fenêtres et écran : lister, activer, lire l'interface, cliquer, saisir (UI Automation de Windows).

UI Automation donne la liste exacte des boutons, champs et menus d'une fenêtre avec leur nom : c'est rapide et précis,
sans capture d'écran ni modèle de vision. Garde-fous : confirmation vocale avant de cliquer sur un bouton sensible
(envoyer, payer, supprimer…), refus de saisir dans un champ mot de passe, raccourcis clavier limités à une liste blanche.
"""
import ctypes
import difflib
import os
import re
import time
from ctypes import wintypes

from . import norm, tool

user32 = ctypes.windll.user32
try:
    ctypes.windll.shcore.SetProcessDpiAwareness(2)      # coordonnées en vrais pixels sur les écrans mis à l'échelle
except Exception:
    pass
dwmapi = ctypes.windll.dwmapi
_SELF_TITLES = ("marc",)       # la fenêtre de Marc elle-même n'est jamais une cible

SENSITIVE = ("envoyer", "send", "supprimer", "delete", "effacer", "payer", "pay", "acheter", "buy", "purchase",
             "valider", "confirmer", "confirm", "publier", "publish", "poster", "post", "virement", "transfer",
             "commander", "order", "submit", "soumettre", "installer", "install", "desinstaller", "uninstall",
             "formater", "reinitialiser", "reset", "deconnexion", "se deconnecter", "sign out", "log out")


# ── fenêtres ────────────────────────────────────────────────────────────────
def _exe_name(hwnd) -> str:
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    try:
        import psutil
        return os.path.splitext(psutil.Process(pid.value).name())[0].lower()
    except Exception:
        return ""


def _windows() -> list[dict]:
    """Fenêtres visibles de premier niveau (celles de la barre des tâches), de la plus récente à la plus ancienne."""
    out = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def cb(hwnd, _):
        if not user32.IsWindowVisible(hwnd):
            return True
        n = user32.GetWindowTextLengthW(hwnd)
        if n == 0:
            return True
        ex = user32.GetWindowLongW(hwnd, -20)
        if ex & 0x80 and not ex & 0x40000:           # WS_EX_TOOLWINDOW sans APPWINDOW
            return True
        cloaked = wintypes.DWORD()
        dwmapi.DwmGetWindowAttribute(hwnd, 14, ctypes.byref(cloaked), ctypes.sizeof(cloaked))
        if cloaked.value:                              # fenêtre fantôme (autre bureau virtuel, UWP suspendue)
            return True
        buf = ctypes.create_unicode_buffer(n + 1)
        user32.GetWindowTextW(hwnd, buf, n + 1)
        title = buf.value
        exe = _exe_name(hwnd)
        if norm(title) in _SELF_TITLES or exe == "electron":
            return True
        if title in ("PopupHost", "Default IME", "MSCTFIME UI", "GDI+ Window"):
            return True
        rect = wintypes.RECT()
        user32.GetWindowRect(hwnd, ctypes.byref(rect))
        area = max(0, rect.right - rect.left) * max(0, rect.bottom - rect.top)
        out.append({"hwnd": hwnd, "title": title, "exe": exe, "area": area})
        return True

    user32.EnumWindows(cb, 0)
    return out


def _find_window(nom: str) -> dict | None:
    """Fenêtre dont le titre ou le programme ressemble à `nom` (« crome » trouve Chrome)."""
    n = norm(nom).strip()
    if not n:
        return None
    from .system import APP_MAP
    if n in APP_MAP:                                     # « bloc notes » -> notepad, « word » -> winword
        n_exe = os.path.splitext(os.path.basename(APP_MAP[n]))[0].lower()
    else:
        n_exe = n
    wins = _windows()
    best, best_score = None, 0.0
    for w in wins:
        t, e = norm(w["title"]), w["exe"]
        if n_exe == e:
            score = 1.0
        elif n in t or n in e or e and e in n:
            score = 1.0 if n == e else 0.9
        else:
            tokens = re.findall(r"\w+", t) + [e]
            score = max((difflib.SequenceMatcher(None, n, tok).ratio() for tok in tokens if tok), default=0)
        if score > best_score or (score == best_score and best and w["area"] > best["area"]):
            best, best_score = w, score
    return best if best_score >= 0.7 else None


def _foreground() -> dict | None:
    hwnd = user32.GetForegroundWindow()
    for w in _windows():
        if w["hwnd"] == hwnd:
            return w
    wins = _windows()
    return wins[0] if wins else None


def _bring_to_front(hwnd) -> None:
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, 9)                      # SW_RESTORE
    user32.keybd_event(0x12, 0, 0, 0)                   # touche Alt : autorise le changement de premier plan
    user32.keybd_event(0x12, 0, 2, 0)
    user32.SetForegroundWindow(hwnd)


def _label(w: dict) -> str:
    """Nom parlé d'une fenêtre : « Chrome » plutôt que « Nouvel onglet - Google Chrome »."""
    return w["exe"].capitalize() if w["exe"] else w["title"][:30]


@tool("lister_fenetres", "Liste les fenêtres et applications actuellement ouvertes.", {},
      keywords=("fenêtres ouvertes", "fenetres ouvertes", "applications ouvertes", "applis ouvertes",
                "qu'est-ce qui est ouvert", "qu'est ce qui est ouvert", "quelles fenêtres", "quelles fenetres",
                "quelles applications", "programmes ouverts"))
def lister_fenetres() -> str:
    wins = _windows()
    if not wins:
        return "Aucune fenêtre n'est ouverte."
    noms = []
    for w in wins:
        n = _label(w)
        if n not in noms:
            noms.append(n)
    return f"{len(noms)} applications ouvertes : " + ", ".join(noms[:10]) + (" et d'autres." if len(noms) > 10 else ".")


@tool("activer_fenetre", "Met une application ouverte au premier plan (passe sur chrome, bascule sur word...).",
      {"nom": {"type": "string", "description": "Nom de l'application ou mot du titre de la fenêtre"}},
      required=("nom",),
      keywords=("passe sur", "bascule sur", "va sur la fenêtre", "reviens sur", "retourne sur", "mets au premier plan",
                "affiche la fenêtre", "affiche la fenetre", "passe à", "montre-moi la fenêtre"))
def activer_fenetre(nom: str) -> str:
    w = _find_window(nom)
    if not w:
        return f"Je ne trouve pas de fenêtre {nom} ouverte."
    _bring_to_front(w["hwnd"])
    return f"Je passe sur {_label(w)}."


def _confirm_fenetre(a: dict) -> str | None:
    if norm(a.get("action", "")).startswith(("ferm", "close")):
        return f"Je ferme la fenêtre {a.get('nom') or 'active'}, ce qui n'est pas enregistré sera perdu. Tu confirmes ?"
    return None


@tool("fenetre_action", "Réduit, agrandit, restaure ou ferme une fenêtre (par défaut la fenêtre active).",
      {"action": {"type": "string", "description": "minimiser, maximiser, restaurer ou fermer"},
       "nom": {"type": "string", "description": "Application visée ; vide = fenêtre active"}},
      required=("action",),
      keywords=("minimise", "réduis", "reduis", "maximise", "agrandis", "plein écran", "plein ecran", "restaure",
                "ferme la fenêtre", "ferme la fenetre", "ferme cette fenêtre", "ferme cette fenetre"),
      confirm=_confirm_fenetre)
def fenetre_action(action: str, nom: str = "") -> str:
    w = _find_window(nom) if nom else _foreground()
    if not w:
        return "Je ne trouve pas cette fenêtre."
    a = norm(action)
    if a.startswith(("min", "red")):
        user32.ShowWindow(w["hwnd"], 6)
        return f"{_label(w)} est réduit."
    if a.startswith(("max", "agr", "plein")):
        user32.ShowWindow(w["hwnd"], 3)
        return f"{_label(w)} est agrandi."
    if a.startswith(("rest", "norm")):
        user32.ShowWindow(w["hwnd"], 9)
        return f"{_label(w)} est restauré."
    if a.startswith(("ferm", "close")):
        user32.PostMessageW(w["hwnd"], 0x10, 0, 0)       # WM_CLOSE : fermeture normale, l'appli peut demander à enregistrer
        return f"J'ai fermé {_label(w)}."
    return "Je sais réduire, agrandir, restaurer ou fermer une fenêtre."


# ── interface d'une fenêtre (UI Automation) ─────────────────────────────────
_INTERACTIVE = ("ButtonControl", "MenuItemControl", "TabItemControl", "HyperlinkControl", "CheckBoxControl",
                "RadioButtonControl", "ComboBoxControl", "ListItemControl", "SplitButtonControl", "TreeItemControl",
                "EditControl", "DocumentControl")


def _uia(fn):
    """UI Automation (COM) doit être initialisé dans chaque thread : les outils tournent dans un thread de travail."""
    import functools

    @functools.wraps(fn)
    def wrapper(*a, **k):
        import uiautomation as auto
        with auto.UIAutomationInitializerInThread():
            return fn(*a, **k)
    return wrapper


def _root(nom: str = ""):
    import uiautomation as auto
    w = _find_window(nom) if nom else _foreground()
    if not w:
        return None, None
    return auto.ControlFromHandle(w["hwnd"]), w


def _walk(root, max_depth: int = 9, max_items: int = 400, budget: float = 3.0):
    """Parcourt l'arborescence UIA avec limite de profondeur, de nombre et de temps (Chrome peut être énorme)."""
    import uiautomation as auto
    t0 = time.monotonic()
    n = 0
    for ctrl, depth in auto.WalkControl(root, includeTop=False, maxDepth=max_depth):
        n += 1
        if n > max_items * 6 or time.monotonic() - t0 > budget:
            return
        yield ctrl


def _safe(ctrl, attr, default=""):
    try:
        return getattr(ctrl, attr)
    except Exception:
        return default


@tool("lire_ecran", "Décrit ce qu'il y a à l'écran dans la fenêtre active : boutons, onglets, champs et textes visibles.",
      {"nom": {"type": "string", "description": "Application visée ; vide = fenêtre active"}},
      keywords=("à l'écran", "a l'ecran", "sur l'écran", "sur l'ecran", "que vois-tu", "qu'est-ce que tu vois",
                "décris l'écran", "decris l'ecran", "lis l'écran", "lis l'ecran", "dans cette fenêtre",
                "dans cette fenetre", "sur cette page", "dans cette appli", "qu'y a-t-il dans la fenêtre"))
@_uia
def lire_ecran(nom: str = "") -> str:
    root, w = _root(nom)
    if root is None:
        return "Je ne trouve pas cette fenêtre."
    groupes: dict[str, list[str]] = {"boutons": [], "onglets": [], "champs": [], "liens": [], "textes": []}
    vus = set()
    for c in _walk(root):
        ct = _safe(c, "ControlTypeName")
        name = " ".join(str(_safe(c, "Name")).split())
        if not name or len(name) > 70 or name in vus:
            continue
        if ct in ("ButtonControl", "SplitButtonControl", "MenuItemControl"):
            key = "boutons"
        elif ct == "TabItemControl":
            key = "onglets"
        elif ct in ("EditControl", "ComboBoxControl"):
            key = "champs"
        elif ct == "HyperlinkControl":
            key = "liens"
        elif ct == "TextControl" and len(name) > 12:
            key = "textes"
        else:
            continue
        vus.add(name)
        if len(groupes[key]) < 6:
            groupes[key].append(name)
    parts = [f"{k} : {', '.join(v)}" for k, v in groupes.items() if v]
    titre = re.sub(r"\s+", " ", w["title"])[:60]
    if not parts:                                        # l'appli n'expose pas son interface : on lit les pixels
        texte = _ocr_text(w)
        if texte:
            return f"Fenêtre {titre}. Je lis à l'écran : {texte}"
        return f"Fenêtre {titre}. Je ne vois aucun élément lisible."
    return f"Fenêtre {titre}. " + ". ".join(parts) + "."


def _find_element(nom_element: str, nom_fenetre: str = ""):
    """L'élément interactif dont le nom ressemble le plus à `nom_element` dans la fenêtre."""
    root, w = _root(nom_fenetre)
    if root is None:
        return None, None, 0.0
    cible = norm(nom_element).strip()
    best, best_score = None, 0.0
    for c in _walk(root, max_depth=12, budget=4.0):
        if _safe(c, "ControlTypeName") not in _INTERACTIVE:
            continue
        name = norm(str(_safe(c, "Name"))).strip()
        if not name:
            continue
        if name == cible:
            score = 1.0
        elif cible in name or (len(name) > 2 and name in cible):
            score = 0.85 - min(0.2, abs(len(name) - len(cible)) / 100)
        else:
            score = difflib.SequenceMatcher(None, cible, name).ratio() * 0.9
        if score > best_score:
            best, best_score = c, score
            if score == 1.0:
                break
    return best, w, best_score


def _confirm_clic(a: dict) -> str | None:
    cible = norm(a.get("element") or a.get("texte") or "")
    if any(re.search(rf"\b{re.escape(m)}", cible) for m in SENSITIVE):
        return f"Je clique sur {a.get('element')}, ça peut avoir des conséquences. Tu confirmes ?"
    return None


@tool("cliquer_element", "Clique sur un bouton, un onglet, un lien ou un menu visible dans une fenêtre, par son nom.",
      {"element": {"type": "string", "description": "Nom du bouton, onglet ou lien, tel qu'affiché"},
       "nom": {"type": "string", "description": "Application visée ; vide = fenêtre active"}},
      required=("element",),
      keywords=("clique sur", "clic sur", "appuie sur le bouton", "appuie sur l'onglet", "sélectionne l'onglet",
                "selectionne l'onglet", "clique", "choisis"),
      confirm=_confirm_clic)
@_uia
def cliquer_element(element: str, nom: str = "") -> str:
    ctrl, w, score = _find_element(element, nom)
    if ctrl is None or score < 0.6:
        res = _click_text(element, nom)                  # repli : repérer le texte par OCR
        return res or f"Je ne trouve pas « {element} » à l'écran."
    for pattern in ("GetInvokePattern", "GetSelectionItemPattern", "GetTogglePattern", "GetExpandCollapsePattern"):
        try:
            p = getattr(ctrl, pattern)()
            if p is None:
                continue
            for method in ("Invoke", "Select", "Toggle", "Expand"):
                if hasattr(p, method):
                    getattr(p, method)()
                    return f"J'ai cliqué sur {_safe(ctrl, 'Name')}."
        except Exception:
            continue
    try:
        ctrl.Click(simulateMove=False)                   # dernier recours : vrai clic au centre de l'élément
        return f"J'ai cliqué sur {_safe(ctrl, 'Name')}."
    except Exception as e:
        return f"Je n'ai pas réussi à cliquer sur {element} : {e}"


@tool("saisir_texte", "Écrit (tape) un texte dans le champ actif de l'application au premier plan.",
      {"texte": {"type": "string", "description": "Texte à écrire"}}, required=("texte",),
      keywords=("écris", "ecris", "tape", "saisis", "dicte", "rédige dans", "redige dans"))
@_uia
def saisir_texte(texte: str) -> str:
    import pyperclip
    import uiautomation as auto
    try:
        focused = auto.GetFocusedControl()
        if focused is not None and _safe(focused, "IsPassword", False):
            return "C'est un champ de mot de passe, je n'y écris jamais."
    except Exception:
        pass
    ancien = ""
    try:
        ancien = pyperclip.paste()
    except Exception:
        pass
    pyperclip.copy(texte)
    time.sleep(0.05)
    auto.SendKeys("{Ctrl}v", waitTime=0.05)              # coller est plus fiable que taper lettre par lettre
    time.sleep(0.2)
    try:
        pyperclip.copy(ancien)                           # on rend son presse-papier à Patrick
    except Exception:
        pass
    return "C'est écrit."


_TOUCHES = {"entree": "{Enter}", "enter": "{Enter}", "echap": "{Esc}", "echappe": "{Esc}", "escape": "{Esc}",
            "tab": "{Tab}", "tabulation": "{Tab}", "espace": "{Space}", "haut": "{Up}", "bas": "{Down}",
            "gauche": "{Left}", "droite": "{Right}", "page suivante": "{PageDown}", "page precedente": "{PageUp}",
            "debut": "{Home}", "fin": "{End}",
            "ctrl+s": "{Ctrl}s", "ctrl+c": "{Ctrl}c", "ctrl+v": "{Ctrl}v", "ctrl+x": "{Ctrl}x", "ctrl+z": "{Ctrl}z",
            "ctrl+y": "{Ctrl}y", "ctrl+a": "{Ctrl}a", "ctrl+f": "{Ctrl}f", "ctrl+t": "{Ctrl}t", "ctrl+w": "{Ctrl}w",
            "ctrl+n": "{Ctrl}n", "ctrl+p": "{Ctrl}p", "f5": "{F5}", "f11": "{F11}"}


@tool("appuyer_touche", "Appuie sur une touche ou un raccourci classique dans la fenêtre active (entrée, échap, tab, flèches, ctrl+s, ctrl+c...).",
      {"touche": {"type": "string", "description": "entrée, échap, tab, haut, bas, gauche, droite, ctrl+s, ctrl+c, ctrl+v, ctrl+z..."}},
      required=("touche",),
      keywords=("appuie sur entrée", "appuie sur entree", "appuie sur échap", "appuie sur echap", "appuie sur tab",
                "touche entrée", "touche entree", "enregistre", "sauvegarde", "annule la dernière", "rafraîchis", "rafraichis"))
@_uia
def appuyer_touche(touche: str) -> str:
    import uiautomation as auto
    t = norm(touche).strip().replace(" + ", "+").replace("control", "ctrl")
    keys = _TOUCHES.get(t)
    if not keys:
        return "Je n'appuie que sur les touches courantes : entrée, échap, tab, flèches ou raccourcis comme ctrl s."
    auto.SendKeys(keys, waitTime=0.05)
    return "C'est fait."


# ── OCR (moteur de reconnaissance de texte intégré à Windows, 100 % local) ───
def _grab(w: dict | None):
    """Capture de la fenêtre `w` (ou de tout l'écran si None). Retourne (image PIL, x, y) en pixels d'écran."""
    from PIL import ImageGrab
    if w is None:
        img = ImageGrab.grab(all_screens=True)
        return img, 0, 0
    rect = wintypes.RECT()
    user32.GetWindowRect(w["hwnd"], ctypes.byref(rect))
    if user32.IsIconic(w["hwnd"]) or rect.right - rect.left < 20:
        return None, 0, 0
    left, top = max(rect.left, 0), max(rect.top, 0)
    img = ImageGrab.grab(bbox=(left, top, rect.right, rect.bottom), all_screens=True)
    return img, left, top


def _ocr(img) -> list[dict]:
    """Lignes reconnues : [{'text', 'x', 'y', 'w', 'h', 'words': [{'text', 'x', 'y', 'w', 'h'}]}] (pixels de l'image)."""
    import winocr
    r = winocr.recognize_pil_sync(img, "fr-FR")
    lignes = []
    for ln in r["lines"]:
        words = [{"text": w["text"], "x": w["bounding_rect"]["x"], "y": w["bounding_rect"]["y"],
                  "w": w["bounding_rect"]["width"], "h": w["bounding_rect"]["height"]} for w in ln["words"]]
        if not words:
            continue
        x0 = min(w["x"] for w in words); y0 = min(w["y"] for w in words)
        x1 = max(w["x"] + w["w"] for w in words); y1 = max(w["y"] + w["h"] for w in words)
        lignes.append({"text": " ".join(w["text"] for w in words), "x": x0, "y": y0, "w": x1 - x0, "h": y1 - y0,
                       "words": words})
    return lignes


def _ocr_text(w: dict | None, limite: int = 600) -> str:
    img, _, _ = _grab(w)
    if img is None:
        return ""
    texte = " ".join(l["text"] for l in _ocr(img))
    texte = re.sub(r"\s+", " ", texte).strip()
    return texte if len(texte) <= limite else texte[:limite].rsplit(" ", 1)[0] + "…"


def _click_xy(x: int, y: int) -> None:
    user32.SetCursorPos(int(x), int(y))
    time.sleep(0.05)
    user32.mouse_event(2, 0, 0, 0, 0)       # bouton gauche enfoncé
    user32.mouse_event(4, 0, 0, 0, 0)       # relâché


def _click_text(texte: str, nom: str = "") -> str | None:
    """Repère `texte` à l'écran par OCR (meilleure suite de mots correspondante) et clique au centre."""
    w = _find_window(nom) if nom else _foreground()
    img, ox, oy = _grab(w)
    if img is None:
        return None
    cible = norm(texte).strip()
    n = max(1, len(cible.split()))
    best, best_score = None, 0.0
    for ln in _ocr(img):
        mots = ln["words"]
        for i in range(len(mots)):
            for k in (n - 1, n, n + 1):
                if k < 1 or i + k > len(mots):
                    continue
                seq = mots[i:i + k]
                cand = norm(" ".join(m["text"] for m in seq)).strip(" .,:;")
                score = 1.0 if cand == cible else difflib.SequenceMatcher(None, cible, cand).ratio()
                if score > best_score:
                    x0 = min(m["x"] for m in seq); x1 = max(m["x"] + m["w"] for m in seq)
                    y0 = min(m["y"] for m in seq); y1 = max(m["y"] + m["h"] for m in seq)
                    best, best_score = ((x0 + x1) / 2, (y0 + y1) / 2), score
    if best is None or best_score < 0.78:
        return None
    if w:
        _bring_to_front(w["hwnd"])
        time.sleep(0.15)
    _click_xy(ox + best[0], oy + best[1])
    return f"J'ai cliqué sur {texte}."


@tool("lire_texte_ecran",
      "Lit à voix haute le texte affiché dans la fenêtre active (ou sur tout l'écran) par reconnaissance de texte (OCR). "
      "Utile pour une page web, une image, un document ou une appli sans interface lisible.",
      {"nom": {"type": "string", "description": "Application visée ; vide = fenêtre active"},
       "tout_l_ecran": {"type": "boolean", "description": "true pour lire tout l'écran"}},
      keywords=("lis le texte", "lis-moi", "lis moi", "qu'est-ce qui est écrit", "qu'est ce qui est ecrit",
                "qu'est-ce qui est ecrit", "que dit", "texte à l'écran", "texte a l'ecran", "lis la page",
                "lis l'écran", "lis l'ecran", "ocr", "lire l'écran", "lire l'ecran"),
      speak=False)
def lire_texte_ecran(nom: str = "", tout_l_ecran: bool = False) -> str:
    w = None if tout_l_ecran else (_find_window(nom) if nom else _foreground())
    if not tout_l_ecran and w is None:
        return "Je ne trouve pas cette fenêtre."
    texte = _ocr_text(w, limite=700)
    if not texte:
        return "Je ne vois aucun texte lisible."
    return f"Texte lu à l'écran : {texte}"


@tool("cliquer_texte", "Clique sur un mot ou une phrase affichés à l'écran, repérés par OCR (quand le bouton n'a pas de nom lisible).",
      {"texte": {"type": "string", "description": "Texte visible sur lequel cliquer"},
       "nom": {"type": "string", "description": "Application visée ; vide = fenêtre active"}},
      required=("texte",),
      keywords=("clique sur le texte", "clique sur le mot", "clique sur la phrase"),
      confirm=_confirm_clic)
def cliquer_texte(texte: str, nom: str = "") -> str:
    return _click_text(texte, nom) or f"Je ne trouve pas « {texte} » à l'écran."
