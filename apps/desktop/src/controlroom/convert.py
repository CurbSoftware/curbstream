"""Wizard helpers: which files can become HLS, and a symlink staging dir.

run.sh still does the encode. The GUI points INPUT_ROOT at a directory of
symlinks named for the output folder, so originals are not copied or moved.
"""

from __future__ import annotations

import re
import shutil
import stat
import uuid
from pathlib import Path

from . import config, ffprobe

# Same allowlist as run.sh VIDEO_EXTENSIONS_REGEX. A caller may pass the
# engine's current regex; this is the fallback when that string is bad.
DEFAULT_EXT_RE = re.compile(
    r".*\.(mp4|mov|mkv|avi|webm|m4v|mpg|mpeg|ts|m2ts|flv|wmv)$",
    re.IGNORECASE,
)

_NAME_BAD = re.compile(r"[/\\\x00]")


def builtin_ladder() -> list[dict]:
    """The engine's built-in tiers, in ladder order. One source of truth."""
    rows, _errors = config.parse_ladder(config.DEFAULT_LADDER)
    return [
        {
            "label": r.label,
            "height": r.height,
            "width": r.width,
            "video_bitrate": r.video_bitrate,
            "maxrate": r.maxrate,
            "bufsize": r.bufsize,
            "audio_bitrate": r.audio_bitrate,
        }
        for r in rows
    ]


def compile_ext_re(pattern: str | None) -> re.Pattern:
    if not pattern:
        return DEFAULT_EXT_RE
    try:
        return re.compile(pattern, re.IGNORECASE)
    except re.error:
        return DEFAULT_EXT_RE


def extension_ok(path: Path, pattern: re.Pattern) -> bool:
    return pattern.fullmatch(path.as_posix()) is not None or (
        pattern.fullmatch(str(path)) is not None
    )


def classify(extension_allowed: bool, info: dict) -> tuple[bool, str | None]:
    """A file is convertible when the extension is allowed and ffprobe saw
    a video stream (width, height, codec) with no probe error."""
    if not extension_allowed:
        return False, "Not a video file this converter can read."
    if info.get("error"):
        return False, "Could not read the file."
    if info.get("width") and info.get("height") and info.get("codec"):
        return True, None
    if info.get("has_audio"):
        return False, "Audio only, no video stream."
    return False, "Not a video file this converter can read."


def name_error(name: str) -> str | None:
    """Reject one path segment that would escape the output directory or
    collide with the engine's own safety check (empty, `.`, `..`, a slash)."""
    if not isinstance(name, str) or name.strip() == "" or name != name.strip():
        return "Folder name is empty."
    if name in {".", ".."}:
        return "Folder name is not allowed."
    if _NAME_BAD.search(name):
        return "Folder names cannot contain slashes."
    return None


def package_name_error(name: str) -> str | None:
    """A package key is one segment, or several when the folder structure
    is kept. `..`, a leading slash, and an empty segment are rejected."""
    if not isinstance(name, str) or name.strip() == "" or name != name.strip():
        return "Folder name is empty."
    if "\\" in name or "\x00" in name or name.startswith("/") or name.startswith("\\"):
        return "Folder names cannot contain slashes."
    for part in name.split("/"):
        bad = name_error(part)
        if bad:
            return bad
    return None


def _files_under(root: Path, recursive: bool = True) -> list[Path]:
    if not recursive:
        found: list[Path] = []
        try:
            children = sorted(root.iterdir(), key=lambda item: item.name)
        except OSError:
            return []
        for path in children:
            # is_file() follows a symlink and is true when the target is a file.
            if path.is_file():
                found.append(path)
        return found
    found = []
    for path in sorted(root.rglob("*")):
        # Directory links are not descended into (rglob does not follow them).
        if path.is_file():
            found.append(path)
    return found


def probe_path(path: str | Path, ffprobe_exe: str = "ffprobe",
               ext_pattern: str | None = None, recursive: bool = True) -> dict:
    """Probe one file or every allowed video under a directory.

    Directory scans skip files whose extension the engine would ignore.
    `recursive` false lists only the files directly inside the directory.
    A single picked file is always returned, so a wrong type is visible.
    """
    pattern = compile_ext_re(ext_pattern)
    root = Path(path).expanduser()
    if not root.exists():
        return {"root": str(root), "items": [], "error": "not found"}

    single = root.is_file()
    files = [root] if single else _files_under(root, recursive)
    base = root.parent if single else root
    items = []
    for src in files:
        allowed = extension_ok(src, pattern)
        if not single and not allowed:
            continue
        try:
            rel = str(src.relative_to(base))
        except ValueError:
            rel = src.name
        try:
            size = src.stat().st_size
        except OSError:
            size = 0
        info = ffprobe.probe(src, ffprobe=ffprobe_exe) if allowed else None
        payload = {
            "rel": rel,
            "abs": str(src),
            "size_bytes": size,
            "width": None,
            "height": None,
            "fps": None,
            "codec": None,
            "duration_s": None,
            "has_audio": None,
            "error": None,
        }
        if info is not None:
            payload.update({
                "width": info.width,
                "height": info.height,
                "fps": info.fps,
                "codec": info.codec,
                "duration_s": info.duration_s,
                "has_audio": info.has_audio,
                "error": info.error,
            })
        ok, reason = classify(allowed, payload)
        payload["convertible"] = ok
        payload["reason"] = reason
        items.append(payload)
    return {"root": str(base if single else root), "items": items, "error": None}


