# 开发、测试与构建

面向使用者的说明见 [README](../README.md)。安全不变量见 [AGENTS](../AGENTS.md) 与 [ARCHITECTURE](ARCHITECTURE.md)。

当前实现：**MediaSlim 1.0.1**（Python 3.11+）。测试在仓库根目录 `tests/`，包在 `mediaslim/`。

## 代码地图

| 模块 | 职责 |
|---|---|
| `mediaslim/core/` | 质量策略 v3、路径/清理目标规则、状态机、元数据比对、数据模型 |
| `mediaslim/ports.py` | `Filesystem` 端口协议 |
| `mediaslim/platforms/` | Windows / macOS 文件系统适配（共享 POSIX 基类） |
| `mediaslim/store.py` | SQLite 任务库（WAL、FULL 同步、每线程连接） |
| `mediaslim/scanner.py` | 扫描、魔数嗅探、排除规则 |
| `mediaslim/probe.py` | 源目录写/删探针 |
| `mediaslim/engine.py` | 预检、元数据预扫、图片/视频转换、提交、清理、暂停/取消/多任务 |
| `mediaslim/recovery.py` | journal 对账与崩溃恢复 |
| `mediaslim/report.py` | `manifest.json` / `manifest.csv` |
| `mediaslim/sample.py` | 图片 top5 / 单视频自适应 2–10 秒试样对比与 `samples/` 缓存 |
| `mediaslim/tool_selftests.py` | cwebp 元数据、ffmpeg 10-bit HDR 真能力自检 |
| `mediaslim/features.py` | `file-fp.db` 特征提取、只读重复分析、导出 |
| `mediaslim/filelock.py` | 跨进程 job 锁 |
| `mediaslim/cli.py` | 命令行入口 |
| `mediaslim/web/` | 本地 Flask UI（新建任务 / 当前任务 / 历史 / 重复分析 / 试样对比） |
| `mediaslim/gui.py` | pywebview 原生客户端窗口入口（加载本地 Flask UI，不打开浏览器） |
| `tests/` | Python 核心、适配、引擎、Web、恢复、工具自检、重复分析、试样、客户端测试 |

## 本地开发环境

合成测试素材：`tests/sample_media/`（拉取源码后可直接作为 UI 预检/试样/重复分析目录；发布包内为 `sample-media/`）。

要求 Python 3.11+；运行转换需要外部工具：`ffmpeg`/`ffprobe`（libx265 + 10-bit 解码）、no-WIC `cwebp`、`ExifTool`。

```bash
python3 -m pip install -e .
python3 -m mediaslim tools
python3 -m mediaslim.gui          # pywebview 原生窗口（需要平台 WebView 运行时）
python3 -m pytest tests -q
```

如果不想改系统路径，测试时设置：

```bash
export MEDIASLIM_FFMPEG="$PWD/.tools/bin/ffmpeg"
export MEDIASLIM_FFPROBE="$PWD/.tools/bin/ffprobe"
export MEDIASLIM_CWEBP=/path/to/cwebp
export MEDIASLIM_EXIFTOOL=/path/to/exiftool
export MEDIASLIM_PERL=/usr/bin/perl
```

没有外部工具时，涉及真实转换的测试会跳过，纯核心与数据层测试仍运行。不要用跳过测试来掩盖失败。

## 测试范围

- **核心**：质量阈值 / 有效参数 / 空间估算、路径与清理目标、终态规则、图片/视频元数据比较
- **适配**：`Filesystem` 端口、Windows/macOS 的隐藏/大小写/路径语义、探针失败阶段、不支持平台拒绝
- **引擎**：图片与视频转换、低收益跳过、元数据预扫与任务级许可、F4/F8 安全门、目标冲突、源变更、四种清理策略（含回收站）、报告、暂停/继续、ExifTool 常驻会话与合并 ffprobe
- **恢复**：F5 提交 intent、F8 清理 intent、目标仍在时永不自动删除、补记只记一次
- **并发**：单任务并发、多任务 `run-jobs`、job 锁
- **试样与客户端**：图片 top5 / 视频自适应 2–10 秒试样缓存与 API、候选选择与路径防护、pywebview 窗口入口 mock 测试
- **特征与重复**：增量提取、MD5 精确组、pHash 图片候选、代表帧视频候选、lineage 与待对账过滤
- **Web/CLI**：bootstrap、prepare 不走写入、API 与界面流程（Playwright 手动冒烟）
- **工具自检**：cwebp EXIF/XMP 往返、ffmpeg HDR10 HEVC 编解码

