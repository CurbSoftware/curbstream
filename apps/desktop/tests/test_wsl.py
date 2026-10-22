"""wsl.py — pure functions only; everything here runs on Linux (the wsl.exe
relays are exercised by the Windows CI packaging smoke and the manual WSL
checklist in apps/desktop/README.md)."""

import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import pytest

from controlroom import wsl


@pytest.fixture()
def fresh_wsl(monkeypatch):
    """Isolated module state: no distro override, no caches."""
    monkeypatch.setattr(wsl, "_distro_override", None)
    monkeypatch.setattr(wsl, "_status_cache", None)
    monkeypatch.setattr(wsl, "_tools_cache", None)


# --- decode_wsl_output ------------------------------------------------------


def test_decode_bom_utf16():
    raw = "Ubuntu\r\nDebian\r\n".encode("utf-16-le")
    assert wsl.decode_wsl_output(b"\xff\xfe" + raw) == "Ubuntu\r\nDebian\r\n"


def test_decode_bomless_utf16():
    # wsl.exe emits UTF-16LE without a BOM when captured (microsoft/WSL#4607)
    raw = "  NAME STATE VERSION".encode("utf-16-le")
    assert wsl.decode_wsl_output(raw) == "  NAME STATE VERSION"


def test_decode_plain_bytes_passthrough():
    assert wsl.decode_wsl_output(b"plain ascii") == "plain ascii"


# --- to_wsl -------------------------------------------------------------------


@pytest.mark.parametrize("win,linux", [
    (r"C:\Users\me\video", "/mnt/c/Users/me/video"),
    (r"c:\Users\me\video", "/mnt/c/Users/me/video"),   # drive case
    ("C:/Users/me/video", "/mnt/c/Users/me/video"),    # forward slashes
    ("D:\\", "/mnt/d"),                                # bare drive
    (r"\\wsl.localhost\Ubuntu\home\u", "/home/u"),
    (r"\\WSL$\Ubuntu\home\u", "/home/u"),              # legacy prefix, case
    (r"\\?\C:\Users\me\video", "/mnt/c/Users/me/video"),
    ("C:\\vid (2026)\\a.mp4", "/mnt/c/vid (2026)/a.mp4"),  # spaces survive
])
def test_to_wsl(win, linux):
    assert wsl.to_wsl(win) == linux


@pytest.mark.parametrize("passthrough", [
    "/home/u/video",          # already Linux
    "video",                  # relative
    "h264", "28",             # plain values
    ".*\\.(mp4|mov)$",        # regex setting
    "",
])
def test_to_wsl_passthrough(passthrough):
    assert wsl.to_wsl(passthrough) == passthrough


# --- to_host ------------------------------------------------------------------


@pytest.mark.parametrize("linux,host", [
    ("/mnt/c/Users/me", r"C:\Users\me"),
    ("/mnt/c", "C:\\"),
    ("/mnt/d/x/y", r"D:\x\y"),
])
def test_to_host_drive(linux, host):
    assert wsl.to_host(linux, "Ubuntu") == host


def test_to_host_unc():
    assert wsl.to_host("/home/u/out", "Ubuntu") == r"\\wsl.localhost\Ubuntu\home\u\out"


def test_to_host_passthrough():
    assert wsl.to_host("video", "Ubuntu") == "video"
    assert wsl.to_host("", "Ubuntu") == ""


# --- is_windows_path ------------------------------------------------------------


def test_is_windows_path():
    assert wsl.is_windows_path(r"C:\x")
    assert wsl.is_windows_path(r"\\wsl.localhost\U\home")
    assert not wsl.is_windows_path("/home/u")
    assert not wsl.is_windows_path("h264")


# --- command construction --------------------------------------------------------


def test_wrap_argv():
    assert wsl.wrap_argv(["ffprobe", "-v", "error"]) == \
        ["wsl.exe", "-e", "ffprobe", "-v", "error"]
    assert wsl.wrap_argv(["pkill", "-g", "5"], "Debian") == \
        ["wsl.exe", "-d", "Debian", "-e", "pkill", "-g", "5"]


def test_build_engine_command():
    argv = wsl.build_engine_command(
        script=r"C:\app\share\engine\run.sh",
        cwd=r"C:\app\share\engine",
        env_pairs={"ENV_FILE": r"C:\Users\me\.config\engine.env",
                   "VIDEO_CODEC": "av1",
                   "INPUT_ROOT": "/home/u/video"},  # already WSL-canonical
        pgid_file=r"C:\Users\me\AppData\Local\Temp\cr-engine-abc.pgid",
        distro="Ubuntu",
        args=["--check"],
    )
    assert argv == [
        "wsl.exe", "-d", "Ubuntu", "--cd", r"C:\app\share\engine", "-e",
        "env",
        "CR_PGID_FILE=/mnt/c/Users/me/AppData/Local/Temp/cr-engine-abc.pgid",
        "ENV_FILE=/mnt/c/Users/me/.config/engine.env",
        "VIDEO_CODEC=av1",
        "INPUT_ROOT=/home/u/video",
        "setsid", "bash", "-c",
        'echo $$ >"$CR_PGID_FILE"; exec "$0" "$@"',
        "/mnt/c/app/share/engine/run.sh",
        "--check",
    ]


