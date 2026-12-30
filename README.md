# MediaSlim

[English](README_EN.md) | 简体中文

**本地图片 / 视频压缩工具（Python 3.11+）。** 选一个目录，把图片压成 WebP、视频压成 HEVC MP4；逐文件校验，只在转换成功且复核通过后按所选策略清理源文件。完全在本机运行，不需要账号，不上传文件。

支持 Windows 和 macOS（仅 Windows x64 / macOS arm64）；两端的属性、路径、大小写与 Unicode 差异收在独立适配层里。Linux 支持已移除。

> **警告：不推荐使用视频重编码。** 视频重编码通常会消耗大量计算时间（长视频可能数小时），但往往没有显著的存储空间减少；请优先处理图片，或在确认源视频有明显压缩空间时再使用。

## 愿景：视觉无损，少占空间

为收藏图片/视频的人省硬盘：在**人眼不易察觉画质损失**的前提下尽量减小体积，而不是一味追求最小体积。

- 默认 `lossless` 预设：WebP quality 95 / method 6，HEVC CRF 18 / x265 slow。
- 原档已合理压缩且质量足够的源（JPEG 估算 quality ≥ 90、HEVC/AV1/VP9、码率充足 bppf ≥ 0.15）继续转换收益较小，跳过并保留原档。
- PNG/BMP/TIFF 用 WebP 无损编码，并逐字节校验解码像素。
- 视频保留 HDR / 10-bit 色彩信息和音频流（流复制并校验 profile/码率）。
- 视觉无损不是数学无损：默认最小节省 10%（可调），收益不足不提交；JPEG XL 等数据无损重压缩未内置。

## 为什么选 WebP 和 H.265

### 图片：WebP

- 同质量通常比 JPEG 小 25–35%，也明显小于 PNG；一套格式覆盖照片、透明图和截图。
- 浏览器、手机和桌面系统支持广；libwebp 免费开源，工具链成熟。
- 压缩率不如 AVIF/JPEG XL 极致，但兼容性和编码速度更均衡，适合“压完直接能用”。

### 视频：H.265 / HEVC

- 同质量通常比 H.264 省约 30–50% 码率，10-bit / HDR 支持成熟。
- 手机、电视、显卡硬解和本地播放器普及度高；x265 免费开源、参数可控。
- 压缩率不如 AV1 / VVC，但兼容性和工具链更稳定，输出 MP4/hvc1 通用性更好（也优于 VP9 的本地播放兼容性）。

## 已知劣势

### WebP

- 元数据支持有限：IPTC、Photoshop IRB、部分注释字段无法保留；未获许可时相关文件会跳过。
- 有损 WebP 固定使用 4:2:0 色度抽样，文字边缘、高对比线条可能发糊；高质量段相对 JPEG 的体积优势会缩小。
- 部分专业编辑、印刷流程、老软件和旧设备仍不如 JPEG/PNG 兼容。

### H.265 / HEVC

- 专利授权复杂，部分系统/浏览器/播放器依赖硬件解码或额外 HEVC 扩展（如 Windows 的 HEVC 视频扩展）。
- 软件编码慢（x265 slow/CRF 18 尤其明显）；硬件编码画质、HDR 元数据支持因显卡/驱动而异。
- 二次转码有代际损失：已经很好的源收益小，会被跳过。
- 兼容性仍不如 H.264，老设备或部分网页播放器可能无法直接播放。

> **开始前请读**：默认策略会在转换并校验成功后**永久删除源文件**，不经过系统回收站，无法撤销。也可以选择“转换结束后移入回收站”（移入同级 `分析目录-trash`，清空后仍不可恢复），或“仅转换，保留源文件”。第一次使用建议先选“仅转换，保留源文件”或先备份。

## 当前状态

- **版本 0.7.7**：核心规则、SQLite 任务库、扫描/预检、图片 WebP / 视频 HEVC 转换、元数据复核、清理、journal 恢复、重复分析、报告、CLI 与本地 Web UI。
- 支持 Python **3.11+**；需要 ffmpeg / ffprobe / cwebp / ExifTool。
- 本机 macOS arm64 已用 PyInstaller 构建并实跑 `.app`；Windows 需在对应系统构建，尚未签名/公证。

## 下载

