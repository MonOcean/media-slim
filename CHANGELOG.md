# Changelog

## 0.3.0 — 2026-12-28

Python cross-platform main implementation.

### Added

- New Python 3.11+ package (`python/mediaslim`) replacing the .NET/WPF main line: pure quality/path/state/metadata core, SQLite `jobs-python.db` store, scan/preflight, image WebP + video HEVC pipeline, reports, journal recovery, and CLI.
- Cross-platform filesystem adapters (Windows / macOS / POSIX) behind one port; real root write/delete probe instead of OS-specific .NET file calls.
- Local Flask web UI: New task, Current task, History, Duplicate analysis. Preview → preflight → start, progress, per-file states, pause/resume/cancel, batch `run-jobs`.
- Journal intents persisted before F5 commit and F8 delete; crash recovery reconciles completed commits/cleanups and restores source backups when needed; forward-recovery of a commit requires a passed metadata proof, otherwise same-name backups are rolled back; recovery never starts a new delete automatically.
- Per-job `manifest.json` + `manifest.csv` reports; real cwebp EXIF/XMP and ffmpeg 10-bit HDR HEVC capability self-tests.
- F8 re-verifies the persisted metadata-check record plus source/output digests and re-hashes both files before deleting. `retry-cleanup` retries only CLEANUP_FAILED items of an uncancelled PARTIAL job without re-encoding.
- Per-root `file-fp.db` feature catalog, read-only exact/image/video duplicate candidate analysis, JSON/CSV export, and a Duplicates tab. Child roots reuse admitted fingerprint rows from ancestor databases.
- Exclusive cross-process job lock (fcntl / msvcrt); bounded analysis, per-task file concurrency and multi-job `run-jobs --parallel`.
- PyInstaller build script; macOS arm64 one-file `.app` built and smoke-tested, including a full prepare → convert → report run.
- README/DEVELOPMENT switched to the Python implementation; old .NET/WPF remains temporarily as a migration reference.

### Fixed

- `Filesystem.write_new_file()` no longer unlinks a pre-existing target when `O_EXCL` fails; the probe cleanup also only touches files it created. Found by the new platform adapter contract tests.

### Tests

- **120 Python tests** (core policy/path/metadata port, adapters, store, engine, interruption/pause, recovery, duplicates, web API/CLI, tool self-tests; includes F8 digest/metadata-check gates).

## 0.2.2 — 2026-12-27

Startup robustness for unwritable data directories.

### Fixed

- **Startup crash when `%LOCALAPPDATA%\MediaSlim` cannot be created or written**: default data directory resolution now tries fallbacks in order — `%APPDATA%\MediaSlim`, `<app>\MediaSlimData`, `%TEMP%\MediaSlim` — and starts with the first writable location. The GUI shows a warning with the actual data directory and the reason; the tools panel displays the data directory too; CLI prints a warning to stderr. If `%TEMP%` is used, the notice warns it may be cleaned by Windows.
- **No silent crash on startup**: removed `StartupUri`; `App.OnStartup` creates the main window inside a try/catch, shows a clear error dialog when initialization fails (including all-fallback failure listing attempted paths), and exits with code 1 instead of terminating with an unhandled exception. A dispatcher-level unhandled-exception guard shows a final message and exits gracefully.
- Explicit `MEDIASLIM_DATA_DIR` / `--data-dir` values are never silently replaced; an unusable override now throws an actionable `DataDirectoryException` naming the path, exception and the override variable.
- Windows smoke now points `MEDIASLIM_DATA_DIR` at a regular file to verify an explicit bad data directory produces an actionable dialog and a graceful exit code 1 (not an unhandled crash).
- Tests: 102 total (+4): AppPaths fallback when a file blocks the data path, fallback on Unix permission denial, all-candidates-failed error listing, explicit override is not silently replaced.

## 0.2.1 — 2026-12-27

Windows preflight permission review follow-up.

### Fixed

- **Permission diagnostics in preflight**: the root write/delete probe now reports the exact stage (create / write / delete-verify), full probe path, exception type, HRESULT and Win32 code, plus actionable guidance. A create-denied problem is no longer conflated with "created fine but delete/SMB sharing denied".
- **Transient sharing violations**: delete/verify is retried with bounded backoff (4 attempts, ~1 s) to ride out Defender / search indexer / sync / SMB short locks; cleanup of a failed probe is best-effort and reports leftovers.
- **Preflight no longer sticks in PREFLIGHTING**: unexpected exceptions from tool capability self-tests are caught as preflight reasons; cancellation resets to DRAFT.
- **Tool self-test temp directory resilience**: directory creation is inside the error boundary and falls back `%TEMP%` → `MEDIASLIM_DATA_DIR` → `%LOCALAPPDATA%\MediaSlim\selftest`. Failures explicitly say they are temp-dir problems, not source-dir permission. Only successful self-tests are cached.
- **ReadOnly source files** are counted in preflight warnings; F8 delete failures name the read-only attribute explicitly (original kept).
- CLI startup (AppPaths / JobStore / tool discovery) is now inside the top-level error handler.

