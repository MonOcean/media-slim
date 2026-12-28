# 质量预设重构与回收站模式 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 增加“无损 / 一般 / 低质转化”三档预设（视觉无损语义）、非无损删除风险提醒，以及将 F8 原档移入同级 `A-trash` 的回收站清理模式。

**Architecture:** 纯领域规则放在 `mediaslim/core/`（预设表、v2 版本、回收站路径、清理模式）；`engine.py` 负责无损跳过判定、无损 WebP 像素校验、视频色彩/音频保留与 F8 移入回收站；`recovery.py` 对账 trash journal；前端/CLI/试样共用同一预设与提示。

**Tech Stack:** Python 3.11+、Flask、Pillow、cwebp、ffmpeg/libx265、ExifTool、SQLite。

**Spec:** `docs/superpowers/specs/2026-12-29-quality-presets-trash-design.md`

## Global Constraints

- 低收益门槛固定：图片 15% / 视频 20%；自适应只能升质量。
- 元数据缺失/改写必须失败或跳过；不放宽 `MetadataComparer`；不放宽预扫许可。
- 只有 F8 的 `_cleanup_file` 可删除/移出源文件；目标必须是重新计算的 `cleanupTargetPath`，绝不等于 `finalOutputPath`；不覆盖已有目标或回收站目标；临时输出名不变。
- 跳过/失败/取消不删源；`released_bytes` 只在 F8 成功落账后计且只计一次；回收站模式 `released_bytes=0`。
- 默认清理策略仍是 `after`（删除）；开始时按钮文案随策略变化。
- 不新增第三方依赖；不修改真实媒体；测试只用 `tmp_path`。
- 新增策略常量/预设必须更新文档、测试与策略版本 `quality-policy-v2`。

## Review Focus

- 同名视频（`a.MP4 → a.mp4`）在 trash 模式：移走的是 `.orig.mp4`，最终 HP 输出仍在原路径，且释放字节为 0。
- 回收站目标已存在或父路径为 symlink/reparse：F8 必须失败并保留源，绝不覆盖/跟随链接。
- 高质 JPEG（估算 q ≥ 90）与高 bppf/HEVC/AV1/VP9 视频在 lossless 预设下必须在预检阶段跳过，源保持原样。
- PNG/BMP/TIFF 无损 WebP 像素校验失败：必须 FAILED 不提交、不清理；16 位/CMYK 等不支持模式跳过。
- 非无损预设 + 删除/trash 清理：预检 warnings、前端与 CLI 都必须出现风险提醒；`keep` 不出现“删除”提示。

---

### Task 1: 领域层 v2 预设与阈值

**Files:**
- Modify: `mediaslim/core/models.py`, `mediaslim/core/quality.py`, `tests/test_quality_policy.py`
- Test: `tests/test_quality_policy.py`

**Interfaces:**
- Produces: `QUALITY_POLICY_VERSION = "quality-policy-v2"`; `PRESET_BASELINES: dict[str, dict[str, int | None]]`; `DEFAULT_PRESET = "general"`; `LOSSLESS_IMAGE_QUALITY = 95`; `LOSSLESS_VIDEO_CRF = 18`; `LOSSLESS_SKIP_JPEG_QUALITY = 90`; `LOSSLESS_SKIP_VIDEO_BPPF = 0.15`; `is_lossless_preset(preset: str) -> bool`。
- Snapshot includes `presets` and new thresholds `lossless.skipJpegQuality`, `lossless.skipVideoBppf`.

- [ ] Write failing tests for v2 version/snapshot/presets/new constants and old preset rejection in engine later.
- [ ] Implement constants and snapshot; update existing v1 assertions to v2.
- [ ] Run `python3 -m pytest tests/test_quality_policy.py -q`.

### Task 2: 回收站路径规则、清理模式与目录原语

**Files:**
- Modify: `mediaslim/core/models.py`, `mediaslim/core/path_policy.py`, `mediaslim/core/state_machine.py`, `mediaslim/ports.py`, `mediaslim/platforms/posix.py`
- Test: `tests/test_path_and_state.py`, `tests/test_platform_adapters.py`

**Interfaces:**
- Add `CleanupMode.TRASH = "TRASH"`; `ErrorCodes.SOURCE_ALREADY_GOOD`, `ErrorCodes.LOSSLESS_UNSUPPORTED`.
- `get_trash_root(root_path: str) -> str | None`; `get_trash_destination(root_path: str, relative_path: str) -> str`; `trash_relative_path(root_path: str, target_path: str) -> str`.
- `is_excluded_directory_name` excludes names ending `-trash`.
- `Filesystem.ensure_directory(path: str) -> None` implemented in `PosixFilesystem` (Windows/macOS inherit), refusing file/symlink/reparse existing components, concurrent-safe.
- Copy: names/descriptions/start button for TRASH; `may_schedule_cleanup` allows TRASH.

- [ ] Write failing tests for trash root/destination/traversal/root rejection/`*-trash` exclusion/copy/ensure_directory.
- [ ] Implement.
- [ ] Run targeted tests.