[v0.7.7 Release](https://github.com/MonOcean/media-slim/releases/tag/v0.7.7)：

- `MediaSlim-0.7.7-windows-x64.zip`：Windows x64 便携包，内含校验过的 ffmpeg / ffprobe / no-WIC cwebp / ExifTool
- `MediaSlim-0.7.7-macos-arm64.zip`：macOS arm64 `.app`
- `SHA256SUMS`：以上资产的 SHA-256

macOS 还需在系统中提供 ffmpeg / ffprobe / cwebp / ExifTool（Windows 包已内置）。

## 从源码运行

```bash
# 1. 安装 Python 依赖
python3 -m pip install -e .

# 2. 确认外部工具可用
python3 -m mediaslim tools

# 3. 启动原生客户端窗口（pywebview，不打开浏览器）
python3 -m mediaslim.gui
# （安装后也可直接运行 mediaslim-gui；Windows 若没有 python3 命令请用 python）

# 开发/排查时仍可使用浏览器界面
python3 -m mediaslim ui
```

界面顶部与页脚会显示当前版本号。更新源码后若版本号未变化，请在仓库目录重新执行 `python3 -m pip install -e .` 并重启程序（不要继续运行旧的打包产物）。

`python3 -m mediaslim.gui`（或安装后的 `mediaslim-gui`）使用 pywebview 打开独立桌面窗口，不再唤起系统浏览器；需要平台 WebView 运行时（macOS 内置 WKWebView，Windows 需 WebView2）。`mediaslim ui` 保留为浏览器模式/开发入口，界面地址是 `http://127.0.0.1:8765/`；端口被占用时会自动顺延。`--no-browser` 不自动打开浏览器，`--port` 可指定端口。

外部工具要求：

- `ffmpeg` 与同目录的 `ffprobe`（需要 `libx265`，并能正常解码 10-bit HEVC）
- `cwebp`（Windows 必须使用 **no-WIC** 构建，否则 EXIF/XMP 会丢失）
- `ExifTool`（Windows 使用 `exiftool.exe`；Unix 可用 Perl 脚本 + `perl`）

工具查找顺序：`MEDIASLIM_TOOL_DIR` → 程序同目录的 `tools/` → 项目开发目录 `.tools/bin` → `PATH`。也可以分别用 `MEDIASLIM_FFMPEG`、`MEDIASLIM_FFPROBE`、`MEDIASLIM_CWEBP`、`MEDIASLIM_EXIFTOOL`、`MEDIASLIM_PERL` 指定完整路径。预检会实际执行 cwebp 元数据往返和 ffmpeg HDR10 10-bit HEVC 编解码自检。

## 构建独立应用

```bash
python3 -m pip install pyinstaller
python3 scripts/build_python_app.py              # 无控制台窗口的目录式桌面应用（默认）
python3 scripts/build_python_app.py --console    # 保留终端日志，便于诊断
python3 scripts/build_python_app.py --onefile    # 单文件（启动时解压到系统临时目录，不推荐）
```

输出在 `artifacts/<平台>-<架构>/`：macOS 是 `MediaSlim.app`，Windows 是 `MediaSlim/` 目录（内含 `MediaSlim.exe`）。默认使用 onedir 目录包，启动时不会向系统临时目录解压运行文件。构建必须在本机进行，PyInstaller 不能交叉编译。独立应用会在启动时打开本地界面，所有任务库、日志、缓存与临时文件都写入可执行文件同级目录的 `MediaSlimData/`，不写系统数据目录或系统临时目录。Windows/macOS 的代码签名、公证与安装包尚未完成。

## 使用界面

本地 UI 有四个页面：

| 页面 | 用途 |
|---|---|
| 新建任务 | 选目录、图片/视频模式、清理策略、质量预设；扫描并预检 |
| 当前任务 | 进度、已转换 / 已跳过 / 失败、实际释放空间、逐文件状态；暂停 / 继续 / 取消 |
| 历史 | 查看历史任务，重新打开；并行运行多个“待开始 / 已暂停”任务 |
| 重复分析 | 提取特征（默认 8 并发）、按目录树只读分析完全重复与相似候选；跨目录相似内容聚合为“相似目录”，点击文件夹名称打开系统文件管理器 |

主流程只有三步：**选择目录 → 扫描并预检 → 开始转换**。预检会显示候选数量、预计空间、阻断原因和将要采用的清理策略。预检只在源目录创建并立即删除一个探测器文件，不会转换或删除媒体。

新建任务页提供**试样对比**：图片取源文件最大的 5 张，视频取最大的 1 个并按分辨率自适应随机抽取约 2–10 秒片段；目录很大时只在有界扫描范围内取样（最多约 4000 项 / 2 秒），避免遍历整个大目录；试样使用快速预览参数；只写入应用数据目录 `samples/` 缓存，不删除源文件、不占正式输出。可以拖动蓝色分割线左右对比、点击图片全屏缩放查看细节，并调整预设、quality/CRF、源质量自适应后把参数应用到任务表单。

预检会汇总 WebP 不兼容元数据字段（文件数、字段计数，详情可折叠）：**默认勾选允许丢弃这些字段并继续压缩**（被忽略字段写入 `metadata_checks` 与报告）；取消勾选则相关文件单独跳过，其余文件照常处理。

## 安全规则

- 只有清理步骤（F8）会删除源文件；**最终输出永远不是清理目标**。
- 只有转换、元数据复核、提交都成功的文件才能进入清理队列。
- 失败、跳过、低收益、元数据不匹配、目标已存在的文件都会保留原件。
- 预检列出 WebP 无法保留的字段并默认允许覆盖；取消许可后这些文件单独跳过。其他必需元数据仍严格校验，被忽略字段记录在报告与 `metadata_checks`。
- 默认清理策略直接删除源文件，不经过回收站，MediaSlim 无法撤销；`trash` 策略会把成功项原档移入同级 `分析目录-trash`（不立即释放空间，工具不自动清空）。
- 有失败项时其他成功项仍可能被清理，任务终态为 `PARTIAL`，并明确标示失败原件保留。
- 同名视频（`clip.mp4`）会先把源文件改名为 `clip.orig.mp4`，新输出占用 `clip.mp4`，清理时只删除 `.orig` 备份。
- 每个 job 有跨进程独占锁；同一 job 不会被两个 worker 同时处理。

四种清理策略：

| 策略 | 行为 |
|---|---|
| 转换结束后统一清理（默认） | 所有转换结束后，才逐个复核并清理成功项（删除） |
| 成功后立即清理 | 每个文件校验并提交成功后立即进入清理队列（删除） |
| 转换结束后移入回收站 | 成功项原档移入同级 `分析目录-trash`，保持相对路径；冲突不覆盖并保留原档；不立即释放空间 |
| 仅转换，保留源文件 | 不删除任何源文件 |

## 质量预设

| 预设 | 图片 quality / cwebp | 视频 CRF / x265 preset |
|---|---:|---|
| `lossless`（视觉无损，默认） | 95 / `-m 6` | 18 / slow |
| `general`（一般） | 82 / `-m 4` | 24 / medium |
| `low_quality`（低质转化） | 75 / `-m 4` | 27 / medium |
| `custom` | 0–100 / `-m 4` | 0–51 / medium |

“无损”定义为视觉无损：原档已合理压缩且质量充足（JPEG 估算 quality ≥ 90、已是 HEVC/AV1/VP9、高码率 bppf ≥ 0.15）时继续转换收益较小，跳过并保留原档；PNG/BMP/TIFF 用 WebP 无损编码并逐字节校验像素；HDR/10-bit 色彩参数与音频流复制保留。选择非无损预设且清理策略会删除/移动原档时，界面与预检会显示风险提醒。源质量自适应默认开启：源分辨率/体积/码率偏低时自动提高画质下限（图片 quality 下限 90/93，视频 CRF 上限 20/18）；`lossless` 预设的 JPEG 额外按源 JPEG 估算画质动态下调目标 quality（最高不超过源画质，视觉相对源无损，避免高质量重编码导致体积变大）；可关闭；详见 `docs/QUALITY_POLICY_V6.md`。最小节省比例默认 10%，可在高级选项中调整。图片逐字段校验 EXIF/GPS/XMP/ICC 等元数据；视频校验轨道、旋转、HDR、章节和容器标签。

## 命令行与数据

```bash
python3 -m mediaslim scan "D:\Photos" --mode image
python3 -m mediaslim prepare "D:\Photos" --mode image --cleanup keep
python3 -m mediaslim prepare "D:\Photos" --mode image --allow-metadata-loss
python3 -m mediaslim metadata-policy <jobId> --allow
python3 -m mediaslim metadata-policy <jobId> --deny
python3 -m mediaslim run-job <jobId>
python3 -m mediaslim convert "D:\Photos" --mode image --cleanup after --concurrency 4
python3 -m mediaslim convert "D:\Photos" --mode image --cleanup trash --preset lossless
python3 -m mediaslim run-jobs <jobId1> <jobId2> --parallel 2
python3 -m mediaslim extract "D:\Photos" --mode both
python3 -m mediaslim duplicates "D:\Photos" --threshold 8 --out report
python3 -m mediaslim recover
python3 -m mediaslim retry-cleanup <jobId>
```

- `--concurrency N`：单任务文件并发（1–16；默认图片 8、视频 1）
- `--min-saving-percent N`：最小节省比例（0–100，默认 10）
- `--parallel N`：`run-jobs` 同时运行的任务数（1–16，默认 2）
- `--data-dir DIR`：覆盖数据目录
- `--json`：机器可读输出

数据与临时目录默认位于可执行文件同级目录：

- Windows：`<MediaSlim.exe 所在目录>\MediaSlimData\`
- macOS：`<MediaSlim.app 所在目录>/MediaSlimData/`

其中 `tmp/` 用于程序、外部工具自检与子进程的临时文件，`cache/` 用于 WebView 缓存；显式传入的 `--data-dir` / `MEDIASLIM_DATA_DIR` 优先。转换过程中与源文件同目录创建的 `.mediaslim.<uuid>.tmp` 和根目录写/删探针仍保留在源文件旁，这是同卷原子替换和权限校验的安全要求，不属于系统临时目录。

任务数据库是 `jobs-python.db`，报告保存在 `reports/<jobId>/manifest.json` 和 `manifest.csv`。源目录的特征库是 `file-fp.db`（只在特征提取时写入；重复分析只读）。试样缓存位于数据目录 `samples/`，启动时清理，不写源目录。

## 测试与开发

仓库内置合成测试素材：`tests/sample_media/`（JPEG/PNG，可直接作为预检、试样对比或重复分析的测试目录）；发布包中对应 `sample-media/`。

```bash
python3 -m pytest tests -q
```

当前 Python 测试覆盖核心策略、路径/状态规则、元数据比对、文件系统适配器、SQLite 任务库、扫描预检、转换/清理、暂停恢复、journal 恢复、重复分析、工具自检、Web API、试样模式、元数据预扫许可与 pywebview 客户端入口，全量测试。测试只用系统临时目录与合成样本。

### CI / 发布

- `.github/workflows/python.yml`：push、PR、手动触发时在 Windows 运行测试；通过 pinned no-WIC 工具包执行真实转换测试。
- `.github/workflows/macos.yml`：GitHub macOS runner 容量不足时使用的手动 macOS arm64 测试工作流。
- `.github/workflows/release.yml`：推送 `v*` tag 后先跑完整验证，再构建 Windows x64 的 PyInstaller 资产，上传 GitHub Release 与 `SHA256SUMS`。macOS arm64 包由本机 macOS 构建后附加到同一 Release。
- Windows 发布包内含已校验的 ffmpeg / ffprobe / no-WIC cwebp / ExifTool；macOS 需要系统安装这些外部工具。

## 已知限制

- Windows 的独立构建、pywebview 原生窗口与安装包尚未验收；macOS arm64 已在本机构建验证。
- 子目录特征提取会复用父目录 `file-fp.db` 的已通过特征；但仍未与转换 lineage 回填联动。
- 硬件加速（高级选项）支持 Windows NVIDIA RTX 30 系及以上（NVENC/NVDEC）与 macOS Apple M1 及以上（VideoToolbox），采用社区经验基线映射 `community-hardware-v1`（尚未做真实设备矩阵标定），仅支持 8-bit H.264/HEVC 4:2:0 SDR 源；HDR/10-bit/其他编码等直接跳过并保留源文件，硬件模式固定并发 1；VFR、多视频流、附件/数据流、非 `mov_text` 字幕等会安全跳过。
- Windows 真机验证、长路径、SMB 断线、托盘/通知等跨平台场景仍需补充。
- `quality-policy-v6` 的阈值与 lossless 跳过线（JPEG 估算 quality 90、视频 bppf 0.15）仍是最初经验值，未用大量真实设备样本校准。

## 许可证

本仓库代码采用 [MIT License](LICENSE)。ffmpeg/x265、libwebp、ExifTool、SQLite、Flask、Pillow 等第三方组件有各自许可证，详见 [THIRD_PARTY.md](THIRD_PARTY.md)。
