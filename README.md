# MediaSlim

[![Python CI](https://github.com/MonOcean/media-slim/actions/workflows/python.yml/badge.svg)](https://github.com/MonOcean/media-slim/actions/workflows/python.yml)
[![Release](https://github.com/MonOcean/media-slim/actions/workflows/release.yml/badge.svg)](https://github.com/MonOcean/media-slim/actions/workflows/release.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

[English](README_EN.md) | 简体中文

**本地图片 / 视频压缩工具。** 选一个目录，把图片压成 WebP、视频压成 HEVC MP4；逐文件校验，只在转换成功且复核通过后按所选策略清理源文件。完全在本机运行，不需要账号，不上传文件。

支持 Windows（x64）和 macOS（Apple Silicon）。

> **警告：不推荐使用视频重编码。** 视频重编码通常会消耗大量计算时间（长视频可能数小时），但往往没有显著的存储空间减少；请优先处理图片，或在确认源视频有明显压缩空间时再使用。

## 界面截图

### 新建任务与预检

![新建任务与预检](docs/images/ui-preflight.png)

### 试样对比

![试样对比](docs/images/ui-sample.png)

试样使用快速预览参数，显示体积与正式转换结果可能略有差异。

### 重复分析

![重复分析](docs/images/ui-duplicates.png)

## 压缩效果示例

以下使用仓库内置的 `tests/sample_media/` 合成示例图，按默认 `lossless`（视觉无损）预设并开启源质量自适应实际转换得到（macOS arm64 / libwebp 1.2.4 测量，不同版本输出可能略有差异）：

| 原图 | 格式 | 原体积 | 转换后 | 输出体积 | 节省 |
|---|---|---:|---|---:|---:|
| `demo-detail.jpg` | JPEG → WebP | 292,613 B（285.8 KB） | `demo-detail.webp` | 153,726 B（150.1 KB） | **47.5%** |
| `demo-soft.jpg` | JPEG → WebP | 141,515 B（138.2 KB） | `demo-soft.webp` | 74,792 B（73.0 KB） | **47.1%** |
| `demo-graphic.png` | PNG → 无损 WebP | 5,049 B（4.9 KB） | `demo-graphic.webp` | 694 B（0.7 KB） | **86.3%** |

每张对比图左列为**压缩前原图**、右列为**压缩后 WebP**；上排为整图，下排为中心区域 1:1 局部细节：

### demo-detail.jpg

![demo-detail.jpg 压缩前后对比](docs/images/before-after-demo-detail.jpg)

### demo-soft.jpg

![demo-soft.jpg 压缩前后对比](docs/images/before-after-demo-soft.jpg)

### demo-graphic.png

![demo-graphic.png 压缩前后对比](docs/images/before-after-demo-graphic.jpg)

JPEG 使用视觉无损 + 源质量自适应（如 quality 95 → 82），PNG 使用无损 WebP 并逐像素校验；示例为合成图，实际节省比例取决于图片内容与源压缩程度。复现：

```bash
mkdir -p /tmp/ms-demo-src
cp tests/sample_media/demo-detail.jpg tests/sample_media/demo-soft.jpg tests/sample_media/demo-graphic.png /tmp/ms-demo-src/
python3 -m mediaslim --data-dir /tmp/ms-demo-data convert /tmp/ms-demo-src \
  --mode image --cleanup keep --preset lossless --adaptive
```

Windows PowerShell：

```powershell
New-Item -ItemType Directory -Force "$env:TEMP\ms-demo-src" | Out-Null
Copy-Item tests\sample_media\demo-detail.jpg, tests\sample_media\demo-soft.jpg, tests\sample_media\demo-graphic.png "$env:TEMP\ms-demo-src"
python -m mediaslim --data-dir "$env:TEMP\ms-demo-data" convert "$env:TEMP\ms-demo-src" --mode image --cleanup keep --preset lossless --adaptive
```

## 愿景：视觉无损，少占空间

为收藏图片/视频的人省硬盘：在**人眼不易察觉画质损失**的前提下尽量减小体积，而不是一味追求最小体积。

- 默认 `lossless` 预设：WebP quality 95 / method 6，HEVC CRF 18 / x265 medium。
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
- 软件编码较慢（x265 medium / CRF 18 尤其明显）；硬件编码画质、HDR 元数据支持因显卡/驱动而异。
- 二次转码有代际损失：已经很好的源收益小，会被跳过。
- 兼容性仍不如 H.264，老设备或部分网页播放器可能无法直接播放。

> **开始前请读**：默认策略会在转换并校验成功后**永久删除源文件**，不经过系统回收站，无法撤销。也可以选择“转换结束后移入回收站”（移入同级 `分析目录-trash`，清空后仍不可恢复），或“仅转换，保留源文件”。第一次使用建议先选“仅转换，保留源文件”或先备份。

## 下载

[v0.7.7 Release](https://github.com/MonOcean/media-slim/releases/tag/v0.7.7)：

- `MediaSlim-0.7.7-windows-x64.zip`：Windows x64 便携包，内含 ffmpeg / ffprobe / no-WIC cwebp / ExifTool
- `MediaSlim-0.7.7-macos-arm64.zip`：macOS arm64 `.app`
- `SHA256SUMS`：以上资产的 SHA-256

Windows 包已内置所需外部工具；macOS 还需在系统中提供 `ffmpeg` / `ffprobe` / `cwebp` / `ExifTool`。

## 从源码运行（可选）

需要 Python 3.11+：

```bash
python3 -m pip install -e .
python3 -m mediaslim tools      # 检查外部工具
python3 -m mediaslim.gui        # 启动原生桌面窗口（安装后也可运行 mediaslim-gui）
python3 -m mediaslim ui         # 浏览器界面模式
```

外部工具要求：

- `ffmpeg` 与同目录的 `ffprobe`（需要 `libx265`，并能正常解码 10-bit HEVC）
- `cwebp`（Windows 必须使用 **no-WIC** 构建，否则 EXIF/XMP 会丢失）
- `ExifTool`（Windows 使用 `exiftool.exe`；Unix 可用 Perl 脚本 + `perl`）

工具查找顺序：`MEDIASLIM_TOOL_DIR` → 程序同目录的 `tools/` → `PATH`；也可用 `MEDIASLIM_FFMPEG`、`MEDIASLIM_FFPROBE`、`MEDIASLIM_CWEBP`、`MEDIASLIM_EXIFTOOL`、`MEDIASLIM_PERL` 指定路径。预检会实际执行 cwebp 元数据往返和 ffmpeg HDR10 10-bit HEVC 编解码自检。

## 使用界面

本地 UI 有四个页面：

| 页面 | 用途 |
|---|---|
| 新建任务 | 选目录、图片/视频模式、清理策略、质量预设；扫描并预检 |
| 当前任务 | 进度、已转换 / 已跳过 / 失败、实际释放空间、逐文件状态；暂停 / 继续 / 取消 |
| 历史 | 查看历史任务，重新打开；并行运行多个“待开始 / 已暂停”任务 |
| 重复分析 | 提取特征、按目录树只读分析完全重复与相似候选；跨目录相似内容聚合为“相似目录”，点击文件夹名称打开系统文件管理器 |

主流程只有三步：**选择目录 → 扫描并预检 → 开始转换**。预检会显示候选数量、预计空间、阻断原因和将要采用的清理策略。预检只在源目录创建并立即删除一个探测器文件，不会转换或删除媒体。

新建任务页提供**试样对比**：图片取源文件最大的 5 张，视频取最大的 1 个并按分辨率自适应随机抽取约 2–10 秒片段；目录很大时只在有界扫描范围内取样（最多约 4000 项 / 2 秒），避免遍历整个大目录；试样使用快速预览参数；只写入应用数据目录 `samples/` 缓存，不删除源文件、不占正式输出。可以拖动蓝色分割线左右对比、点击图片全屏缩放查看细节，并调整预设、quality/CRF、源质量自适应后把参数应用到任务表单。

预检会汇总 WebP 不兼容元数据字段（文件数、字段计数，详情可折叠）：默认允许丢弃这些字段并继续压缩；取消勾选则相关文件单独跳过，其余文件照常处理。

## 安全与清理

- 只有转换、元数据复核和提交都成功的文件才会进入清理流程；失败、跳过、低收益、元数据不匹配、目标已存在的文件都会保留原件。
- **最终输出永远不会被当作清理目标**。
- 同名视频（如 `clip.mp4`）会先把源文件改名为 `clip.orig.mp4`，新输出占用 `clip.mp4`，清理时只处理 `.orig` 备份。
- 默认清理策略直接删除源文件，不经过回收站，MediaSlim 无法撤销；`trash` 策略会把成功项原档移入同级 `分析目录-trash`（不立即释放空间，工具不自动清空）。
- 有失败项时其他成功项仍可能被清理，任务终态为 `PARTIAL`，并明确标示失败原件保留。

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
| `lossless`（视觉无损，默认） | 95 / `-m 6` | 18 / medium |
| `general`（一般） | 82 / `-m 4` | 24 / fast |
| `low_quality`（低质转化） | 75 / `-m 4` | 27 / fast |
| `custom` | 0–100 / `-m 4` | 0–51 / fast |

“无损”定义为视觉无损：原档已合理压缩且质量充足（JPEG 估算 quality ≥ 90、已是 HEVC/AV1/VP9、高码率 bppf ≥ 0.15）时继续转换收益较小，跳过并保留原档；PNG/BMP/TIFF 用 WebP 无损编码并逐字节校验像素；HDR/10-bit 色彩参数与音频流复制保留。选择非无损预设且清理策略会删除/移动原档时，界面与预检会显示风险提醒。

源质量自适应默认开启：源分辨率/体积/码率偏低时自动提高画质下限（图片 quality 下限 90/93，视频 CRF 上限 20/18）；`lossless` 预设的 JPEG 额外按源 JPEG 估算画质动态下调目标 quality（最高不超过源画质，视觉相对源无损，避免高质量重编码导致体积变大）；可关闭。最小节省比例默认 10%，可在高级选项中调整。图片逐字段校验 EXIF/GPS/XMP/ICC 等元数据；视频校验轨道、旋转、HDR、章节和容器标签。

高级选项还支持硬件编码（Windows NVIDIA RTX 30 系及以上 / macOS Apple M1 及以上），仅支持 8-bit H.264/HEVC 4:2:0 SDR 源；不支持的源会跳过并保留原文件。

## 命令行与数据

```bash
python3 -m mediaslim scan "D:\Photos" --mode image
python3 -m mediaslim prepare "D:\Photos" --mode image --cleanup keep
python3 -m mediaslim convert "D:\Photos" --mode image --cleanup after --concurrency 4
python3 -m mediaslim convert "D:\Photos" --mode image --cleanup trash --preset lossless
python3 -m mediaslim run-job <jobId>
python3 -m mediaslim run-jobs <jobId1> <jobId2> --parallel 2
python3 -m mediaslim metadata-policy <jobId> --allow
python3 -m mediaslim extract "D:\Photos" --mode both
python3 -m mediaslim duplicates "D:\Photos" --threshold 8 --out report
python3 -m mediaslim recover
python3 -m mediaslim retry-cleanup <jobId>
```

常用选项：`--concurrency N` 单任务文件并发（1–16；默认图片 8、视频 1）；`--min-saving-percent N` 最小节省比例（0–100，默认 10）；`--parallel N` 同时运行任务数；`--data-dir DIR` 覆盖数据目录；`--json` 机器可读输出。

数据与临时目录默认位于可执行文件同级目录：

- Windows：`<MediaSlim.exe 所在目录>\MediaSlimData\`
- macOS：`<MediaSlim.app 所在目录>/MediaSlimData/`

其中 `tmp/` 用于临时文件，`cache/` 用于界面缓存；显式传入的 `--data-dir` / `MEDIASLIM_DATA_DIR` 优先。任务数据库是 `jobs-python.db`，报告保存在 `reports/<jobId>/manifest.json` 和 `manifest.csv`。试样缓存位于数据目录 `samples/`，启动时清理。

## 许可证

本项目采用 [MIT License](LICENSE)。第三方组件（ffmpeg/x265、libwebp、ExifTool、SQLite、Flask、Pillow 等）的许可说明见 [THIRD_PARTY.md](THIRD_PARTY.md)。
