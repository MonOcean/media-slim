# AGENTS.md — 给代码代理 / 贡献者的约束

本仓库实现 `PROJECT_PLAN.md` 的 MediaSlim。先读规划与 [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)，再改代码。

## 不可放宽的安全底线

1. 只有 F8 可以删除源文件。删除目标必须是 `cleanupTargetPath`，且绝不等于 `finalOutputPath`。同名视频只删 `.orig` 备份；其他只删原 `originalPath`。
2. F4、F5、F6 全部成功之前不得入清理队列；F8 前必须再验证输出摘要、`metadata_checks.passed`、清理目标摘要和 journal 路径角色。不要用“同路径的当前文件”或“源没变”替代快照验证。
3. 元数据缺失 / 被改写 / 无法验证是失败，不是警告。不要新增 silently strip、`-map_metadata -1`、放宽 `MetadataComparer` 或把 missing field 当作 OK 的捷径。编码前已确认无法保留 → `SKIPPED METADATA_UNSUPPORTED`；F4 才发现 → `FAILED`，都不提交、不清理。
4. 低收益门槛固定（图片 15% / 视频 20%）。自适应只能提高画质；不要为达到节省阈值降低已计算的有效 quality / CRF。
5. 默认清理策略必须保留；开始按钮文案必须随策略变化：“开始转换并清理” / “开始转换（保留源文件）”。
6. 不覆盖已有目标 / `.orig`，不自动加序号；临时输出只能叫 `.mediaslim.<uuid>.tmp`，永不成为正式输出。
7. 跳过 / 失败 / 取消时不删除源；实际释放字节只在 F8 成功落账后计且只计一次。崩溃恢复不能自动开始新的 F8。
8. 特征库只读分析不得建库 / 补算 / 改媒体；同 lineage 的源 / 输出配对与待对账行必须排除。
9. 并发不改变单文件安全条件：每个文件仍独占 F0–F8；调度器只能从持久化队列选取，并发批次也必须等待在途任务到安全边界后才判定暂停/取消/终态。同一 job 只能有一个调度器（job 文件锁）。不要绕过 job 锁或用“共享一个 SqliteConnection”并发访问；`JobStore` 依赖每线程连接 + WAL/busy_timeout。

## 代码地图

- `src/MediaSlim.Core/QualityPolicy.cs`：`quality-policy-v1` 阈值 / 有效参数 / 低收益。
- `src/MediaSlim.Core/PathPolicy.cs`：路径角色（original/final/backup/cleanupTarget）、命名、排除名。
- `src/MediaSlim.Core/JobStateMachine.cs`：终态、清理资格、计数。
- `src/MediaSlim.Core/MetadataComparer.cs`：ExifTool JSON 与 ffprobe 视频对比硬门槛。
- `src/MediaSlim.Worker/Jobs/JobRunner.cs`：F0–F8、暂停 / 取消 / 重试清理。
- `src/MediaSlim.Worker/Jobs/RecoveryService.cs`：journal 对账（F5 / F8 / 临时文件）。
- `src/MediaSlim.Worker/Features/*`：MD5、pHash、特征库、父子库复用、重复分析。
- `src/MediaSlim.Worker/Tools/ToolSelfTests.cs`：预检的真实能力自检（cwebp EXIF/XMP、ffmpeg 10-bit HDR HEVC）；`scripts/smoke-windows.ps1`：Windows 发布目录 GUI 启动冒烟。
- `src/MediaSlim.App/ViewModels/MainViewModel.cs`：WPF 交互与 worker 进程调用。
- `tests/MediaSlim.Tests`：纯逻辑 + 真实工具集成（合成媒体）测试。

## 开发命令

```bash
dotnet build MediaSlim.slnx
dotnet test tests/MediaSlim.Tests/MediaSlim.Tests.csproj
./scripts/test.sh          # 自动导出 macOS 本地 .tools 路径
```

并发入口：`--concurrency N`（单任务文件并发，默认 2，1–16）、`run-jobs <id>... --parallel N`（多任务并行）。`CONCURRENCY` 使用 job 持久化值；不要让它与同一 job 的第二调度器并行。

工具环境变量：`MEDIASLIM_FFMPEG`、`MEDIASLIM_FFPROBE`、`MEDIASLIM_CWEBP`、`MEDIASLIM_EXIFTOOL`、`MEDIASLIM_PERL`、`MEDIASLIM_TOOL_DIR`、`MEDIASLIM_DATA_DIR`。CI 使用 Ubuntu + `ffmpeg webp libimage-exiftool-perl`。

## 编辑约定

- 中文文档与 UI 字符串；C# 使用 nullable enabled。无外部依赖除 `Microsoft.Data.Sqlite` 与 xUnit 外尽量不加包。
- 不要把 `.tools/`、`.work/`、`bin/`、`obj/`、`*.db`、测试临时目录或真实媒体提交到仓库。
- 不要提交任何密钥、token、个人路径、真实用户名 / 邮箱或私有样本。测试路径必须是 `Path.GetTempPath()`。
- 提交前运行全部测试与 `git diff --check`；不要削弱或跳过失败测试来“修绿”。新增安全路径必须有测试。
- 不改变 `quality-policy-v1` 常量或阈值而不同时更新 `docs/QUALITY_POLICY_V1.md` 与测试、策略版本。
- 不执行涉及用户真实媒体目录的清理命令；验证使用临时合成样本。

## 已知未完成（不要无依据声称已完成）

Windows 真机托盘 / 通知 / SMB / 长路径 / 文件占用验收、安装包构建验收、硬件编码校准、真实样本质量阈值标定、盘符→UNC 规范化、视频关键帧缩略图。
