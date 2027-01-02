# MediaSlim

[![Python CI](https://github.com/MonOcean/media-slim/actions/workflows/python.yml/badge.svg)](https://github.com/MonOcean/media-slim/actions/workflows/python.yml)
[![Release](https://github.com/MonOcean/media-slim/actions/workflows/release.yml/badge.svg)](https://github.com/MonOcean/media-slim/actions/workflows/release.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

[简体中文](README.md) | English

**Local image / video compression and duplicate-content analysis tool.** Supports Windows (x64) and macOS (Apple Silicon). Everything runs locally: no account, no uploads.

## Vision

**Preserve quality, reduce storage.**

## Features

- Convert JPG/PNG and other images to WebP with adaptive parameters, reducing storage while staying visually lossless;
- Deduplicate resources using locality-sensitive hashing;
- Convert videos to HEVC (H.265) MP4 while preserving HDR / 10-bit colour metadata and audio streams;
- Verify every converted file's output, pixels, and metadata, and only apply the selected source cleanup policy to verified files;
- Sample comparison, task pause / resume / cancel, job history, and safe recovery after interruption.

> **Warning: video re-encoding is generally not recommended.** It typically consumes a large amount of compute time (hours for long videos) while often producing no significant storage reduction. Prefer image processing, or only use it when the source video clearly has room to shrink.

## Screenshots

![New task and preflight](docs/images/ui-preflight.png)

## Compression examples

Measured on the synthetic images shipped in `tests/sample_media/` with the default `lossless` (visually lossless) preset and source-quality adaptation enabled (measured on macOS arm64 with libwebp 1.2.4 / quality-policy-v10; the image path is unchanged from v9 and other versions may differ slightly):

| Source | Format | Source size | Output | Output size | Saving |
|---|---|---:|---|---:|---:|
| `demo-detail.jpg` | JPEG → WebP | 292,613 B (285.8 KB) | `demo-detail.webp` | 200,672 B (196.0 KB) | **31.4%** |
| `demo-soft.jpg` | JPEG → WebP | 141,515 B (138.2 KB) | `demo-soft.webp` | 123,682 B (120.8 KB) | **12.6%** |
| `demo-graphic.png` | PNG → lossless WebP | 5,049 B (4.9 KB) | `demo-graphic.webp` | 694 B (0.7 KB) | **86.3%** |

The comparison below shows `demo-detail.jpg` (left: source, right: MediaSlim WebP; top row: full image, bottom row: 1:1 centre-area detail):

![demo-detail.jpg before/after comparison](docs/images/before-after-demo-detail.jpg)

PNG uses lossless WebP with byte-for-byte pixel verification; these are synthetic samples and actual savings depend on image content, resolution, and existing compression. Reproduce:

```bash
mkdir -p /tmp/ms-demo-src
cp tests/sample_media/demo-detail.jpg tests/sample_media/demo-soft.jpg tests/sample_media/demo-graphic.png /tmp/ms-demo-src/
python3 -m mediaslim --data-dir /tmp/ms-demo-data convert /tmp/ms-demo-src \
  --mode image --cleanup keep --preset lossless --adaptive
```

## UI

The local UI has four pages:

| Page | Purpose |
|---|---|
| New job | Pick directory, image/video mode, cleanup policy, quality preset; scan and preflight |
| Current job | Progress, converted / skipped / failed, bytes actually freed, per-file state; pause / resume / cancel |
| History | Reopen past jobs; run multiple ready/paused jobs in parallel |
| Duplicate analysis | Extract fingerprints; read-only exact/similar candidates in a directory tree; cross-directory matches are grouped as similar directories, and clicking a folder name opens the system file manager |

The main flow has three steps: **choose directory → scan and preflight → start conversion**. Preflight shows candidates, estimated space, blocking reasons, and the selected cleanup policy; scanning and video preview can be stopped with “取消预检” (the task is marked cancelled with no output, cleanup, or source deletion). It only creates and immediately removes a probe file in the source root; it never converts or deletes media.

The new-job page offers **sample comparison**: up to the 5 largest images, or the 1 largest video with a resolution-adaptive clip of roughly 2–10 seconds; for very large folders sampling uses a bounded scan (about 4000 entries / 2 seconds) instead of traversing the whole directory; image samples use fast preview settings while video samples follow the job's x265 preset (same effective CRF/selection budget). Outputs live only in the app data directory `samples/`; source files are untouched and no formal output is occupied. Drag the blue divider to compare, click an image for fullscreen zoom, adjust preset, quality/CRF, and source-quality adaptation, then apply to the job form.

Preflight summarizes WebP-incompatible metadata fields (file counts, field counts, collapsible details): dropping those fields and continuing is allowed by default; unchecking skips those files individually while others proceed.

## Safety and cleanup

> **Read before starting**: the default policy **permanently deletes source files** after conversion and verification succeeds; deleted files do not go to the system trash and cannot be undone. You can instead choose “move originals to trash after conversion” (a sibling `directory-trash` folder; still irreversible once emptied) or “convert only, keep source files”. For a first run, choose “keep source files” or make a backup.
>
> **Antivirus notice**: batch cleanup after conversion (deleting or moving originals to trash) may be misclassified as ransomware behaviour by some antivirus/endpoint security products, which can block the process or terminate it during the cleanup phase. If this happens, add the MediaSlim program directory, the `MediaSlimData` directory, and the source directory being cleaned to the antivirus trust/allow list, or use the “convert only, keep source files” policy first. Cleanup is logged to `MediaSlimData/logs/mediaslim.log`; if interrupted, the last log entry identifies the file in progress.

- Only files whose conversion, metadata verification, and commit all succeed enter the cleanup flow; failed, skipped, low-gain, metadata-mismatched, or target-exists files keep their originals.
- **Final outputs are never cleanup targets.**
- Same-name videos (e.g. `clip.mp4`) first rename the source to `clip.orig.mp4`; the new output takes `clip.mp4`, and cleanup only handles the `.orig` backup.
- The default policy deletes source files directly, not via the system trash, and MediaSlim cannot undo it; the `trash` policy moves originals into a sibling `directory-trash` folder (disk space is not freed immediately and the tool never empties it automatically).
- If some files fail, other successful files may still be cleaned; the job ends as `PARTIAL` and makes clear that failed originals were kept.
- Batch deletion/move-to-trash may be misclassified by antivirus software; if cleanup is terminated, add the program, data, and source directories to the trust/allow list and check `MediaSlimData/logs/mediaslim.log` to locate the interrupted file.

Four cleanup policies:

| Policy | Behaviour |
|---|---|
| Delete after conversion (default) | After all conversions finish, verify and clean up successful items one by one (delete) |
| Delete on commit | Each file enters cleanup immediately after verification and commit succeed (delete) |
| Move to trash after conversion | Successful originals move to sibling `directory-trash`, preserving relative paths; conflicts never overwrite and keep the original; disk space is not freed immediately |
| Convert only, keep sources | No source files are deleted |

## Quality presets

| Preset | Image quality / cwebp | Video baseline CRF / default x265 preset |
|---|---:|---:|
| `lossless` (visually lossless, default) | 95 / `-m 6` | 18 / medium |
| `general` | 82 / `-m 4` | 24 / fast |
| `low_quality` | 75 / `-m 4` | 27 / fast |
| `custom` | 0–100 / `-m 4` | 0–51 / fast |

“Lossless” means visually lossless: video sources that are already HEVC/AV1/VP9 or have sufficient bitrate (bppf ≥ 0.15) offer little gain and are skipped; JPEG uses a conservative content-detail quality table with the minimum-saving threshold deciding whether to commit; PNG/BMP/TIFF use lossless WebP with byte-for-byte pixel verification; HDR/10-bit colour metadata and audio streams are preserved via stream copy. When a non-lossless preset is combined with a cleanup policy that deletes or moves originals, the UI and preflight show a risk warning.

Source-quality adaptation is enabled by default: images get a higher quality floor when the source is small/low-resolution/low-bitrate (floor 90/93), and `lossless`-preset JPEGs use a conservative content-detail lookup table; for videos under `lossless` / `general`, short segments are planned by the video-stream duration, actually preview-encoded, and in automatic metric mode checked against both VMAF and SSIM (so high-motion or fine-texture scenes where VMAF saturates do not lose detail), choosing the highest CRF / lowest hardware quality parameter that meets the visual thresholds (`lossless`: VMAF 96/94 and SSIM 0.992/0.990, CRF 16–24; `general`: VMAF 95/93 and SSIM 0.988/0.985, CRF 18–28), while an estimated whole-file saving clearly below the default 10% threshold (with a 5-percentage-point estimation safety margin, i.e. below 5% at the default threshold) skips the file early at preflight and keeps the source; borderline estimates continue to the full encode and are judged by the real output size. When VMAF is unavailable or fails at runtime, selection falls back to SSIM; failed/timed-out previews or unsupported metrics fall back to the preset baseline without failing the job. Encoding, preview and reference extraction explicitly preserve full-range (`pc`/`yuvj`) levels with matching `color_range` metadata to avoid playback level shifts. `low_quality` / `custom` and adaptive off stay fixed at the baseline with no preview selection. Adaptive off keeps image baseline 95 and the video preset baseline. Minimum saving defaults to 10% and is adjustable in advanced options. Images verify EXIF/GPS/XMP/ICC field by field; videos verify streams, rotation, HDR, chapters, and container tags.

Advanced options also support hardware encoding (Windows NVIDIA RTX 30 series and later / macOS Apple M1 and later), limited to 8-bit H.264/HEVC 4:2:0 SDR sources; unsupported sources are skipped and kept. Hardware source-quality adaptation also runs real preview encodes with the same hardware backend and native parameters as the final encode (NVENC `cq` / VideoToolbox `q:v`) and applies the selected native values directly to the full-file encode.

## QA

### Why WebP and H.265?

**Images: WebP**

- Typically 25–35% smaller than JPEG at similar quality and much smaller than PNG, covering photos, transparency, and screenshots in one format.
- Broad browser, mobile, and desktop support; libwebp is free and open source with mature tooling.
- Compression is not as extreme as AVIF/JPEG XL, but compatibility and encoding speed are more balanced for “compress and use immediately”.

**Video: H.265 / HEVC**

- Typically saves about 30–50% bitrate vs. H.264 at similar quality, with mature 10-bit / HDR support.
- Wide hardware decoding support on phones, TVs, GPUs, and local players; x265 is free, open source, and tunable.
- Compression is lower than AV1 / VVC, but compatibility and tooling are more stable; MP4/hvc1 plays more widely than VP9 in local files.

### What are the known drawbacks?

**WebP**

- Limited metadata support: IPTC, Photoshop IRB, and some comment fields cannot be preserved; files are skipped unless explicitly allowed.
- Lossy WebP always uses 4:2:0 chroma subsampling, so text edges and high-contrast lines can soften; at high quality its size advantage over JPEG shrinks.
- Some professional editors, print workflows, legacy software, and old devices still prefer JPEG/PNG.

**H.265 / HEVC**

- Complex patent licensing; some systems/browsers/players need hardware decoding or an extra HEVC extension (e.g. HEVC Video Extensions on Windows).
- Software encoding is slow (especially x265 medium / CRF 18); hardware encoding quality and HDR metadata support vary by GPU/driver.
- Transcoding is lossy again: already good sources see little gain and are skipped.
- Less compatible than H.264; older devices or some web players may not play it directly.

## Download

[v1.0.1 Release](https://github.com/MonOcean/media-slim/releases/tag/v1.0.1):

- `MediaSlim-1.0.1-windows-x64.zip`: Windows x64 portable package bundled with ffmpeg / ffprobe / no-WIC cwebp / ExifTool
- `MediaSlim-1.0.1-macos-arm64.zip`: macOS arm64 `.app`
- `SHA256SUMS`: SHA-256 checksums for the assets above

The Windows package bundles the required external tools; on macOS, `ffmpeg` / `ffprobe` / `cwebp` / `ExifTool` must be available on the system.

## Run from source (optional)

Requires Python 3.11+:

```bash
python3 -m pip install -e .
python3 -m mediaslim tools      # check external tools
python3 -m mediaslim.gui        # launch the native desktop window (or mediaslim-gui)
python3 -m mediaslim ui         # browser UI mode
```

External tool requirements:

- `ffmpeg` and `ffprobe` in the same directory (`libx265` required; 10-bit HEVC decoding must work)
- `cwebp` (Windows must use a **no-WIC** build, otherwise EXIF/XMP is lost)
- `ExifTool` (`exiftool.exe` on Windows; on Unix a Perl script plus `perl`)

Tool lookup order: `MEDIASLIM_TOOL_DIR` → `tools/` next to the executable → `PATH`; individual overrides are also available via `MEDIASLIM_FFMPEG`, `MEDIASLIM_FFPROBE`, `MEDIASLIM_CWEBP`, `MEDIASLIM_EXIFTOOL`, `MEDIASLIM_PERL`. Preflight runs real self-tests for cwebp metadata round-tripping and ffmpeg HDR10 10-bit HEVC encode/decode.

## CLI and data

```bash
python3 -m mediaslim scan "D:\Photos" --mode image
python3 -m mediaslim prepare "D:\Photos" --mode image --cleanup keep
python3 -m mediaslim convert "D:\Photos" --mode image --cleanup after --concurrency 4
python3 -m mediaslim convert "D:\Photos" --mode image --cleanup trash --preset lossless
python3 -m mediaslim run-job <jobId>
python3 -m mediaslim run-jobs <jobId1> <jobId2> --parallel 2
python3 -m mediaslim metadata-policy <jobId> --allow
python3 -m mediaslim extract "D:\Photos" --mode both
python3 -m mediaslim duplicates "D:\Photos" --threshold 8 --out report
python3 -m mediaslim recover
python3 -m mediaslim retry-cleanup <jobId>
```

Common options: `--concurrency N` per-job file concurrency (1–16; default 8 for images, 1 for videos); `--min-saving-percent N` minimum saving ratio (0–100, default 10); `--parallel N` concurrent jobs; `--data-dir DIR` override data directory; `--json` machine-readable output.

Default data and temporary directory lives beside the executable:

- Windows: `<directory containing MediaSlim.exe>\MediaSlimData\`
- macOS: `<directory containing MediaSlim.app>/MediaSlimData/`

`tmp/` holds temporary files and `cache/` holds UI cache; explicit `--data-dir` / `MEDIASLIM_DATA_DIR` take precedence. The job database is `jobs-python.db`; reports are written to `reports/<jobId>/manifest.json` and `manifest.csv`. Sample cache lives in the data directory `samples/` and is cleaned at startup.

## License

This project is licensed under the [MIT License](LICENSE). Third-party components (ffmpeg/x265, libwebp, ExifTool, SQLite, Flask, Pillow, etc.) are described in [THIRD_PARTY.md](THIRD_PARTY.md).
