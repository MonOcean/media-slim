# MediaSlim

[简体中文](README.md) | English

**Local image / video compression tool (Python 3.11+).** Pick a directory, convert images to WebP and videos to HEVC MP4, verify every file, and clean up sources with the selected cleanup policy only after conversion and verification succeed. Everything runs locally: no account, no uploads.

Supports Windows and macOS only (Windows x64 / macOS arm64); platform differences such as file attributes, path semantics, case folding, and Unicode live behind dedicated adapters. Linux support has been removed.

> **Warning: video re-encoding is generally not recommended.** It typically consumes a large amount of compute time (hours for long videos) while often producing no significant storage reduction. Prefer image processing, or only use it when the source video clearly has room to shrink.

## Vision: visually lossless, smaller storage

Help people save disk space for image/video collections: reduce size as much as possible **without losses the human eye is likely to notice**, not chase the smallest file at any cost.

- The default `lossless` preset uses WebP quality 95 / method 6 and HEVC CRF 18 / x265 slow.
- Sources already reasonably compressed with sufficient quality (JPEG estimated quality ≥ 90, HEVC/AV1/VP9, high-bitrate bppf ≥ 0.15) offer little gain, so they are skipped and kept.
- PNG/BMP/TIFF are encoded to lossless WebP and verified byte-for-byte against decoded source pixels.
- Videos keep HDR / 10-bit colour metadata and audio streams (copied and verified for profile/bitrate).
- “Visually lossless” is not mathematical losslessness: the default minimum saving is 10% (configurable); files below it are skipped; true data-lossless options such as JPEG XL recompression are not built in.

## Why WebP and H.265

### Images: WebP

- Typically 25–35% smaller than JPEG at similar quality and much smaller than PNG, covering photos, transparency, and screenshots in one format.
- Broad browser, mobile, and desktop support; libwebp is free and open source with mature tooling.
- Compression is not as extreme as AVIF/JPEG XL, but compatibility and encoding speed are more balanced for “compress and use immediately”.

### Video: H.265 / HEVC

- Typically saves about 30–50% bitrate vs H.264 at similar quality, with mature 10-bit / HDR support.
- Wide hardware decoding support on phones, TVs, GPUs, and local players; x265 is free, open source, and tunable.
- Compression is lower than AV1 / VVC, but compatibility and tooling are more stable; MP4/hvc1 plays more widely than VP9 in local files.

## Known drawbacks

### WebP

- Limited metadata support: IPTC, Photoshop IRB, and some comment fields cannot be preserved; files are skipped unless explicitly allowed.
- Lossy WebP always uses 4:2:0 chroma subsampling, so text edges and high-contrast lines can soften; at high quality its size advantage over JPEG shrinks.
- Some professional editors, print workflows, legacy software, and old devices still prefer JPEG/PNG.

### H.265 / HEVC

- Complex patent licensing; some systems/browsers/players need hardware decoding or an extra HEVC extension (e.g. HEVC Video Extensions on Windows).
- Software encoding is slow (especially x265 slow/CRF 18); hardware encoding quality and HDR metadata support vary by GPU/driver.
- Transcoding is lossy again: already good sources see little gain and are skipped.
- Less compatible than H.264; older devices or some web players may not play it directly.

> **Read before starting**: the default policy **permanently deletes source files** after conversion and verification succeeds; deleted files do not go to the system trash and cannot be undone. You can instead choose “move originals to trash after conversion” (a sibling `directory-trash` folder; still irreversible once emptied) or “convert only, keep source files”. For a first run, choose “keep source files” or make a backup.

## Current status

- **Version 0.7.7**: core rules, SQLite job store, scan/preflight, WebP image / HEVC video conversion, metadata verification, cleanup, journal recovery, duplicate analysis, reports, CLI, and local Web UI.
- Requires Python **3.11+**; external tools: ffmpeg / ffprobe / cwebp / ExifTool.
- Built and smoke-tested locally as a PyInstaller `.app` on macOS arm64; the Windows build must be produced on Windows and is not signed/notarised yet.

## Download