def probe_paths(paths, ffprobe_exe: str = "ffprobe",
                ext_pattern: str | None = None, recursive: bool = True) -> dict:
    """Probe several files or directories into one report.

    A path that does not exist is skipped. If every path is missing, the
    report is `error: "not found"`. Duplicate files are returned once.
    """
    items: list[dict] = []
    seen: set[str] = set()
    roots: list[str] = []
    missing = 0
    for raw in paths or []:
        report = probe_path(raw, ffprobe_exe=ffprobe_exe, ext_pattern=ext_pattern,
                            recursive=recursive)
        if report.get("error"):
            missing += 1
            continue
        roots.append(str(report.get("root") or ""))
        for item in report.get("items") or []:
            abs_path = str(item.get("abs") or "")
            if abs_path in seen:
                continue
            seen.add(abs_path)
            items.append(item)
    if not items and missing:
        return {"root": "", "items": [], "error": "not found"}
    unique_roots = list(dict.fromkeys(roots))
    root = unique_roots[0] if len(unique_roots) == 1 else ""
    return {"root": root, "items": items, "error": None}


def _stem(rel: str) -> str:
    base = str(rel or "").replace("\\", "/").split("/")[-1]
    if "." in base and not base.startswith("."):
        return base.rsplit(".", 1)[0]
    return base


def _strip_one_ext(rel: str) -> str:
    norm = str(rel or "").replace("\\", "/").strip("/")
    parent, sep, base = norm.rpartition("/")
    if "." in base and not base.startswith("."):
        base = base.rsplit(".", 1)[0]
    return f"{parent}/{base}" if sep else base


def _with_suffix(name: str, number: int) -> str:
    if "/" in name:
        parent, leaf = name.rsplit("/", 1)
        return f"{parent}/{leaf}-{number}"
    return f"{name}-{number}"


def _is_fs_root(path: Path) -> bool:
    return path == path.parent


def _common_dir(paths: list[Path]) -> Path:
    parents = [Path(path).expanduser().parent for path in paths]
    if not parents:
        return Path("/")
    split = [parent.parts for parent in parents]
    common: list[str] = []
    for pieces in zip(*split):
        if all(piece == pieces[0] for piece in pieces):
            common.append(pieces[0])
        else:
            break
    if not common:
        return Path(parents[0].anchor or "/")
    return Path(*common)


def _loose_tree_name(src: Path, base: Path) -> str:
    if _is_fs_root(base):
        parent = src.parent.name
        stem = _stem(src.name)
        return f"{parent}/{stem}" if parent else stem
    try:
        relative = src.relative_to(base).as_posix()
    except ValueError:
        relative = src.name
    return _strip_one_ext(relative)


def assign_names(items: list[dict], keep_tree: bool = False,
                 root: str | None = None) -> dict[str, str]:
    """Package folder for each file, keyed by absolute path.

    Flat names are the file stem. The same stem twice becomes `clip`,
    then `clip-2`, in relative-path order. With `keep_tree`, a folder
    scan uses `rel` (already relative to that folder). Separately picked
    files are relative to their common parent directory. If that parent
    is the filesystem root, the name is the parent folder plus the stem.
    """
    rows: list[tuple[str, str]] = []
    for raw in items or []:
        if not isinstance(raw, dict):
            continue
        src = str(raw.get("abs") or raw.get("src") or "")
        if not src:
            continue
        rel = str(raw.get("rel") or Path(src).name)
        rows.append((src, rel))
    common = None
    if keep_tree and not root:
        common = _common_dir([Path(src) for src, _rel in rows])
    keyed: list[tuple[str, str, str]] = []
    for src, rel in rows:
        if keep_tree and root:
            key = _strip_one_ext(rel)
        elif keep_tree and common is not None:
            key = _loose_tree_name(Path(src), common)
        else:
            key = _stem(rel or src)
        keyed.append((rel.replace("\\", "/").lower(), src, key or "video"))
    keyed.sort(key=lambda row: row[0])
    seen: set[str] = set()
    out: dict[str, str] = {}
    for _sort, src, key in keyed:
        name = key
        number = 2
        while name in seen:
            name = _with_suffix(key, number)
            number += 1
        seen.add(name)
        out[src] = name
    return out


