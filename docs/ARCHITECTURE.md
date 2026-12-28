# MediaSlim 架构与实现说明

本文说明 MediaSlim 的关键安全规则与实现约束。安全不变量以 [AGENTS.md](../AGENTS.md) 与现有 Python 测试为准；如果实现与本文冲突，应先修代码与测试，而不是放宽门槛。旧的 .NET 文件映射是迁移对照，Python 主实现的地图见 [DEVELOPMENT.md](DEVELOPMENT.md)。

## 进程与模块

| 模块 | 职责 |
|---|---|
| `MediaSlim.Core` | 纯领域规则：`quality-policy-v1`、路径 / 命名 / 清理目标、文件状态与终态规则、元数据对比、空间估算。无 UI / 无外部进程依赖。 |
| `MediaSlim.Data` | `JobStore`（任务库）与 `FingerprintStore`（`file-fp.db`）的 SQLite 访问。 |
| `MediaSlim.Worker` | 控制台 / CLI 后台 worker：扫描、ExifTool/ffprobe 调用、F0–F8、恢复、特征、重复分析、报告。 |
| `MediaSlim.App` | WPF + MVVM 桌面壳。只读任务库显示状态；所有转换和写入通过**独立 worker 进程**的命令行调用（无 shell，`ArgumentList`）。 |

worker 由 GUI 以 `CreateNoWindow` 启动，不弹控制台窗口；也可以直接运行 CLI 做脚本化 / 测试。GUI 是状态显示器，不承载重计算。

```
App (WPF) ──(只读 JobStore + WorkerClient)──> MediaSlim.Worker (CLI)
                                                     ├─ FFmpeg / ffprobe
                                                     ├─ cwebp
                                                     ├─ ExifTool (+ Perl on Unix)
                                                     ├─ jobs.db（本地，WAL）
                                                     ├─ reports/<jobId>/manifest.{json,csv}
                                                     └─ <root>/file-fp.db（SMB 友好 rollback journal）
```

## 本地数据布局

默认在 `%LOCALAPPDATA%\MediaSlim`（可用 `MEDIASLIM_DATA_DIR` 或 `--data-dir` 覆盖）：

```
jobs.db             任务库
reports/<jobId>/    manifest.json、manifest.csv
logs/worker-*.log   本地日志
locks/              file-fp.db 单写者锁（按数据库绝对路径的 SHA-256）+ 每个任务的调度器锁
settings.json       保留（供后续默认设置使用）
```

媒体目录只允许出现：最终输出、`.mediaslim.<uuid>.tmp` 临时输出、`.orig` 备份、`file-fp.db` 及 SQLite sidecar。任务库、日志、报告不写媒体目录。

默认数据目录是 `%LOCALAPPDATA%\MediaSlim`。若它无法创建/写入，`AppPaths.Resolve` 会依次尝试 `%APPDATA%\MediaSlim`、`<App 目录>\MediaSlimData`、`%TEMP%\MediaSlim`，并记录 `IsFallback` / `FallbackFrom` / `FallbackReason`；GUI 显示带实际路径的提示，工具面板也显示数据目录。显式 `MEDIASLIM_DATA_DIR` / `--data-dir` 不会静默替换，失败时报 `DataDirectoryException`。全部候选失败时 `App.OnStartup` 显示错误对话框并退出，而不是未处理异常闪退。

## 任务库（JobStore）

表（`MediaSlim.Data/JobStore.cs`）：

- `jobs`：根目录、模式、清理策略、参数预设快照、质量策略版本 + 阈值快照、状态、时间、暂停 / 取消标志、预检 JSON、报告目录。
- `file_items`：路径角色（original / finalOutput / backup / cleanupTarget）、快照大小与 mtime、`source_digest`、元数据基线、`source_quality_json`、`effective_params_json`、状态、输出摘要、`lineage_id`、失败原因、实际释放字节、扩展信息。
- `metadata_checks`：必需字段、缺失字段、被改写字段、`passed`、源 / 输出摘要。
- `attempts`：每次编码的参数、退出码、实际 quality/CRF、stderr 尾部。
- `commit_journal`：F5 与 F8 的持久化意图（路径、期望源 / 输出快照摘要、状态）。
- `settings`、`meta`。

`PRAGMA journal_mode=WAL; synchronous=FULL; foreign_keys=ON; busy_timeout=5000`。F6 用**一个事务**写 `COMMITTED`、lineage、元数据校验记录并移除 F5 journal（`CommitSuccess`）。

