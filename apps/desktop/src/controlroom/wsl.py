"""wsl.py — the Windows backend: run the bash engines inside WSL2.

On Linux every helper here is inert (``status()`` returns None, ``active()``
is False, nothing shells out), so the rest of the codebase can call it
unconditionally.

Two properties of wsl.exe shape this module:

- Environment variables do NOT cross the Windows -> WSL boundary (only
  WSLENV-listed ones do), so ``build_engine_command`` carries ENV_FILE and
  the per-run overrides as ``env VAR=value`` argv entries after ``-e``.
  Each element is one argv entry, so values with spaces or backslashes
  (VIDEO_EXTENSIONS_REGEX) survive verbatim.
- Killing the wsl.exe relay orphans the Linux process group. The command
  wraps the engine in ``setsid`` and the wrapper writes its own pgid to a
  file both sides can see (the Windows temp dir, via drvfs); ``cancel``
  then uses ``pkill -g`` from a second relay.

Paths are WSL-canonical everywhere the engine is concerned (run.sh sees
exactly what it would see on Linux); the host forms produced by ``to_host``
are only for the GUI's own file access (library scans, log reads, opening
things in Explorer/players).
"""

from __future__ import annotations

import re
import subprocess
import sys
import time

IS_WINDOWS = sys.platform == "win32"

_NO_WINDOW = subprocess.CREATE_NO_WINDOW if IS_WINDOWS else 0
_WSL_EXE = "wsl.exe"

_TOOLS = ("ffmpeg", "ffprobe", "python3")

# The wrapper writes the setsid'd bash's own pid — which is the process
# group id — then replaces itself with the engine, keeping one process.
_PGID_WRAPPER = 'echo $$ >"$CR_PGID_FILE"; exec "$0" "$@"'

# \\wsl.localhost\<distro>\rest  or  \\wsl$\<distro>\rest
_UNC_RE = re.compile(r"^\\\\wsl(?:\.localhost|\$)(\\[^\\]+)(\\.*)?$", re.IGNORECASE)
_DRIVE_RE = re.compile(r"^([A-Za-z]):[/\\](.*)$")
_WSL_DRIVE_RE = re.compile(r"^/mnt/([A-Za-z])(?:/(.*))?$")

_STATUS_TIMEOUT = 15.0
_TOOLS_TTL = 30.0

_status_cache: dict | None = None
_distro_override: str | None = None
_tools_cache: tuple[float, str | None, dict] | None = None


# -- decoding ---------------------------------------------------------------


def decode_wsl_output(raw: bytes) -> str:
    """wsl.exe writes UTF-16LE when its output is captured (microsoft/WSL
    #4607), with or without a BOM; plain bytes when it falls back."""
    if raw.startswith(b"\xff\xfe"):
        return raw[2:].decode("utf-16-le", errors="replace")
    if raw and raw.count(b"\x00") * 10 > len(raw):  # >10% NULs => UTF-16-ish
        return raw.decode("utf-16-le", errors="replace")
    return raw.decode("utf-8", errors="replace")


# -- path translation ---------------------------------------------------------


def to_wsl(p: str) -> str:
    """Windows path -> WSL path. Non-Windows values pass through unchanged
    (Linux absolutes, relatives like ``video``, plain values like ``h264``)."""
    if not p:
        return p
    m = _UNC_RE.match(p)
    if m:  # a WSL filesystem browsed from Windows: strip the distro hop
        rest = (m.group(2) or "").replace("\\", "/")
        return "/" + rest.lstrip("/")
    if p.startswith("\\\\?\\"):  # extended-length prefix
        return to_wsl(p[4:])
    m = _DRIVE_RE.match(p)
    if m:
        drive, rest = m.group(1).lower(), m.group(2).replace("\\", "/")
        return f"/mnt/{drive}/{rest}" if rest else f"/mnt/{drive}"
    return p


def to_host(p: str, distro: str | None) -> str:
    """WSL path -> Windows path: /mnt/c/... becomes a native drive path,
    other absolutes become a \\wsl.localhost UNC, everything else passes
    through. Used only where the GUI itself touches the filesystem."""
    if not p:
        return p
    m = _WSL_DRIVE_RE.match(p)
    if m:
        drive = m.group(1).upper()
        rest = (m.group(2) or "").replace("/", "\\")
        return f"{drive}:\\{rest}" if rest else f"{drive}:\\"
    if p.startswith("/"):
        return f"\\\\wsl.localhost\\{distro or ''}" + p.replace("/", "\\")
    return p


def is_windows_path(v: str) -> bool:
    return bool(_UNC_RE.match(v) or _DRIVE_RE.match(v) or v.startswith("\\\\?\\"))


# -- command construction -----------------------------------------------------


def wrap_argv(argv: list[str], distro: str | None = None) -> list[str]:
    """Prefix a Linux argv so wsl.exe runs it. -e executes the first binary
    directly with the remaining argv verbatim — no shell re-parsing."""
    out = [_WSL_EXE]
    if distro:
        out += ["-d", distro]
    out += ["-e", *argv]
    return out


