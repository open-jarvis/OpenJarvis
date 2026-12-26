# Hydro — reste à faire et remarques

Notes de travail pour la suite de l'assistant vocal mains libres.
L'implémentation de base est livrée sur la branche `voice-assistant-hydro`
(commit `lxtn`) : canal `VoiceChannel`, wake word LiveKit ONNX, capture micro
continue, commande `jarvis hydro`, documentation `docs/user-guide/voice-assistant.md`.

---

## 1. Étapes manuelles restantes (utilisateur)

### 1.1 Dépendances système

```bash
sudo apt install libportaudio2 espeak-ng
```

Sans `libportaudio2`, ni le micro ni la lecture audio ne fonctionnent
(diagnostic actuel de `jarvis hydro --check` : `PortAudio library not found`).

### 1.2 Entraînement du modèle wake word « hydro »

Étape unique, ~15 min sur le RTX 4080. Nécessite un compte LiveKit Cloud
gratuit pour la génération des échantillons TTS ; la détection est ensuite
100 % locale et offline.

```bash
# 1. Créer un projet gratuit sur https://cloud.livekit.io puis :
export LIVEKIT_URL=... LIVEKIT_API_KEY=... LIVEKIT_API_SECRET=...

# 2. Installer le CLI d'entraînement
uv tool install --python 3.13 "livekit-wakeword[train]"

# 3. Générer les échantillons, entraîner, évaluer
mkdir ~/hydro-wake && cd ~/hydro-wake
livekit-wakeword setup --wakeword "hydro" --language fr --eval
livekit-wakeword train --wakeword "hydro" --type standard
livekit-wakeword eval --wakeword "hydro"

# 4. Installer le modèle
mkdir -p ~/.openjarvis/wake_words
cp hydro.onnx ~/.openjarvis/wake_words/
```

### 1.3 Configuration

Dans `~/.openjarvis/config.toml` :

```toml
[channel.voice]
assistant_name = "Hydro"
wake_model_path = "~/.openjarvis/wake_words/hydro.onnx"

# Pour le chemin `jarvis serve` (optionnel) :
# [channel]
# enabled = true
# default_channel = "voice"
# default_agent = "orchestrator"
```

### 1.4 Validation

```bash
jarvis hydro --check   # les 4 lignes doivent passer au vert
jarvis hydro           # tester : « Hydro, quelle heure est-il ? »
```

Points à vérifier en conditions réelles :

- latence entre la fin de la question et le début de la réponse ;
- qualité de la transcription française en pièce bruyante / à distance ;
- comportement avec la Scarlett Solo (meilleure source que le micro webcam) ;
- faux positifs du wake word en usage quotidien → ajuster `wake_threshold`
  (0.5 → 0.7) ou ré-entraîner avec « hey hydro ».

---

## 2. Itérations suivantes (non implémentées)

### 2.1 Court terme

- **Persona Hydro** : créer `~/.openjarvis/personas/hydro/SOUL.md` avec des
  instructions de style vocal (réponses courtes, pas de markdown, ton
  conversationnel français), puis `persona_name = "hydro"` dans
  `[memory_files]`.
- **Service systemd user** : unité `~/.config/systemd/user/openjarvis-hydro.service`
  pour lancement automatique (service *user* obligatoire — l'accès micro est
  par utilisateur).
- **Choix du device de sortie** : `output_device` existe dans la config mais
  n'est pas encore honoré par la lecture (`play_wav` ne prend pas de device).

### 2.2 Moyen terme

- **Barge-in** (« Hydro stop » pendant qu'il parle) : exige une annulation
  d'écho acoustique (WebRTC AEC / speexdsp) car le micro entend les
  haut-parleurs. Chantier non trivial.
- **Indicateur frontend** : état idle/listening/thinking/speaking + bouton
  mute dans l'app desktop. Attention à ne pas doubler la lecture TTS entre
  le canal vocal et l'autoplay du frontend — un seul propriétaire de la
  lecture.
- **Réduction de bruit** (RNNoise) si la transcription souffre en conditions
  réelles.
- **Réponses streaming** : pipeliner la synthèse phrase par phrase comme le
  fait `jarvis chat --voice` (actuellement synthèse par chunks mais sans
  streaming token).

### 2.3 Sécurité à durcir avant usage quotidien

- **La voix n'est pas une authentification** : quiconque à portée de voix peut
  déclencher Hydro. La config actuelle active `file_write` et
  `code_interpreter` — une transcription erronée peut alors modifier des
  fichiers ou exécuter du code. Prévoir un profil d'outils restreint pour le
  canal vocal (lecture seule) ou une confirmation physique pour les actions
  mutantes.
- Aucun audio brut n'est persisté (ring buffer mémoire uniquement) — à
  conserver comme invariant.

---

## 3. Remarques diverses

### 3.1 Bugs préexistants sans rapport (constatés pendant le dev)

- `tests/core/test_rust_bridge.py::test_returns_rust_module` échoue ici :
  l'extension Rust native n'est pas compilée dans cet environnement
  (`make build` jamais exécuté).
- `tests/cli/test_cli.py::test_importing_cli_does_not_import_numpy` échoue :
  **bug latent réel du projet**. Quand torch est installé (requis par
  kokoro), la chaîne `tools/storage/colbert_backend` importe torch au niveau
  module, ce qui charge numpy dès `import openjarvis.cli`. Vérifié
  indépendant des changements Hydro. Mérite un fix séparé (import paresseux
  dans colbert_backend).

### 3.2 Décisions techniques prises

- **LiveKit WakeWord** plutôt qu'openWakeWord : détection 89 % vs 46 % au
  benchmark (à 0,5 fausse alerte/heure), inférence deux fois moins coûteuse,
  pipeline d'entraînement moderne compatible Python 3.12/CUDA 12.
  Compromis accepté : compte cloud gratuit pour la *génération* des
  échantillons (une fois) — la détection est ensuite locale pour toujours.
  openWakeWord reste possible via l'abstraction `WakeWordBackend` si un jour
  le strict local est exigé pour l'entraînement.
- **Hydro implémenté comme canal** (`VoiceChannel`) plutôt que boucle ad hoc :
  réutilise sessions, historique, mémoire, personas et routing d'agent de
  `JarvisSystem.wire_channel`.
- **« hydro » seul comme wake word** : mot court, risque de faux positifs.
  Fallback documenté : ré-entraîner « hey hydro » sans changement de code.
- **Pas de renommage du projet** : Hydro est le persona et le canal vocal ;
  le binaire reste `jarvis` et le projet OpenJarvis.

### 3.3 Environnement de cette machine

- Python 3.12 système / venv projet Python 3.13, RTX 4080, 24 cœurs, 31 Go RAM.
- ROS Jazzy installé : ses plugins pytest se chargent via `PYTHONPATH` et
  cassent la suite — lancer les tests avec `env -u PYTHONPATH uv run pytest`.
- Les extras `speech`/`voice` sont déjà synchronisés (faster-whisper, kokoro
  OK) ; `livekit-wakeword==2.2.0` installé et validé en inférence réelle
  (score 0.95 sur clip positif, 0.001 sur silence).
- Micros disponibles : webcam C920, Scarlett Solo USB (à privilégier),
  entrée ligne USB2.0 générique.