文件状态见规划 5.2；终态由 `JobStateRules.DetermineTerminal` 计算。只有所有转换 / 清理队列清空、没有 `Committing` / `Cleaning` / `CleanupPending` 等未决项才判定终态；取消标志优先。

## F0–F8 实现要点（JobRunner）

- **F0**：先复验 `originalPath` 存在、大小与 mtime 等于扫描快照，再查目标 / `.orig` 冲突。冲突 `SKIPPED`（`TARGET_EXISTS` / `ORIG_EXISTS`），运行中源变化 `FAILED`（`SOURCE_CHANGED`）。
- **F1**：完整 MD5 → `source_digest`；图片读 ExifTool JSON（`-j -G1 -a -n`），视频保存 ffprobe 结构（`VideoProbe`）。
- **F1b**：可选特征提取，只读源。失败写入 `extra.featureError`，绝不阻塞 F2+。打开 `file-fp.db` 前检查 `meta.app_id`，不是 MediaSlim 的库就拒绝覆盖；按库锁串行。
- **F2 / F3**：在同目录创建 `.mediaslim.<uuid>.tmp`。图片：`cwebp -q <有效quality> -m 4 -metadata all`。视频：`ffmpeg -noautorotate -map 0 -map_metadata 0 -map_chapters 0 -c:v libx265 -preset <medium|slow> -crf <有效CRF> -pix_fmt yuv420p|yuv420p10le -tag:v hvc1 -movflags +faststart -c:a copy -c:s copy -f mp4`。`-noautorotate` 保留原始尺寸 + Display Matrix（不是把旋转烘进像素后丢失旋转元数据）。视频输出使用显式 `-f mp4` 因为临时文件后缀是 `.tmp`。
- **F4**：整文件解码校验（`ffmpeg -xerror -f null -`）；元数据对比；图片尺寸 / 透明通道 / HDR 检查或视频 HEVC / hvc1 / MP4 / faststart / HDR 位深检查；从 Attempt 实际参数提取 `-q` / `-crf` 并核对等于有效参数；最后用实际输出大小 / 源大小判断低收益（图片 ≥15%，视频 ≥20%）。元数据 / 技术失败优先于低收益；任何失败都删除临时文件并保留原件。
- **F5**：F5 之前将 `F5_INTENT`（含路径角色、期望源快照、期望输出摘要 / 大小）写入 journal；提交前再次验证源（大小 + mtime + MD5）。非同名：`File.Move(temp, final, overwrite:false)`；同名视频：`File.Move(original, backup, false)` 后 `File.Move(temp, original, false)`。异常时 `RollbackF5` 只能删除**与本任务期望输出摘要完全匹配**的新输出、仅恢复匹配的 `.orig`；无法确认则 `COMMIT_UNKNOWN`、不清理。
- **F6**：成功后才设置 `lineage_id` 并 `CommitSuccess`（事务）；随后把 lineage 幂等地回写到特征库（源行 `lineage_id`、同名视频源行从 `originalPath` 重绑到 `backupPath`）。特征库同步是派生数据，失败只记日志。
- **F7**：仅 `Committed` 且清理策略不是 `KEEP_SOURCE` 才有资格进入 `CleanupPending`；`AFTER_CONVERSION` 的 F8 在转换队列清空后才开放。
- **F8**：必须重新确认：`lineage_id` 非空、`metadata_checks.passed`、最终输出大小 / MD5 等于记录、`cleanupTargetPath` 等于按命名规则重新计算的期望值且**不等于最终输出**、清理目标大小 / MD5 等于源快照。然后写 `CLEANING_INTENT` → 持久化 `Cleaning` → `File.Delete(cleanupTargetPath)` → 持久化 `Cleaned` + `released_bytes` → 删除 journal → 特征库源行置 `cleaned`。失败 `CLEANUP_FAILED` 且不删 / 不计数。

清理路径凭据来自 journal 与路径角色，不是“当前同路径文件”。同名视频只清理 `.orig` 备份，绝不删新输出。

## 暂停、取消与队列

- 暂停 / 取消标志在 `jobs` 中；worker 在文件之间的安全边界轮询。已开始的文件会走到安全边界，不提交半成品。暂停时不再取新转换文件、不启动新 F8。`resume` 清除暂停标志后继续使用原清理策略。
- 取消：未开始的 `QUEUED` 行置 `Cancelled`（`CANCELLED`）；F6 已成功的文件保持实际状态；`CleanupPending` 不再执行 / 不自动删，报告中保留为待清理且源文件仍在。取消任务的终态恒为 `CANCELLED`，不提供清理重试。
- `retry-cleanup` 只允许未取消的 `PARTIAL` 且非 `KEEP_SOURCE` 任务；只把 `CLEANUP_FAILED` 改回 `CLEANUP_PENDING`，不重编码，重新走 F8 全部复核。

