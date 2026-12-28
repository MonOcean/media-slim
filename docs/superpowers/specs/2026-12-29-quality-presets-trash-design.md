# 质量预设重构（视觉无损 / 一般 / 低质转化）与回收站清理模式设计

日期：2026-12-29
状态：待用户确认

## 1. 目标与动机

用户要求：

1. 预设参数对应**无损、一般、低质转化**三档；选择非无损预设时，对原档删除给出风险提醒。
2. 这里的“无损”是**视觉无损**而非数据无损：
   - 对“已经很好的源”必须跳过，避免二次编码造成不可逆劣化。
   - 编码参数更严格。
   - 视频的 HDR、色彩细节与高质量音频必须保留。
3. 新增**回收站模式**：分析目录为 `A` 时，把应当删除的原档移入同级 `A-trash` 目录，而不是直接删除。

## 2. 用户已确认的决定

| 决策点 | 选择 |
|---|---|
| 无损图源（PNG/BMP/TIFF） | 无损预设下用 WebP 无损编码（`cwebp -lossless`），提交前校验解码像素与源完全一致；不支持的位深/色模式跳过 |
| 三档参数（图片 quality / 视频 CRF） | 无损 **95 / 18**，一般 **82 / 24**，低质转化 **75 / 27** |
| 回收站布局 | `A-trash/<相对原目录的路径>`，保留子目录；冲突时清理失败并保留源，不覆盖 |
| 旧预设 | **移除** `recommended` / `high` / `smaller`；保留 `custom` |

## 3. 非目标 / 反目标

- 不声称“无损”是数学/比特无损；视频仍是 HEVC 有损重编码，只是参数严格且对已优质源跳过。
- 不新增 SSIM/VMAF/Butteraugli 等客观质量门（本次范围外，后续可另行设计）。
- 不改变低收益门槛（图片 15% / 视频 20%），不改变自适应“只升不降”和 F0–F8 安全规则。
- 不放宽元数据比对与预扫许可；不新增静默 strip；未许可的不兼容字段仍跳过/失败。
- 回收站不自动清空、不跨卷复制（跨设备 rename 失败则 `CLEANUP_FAILED`，保留源）；不覆盖已有回收站文件、不自动加序号。
- 不删除或迁移用户已有的旧任务记录；旧任务仍可查看历史报告。
- 不实现真实样本阈值标定；新增的“已足够好”阈值先写为显式常量并注明待标定。

## 4. 预设与策略版本

`mediaslim/core/quality.py` 提升策略版本为 `quality-policy-v2`（`models.QUALITY_POLICY_VERSION` 同步），旧 v1 档位阈值/下限/上限/低收益逻辑保持不变。

```python
PRESET_BASELINES = {
    "lossless":    {"image": 95, "video": 18},
    "general":     {"image": 82, "video": 24},
    "low_quality": {"image": 75, "video": 27},
    "custom":      {"image": None, "video": None},
}
```

- 校验只接受这四个预设名；`baseline_for` 从该表取值，`custom` 仍需要显式 baseline。
- 默认预设从 `recommended` 改为 `general`（数值不变：图片 82 / 视频 24 / medium）。
- 引擎编码策略：
  - 无损预设：图片 `cwebp -m 6`；视频 `x265 -preset slow -crf 18`。
  - 一般 / 低质 / 自定义：图片 `-m 4`；视频 `-preset medium`（保持现状）。
- 默认清理策略仍为 `after`（删除原档），不改默认。
- 快照增加预设表与无损阈值，报告/预检冻结 `preset`、`baseline`。

## 5. “无损”预设行为

### 5.1 图片

- JPEG（有损）：
  - `quality = 95`，`method = 6`，元数据沿用现有 `-metadata all` 与预扫/许可流程。
  - 用 Pillow 读取 JPEG 量化表，按 IJG 标准表估算源 JPEG quality。估算值 **>= 90**（常量 `LOSSLESS_SKIP_JPEG_QUALITY = 90`）→ 跳过，`error_code = SOURCE_ALREADY_GOOD`，保留源文件。
  - 估算不可用（无量化表）时不据此跳过。
