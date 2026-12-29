# Changelog

## 0.5.0 — 2026-12-29

### Added

- `quality-policy-v3`: visual-lossless `lossless` default preset, `general`, `low_quality`, `custom`; skip already reasonably compressed sources; lossless WebP with pixel verification; configurable minimum-saving ratio (default 10%) exposed in UI/API/CLI.
- Trash cleanup mode (`cleanup=trash`) moving originals to sibling `<root>-trash` with F8/journal recovery and no automatic release of released bytes.
- Risk warnings for non-lossless presets; source-quality adaptation explanations; aggregated preflight metadata-loss display with default-allowed metadata override.
- Active-task newest-first progress table with auto-follow, failure report, pending pause/cancel states, destructive-action confirmations, and bounded job detail payloads for 10k+ file libraries.
- Faster samples: adaptive 2–10s video preview, fast sample presets; visible blue comparison divider and fullscreen zoom/pan viewer; auto refresh on parameter changes with requested-to-effective adaptive quality display.
- Duplicate analysis: WebP feature indexing, directory-tree results with collapsed cross-directory similar groups, clickable folders opening the system file manager, configurable feature-extraction concurrency (default 8).
- Sampled packet-bitrate estimate (start + middle, 60s budget), bundled sample test media in `tests/sample_media/` and release archives.

### Fixed

- Windows: cwebp output via stdout, ExifTool CRLF ready markers, hidden subprocess consoles, Tk/PowerShell folder pickers, long/Unicode temp path handling, UNC paths, forced desktop exit and child-process cleanup.
- Metadata comparison ignores layout-derived `IFD1:ThumbnailOffset` while still verifying thumbnail data.
- UI version display with source revision and disabled stale asset caching; corrected documented module launch command.

## 0.4.1 — 2026-12-29

### Fixed

- Windows folder picker did nothing in the native client: pywebview 6 removed the module-level `create_file_dialog`, so both the new-job and duplicate-analysis pickers now use the window's `create_file_dialog(FileDialog.FOLDER)` (with legacy constant fallback).
- Duplicate-analysis picker no longer flashes a console window: it uses the native pywebview dialog, and the browser fallback runs PowerShell with hidden/no-console flags.
- Default preset is now `lossless` (visual lossless) across the web form, CLI, Web API, sample mode, and engine defaults.
- Simplified the desktop UI copy: removed the hero tagline, decorative kickers, step/privacy descriptions, and long helper paragraphs; kept functional risk warnings and preflight results.

## 0.4.0 — 2026-12-29

### Added

- Native pywebview desktop client (`mediaslim-gui`) and faster conversion pipeline: thread-local persistent ExifTool sessions, merged single-call ffprobe metadata/first-frame probing, and parallel digest/metadata/probe work per file without lowering quality/CRF or concurrency safety.
- WebP metadata pre-scan consent at preflight: WebP-incompatible fields (IPTC/Photoshop/File:Comment) must be explicitly allowed per job; unknown fields and other required metadata still fail or skip.
- Sample comparison mode: top-5 images or one 1-minute video clip cached under the app data directory, with side-by-side comparison and parameter apply.
- `quality-policy-v2` presets: `lossless` (visual lossless: WebP q95 / method 6, HEVC CRF 18 / slow), `general` (82/24), `low_quality` (75/27), `custom`. Removed legacy `recommended` / `high` / `smaller`.
- Visual-lossless safeguards: skip JPEGs with estimated quality ≥ 90, HEVC/AV1/VP9 and high-bppf (≥ 0.15) videos; lossless WebP for PNG/BMP/TIFF with byte-for-byte pixel verification; preserve 10-bit/HDR colour metadata and copy audio with profile/bitrate verification.
- Risk warnings in UI, preflight warnings, and CLI when a non-lossless preset is combined with deleting or trash cleanup.
- Trash cleanup mode (`cleanup=trash`): successful originals move to a sibling `A-trash` directory preserving relative paths, never overwrite, record `trash_path`/`trashed_bytes`, release 0 bytes, and reconcile through F8 journals/recovery.
- English README (`README_EN.md`) and a storage-saving section for digital hoarders.

### Changed

- `quality-policy-v2` replaces `quality-policy-v1` in reports/snapshots; v1 tier thresholds and 15%/20% low-gain gates remain unchanged.
- `cleanup=trash` uses the same F8 verification gates as deletion and is supported by `retry-cleanup` and recovery.
- Docs updated: `docs/QUALITY_POLICY_V2.md`, README (Chinese/English), ARCHITECTURE, DEVELOPMENT, AGENTS, CLAUDE.

### Tests

- **167 Python tests** covering presets/lossless skip rules, lossless WebP pixel verification, audio metadata strengthening, trash path/F8/recovery, and bilingual UI labels.

## 0.3.0 — 2026-12-28

Python cross-platform implementation (replaces the legacy .NET/WPF line).

### Added

- `mediaslim/` Python 3.11+ package at the repository root: pure quality/path/state/metadata core, SQLite `jobs-python.db` store, scan/preflight, image WebP + video HEVC pipeline, reports, journal recovery, and CLI.
- Cross-platform filesystem adapters (Windows / macOS / POSIX) behind one port; real root write/delete probe instead of OS-specific .NET file calls.
- Local Flask web UI: New task, Current task, History, Duplicate analysis. Preview → preflight → start, progress, per-file states, pause/resume/cancel, batch `run-jobs`.
- Journal intents persisted before F5 commit and F8 delete; crash recovery reconciles completed commits/cleanups and restores source backups when needed; forward-recovery of a commit requires a passed metadata proof, otherwise same-name backups are rolled back; recovery never starts a new delete automatically.
- Per-job `manifest.json` + `manifest.csv` reports; real cwebp EXIF/XMP and ffmpeg 10-bit HDR HEVC capability self-tests.
- F8 re-verifies the persisted metadata-check record plus source/output digests and re-hashes both files before deleting. `retry-cleanup` retries only CLEANUP_FAILED items of an uncancelled PARTIAL job without re-encoding.
- Per-root `file-fp.db` feature catalog, read-only exact/image/video duplicate candidate analysis, JSON/CSV export, and a Duplicates tab. Child roots reuse admitted fingerprint rows from ancestor databases.
- Exclusive cross-process job lock (fcntl / msvcrt); bounded analysis, per-task file concurrency and multi-job `run-jobs --parallel`.
- PyInstaller build script; macOS arm64 one-file `.app` built and smoke-tested, including a full prepare → convert → report run.
- Repository layout: Python package and tests live at the top level (`mediaslim/`, `tests/`). Removed legacy .NET/WPF source, tests, solution, installer, .NET scripts/workflows, pinned .NET toolchain, and old-only docs. README/DEVELOPMENT/ARCHITECTURE now document the Python implementation only.

### Fixed

- `Filesystem.write_new_file()` no longer unlinks a pre-existing target when `O_EXCL` fails; the probe cleanup also only touches files it created. Found by the new platform adapter contract tests.

### Tests

- **121 Python tests** (core policy/path/metadata port, adapters, store, engine, interruption/pause, recovery, duplicates, web API/CLI, tool self-tests; includes F8 digest/metadata-check gates).