## 构建独立应用

```bash
python3 -m pip install pyinstaller
python3 scripts/build_python_app.py
```

默认输出无控制台的桌面应用目录包（onedir）：macOS `.app`、Windows `MediaSlim/` 目录（内含 `MediaSlim.exe`），位于 `artifacts/<平台>-<架构>/`。默认 onedir 启动时不会向系统临时目录解压运行文件；`--onefile` 仍可显式选择但不推荐。应用通过 pywebview 打开独立原生窗口（不唤起浏览器），构建脚本会收集 `webview` 后端资源；`--console` 用于诊断构建。PyInstaller 不能交叉编译；每个平台必须在对应系统构建。Release 工作流在 `windows-latest` 和 `macos-latest`（arm64，校验 `uname -m`）上分别构建并打包 `MediaSlim-<版本>-windows-x64.zip` 与 `MediaSlim-<版本>-macos-arm64.zip`。签名、公证、安装程序与 Windows pywebview 原生窗口验收尚未完成；macOS arm64 已在本地完成构建与启动冒烟。仅支持 Windows 和 macOS 构建。

Windows 构建固定传入 `--noupx`（避免 UPX 压缩壳触发杀毒误报），并在构建时生成 PE 版本资源（`CompanyName`/`ProductName`/`FileDescription`/`OriginalFilename`/版本号）与 manifest（`asInvoker`、`longPathAware`）。Release 工作流将 Windows 目录包与 `tools/` 一起打包，支持可选的 Authenticode 签名：配置 `WINDOWS_SIGNING_CERT_PFX_BASE64` 与 `WINDOWS_SIGNING_CERT_PASSWORD` 后会对 `MediaSlim.exe` 执行 `signtool`；未配置证书时跳过。若 360 等杀软仍静态误报，可通过杀软官方误报反馈渠道提交样本；行为拦截（程序按用户选择删除/移动源文件）最终需代码签名与厂商白名单解决。

## 数据位置

- 默认：可执行文件同级目录的 `MediaSlimData/`（Windows 为 `MediaSlim.exe` 同级，macOS 为 `MediaSlim.app` 同级；源码运行时为仓库根目录）；其中 `tmp/` 用于 Python `tempfile`、外部工具自检与子进程临时文件（同时设置 `TMP`/`TEMP`/`TMPDIR`），`cache/` 用于 WebView 缓存；`resolve_data_paths()` 负责切换全局临时目录。
- `--data-dir` / `MEDIASLIM_DATA_DIR` 可覆盖；显式覆盖不可写时不会静默换目录。README 所述的 `MediaSlimData/` 是唯一默认写入位置，不写 `%LOCALAPPDATA%`、`Application Support` 或系统临时目录。
- 例外（安全规则要求，不属于系统临时目录）：转换临时输出 `.mediaslim.<uuid>.tmp` 与根目录写/删探针保留在源文件旁，以保证同卷原子替换与权限校验。

Python 任务库：`jobs-python.db`。报告：`reports/<job>/manifest.{json,csv}`。源目录特征库：`file-fp.db`。试样缓存：`samples/<sampleId>/`（启动时清理，不写源目录）。

## 已知限制

- Windows 可执行包/签名尚未验收；仅 macOS arm64 在本地完成 PyInstaller 构建与启动冒烟，Windows 的 pywebview 原生窗口尚未验收（需 WebView2 运行时）。Linux 支持已移除。
- Windows 真机长路径、SMB 断线、文件占用、托盘/通知未验收；当前没有托盘或系统通知。
- 视频硬件编码已启用（Windows NVIDIA NVENC / macOS Apple VideoToolbox，仅 8-bit H.264/HEVC 4:2:0 SDR）；`community-hardware-v1` 质量映射与视频自适应阈值尚未完成跨设备矩阵标定，Windows NVIDIA 实机尚未验收；VFR、多视频流、附件/数据流、非 `mov_text` 字幕等安全跳过。
- 子目录特征提取会复用父目录 `file-fp.db` 的已通过特征；仍未与转换 lineage 回填联动。
- `quality-policy-v11` 视频自适应阈值/CRF 范围已在 720p 公开照片（高运动）、细文字/彩线、合成皮肤+痣、渐变+噪点与 testsrc2 语料上重新标定（见 `docs/QUALITY_POLICY_V11.md`），但仍未用大量真实相机/业务视频样本校准；自动指标模式要求 VMAF 与 SSIM 同时达标，更严格阈值会使部分高细节视频回退基线或低收益跳过。
