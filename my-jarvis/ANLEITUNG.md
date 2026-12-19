# Mein Jarvis – britischer Butler, spricht Englisch

Jarvis läuft komplett lokal auf deinem Computer (keine Cloud, kein API-Key):

- **Gehirn:** Ollama-Sprachmodell (`qwen3.5:9b`)
- **Ohren:** faster-whisper (Spracherkennung, Englisch)
- **Stimme:** Kokoro `bm_george` – ältere, britische Männerstimme, etwas langsamer gestellt
- **Persönlichkeit:** würdevoller englischer Butler mit trockenem Humor (`personas/butler/SOUL.md`)

## Installation

1. OpenJarvis herunterladen und diesen Ordner `my-jarvis` hineinlegen:
   ```bash
   git clone https://github.com/open-jarvis/OpenJarvis.git
   ```
   → den Ordner `my-jarvis` nach `OpenJarvis/my-jarvis` kopieren.

2. Installieren:
   - **Mac / Linux:** `cd OpenJarvis && bash my-jarvis/install.sh`
   - **Windows (PowerShell):** `cd OpenJarvis; powershell -ExecutionPolicy Bypass -File my-jarvis\install.ps1`

3. Starten:
   - **Mac / Linux:** `bash my-jarvis/start.sh`
   - **Windows:** `powershell -ExecutionPolicy Bypass -File my-jarvis\start.ps1`

## Benutzung

- **Enter drücken → auf Englisch sprechen → kurz still sein.** Jarvis antwortet laut.
- Oder einfach etwas tippen und Enter.
- `/quit` beendet, `/clear` löscht den Verlauf.

## Anpassen

| Was | Wo |
|---|---|
| Andere Stimme | `config.toml` → `voice_id` (`bm_george`, `bm_lewis`, `bm_daniel`, `bm_fable`) |
| Sprechtempo | `voice_speed` (0.85 = gemütlicher, 1.0 = normal) |
| Anrede („sir“, „Master …“) | `personas/butler/USER.md` |
| Charakter | `personas/butler/SOUL.md` |
| Schwacher PC | `default_model = "qwen3.5:4b"` und `model = "base"` |

Nach Änderungen `install.sh` / `install.ps1` erneut ausführen (oder die Dateien direkt in `~/.openjarvis/` bearbeiten).

Mikrofon-Zugriff muss für das Terminal erlaubt sein (macOS: Systemeinstellungen → Datenschutz → Mikrofon).
