# BRIDGE.md — the Qt ↔ HTML contract (frozen)

Control Room embeds the frontend in a `QWebEngineView`. Python exposes exactly
one object over a `QWebChannel`: id **`api`**. Every slot takes and returns
**strings** (`QString`); every payload is **JSON** encoded in UTF-8. Async
slots return immediately (JS gets `undefined`); results stream back as
signals.

Do not change payload field names. Additive fields may appear — ignore ones
you do not know.

## JS bootstrap

```html
<script src="qrc:///qtwebchannel/qwebchannel.js"></script>
<script>
new QWebChannel(qt.webChannelTransport, ch => {
  const api = ch.objects.api;          // the ONE object
  const boot = JSON.parse(api.getBootstrap());
  api.lineReady.connect((channel, text) => { ... });   // signals: .connect(fn)
  api.reportReady.connect((channel, json) => { ... }); // json string, parse it
  api.stateChanged.connect(json => { ... });
});
</script>
```

Sync slots return their JSON string directly from the call. Async slots
return nothing; watch the signals. Slot calls never throw into JS — errors
come back as `{"ok": false, "error": "..."}` payloads (or inline `error`
fields on list items).

## Signals (Qt → JS)

### `lineReady(QString channel, QString text)`

One raw output line from an engine subprocess or a tailed file.

| channel  | source                                                        |
|----------|---------------------------------------------------------------|
| `run`    | `run.sh` full pipeline (stdout+stderr)                        |
| `batch`  | `scripts/encode-batch.sh`                                     |
| `check`  | `run.sh --check`                                              |
| `dryrun` | `run.sh --dry-run`                                            |
| `tail`   | live tail started via `tailStart(path)`                       |

`text` is the raw line, no prefixing, newline stripped.

### `reportReady(QString channel, QString json)`

Completed work. `json` shapes per channel:

- **`check`** — CheckReport. On failure to launch/refusal: `{"error": "busy"}`
  or `{"error": "<reason>"}`. Shape (parsed from `run.sh --check` output):

  ```json
  {
    "ok": true,
    "exit_code": 0,
    "commands": [{"name": "ffmpeg", "ok": true, "path": "/usr/bin/ffmpeg"},
                  {"name": "ffprobe", "ok": false, "path": null}],
    "ffmpeg_version": "6.1.1",
    "bash_version": "5.2.15",
    "hardware": [["NVIDIA", "present"], ["VAAPI", "not found"]],
    "video_encoders": [{"codec": "h264", "encoder": "libx264",
                         "status": "USABLE"}],
    "audio_encoders": [{"codec": "audio", "encoder": "aac",
                         "status": "available"}],
    "active": {"VIDEO_CODEC": "h264", "AUDIO_CODEC": "aac",
               "HWACCEL": "auto", "QUALITY": "28",
               "video_encoder": "libx264", "audio_encoder": "aac",
               "segment_type": "mpegts"},
    "paths": {"input": "/abs/video", "output": "/abs/hls",
              "work": "/abs/video-work", "archive": "/abs/video-done"},
    "ready": true
  }
  ```

  `ok` is `ready && exit_code == 0`. `status` values: `USABLE`,
  `not built`, `built, not usable here`, `available`.

- **`dryrun`** — DryRunReport. Same error envelope. Shape:

  ```json
  {
    "ok": true,
    "exit_code": 0,
    "total": 2,
    "encoder": "libx264",
    "audio_encoder": "aac",
    "segment_type": "mpegts",
    "ladder_labels": ["480p", "720p"],
    "output_root": "/abs/hls",
    "videos": [
      {"rel": "a.mp4", "source_height": 720,
       "tiers": [{"label": "480p", "action": "encode"},
                  {"label": "720p", "action": "encode"}]},
      {"rel": "b.mp4", "source_height": 400,
       "tiers": [{"label": "480p", "action": "encode"},
                  {"label": "720p", "action": "skip"}]}
    ]
  }
  ```

