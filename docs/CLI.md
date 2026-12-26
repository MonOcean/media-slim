# 命令行（CLI）参考

普通用户可以使用 WPF 界面；命令行适合批量脚本、自动化或排查问题。**默认清理策略会删除已成功转换的源文件，且不经过回收站**，请先阅读 [README 的清理策略](../README.md#清理策略必读)。

## 如何运行

安装后的 `MediaSlim.Worker.exe`（与 `MediaSlim.exe` 同目录）可以直接运行；源码仓库里用 `dotnet run --project src/MediaSlim.Worker --`：

```bash
# 查看帮助与全部选项
MediaSlim.Worker.exe --help

# 查看工具版本，并做真实能力自检（cwebp 元数据往返 + ffmpeg 10-bit HEVC 编解码）
MediaSlim.Worker.exe tools --self-test
```

`dotnet run` 下的示例需要写成 `dotnet run --project src/MediaSlim.Worker -- <命令> ...`。源码运行需要自行准备 ffmpeg/no-WIC cwebp/ExifTool，环境变量见 [DEVELOPMENT.md](DEVELOPMENT.md#运行环境)。

## 常用工作流

```bash
# 只读扫描：显示候选 / 跳过原因、源质量档位和有效参数
MediaSlim.Worker.exe scan "D:\Photos" --mode image --json

# 预检 → READY；不开始任何转换
MediaSlim.Worker.exe prepare "D:\Photos" --mode image --cleanup after
MediaSlim.Worker.exe run-job <jobId>

# 一条命令创建 + 预检 + 执行；预检不通过返回 4 且不开始
MediaSlim.Worker.exe convert "D:\Photos" --mode image --cleanup keep

# 单任务文件并发（1–16，默认 2）
MediaSlim.Worker.exe convert "D:\Photos" --mode image --concurrency 4

# 多任务并行：每个 job 有自己的 JobStore / JobRunner / job 锁
MediaSlim.Worker.exe run-jobs <jobId1> <jobId2> <jobId3> --parallel 2 --json

# 安全暂停 / 继续 / 取消；PARTIAL 任务可重试清理（不重编码）
MediaSlim.Worker.exe pause <jobId>
MediaSlim.Worker.exe resume <jobId>
MediaSlim.Worker.exe cancel <jobId>
MediaSlim.Worker.exe retry-cleanup <jobId>

# 崩溃后只做 journal 对账（不会自动开始新的 F8）
MediaSlim.Worker.exe recover

# 独立特征提取（写 <root>\file-fp.db）与只读重复分析
MediaSlim.Worker.exe extract "D:\Photos" --mode both
MediaSlim.Worker.exe duplicates "D:\Photos" --threshold 8 --out report\
```

`run-jobs` 会清除所列任务之前的 PauseRequested（等同于逐个显式 resume）；`--parallel` 只限制同时在跑的任务数，每个 job 的文件并发使用创建时冻结的 `concurrency`。

## 选项

| 选项 | 说明 |
|---|---|
| `--preset recommended\|high\|smaller` | 质量预设，默认 `recommended` |
| `--baseline N` / `--quality N` / `--crf N` | 覆盖图片 quality 或视频 CRF 基线 |
| `--adaptive true\|false` | 源质量自适应（默认开启） |
| `--extract true\|false` | 转换时顺带提取源文件特征（默认开启） |
| `--cleanup after\|oncommit\|keep` | `after` 转换结束后统一清理（默认）；`oncommit` 每个文件成功后立即入队清理；`keep` 只转换并保留源文件 |
| `--concurrency N` | 单任务内并发处理文件数（1–16，默认 2） |
| `--parallel N` | `run-jobs` 同时运行的任务数（1–16，默认 2） |
| `--data-dir <dir>` | 本地任务库 / 日志 / 报告目录（默认 `%LOCALAPPDATA%\MediaSlim`） |
| `--json` | 机器可读输出 |

退出码：`0` 完成；`1` 部分完成 / 失败；`2` 用法错误；`3` 已取消或预检被阻止；`4` 预检失败；`5` 运行错误。`prepare` / `convert` 的预检 JSON 中包含逐文件的候选、档位与有效参数。

## 查询与诊断命令

```bash
MediaSlim.Worker.exe jobs --json
MediaSlim.Worker.exe status <jobId> --json
MediaSlim.Worker.exe show <jobId> --json
MediaSlim.Worker.exe items <jobId> --json
MediaSlim.Worker.exe report <jobId> --out <dir>
```

- `status` 的预检 JSON 里有 `probeSucceeded` / `probeMessage` 与阻断原因，适合排查“预检无法写入”。
- 完整报错（阶段、路径、HRESULT）会同时写入任务记录；日志位于 `<data-dir>\logs\worker-*.log`。
- 报告位于 `<data-dir>\reports\<jobId>\manifest.json` 与 `manifest.csv`。

## 工具环境变量

`MEDIASLIM_TOOL_DIR`（目录内按名称找） / `<App 目录>\tools` / `PATH` 是工具查找顺序；也可用 `MEDIASLIM_FFMPEG`、`MEDIASLIM_FFPROBE`、`MEDIASLIM_CWEBP`、`MEDIASLIM_EXIFTOOL`、`MEDIASLIM_PERL` 指定完整路径。完整说明见 [DEVELOPMENT.md](DEVELOPMENT.md#运行环境)。

Windows 必须使用 **no-WIC** 构建的 cwebp，以及能正常解码 10-bit HDR HEVC 的 ffmpeg。预检的 `tools --self-test` 会实际检测这两项，版本号正确并不足够。工具固定来源与 SHA-256 见 [toolchain.lock.json](../toolchain.lock.json)。