## 并发与多任务并行（0.2.0）

- **单任务文件并发**：`jobs.concurrency`（`--concurrency N`，1–16，CLI/UI 默认 2）控制一个任务内同时运行的转换 / 清理文件数。创建任务时冻结，随 `preset_json` / job 行持久化；预检 JSON/摘要显示该值。
- **Job 级互斥**：`RunAsync` 在 `locks/` 取得 `job:<jobId>` 的跨进程独占文件锁；同一 job 第二个 worker 立刻报“已有另一个 worker 正在运行”。不同 job 的锁互相独立。
- **JobStore 线程安全**：一个 `JobStore` 在每个线程使用独立 `SqliteConnection`（`ThreadLocal`）；所有连接统一 `busy_timeout=5000`、`foreign_keys=ON`、`synchronous=FULL`，数据库为 WAL。文件级并发 worker 不会在同一连接上交错命令；SQLite 自身串行化短写事务。
- **调度**：单调度循环维护 active 集合，最多并行 `concurrency` 个转换、`concurrency` 个清理；每次唤醒（75ms 或任务完成）重新检查 pause/cancel 标志。每个文件仍独占自己的 F0–F8 状态；同一文件不会被调度两次。
- **清理时点**：`AFTER_CONVERSION` 仅当没有 queued / in-flight 转换且没有未决 Encoding/Verifying/Committing 时开放 F8；`ON_COMMIT` 在 F6 成功置 `CLEANUP_PENDING` 后即可与后续转换并行。当前没有 queued/in-flight 转换且仍有清理时主状态进入 `CLEANING`。
- **暂停 / 取消 / 退出**：调度器停止启动新转换和新 F8，然后等待已启动任务到安全边界并退出返回值（paused / cancelled）。取消后不再调度；未开始的 QUEUED 变 `CANCELLED`，在途项写实际结果；`CleanupPending` 不再执行（源文件保留）。正常结束和异常退出都会在 `finally` 中等待所有在途任务到安全边界。
- **多任务并行**：`run-jobs <jobId>... --parallel N` 为每个 job 建独立 `JobStore`/`JobRunner`（各自 job 锁），用信号量限制同时运行的任务数；会先清除所列任务的 PauseRequested（显式 resume 语义）。Ctrl-C 对所有 job 写取消标志；输出 JSON 数组（`jobId / outcome / error`）。GUI 历史页的“并行运行待开始 / 已暂停任务”调用同一命令。
- **测试**：`ConcurrencyIntegrationTests` 覆盖 8 文件 `concurrency=4` × AfterConversion/OnCommit、并发下暂停/恢复、两个 job 用独立 store 并行、同一 job 锁拒绝；`RegressionGuardTests` 防回归 ProgressBar OneWay 绑定、发布脚本不再合并 Worker 运行时、toolchain 固定哈希。
- 安全条件不因并发而放宽：F4 元数据/参数/收益、F5 摘要/冲突 snapshot、F6 单事务、F8 重新验证与 journal 均逐文件执行；F5 才发现目标冲突仍按规划记 `FAILED` 并保留原件（不覆盖）。

## 崩溃恢复

`RecoveryService.RecoverJob` 在 `resume` / `run` 之前调用；`recover` CLI 只对账不继续。

1. **`F5_INTENT` 或 `F5_RENAMED`**：
   - 若最终输出匹配 journal 摘要、源快照仍匹配（同名视频看 `.orig`；其他看 `originalPath`）、且 F4 元数据校验已通过 → 幂等补写 F6（生成 lineage），按策略置 `Committed` / `CleanupPending`。
   - 否则回滚到 F5 前：只删除匹配预期输出的新文件、仅恢复匹配的 `.orig`、删除 temp，置 `FAILED` 且 `errorCode=INTERRUPTED_ROLLED_BACK`，原件保留。
   - 任何文件不匹配 / 无法确认 → `COMMIT_UNKNOWN`，不删、不清理，提示人工确认；journal 保留供检查。
2. **`CLEANING_INTENT`**：
   - 目标不存在 + 最终输出 / 元数据仍匹配 → 说明删除已发生但状态未落盘：补记 `CLEANED`，`released_bytes` 只写一次、不重复计空间。
   - 目标仍存在 → 回到 `CLEANUP_PENDING`（不自动删）；下次显式 `resume` 才重新走 F8 全部复核。
   - 无法核对 → `CLEANUP_FAILED` / `CLEANUP_VERIFICATION_FAILED`，保留现场、不计释放、需人工确认。
