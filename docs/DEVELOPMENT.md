# 开发、测试与构建

面向使用者的说明见 [README](../README.md)。安全不变量见 [AGENTS](../AGENTS.md) 与 [ARCHITECTURE](ARCHITECTURE.md)（该架构文档的 .NET 文件映射是旧实现；规则本身仍适用于 Python 主实现）。

当前主实现：**Python 0.3.0**（Python 3.11+）。旧的 .NET/WPF 0.2.x 实现暂时保留在 `src/` 与 `tests/MediaSlim.Tests/` 中，作为迁移对照，不再作为主实现继续开发。

## Python 代码地图

| 模块 | 职责 |
|---|---|
| `python/mediaslim/core/` | 质量策略 v1、路径/清理目标规则、状态机、元数据比对、数据模型 |
| `python/mediaslim/ports.py` | `Filesystem` 端口协议 |
| `python/mediaslim/platforms/` | Windows / macOS / POSIX 文件系统适配 |
| `python/mediaslim/store.py` | SQLite 任务库（WAL、FULL 同步、每线程连接） |
| `python/mediaslim/scanner.py` | 扫描、魔数嗅探、排除规则 |
| `python/mediaslim/probe.py` | 源目录写/删探针 |
| `python/mediaslim/engine.py` | 预检、图片/视频转换、提交、清理、暂停/取消/多任务 |
| `python/mediaslim/recovery.py` | journal 对账与崩溃恢复 |
| `python/mediaslim/report.py` | `manifest.json` / `manifest.csv` |
| `python/mediaslim/tool_selftests.py` | cwebp 元数据、ffmpeg 10-bit HDR 真能力自检 |
| `python/mediaslim/features.py` | `file-fp.db` 特征提取、只读重复分析、导出 |
| `python/mediaslim/filelock.py` | 跨进程 job 锁 |
| `python/mediaslim/cli.py` | 命令行入口 |
| `python/mediaslim/web/` | 本地 Flask UI（新建任务 / 当前任务 / 历史 / 重复分析） |
| `python/mediaslim/gui.py` | 独立应用入口 |
| `python/tests/` | Python 核心、适配、引擎、Web、恢复、工具自检、重复分析测试 |

## 本地开发环境

要求 Python 3.11+；运行转换需要外部工具：`ffmpeg`/`ffprobe`（libx265 + 10-bit 解码）、no-WIC `cwebp`、`ExifTool`。

```bash
python3 -m pip install -e .
python3 -m mediaslim tools
python3 -m pytest python/tests -q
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
- **适配**：`Filesystem` 端口、Windows/macOS/POSIX 的隐藏/大小写/路径语义、探针失败阶段
- **引擎**：图片与视频转换、低收益跳过、元数据不支持跳过、目标冲突、源变更、三种清理策略、报告、暂停/继续
- **恢复**：F5 提交 intent、F8 清理 intent、目标仍在时永不自动删除、补记只记一次
- **并发**：单任务并发、多任务 `run-jobs`、job 锁
- **特征与重复**：增量提取、MD5 精确组、pHash 图片候选、代表帧视频候选、lineage 与待对账过滤
- **Web/CLI**：bootstrap、prepare 不走写入、API 与界面流程（Playwright 手动冒烟）
- **工具自检**：cwebp EXIF/XMP 往返、ffmpeg HDR10 HEVC 编解码

## 构建独立应用

```bash
python3 -m pip install pyinstaller
python3 scripts/build_python_app.py
```

默认输出无控制台的桌面应用：macOS `.app`、Windows `.exe`、Linux 可执行文件，位于 `artifacts/python/<平台>-<架构>/`。`--console` 用于诊断构建。PyInstaller 不能交叉编译；每个平台必须在对应系统构建。签名、公证、安装程序与三平台 CI 尚未完成。

## 数据位置

- Windows：`%LOCALAPPDATA%\MediaSlim\`
- macOS：`~/Library/Application Support/MediaSlim/`
- Linux：`$XDG_DATA_HOME/MediaSlim/` 或 `~/.local/share/MediaSlim/`
- `--data-dir` / `MEDIASLIM_DATA_DIR` 可覆盖；显式覆盖不可写时不会静默换目录。

Python 任务库：`jobs-python.db`。报告：`reports/<job>/manifest.{json,csv}`。源目录特征库：`file-fp.db`。

## 已知限制

- 三平台可执行包尚未全部构建/签名；仅 macOS arm64 在本地完成 PyInstaller 构建与启动冒烟。
- Windows 真机长路径、SMB 断线、文件占用、托盘/通知未验收；当前没有托盘或系统通知。
- 视频硬件编码未启用；VFR、多视频流、附件/数据流、非 `mov_text` 字幕等安全跳过。
- 子目录特征提取会复用父目录 `file-fp.db` 的已通过特征；仍未与转换 lineage 回填联动。
- `quality-policy-v1` 阈值尚未用大量真实相机样本校准。
