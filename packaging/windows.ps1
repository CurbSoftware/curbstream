# Build the Control Room Windows zip.
#
#   pwsh packaging/windows.ps1
#
# Mirrors packaging/appimage.sh step for step: render the icon, PyInstaller
# onedir --windowed with the engine bundled under share/, relocate _internal/
# share, write ENGINE_MANIFEST, smoke-test the frozen exe offscreen, then
# package. Output is a portable zip (videohls-controlroom-windows-x64.zip) —
# the AppImage philosophy: unpack anywhere and run, no installer.
#
# Requirements: apps/desktop/.venv (cd apps/desktop; uv sync --extra dev),
# git on PATH. The app itself needs WSL2 on the target machine; see
# apps/desktop/README.md.

$ErrorActionPreference = 'Stop'

$PKG_DIR   = $PSScriptRoot
$REPO      = (Resolve-Path (Join-Path $PKG_DIR '..')).Path
$DESKTOP_APP = Join-Path $REPO 'apps/desktop'
$VENV_PY   = Join-Path $DESKTOP_APP '.venv/Scripts/python.exe'
$PYINSTALLER = Join-Path $DESKTOP_APP '.venv/Scripts/pyinstaller.exe'
$APP_NAME  = 'videohls-controlroom'
$DIST      = Join-Path $DESKTOP_APP "dist/$APP_NAME"
$SMOKE     = Join-Path $PKG_DIR 'smoke'
$SHARE     = "share/$APP_NAME"
$ICON_PNG  = Join-Path $PKG_DIR 'icon-256.png'
$ICON_ICO  = Join-Path $PKG_DIR 'icon.ico'
$ZIP       = Join-Path $PKG_DIR "$APP_NAME-windows-x64.zip"

function Log($msg) { Write-Host "`n==> $msg" -ForegroundColor Cyan }
function Die($msg) { Write-Host "FATAL: $msg" -ForegroundColor Red; exit 1 }

if (-not (Test-Path $VENV_PY)) {
  Die "no venv python at $VENV_PY - run: cd apps/desktop; uv sync --extra dev"
}
if (-not (Test-Path (Join-Path $REPO 'run.sh'))) { Die "run.sh not found at $REPO" }

# --- icon: SVG -> PNG -> ICO (QtSvg + a 22-byte PNG-in-ICO container) -------

function Render-Icon {
  $svg = Join-Path $DESKTOP_APP 'frontend/assets/icon.svg'
  if (-not (Test-Path $svg)) { Die "icon source missing: $svg" }
  $stale = -not (Test-Path $ICON_ICO) -or
    (Get-Item $svg).LastWriteTime -gt (Get-Item $ICON_ICO).LastWriteTime
  if (-not $stale) { return }
  Log "rendering $ICON_ICO from icon.svg"
  $env:QT_QPA_PLATFORM = 'offscreen'
  @'
import struct, sys
from PySide6.QtCore import Qt
from PySide6.QtGui import QImage, QPainter
from PySide6.QtSvg import QSvgRenderer

svg, png, ico = sys.argv[1], sys.argv[2], sys.argv[3]
renderer = QSvgRenderer(svg)
image = QImage(256, 256, QImage.Format_ARGB32)
image.fill(Qt.transparent)
painter = QPainter(image)
renderer.render(painter)
painter.end()
if not image.save(png, "PNG"):
    sys.exit("could not write " + png)
# PNG-in-ICO (Vista+): 6-byte header + one 16-byte directory entry + blob.
blob = open(png, "rb").read()
header = struct.pack("<HHH", 0, 1, 1)          # reserved, type=icon, count=1
entry = struct.pack("<BBBBHHII", 0, 0, 0, 0,   # 0 width/height byte = 256
                    1, 32, len(blob), 22)      # planes, bpp, size, offset
open(ico, "wb").write(header + entry + blob)
'@ | & $VENV_PY - $svg $ICON_PNG $ICON_ICO
  if ($LASTEXITCODE -ne 0) { Die "icon render failed" }
}

# --- PyInstaller onedir build -------------------------------------------------