3. **`Encoding` / `Verifying`**：删除记录在 `extra.tempPath` 的孤儿临时文件，重置为 `QUEUED`（未发生 F5 改名，可安全重试）。
4. **`Committing` 无 journal / `Cleaning` 无 journal**：`FAILED`（`COMMIT_UNKNOWN`）或 `CLEANUP_FAILED`（`CLEANUP_VERIFICATION_FAILED`），不清理、不计数。

恢复不会开始新的 F8 删除；`CLEANUP_PENDING` 在启动时保持等待用户继续。

## 特征库 `file-fp.db`

表：`meta`、`catalog_file`、`image_fingerprint`、`video_fingerprint`、`video_keyframe`、`feature_run`。字段见 `MediaSlim.Data/FingerprintStore.cs`；比规划的 v0.6 schema 多了少量实现字段：

- `catalog_file.needs_reconciliation`：F1b 写入后等到 F6 / 独立提取对账；待对账行不参与重复配对。
- `image_fingerprint.low_information`、`video_keyframe.low_information`：纯色 / 极低信息量标记；相似分析排除这些候选。
- `video_keyframe.thumb` 预留（当前为 NULL，不存全尺寸帧；计划允许可选 96×54 小图）。

SQLite 设置：`PRAGMA journal_mode=DELETE; synchronous=FULL; busy_timeout=5000`。写入通过 `locks/<sha256(dbPath)>.lock` 的跨进程独占文件锁；同一 `file-fp.db` 单写者。`fingerprint`/`video_keyframe` 的写入按文件短事务；独立提取 run 有 `feature_run` 记录。

算法：`mediaslim-phash-dct-v1`（32×32 灰度，正交 DCT 取低频 8×8，按中位数生成 64-bit）；`mediaslim-keyframe-v1`（ffmpeg scene > 0.3 取最多 5 帧 + `lavfi.scene_score`；不足 3 帧回退均匀采样 10/30/50/70/90%；排除纯色 / 低方差帧）。缩略图仅预留。

## 测试

`tests/MediaSlim.Tests` 使用 xUnit，当前 **102 个测试**全部通过。测试只在系统临时目录中创建合成样本，不读取个人媒体。

- 纯逻辑：质量策略边界 / 自适应 / 低收益、路径命名 / 清理目标 / UNC 边界、状态机终态、ExifTool JSON 对比、视频元数据对比、空间估算。
- 存储：JobStore 事务 / journal / counts / lineage lookup；FingerprintStore rollback journal、read-only、快照 supersede / missing / cleaned、覆盖率、pHash 稳定性。
- 恢复：Forward F6、回滚、同名视频 rollback、CLEANING 目标在 / 不在、Encoding 临时文件清理、COMMITTING 无 journal。
- 集成（需要真实外部工具，合成样本）：
  - 图片 KeepSource：元数据通过、有效 quality 93、F1b → F6 lineage、报告 JSON/CSV。
  - 图片 AfterConversion / OnCommit：源删除仅发生在 F8，`released_bytes` 只计一次，特征库置 `cleaned`。
  - 低收益：保持 effective 参数 100，`SKIPPED LOW_GAIN`、源保留、临时输出清理。
  - IPTC 不兼容 → 编码前 `SKIPPED METADATA_UNSUPPORTED`；目标已存在 → 预检 `SKIPPED TARGET_EXISTS`，不覆盖。
  - 预检后源改变 → 该文件 `FAILED SOURCE_CHANGED`、另一个成功文件清理 → 终态 `PARTIAL` + “失败原件保留”。
  - 暂停 → 安全边界 → resume；取消 → 全部 queued `Cancelled` 且源保留。
  - 1080p 同名视频 + 旋转：`.orig`、HEVC hvc1、faststart、显示矩阵、标题 / creation_time / location、音轨、清理、报告。
  - HDR10 HEVC 合成源：HDR 例外候选、10-bit yuv420p10le、颜色 / mastering display / content light level 保留（若 CI 的 ffmpeg 无 10-bit x265 会自动跳过）。
  - 特征：增量新增 / 变更 / missing、重复分析只读、父库→子库 SQL 复用、完全重复 + 图像 / 视频相似候选 + 同 lineage 排除。
  - 扫描：魔数优先 + 扩展名不符标记 suspicious、临时 / 指纹库排除、sidecar 链接 / 待人工确认。
  - 并发：8 个文件 / `concurrency=4` 的 AfterConversion 与 OnCommit、并发暂停/恢复、两 job 独立 store 并行、同 job 锁拒绝。
  - 回归守卫：ProgressBar OneWay 绑定、打包脚本不含 Worker publish 合并、`toolchain.lock.json` 固定 no-WIC cwebp / 已验证 ffmpeg 哈希。
  - 预检权限：Unix 上把源根目录改为不可写后，预检失败信息包含阶段 / 完整路径 / HRESULT / 权限提示，任务回到 DRAFT 而不是停在 PREFLIGHTING。
  - 数据目录：文件占住默认数据路径时自动回退可写目录并生成提示；Unix 不可写候选回退；全部候选失败时列出路径并提示 `MEDIASLIM_DATA_DIR`；显式覆盖路径失败不会静默替换。

