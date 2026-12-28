# Changelog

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

- **120 Python tests** (core policy/path/metadata port, adapters, store, engine, interruption/pause, recovery, duplicates, web API/CLI, tool self-tests; includes F8 digest/metadata-check gates).