def existing_packages(output_dir: Path, names: list[str]) -> list[str]:
    """Output folder names that already exist and would be replaced."""
    if not output_dir.is_dir():
        return []
    found = []
    for name in names:
        if not package_name_error(name) and (output_dir / name).exists():
            found.append(name)
    return found


def _symlink(dest: Path, src: Path) -> None:
    dest.symlink_to(src.resolve())


def _staged_dest(staging: Path, name: str, ext: str) -> Path:
    parts = name.split("/")
    dest = staging.joinpath(*parts[:-1], parts[-1] + ext)
    parent = dest.parent.resolve()
    root = staging.resolve()
    if parent != root and root not in parent.parents:
        raise OSError("Refusing to stage outside the job.")
    return dest


def stage_job(work_root: Path, items: list[dict], link=None) -> dict:
    """Symlink each chosen file into work_root/jobs/<id>/in/<name><ext>.

    `items` is `[{src, name}]`. `name` may be a relative path (`trips/beach`)
    when the folder structure is kept. The link target is the real file.
    `link(dest, src)` creates the symlink; the default is a host symlink.
    Returns the staging directory as `input_root`.
    """
    link = link or _symlink
    if not isinstance(items, list) or not items:
        return {"ok": False, "error": "Choose at least one video.", "input_root": None}

    errors: list[str] = []
    seen: dict[str, str] = {}
    planned: list[tuple[Path, str, str]] = []
    for raw in items:
        if not isinstance(raw, dict):
            errors.append("Each video needs a source and a folder name.")
            continue
        src = Path(str(raw.get("src") or "")).expanduser()
        name = str(raw.get("name") or "")
        bad = package_name_error(name)
        if bad:
            errors.append(f"{src.name or 'video'}: {bad}")
            continue
        if name in seen:
            errors.append(f"'{name}' is used by more than one video.")
            continue
        if any(name.startswith(other + "/") or other.startswith(name + "/") for other in seen):
            errors.append(f"'{name}' overlaps another video folder.")
            continue
        seen[name] = str(src)
        if not src.is_file():
            errors.append(f"Missing source: {src}")
            continue
        ext = src.suffix or ".mp4"
        planned.append((src, name, ext))

    if errors:
        return {"ok": False, "error": " ".join(errors), "input_root": None}

    work_root = Path(work_root).expanduser()
    job = uuid.uuid4().hex[:12]
    jobs = work_root / "jobs"
    staging = jobs / job / "in"
    created = False
    try:
        # The default work tree (~/Videos/curbstream) may not exist yet.
        work_root.mkdir(parents=True, exist_ok=True)
        jobs.mkdir(exist_ok=True)
        if jobs.resolve() != work_root.resolve() / "jobs":
            raise OSError("The jobs folder must not be redirected.")
        staging.parent.mkdir()
        created = True
        (staging.parent / ".curbstream-stage").write_text(job, encoding="utf-8")
        staging.mkdir()
        for src, name, ext in planned:
            dest = _staged_dest(staging, name, ext)
            dest.parent.mkdir(parents=True, exist_ok=True)
            link(dest, src)
    except OSError as exc:
        if created:
            shutil.rmtree(staging.parent, ignore_errors=True)
        return {"ok": False, "error": f"Could not stage the videos: {exc}",
                "input_root": None}
    return {"ok": True, "error": None, "input_root": str(staging)}


def clear_job(work_root: Path, input_root: str) -> dict:
    """Remove only a job created here whose intake still contains links."""
    refused = {"ok": False, "error": "Refusing to delete an unrecognized or modified job."}
    try:
        jobs = Path(work_root).expanduser().resolve() / "jobs"
        path = Path(input_root).expanduser().absolute()
        job = path.parent
        marker = job / ".curbstream-stage"
        if (path.name != "in" or job.parent != jobs or path.resolve() != path
                or not re.fullmatch(r"[0-9a-f]{12}", job.name)
                or not path.is_dir() or set(job.iterdir()) != {path, marker}
                or marker.is_symlink() or not marker.is_file()
                or marker.stat().st_size != 12 or marker.read_text(encoding="utf-8") != job.name):
            return refused

        def links_only(folder: Path) -> bool:
            for entry in folder.iterdir():
                info = entry.lstat()
                tag = getattr(info, "st_reparse_tag", 0)
                if stat.S_ISLNK(info.st_mode) or tag == 0xA000001D:
                    continue
                if tag or not stat.S_ISDIR(info.st_mode) or not links_only(entry):
                    return False
            return True

        if not links_only(path):
            return refused
        shutil.rmtree(job)
    except (OSError, RuntimeError, UnicodeError) as exc:
        return {"ok": False, "error": str(exc)}
    return {"ok": True, "error": None}
