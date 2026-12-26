# 开发、构建与发布

这是仓库的开发者入口。面向使用者的说明见 [README](../README.md)；内部安全规则与状态机见 [ARCHITECTURE](ARCHITECTURE.md)、[QUALITY_POLICY_V1](QUALITY_POLICY_V1.md) 与 [AGENTS](../AGENTS.md)。

当前版本：**v0.2.2**（2026-12-27）。本文件记录实现状态、开发环境、测试与发布流程。用户遇到使用问题时请先看 [故障排查](TROUBLESHOOTING.md)。

## 实现状态（2026-12-27）

已实现并有自动化覆盖：

- Core：质量策略 v1、路径 / 命名 / 清理目标规则、状态机、元数据对比器、空间估算。
- Worker CLI：`tools / scan / prepare / convert / run-job / run-jobs / pause / cancel / resume / retry-cleanup / recover / report / extract / duplicates / jobs / status / show / items`。详见 [CLI 参考](CLI.md)。
- SQLite 任务库（WAL，FULL 同步）与 `file-fp.db`（rollback journal `DELETE`，单写者，busy timeout）。
- 图片：cwebp 全链路；元数据、质量自适应、源特征 F1b、低收益、冲突、三种清理策略。
- 视频：1080p H.264 同名视频完整链路（`.orig`、HEVC/hvc1、faststart、元数据、旋转、清理）；HDR10 HEVC 合成样本链路（10-bit、HDR 元数据、HDR 例外）。
- 恢复：F5 intent / F5 renamed / CLEANING intent（目标在 / 不在）/ Encoding 崩溃重排 / COMMITTING 无 journal 的 `COMMIT_UNKNOWN`。
- 特征：MD5 / DCT pHash / 视频代表帧 pHash、增量新增/变更/缺失、父子库复用、lineage 回填、`cleaned` 状态、完全重复 + 图片/视频相似候选、只读与导出。
- 单任务文件并发 `--concurrency N`（默认 2，1–16）与多任务并行 `run-jobs <jobId>... --parallel N`；WPF 历史页可并行运行“待开始 / 已暂停”任务。每个任务仍有独立 job 锁与完整 F0–F8 复核。
- 数据目录：默认 `%LOCALAPPDATA%\MediaSlim` 不可写时自动回退到可写的用户/临时位置并提示；全部失败时由启动错误对话框说明原因，不再闪退。
- WPF 界面、托盘与 Windows 通知调用；Windows 端部署验收（2026-12-27）确认自包含发布版能启动并显示主界面、Worker 的图片 / HDR10 视频转换成功。
- 工具链能力自检：`prepare` 预检和 `tools --self-test` 会实际验证 cwebp 保留 EXIF/XMP、ffmpeg 能编码并解码 10-bit HDR10 HEVC，而不是只看版本号 / `libx265` 字符串。
- Windows CI 会发布干净的自包含 App、校验 `WindowsBase.dll` 为 10.x，并启动真实发布目录做 GUI 启动冒烟；release 工作流会构建 Inno 安装包与 portable ZIP（v0.2.0、v0.2.2 已成功上传）。

## 已知限制

- 视频硬件编码未启用：没有经过校准的等效恒定质量设置，按计划回退 `libx265`（medium；high 预设为 slow）。并发建议在 SMB 上保持低值（1–4）；默认 2。
- VFR、多视频流、附件 / 数据流、非 `mov_text` 字幕会明确 `SKIPPED`；只对兼容 codec 做无损音频复制（AAC/MP3/ALAC/AC3/EAC3）。这些是“安全跳过”，不是转换成功。
- `盘符 → UNC` 规范化、Windows 真机上的长路径 / SMB 断线 / 文件占用 / 托盘 / 通知 / 安装包尚未完整验收；SMB 断开重试与文件占用归为 `SKIPPED` 的专门处理仍未实现。
- `quality-policy-v1` 的阈值仍是计划初始经验值，尚未用 50–100 个真实相机 / 手机样本完成迭代 0 标定。
- 自动化测试使用合成样本（ffmpeg testsrc / sine）；真实设备元数据容器限制仍需样本验收。
- 重复文件分析不提供删除入口；视频关键帧缩略图未写入。`DriveInfo` 空间估算在挂载点 / UNC 配额下可能不准确（只影响预检估算）。
- 发布产物没有 Authenticode 签名（SmartScreen 可能提示）；安装包构建依赖 GitHub 的 Windows runner。

## 源码结构

```
src/MediaSlim.Core/      质量策略、路径与命名规则、状态机、元数据对比器
src/MediaSlim.Data/      SQLite 任务库（JobStore）、file-fp.db（FingerprintStore）
src/MediaSlim.Worker/    CLI、扫描、工具调用、F0–F8 流水线、恢复、特征、重复分析、报告
src/MediaSlim.App/       WPF + MVVM 桌面界面（视图模型、Worker 进程调用、托盘）
tests/MediaSlim.Tests/   xUnit：策略边界、元数据、状态机、存储、恢复、集成、特征/重复
docs/                    架构、质量策略、CLI、故障排查与开发说明
scripts/                 测试、构建、Windows 打包与发布工具准备
installer/               Inno Setup 安装脚本
toolchain.lock.json      固定验证过的 Windows 工具来源 / 版本 / SHA-256
.github/workflows/       Linux 测试 + Windows 构建 CI；Release 构建
PROJECT_PLAN.md          原始产品规划与验收清单（规格来源）
```

## 运行环境