### Task 3: 图片元数据探测、音频字段与严格比对

**Files:**
- Modify: `mediaslim/core/models.py`, `mediaslim/mediaprobe.py`, `mediaslim/core/metadata_compare.py`
- Test: `tests/test_mediaprobe.py`, `tests/test_metadata_compare.py`

**Interfaces:**
- `ImageInfo` dataclass (`width, height, format, animated, mode, jpeg_quality`); `probe_image_info(path) -> ImageInfo`; `estimate_jpeg_quality_from_quantization(qtables: dict) -> int | None`; keep `probe_image_size` returning 4-tuple.
- `AudioStreamInfo.profile: str = ""`, `AudioStreamInfo.bit_rate: int | None = None`; `compare_videos` requires audio profile equal when source non-empty and bit_rate within 1% when source present.
- Parse audio profile/bit_rate from ffprobe.

- [ ] Write failing tests (JPEG quality estimation from synthetic tables; audio profile/bitrate mismatch/equal).
- [ ] Implement.
- [ ] Run targeted tests.

### Task 4: 存储、报告与回收站字段

**Files:**
- Modify: `mediaslim/store.py`, `mediaslim/report.py`, `mediaslim/core/models.py` (JobCounts optional)
- Test: `tests/test_python_app.py` (store/migration/counts), `tests/test_recovery.py` if needed.

**Interfaces:**
- `items.trash_path TEXT` migration + `ITEM_COLUMNS` + `counts()["trashed_bytes"]`; manifest includes `trash_path`.

- [ ] Write failing migration/counts/report tests.
- [ ] Implement.
- [ ] Run targeted tests.

### Task 5: 引擎预设、无损规则、风险提醒

**Files:**
- Modify: `mediaslim/engine.py`, `mediaslim/sample.py`
- Test: `tests/test_python_app.py`, `tests/test_samples.py`

**Interfaces:**
- `PRESET_BASELINES` drives `baseline_for`; `validate_options` accepts only `lossless/general/low_quality/custom`.
- `_image_encode_args(tools, source, temp, kind, preset, effective) -> list[str]`; `_verify_lossless_webp_pixels(source, output) -> None`.
- Lossless image: JPEG est q ≥90 skip `SOURCE_ALREADY_GOOD`; PNG/BMP/TIFF lossless WebP + pixel verify; unsupported modes skip `LOSSLESS_UNSUPPORTED`.
- Lossless video: skip HEVC/AV1/VP9 (`ALREADY_EFFICIENT`) and bppf ≥0.15 (`SOURCE_ALREADY_GOOD`); skip non-4:2:0 / >10-bit (`LOSSLESS_UNSUPPORTED`); >8-bit output 10-bit; audio copy + strengthened compare.
- Preflight adds `preset`, `preset_risk_warning`, `trash_root`; warnings include risk; UI/CLI texts updated later.
- Sample uses same preset/skip/lossless encode logic.

- [ ] Write failing tests for presets, high-quality skip, lossless WebP pixels, video skip/10-bit, risk warnings.
- [ ] Implement engine/sample.
- [ ] Run targeted tests.

### Task 6: 引擎 F8 回收站与恢复

**Files:**
- Modify: `mediaslim/engine.py`, `mediaslim/recovery.py`
- Test: `tests/test_python_app.py`, `tests/test_recovery.py`

**Interfaces:**
- `_cleanup_file` branches on `normalize_cleanup(job["cleanup"]) == "trash"`: verify all existing F8 gates, compute trash destination from cleanup target relative to root, ensure dirs, no-overwrite `rename_no_replace`, journal payload includes `trash_root`/`trash_destination`, state CLEANED, `released_bytes=0`, `trash_path=dest`.
- `_cleanup_phase` runs for `after` and `trash`.
- `_recover_cleanup` handles trash destination branches; stuck CLEANING reconciliation understands trash.
- `retry_cleanup` works for trash.

- [ ] Write failing tests: image/subdir/same-name video trash; collision keeps source; recovery moved/not-moved/missing; retry.
- [ ] Implement.
- [ ] Run targeted tests.

### Task 7: 前端、CLI、文档与全量验证

**Files:**
- Modify: `mediaslim/web/server.py`, `mediaslim/web/templates/index.html`, `mediaslim/web/static/app.js`, `mediaslim/web/static/app.css`, `mediaslim/cli.py`, `docs/QUALITY_POLICY_V1.md` (or V2 doc), `README.md`, `docs/ARCHITECTURE.md`, `docs/DEVELOPMENT.md`, `AGENTS.md`, `CLAUDE.md`
- Test: `tests/test_app_paths_web.py`, `tests/test_samples.py`, `tests/test_client.py`

- [ ] Update CLI choices/defaults/warnings/output; Web API labels; frontend presets, trash radio, dynamic risk hint, trash state label, sample labels.
- [ ] Update docs to v2/presets/trash/risk.
- [ ] Run `python3 -m pytest tests -q`, `git diff --check`, JS syntax check if available.
- [ ] Fix failures without weakening safety assertions.
