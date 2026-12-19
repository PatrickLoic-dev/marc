# Marc

Assistant vocal personnel, **100 % local**, pour Windows. Il vit dans la zone de notification ; quand on dit « Marc »,
un orbe 3D apparaît en bas à droite de l'écran avec une bulle de réponse, puis disparaît après quelques secondes
d'inactivité. Pas de chat, pas de fenêtre, pas de fond.

- **Interface** : Electron + Three.js (orbe animé, bulle de texte synchronisée avec la voix)
- **Cerveau** : sidecar Python (FastAPI + WebSocket) ; règles vocales instantanées, puis un modèle local via
  [Ollama](https://ollama.com) (`qwen2.5:3b` par défaut) pour les demandes ouvertes
- **Voix** : [Vosk](https://alphacephei.com/vosk/) (mot de réveil « Marc », exécution anticipée, « stop »),
  [faster-whisper](https://github.com/SYSTRAN/faster-whisper) chargé à la demande, [Piper](https://github.com/rhasspy/piper) pour parler
- Aucune donnée ne quitte la machine (hors météo et recherche web quand tu les demandes)

## Ce que Marc sait faire

58 outils, appelés par des règles vocales (réponse en quelques centaines de millisecondes) ou par le modèle :

| Domaine | Exemples |
| --- | --- |
| Système | volume, heure, météo, ouvrir/fermer une application, infos système, captures d'écran |
| Médias | pause, piste suivante, relancer une chanson, recherche Spotify |
| Fichiers | lister, ouvrir, lire, copier, déplacer, supprimer (corbeille), rechercher |
| Écran | lister/activer des fenêtres, lire et cliquer des éléments (UI Automation), lire le texte à l'écran (OCR) |
| Mémoire | souvenirs, rappels et minuteurs, routines (« quand je dis X, fais Y »), brief du matin |
| Auto-amélioration | historique résumé entre les sessions, revue nocturne des échecs avec propositions à valider, création de nouveaux outils |

Les actions risquées (supprimer, fermer, cliquer sur « Valider »…) demandent une **confirmation vocale**. Marc ne tape jamais
dans un champ de mot de passe et ne mémorise aucun secret.

## Installation

Prérequis : Windows 10/11, [Node.js](https://nodejs.org), Python 3.11+, [Ollama](https://ollama.com).

```powershell
# Interface
npm install

# Sidecar Python
python -m venv sidecar\.venv
sidecar\.venv\Scripts\pip install -r sidecar\requirements.txt

# Modèle de langage local (~2 Go)
ollama pull qwen2.5:3b

# Configuration (facultatif : tout a une valeur par défaut)
copy .env.example .env
```

Les modèles vocaux ne sont pas dans le dépôt (dossier `models/`, ignoré par git). À télécharger une fois :

- **Vosk** : `vosk-model-small-fr-0.22` (~41 Mo) depuis <https://alphacephei.com/vosk/models>, à décompresser dans `models/vosk/`
- **Piper** : `fr_FR-tom-medium` (et facultativement `fr_FR-siwis-medium`), fichiers `.onnx` et `.onnx.json`, depuis
  <https://huggingface.co/rhasspy/piper-voices> (dossier `fr/fr_FR`), à placer dans `models/piper/`
- **Whisper** : téléchargé automatiquement au premier usage (modèle `base`)

## Installateur Windows

Pour fabriquer un installateur (`dist\Marc-Setup-0.1.0.exe`, ~88 Mo) :

```powershell
npm run dist
```

L'installateur copie l'application dans `%LOCALAPPDATA%\Programs\Marc` (sans droits administrateur, dossier au choix). Au **premier
lancement**, Marc demande l'accord pour télécharger ses composants dans `%LOCALAPPDATA%\Marc` : environnement Python
(~600 Mo), modèle Vosk (42 Mo), voix Piper (64 Mo) et, si Ollama est installé, `qwen2.5:3b` (~2 Go). Les téléchargements
interrompus reprennent au lancement suivant. **Python 3.10 à 3.13 doit être installé** sur le PC ; Ollama est à installer
séparément (<https://ollama.com/download>).

Installé, les données (`data\`), les modèles et le fichier `.env` vivent dans `%LOCALAPPDATA%\Marc` : une mise à jour ou une
désinstallation ne les supprime pas. Le programme n'est pas signé : Windows SmartScreen peut afficher un avertissement.

## Lancer (développement)

```powershell
npm start
```

| Raccourci | Action |
| --- | --- |
| `Ctrl+Alt+M` | réveiller / masquer Marc |
| `Ctrl+Alt+S` | faire taire Marc |
| `Ctrl+Shift+T` | entrée texte cachée (tests) |
| `Ctrl+Alt+Q` | quitter |

Le menu de la zone de notification permet aussi de couper le micro et d'activer le lancement au démarrage de Windows
(désactivé par défaut).

## Exemples

« Marc, monte le volume à 40 » · « Marc, ouvre Chrome » · « Marc, rappelle-moi dans dix minutes d'appeler Paul » ·
« Marc, que vois-tu à l'écran ? » · « Marc, lis le texte à l'écran » · « Marc, de quoi on a parlé ? » ·
« Marc, crée un outil qui convertit des euros en francs CFA » · « Marc, stop »

## Configuration (`.env`)

| Variable | Défaut | Rôle |
| --- | --- | --- |
| `MARC_LOCAL_MODEL` | `qwen2.5:3b` | modèle Ollama |
| `MARC_CITY` | `Douala` | ville de la météo et du brief |
| `MARC_PROACTIVE` | `1` | rappels, brief du matin, alerte batterie |
| `MARC_WAKE_GATE` | `1` | Whisper seulement après « Marc » entendu par Vosk |
| `MARC_WHISPER_IDLE` | `600` | secondes avant de décharger Whisper (`0` = toujours chargé) |
| `MARC_BARGE_IN` | `1` | « Marc, stop » pendant qu'il parle |
| `MARC_MIC_DEVICE` | micro Windows | forcer un micro (index ou nom) |
| `MARC_DEBUG` | `0` | niveaux du micro et traces détaillées |

Les données personnelles (souvenirs, rappels, journal, résumés, outils créés) sont dans `data/`, en JSON lisible,
ignoré par git.

## Tests

```powershell
sidecar\.venv\Scripts\python tests\run_tests.py
```

Les tests n'ont pas besoin d'Ollama et n'utilisent que des données temporaires.

## Limites connues

- Windows uniquement (UI Automation, OCR Windows, winmm).
- Le modèle de 3 milliards de paramètres se trompe parfois : voilà pourquoi les commandes courantes passent par des règles
  et non par lui.
- La voix Piper reste peu naturelle ; Spotify ne peut pas lancer une chanson précise sans son API officielle.
- Testé surtout avec des voix de synthèse ; le taux de réveil réel dépend du micro et du bruit ambiant.