- .NET SDK 10（WPF 目标 `net10.0-windows`，需 Windows 10/11 x64）。
- 外部工具（源码运行或自行部署时需要）：
  - `ffmpeg`（需包含 `libx265` 并能处理 10-bit HEVC；`ffprobe` 同目录）。固定验证版本见 [toolchain.lock.json](../toolchain.lock.json)（Gyan.dev 9.1 essentials_build，含 SHA-256）。
  - `cwebp`（libwebp）。**Windows 必须用 no-WIC 构建**（固定为 `libwebp-1.6.0-windows-x64-no-wic.zip`）；默认 WIC 构建会只保留 ICC 并丢弃 EXIF/XMP，触发 F4 元数据失败。
  - `ExifTool`（Windows 用 `exiftool.exe`；Unix 可用 Perl 脚本 + `perl`）。

工具查找顺序：`MEDIASLIM_TOOL_DIR`（目录内按名称找） / `<App 目录>/tools` / `PATH`；也可用以下环境变量指定完整路径。

| 环境变量 | 用途 |
|---|---|
| `MEDIASLIM_FFMPEG` / `MEDIASLIM_FFPROBE` / `MEDIASLIM_CWEBP` / `MEDIASLIM_EXIFTOOL` | 指定工具完整路径 |
| `MEDIASLIM_PERL` | 运行 ExifTool Perl 脚本的 perl |
| `MEDIASLIM_TOOL_DIR` | 工具目录（例如 `tools/`） |
| `MEDIASLIM_DATA_DIR` | 覆盖本地任务库 / 日志 / 报告目录；默认 `%LOCALAPPDATA%\MediaSlim` |
| `MEDIASLIM_WORKER` | WPF 调用 worker 时指定 exe 或 dll |
| `MEDIASLIM_DEBUG=1` | CLI 错误时输出完整堆栈 |

> 普通用户从 Release 下载的安装包 / 便携包已内置工具与 .NET 运行时，不需要配置这些。

## 构建与测试

```bash
# 在仓库根目录
dotnet build MediaSlim.slnx -c Debug
dotnet test tests/MediaSlim.Tests/MediaSlim.Tests.csproj -c Debug
```

WPF 可以在非 Windows 上交叉编译（项目已设置 `EnableWindowsTargeting`），但只能在 Windows 上运行。

```bash
./scripts/test.sh            # macOS 本地：自动导出 .tools 路径并运行全部测试
```

macOS 本地开发脚本会优先使用仓库下 `.tools/` 中已下载的 SDK 与工具；Linux/Ubuntu 安装 `ffmpeg webp libimage-exiftool-perl` 后直接 `dotnet test` 即可。测试在缺少工具时会跳过集成测试（CI 安装了工具，所以会实际运行）。当前本地测试共 **102 个**，Windows CI 另做发布目录 GUI 冒烟；测试覆盖见 [ARCHITECTURE](ARCHITECTURE.md#测试)。

Windows 上从源码运行：`src\MediaSlim.App\bin\Debug\net10.0-windows\MediaSlim.exe`。

## Windows 打包与发布

用户版发布产物由 [release.yml](../.github/workflows/release.yml) 在 `v*` 标签上构建，脚本见 [package-windows.ps1](../scripts/package-windows.ps1)、[smoke-windows.ps1](../scripts/smoke-windows.ps1) 与 [prepare-release-tools.ps1](../scripts/prepare-release-tools.ps1)。

1. 下载固定工具并校验 `toolchain.lock.json` 的 SHA-256，放到本地 `tools/`；
2. **只** `dotnet publish` App 为 `win-x64` 自包含目录；App 的 ProjectReference 会带入匹配的 `MediaSlim.Worker.exe/dll/deps/runtimeconfig`。不要另行发布 Worker 自包含树再覆盖到 App（会把 WPF 的 `WindowsBase.dll` 10.x 换成 4.x）；
3. 验证 `publish/app/MediaSlim.Worker.exe` 存在、`WindowsBase.dll` AssemblyVersion 主版本为 10；
4. 复制 `tools/`，运行 `tools --self-test`（cwebp EXIF/XMP 往返 + ffmpeg 10-bit HDR HEVC 编解码）；
5. 运行 `smoke-windows.ps1` 启动真实发布目录，等待主窗口出现并检查页签；
6. 若 `iscc.exe` 可用，用 Inno Setup 生成 `installer/Output/MediaSlim-Setup-<version>.exe`；
7. 把 `publish/app` 压缩为 portable ZIP，并上传两个资产到 GitHub Release。

版本号需要同时更新：`src/MediaSlim.App/MediaSlim.App.csproj` 的 `<Version>`、`MediaSlim.Worker/Program.cs` 的 `version` 输出、`scripts/package-windows.ps1` 与 `installer/MediaSlim.iss` 的默认版本，并更新 [CHANGELOG](../CHANGELOG.md)。发布工作流首次构建 v0.2.0 / v0.2.2 均通过。

## 开发规则

- 修改安全路径、清理规则、质量策略前先读 [AGENTS.md](../AGENTS.md) 与 [ARCHITECTURE.md](ARCHITECTURE.md)。
- 不提交 `.tools/`、`.work/`、`bin/`、`obj/`、`*.db`、测试临时目录、真实媒体或密钥；测试只用 `Path.GetTempPath()` 下的合成样本。
- 提交前运行全部测试与 `git diff --check`；不要为“修绿”削弱或跳过失败测试。
- 改 `quality-policy-v1` 阈值必须同步更新 [QUALITY_POLICY_V1.md](QUALITY_POLICY_V1.md) 与测试、策略版本。
