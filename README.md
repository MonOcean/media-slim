# MediaSlim

MediaSlim 是一个 **Windows 桌面原地媒体压缩工具**：选定一个根目录和图片或视频模式后，在源目录内递归扫描，生成同目录的 WebP / HEVC MP4 输出，逐文件校验，**只有转换成功的文件才按所选清理策略删除源文件**；失败、跳过、低收益和元数据校验不通过的文件全部保留。

本仓库按 [PROJECT_PLAN.md](PROJECT_PLAN.md)（v0.7）实现的当前版本是 `0.2.1`。它是本地桌面工具：不需要账号、服务器、激活或网络服务。0.2.0 修复了 Windows 部署验收发现的 GUI / 打包 / 工具链问题，并加入**单任务文件并发**与**多任务并行**；0.2.1 改进了 Windows 预检的权限诊断/重试与自检临时目录回退（见 [CHANGELOG.md](CHANGELOG.md)）。

> **安全底线**：默认策略会删除转换成功文件的源文件。删除源文件之前必须依次通过 F4 输出校验、F5 文件替换、F6 成功状态落库，并由 F8 再次确认。删除后程序无法恢复文件，也不依赖回收站或群晖 `#recycle`。

## 下载与安装（Windows 10/11 x64）

在 [GitHub Release v0.2.1](https://github.com/MonOcean/media-slim/releases/tag/v0.2.1) 下载（标签 `v*` 由 [release.yml](.github/workflows/release.yml) 构建）：

- **`MediaSlim-Setup-0.2.1.exe`** — Inno Setup 安装程序，当前用户安装（`{localappdata}\Programs\MediaSlim`），不需要管理员权限；带开始菜单快捷方式。安装前脚本会校验 `WindowsBase.dll`、运行工具能力自检，并启动一次真实 GUI 冒烟。
- **`MediaSlim-0.2.1-win-x64-portable.zip`** — 便携包，解压后双击 `MediaSlim.exe` 即可；已包含 .NET 10 WPF 运行时、`MediaSlim.Worker.exe` 以及固定版本的 `ffmpeg.exe / ffprobe.exe / cwebp.exe / exiftool.exe`。不需要安装 .NET 或配置 PATH。

发布工作流在 `windows-latest` 上下载并按 [toolchain.lock.json](toolchain.lock.json) 校验工具 SHA-256（ffmpeg **9.1 essentials_build**、libwebp **1.6.0 64-bit no-WIC**、ExifTool **13.71**），只发布 App 自包含目录（由 ProjectReference 带入匹配的 Worker），执行 `tools --self-test`、`smoke-windows.ps1`，最后用 Inno Setup 编译安装程序并上传 Release。

> **代码签名**：当前发布产物 **未做 Authenticode 签名**，Windows 10/11 首次下载运行可能弹出 Microsoft Defender SmartScreen 提示（需“更多信息 → 仍要运行”）。要对陌生用户做到零提示的“点击即用”，需要购买/使用受信任的代码签名证书并在发布工作流中加入 `signtool`；签名不影响功能与安全逻辑，只影响系统信任提示。

### Windows 预检“无法写入”排查

预检会在所选源目录创建一个 `.mediaslim.probe.<uuid>.tmp`，依次 **创建 → 写入 → 删除 → 复核**；失败不会开始转换，任务回到 DRAFT，并给出**阶段、完整路径、异常类型、HRESULT / Win32 错误码**及处理提示。该探针是必要的：F5 临时输出替换、`.orig` 重命名和 F8 清理都需要对源目录有创建/写入/删除权限。

- **创建 / 写入阶段失败**：当前 Windows 用户缺少源目录的创建/写入权限；确认目录不是只读、不是 `C:\Windows` / `Program Files` 等受保护目录。即使能在资源管理器里读文件，也不代表能在该目录创建文件。无需管理员权限，关键是给**当前登录用户**授权。
- **删除 / 验证阶段失败**：能创建但不能删除——通常是 NTFS / SMB 缺少“删除”或“修改(Modify)”权限，或刚创建的临时文件被 Defender、Windows Search、OneDrive / Dropbox / 同步盘 / SMB 服务端杀毒短暂占用。探针会自动重试约 1 秒；仍失败时请给当前用户“修改”权限或稍后重试。群晖等 SMB 要同时检查共享权限与文件 ACL，且建议用 UNC 路径。
- **Windows Defender 受控文件夹访问**：它可能在 Documents / Pictures / Desktop 等目录拦截未签名程序（即使资源管理器能写）。请在 Windows 安全中心 → 病毒和威胁防护 → 勒索软件防护 → 允许应用通过受控文件夹访问 中允许 `MediaSlim.Worker.exe`；企业 DLP / AppLocker / 安全软件也会造成同样现象。第三方同步盘的“仅在线”占位文件可能被当作 reparse point 跳过。
- **错误里出现 `%TEMP%\mediaslim-toolcheck-…` 或“临时目录 … 不是源目录权限问题”**：这是工具能力自检所需的系统临时目录不可写，不是源目录权限。自检会依次尝试 `%TEMP%`、`MEDIASLIM_DATA_DIR`、`%LOCALAPPDATA%\MediaSlim\selftest`；可设置可写的 `MEDIASLIM_DATA_DIR` 或清理 TEMP 后重试。自检的短暂失败不再被进程内永久缓存。
- **预检通过后某个子目录文件报 `ENCODE_FAILED / 无法在源目录创建临时输出`**：根目录探针只覆盖根目录，运行时才发现某个子目录 ACL / 占用问题；该文件失败并保留原件，其他文件继续。请检查该子目录权限。
- **只读源文件**：预检会给出警告计数（F8 无法删除只读文件，会成为 `CLEANUP_FAILED` 并保留原件）；先清除只读属性，或用“仅转换，保留源文件”。
- **不要以管理员身份运行**去读映射的网络盘：提升进程看不到普通会话的映射盘；请直接用 UNC 路径。获取更多信息可看 `logs/worker-*.log`、Windows 安全中心的保护历史、`icacls "<源目录>"`；复现时请保留预检阻断的完整原因（含路径与错误码，可脱敏）。

参考实现：`JobRunner.ProbeRootAsync`（`src/MediaSlim.Worker/Jobs/JobRunner.cs`）与 `ToolSelfTests.TryCreateWorkDir`。

## 功能概览

- 严格图片 / 视频二选一；按文件头魔数识别真实类型，扩展名不符会被标记可疑。
- 三种清理策略：转换结束后统一清理（默认）、成功后立即入队清理、仅转换并保留源文件。
- 图片：同目录 `a.jpg → a.webp`（libwebp / cwebp，`quality` 默认 82，`-metadata all`，不缩放，保留透明）。
- 视频：同目录 `a.mp4 → a.orig.mp4 + 新 a.mp4`（同名视频两步改名）；不同容器 `a.mov → a.mp4`。HEVC / MP4、`hvc1`、`faststart`。
- 硬元数据门槛：图片使用 ExifTool 逐字段对比 EXIF/GPS/XMP/ICC 等；视频使用 ffprobe 对比结构、音轨、字幕、章节、旋转、HDR 和容器标签。缺失或改写即失败，原件保留。
- 源质量自适应（`quality-policy-v1`，默认开启）：图片 `very_low ≥ 93` / `low ≥ 90`，视频 `very_low ≤ 18` / `low ≤ 20`；只提高画质，不降低用户基线，不放大不锐化。低收益门槛不因此放宽。
- F0–F8 单文件时序、清理队列、暂停 / 取消 / 继续、持久化 journal 与崩溃恢复。
- 单任务文件并发 `--concurrency N`（1–16，默认 2）与多任务并行 `run-jobs <jobId>... --parallel N`；WPF 历史页可并行运行所有“待开始 / 已暂停”任务。每个任务仍有独立 job 锁和完整 F0–F8 复核。
- 每任务 JSON + CSV 报告（manifest）、本地日志、工具版本、参数与质量档位快照。
- 每选定目录一份 `file-fp.db`：完整 MD5、64-bit DCT pHash、视频场景代表帧 pHash、缩略图可选；父子库复用、增量、血缘回写。
- 只读重复分析：完全重复（MD5 + 大小）、图片相似候选（Hamming ≤ 8）、视频相似候选（时长 ±10%，至少 3/5 帧）；导出 JSON / CSV；**不提供删除重复项入口**。
- WPF 界面（MVVM，.NET 10）：新建任务、执行中、结果、重复分析、历史与设置；托盘常驻，关闭窗口不终止任务。

## 安全模型

单文件时序（实现见 [JobRunner.cs](src/MediaSlim.Worker/Jobs/JobRunner.cs)）：

| 步骤 | 动作 | 失败时 |
|---|---|---|
| F0 | 出队复验源文件快照、目标/.orig 冲突 | 冲突 `SKIPPED`；源变化/丢失 `FAILED`；原件保留 |
| F1 | 摘要 + 元数据基线 | `FAILED`，原件保留 |
| F1b | 可选源特征提取（只读源） | 记录 `FEATURE_FAILED`，不阻塞转换 |
| F2 | 同目录 `.mediaslim.<uuid>.tmp` | `FAILED` |
| F3 | 只写临时文件 | 删临时文件，`FAILED` |
| F4 | 解码检查、元数据逐字段对比、实际参数核对、低收益 | 技术/元数据失败 `FAILED`；低收益 `SKIPPED`；均删临时文件 |
| F5 | 先持久化 intent，再不改写地提交；同名视频先源→`.orig` 再临时→原名 | 按 journal 回滚；无法确认则 `COMMIT_UNKNOWN`，不清理 |
| F6 | 单个 SQLite 事务写入 `COMMITTED`、lineage、元数据校验记录并移除 journal | 保持 `COMMITTING`，由恢复流程向前补写或回滚 |
| F7 | 只有 F6 成功且策略允许才调度清理 | 不允许其他条件入队 |
| F8 | 先持久化 `CLEANING` intent，再复核输出和**清理目标路径**，只删除 `cleanupTargetPath` | `CLEANUP_FAILED`，原件保留；删除成功但落账前崩溃则恢复时补记 `CLEANED` 且只计一次 |

关键不变量：

- 只有 F8 可以删除源文件；`finalOutputPath` 永远不是清理目标。同名视频的 `cleanupTargetPath` 是 `.orig` 备份；图片和不同容器视频是原 `originalPath`。
- 清理前只显示“待清理 / 预计可释放”；`实际释放空间` 只在 F8 删除成功并落账后按源快照大小计入一次。
- 有失败项时仍可清理已成功项，但终态必须是 `PARTIAL`，并显示“**失败原件保留**”。
- 全部跳过是 `COMPLETED`（成功数 0）；全部失败是 `FAILED`；取消总是 `CANCELLED`。
- 崩溃恢复见 [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md#崩溃恢复)。恢复本身不启动新的 F8；目标仍存在时回到 `CLEANUP_PENDING`。

## 实现状态

**已实现并有自动化覆盖（2026-12-27）**

- Core：质量策略 v1、路径 / 命名 / 清理目标规则、状态机、元数据对比器、空间估算。
- Worker CLI：`tools / scan / prepare / convert / run-job / run-jobs / pause / cancel / resume / retry-cleanup / recover / report / extract / duplicates / jobs / status / show / items`。
- SQLite 任务库（WAL，FULL 同步）与 `file-fp.db`（rollback journal `DELETE`，单写者，busy timeout）。
- 图片：cwebp 全链路；元数据、质量自适应、源特征 F1b、低收益、冲突、三种清理策略。
- 视频：1080p H.264 同名视频完整链路（`.orig`、HEVC/hvc1、faststart、元数据、旋转、清理）；HDR10 HEVC 合成样本链路（10-bit、HDR 元数据、HDR 例外）。
- 恢复：F5 intent / F5 renamed / CLEANING intent（目标在 / 不在）/ Encoding 崩溃重排 / COMMITTING 无 journal 的 `COMMIT_UNKNOWN`。
- 特征：MD5 / DCT pHash / 视频代表帧 pHash、增量新增/变更/缺失、父子库复用、lineage 回填、`cleaned` 状态、完全重复 + 图片/视频相似候选、只读与导出。
- WPF 界面、托盘与 Windows 通知调用已实现；Windows 端部署验收（2026-12-27）确认自包含发布版能启动并显示主界面、Worker 的图片 / HDR10 视频转换成功。本轮已合入其发现的 `ProgressBar` OneWay 绑定修复、发布脚本修复，并在 CI 增加真实发布目录的 Windows GUI 启动冒烟测试与 `WindowsBase.dll` 10.x 校验。
- 工具链能力自检：`prepare` 预检和 `tools --self-test` 会实际验证 cwebp 保留 EXIF/XMP、ffmpeg 能编码并解码 10-bit HDR10 HEVC，而不是只看版本号 / `libx265` 字符串。

**尚未完成 / 明确限制（不慌报）**

- 尚未构建或验证安装包；提供了 Inno Setup 脚本与打包脚本（见 [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md#打包)），需在 Windows 上执行。
- 视频硬件编码未启用：没有经过校准的等效恒定质量设置，按计划回退 `libx265`（medium；high 预设为 slow）。并发已实现但建议在 SMB 上保持低值（1–4）；本版本默认 2。
- VFR、多视频流、附件 / 数据流、非 `mov_text` 字幕会明确 `SKIPPED`；只对兼容 codec 做无损音频复制（AAC/MP3/ALAC/AC3/EAC3）。这些都是“安全跳过”，不是转换成功。
- `盘符 → UNC` 规范化、Windows 真机上的长路径 / SMB 断线 / 文件占用 / 托盘 / 通知 / 安装包尚未完整验收；SMB 断开重试与文件占用归为 `SKIPPED` 的专门处理仍未实现。
- 用 `quality-policy-v1` 的阈值仍是计划初始经验值，尚未用 50–100 个真实相机 / 手机样本完成迭代 0 标定。
- 自动化测试使用合成样本（ffmpeg testsrc / sine）；真实设备元数据容器限制仍需样本验收。

## 快速开始

### 运行环境

- .NET SDK 10（WPF 目标 `net10.0-windows`，需 Windows 10/11 x64）。
- 外部工具（需在运行时可用）：
  - `ffmpeg`（需包含 `libx265` 并能处理 10-bit HEVC；`ffprobe` 同目录）。固定验证版本见 [toolchain.lock.json](toolchain.lock.json)（Gyan.dev 9.1 essentials_build，含 SHA-256）。
  - `cwebp`（libwebp）。**Windows 必须用 no-WIC 构建**（固定为 `libwebp-1.6.0-windows-x64-no-wic.zip`）；默认 WIC 构建会只保留 ICC 并丢弃 EXIF/XMP，触发 F4 元数据失败。`toolchain.lock.json` 记录来源与 SHA-256，预检自检会拒绝 WIC 构建。
  - `ExifTool`（Windows 用 `exiftool.exe`；Unix 可用 Perl 脚本 + `perl`）
- 找不到工具时，worker 的 `prepare` 预检会阻止开始并说明缺少什么。

工具查找顺序：`MEDIASLIM_TOOL_DIR`（目录内按名称找）/ `<App 目录>/tools` / `PATH`；也可用以下环境变量指定完整路径。

| 环境变量 | 用途 |
|---|---|
| `MEDIASLIM_FFMPEG` / `MEDIASLIM_FFPROBE` / `MEDIASLIM_CWEBP` / `MEDIASLIM_EXIFTOOL` | 指定工具完整路径 |
| `MEDIASLIM_PERL` | 运行 ExifTool Perl 脚本的 perl |
| `MEDIASLIM_TOOL_DIR` | 工具目录（例如 `tools/`） |
| `MEDIASLIM_DATA_DIR` | 覆盖本地任务库 / 日志 / 报告目录；默认 `%LOCALAPPDATA%\MediaSlim` |
| `MEDIASLIM_WORKER` | WPF 调用 worker 时指定 exe 或 dll |
| `MEDIASLIM_DEBUG=1` | CLI 错误时输出完整堆栈 |

### 构建与测试

```bash
# 在仓库根目录
dotnet build MediaSlim.slnx -c Debug
dotnet test tests/MediaSlim.Tests/MediaSlim.Tests.csproj -c Debug
```

WPF 可以在非 Windows 上交叉编译（项目已设置 `EnableWindowsTargeting`），但只能在 Windows 上运行。

macOS 本地开发脚本会优先使用仓库下 `.tools/` 中已下载的 SDK 与工具；Linux/Ubuntu 安装 `ffmpeg webp libimage-exiftool-perl` 后直接 `dotnet test` 即可。测试在缺少工具时会跳过集成测试（当前 CI 安装了工具，所以会实际运行）。

```bash
./scripts/test.sh            # 自动导出本地 .tools 路径并运行全部测试
```

本次实现环境：macOS arm64、.NET SDK 10.0.405、ffmpeg/ffprobe 7.0、webp 1.2.4、ExifTool 13.44；**98 个测试全部通过**（覆盖见 [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md#测试)）。Windows CI 使用 `toolchain.lock.json` 指定的 no-WIC / 已验证构建执行发布目录 GUI 启动冒烟；发布脚本见 [scripts/package-windows.ps1](scripts/package-windows.ps1) 与 [scripts/smoke-windows.ps1](scripts/smoke-windows.ps1)。

### CLI 示例

```bash
# 查看工具与版本，并做真实能力自检（cwebp 元数据往返 + ffmpeg 10-bit HEVC 编解码）
dotnet run --project src/MediaSlim.Worker -- tools --self-test

# 只读扫描：显示候选/跳过原因、源质量档位和有效参数
dotnet run --project src/MediaSlim.Worker -- scan "D:\\Photos" --mode image --json

# 预检（只读）→ READY；再开始（开始按钮文案随策略变化）
dotnet run --project src/MediaSlim.Worker -- prepare "D:\\Photos" --mode image --cleanup after
dotnet run --project src/MediaSlim.Worker -- run-job <jobId>

# 一条命令创建 + 预检 + 执行；预检不通过返回 4 且不开始
dotnet run --project src/MediaSlim.Worker -- convert "D:\\Photos" --mode image --cleanup keep

# 单任务文件并发（1–16，默认 2）
dotnet run --project src/MediaSlim.Worker -- convert "D:\\Photos" --mode image --concurrency 4

# 多任务并行：每个 job 有自己的 JobStore / JobRunner / job 锁；--parallel 只是同时在跑的任务数
dotnet run --project src/MediaSlim.Worker -- run-jobs <jobId1> <jobId2> <jobId3> --parallel 2 --json

# 安全暂停 / 继续 / 取消；PARTIAL 任务可重试清理（不重编码）
dotnet run --project src/MediaSlim.Worker -- pause <jobId>
dotnet run --project src/MediaSlim.Worker -- resume <jobId>
dotnet run --project src/MediaSlim.Worker -- cancel <jobId>
dotnet run --project src/MediaSlim.Worker -- retry-cleanup <jobId>

# 崩溃后只做 journal 对账（不会自动开始新的 F8）
dotnet run --project src/MediaSlim.Worker -- recover

# 独立特征提取（写 <root>/file-fp.db）与只读重复分析
dotnet run --project src/MediaSlim.Worker -- extract "D:\\Photos" --mode both
dotnet run --project src/MediaSlim.Worker -- duplicates "D:\\Photos" --threshold 8 --out report/
```

常用选项：`--preset recommended|high|smaller|custom`、`--baseline N`（图片可写 `--quality`，视频可写 `--crf`）、`--adaptive true|false`、`--extract true|false`、`--cleanup after|oncommit|keep`、`--concurrency N`、`--parallel N`、`--json`、`--data-dir DIR`。`run-jobs` 会清除所列任务之前的 PauseRequested，等价于逐个显式 resume；每个 job 的 `concurrency` 使用其创建时冻结的值。

退出码：`0` 完成；`1` 部分完成 / 失败；`2` 用法错误；`3` 已取消或被预检阻止；`4` 预检失败；`5` 运行错误。`prepare` / `convert` 的预检 JSON 中也包含逐文件的候选、档位与有效参数。

### WPF 启动

Windows 上构建后运行 `src\MediaSlim.App\bin\Debug\net10.0-windows\MediaSlim.exe`。界面通过独立 `MediaSlim.Worker` 进程执行扫描/转换/清理；UI 只读任务库显示状态，用 `pause / cancel / resume / retry-cleanup` 命令控制。新建任务页可设置单任务文件并发；先对多个目录“扫描并预检”（不要点开始，任务保持“待开始”），再在“历史与设置”页设置多任务并行数并点击“并行运行待开始 / 已暂停任务”。托盘菜单可打开窗口或彻底退出；彻底退出会提示并把未完成任务安全暂停、持久化。

## 质量自适应（quality-policy-v1）

完整阈值、边界、码率优先级与示例见 [docs/QUALITY_POLICY_V1.md](docs/QUALITY_POLICY_V1.md)。要点：

- **判定顺序**：先 `very_low` 再 `low`，每档“任一条件满足”。`normal` 使用基线。
- 图片仅 JPEG 使用大小 / bpp 信号；PNG/BMP/TIFF 等无损图只按分辨率判定。JPEG `<0.5 MiB`、长边 `<1280px`、`bpp<0.25` → `very_low`；`<1 MiB`、长边 `<1920px`、`bpp<0.5` → `low`。
- 视频按显示方向像素数：`<921,600` 或 `bppf<0.03` → `very_low`；`<2,073,600` 或 `bppf<0.06` → `low`。码率优先 `stream.bit_rate`，缺失用视频包大小 / 时长估算；只有总码率时它是**上界**，高于阈值也不能证明 `normal`，保守至少 `low`。
- 有效参数：图片 `max(基线 quality, 档位下限)`（封顶 100）；视频 `min(基线 CRF, 档位上限)`。自适应关闭时只用基线；开启时只提高画质，绝不为低收益降低已经算出的有效参数。
- 实际编码参数写入 `Attempt`；F4 核对本次编码参数等于该文件有效参数。每任务冻结策略版本、阈值快照、每文件档位 / 命中信号 / 基线 / 有效参数。

## 特征提取与重复分析

- 每个选定根目录只有一份 `<root>/file-fp.db`，扫描与转换都排除它及其 sidecar。SQLite 使用 `journal_mode=DELETE`（非 WAL）、单写者（本地锁文件 `locks/`）与短事务。
- 快照键 `(full_path, content_md5)`；`file_id` 是快照行不可变主键。同一路径新内容会把旧行置 `superseded`，移走置 `missing`，F8 后置 `cleaned`。
- 转换 F1b 写入源行（`needs_reconciliation=1`）；F6 后幂等回填同一 `lineage_id`，同名视频把源行 `full_path` 重绑到 `.orig`；重复分析排除同 lineage 的源/输出配对，且不配对待对账行。
- 父 / 子供体库按“距离最近 → `last_complete_at` 较新 → 路径字典序”排序，只准入 `state=active, feature_state=ok`，算法版本一致的快照；通过只读 `ATTACH DATABASE` + `INSERT ... SELECT` 在目标库事务内复制特征并重映射 `file_id`，记录 `feature_origin=reused` 与 `feature_source_db`。
- `index_state`：`empty` / `partial` / `complete` / `stale`；`last_complete_at` 只在当前范围覆盖完成时更新。库存在不代表完整。
- 重复分析：只读打开已有库，不建库、不补算缺失特征、不修改媒体、不提供删除入口。完全重复 = `content_md5 + size`；图片相似 = pHash Hamming ≤ 8（可调）+ 宽高比 / 最小分辨率 / 信息量过滤；视频相似 = 时长 ±10%、至少 3/5 代表帧匹配 + 宽高比过滤。所有相似结果都标为“候选”。

## 目录结构

```
src/MediaSlim.Core/      质量策略、路径与命名规则、状态机、元数据对比器
src/MediaSlim.Data/      SQLite 任务库（JobStore）、file-fp.db（FingerprintStore）
src/MediaSlim.Worker/    CLI、扫描、工具调用、F0–F8 流水线、恢复、特征、重复分析、报告
src/MediaSlim.App/       WPF + MVVM 桌面界面（视图模型、Worker 进程调用、托盘）
tests/MediaSlim.Tests/   xUnit：策略边界、元数据、状态机、存储、恢复、集成、特征/重复
docs/                    架构与质量策略等说明
scripts/                 测试、构建与 Windows 打包辅助脚本
installer/               Inno Setup 安装脚本（未在本机执行）
toolchain.lock.json      固定验证过的 Windows 工具来源 / 版本 / SHA-256
CHANGELOG.md             版本变更与本次 Windows 验收修复记录
.github/workflows/       Linux 测试 + Windows 构建 CI
PROJECT_PLAN.md          原始产品规划与验收清单（规格来源）
```

## 数据与隐私

- 无遥测、无云上传、无自动更新、无账号。代码不包含任何真实密钥或凭据；提交前请自行运行敏感信息检查。
- 任务库、日志、报告位于本地 `%LOCALAPPDATA%\MediaSlim`（可用 `MEDIASLIM_DATA_DIR` 覆盖）；媒体目录只写入**最终输出、临时文件、`.orig` 备份和 `file-fp.db`**。
- 报告（manifest.json / manifest.csv）按计划包含源 / 输出本地路径、摘要、元数据校验字段等，可能含可识别信息；分享报告前请检查。
- 测试与脚本仅使用系统临时目录与合成样本，不引用个人目录。

## 许可与第三方

- 本仓库代码采用 [MIT License](LICENSE)。
- 运行时依赖的第三方组件（ffmpeg / x265 / libwebp / ExifTool / SQLite / .NET）**不在本仓库中分发**；它们有各自的许可证，对外分发安装包前必须完成审查，详见 [THIRD_PARTY.md](THIRD_PARTY.md)。
- 本仓库是安全敏感的媒体删除工具：修改 F0–F8、清理目标或元数据门槛前请先读 [AGENTS.md](AGENTS.md) 与 [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)。