def test_build_engine_command_no_distro():
    argv = wsl.build_engine_command("/opt/e/run.sh", "/opt/e", {}, "/tmp/x.pgid")
    assert argv[0] == "wsl.exe"
    assert argv[1] == "--cd"  # no -d block without a distro
    assert argv[-1] == "/opt/e/run.sh"


def test_kill_command():
    assert wsl.kill_command(4242, "KILL", "Ubuntu") == \
        ["wsl.exe", "-d", "Ubuntu", "-e", "pkill", "-KILL", "-g", "4242"]


# --- status / tools parsing --------------------------------------------------


def _utf16(s: str) -> bytes:
    return s.encode("utf-16-le")


def _completed(stdout: bytes = b"", rc: int = 0):
    return subprocess.CompletedProcess(args=[], returncode=rc,
                                       stdout=stdout, stderr=b"")


def test_status_parses_default_distro(fresh_wsl, monkeypatch):
    listing = (
        "  NAME            STATE           VERSION\r\n"
        "* Ubuntu          Running         2\r\n"
        "  Debian          Stopped         2\r\n"
    )
    monkeypatch.setattr(wsl, "_run", lambda argv, t: _completed(_utf16(listing)))
    st = wsl._probe_status()
    assert st["available"] is True
    assert st["distro"] == "Ubuntu"
    assert st["version"] == "2"
    assert st["error"] is None


def test_status_no_distro(fresh_wsl, monkeypatch):
    monkeypatch.setattr(wsl, "_run", lambda argv, t: _completed(_utf16(""), rc=1))
    st = wsl._probe_status()
    assert st["available"] is False
    assert "wsl --install" in st["hint"]


def test_status_wsl1_hint(fresh_wsl, monkeypatch):
    listing = ("  NAME      STATE      VERSION\r\n* Legacy    Running    1\r\n")
    monkeypatch.setattr(wsl, "_run", lambda argv, t: _completed(_utf16(listing)))
    st = wsl._probe_status()
    assert st["available"] is True
    assert st["version"] == "1"
    assert "set-version" in st["hint"]


def test_status_localized_header(fresh_wsl, monkeypatch):
    # Header text is localized; only the `*` marker is stable.
    listing = ("  NOMBRE     ESTADO     VERSIÓN\r\n* Ubuntu    En ejecución   2\r\n")
    monkeypatch.setattr(wsl, "_run", lambda argv, t: _completed(_utf16(listing)))
    assert wsl._probe_status()["distro"] == "Ubuntu"


def test_status_override_note(fresh_wsl, monkeypatch):
    listing = ("  NAME      STATE   VERSION\r\n* Ubuntu    Running  2\r\n")
    monkeypatch.setattr(wsl, "_run", lambda argv, t: _completed(_utf16(listing)))
    wsl.configure("Debian")
    st = wsl._probe_status()
    assert "wsl_distro" in st["note"]
    assert wsl.distro() == "Debian"


def test_configure_resets_caches(fresh_wsl, monkeypatch):
    monkeypatch.setattr(wsl, "IS_WINDOWS", True)
    monkeypatch.setattr(wsl, "_run", lambda argv, t: _completed(_utf16(
        "  NAME      STATE   VERSION\r\n* Ubuntu    Running  2\r\n")))
    assert wsl.status()["distro"] == "Ubuntu"
    wsl.configure("Debian")
    assert wsl._status_cache is None  # stale cache dropped


def test_status_none_on_linux(monkeypatch):
    monkeypatch.setattr(wsl, "IS_WINDOWS", False)
    monkeypatch.setattr(wsl, "_run", lambda *a: pytest.fail("must not shell out"))
    assert wsl.status() is None
    assert wsl.active() is False


def test_parse_tools():
    out = wsl._parse_tools(
        "bash=/usr/bin/bash\n"
        "ffmpeg=/usr/bin/ffmpeg\n"
        "MISSING:ffprobe\n"
        "python3=/usr/bin/python3\n"
        "garbage line\n"
    )
    assert out == {"ffmpeg": "/usr/bin/ffmpeg", "ffprobe": None,
                   "python3": "/usr/bin/python3"}


def test_tools_ok_caches_per_distro(fresh_wsl, monkeypatch):
    calls = []

    def fake_run(argv, timeout):
        calls.append(argv)
        return _completed("ffmpeg=/usr/bin/ffmpeg\nMISSING:ffprobe\n"
                          "MISSING:python3\n".encode())

    monkeypatch.setattr(wsl, "_run", fake_run)
    monkeypatch.setattr(wsl, "IS_WINDOWS", True)
    wsl.configure("Ubuntu")
    first = wsl.tools_ok()
    assert first["ffmpeg"] == "/usr/bin/ffmpeg" and first["ffprobe"] is None
    assert wsl.tools_ok() is first or wsl.tools_ok() == first
    assert len(calls) == 1  # TTL cache: no re-probe
    wsl.configure("Debian")  # different distro => re-probe
    wsl.tools_ok()
    assert len(calls) == 2
    assert calls[1][1:3] == ["-d", "Debian"]