function Build-Bundle {
  Log "pyinstaller build (this takes a few minutes)"
  # Run from apps/desktop like appimage.sh: --paths src is relative and the
  # generated .spec lands next to pyproject.toml, as on Linux.
  Push-Location $DESKTOP_APP
  try {
    & $PYINSTALLER --noconfirm --windowed --onedir `
      --name $APP_NAME `
      --paths src `
      --icon $ICON_ICO `
      --add-data "$DESKTOP_APP/frontend;$SHARE/frontend" `
      --add-data "$REPO/run.sh;$SHARE/engine" `
      --add-data "$REPO/scripts;$SHARE/engine/scripts" `
      --add-data "$REPO/.env.example;$SHARE/engine" `
      --add-data "$REPO/README.md;$SHARE/engine" `
      (Join-Path $PKG_DIR 'entry.py')
    if ($LASTEXITCODE -ne 0) { Die "pyinstaller failed" }
  } finally {
    Pop-Location
  }

  # The #1 WebEngine packaging failure is a missing helper process.
  $helper = Get-ChildItem -Path $DIST -Recurse -Filter 'QtWebEngineProcess.exe' |
    Select-Object -First 1
  if (-not $helper) {
    Die "QtWebEngineProcess.exe not found under $DIST - QtWebEngine was not collected; the app would render a blank window."
  }

  # PyInstaller 6 lands --add-data under _internal/, but the frozen app
  # resolves share/ relative to the bundle root (sys.prefix.parent).
  $internalShare = Join-Path $DIST "_internal/$SHARE"
  $rootShare = Join-Path $DIST $SHARE
  if ((Test-Path $internalShare) -and -not (Test-Path $rootShare)) {
    New-Item -ItemType Directory -Force -Path (Join-Path $DIST 'share') | Out-Null
    Move-Item $internalShare $rootShare
  }
  $engine = Join-Path $DIST "$SHARE/engine"
  if (-not (Test-Path (Join-Path $engine 'run.sh'))) { Die "engine copy missing at $engine" }
  $short = 'unknown'
  $gitShort = git -C $REPO rev-parse --short HEAD 2>$null
  if ($LASTEXITCODE -eq 0 -and $gitShort) { $short = $gitShort.Trim() }
  $sha = (Get-FileHash (Join-Path $engine 'run.sh') -Algorithm SHA256).Hash
  $manifest = "git-$short run.sh=sha256:$($sha.Substring(0, 12).ToLower()) built=$(Get-Date -Format yyyy-MM-dd)"
  Set-Content -Path (Join-Path $engine 'ENGINE_MANIFEST') -Value $manifest
  Log "bundle built; manifest: $manifest"
}

# --- post-build smoke -----------------------------------------------------------

function Invoke-Smoke {
  $exe = Join-Path $DIST "$APP_NAME.exe"
  if (-not (Test-Path $exe)) { Die "built exe missing: $exe" }

  Log "smoke: --list-views"
  & $exe --list-views | Out-Null
  if ($LASTEXITCODE -ne 0) { Die "exe --list-views failed" }

  Log "smoke: --screenshot dashboard"
  if (Test-Path $SMOKE) { Remove-Item -Recurse -Force $SMOKE }
  New-Item -ItemType Directory -Force -Path $SMOKE | Out-Null
  # a --windowed exe has no console; the harness prints are lost, so assert
  # on the exit code and the PNG it must leave behind. The harness itself
  # forces offscreen + --no-sandbox --disable-gpu Chromium flags.
  $env:QT_QPA_PLATFORM = 'offscreen'
  $env:CONTROLROOM_DISABLE_SANDBOX = '1'
  $png = Join-Path $SMOKE 'dashboard.png'
  & $exe --screenshot dashboard --out $SMOKE
  if ($LASTEXITCODE -ne 0 -or -not (Test-Path $png) -or ((Get-Item $png).Length -eq 0)) {
    Log "offscreen render failed; retrying once with QT_QPA_PLATFORM=minimal"
    Remove-Item -Force $png -ErrorAction SilentlyContinue
    $env:QT_QPA_PLATFORM = 'minimal'
    & $exe --screenshot dashboard --out $SMOKE
    if ($LASTEXITCODE -ne 0 -or -not (Test-Path $png) -or ((Get-Item $png).Length -eq 0)) {
      Die "smoke PNG missing/empty: $png"
    }
  }
  Write-Host "SMOKE: OK  $png  ($((Get-Item $png).Length) bytes)"
}

# --- zip --------------------------------------------------------------------------

function Make-Zip {
  Log "zipping $ZIP"
  if (Test-Path $ZIP) { Remove-Item -Force $ZIP }
  Compress-Archive -Path $DIST -DestinationPath $ZIP
  Write-Host ("zip: {0}  ({1:N0} bytes)" -f $ZIP, (Get-Item $ZIP).Length)
}

Render-Icon
Build-Bundle
Invoke-Smoke
Make-Zip
Log "done"