- PNG / BMP / TIFF（无损图源）：
  - 使用 `cwebp -lossless -z 9 -metadata all -mt` 输出 WebP（不传 `-q/-m`）。
  - 编码后解码源图与输出图（Pillow），统一到 RGB/RGBA 后逐字节比较尺寸与像素；不一致 → `FAILED / OUTPUT_MISMATCH`，不提交、不清理。
  - 仅支持 8 位像素模式（`1/L/LA/P/PA/RGB/RGBA`）；16 位、CMYK、YCbCr 等无法用 WebP 无损保留的模式 → `SKIPPED / LOSSLESS_UNSUPPORTED`。
  - 低收益门槛仍为 15%，不达标 `SKIPPED / LOW_GAIN`。
- 非无损预设（一般 / 低质 / 自定义）行为不变（有损 WebP，不跳过高质量源）。

### 5.2 视频

- 已足够好的源跳过（仅无损预设）：
  - 源视频编码为 `hevc` / `av1` / `vp9` → `SKIPPED / ALREADY_EFFICIENT`。
  - 视频流码率（`STREAM` 或 `PACKET_ESTIMATE`，不能用 `TOTAL_UPPER_BOUND` 证明）计算 `bppf >= 0.15`（常量 `LOSSLESS_SKIP_VIDEO_BPPF = 0.15`，待真实样本标定）→ `SKIPPED / SOURCE_ALREADY_GOOD`。
- 色彩细节：
  - 源位深 > 8（HDR 或 10-bit SDR）输出 `yuv420p10le`；否则 `yuv420p`。现有 HDR10 参数、色彩标记、mastering display / CLL 校验全部保留。
  - 无损预设下，源像素格式不是 4:2:0 或位深 > 10（如 4:2:2/4:4:4/12-bit）→ `SKIPPED / LOSSLESS_UNSUPPORTED`，避免隐式降色度/位深（原档保留）。
  - 其他预设保持现有 4:2:0 转换行为。
- 音频/字幕：
  - 继续 `-c:a copy`、`-c:s copy`，不重编码；不支持的音频/字幕编码仍安全跳过（源保留）。
  - `compare_videos` 增加音频 `profile` 与 `bit_rate`（源存在时要求输出存在且相对误差 ≤1%）比对，强化“高质量音频被原样保留”的证明。
- 低收益门槛仍为 20%。

### 5.3 示例与试样模式

- `sample.py` 使用同一预设表、同一跳过判定、同一图片编码参数与无损像素校验：
  - 无损预设跳过已足够好的 JPEG/视频，并给出试样警告。
  - 无损图源试样生成无损 WebP 并做像素校验。
- 试样仍只写应用数据目录，不触发正式输出/清理。

## 6. 风险提醒

- 新增预检字段 `preset_risk_warning: str | None`（同时加入 `warnings` 列表）：
  - `preset != lossless` 且 `cleanup` 为 `after`/`oncommit`：提示“非无损预设会重新编码，画质可能不可逆下降；清理将永久删除原档，无法恢复。”
  - `preset != lossless` 且 `cleanup` 为 `trash`：提示画质风险，且原档移入 `A-trash`，清空回收站后不可恢复。
  - `preset != lossless` 且 `cleanup=keep`：提示画质可能下降，但不删除原档。
  - `preset == lossless`：不产生删除风险提醒；预检说明无损是视觉无损、已优质源会跳过。
- 前端：
  - 新建任务表单在预设/清理策略变化时动态显示风险提示（清理删除时高亮警告样式）。
  - 预检面板展示 `preset_risk_warning`；开始按钮下方文案按清理模式变化。
- CLI `prepare` 输出警告；`--preset` 改为四个新选项，`--cleanup` 增加 `trash`。

## 7. 回收站模式（CleanupMode.TRASH）

### 7.1 语义

- 新增 `CleanupMode.TRASH`，CLI/API 值 `trash`。表示“转换结束后统一将成功项原档移入回收站”，不删除磁盘数据：
  - 对普通图片/视频：F8 目标 `originalPath` 移入回收站。
  - 对同名视频：F8 目标仍是 `.orig.mp4` 备份（规则 1 不变），移入回收站；新 HEVC 输出仍在原路径。