def build_engine_command(
    script: str,
    cwd: str,
    env_pairs: dict[str, str],
    pgid_file: str,
    distro: str | None = None,
    args: list[str] | None = None,
) -> list[str]:
    """The full Windows argv that runs one engine script inside WSL.

    env_pairs values that still look like Windows paths (ENV_FILE pointing
    at the managed .env on the Windows side, say) are translated; WSL-form
    values pass through ``to_wsl`` untouched.
    """
    pairs = ["CR_PGID_FILE=" + to_wsl(str(pgid_file))]
    for key, value in env_pairs.items():
        pairs.append(f"{key}={to_wsl(str(value))}")
    out = [_WSL_EXE]
    if distro:
        out += ["-d", distro]
    # --cd takes the Windows cwd directly (wsl.exe translates it)
    out += ["--cd", str(cwd), "-e",
            "env", *pairs,
            "setsid", "bash", "-c", _PGID_WRAPPER,
            to_wsl(str(script)), *(args or [])]
    return out


def kill_command(pgid: int, sig: str = "TERM", distro: str | None = None) -> list[str]:
    return wrap_argv(["pkill", f"-{sig}", "-g", str(pgid)], distro)


# -- detection -----------------------------------------------------------------


def configure(distro: str | None = None) -> None:
    """Set a distro override from app_settings (no UI; edit app.json).
    Resets caches so a changed override takes effect immediately."""
    global _distro_override, _status_cache, _tools_cache
    if distro == _distro_override:
        return
    _distro_override = distro or None
    _status_cache = None
    _tools_cache = None


def distro() -> str | None:
    if _distro_override:
        return _distro_override
    st = status()
    return st.get("distro") if st else None


def status(force: bool = False) -> dict | None:
    """WSL availability, cached. None on non-Windows (platform field is then
    absent from payloads). Never raises."""
    global _status_cache
    if not IS_WINDOWS:
        return None
    if _status_cache is not None and not force:
        return _status_cache
    _status_cache = _probe_status()
    return _status_cache


def active() -> bool:
    """True only on Windows with a usable WSL — the gate for launching."""
    return IS_WINDOWS and bool(status().get("available"))


def _run(argv: list[str], timeout: float) -> subprocess.CompletedProcess:
    return subprocess.run(argv, capture_output=True, timeout=timeout,
                          creationflags=_NO_WINDOW)


def _probe_status() -> dict:
    hint = "install WSL from an elevated PowerShell: wsl --install -d Ubuntu"
    try:
        proc = _run([_WSL_EXE, "--list"], _STATUS_TIMEOUT)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return _status_dict(False, None, None, f"wsl.exe failed: {exc}", hint)
    # The listing is localized except for the `*` default marker; skip the
    # header row by position, not by text.
    lines = [l.strip() for l in decode_wsl_output(proc.stdout).splitlines() if l.strip()]
    data = [l for l in lines if not set(l) <= {"-", " ", "\t"}]  # drop rules
    if proc.returncode != 0 or len(data) < 2:
        err = decode_wsl_output(proc.stderr).strip()
        return _status_dict(False, None, None,
                            err or "no WSL distribution installed", hint)
    rows = data[1:]
    default = next((r[1:].split()[0] for r in rows if r.startswith("*")), None)
    name, version = default or rows[0].split()[0], None
    for r in rows:
        fields = (r[1:] if r.startswith("*") else r).split()
        if fields and fields[0] == name:
            # NAME STATE VERSION — version is the last column, when present
            version = fields[-1] if len(fields) >= 3 else None
            break
    out = _status_dict(True, name, version, None, None)
    if _distro_override and _distro_override != name:
        out["note"] = (f"app.json wsl_distro={_distro_override!r} overrides "
                       f"the default distro {name!r}")
    if version == "1":
        out["hint"] = f"{name} is WSL1; convert it: wsl --set-version {name} 2"
    return out


def _status_dict(available, distro_name, version, error, hint) -> dict:
    return {"backend": "wsl2", "available": available, "distro": distro_name,
            "version": version, "error": error, "hint": hint}


def tools_ok(force: bool = False) -> dict[str, str | None]:
    """Locate the engine's tools INSIDE WSL; same {name: path|None} shape as
    runner.tools_ok. Cached: _tools() fires on every stateChanged emit and
    each probe is a wsl.exe relay."""
    global _tools_cache
    if not IS_WINDOWS:
        return {n: None for n in _TOOLS}
    d = distro()
    now = time.monotonic()
    if not force and _tools_cache is not None:
        at, cached_distro, cached = _tools_cache
        if now - at < _TOOLS_TTL and cached_distro == d:
            return cached
    probe = (
        'for t in bash ffmpeg ffprobe python3; do '
        'p=$(command -v "$t" 2>/dev/null) && echo "$t=$p" || echo "MISSING:$t"; done'
    )
    try:
        proc = _run(wrap_argv(["sh", "-c", probe], d), _STATUS_TIMEOUT)
        found = _parse_tools(decode_wsl_output(proc.stdout))
    except (OSError, subprocess.TimeoutExpired):
        # all-None: the caller's "missing" UI covers it; WSL-down is
        # reported separately by the active() preflight gate.
        found = {n: None for n in _TOOLS}
    _tools_cache = (now, d, found)
    return found


def _parse_tools(text: str) -> dict[str, str | None]:
    """`name=/path` lines fill the map; `MISSING:name` (and anything else)
    leave the tool at None."""
    found: dict[str, str | None] = {n: None for n in _TOOLS}
    for line in text.splitlines():
        line = line.strip()
        if "=" in line:
            name, path = line.split("=", 1)
            if name in found:
                found[name] = path
    return found


# ponytail: every probe is one wsl.exe relay (~100-300ms warm); listInputs
# pays it per file (3 ffprobe calls each). Batch probes or a persistent
# relay if library/input listings feel slow on Windows.
