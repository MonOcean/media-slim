# MediaSlim 架构与实现说明

当前主实现是 Python 3.11+。安全不变量见 [AGENTS.md](../AGENTS.md)；开发者入口见 [DEVELOPMENT.md](DEVELOPMENT.md)。

## 模块

| 模块 | 职责 |
|---|---|
| `mediaslim/core/` | 纯领域规则：`quality-policy-v11`（含视频自适应目标阈值与候选范围）、路径/清理目标、状态机、元数据比对、空间估算。无 UI / 外部进程依赖。 |
| `mediaslim/video_quality.py` | 视频源质量自适应：抽段、试编码参数构造、VMAF/SSIM 解析、输出体积估算与 `select_video_target` 搜索（预检/试样调用）。 |
| `mediaslim/ports.py` + `platforms/` | `Filesystem` 端口；Windows / macOS 适配器（共享 POSIX 基类）处理属性、reparse/junction、大小写与 Unicode 差异；其他平台明确拒绝。 |
| `mediaslim/store.py` | SQLite `jobs-python.db`：jobs、items、attempts、metadata_checks、journal。 |
| `mediaslim/engine.py` | 扫描预检、图片/视频转换、提交、清理、暂停/取消/继续、并发调度。 |
| `mediaslim/recovery.py` | 启动时对账 F5 / F8 journal 与中断状态。 |
| `mediaslim/features.py` | `file-fp.db` 特征库、增量提取、父库复用、只读重复分析。 |
| `mediaslim/sample.py` | 图片 top5 / 视频自适应 2–10 秒试样选择、缓存编码与 manifest（只写应用数据目录）。 |
| `mediaslim/scanner.py` / `probe.py` | 魔数识别、排除规则、源目录写删探针。 |
| `mediaslim/web/` | 本地 Flask UI 与 API；`gui.py` / `launcher_gui.py` 为 pywebview 原生窗口入口（不打开浏览器）。 |

## 运行流程

1. `create_and_prepare` 扫描目录，执行写删探针与工具能力自检（cwebp 元数据往返、ffmpeg HDR10 10-bit HEVC 编解码），分析质量与元数据基线，并写入 `READY` 或 `DRAFT` 状态。预检创建任务时即标记 `PREFLIGHTING`，扫描、逐文件分析与视频试编码轮询取消检查（Web 异步预检任务取消事件与任务 `cancel_requested`）；取消后抛出 `PreflightCancelled`，任务与未开始项标记 `CANCELLED`，清理临时预览目录，不产生输出、journal、清理或删除源。图片候选在预扫时用 ExifTool 计算 WebP 不兼容字段并写入 `items.extra_json`，预检 JSON 返回 `metadata_unsupported_count/items` 与 `allow_metadata_loss`。视频 `lossless`/`general` 且 adaptive 开启时，预检对源视频抽短片段做真实试编码 + VMAF/SSIM 选择目标 CRF / 硬件原生参数（以视频流时长抽段、跳过 0 帧段；自动指标模式同时校验 VMAF 与 SSIM，输入顺序失真在前、参考在后；VMAF 运行期计算失败且尚无已验证候选时自动切换 SSIM；后续候选出错保留已通过候选；预估低收益直接 `SKIPPED LOW_GAIN`，失败/超时回退基线），结果写入 `effective_params_json` 与预检 `video_quality_selections`（明细最多 20 条，`video_quality_selection_count` 保留完整计数并带 `video_quality_selections_truncated` 标记）；full-range（`pc`/`yuvj`）源编码、预览与参考片段使用 `scale=in_range=full:out_range=full` 保持电平与 `color_range` 一致；`low_quality`/`custom`/adaptive off 保持基线。
2. `run_job` 先取得跨进程 job 锁，再以有界线程池并发处理 `QUEUED` item。每个文件独立执行完整转换与复核流程；同一 job 内使用线程安全的 `ExifToolPool` 常驻会话，并对源/输出摘要、元数据/probe 做文件内并行。
3. 提交前写入 F5 journal，清理前写入 F8 journal。终态由 `determine_terminal` 根据 item 状态计算。

## 元数据预扫许可

- 预检阶段汇总图片会丢失的 WebP 容器不支持字段（`IPTC:*`、`Photoshop:*`、`File:Comment`），返回总数、字段计数与最多 20 个示例文件；`jobs.allow_metadata_loss` 默认为 1（默认允许覆盖）。
- 取消许可（`set_metadata_policy` / `POST /api/jobs/<id>/metadata-policy` / `metadata-policy` CLI --deny）后，相关文件跳过；许可时 `_convert_image` 只忽略预扫列出的字段，出现预扫未列出的字段、源快照变化或其他必需字段缺失/改写仍失败/跳过，不提交不清理。
- 被忽略字段记录在 `metadata_checks.ignored_fields_json` 与 `reports/<job>/manifest.{json,csv}`；F8 前仍要求 `metadata_checks.passed=1`。

## 试样模式