在本地运行：

```bash
./scripts/test.sh
```

CI：`.github/workflows/ci.yml` 在 Ubuntu 安装 `ffmpeg webp libimage-exiftool-perl` 后运行测试；在 `windows-latest` 构建完整解决方案（WPF）、发布干净的自包含 App，并运行 `scripts/smoke-windows.ps1`（校验 `WindowsBase.dll` 为 10.x、启动真实发布目录并等待主窗口出现）。托盘 / 通知 / SMB 等更细的 Windows 真机体验仍需人工补充验收。

## 打包

`scripts/package-windows.ps1` 会：

1. **只** `dotnet publish` App（`MediaSlim.App.csproj`，`win-x64`，self-contained）到 `publish/app`。App 的 `ProjectReference` 已带入匹配的 `MediaSlim.Worker.exe/dll/deps/runtimeconfig`，**绝不再发布独立 Worker 自包含树并覆盖到 App** —— 那会把 WPF 的 `WindowsBase.dll`（10.x）换成 .NET 运行时提供的 4.x 版本并导致启动失败；
2. 断言 `publish/app/MediaSlim.Worker.exe` 存在，并验证 `WindowsBase.dll` AssemblyVersion 主版本为 10；
3. 若仓库根目录 `tools/` 有 ffmpeg/ffprobe/cwebp/ExifTool（及依赖），复制到 `publish/app/tools`，然后运行打包内 Worker 的 `tools --self-test`（必须通过；拒绝 WIC cwebp 及损坏的 ffmpeg 解码器）；
4. 运行 `scripts/smoke-windows.ps1` 启动最终发布目录等待主窗口（可用 `-SkipSmoke` 跳过；发布 CI 会执行）；
5. 若 PATH 有 `iscc.exe`，编译 `installer/MediaSlim.iss` 生成 `MediaSlim-Setup-0.2.2.exe`（当前用户安装、`PrivilegesRequired=lowest`、无管理员）；`-SkipInstaller` 可跳过。

**v0.2.2 Release 由该工作流在 `windows-latest` 上构建**（工具自检、GUI 冒烟、Inno Setup、portable ZIP 上传），并上传 `MediaSlim-Setup-0.2.2.exe` 与 `MediaSlim-0.2.2-win-x64-portable.zip`。v0.2.0 时 Windows 端 QA 已人工用“只发布 App + 附带工具”的干净布局启动成功，其发现已纳入脚本和 CI 冒烟。工具版本与 SHA-256 固定在 [toolchain.lock.json](../toolchain.lock.json)（ffmpeg 9.1 essentials_build、libwebp 1.6.0 **no-WIC**）；对外分发前必须完成 `THIRD_PARTY.md` 的许可证审查。

**发布**：`.github/workflows/release.yml` 在推送 `v*` 标签时于 `windows-latest` 上运行。`scripts/prepare-release-tools.ps1` 下载并校验固定工具 → 安装 Inno Setup 6 → 调 `package-windows.ps1`（Build App + tool self-test + GUI smoke + ISCC）→ 生成 portable ZIP → 上传两个 Release 资产。发布工作流不复用本地开发工具目录。安装包与便携包未做 Authenticode 签名；SmartScreen 可能提示，详见 README。

## 与规划的已知差距

- 硬件编码：默认 `libx265`（未带校准的硬件等效恒定质量设置时按规划回退）；没有自动探测硬件后使用未校准参数。
- 未做盘符到 UNC 的规范化；保留了用户输入的绝对路径（仍支持 UNC 输入、长路径 / Unicode 由 .NET + Windows 处理）。
- 未完整做安装包构建验证 / SMB 断线重试 / 文件占用 `SKIPPED` 细分 / 托盘通知真机验收 / 真实样本校准。
- `video_keyframe.thumb` 未写入；可选。
- 没有 H.264 兼容版、自动清理重复项、自动更新、崩溃上报（均为计划后置项）。