[v0.7.7 Release](https://github.com/MonOcean/media-slim/releases/tag/v0.7.7):

- `MediaSlim-0.7.7-windows-x64.zip`: Windows x64 portable package bundled with verified ffmpeg / ffprobe / no-WIC cwebp / ExifTool
- `MediaSlim-0.7.7-macos-arm64.zip`: macOS arm64 `.app`
- `SHA256SUMS`: SHA-256 checksums for the assets above

On macOS, ffmpeg / ffprobe / cwebp / ExifTool must also be available on the system (the Windows package bundles them).

## Run from source

```bash
# 1. Install Python dependencies
python3 -m pip install -e .

# 2. Check external tools
python3 -m mediaslim tools

# 3. Launch the native client window (pywebview, no browser tab)
python3 -m mediaslim.gui
# (or run the installed mediaslim-gui script; on Windows use python if python3 is unavailable)

# Browser UI remains available for development/troubleshooting
python3 -m mediaslim ui
```

The UI top bar and footer show the current version. If the version does not change after updating the source, re-run `python3 -m pip install -e .` from the repo root and restart (do not keep using an older packaged build).

`python3 -m mediaslim.gui` (or the installed `mediaslim-gui` script) opens a standalone pywebview window instead of the system browser; it needs the platform WebView runtime (WKWebView on macOS, WebView2 on Windows). `mediaslim ui` is kept as the browser/development entry and serves `http://127.0.0.1:8765/`; occupied ports fall forward automatically. `--no-browser` skips opening a browser and `--port` selects a port.

External tool requirements:

- `ffmpeg` and `ffprobe` in the same directory (`libx265` required; 10-bit HEVC decoding must work)
- `cwebp` (Windows must use a **no-WIC** build, otherwise EXIF/XMP is lost)
- `ExifTool` (`exiftool.exe` on Windows; on Unix a Perl script plus `perl`)

Tool lookup order: `MEDIASLIM_TOOL_DIR` → `tools/` next to the executable → project `.tools/bin` → `PATH`. Individual overrides: `MEDIASLIM_FFMPEG`, `MEDIASLIM_FFPROBE`, `MEDIASLIM_CWEBP`, `MEDIASLIM_EXIFTOOL`, `MEDIASLIM_PERL`. Preflight runs real self-tests for cwebp metadata round-tripping and ffmpeg HDR10 10-bit HEVC encode/decode.

## Build a standalone app

```bash
python3 -m pip install pyinstaller
python3 scripts/build_python_app.py              # console-less directory bundle (default)
python3 scripts/build_python_app.py --console    # keep terminal logs for diagnostics
python3 scripts/build_python_app.py --onefile    # single file (extracts to system temp at startup; not recommended)
```

Output goes to `artifacts/<platform>-<arch>/`: `MediaSlim.app` on macOS, and a `MediaSlim/` directory containing `MediaSlim.exe` on Windows. The default onedir bundle never extracts runtime files into the system temp directory. Builds must run on the target OS; PyInstaller cannot cross-compile. The standalone app opens the local UI on launch and writes its job database, logs, caches and temporary files only to the sibling `MediaSlimData/` directory next to the executable, never to system data or temp directories. Code signing, notarisation, and installers for Windows/macOS are not finished yet.

## UI

The local UI has four pages:

| Page | Purpose |
|---|---|
| New job | Pick directory, image/video mode, cleanup policy, quality preset; scan and preflight |
| Current job | Progress, converted / skipped / failed, bytes actually freed, per-file state; pause / resume / cancel |
| History | Reopen past jobs; run multiple ready/paused jobs in parallel |
| Duplicate analysis | Extract fingerprints (default 8 concurrent); read-only exact/similar candidates in a directory tree; cross-directory matches are grouped as similar directories, and clicking a folder name opens the system file manager |

The main flow has three steps: **choose directory → scan and preflight → start conversion**. Preflight shows candidates, estimated space, blocking reasons, and the selected cleanup policy. It only creates and immediately removes a probe file in the source root; it never converts or deletes media.

The new-job page offers **sample comparison**: up to the 5 largest images, or the 1 largest video with a resolution-adaptive clip of roughly 2–10 seconds; for very large folders sampling uses a bounded scan (about 4000 entries / 2 seconds) instead of traversing the whole directory; samples use fast preview settings. Outputs live only in the app data directory `samples/`; source files are untouched and no formal output is occupied. Drag the blue divider to compare, click an image for fullscreen zoom, adjust preset, quality/CRF, and source-quality adaptation, then apply to the job form.

Preflight summarizes WebP-incompatible metadata (file count, field counts, collapsible details): dropping those fields and continuing is **checked by default** (ignored fields are recorded in `metadata_checks` and reports); unchecking skips those files individually while others proceed.

## Safety rules

- Only the cleanup step (F8) deletes source files (or moves them to trash under the `trash` policy); **final outputs are never cleanup targets**.
- Only files whose conversion, metadata verification, and commit all succeed enter the cleanup queue.
- Failed, skipped, low-gain, metadata-mismatched, or target-exists files keep their originals.
- Preflight lists fields WebP cannot preserve and allows overriding them by default; when permission is revoked those files are skipped individually. Other required metadata is still strictly verified and ignored fields are recorded.
- The default policy deletes source files directly, not via the system trash, and MediaSlim cannot undo it; the `trash` policy moves originals into a sibling `directory-trash` folder (disk space is not freed immediately and the tool never empties it automatically).
- If some files fail, other successful files may still be cleaned; the job ends as `PARTIAL` and makes clear that failed originals were kept.
- Same-name videos (`clip.mp4`) first rename the source to `clip.orig.mp4`; the new output takes `clip.mp4`, and cleanup only handles the `.orig` backup.
- Each job has a cross-process exclusive lock; the same job is never processed by two workers at once.

Four cleanup policies:

| Policy | Behaviour |
|---|---|
| Delete after conversion (default) | After all conversions finish, verify and clean up successful items one by one (delete) |
| Delete on commit | Each file enters cleanup immediately after verification and commit succeed (delete) |
| Move to trash after conversion | Successful originals move to sibling `directory-trash`, preserving relative paths; conflicts never overwrite and keep the original; disk space is not freed immediately |
| Convert only, keep sources | No source files are deleted |

## Quality presets

| Preset | Image quality / cwebp | Video CRF / x265 preset |
|---|---:|---|
| `lossless` (visually lossless, default) | 95 / `-m 6` | 18 / slow |
| `general` | 82 / `-m 4` | 24 / medium |
| `low_quality` | 75 / `-m 4` | 27 / medium |
| `custom` | 0–100 / `-m 4` | 0–51 / medium |

“Lossless” means visually lossless: sources already reasonably compressed with sufficient quality (JPEG estimated quality ≥ 90, already HEVC/AV1/VP9, high bitrate bppf ≥ 0.15) offer little gain and are skipped; PNG/BMP/TIFF use lossless WebP with byte-for-byte pixel verification; HDR/10-bit colour metadata and audio streams are preserved via stream copy. When a non-lossless preset is combined with a cleanup policy that deletes or moves originals, the UI and preflight show a risk warning. Source-quality adaptation is enabled by default: low-resolution/small/low-bitrate sources get a higher quality floor (image floor 90/93, video CRF cap 20/18); `lossless`-preset JPEGs additionally cap the target quality at the estimated source JPEG quality (visually lossless relative to source, avoiding larger output from higher-quality re-encoding); it can be disabled; see `docs/QUALITY_POLICY_V6.md`. Minimum saving defaults to 10% and is adjustable in advanced options. Images verify EXIF/GPS/XMP/ICC field by field; videos verify streams, rotation, HDR, chapters, and container tags.

## CLI and data

```bash
python3 -m mediaslim scan "D:\Photos" --mode image
python3 -m mediaslim prepare "D:\Photos" --mode image --cleanup keep
python3 -m mediaslim prepare "D:\Photos" --mode image --allow-metadata-loss
python3 -m mediaslim metadata-policy <jobId> --allow
python3 -m mediaslim metadata-policy <jobId> --deny
python3 -m mediaslim run-job <jobId>
python3 -m mediaslim convert "D:\Photos" --mode image --cleanup after --concurrency 4
python3 -m mediaslim convert "D:\Photos" --mode image --cleanup trash --preset lossless
python3 -m mediaslim run-jobs <jobId1> <jobId2> --parallel 2
python3 -m mediaslim extract "D:\Photos" --mode both
python3 -m mediaslim duplicates "D:\Photos" --threshold 8 --out report
python3 -m mediaslim recover
python3 -m mediaslim retry-cleanup <jobId>
```

- `--concurrency N`: per-job file concurrency (1–16; default 8 for images, 1 for videos)
- `--min-saving-percent N`: minimum saving ratio (0–100, default 10)
- `--parallel N`: number of jobs `run-jobs` runs at once (1–16, default 2)
- `--data-dir DIR`: override data directory
- `--json`: machine-readable output

Default data and temporary directory lives beside the executable:

- Windows: `<directory containing MediaSlim.exe>\MediaSlimData\`
- macOS: `<directory containing MediaSlim.app>/MediaSlimData/`

`tmp/` holds temporary files for the app, tool self-tests and child processes; `cache/` holds WebView cache. Explicit `--data-dir` / `MEDIASLIM_DATA_DIR` still take precedence. Per-file `.mediaslim.<uuid>.tmp` outputs and the root write/delete probe remain next to the source files because same-volume atomic rename and permission checks are safety requirements; they are not system temp files.

The job database is `jobs-python.db`; reports are written to `reports/<jobId>/manifest.json` and `manifest.csv`. The source-directory fingerprint database is `file-fp.db` (written only by fingerprint extraction; duplicate analysis is read-only). Sample cache lives in the app data directory `samples/` and is cleaned at startup; it never writes to source directories.

## Tests and development

Bundled synthetic test media: `tests/sample_media/` (JPEG/PNG, ready to use as a preflight, sample-comparison, or duplicate-analysis directory); release packages ship it as `sample-media/`.

```bash
python3 -m pytest tests -q
```

The Python test suite covers core policy, path/state rules, metadata comparison, filesystem adapters, SQLite job store, scan/preflight, conversion/cleanup, pause/resume, journal recovery, duplicate analysis, tool self-tests, Web API, sample mode, metadata pre-scan consent, and pywebview client entry. Tests use only temporary system directories and synthetic samples.

### CI / releases

- `.github/workflows/python.yml`: runs tests on Windows for push, PR, and manual triggers using a pinned no-WIC tool package for real conversion tests.
- `.github/workflows/macos.yml`: manual macOS arm64 test workflow used when GitHub macOS runner capacity is unavailable.
- `.github/workflows/release.yml`: after a `v*` tag is pushed, runs full verification, builds the Windows x64 PyInstaller asset, and uploads the GitHub Release and `SHA256SUMS`. The macOS arm64 package is built locally and attached to the same release.
- The Windows release bundles verified ffmpeg / ffprobe / no-WIC cwebp / ExifTool; macOS needs those external tools installed.

## Known limitations

- The Windows standalone build, pywebview native window, and installer are not yet validated; macOS arm64 has been built and smoke-tested locally.
- Subdirectory fingerprint extraction reuses verified rows from a parent `file-fp.db`; conversion lineage backfill is still not wired in.
- Hardware acceleration (advanced option) supports Windows NVIDIA RTX 30 series and later (NVENC/NVDEC) and macOS Apple M1 and later (VideoToolbox) using the provisional community baseline mapping `community-hardware-v1` (not yet calibrated on a real-device matrix); only 8-bit H.264/HEVC 4:2:0 SDR sources are supported, HDR/10-bit/other codecs are skipped with sources preserved, and hardware mode forces concurrency 1. VFR, multiple video streams, attachments/data streams, and non-`mov_text` subtitles are safely skipped.
- Real Windows validation, long paths, SMB disconnects, tray/notifications, and similar cross-platform scenarios still need coverage.
- The `quality-policy-v6` thresholds and lossless skip lines (JPEG estimated quality 90, video bppf 0.15) are still initial empirical values, not calibrated on a large real-device sample set.

## License

Code in this repository is under the [MIT License](LICENSE). Third-party components such as ffmpeg/x265, libwebp, ExifTool, SQLite, Flask, and Pillow have their own licenses; see [THIRD_PARTY.md](THIRD_PARTY.md).
