# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## 项目概要

MediaSlim 是 Python 3.11+ 的本地图片 / 视频压缩工具：图片转 WebP，视频转 HEVC MP4，逐文件校验元数据后按清理策略删除源文件。仅支持 Windows 和 macOS（Linux 支持已移除），系统差异封装在 `mediaslim/platforms/`。

先读 `AGENTS.md`（安全底线）、`docs/ARCHITECTURE.md`（运行流程）与 `docs/DEVELOPMENT.md`。

## 常用命令

```bash
python3 -m pip install -e .              # 安装开发依赖（pytest 可选: pip install -e ".[dev]"）
python3 -m mediaslim tools               # 检查 ffmpeg/ffprobe/cwebp/ExifTool 及真能力自检
python3 -m pytest tests -q               # 全部测试
python3 -m pytest tests/test_recovery.py -q                     # 单文件
python3 -m pytest tests/test_recovery.py::test_cleanup_journal_with_existing_target_never_deletes_it -q  # 单个测试
python3 -m mediaslim.gui                 # pywebview 原生客户端窗口（不打开浏览器；安装后也可运行 mediaslim-gui）
python3 -m mediaslim ui                  # 浏览器界面模式（开发/排查；127.0.0.1:8765）
python3 scripts/build_python_app.py      # PyInstaller 打包（需先 pip install pyinstaller；不能交叉编译）
git diff --check                         # 提交前检查
```

外部工具查找顺序：`MEDIASLIM_TOOL_DIR` → 程序同目录 `tools/` → `.tools/bin` → `PATH`。单个工具可用环境变量覆盖：`MEDIASLIM_FFMPEG`、`MEDIASLIM_FFPROBE`、`MEDIASLIM_CWEBP`、`MEDIASLIM_EXIFTOOL`、`MEDIASLIM_PERL`、`MEDIASLIM_DATA_DIR`。缺少外部工具时相关测试自动跳过；绝不要通过跳过或削弱测试来“修绿”。

CLI 主要子命令：`tools`、`scan`、`prepare`、`convert`、`run-job`、`run-jobs`、`retry-cleanup`、`jobs`、`status`、`metadata-policy`、`recover`、`extract`、`duplicates`、`ui`。`prepare`/`convert` 支持 `--allow-metadata-loss`，`metadata-policy <jobId> --allow/--deny` 在预检阶段设置许可；`--data-dir` 覆盖数据目录，`--json` 输出机器可读结果。

## 架构要点

- **纯领域层 `mediaslim/core/`**：无 UI / 外部进程依赖。`quality.py` 实现 `quality-policy-v11`（lossless/general/low_quality/custom 预设、阈值、有效 quality/CRF、视频自适应目标阈值/候选范围、可配置低收益门槛默认 10%；v10 起视频纯函数有效 CRF 保持预设基线，不再按像素/bppf 档位封顶；v11 重标定视频阈值/范围并要求自动模式 VMAF+SSIM 双指标达标）；`path_policy.py` 计算路径角色、清理目标与同级 `A-trash` 回收站路径；`state_machine.py` 定义终态；`metadata_compare.py` 逐字段比对元数据。
- **文件系统端口 `ports.py` + `platforms/`**：引擎只依赖 `Filesystem` 协议；Windows / macOS 适配器（共享 POSIX 基类）处理隐藏属性、大小写、Unicode、reparse/symlink 等差异；不支持平台直接拒绝。
- **引擎 `engine.py`**：`create_and_prepare` 扫描 + 源目录写删探针 + 工具能力自检 + 质量/元数据基线 + WebP 不兼容元数据预扫；视频 `lossless`/`general` 且开启源质量自适应时，预检通过 `video_quality.select_video_target` 对源视频抽段试编码 + 主/第二指标（自动模式下 VMAF 与 SSIM 同时达标；VMAF/SSIM 输入顺序为失真在前、参考在后）选择目标 CRF / 硬件原生参数（预估低收益直接 `SKIPPED LOW_GAIN`，失败回退基线），结果持久化到 `effective_params_json` 与预检 `video_quality_selections`；full-range（`pc`/`yuvj`）源编码/预览/参考片段使用 `scale=in_range=full:out_range=full` 保持电平与 `color_range` 一致；`low_quality`/`custom`/adaptive off 不做选择。`run_job` 获取跨进程 job 锁后，以有界线程池处理 `QUEUED` item。每个文件独占 F0–F8 全流程（预检、编码、校验、提交、清理）。提交前写 F5 `commit` journal，删除前写 F8 `cleanup` journal。图片使用线程安全的 `ExifToolPool` 常驻会话，源/输出摘要、元数据与 probe/解码校验做文件内并行；`probe_video` 默认合并为单次 ffprobe 调用，若首帧不是主视频流（如音频流在前的文件）再回退一次 `-select_streams v:0` 取主视频首帧 side data，保持 HDR mastering/CLL 字段等价。
- **任务库 `store.py`**：SQLite `jobs-python.db`（jobs / items / attempts / metadata_checks / journal），WAL + `busy_timeout`，**每线程连接**；绝不可让多个线程共享同一连接并发访问。`jobs.allow_metadata_loss` 与 `metadata_checks.ignored_fields_json` 由启动时增量迁移添加。
- **试样 `sample.py`**：图片取最大 5 张、视频取最大 1 个的自适应 2–10 秒片段（图片使用快速预览参数，视频沿用正式任务解析后的 x265 preset），输出只写应用数据目录 `samples/<id>/` 缓存；不创建 job/item/journal/proof，不写源目录；视频 `lossless`/`general` 自适应在试样片段上复用同一选择器（较小预算，软件同 x265 preset / 硬件原生参数，自动模式 VMAF+SSIM 双指标；full-range 源保持 full range），视频对比帧按解码帧序号配对抽取，展示选择原因、主/第二指标与回退/低收益提示。
- **锁与并发**：每个 job 有独立 OS 文件锁（`filelock.py`），同一 job 只能有一个调度器。`--concurrency N` 是单任务内文件并发（1–16；默认图片 8、视频 1）；`run-jobs --parallel N` 同时运行多个独立任务。暂停在文件边界生效；取消会中止正在编码/校验的视频子进程（丢弃临时文件、标记 CANCELLED、保留源文件），等待在途任务到安全边界后判定终态；取消永不触发新的清理。
- **恢复 `recovery.py`**：启动/显式 `recover` 时对账 F5 / F8 journal。`CLEANING` 但目标仍存在 → 回到 `COMMITTED`；目标已删且输出仍在 → 补记 `CLEANED` 且 `released_bytes` 只记一次；目标仍存在时恢复永不自动删除；`COMMITTING` 无 journal → `FAILED COMMIT_UNKNOWN` 保留现场；`ENCODING`/`VERIFYING` 无 journal → 清临时文件并重新排队。
- **特征库 `features.py`**：源目录 `file-fp.db`（SQLite rollback journal）。`extract` 写入 MD5 / pHash（图片 64-bit DCT；视频 5 代表帧）；`duplicates` 只读分析，缺失库不隐式创建，必须排除同 lineage、待对账行，绝不提供删除入口。
- **入口与 UI**：`cli.py` 是命令行入口；`web/server.py` 是本地 Flask UI/API（新建任务 / 当前任务 / 历史 / 重复分析 / 试样对比与预检许可），`gui.py` / `launcher_gui.py` 用 pywebview 打开原生窗口加载该 UI（不用系统浏览器，前端优先调用 pywebview 文件夹对话框）。