### Tests

- 98 total (was 97): added an unwritable-root preflight regression (stage/path/HRESULT/hint, DRAFT status). Review finding + report: see `docs/TROUBLESHOOTING.md` “Windows 预检“无法写入””.

### Documentation

- README rewritten as a user-facing guide (download, quick start, cleanup policies, presets, troubleshooting, privacy, limitations). Developer build/test/release details moved to `docs/DEVELOPMENT.md`; command-line reference moved to `docs/CLI.md`; detailed Windows permission troubleshooting moved to `docs/TROUBLESHOOTING.md`.

## 0.2.0 — 2026-12-27

Windows deployment QA follow-up and second-version throughput work.

### Fixed

- **Windows GUI startup crash (P0)**: `ProgressBar.Value` now explicitly binds `ProgressPercent` with `Mode=OneWay`. A read-only property no longer throws at window load (exit code `-532462766`).
- **Windows publish overwrite (P0)**: `scripts/package-windows.ps1` publishes only the self-contained App. Its Worker project reference supplies the matching `MediaSlim.Worker.exe/dll/deps/runtimeconfig`; the script never copies a separate Worker runtime over the App. It verifies `MediaSlim.Worker.exe` exists and `WindowsBase.dll` is assembly version 10.x. New `scripts/smoke-windows.ps1` starts the real publish directory and requires a visible main window.
- **cwebp WIC metadata loss (P1)**: preflight now runs a real EXIF/XMP round-trip through ffmpeg → ExifTool → cwebp `-metadata all` → ExifTool and fails with a clear no-WIC message if metadata was dropped. `toolchain.lock.json` pins the verified Windows build (`libwebp 1.6.0 no-WIC`, SHA-256) and `ffmpeg 9.1 essentials_build` (SHA-256).
- **ffmpeg decoder capability gap (P1)**: video preflight no longer trusts only the presence of `libx265`; it encodes a tiny HDR10 10-bit HEVC sample and decodes it with errors fatal. Broken ffmpeg snapshots are rejected before a task starts. `tools --self-test` exposes the same checks.

### Added

- **Per-task file concurrency**: `--concurrency N` (1–16; CLI/UI default 2), stored as `jobs.concurrency`, drives a concurrent F0–F8 scheduler. JobStore uses per-thread SQLite connections (WAL + busy_timeout) for safe concurrent workers. Job-level file lock prevents two schedulers from owning the same job.
- **Multi-task parallelism**: `run-jobs <jobId>... --parallel N` runs independent tasks in parallel (own JobStore/JobRunner/job lock, semaphore-limited), and the WPF History page has “并行运行待开始 / 已暂停任务” with a parallel-task count. Per-task file concurrency comes from that job's snapshot.
- On-commit cleanup is now scheduled immediately and may overlap later conversion tasks (no longer waits for the whole conversion queue to drain). After-conversion cleanup still starts only when the conversion queue is drained.
- Windows CI job now publishes a clean self-contained App and runs the WindowsBase/GUI startup smoke script.
- **GitHub Release v0.2.0** ships `MediaSlim-Setup-0.2.0.exe` (Inno Setup, current-user install, no admin) and `MediaSlim-0.2.0-win-x64-portable.zip` with the self-contained .NET runtime and pinned ffmpeg/no-WIC cwebp/ExifTool tools. Built and smoke-tested by the tag-triggered Windows release workflow.
- Regression tests: 97 total (was 89): concurrent file workers for both cleanup policies, concurrency pause/resume, two jobs parallel with independent stores, job-lock rejection, ProgressBar OneWay binding, packaging-script guard, toolchain manifest pins.

### Still not done

Real Windows runtime polish still needs wider manual validation (tray/notification, SMB disconnect, long paths, file-in-use classification), installer build/signing, hardware encoder calibration, real-camera `quality-policy-v1` calibration, drive-letter→UNC canonicalization, and video keyframe thumbnails. See README “实现状态 / 已知限制”.
