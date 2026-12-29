<p align="center">
  <img src="src/kde_overlay_translator/assets/icons/128x128/io.github.knyslys.PenguinParser.png" alt="Penguin Parser" width="96" height="96">
</p>

<h1 align="center">Penguin Parser</h1>

<p align="center">
  Native <strong>Linux / Wayland / KDE Plasma 6</strong> overlay game translator powered by <strong>Tesseract OCR</strong> and <strong>Antigravity / ChatGPT</strong> LLMs.
</p>

---

## Features

- **Native Wayland Overlay (`LayerShellQt`)**: Renders on KWin's `overlay` layer without stealing keyboard focus from your game. Auto-fits long text, supports smooth mouse-wheel scrolling for lore/item walls, and includes an optional click-through mode.
- **Screenshot-like Zone Picker**: Drag a box around any dialogue box, quest log, or HUD element — Penguin Parser captures and translates it **immediately** on release.
- **Instant PipeWire Screen Capture**: Uses KDE's XDG `ScreenCast` Portal with a saved restore token (authorize once, auto-restores on future launches) with HiDPI scaling support and a KDE Spectacle fallback.
- **Tesseract OCR with Game-Text Preprocessing**: Automatically upscales, inverts bright-on-dark game dialogue boxes, enhances contrast, and offers binarization presets for noisy translucent backgrounds.
- **Streaming Translations**: Streams tokens live into the overlay as they arrive (OpenAI API SSE & Antigravity live output).
- **Auto-Watch Mode**: Hands-free continuous subtitle mode that detects visual changes in the zone, waits for typewriter text animations to settle, skips duplicate frames/text, and translates new lines automatically.
- **Per-Game Profiles & Glossary**: Save separate reading zones, OCR presets, languages, context hints, and custom term glossaries (e.g. `ルフィ = Luffy`) for every game.
- **Dedicated Global Shortcuts Window**: Customize all global hotkeys directly inside Penguin Parser (backed natively by KDE Plasma `KGlobalAccel` with zero KDE popups).
- **Multiple LLM Providers with Browser Sign-In**:
  1. **Antigravity (Subscription)** — Web browser sign-in via the official Antigravity CLI (`agy`).
  2. **ChatGPT (Subscription)** — Web browser sign-in via OpenAI's official Codex OAuth flow (`OPENAI_API_KEY` is ignored so subscription quota is used).
  3. **ChatGPT (OpenAI API)** — Direct API calls with SSE token streaming.

---

## Installation

### Option 1: Flatpak (Recommended)

The Flatpak bundle includes **PySide6**, **LayerShellQt**, **Tesseract OCR + 11 language packs** (`eng`, `jpn`, `jpn_vert`, `chi_sim`, `chi_tra`, `kor`, `rus`, `deu`, `fra`, `spa`, `lit`), and **OpenAI Codex** for zero-setup ChatGPT browser sign-in.