## 不可违反的安全规则

这些规则有专门测试覆盖，修改 `engine.py` / `recovery.py` / `path_policy.py` / `metadata_compare.py` 时必须逐条确认：

1. 只有 F8 的 `_cleanup_file` 可删除源文件（或按 `trash` 策略移入同级 `分析目录-trash`）；目标必须是重新计算出的 `cleanupTargetPath`，且绝不等于 `finalOutputPath`。同名视频只处理 `.orig` 备份，其他只处理原 `originalPath`；回收站目标冲突绝不覆盖。
2. F4/F5/F6 全部成功前不得入清理队列；F8 删除前必须重新验证 metadata proof、输出与清理目标摘要、源大小/mtime、路径角色与 symlink/reparse 属性。不得用“当前文件未变”替代快照验证。
3. 元数据缺失 / 被改写 / 无法验证是失败而非警告；唯一例外是预扫已列出且任务级 `allow_metadata_loss=1` 明确许可的 WebP 不支持字段（IPTC/Photoshop/File:Comment），此时才可按预扫字段集合忽略并记入 `metadata_checks.ignored_fields_json` 与报告。预扫未列出的字段、其他 required 字段缺失/改写、源快照变化仍须失败/跳过。不得新增静默 strip、`-map_metadata -1`、放宽 `MetadataComparer` 或把 missing field 当 OK。未许可的 `METADATA_UNSUPPORTED` → `SKIPPED`；F4 才发现 → `FAILED`，均不提交、不清理。
4. 低收益门槛默认可调为 10%（任务级 `jobs.min_saving_ratio`，可在 UI/CLI/API 设置）；`lossless`/`general` 视频源质量自适应按 VMAF/SSIM 视觉阈值选择满足阈值且体积最小的最高 CRF / 最低硬件质量参数（选中后不得为通过低收益门槛再下调）；图片自适应只能提高画质，不得为过阈值降低已计算的有效 quality（唯一例外：`lossless` 预设 JPEG 开启自适应时按内容块细节能量保守查表 `LOSSLESS_DETAIL_TABLE` 下调目标 quality 以实现视觉相对源无损，该下调不得用于通过低收益门槛）；`low_quality`/`custom` 严格保持用户参数，不被档位规则抬高质量。
5. 默认清理策略保留；开始按钮文案必须随策略变化（“开始转换并清理” / “开始转换（保留源文件）”）。
6. 不覆盖已有目标 / `.orig`，不自动加序号；临时输出只能叫 `.mediaslim.<uuid>.tmp`，永不成为正式输出。
7. 跳过 / 失败 / 取消时不删除源；`released_bytes` 只在 F8 成功落账后计且只计一次；崩溃恢复不自动发起新的 F8。
8. 特征库只读分析不得建库 / 补算 / 改媒体；同 lineage 的源/输出配对与待对账行必须排除。
9. 并发不改变单文件安全条件；不绕过 job 锁，不共享 SQLite 连接。

## 编辑约定

- 中文文档与 UI 字符串；Python 使用类型标注；除现有 Flask / Pillow / pywebview 与测试依赖外尽量不加包。
- 修改 `quality-policy-v11` 常量、预设或阈值时必须同步更新 `docs/QUALITY_POLICY_V11.md`、相关测试与策略版本。
- 新增安全路径必须有测试；测试只使用 `tempfile` 临时目录与合成样本，不触碰真实媒体目录，不提交 `.tools/`、`.work/`、`artifacts/`、`*.db` 或任何密钥/个人路径。
- 不创建未获许可的简化实现或用模拟数据绕过问题；遇到难以修复的问题应汇报而非降级健壮性。
- 不无依据声称已知未完成项（Windows/macOS 签名/安装包、Windows 真机 SMB/长路径/占用验收、硬件编码跨设备矩阵标定/Windows NVIDIA 实机验收、真实样本阈值标定、lineage 回填、托盘/通知、视频关键帧缩略图）已完成。