- 回收站目录规则（`core/path_policy.py`）：
  - `get_trash_root(root)`：`A` 的同级 `A-trash`（保留 UNC/Windows 风格）。磁盘根（`/`、`C:/`）返回 `None`，预检阻断。
  - `get_trash_destination(root, relative_path)`：`<trash_root>/<relative_path>`，拒绝空路径、绝对路径、`..` 段，结果必须位于 trash root 内。
  - 目标路径以 **cleanup target 相对分析目录的路径** 为准（例如 `sub/a.jpg` → `A-trash/sub/a.jpg`；`clip.orig.mp4` → `A-trash/clip.orig.mp4`）。
  - `is_excluded_directory_name` 增加 `*-trash`（不区分大小写），避免之后扫描父目录时把回收站再次当媒体处理。
- 不覆盖：回收站目标已存在 → 预检不阻止但 F8 失败 `CLEANUP_FAILED`，原档保留、回收站原文件不动。
- 不释放空间：`released_bytes = 0`；`items` 新增 `trash_path` 记录实际落点；`counts` 新增 `trashed_bytes`（状态 CLEANED 且 trash_path 非空的原档字节总和）。清空回收站后空间才释放，工具不提供自动清空。
- 开始按钮：`开始转换并移入回收站`；`cleanup=keep`/`after`/`oncommit` 文案保持规则 5。

### 7.2 F8 流程与安全

在现有 F8 全部复核（cleanupTargetPath 重算、不等于 final、普通文件且非 link/reparse、源大小/mtime、输出与目标摘要、metadata proof、journal）通过后：

1. 计算 `trash_root`、`trash_destination` 并校验在回收站根内、不等于 final/source。
2. 新增 `Filesystem.ensure_directory(path)`：递归创建目录，任何已存在组件是文件/符号链接/reparse 则拒绝；并发创建安全。
3. 创建回收站目标父目录；确认目标不存在。
4. 写 F8 journal（payload 含 `trash_destination`、`trash_root`、`cleanup_target_path`、`final_output_path`）。
5. `fs.rename_no_replace(target, trash_destination)`（同卷原子不覆盖；`EXDEV` 直接失败，不做复制回退）。
6. 复核 target 不存在、destination 存在且大小一致 → `CLEANED`，`released_bytes=0`，`trash_path=destination`，清 journal。
7. 任一步失败 → `CLEANUP_FAILED`，原档保留；若未真正移动则清 journal（沿用现有逻辑）。

`retry_cleanup` 支持 trash 模式的 `CLEANUP_FAILED` 重试（仍重新执行全部 F8 校验）。

### 7.3 恢复

- `recovery._recover_cleanup` 若 journal payload 有 `trash_destination`：
  - 源目标不存在、回收站目标存在（大小与 journal 期望源大小一致）、最终输出存在 → 补记 `CLEANED`、`released_bytes=0`、`trash_path=dest`。
  - 源目标仍存在 → 回到 `COMMITTED`，永不自动移动/删除。
  - 目标与回收站目标都不存在 → `FAILED / CLEANUP_VERIFICATION_FAILED`。
- 无 journal 的 CLEANING 中断对账：trash 任务仅在回收站目标存在时补记 CLEANED（released=0）；不自动执行新的移动。
- 不修改既有删除模式 journal 的恢复语义。

## 8. 数据库 / 报告 / 接口

- `items` 新增 `trash_path TEXT`（`store.py` 增量迁移 `ALTER TABLE`）；`ITEM_COLUMNS`、`add_items`、`counts`、报告 manifest JSON/CSV 同步。
- `store.counts` 返回 `trashed_bytes`；`JobCounts` 如需同步则加默认字段。
- 预检 JSON 增加：`preset`、`preset_risk_warning`、`trash_root`（trash 模式）、`cleanup_name/description/start_button_text` 对新模式的值。
- Web API：`/api/prepare` 接受新预设与 `cleanup=trash`；运行时 job_dict 增加 trash 标签；前端 jobs 列表/结果页显示回收站信息与“已移入回收站”状态标签。
- 报告：item 增加 `trash_path`；job 已有 preset/cleanup。

