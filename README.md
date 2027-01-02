# MediaSlim

[![Python CI](https://github.com/MonOcean/media-slim/actions/workflows/python.yml/badge.svg)](https://github.com/MonOcean/media-slim/actions/workflows/python.yml)
[![Release](https://github.com/MonOcean/media-slim/actions/workflows/release.yml/badge.svg)](https://github.com/MonOcean/media-slim/actions/workflows/release.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

[English](README_EN.md) | 简体中文

**本地图片 / 视频压缩与重复内容分析工具。** 支持 Windows（x64）和 macOS（Apple Silicon），完全在本机运行，无需账号，不上传文件。

## 愿景

**保证质量，减少存储。**

## 软件功能

- 通过自适应参数，将 JPG/PNG 等图片转换为 WebP，实现视觉无损的情况下减少存储；
- 通过局部敏感 hash 对资源进行去重；
- 将视频转换为 HEVC（H.265）MP4，保留 HDR / 10-bit 色彩信息与音频流；
- 逐文件校验转换结果、像素与元数据，只对校验通过的文件按所选策略处理原档；
- 支持试样对比、任务暂停 / 继续 / 取消、历史任务与中断后的安全恢复。

> **警告：不推荐使用视频重编码。** 视频重编码通常会消耗大量计算时间（长视频可能数小时），但往往没有显著的存储空间减少；请优先处理图片，或在确认源视频有明显压缩空间时再使用。

## 界面截图

![新建任务与预检](docs/images/ui-preflight.png)

## 压缩效果示例

以下使用仓库内置的 `tests/sample_media/` 合成示例图，按默认 `lossless`（视觉无损）预设并开启源质量自适应实际转换得到（macOS arm64 / libwebp 1.2.4 / quality-policy-v10 测量，图片路径与 v9 相同，不同版本输出可能略有差异）：

| 原图 | 格式 | 原体积 | 转换后 | 输出体积 | 节省 |
|---|---|---:|---|---:|---:|
| `demo-detail.jpg` | JPEG → WebP | 292,613 B（285.8 KB） | `demo-detail.webp` | 200,672 B（196.0 KB） | **31.4%** |
| `demo-soft.jpg` | JPEG → WebP | 141,515 B（138.2 KB） | `demo-soft.webp` | 123,682 B（120.8 KB） | **12.6%** |
| `demo-graphic.png` | PNG → 无损 WebP | 5,049 B（4.9 KB） | `demo-graphic.webp` | 694 B（0.7 KB） | **86.3%** |

下方为 `demo-detail.jpg` 的左右对比（左：压缩前原图，右：压缩后 WebP；上排整图，下排中心区域 1:1 局部细节）：

![demo-detail.jpg 压缩前后对比](docs/images/before-after-demo-detail.jpg)

PNG 使用无损 WebP 并逐像素校验；示例为合成图，实际节省比例取决于图片内容、分辨率与源压缩程度。复现：

```bash
mkdir -p /tmp/ms-demo-src
cp tests/sample_media/demo-detail.jpg tests/sample_media/demo-soft.jpg tests/sample_media/demo-graphic.png /tmp/ms-demo-src/
python3 -m mediaslim --data-dir /tmp/ms-demo-data convert /tmp/ms-demo-src \
  --mode image --cleanup keep --preset lossless --adaptive
```

## 使用界面

本地 UI 有四个页面：

| 页面 | 用途 |
|---|---|
| 新建任务 | 选目录、图片/视频模式、清理策略、质量预设；扫描并预检 |
| 当前任务 | 进度、已转换 / 已跳过 / 失败、实际释放空间、逐文件状态；暂停 / 继续 / 取消 |
| 历史 | 查看历史任务，重新打开；并行运行多个“待开始 / 已暂停”任务 |
| 重复分析 | 提取特征、按目录树只读分析完全重复与相似候选；跨目录相似内容聚合为“相似目录”，点击文件夹名称打开系统文件管理器 |

主流程只有三步：**选择目录 → 扫描并预检 → 开始转换**。预检会显示候选数量、预计空间、阻断原因和将要采用的清理策略；扫描与视频试编码期间可点击“取消预检”中止（任务标记为已取消，不产生输出、清理记录或删除源）。预检只在源目录创建并立即删除一个探测器文件，不会转换或删除媒体。

新建任务页提供**试样对比**：图片取源文件最大的 5 张，视频取最大的 1 个并按分辨率自适应随机抽取约 2–10 秒片段；目录很大时只在有界扫描范围内取样（最多约 4000 项 / 2 秒），避免遍历整个大目录；图片试样使用快速预览参数，视频试样沿用正式任务的 x265 preset（同一有效 CRF/选择预算）；只写入应用数据目录 `samples/` 缓存，不删除源文件、不占正式输出。可以拖动蓝色分割线左右对比、点击图片全屏缩放查看细节，并调整预设、quality/CRF、源质量自适应后把参数应用到任务表单。

预检会汇总 WebP 不兼容元数据字段（文件数、字段计数，详情可折叠）：默认允许丢弃这些字段并继续压缩；取消勾选则相关文件单独跳过，其余文件照常处理。

## 安全与清理

> **开始前请读**：默认策略会在转换并校验成功后**永久删除源文件**，不经过系统回收站，无法撤销。也可以选择“转换结束后移入回收站”（移入同级 `分析目录-trash`，清空后仍不可恢复），或“仅转换，保留源文件”。第一次使用建议先选“仅转换，保留源文件”或先备份。
>
> **杀毒软件提示**：转换完成后批量清理原档（删除或批量移入回收站）可能被部分杀毒 / 终端安全软件误判为勒索软件行为，导致进程被拦截或在清理阶段强制终止。如出现此情况，请将 MediaSlim 程序目录、数据目录 `MediaSlimData` 以及待清理的源目录加入杀毒软件信任 / 白名单，或先使用“仅转换，保留源文件”策略。清理阶段会记录日志到 `MediaSlimData/logs/mediaslim.log`，被中断时可根据最后日志定位已处理文件。

- 只有转换、元数据复核和提交都成功的文件才会进入清理流程；失败、跳过、低收益、元数据不匹配、目标已存在的文件都会保留原件。
- **最终输出永远不会被当作清理目标。**
- 同名视频（如 `clip.mp4`）会先把源文件改名为 `clip.orig.mp4`，新输出占用 `clip.mp4`，清理时只处理 `.orig` 备份。
- 默认清理策略直接删除源文件，不经过回收站，MediaSlim 无法撤销；`trash` 策略会把成功项原档移入同级 `分析目录-trash`（不立即释放空间，工具不自动清空）。
- 有失败项时其他成功项仍可能被清理，任务终态为 `PARTIAL`，并明确标示失败原件保留。
- 批量删除/移入回收站的行为可能被杀毒软件误判；遇到清理阶段被终止时，请将程序、数据目录和源目录加入信任/白名单，参考 `MediaSlimData/logs/mediaslim.log` 定位中断位置。

四种清理策略：

| 策略 | 行为 |
|---|---|
| 转换结束后统一清理（默认） | 所有转换结束后，才逐个复核并清理成功项（删除） |
| 成功后立即清理 | 每个文件校验并提交成功后立即进入清理队列（删除） |
| 转换结束后移入回收站 | 成功项原档移入同级 `分析目录-trash`，保持相对路径；冲突不覆盖并保留原档；不立即释放空间 |
| 仅转换，保留源文件 | 不删除任何源文件 |

## 质量预设

| 预设 | 图片 quality / cwebp | 视频基线 CRF / 默认 x265 preset |
|---|---:|---:|
| `lossless`（视觉无损，默认） | 95 / `-m 6` | 18 / medium |
| `general`（一般） | 82 / `-m 4` | 24 / fast |
| `low_quality`（低质转化） | 75 / `-m 4` | 27 / fast |
| `custom` | 0–100 / `-m 4` | 0–51 / fast |

“无损”定义为视觉无损：视频原档已是 HEVC/AV1/VP9 或码率充足（bppf ≥ 0.15）时继续转换收益较小，跳过并保留原档；JPEG 由内容细节查表确定目标 quality，再由最小节省门槛决定是否提交；PNG/BMP/TIFF 用 WebP 无损编码并逐字节校验像素；HDR/10-bit 色彩参数与音频流复制保留。选择非无损预设且清理策略会删除/移动原档时，界面与预检会显示风险提醒。

源质量自适应默认开启：图片在源分辨率/体积/码率偏低时自动提高画质下限（quality 下限 90/93），`lossless` 预设的 JPEG 使用基于内容细节能量的保守质量查表，在保住视觉细节的前提下节省空间；视频在 `lossless` / `general` 预设下按视频流时长对当前源视频抽短片段做实际试编码，自动指标模式同时用 VMAF 与 SSIM 校验（避免高运动/细纹理场景 VMAF 饱和漏检细节），在视觉阈值内选择体积最小的最高 CRF / 最低硬件质量参数（`lossless`：VMAF 96/94 且 SSIM 0.992/0.990、CRF 16–24；`general`：VMAF 95/93 且 SSIM 0.988/0.985、CRF 18–28），预估整片节省明显低于 10% 门槛（预留 5 个百分点估算误差余量，默认门槛下即预估低于 5%）时在预检阶段提前跳过并保留源文件，接近门槛时继续整片编码并按真实体积判定；VMAF 不可用或运行期计算失败时自动切换 SSIM，试编码失败/超时/不支持指标时回退预设基线，不让任务失败。编码、预览与参考片段对 full-range（`pc`/`yuvj`）源显式保持 full range 电平与 `color_range` 元数据一致，避免播放色阶偏移。`low_quality` / `custom` 与关闭自适应时严格按基线固定，不做试编码选择。图片自适应关闭时保持基线 95，视频保持预设基线。最小节省比例默认 10%，可在高级选项中调整。图片逐字段校验 EXIF/GPS/XMP/ICC 等元数据；视频校验轨道、旋转、HDR、章节和容器标签。

高级选项还支持硬件编码（Windows NVIDIA RTX 30 系及以上 / macOS Apple M1 及以上），仅支持 8-bit H.264/HEVC 4:2:0 SDR 源；不支持的源会跳过并保留原文件。硬件编码的源质量自适应同样使用真实硬件后端与最终编码一致的原生参数（NVENC `cq` / VideoToolbox `q:v`）做抽段试编码，选中参数直接用于最终整片编码。

## QA

### 为什么选 WebP 和 H.265？

**图片：WebP**

- 同质量通常比 JPEG 小 25–35%，也明显小于 PNG；一套格式覆盖照片、透明图和截图。
- 浏览器、手机和桌面系统支持广；libwebp 免费开源，工具链成熟。
- 压缩率不如 AVIF/JPEG XL 极致，但兼容性和编码速度更均衡，适合“压完直接能用”。

**视频：H.265 / HEVC**

- 同质量通常比 H.264 省约 30–50% 码率，10-bit / HDR 支持成熟。
- 手机、电视、显卡硬解和本地播放器普及度高；x265 免费开源、参数可控。
- 压缩率不如 AV1 / VVC，但兼容性和工具链更稳定，输出 MP4/hvc1 通用性更好（也优于 VP9 的本地播放兼容性）。

### 已知劣势有哪些？

**WebP**

- 元数据支持有限：IPTC、Photoshop IRB、部分注释字段无法保留；未获许可时相关文件会跳过。
- 有损 WebP 固定使用 4:2:0 色度抽样，文字边缘、高对比线条可能发糊；高质量段相对 JPEG 的体积优势会缩小。
- 部分专业编辑、印刷流程、老软件和旧设备仍不如 JPEG/PNG 兼容。

**H.265 / HEVC**

- 专利授权复杂，部分系统/浏览器/播放器依赖硬件解码或额外 HEVC 扩展（如 Windows 的 HEVC 视频扩展）。
- 软件编码较慢（x265 medium / CRF 18 尤其明显）；硬件编码画质、HDR 元数据支持因显卡/驱动而异。
- 二次转码有代际损失：已经很好的源收益小，会被跳过。
- 兼容性仍不如 H.264，老设备或部分网页播放器可能无法直接播放。

## 下载

[v1.0.1 Release](https://github.com/MonOcean/media-slim/releases/tag/v1.0.1)：

- `MediaSlim-1.0.1-windows-x64.zip`：Windows x64 便携包，内含 ffmpeg / ffprobe / no-WIC cwebp / ExifTool
- `MediaSlim-1.0.1-macos-arm64.zip`：macOS arm64 `.app`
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
