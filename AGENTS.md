# AGENTS.md — 给代码代理 / 贡献者的约束

本仓库实现 MediaSlim（Python 3.11+，包在 `mediaslim/`，测试在 `tests/`）。先读 [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md) 与 [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)，再改代码。

## 不可放宽的安全底线

1. 只有 F8 可以删除源文件（trash 模式下为移入同级 `分析目录-trash`）。清理目标必须是 `cleanupTargetPath`，且绝不等于 `finalOutputPath`。同名视频只处理 `.orig` 备份；其他只处理原 `originalPath`。不覆盖回收站已有文件。
2. F4、F5、F6 全部成功之前不得入清理队列；F8 前必须再验证输出摘要、`metadata_checks.passed`、清理目标摘要和 journal 路径角色。不要用“同路径的当前文件”或“源没变”替代快照验证。
3. 元数据缺失 / 被改写 / 无法验证是失败，不是警告。唯一例外：预扫时已检测到并在预检中列出的 WebP 容器不支持字段（IPTC/Photoshop/File:Comment），且任务级 `allow_metadata_loss=1` 明确许可时，才可按该字段集合忽略；必须把被忽略字段写入 `metadata_checks.ignored_fields_json` 与报告。预扫未列出的字段、其他 required 字段缺失/改写、源快照变化仍必须失败或跳过，都不得提交、不清理。不要新增 silently strip、`-map_metadata -1`、放宽 `MetadataComparer` 或把 missing field 当作 OK 的捷径。未许可的 `METADATA_UNSUPPORTED` → `SKIPPED`；F4 才发现 → `FAILED`，都不提交、不清理。运行中不再要求用户审批。
4. 低收益阈值默认 10%，按任务保存在 `jobs.min_saving_ratio` 且可调；`lossless`/`general` 视频源质量自适应在自动指标模式下按 VMAF 与 SSIM 双阈值选择同时满足阈值且体积最小的最高 CRF / 最低硬件质量参数（VMAF/SSIM 输入顺序必须失真在前、参考在后；full-range 源必须保持 full range 电平与元数据一致），选中后不得为达到节省阈值再降低已确定质量；图片自适应只能提高画质；不要为达到节省阈值降低已计算的有效 quality / CRF（唯一例外：`lossless` 预设 JPEG 开启自适应时可按内容块细节能量保守查表 `LOSSLESS_DETAIL_TABLE` 下调目标 quality 以实现视觉相对源无损，不得用于通过低收益门槛）；`low_quality`/`custom` 严格保持用户参数，不被档位规则抬高质量。
5. 默认清理策略必须保留；开始按钮文案必须随策略变化：“开始转换并清理” / “开始转换（保留源文件）”。
6. 不覆盖已有目标 / `.orig`，不自动加序号；临时输出只能叫 `.mediaslim.<uuid>.tmp`，永不成为正式输出。
7. 跳过 / 失败 / 取消时不删除源；实际释放字节只在 F8 成功落账后计且只计一次。崩溃恢复不能自动开始新的 F8。
8. 特征库只读分析不得建库 / 补算 / 改媒体；同 lineage 的源 / 输出配对与待对账行必须排除。
9. 并发不改变单文件安全条件：每个文件仍独占 F0–F8；调度器只能从持久化队列选取，并发批次也必须等待在途任务到安全边界后才判定暂停/取消/终态（取消可中止视频编码/校验子进程以尽快到达该边界，但不得在提交后回滚，也不得触发新清理）。同一 job 只能有一个调度器（job 文件锁）。不要绕过 job 锁或用“共享一个 SqliteConnection”并发访问；`JobStore` 依赖每线程连接 + WAL/busy_timeout。

## 代码地图

- `mediaslim/core/`：`quality-policy-v11`（预设表、视觉无损跳过规则、视频自适应目标阈值/候选范围）、路径角色与排除名、回收站路径、状态机、元数据比对。
- `mediaslim/video_quality.py`：视频源质量自适应模块（抽段、试编码参数构造、VMAF/SSIM 解析、体积估算、`select_video_target` 搜索）；由预检/试样调用，不读写任务库、不改源文件。
- `mediaslim/ports.py` + `platforms/`：`Filesystem` 端口与 Windows / macOS 适配（Linux 已移除）。
- `mediaslim/engine.py`：扫描预检（视频源质量自适应试编码选择与预检 `LOW_GAIN` 跳过）、F0–F8、暂停/取消/继续、并发。
- `mediaslim/recovery.py`：journal 对账（F5 / F8 / 临时文件）。
- `mediaslim/features.py`：MD5、pHash、`file-fp.db` 特征库、只读重复分析。
- `mediaslim/sample.py`：图片 top5 / 单视频自适应 2–10 秒试样对比，只写应用数据目录 `samples/` 缓存。
- `mediaslim/tool_selftests.py`：cwebp EXIF/XMP、ffmpeg 10-bit HDR HEVC 真能力自检。
- `mediaslim/web/`：本地 Flask UI；`mediaslim/gui.py`：pywebview 原生窗口客户端入口。
- `tests/`：核心、适配、引擎、恢复、特征、Web API、试样、客户端与工具自检。

## 开发命令

```bash
python3 -m pip install -e .
python3 -m mediaslim tools
python3 -m pytest tests -q
python3 scripts/build_python_app.py     # 需要 PyInstaller
```

并发入口：`--concurrency N`（单任务文件并发，1–16；默认图片 8、视频 1）、`run-jobs <id>... --parallel N`（多任务并行）。`CONCURRENCY` 使用 job 持久化值；不要让它与同一 job 的第二调度器并行。

工具环境变量：`MEDIASLIM_FFMPEG`、`MEDIASLIM_FFPROBE`、`MEDIASLIM_CWEBP`、`MEDIASLIM_EXIFTOOL`、`MEDIASLIM_PERL`、`MEDIASLIM_TOOL_DIR`、`MEDIASLIM_DATA_DIR`。CI 使用 Ubuntu + `ffmpeg webp libimage-exiftool-perl`。

## 编辑约定

- 中文文档与 UI 字符串；Python 使用类型标注；除现有 Flask / Pillow / pywebview 与测试依赖外尽量不加包。
- 不要把 `.tools/`、`.work/`、`bin/`、`obj/`、`build/`、`*.egg-info/`、`*.db`、测试临时目录或真实媒体提交到仓库。
- 不要提交任何密钥、token、个人路径、真实用户名 / 邮箱或私有样本。测试路径必须是 `tempfile` 临时目录。
- 提交前运行全部测试与 `git diff --check`；不要削弱或跳过失败测试来“修绿”。新增安全路径必须有测试。
- 不改变 `quality-policy-v11` 常量、预设或阈值而不同时更新 `docs/QUALITY_POLICY_V11.md` 与测试、策略版本。
- 不执行涉及用户真实媒体目录的清理命令；验证使用临时合成样本。

## 已知未完成（不要无依据声称已完成）

Windows/macOS 可执行包与签名/安装包、Windows 真机 SMB / 长路径 / 文件占用验收、硬件编码跨设备矩阵标定/Windows NVIDIA 实机验收、真实样本质量阈值标定、特征 lineage 回填、托盘 / 系统通知、视频关键帧缩略图。
