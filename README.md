# MediaSlim

[![CI](https://github.com/MonOcean/media-slim/actions/workflows/ci.yml/badge.svg)](https://github.com/MonOcean/media-slim/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/MonOcean/media-slim?display_name=tag)](https://github.com/MonOcean/media-slim/releases/latest)

**Windows 10/11 上的本地图片 / 视频压缩工具。** 选一个目录，MediaSlim 把图片压成 WebP、把视频压成 HEVC MP4，逐文件校验，只在转换成功且复核通过后才按你选择的策略清理源文件。

MediaSlim 完全在本机运行：不需要账号，不上传文件，没有遥测。自带 .NET 运行时和所需工具，下载后即可使用。

English: MediaSlim is a local Windows 10/11 desktop utility that converts images to WebP and videos to HEVC MP4 in place, verifies metadata and outputs, and only removes originals after verified conversion.

> **开始前请读**：默认清理策略会在转换并校验成功后**删除源文件**，而且不经过回收站，无法撤销。第一次使用请选择“仅转换，保留源文件”，或先备份。

## 下载与安装

- **安装包**：从 [最新 Release](https://github.com/MonOcean/media-slim/releases/latest) 下载 `MediaSlim-Setup-<版本>.exe`（当前 [v0.2.2](https://github.com/MonOcean/media-slim/releases/tag/v0.2.2)）。双击安装即可，会为当前用户安装，不需要管理员权限，并创建开始菜单快捷方式。
- **便携包**：下载 `MediaSlim-<版本>-win-x64-portable.zip`，解压到任意文件夹后双击 `MediaSlim.exe`。不需要安装 .NET，也不需要配置 ffmpeg / cwebp / ExifTool。

要求：**Windows 10 / 11，x64**。安装包和便携包都包含 .NET 10 运行时以及固定版本的 ffmpeg、ffprobe、no-WIC cwebp、ExifTool。

发布产物目前**没有代码签名**，Windows 首次运行时可能显示 Microsoft Defender SmartScreen 提示，选择“更多信息 → 仍要运行”即可；详见[故障排查](docs/TROUBLESHOOTING.md)。

## 快速开始

1. 启动 MediaSlim，在“新建任务”选择源目录，以及“图片”或“视频”模式。
2. 选择清理策略；不确定就先选“仅转换，保留源文件”。
3. 点 **“扫描并预检”**。预检读取媒体文件，并在源目录做一次短暂的创建 / 删除探针（不会转换或删除媒体），列出候选数、预计释放空间、将清理的文件数和风险提示。
4. 预检通过后，点 **“开始转换并清理”** 或 **“开始转换（保留源文件）”**。
5. 在“执行中”查看进度和当前文件；可随时暂停、继续或取消。
6. 结束后到“结果”查看完成了什么、跳过了什么、失败原因，以及实际释放空间。

界面分为五个页面：

| 页面 | 内容 |
|---|---|
| 新建任务 | 选目录、模式、清理策略、质量预设、并发数；扫描并预检 |
| 执行中 | 进度、当前阶段、暂停 / 继续 / 取消 |
| 结果 | 最终提示、逐文件结果与失败原因 |
| 重复分析 | 重复 / 相似图片和视频候选；只读，不提供删除入口 |
| 历史与设置 | 历史任务、重试清理、继续任务、并行运行任务、报告与日志 |

关闭窗口默认最小化到托盘，任务不会停止。托盘菜单可以重新打开窗口或彻底退出；彻底退出会先把未完成任务安全暂停并持久化，之后可以在历史中继续。

## 清理策略（必读）

| 策略 | 什么时候删除源文件 |
|---|---|
| **转换结束后统一清理**（默认） | 转换队列结束后，才逐个验证并清理成功项 |
| **成功后立即入队清理** | 每个文件转换、校验、提交成功后立即清理；同时继续处理其他文件 |
| **仅转换，保留源文件** | 不删除任何源文件 |

- 只有**转换成功且复核通过**的文件才会进入清理；失败、跳过、低收益（省得太少）、元数据校验不通过、冲突的文件一律保留原件。
- **只有清理步骤会删除文件**，删除对象永远是源文件角色，绝不是新生成的压缩输出。同名视频的源文件会先改名为 `clip.orig.mp4`，清理时删除的是 `.orig.mp4` 备份，新输出 `clip.mp4` 保留。
- 删除**不会经过回收站**，也不使用群晖 `#recycle`。清理后无法由 MediaSlim 撤销。
- 有失败项时，其他成功项仍可能被清理；任务会显示为“部分完成（PARTIAL）”，并明确提示**失败原件已保留**。
- “实际释放空间”只统计真正删除成功并落账的源文件大小。

## 它怎样处理文件

### 图片

- 在原目录生成同名 `.webp`：`IMG_001.jpg → IMG_001.webp`。
- 用 libwebp / cwebp 编码，默认 preset 为 `recommended`，quality **82**；不缩放、不锐化、保留透明。
- 可转换 JPEG、PNG、BMP、TIFF 图片；无效文件、扩展名与内容不符的文件会被跳过；WebP / HEIC / AVIF / GIF 等不参与图片转换。

### 视频

- 同容器：`clip.mp4 → clip.orig.mp4`（源文件备份） + 新生成的 `clip.mp4`（HEVC / hvc1、MP4、faststart）。
- 不同容器：`clip.mov → clip.mp4`。
- 音轨使用无损复制（仅限兼容的 AAC / MP3 / ALAC / AC3 / EAC3）。
- 支持 AVC / HEVC 等常见 SDR 视频，以及有 HDR 元数据的 HDR10 HEVC；不缩放。
- VFR、多视频流、附件 / 数据流、非 `mov_text` 字幕等无法安全处理的文件会明确**跳过并保留原件**，不会冒险转换。

### 质量预设

| 预设 | 图片 quality | 视频 CRF / x265 preset |
|---|---:|---|
| `recommended`（默认） | 82 | 24 / medium |
| `high` | 88 | 21 / slow |
| `smaller` | 75 | 27 / medium |
| `custom` | 0–100 | 0–51 / medium |

也可以在界面中设置基线（图片 quality / 视频 CRF）和每个任务的文件并发数（1–16，默认 2）。

**源质量自适应**默认开启：对分辨率或码率较低的原档，会适当提高画质下限（只可能提高，不会降低你设置的基线），避免把原本不清晰的素材压得更差。完整的判定阈值、边界与示例见 [质量策略说明](docs/QUALITY_POLICY_V1.md)。

**低收益不折腾**：转换后如果图片节省不足 15%、或视频不足 20%，该文件会被跳过并保留原文件。另：WebP / HEIC / AVIF、已经高效压缩的 HEVC / AV1 / VP9 等源通常会被跳过。

**元数据必须保留**：图片逐字段对比 EXIF / GPS / XMP / ICC 等，视频对比轨道、旋转、HDR、容器与章节等；发现缺失或改写就判失败并保留原件。MediaSlim 不会用“悄悄丢掉元数据”换取压缩率。

## 重复文件分析

“重复分析”页可以找出：

- **完全重复**：内容 MD5 与大小一致；
- **图片相似候选**：感知哈希（pHash）距离 ≤ 8，并结合宽高比、最小分辨率等过滤；
- **视频相似候选**：时长相差 10% 内、至少 3/5 个代表帧相似，并结合宽高比过滤。

这项功能**只读**：不会删除重复项，也不会修改媒体；相似结果都只是“候选”，请自行确认。分析需要目录中的 `file-fp.db` 特征库；可在新建任务时勾选“同时提取源文件特征”，或在重复分析页提取。结果可以导出为 JSON / CSV。

## 多任务、并发与中断

- **单任务文件并发**：新建任务页可设置，默认 2；范围 1–16。SMB / 网络盘建议用低并发（如 1–4）。
- **多任务并行**：先对多个目录“扫描并预检”（不要点开始），任务会保持“待开始”并留在历史中；然后在“历史与设置”设置“多任务并行数”（默认 2），点击“并行运行待开始 / 已暂停任务”。
- **暂停 / 继续 / 取消**：操作会在文件的安全边界生效，不会提交半成品。
- **崩溃恢复**：重新打开后可通过历史任务继续；恢复流程只做 journal 对账和安全修复，不会自动开始新的清理删除。
- **报告**：每个任务在 `%LOCALAPPDATA%\MediaSlim\reports\<任务 ID>\` 下有 `manifest.json` 与 `manifest.csv`；日志位于 `%LOCALAPPDATA%\MediaSlim\logs\worker-*.log`。

## 故障排查

- **首次运行出现 SmartScreen 提示**：当前没有代码签名，选择“更多信息 → 仍要运行”。详见[故障排查](docs/TROUBLESHOOTING.md)。
- **预检提示“根目录写 / 删探针失败”**：说明当前 Windows 用户不能在该源目录创建 / 写入 / 删除临时文件。新版会给出失败阶段、路径、错误码与处理提示；常见原因是 NTFS / SMB 缺少“修改”权限、Defender 受控文件夹访问拦截，或临时文件被同步盘 / 安全软件短暂占用。按提示处理或查看[完整排查步骤](docs/TROUBLESHOOTING.md#windows-预检无法写入)。
- **有些文件没被处理**：查看结果页的跳过原因。常见是低收益（省得不够）、目标已存在、隐藏 / 系统文件、已是高效编码，或元数据 / 容器特性无法安全保留。跳过和失败都不会删除原件。
- **关闭窗口后任务还在跑？** 这是设计：关闭窗口会最小化到托盘；要从托盘“退出”。
- **清理后还能找回源文件吗？** 不能，MediaSlim 不经过回收站。第一次请用“仅转换，保留源文件”或先备份。
- **启动时提示无法写入 `%LOCALAPPDATA%\MediaSlim`**：会先尝试其他可写位置并弹窗告知实际数据目录；全部失败时显示错误对话框而不是闪退。也可用 `MEDIASLIM_DATA_DIR` 指定固定目录。详见[数据目录排查](docs/TROUBLESHOOTING.md#启动时无法创建数据目录)。

更多问题（磁盘 / 报告位置、SMB 权限、日志与反馈模板）见 [docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md)。

## 隐私与安全

- 完全本地运行：没有账号、遥测、云上传、网络服务或自动更新。
- 任务库、日志、报告位于本地 `%LOCALAPPDATA%\MediaSlim`（可用 `MEDIASLIM_DATA_DIR` 或 `--data-dir` 改变）。如果默认数据目录不可写，会自动回退到其他可写位置并明确告知。
- 写入媒体目录的内容仅包括：最终输出、`.mediaslim.<uuid>.tmp` 临时输出、同名视频的 `.orig` 备份、`file-fp.db` 与 SQLite sidecar；预检还会创建一个 `.mediaslim.probe.<uuid>.tmp` 并在复核后删除。
- 报告包含源文件 / 输出文件的本地路径、摘要和校验字段，可能含可识别信息；分享报告前请检查。
- 默认清理策略删除的源文件无法恢复。请先阅读上面的[清理策略](#清理策略必读)，并保留自己的备份。

## 已知限制

- 只支持 **Windows 10 / 11 x64**。
- 未启用硬件编码，统一使用 libx265（medium / slow）；部分设备和超大规模任务可能较慢。
- 质量策略的阈值是最初的经验值，尚未用大量真实相机 / 手机样本校准；不保证每个文件都更小，未达到节省门槛会自动跳过。
- 长路径、SMB 断线重连、文件占用识别、托盘 / 通知等 Windows 真机场景仍在持续完善；遇到问题请附日志反馈。
- 重复分析不提供删除功能；视频关键帧缩略图未实现。
- 发布包没有 Authenticode 代码签名，因此 SmartScreen 可能提示。

## 文档与参与贡献

- [命令行（CLI）参考](docs/CLI.md)
- [故障排查与反馈模板](docs/TROUBLESHOOTING.md)
- [架构与安全模型](docs/ARCHITECTURE.md)
- [质量策略 v1](docs/QUALITY_POLICY_V1.md)
- [开发、构建与发布](docs/DEVELOPMENT.md)
- [变更记录](CHANGELOG.md)

欢迎提交 Issue 和 Pull Request。提交日志 / 截图前请脱敏本地路径，不要附上私人媒体文件。修改清理规则、元数据门槛、状态机或质量策略前，请先阅读 [AGENTS.md](AGENTS.md) 和 [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)。

本仓库代码使用 [MIT License](LICENSE)。打包的第三方工具（ffmpeg / x265 / libwebp / ExifTool / SQLite / .NET）有各自的许可证，详见 [THIRD_PARTY.md](THIRD_PARTY.md)；这些第三方二进制不提交到本仓库源代码中。