1. Download the latest `penguin-parser-x86_64.flatpak` from the [GitHub Releases](https://github.com/knyslys/penguin-parser/releases) page.
2. Install it (either double-click to open in **KDE Discover**, or run):
   ```bash
   flatpak remote-add --user --if-not-exists flathub https://dl.flathub.org/repo/flathub.flatpakrepo
   flatpak install --user penguin-parser-x86_64.flatpak
   ```
3. Launch **Penguin Parser** from your KDE Application Launcher (or run `flatpak run io.github.knyslys.PenguinParser`).

> **Note for Antigravity (Subscription) in Flatpak:** If you have `agy` installed on your host system, Penguin Parser automatically detects Flatpak and invokes `agy` via `flatpak-spawn --host` with no extra setup.

### Option 2: Run from Source (Fedora KDE Plasma 6)

1. Clone the repository:
   ```bash
   git clone https://github.com/knyslys/penguin-parser.git
   cd penguin-parser
   ```
2. Install system dependencies (most are pre-installed on Fedora KDE Plasma 6):
   ```bash
   sudo dnf install python3-pyside6 layer-shell-qt python3-pillow python3-dbus-next python3-httpx \
     python3-gobject gstreamer1-plugin-pipewire tesseract tesseract-langpack-eng
   ```
   *(Add extra Tesseract language packs as needed, e.g. `tesseract-langpack-jpn`, `tesseract-langpack-rus`, `tesseract-langpack-deu`, `tesseract-langpack-fra`, `tesseract-langpack-spa`.)*
3. Run:
   ```bash
   ./run.sh
   ```
   *(Or start minimized in the KDE system tray with `./run.sh --minimized`.)*

### Option 3: Build the Flatpak Locally

```bash
sudo dnf install flatpak-builder
./packaging/flatpak/build-flatpak.sh
flatpak install --user penguin-parser-x86_64.flatpak
```

---

## Usage Guide

### 1. Choose & Sign In to an LLM Provider
1. Click **⚙ Settings…** in the top-right corner of Penguin Parser and open the **LLM Providers** tab.
2. Pick your provider:
   - **Antigravity (Subscription)**: Click **Sign in via Web Browser…** to sign in with your Google / Antigravity account.
   - **ChatGPT (Subscription)**: Click **Sign in with ChatGPT (Web Browser)…** to sign in at `auth.openai.com`.
   - **ChatGPT (OpenAI API Key)**: Paste your `sk-...` key (or export `OPENAI_API_KEY`) and pick a model such as `gpt-4o-mini` or `gpt-5-mini`.
3. Click **Test Active Provider** to confirm everything works, then click **Save & Close**.

### 2. Connect Screen Capture (One-Time)
- Click **Connect Capture** and select your monitor or game window in KDE's permission dialog.
- KDE saves a restore token so Penguin Parser reconnects silently on every future launch.

### 3. Translate While Playing
- **Select Reading Zone** (`Ctrl+Alt+S`): Drag a rectangle over the dialogue box or HUD text. As soon as you release the mouse, Penguin Parser captures, runs OCR, and streams the translation into the overlay.
- **Read Selected Zone** (`Ctrl+Alt+T`): Re-reads and translates the current zone whenever new text appears.
- **Auto-Watch Mode** (`Ctrl+Alt+W`): Toggles hands-free continuous monitoring — great for visual novels and JRPG cutscenes.
- **Toggle Overlay** (`Ctrl+Alt+H`): Shows or hides the overlay (it stays visible until toggled).
- **Toggle Original OCR Text** (`Ctrl+Alt+O` or **OCR Text: ON/OFF** button): Live-toggles showing the extracted OCR source text beneath the translation.
- **Scroll long translations**: Hover the overlay and scroll with your mouse wheel (keyboard focus stays in your game). For mouse-heavy games, enable **Click-through overlay** in **⚙ Settings… → Capture, Overlay & Shortcuts**.

### 4. Per-Game Profiles & Custom Glossaries
- Use the **Game Profile** bar at the top to create a profile per game (`New…` / `Duplicate`).
- Each profile remembers its own reading zone, source/target languages, Tesseract OCR language & preprocessing preset, game context hint, and **Game Glossary** (`Settings → Translation & OCR`), e.g.:
  ```text
  ルフィ = Luffy
  魔王 = Demon Lord
  ```

### 5. Customizing Global Shortcuts
- Click **Edit Shortcuts…** in the main window (or **Change Global Shortcuts…** in the system tray menu) to open Penguin Parser's dedicated shortcuts window.
- Click any shortcut box, press your desired key combination (e.g. `F8`, `Alt+Q`, `Ctrl+Shift+T`), and click **Save & Apply** — changes take effect immediately.

### 6. CLI / Gamepad Macro Control
Trigger actions from scripts, Steam Input, or custom shortcuts:
```bash
# Running from source:
./run.sh --ctl read | select | watch | toggle | toggle_ocr | scroll_up | scroll_down | status

# Running as Flatpak:
flatpak run io.github.knyslys.PenguinParser --ctl read
```

---

## Tips

- **Game display mode**: Run games in **Borderless Fullscreen** or **Windowed** mode (or via Gamescope) for the cleanest Wayland overlay compositing.
- **Extra OCR languages (Flatpak)**: Drop any additional `.traineddata` file from [tessdata_fast](https://github.com/tesseract-ocr/tessdata_fast) into `~/.var/app/io.github.knyslys.PenguinParser/data/penguin-parser/tessdata/` and enter its language code in **Settings → Translation & OCR**.

## License

MIT License — see [LICENSE](LICENSE).
