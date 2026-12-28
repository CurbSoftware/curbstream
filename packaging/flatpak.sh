#!/usr/bin/env bash
# Build the CurbStream Flatpak bundle.
#
#   packaging/flatpak.sh
#
# Produces packaging/CurbStream-<version>-x86_64.flatpak using
# org.freedesktop.Platform//25.08 (which already provides ffmpeg, ffprobe,
# python3, bash, coreutils, util-linux, and QtWebEngine runtime libraries).
#
# Requirements: apps/desktop/.venv, flatpak, flatpak-builder, and
# org.freedesktop.Platform//25.08 + org.freedesktop.Sdk//25.08 installed.

set -Eeuo pipefail

PKG_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "$PKG_DIR/.." && pwd)"
DESKTOP_APP="$REPO/apps/desktop"
VENV_PY="$DESKTOP_APP/.venv/bin/python"
APP_NAME="curbstream"
APP_ID="com.curbsoftware.CurbStream"
DIST="$DESKTOP_APP/dist/$APP_NAME"
SHARE="share/$APP_NAME"
APP_VERSION="$(sed -n 's/^version = "\([^"]*\)"/\1/p' "$DESKTOP_APP/pyproject.toml" | head -n1)"
FLATPAK_PATH="$PKG_DIR/CurbStream-${APP_VERSION}-x86_64.flatpak"

log() { printf '\n==> %s\n' "$*"; }
die() { printf 'FATAL: %s\n' "$*" >&2; exit 1; }

[[ -x "$VENV_PY" ]] || die "no venv python at $VENV_PY — run: cd apps/desktop && uv sync --extra dev"
[[ -n "$APP_VERSION" ]] || die "no version in $DESKTOP_APP/pyproject.toml"
[[ -f "$REPO/run.sh" ]] || die "run.sh not found at $REPO"
command -v flatpak >/dev/null 2>&1 || die "flatpak not found"
command -v flatpak-builder >/dev/null 2>&1 || die "flatpak-builder not found"

render_icon() {
  local svg="$DESKTOP_APP/frontend/assets/icon.svg" out="$PKG_DIR/icon-512.png"
  [[ -f "$svg" ]] || die "icon source missing: $svg"
  if [[ -s "$out" && ! "$svg" -nt "$out" ]]; then return 0; fi
  log "rendering $out from icon.svg"
  QT_QPA_PLATFORM=offscreen "$VENV_PY" - "$svg" "$out" <<'PY'
import sys
from PySide6.QtCore import Qt
from PySide6.QtGui import QImage, QPainter
from PySide6.QtSvg import QSvgRenderer

svg, out = sys.argv[1], sys.argv[2]
renderer = QSvgRenderer(svg)
image = QImage(512, 512, QImage.Format_ARGB32)
image.fill(Qt.transparent)
painter = QPainter(image)
renderer.render(painter)
painter.end()
if not image.save(out, "PNG"):
    sys.exit("could not write " + out)
PY
}

build_bundle() {
  if [[ "${SKIP_PYINSTALLER:-0}" == "1" && -x "$DIST/$APP_NAME" && -f "$DIST/$SHARE/engine/run.sh" ]]; then
    log "reusing existing PyInstaller bundle at $DIST"
    return 0
  fi
  log "pyinstaller build (this takes a few minutes)"
  (
    cd "$DESKTOP_APP"
    .venv/bin/pyinstaller --noconfirm --windowed --onedir \
      --name "$APP_NAME" \
      --paths src \
      --add-data "frontend:$SHARE/frontend" \
      --add-data "$REPO/run.sh:$SHARE/engine" \
      --add-data "$REPO/scripts:$SHARE/engine/scripts" \
      --add-data "$REPO/.env.example:$SHARE/engine" \
      --add-data "$REPO/README.md:$SHARE/engine" \
      "$PKG_DIR/entry.py"
  )

  local helper
  helper="$(find "$DIST" -type f -name QtWebEngineProcess -print -quit)"
  [[ -n "$helper" ]] || die "QtWebEngineProcess not found under $DIST"
  chmod +x "$helper"

  if [[ -d "$DIST/_internal/$SHARE" && ! -d "$DIST/$SHARE" ]]; then
    mkdir -p "$DIST/share"
    mv "$DIST/_internal/$SHARE" "$DIST/$SHARE"
  fi
  local engine="$DIST/$SHARE/engine"
  [[ -f "$engine/run.sh" ]] || die "engine copy missing at $engine"
  chmod +x "$engine/run.sh" "$engine/scripts/encode-batch.sh"
  {
    echo "git-$(git -C "$REPO" rev-parse --short HEAD 2>/dev/null || echo unknown) \
run.sh=sha256:$(sha256sum "$engine/run.sh" | cut -c1-12) \
built=$(date +%F)"
  } > "$engine/ENGINE_MANIFEST"
}

main() {
  render_icon
  build_bundle

  FLATPAK_STAGE="$(mktemp -d "$PKG_DIR/.flatpak-stage-XXXXXXXX")"
  local build_dir="$PKG_DIR/flatpak-build"
  local repo_dir="$PKG_DIR/flatpak-repo"
  trap 'rm -rf -- "$FLATPAK_STAGE"' EXIT

  log "staging Flatpak sources"
  cp -a "$DIST" "$FLATPAK_STAGE/bundle"
  cp -f "$PKG_DIR/icon-512.png" "$FLATPAK_STAGE/icon-512.png"
  cp -f "$DESKTOP_APP/frontend/assets/icon.svg" "$FLATPAK_STAGE/icon.svg"
  cp -f "$PKG_DIR/$APP_ID.metainfo.xml" "$FLATPAK_STAGE/$APP_ID.metainfo.xml"
  cp -f "$PKG_DIR/$APP_ID.yml" "$FLATPAK_STAGE/$APP_ID.yml"

  cat > "$FLATPAK_STAGE/curbstream-launcher" <<'LAUNCHER'
#!/usr/bin/env bash
export QTWEBENGINE_DISABLE_SANDBOX=1
export QTWEBENGINE_CHROMIUM_FLAGS="${QTWEBENGINE_CHROMIUM_FLAGS:+$QTWEBENGINE_CHROMIUM_FLAGS }--no-sandbox --disable-dev-shm-usage"
exec /app/lib/curbstream/curbstream "$@"
LAUNCHER
  chmod +x "$FLATPAK_STAGE/curbstream-launcher"

  cat > "$FLATPAK_STAGE/curbstream.desktop" <<DESKTOP
[Desktop Entry]
Type=Application
Name=CurbStream
GenericName=HLS Video Pipeline
Comment=Turn any video into adaptive-bitrate HLS
Exec=curbstream
Icon=curbstream
Categories=AudioVideo;Video;
StartupWMClass=curbstream
Terminal=false
DESKTOP

  log "running flatpak-builder"
  rm -rf "$build_dir" "$repo_dir"
  flatpak-builder --force-clean --disable-rofiles-fuse \
    --default-branch=stable \
    --state-dir="$PKG_DIR/.flatpak-builder" \
    --repo="$repo_dir" \
    "$build_dir" \
    "$FLATPAK_STAGE/$APP_ID.yml"

  log "exporting single-file Flatpak bundle"
  rm -f "$FLATPAK_PATH.tmp"
  flatpak build-bundle "$repo_dir" "$FLATPAK_PATH.tmp" "$APP_ID" stable
  mv -f "$FLATPAK_PATH.tmp" "$FLATPAK_PATH"
  printf 'Flatpak: %s  (%s)\n' "$FLATPAK_PATH" "$(du -h "$FLATPAK_PATH" | cut -f1)"

  rm -rf "$build_dir" "$repo_dir" "$PKG_DIR/.flatpak-builder" "$FLATPAK_STAGE"
  trap - EXIT
  log "done"
}

main
