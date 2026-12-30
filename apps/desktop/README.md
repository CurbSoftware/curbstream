# Control Room

Desktop GUI for the CurbStream pipeline. PySide6 + QtWebEngine: a Python core
drives `../../run.sh` and `../../scripts/encode-batch.sh` (never modified,
never reimplemented), and an HTML/CSS frontend renders inside an embedded
Chromium view. Shipped on Linux as an AppImage (`../../packaging/appimage.sh`)
and a Flatpak bundle (`../../packaging/flatpak.sh`).

## Develop

```bash
uv sync --extra dev          # creates .venv with PySide6 + pytest + pyinstaller
uv run python -m controlroom                     # launch the app
uv run python -m controlroom --screenshot all --out ../../screenshots  # offscreen render of every view
uv run pytest                                     # headless unit + runner tests
```

The frontend runs in any browser during development:
`python -m http.server -d frontend 8765` then open
`http://localhost:8765/?mock=1` — `mock.js` stands in for the bridge with
recorded fixture data.

Bridge contract (slots, signals, payload shapes): see `BRIDGE.md`.

Design system: `frontend/css/tokens.css` — tokens extracted from
curbsoftware.com; fonts in `frontend/assets/fonts/` are the site's exact
woff2 files (SIL Open Font License, texts alongside).

## Package

### Linux AppImage

```bash
packaging/appimage.sh        # from the repo root (or anywhere; it locates itself)
```

Builds the AppImage end to end and smoke-tests it:

1. renders `packaging/icon-512.png` from `frontend/assets/icon.svg` (via
   the venv's QtSvg; re-rendered when the SVG changes),
2. runs PyInstaller (`--onedir --windowed`) with the frontend and a copy
   of the engine (`run.sh`, `scripts/`, `.env.example`, `README.md` plus a
   generated `ENGINE_MANIFEST`: git commit, run.sh sha256, build date)
   bundled under `share/curbstream/`, and hard-fails if
   `QtWebEngineProcess` was not collected,
3. assembles the AppDir (launcher in `usr/bin`,
   `com.curbsoftware.CurbStream.desktop`, metainfo XML
   `com.curbsoftware.CurbStream.metainfo.xml`, hicolor icon) and runs
   linuxdeploy (+ qt plugin, cached in `packaging/cache/`, gitignored) in an
   isolated temporary deploy directory (`HOME`, `LDAI_OUTPUT`, optional
   `LDAI_RUNTIME_FILE`). `AppRun` exports `QTWEBENGINE_DISABLE_SANDBOX=1` and
   `--no-sandbox --disable-dev-shm-usage` — the Chromium sandbox cannot
   work under AppImage/FUSE,
4. smoke-tests the freshly produced image (`--list-views` and
   `--appimage-extract-and-run --screenshot dashboard` must produce a
   non-empty PNG) before moving it onto `APPIMAGE_PATH`.

Needs the dev venv (`uv sync --extra dev`) and network on the first run
for linuxdeploy; no FUSE required (`APPIMAGE_EXTRACT_AND_RUN` everywhere).
Offline, the script still builds the bundle and AppDir and prints the
remaining manual steps. Output:
`packaging/CurbStream-<version>-x86_64.AppImage` (gitignored, as is the
AppDir); `packaging/icon-512.png` is committed.

### Linux Flatpak

```bash
packaging/flatpak.sh         # requires flatpak, flatpak-builder, and runtime 25.08
```

Packages the same PyInstaller bundle with `packaging/com.curbsoftware.CurbStream.yml`
and `packaging/com.curbsoftware.CurbStream.metainfo.xml` against
`org.freedesktop.Platform//25.08` (which already ships `ffmpeg`, `ffprobe`,
`python3`, `bash`, `coreutils`, `util-linux`, and the QtWebEngine runtime
libraries). Sandbox permissions grant `--device=all` and `--filesystem=host`.
Output: `packaging/CurbStream-<version>-x86_64.flatpak` (gitignored).

```bash
flatpak install --user packaging/CurbStream-0.1.0-x86_64.flatpak
flatpak run com.curbsoftware.CurbStream
```

Both packaged formats treat the installed engine tree as read-only: engine
settings persist to `~/.config/curbstream/engine.env`, and default working
directories resolve under `~/Videos/curbstream`.

## Windows

The GUI runs native on Windows; the engines run inside WSL2 (the Python
side never needs a Windows ffmpeg). One-time setup:

```powershell
wsl --install -d Ubuntu                      # elevated PowerShell, then reboot
wsl -d Ubuntu sudo apt install -y ffmpeg python3
uv sync --extra dev                          # in apps/desktop
uv run python -m controlroom
```

- **Paths are WSL-canonical**: settings hold Linux paths because that is
  what run.sh sees. Directories picked in a dialog (`C:\...` or a
  `\\wsl.localhost\...` browse) are stored translated (`/mnt/c/...` or the
  in-distro path); the GUI reads logs, the library and disk usage back
  through the matching Windows path.
- **Distro selection**: the default distro is used; pin another via
  `"wsl_distro": "Debian"` in `~/.config/curbstream/app.json`
  (Linux: `$XDG_CONFIG_HOME/curbstream/app.json`).
- **Cancellation** kills the WSL-side process group (`pkill -g`), not just
  the wsl.exe relay, so no encode keeps running behind the GUI.
- **Hardware**: nvenc works under WSL2 with recent NVIDIA drivers; vaapi
  and videotoolbox do not apply on Windows. `--check` reports the truth.

Build: `pwsh packaging/windows.ps1` (from anywhere; it locates itself)
mirrors appimage.sh — QtSvg-rendered icon wrapped in an ICO, PyInstaller
`--onedir --windowed`, the engine under `share/`, an offscreen screenshot
smoke, and produces `packaging/curbstream-windows-x64.zip`, a
portable zip: unpack and run, no installer. CI builds Linux AppImage, Linux
Flatpak, and Windows portable zip (`.github/workflows/release.yml`) on `v*`
tags.

**Manual test checklist** (GitHub's Windows runners cannot run WSL2, so
the real engine path is not CI-covered): with WSL2 + Ubuntu + ffmpeg
installed — run the systems check; encode the AGENTS.md lavfi clip with
roots on `/mnt/c/...` and on `~/...`; cancel mid-encode and confirm
`pgrep -f run.sh` is empty inside the distro; tail a log; verify a package
from the library view; open one in a player.

Known limits: roots on mapped network drives are not visible inside WSL;
paths under the WSL filesystem (`~/...`) are read back over the 9p bridge,
which is slower than `/mnt/c` for large library scans.