- `create_sample` 只读扫描源目录：图片按大小取 top5；视频取最大 1 个可处理视频，按分辨率自适应抽取 2–10 秒片段（流复制失败时回退 H.264 重编码片段），图片试样使用快速 cwebp 预览参数；视频试样与正式任务一致解析同一 x265 preset（`auto` → `lossless` 为 medium、其他为 fast，或用户显式选择），不再强制 `ultrafast`。视频 `lossless`/`general` 自适应在试样片段上复用 `select_video_target`（较小预算；软件沿用正式任务 x265 preset / 硬件同后端原生参数；自动模式 VMAF+SSIM 双指标；full-range 源保持 full range），manifest 记录选择原因、主/第二指标、阈值与回退/低收益提示。视频对比帧按解码帧序号从原片与压缩片段配对抽取（而非按时间戳），避免流复制片段与重编码片段 `start_time` 差异导致抽到相邻不同帧。
- 所有样例文件写在应用数据目录 `samples/<sampleId>/`，随新试样/启动清理；不创建 job/item/journal/metadata_checks，不触碰源目录、正式输出或清理流程。
- 前端试样面板提供图片滑块对比、并排视频同步播放与静态帧对仗；调参可应用到新建任务表单，之后仍走正式预检与 F0–F8。

## 安全写作与清理

- 只有 F8 的 `_cleanup_file` 能删除源文件或按 `trash` 策略移入回收站；清理目标由路径规则重新计算，绝不等于最终输出。
- F8 删除前重新验证：通过的 `metadata_checks` 记录、源/输出摘要、最终输出与清理目标的实时 SHA-256、源大小与 mtime、目标路径角色、symlink / reparse 属性。
- 名称冲突绝不覆盖：目标或 `.orig` 已存在时跳过或失败；临时文件只使用 `.mediaslim.<uuid>.tmp`。
- 只能由 F4/F5/F6 成功的 item 进入清理队列。失败、跳过、取消、低收益都保留原件。

## Journal 与恢复

- F5 提交：`commit` intent 记录 original / final / backup / temp 路径、期望大小与摘要；同名视频先 `original → .orig`，再 `temp → original`。
- F8 清理：`cleanup` intent 在 `fs.delete_file` / `fs.rename_no_replace` 前持久化；`trash` 策略把目标移入同级 `<分析目录>-trash`（保留相对路径、不覆盖），`released_bytes=0` 并记录 `trash_path`；恢复只对账，不自动发起新的删除/移动。
- 向前恢复 `commit` 必须有已通过且摘要匹配的 metadata proof；没有 proof 的同名视频会删除新输出并恢复 `.orig`。
- `CLEANING` 状态但目标仍存在 → 回到 `COMMITTED`；目标已不存在且输出仍在 → 补记 `CLEANED`，`released_bytes` 只记一次。
- `ENCODING` / `VERIFYING` 无 journal → 清理应用临时文件并重新排队；`COMMITTING` 无 journal → `FAILED COMMIT_UNKNOWN`，保留现场。

## 并发与状态

- 每个 job 有独立的 OS 文件锁（`fcntl.flock` / `msvcrt.locking`），同一 job 只能有一个调度器。
- `--concurrency N` 控制单任务内转换/清理线程数（1–16；默认图片 8、视频 1）；`run-jobs --parallel N` 同时运行多个独立任务。
- `JobStore` 使用每线程连接、WAL、`busy_timeout`；线程不会共享同一个 SQLite 连接。
- 暂停在文件边界生效，并等待在途任务结束后再判定终态；取消会请求正在编码/校验的视频子进程中止（丢弃临时文件、标记 CANCELLED、不提交不清理、保留源文件），等待在途任务到达提交/清理安全边界后再判定终态。取消永不触发新的清理。预检阶段取消同样中止扫描/试编码子进程并清理临时目录，但预检从不产生输出、journal 或触发清理；Web 异步预检通过 `POST /api/prepare/cancel/<taskId>` 与界面“取消预检”按钮取消，任务级 `/api/jobs/<id>/cancel` 在 `PREFLIGHTING` 时设置 `cancel_requested`。

## 特征库

- 位置：源目录 `file-fp.db`；SQLite rollback journal (`DELETE`)。分析以只读模式打开；缺失的数据库不会被隐式创建。
- 图片 pHash：32×32 灰度、8×8 低频 DCT 中位数 64-bit；视频：5 个代表帧 pHash、时长与尺寸。
- 子目录提取可复用祖先 `file-fp.db` 中 `active + ok + needs_reconciliation=0` 且 MD5 / size / 媒体类型匹配的行。
- 精确重复按 MD5+size；相似候选过滤同 lineage、待对账、低信息量、宽高比，以及阈值/代表帧条件。
- 转换后 lineage 回填尚未实现（已知限制）；分析结果始终只是候选，不提供删除入口。

## 测试

`tests/` 是唯一的 Python 测试集。覆盖：核心策略/路径/状态/元数据、平台适配器、任务存储与恢复、转换/清理、并发与 job 锁、特征与重复分析、元数据预扫许可、试样模式、Web API、pywebview 客户端入口与工具自检。测试只使用系统临时目录与 ffmpeg 合成样本。

CI：`.github/workflows/python.yml` 在 Windows 上使用 pinned no-WIC 工具包跑完整测试；macOS 由 `.github/workflows/macos.yml` 手动触发。