## 9. 代码改动清单（预计）

- `mediaslim/core/models.py`：`QUALITY_POLICY_VERSION`、`CleanupMode.TRASH`、`ErrorCodes.SOURCE_ALREADY_GOOD` / `LOSSLESS_UNSUPPORTED`、`AudioStreamInfo.profile/bit_rate`。
- `mediaslim/core/quality.py`：v2 版本、预设表、无损阈值、快照、辅助判定函数。
- `mediaslim/core/path_policy.py`：回收站根/目标、`*-trash` 排除、trash 文案/按钮文案。
- `mediaslim/core/state_machine.py`：新错误/状态文案如需要；`may_schedule_cleanup` 保持 trash 可清理。
- `mediaslim/ports.py` + `platforms/posix.py`（Windows/macOS 继承）：`ensure_directory`。
- `mediaslim/mediaprobe.py`：图片 mode/JPEG 质量估算；音频 profile/bit_rate 解析。
- `mediaslim/core/metadata_compare.py`：音频 profile/bit_rate 严格比对。
- `mediaslim/store.py`：`trash_path` 迁移、counts、update 列。
- `mediaslim/engine.py`：新预设、无损跳过/无损 WebP/像素校验、视频保留规则、风险提醒、trash F8、清理阶段、报告。
- `mediaslim/recovery.py`：trash journal 对账。
- `mediaslim/sample.py`：新预设与无损/跳过对齐。
- `mediaslim/cli.py`、`mediaslim/web/server.py`、`mediaslim/web/templates/index.html`、`mediaslim/web/static/app.js`、`mediaslim/web/static/app.css`：选项、风险提示、状态显示。
- `docs/QUALITY_POLICY_V1.md`（更新为 v2 说明/或新增 V2 文档）、`README.md`、`docs/ARCHITECTURE.md`、`docs/DEVELOPMENT.md`、`AGENTS.md`（引用版本与回收站模式）、`CLAUDE.md`。

## 10. 测试计划

- 核心：v2 版本/快照/预设表；旧预设名被拒；无损 JPEG 跳过判定；视频已足够好判定；trash root/destination 与根目录拒绝；`*-trash` 排除；trash 文案与按钮文案；`ensure_directory` 正常/拒绝文件/拒绝 symlink。
- 引擎集成（需要工具时正常运行，缺工具按现有规则 skip，不削弱断言）：
  - 无损预设：低质量 JPEG 以 q95/method6 转码并完成；高质量 JPEG 预检即 SKIPPED；PNG→无损 WebP 且像素一致；不支持模式跳过；16 位图跳过；同名视频视频预设跳过已 HEVC 源/高 bppf 源；10-bit SDR/HDR 输出保持 10-bit 且元数据通过；音频 profile/bitrate 校验。
  - 一般/低质预设：baseline 分别为 82/24、75/27；风险提醒出现在预检 warnings。
  - trash：图片/子目录/同名视频移动后原位置无源、`A-trash` 有原档、`released_bytes=0`、`trash_path`、`trashed_bytes`；冲突保留源；恢复 journal 三种分支；retry_cleanup；扫描父目录跳过 `A-trash`。
- Web：prepare 接受新预设/trash；job_dict cleanup 标签；前端静态文案检查（不引入 Playwright 依赖）。
- 全量 `python3 -m pytest tests -q` 与 `git diff --check`。

## 11. 待标定 / 诚实边界

- `LOSSLESS_SKIP_JPEG_QUALITY = 90`、`LOSSLESS_SKIP_VIDEO_BPPF = 0.15` 为初始经验常量，需真实样本校准后再调整；改动必须同步策略版本/文档/测试。
- 无损预设的视频是视觉无损，不提供数学无损；无损图源的 WebP 仅对 8 位模式做像素级一致性校验，元数据仍按 WebP 容器能力与许可规则处理。
- 回收站不会自动释放空间，不自动清空；跨卷/权限失败只保留源并标记 CLEANUP_FAILED。
- 未实现客观质量指标门（SSIM/VMAF）、HEVC/AV1 编码能力变更、跨卷回收站复制。