- **`run.summary`** / **`batch.summary`** — end of a launched engine run:

  ```json
  {"ok": true, "exit_code": 0, "duration_s": 91.4, "cancelled": false,
   "engine": "runsh", "succeeded": 3, "failed": 0}
  ```

  `cancelled` is true when the user called `cancelRun()`. The parser counts
  (`engine`/`succeeded`/`failed`, or `total` for batch) are merged in when
  the engine output contained a summary line.

- **`verify`** — decode check of one package (see `verifyPackage`):

  ```json
  {"name": "beach-clip", "ok": true, "exit_code": 0,
   "stderr_tail": "", "duration_s": 2.31}
  ```

### `stateChanged(QString json)`

```json
{
  "busy": false,
  "kind": null,
  "started": null,
  "engine_version": "unknown",
  "tools": {"ffmpeg": "/usr/bin/ffmpeg", "ffprobe": "/usr/bin/ffprobe",
            "python3": "/usr/bin/python3"}
}
```

`kind` is `"runsh"`, `"batch"` or `null`. `started` is an ISO-8601 timestamp
or `null`. `tools.*` are absolute paths or `null` when missing. Emitted on
run start/finish/cancel and engine changes. `engine_version` may be
`"unknown"` when the engine cannot report one.

## Slots (JS → Qt)

### `QString getBootstrap()`

Everything a view needs on first paint.

```json
{
  "engine": {"root": "/abs/repo", "source": "auto|setting",
             "version": "unknown"},
  "tools": {"ffmpeg": "/usr/bin/ffmpeg", "ffprobe": "/usr/bin/ffprobe",
            "python3": "/usr/bin/python3"},
  "roots": {
    "input": "/abs/repo/video", "hls": "/abs/repo/hls",
    "work": "/abs/repo/video-work", "processed": "/abs/repo/video-done",
    "encoded": "/abs/repo/video-work/encoded",
    "state": "/abs/repo/video-work/state",
    "logs": "/abs/repo/video-work/logs"
  },
  "disk": {
    "input":  {"free_gb": 412.5, "used_gb": 87.5, "total_gb": 500.0,
               "tree_bytes": 812345678},
    "hls":    {"free_gb": 412.5, "used_gb": 87.5, "total_gb": 500.0,
               "tree_bytes": 12345678},
    "work":    {"...": "same shape, one entry per roots key"},
    "processed": {"...": "..."}, "encoded": {"...": "..."},
    "state": {"...": "..."}, "logs": {"...": "..."}
  },
  "busy": false,
  "app_settings": {"engine_path": "", "ffmpeg_dir": "", "batch_values": {}},
  "platform": null,
  "env_path": "/abs/repo/.env",
  "env_writable": true,
  "builtin_ladder": [
    {"label": "240p", "height": 240, "width": 426,
     "video_bitrate": "400k", "maxrate": "600k", "bufsize": "900k",
     "audio_bitrate": "64k"}
  ]
}
```

`builtin_ladder` is additive. It is the engine's built-in rendition table
(label, height, width, bitrates), in ladder order. The conversion wizard
uses it. One row is shown above; the real payload has every default tier.

`engine.source`: `"auto"` (detected by walking up from the app) or
`"setting"` (user set it via `setEnginePath`); when no engine was found,
`engine.root` is `null` and `engine.error` carries the reason. `disk` may be
cached; it is refreshed after each run/batch/verify and engine change. A
missing root yields `{"error": "not found: /abs/path"}` instead of the usage
fields. `app_settings.batch_values` holds the effective batch settings (same
shape as `settingsGet().values.batch`).

`platform` is **additive**: `null` everywhere except the Windows build,
where it describes the WSL backend so the dashboard can guide setup:

```json
{"backend": "wsl2", "available": true, "distro": "Ubuntu",
 "version": "2", "error": null, "hint": null}
```

