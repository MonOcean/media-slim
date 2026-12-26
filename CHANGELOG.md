# Changelog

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