**Windows backend note.** On Windows the engines run inside WSL; all path
settings are engine-canonical Linux paths (a picked `C:\...` directory is
stored as `/mnt/c/...`), while fields this bridge hands back for the GUI to
open (`listInputs[].abs`, `packageDetail.master`/`path`, `logsList[].path`)
are host paths (`C:\...` or `\\wsl.localhost\<distro>\...`). `runCheck`,
`dryRun`, `launchRun` and `launchBatch` are refused with actionable
`error` strings when WSL or its tooling is missing.

**run.sh settings persist to the engine's `.env`; batch settings do not**
(encode-batch.sh does not read `.env`) — they persist in the app settings and
are applied as environment overrides on every `launchBatch`.

### `void runCheck()` — async

Refused when an engine is already running → single
`reportReady("check", {"error": "busy"})`. Otherwise streams
`lineReady("check", line)` per output line, then one `reportReady("check",
report)`.

### `void dryRun(QString overrides_json)` — async

Same protocol on channels `dryrun` / `dryrun`. `overrides_json` shape: see
[Overrides](#overrides).

### `QString launchRun(QString overrides_json)` → sync ack, then async stream

```json
{"ok": true, "error": null}
```

`error` is exactly `"busy"`, `"ffmpeg missing"` or `null`. On `ok: true`,
lines stream on `run` and a final `reportReady("run.summary", ...)` arrives
(even on cancel or crash). On `ok: false` nothing else is emitted.

### `QString launchBatch(QString overrides_json)` → same contract

Channels `batch` / `batch.summary`. Same error strings.

### `QString cancelRun()` → `{"ok": true, "error": null}`

Terminates the running engine (SIGTERM, then SIGKILL). `"error"` is
`"not running"` when idle.

### Overrides

`overrides_json` is a JSON object of engine environment variables. Either
form works:

```json
{"VIDEO_CODEC": "av1", "HWACCEL": "none"}
{"values": {"VIDEO_CODEC": "av1", "HWACCEL": "none"}}
```

Values are strings. Path-like settings (`INPUT_ROOT`, `HLS_ROOT`, …,
`INPUT_DIR`, `OUTPUT_DIR`) are resolved to absolute paths against the engine
root before the engine sees them; relative values are fine. Only one engine
(run.sh or batch) may run at a time.

### `QString listInputs()` → ffprobe of every input file

```json
[
  {"rel": "a.mp4", "abs": "/abs/repo/video/a.mp4", "size_bytes": 1048576,
   "width": 1280, "height": 720, "fps": 25.0, "has_audio": true,
   "duration_s": 6.0, "error": null},
  {"rel": "bad.mov", "abs": "/abs/repo/video/bad.mov", "size_bytes": 0,
   "width": null, "height": null, "fps": null, "has_audio": null,
   "duration_s": null, "error": "ffprobe: exit 1"}
]
```

Never throws; per-file failures are inline. Unknown fields are `null`.

### `QString libraryList()` → packaged HLS libraries

```json
[
  {"name": "beach-clip", "path": "/abs/repo/hls/beach-clip",
   "meta": {"title": "Beach clip", "anything": "parser-defined"},
   "tier_count": 3, "mtime": "2026-08-19T12:00:00",
   "error": null}
]
```

`meta` is the parser's free-form object or `null`. Nested packages under
`HLS_ROOT` use their relative POSIX path as `name` so distinct folders with the
same leaf name never collide.

### `QString packageDetail(QString name)`

```json
{
  "name": "beach-clip",
  "path": "/abs/repo/hls/beach-clip",
  "meta": {"title": "Beach clip"},
  "tiers": [
    {"uri": "720p/index.m3u8", "bandwidth": 3200000,
     "avg_bandwidth": 3000000, "resolution": "1280x720",
     "codecs": "avc1.640020,mp4a.40.2"}
  ],
  "master": "/abs/repo/hls/beach-clip/master.m3u8"
}
```

### `QString archiveList()` → files under the processed root

```json
[{"rel": "a.mp4", "size_bytes": 1048576}]
```

### `void verifyPackage(QString name)` — async

Validates playlist completeness, every referenced segment and `init.mp4`,
cross-tier timing alignment, and subtitle playlists/WebVTT files, then decodes
each variant playlist (`ffmpeg -v fatal -allowed_extensions ALL -i ... -f null
-`) in a worker thread; one
`reportReady("verify", {"name", "ok", "exit_code", "stderr_tail",
"duration_s"})` arrives (see the verify example above). A verify already in
flight yields `{"name": ..., "ok": false, "error": "busy", ...}`.

### `QString logsList()`

```json
[
  {"engine": "runsh", "name": "encode_beach-clip_20260819_120000.log",
   "path": "/abs/repo/video-work/logs/encode_beach-clip_20260819_120000.log",
   "size_bytes": 2048, "mtime": "2026-08-19T12:04:00"},
  {"engine": "batch", "name": "batch-001.log",
   "path": "/abs/run-dir/encode-logs/batch-001.log",
   "size_bytes": 512, "mtime": "2026-08-19T13:00:00"}
]
```

runsh logs come from the run.sh `LOG_ROOT`; batch logs from the batch run
dir resolved from app settings (`batch_run_dir`) or the `LOG_DIR` setting.

### `QString logRead(QString path, QString tail_bytes)`

```json
{"path": "/abs/.../encode_x.log", "text": "…last N bytes…"}
```

`tail_bytes` is a decimal string (default `"65536"`). Reads from the end of
the file, UTF-8 with replacement characters. Unknown paths yield
`{"path": ..., "text": "", "error": "not found"}`.

### `void tailStart(QString path)` / `void tailStop()`

At most one live tail; starting a new one stops the old. Semantics are
`tail -f -n +1`: the **whole file** is replayed first, then appended lines
stream as `lineReady("tail", line)`. A missing file is polled for, so the
tail may start before the engine creates the log. `tailStop()`
ends it; starting a new tail stops the old one. A missing file starts the
tail anyway and streams lines once the file appears.

### `QString settingsGet()`

```json
{
  "specs": {
    "runsh": [
      {"name": "VIDEO_CODEC", "default": "h264", "kind": "enum",
       "choices": ["h264", "hevc", "av1"], "help": "h264 plays everywhere…",
       "label": "Video codec", "group": "codecs"},
      {"name": "LADDER", "default": "240p   240  426 …", "kind": "ladder",
       "choices": [], "help": "One row per tier…", "label": "Rendition ladder",
       "group": "ladder"}
    ],
    "batch": [
      {"name": "CQ", "default": "35", "kind": "int", "choices": [],
       "help": "Lower = better quality, bigger files…", "label": "Quality (CQ)",
       "group": "quality"}
    ]
  },
  "values": {
    "runsh": {"VIDEO_CODEC": "h264", "QUALITY": "28"},
    "batch": {"CQ": "35", "MAX_HEIGHT": "720"}
  },
  "defaults": {
    "runsh": {"VIDEO_CODEC": "h264", "QUALITY": "28"},
    "batch": {"CQ": "35", "MAX_HEIGHT": "720"}
  },
  "env_text": "# .env contents as plain text",
  "env_path": "/abs/repo/.env",
  "env_writable": true
}
```

`kind` is one of `str|int|bool|enum|path|bitrate|ladder` (values are always
the literal strings bash would see — booleans are `"true"`/`"false"`).
`choices` is a list (empty when not an enum). `values` are the effective
settings: built-in defaults overlaid with `.env` (runsh) or the persisted app
settings (batch). `env_text` is the current `.env` file contents (empty when
no file exists).

### `QString settingsPreview(QString values_json)`

`values_json` is `{"runsh": {...}, "batch": {...}}` (missing engines are
fine). Returns the derived state without writing anything:

```json
{
  "errors": ["LADDER row 2: bitrate 'x' invalid"],
  "env_text": "VIDEO_CODEC=av1\n...",
  "derived_roots": {"input": "/abs/video", "hls": "/abs/hls",
                     "work": "/abs/video-work", "processed": "/abs/video-done",
                     "encoded": "/abs/video-work/encoded",
                     "state": "/abs/video-work/state",
                     "logs": "/abs/video-work/logs"},
  "ladder_rows": [
    ["1080p", "1080", "1920", "6000k", "6000k", "12000k", "192k"],
    ["720p", "720", "1280", "3000k", "3000k", "6000k", "128k"]
  ],
  "ladder_errors": []
}
```

`ladder_rows` columns: `label height width video_bitrate maxrate bufsize
audio_bitrate` (raw strings, exactly what `LADDER` would contain).

### `QString settingsSave(QString values_json)` → `{"ok": true, "errors": [], "env_path": "/abs/repo/.env"}`

Writes `.env` atomically. On validation failure `ok` is false, `errors`
lists the problems, nothing is written.

### `QString setEnginePath(QString path)` → `{"ok": true, "error": null, "version": "unknown"}`

Points the app at another engine checkout (a directory containing
`run.sh`). Rebuilds all engine-derived state. `error` is e.g.
`"run.sh not found in <path>"`.

### `QString pickDirectory(QString current)` → `"/chosen/path"` or `""`

Native directory picker (cancelled → `""`). `current` is the dialog's
starting directory (`""` = engine root).

### `QString pickFile(QString current)` → `"/chosen/file"` or `""`

Native file picker, same path translation as `pickDirectory`. Cancelled
→ `""`.

### `QString pickFiles(QString current)` → `["/chosen/a.mp4", "/chosen/b.mp4"]` or `[]`

Native multi-file picker with the video extension filter. Cancelled
returns `[]`. Paths use the same translation as `pickDirectory`.

### `QString probeSources(QString path)`

Probe one file or every allowed video under a directory. Does not read
`INPUT_ROOT`. A plain path still works. A JSON object selects several
paths and whether a folder scan descends:

```json
{"paths": ["/videos", "/other/clip.mp4"], "recursive": false}
```

`recursive` defaults to true. False lists only the files directly inside
a chosen folder. Each item is a `listInputs` row plus:

```json
{"convertible": true, "reason": null}
```

`convertible` is false when the extension is not one run.sh accepts, the
probe failed, or there is no video stream. `reason` is a short sentence
in that case (`null` when convertible). A missing path returns
`{"root", "items": [], "error": "not found"}`.

### `QString stageJob(QString items_json)`

```json
{"items": [{"src": "/abs/video.mp4", "name": "Beach"}]}
```

Symlinks only the chosen files into `WORK_ROOT/jobs/<id>/in/<name><ext>`.
`name` may be a relative path such as `trips/beach` when the folder
structure is kept. The link name is the HLS folder name. Originals are
not copied.

```json
{"ok": true, "error": null, "input_root": "/abs/work/jobs/<id>/in"}
```

`input_root` is an engine path (WSL on Windows). Pass it as `INPUT_ROOT`
on `launchRun`, with `ARCHIVE_SOURCE` `false`. The staged directory is
removed when that run finishes. Duplicate names, overlapping nested folder
names, empty names, a leading slash, and `..` return `ok: false` and create
nothing. A relative path with ordinary folder segments is staged as nested
links. A `.curbstream-stage` marker is written in the job directory.

### `QString clearJob(QString input_root)` → `{"ok": true, "error": null}`

Deletes that job directory. Refuses any path that is not
`WORK_ROOT/jobs/<id>/in`, lacks the `.curbstream-stage` marker, or contains
non-link entries.

### `QString outputClash(QString spec_json)` → `{"existing": ["Beach"]}`

`spec_json` is `{"dir": "/abs/hls", "names": ["Beach"]}`. Names whose
folder already exists in `dir`. Replacing that folder is what a later
publish does.

### `QString s3Get()` / `QString s3Save(QString values_json)` / `QString s3Delete(QString id)` / `QString s3Check(QString spec_json)`

Saved upload accounts. Several accounts live in `s3.json` (mode `0600`)
next to `app.json`, never in the engine `.env`, and the secret is never
returned. A file from the old single profile loads as one account.

`s3Get`:

```json
{"accounts": [{"id": "abc", "label": "R2 main", "provider": "r2",
 "access_key_id": "AKIA...", "secret_set": true, "bucket": "streams",
 "region": "auto", "endpoint": "", "account_id": "acct", "prefix": "videos",
 "public_base_url": "https://cdn.example.com", "path_style": true}]}
```

`provider` is `aws`, `r2`, or `other`. `other` is any S3-compatible
endpoint. `s3Save` accepts those fields plus `id`, `label`, and `secret`
(write-only). An empty `secret` keeps the saved one. A missing `id`
creates an account. The reply is `{ok, error, account, accounts}`.

`s3Delete` removes one account and returns `{ok, error, accounts}`.

`s3Check` and `s3ApplyCors` take:

```json
{"account_id": "abc", "bucket": "streams", "prefix": "videos"}
```

The bucket and prefix are for this conversion. They do not rewrite the
saved account. `s3Check` is `HeadBucket`: `{"ok": true, "error": null}`.

`s3ApplyCors` writes the playback CORS rule (GET and HEAD, any origin,
range headers exposed) with `PutBucketCors`. It replaces the bucket's
existing CORS rules. `{"ok": true, "error": null}`.

### `void uploadPackages(QString spec_json)` — async

```json
{"account_id": "abc", "bucket": "streams", "prefix": "videos",
 "include_source": false,
 "packages": [{"name": "Beach", "path": "/abs/hls/Beach", "source": "/abs/video.mp4"}]}
```

`include_source` uploads the original file after the HLS objects, at
`<prefix>/<name>/original/<filename>`. The local package and the original
file stay where they are.

Refused with `reportReady("upload", {"ok": false, "error": "busy", "final": true, ...})`
when an engine run or another upload is in flight. Otherwise each package
emits

```json
{"name": "Beach", "done": 12, "total": 40, "ok": true,
 "error": null, "url": null, "final": false}
```

and, when that package finishes, the same shape with `url` set (or `ok`
false and `error` set). A package whose `master.m3u8` is missing is not
uploaded. Then one summary:

```json
{"ok": true, "error": null, "final": true, "uploaded": 2, "failed": 0}
```

### `void openPath(QString path)` / `void revealFile(QString path)`

`openPath` opens a file or directory with the desktop default. `revealFile`
opens the *directory containing* the file with the desktop file manager.
`openPath`, `pickDirectory`, `pickFile`, and `pickFiles` expand `$SCRIPT_DIR`,
`$WORK_ROOT`, and `$RUN_DIR` tokens and apply packaged-path relocation before
opening or initializing dialogs.

### `void openInPlayer(QString master)`

Opens `master.m3u8` in `mpv` if present, else `vlc`, else the desktop
default handler.

### `void viewReady(QString view)`

The frontend MUST call this after it has fully rendered a view. The
screenshot harness waits on it. `view` is one of:

`dashboard`, `routes`, `library`, `batch`, `settings`, `dispatch`

The initial view comes from the URL hash: `index.html#/library` renders the
library view (default `#/dashboard`). Re-render on `hashchange` and call
`viewReady` again each time.

## App settings vs engine settings

`app_settings` is the GUI's own JSON file (`~/.config/curbstream/
app.json`): `engine_path`, `ffmpeg_dir` (prepended to PATH so a bundled
ffmpeg wins), `batch_values`. run.sh settings (`settingsSave`) write the
engine's `.env` (or `~/.config/curbstream/engine.env` for packaged AppImage
and Flatpak builds where the engine tree is read-only — see `env_path`); batch
settings persist in `app_settings` and
ride as env overrides on `launchBatch`. The GUI never modifies `run.sh` or
`scripts/encode-batch.sh`.
