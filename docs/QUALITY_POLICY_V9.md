# quality-policy-v9

实现：`mediaslim/core/quality.py`；测试：`tests/test_quality_policy.py` 与集成测试。

版本字符串 `quality-policy-v9`（v9 在 v8 基础上新增：图片 `lossless` 预设 JPEG 且开启源质量自适应时，改为基于图像内容块细节能量的保守经验查表选择目标 WebP quality，并取消估算 JPEG quality ≥ 90 的硬跳过；表由 184 张公开/合成原图、1152 个采样点标定（含高分辨率、4:4:4/4:2:2、文字/UI、灰度扫描、噪点和平滑图补充样本），取视觉对等目标 q 的 95 分位；其他预设、v7 下限、v8 源画质上限纯函数路径、软件 x265 质量档、阈值、低收益规则与硬件映射 `community-hardware-v1` 保持不变）

## 图片

输入信号：文件大小（字节）、宽 / 高、是否 JPEG（有损）。`longEdge = max(width, height)`，`bpp = fileSizeBytes * 8 / (width * height)`。

条件使用**严格小于**，任一满足即命中；先判 `very_low`，否则再判 `low`。

| 档位 | JPEG 文件 | 长边 | JPEG bpp | 有效 quality 下限 |
|---|---|---:|---:|---:|
| `very_low` | `< 0.5 MiB` | `< 1280 px` | `< 0.25` | `>= 93` |
| `low` | `< 1 MiB` | `< 1920 px` | `< 0.5` | `>= 90` |
| `normal` | 不满足上述任何条件 | | | 使用基线 |

PNG / BMP / TIFF 等无损图**不用文件大小 / bpp 推画质**，只用分辨率信号。例：2000×2000、1 KiB 的 PNG 仍是 `normal`；1600×1200 的 PNG 是 `low`；1279×800 的 PNG 是 `very_low`。

有效值：启用源质量自适应且为 `lossless` 预设的 JPEG 时，使用保守经验查表：`LOSSLESS_DETAIL_TABLE = ((1, 98), (10, 93), (50, 93), (150, 92), (500, 88), (inf, 85))`，输入为 JPEG 经 Pillow draft 解码并 thumbnail 到长边 ≤1024px 后的 16×16 块高频能量 75 分位 `source_detail_p75`（Pillow-only 计算，结果记入 `EffectiveQuality.source_detail_p75`；特征计算失败时回退 95）；`effective = max(max(1, 基线 - 20), table_q)`。该表取代旧的源估算 quality 上限与档位下限启发式（档位下限仍用于其他档位/其他预设）；若特征计算失败按 0 分保守取 98。`source_quality_bound` 为 null。查表目标仍需满足低收益门槛，不达标则跳过并保留源；自适应关闭时保持基线 95。未提供 detail 评分的纯函数调用仍保留 v8 源画质上限路径：`sourceCap = max(min(100, 源JPEG估算quality + 15), max(1, 基线 - 20))`，`effective = min(档位结果, sourceCap)`。`normal` 使用基线；基线已经高于下限时保持基线。自适应关闭时只用基线（`TierBound=null`、`source_quality_bound=null` 且报告说明不生效）。源 quality 估算未知时保持基线。

## 视频

输入信号：宽、高、旋转、平均帧率、视频流码率、容器总码率。

- 宽度 / 高度按**显示方向**交换（旋转 ±90/270 时互换）；`pixels = displayWidth * displayHeight`。
- `bppf = 视频流平均 bit/s / (pixels * 平均帧率)`。
- 判定顺序：像素阈值先命中；然后码率阈值；`very_low` 优先于 `low`。任一条件满足即可。

| 档位 | 显示方向像素数 | bppf（视频流码率） | 有效 CRF 上限 |
|---|---|---:|---:|
| `very_low` | `< 921,600` | `< 0.03` | `<= 18` |
| `low` | `< 2,073,600` | `< 0.06` | `<= 20` |
| `normal` | 不满足上述 | | 使用基线 |

有效值：`min(基线 CRF, 档位上限)`；CRF 越低画质越高。`normal` 使用基线；基线本来更高质量（更小 CRF）时不变；自适应关闭时只用基线。

### 视频码率的来源顺序

1. `ffprobe` 视频流的 `bit_rate` → `BitrateSource.Stream`。
2. 视频流没有 `bit_rate` 时，用 `ffprobe -show_packets` 采样视频包 `size` 求平均码率 → `BitrateSource.PacketEstimate`；采样开头与中间两段，总采样时长上限 60 秒（短视频读取全部），标记 “估算 / approximate”。
3. 仍无法得到视频流码率时，使用**文件总码率**作为视频码率的**上界** → `BitrateSource.TotalUpperBound`。总码率包含音频、字幕、封装开销：
   - 总码率 `bppf < 0.03` 可判 `very_low`；
   - `< 0.06` 可判至少 `low`；
   - 高于阈值也不能证明视频流足够 → **不能判 normal**，保守 `low`，`approximate=true` 并记录 `TOTAL_BITRATE_UPPER_BOUND`；
   - 若完全没有可用码率 / 帧率（无法计算 bppf），像素不触发时也保守 `low` + `approx`。
4. 估算的包码率可证明 `normal`（若像素与 bppf 均过阈值），但仍标 `approximate=true`。

### 例

- 1920×1080、30 fps、视频流 20 Mbps：pixels=2,073,600（不小于阈值），bppf≈0.32 → `normal`。
- 1920×1080、30 fps、码率 1,866,239 bit/s：bppf≈0.02999998 → `very_low`；1,866,240 正好 0.03 → `low`。
- 1920×1080、30 fps、总码率 50 Mbps（无视频流估计）→ `low`（`approximate`，不能判 `normal`）。
- 1280×720 的 5 Mbps / 25 fps SDR H.264 → 像素 = 921,600 不 `< 921600`，但 `< 2,073,600` → `low`，有效 CRF 上限 20。
- 1279×720 → 像素 920,880 → `very_low`，CRF 上限 18。

## 基线预设

| 预设 | 图片 quality / cwebp | 视频 CRF / 默认 x265 preset |
|---|---|---|
| lossless（视觉无损，默认） | 95 / `-m 6` | 18 / medium |
| general（一般） | 82 / `-m 4` | 24 / fast |
| low_quality（低质转化） | 75 / `-m 4` | 27 / fast |
| custom | 用户输入（0–100）/ `-m 4` | 用户输入（0–51） / fast |

旧预设 `recommended` / `high` / `smaller` 已移除；新任务/试样只接受上表四个名称。

### 视频 x265 编码速度（任务级可选）

- 高级选项 / API `x265_preset` / CLI `--x265-preset` 可选 `auto`（默认）或 `veryslow`、`slower`、`slow`、`medium`、`fast`、`faster`、`veryfast`、`superfast`、`ultrafast`。
- `auto` 按质量预设解析：`lossless` → `medium`，其他预设 → `fast`。创建任务时解析并冻结写入 `jobs.x265_preset`，预检与报告记录实际值。
- 该选项只作用于正式视频转换；试样对比仍使用快速预览参数（`ultrafast`）。
- 修改 x265 preset 不改变有效 CRF / quality 或低收益阈值，只改变编码速度与同等画质下的体积（更快 preset 体积略增）。
- 旧任务迁移（v4 之前数据库）保持原默认映射：`lossless` → `slow`，其他 → `medium`，不会因升级改变行为。
`custom` 需要显式 baseline；`baseline_for` 不再为未知名称回退到默认值。

### 硬件编码质量映射（community-hardware-v1，社区经验基线）

硬件编码（高级选项“视频编码方式：硬件加速”，支持 Windows NVIDIA RTX 30 系及以上 / macOS Apple M1 及以上）不使用 x265 CRF，而是按有效 CRF 目标映射到硬件编码器参数。映射来源于公开社区经验，**未完成真实设备矩阵标定**，因此标记为 provisional / 社区基线；软件 x265 路径不受影响。

- **standard 映射**（general / low_quality / custom 等，按有效 CRF）：
  - NVENC：`CQ = clamp(19, 51, 有效 CRF + 3)`（社区经验中 CQ 通常比 x265 CRF 高约 2–4 点接近同质量/体积）；
  - VideoToolbox：`q:v = clamp(45, 75, 82 - 有效 CRF)`（社区起点 50–65；`-q:v` 越高画质越好）。
- **lossless 映射**（有效 CRF <= 18，包含 lossless 预设 CRF 18 与自适应上限 18）：在 standard 基础上略微提高质量，兼顾体积收益：
  - NVENC：`CQ = clamp(19, 51, 有效 CRF + 2)`（如 CRF 18 → CQ 20，standard 为 21；不越过 CQ 19 社区质量平台下限）；
  - VideoToolbox：`q:v = clamp(45, 75, 82 - 有效 CRF + 4)`（如 CRF 18 → `q:v` 68，standard 为 64）。

| 有效 CRF | NVENC standard / lossless | VideoToolbox standard / lossless |
|---:|---:|---:|
| 18 | 21 / **20** | 64 / **68** |
| 20 | 23 / - | 62 / - |
| 24 | 27 / - | 58 / - |
| 27 | 30 / - | 55 / - |

- 编码参数：NVENC 使用 `hevc_nvenc -profile:v main -preset p7 -tune uhq（不支持时 hq）-rc vbr -cq <值> -b:v 0 -pix_fmt yuv420p`；VideoToolbox 使用 `hevc_videotoolbox -profile:v main -q:v <值> -b:v 0 -allow_sw 0 -realtime 0 -prio_speed 0 -pix_fmt yuv420p`。
- 硬件模式仅接受 H.264 / HEVC、8-bit 4:2:0 SDR 源；HDR（HDR10 / HLG / mastering display / CLL）、Dolby Vision、10-bit SDR、非 4:2:0 与其他源编码直接 `SKIPPED` 并保留源文件（`HARDWARE_HDR_UNSUPPORTED` / `HARDWARE_UNSUPPORTED_FORMAT`），用户可单独建立软件任务处理。
- 硬件编码模式强制单任务并发 1；输出校验继续使用软件解码；元数据逐字段校验、低收益门槛、F0–F8 清理安全规则不变；硬件不可用或失败不回退软件编码。
- 实际编码器、参数与映射版本记录在 attempts / 预检 / 报告（`video_encoder`、`hardware_backend`、`hardware_gpu`、`hardware_quality_mapping`）中。后续如获得足量实机数据，可提升映射版本并在此记录差异。

### 视觉无损（lossless）规则

- 图片 JPEG：不再按 `quantization` 量化表估算 quality ≥ 90 直接跳过（v9 移除 `LOSSLESS_SKIP_JPEG_QUALITY` 与图片 `SOURCE_ALREADY_GOOD` 预检规则）；自适应开启时由细节查表给出目标 quality 并编码，实际输出体积与最小节省门槛决定提交/跳过；自适应关闭时使用基线 95。
- 图片 PNG / BMP / TIFF：`cwebp -lossless -z 9` 输出无损 WebP；提交前 Pillow 解码源与输出并逐字节比较像素，不一致 → `FAILED / OUTPUT_MISMATCH`。仅支持 8 位模式 `1/L/LA/P/PA/RGB/RGBA`；16 位、CMYK 等 → `SKIPPED / LOSSLESS_UNSUPPORTED`。
- 视频：源编码为 `hevc` / `av1` / `vp9` → `SKIPPED / ALREADY_EFFICIENT`；视频流码率（`STREAM` / `PACKET_ESTIMATE`，不能是容器总码率上界）`bppf >= 0.15` 表示原档码率与质量已充足、继续转换收益较小 → `SKIPPED / SOURCE_ALREADY_GOOD`（保留源档）。
- 视频色彩：源位深 > 8（含 10-bit SDR 与 HDR）输出 `yuv420p10le`；HDR10 参数、色彩标记、mastering display / CLL 校验保持不变。无损预设下源非 4:2:0 或位深 > 10 → `SKIPPED / LOSSLESS_UNSUPPORTED`。
- 视频音频/字幕：继续流复制；`compare_videos` 增加音频 `profile` 与 `bit_rate`（源存在时输出必须存在且误差 ≤1%）比对。
- 非无损预设（general / low_quality / custom）不跳过已优质源；预检会把非无损预设 + 清理删除/回收站的风险写入 warnings 与 `preset_risk_warning`。
- `LOSSLESS_DETAIL_TABLE` 来自 184 张公开/合成样本（1152 个采样点）的 q95 分位标定，仍需用真实业务样本持续校准；`LOSSLESS_SKIP_VIDEO_BPPF = 0.15` 为初始经验常量。

图片方法：`lossless` 用 `libwebp -m 6`（无损图源用 `-lossless -z 9`），其他预设用 `-m 4`；不缩放、不锐化。视频源位深 > 8（HDR 或 10-bit SDR）输出 `yuv420p10le`，否则 8-bit；不缩放；`faststart`、`hvc1`。

## lossless JPEG 细节查表标定（v9）

- 标定数据：184 张原图（110 张 Picsum/Unsplash 公开照片、15 张 Wikimedia 原图、16 张 12MP 级 Picsum 高分辨率照片、3 张 GitHub 公开测试图、2 张 Kodak、2 张仓库示例、高分辨率/文字 UI/彩色细线/灰度文档/噪点/纹理/平滑渐变等合成图），每张生成 q=60/70/80/90/95/99（补充高分辨率/合成集部分取 60/80/95/99）受控 JPEG，共 1152 个源样本（含代表图的 4:4:4/4:2:2 变体）。
- 视觉对等指标：灰度 SSIM ≥ 0.985；细节块（16×16 高频 Laplacian/高斯残差，取能量最高约 10% 且 ≥1 的块）对称能量保留中位数 ≥ 0.97 且 P10 ≥ 0.90；细细节不足时退化为 SSIM + 平均绝对误差 ≤1.5。
- 对每个源二分搜索满足视觉对等的最小 WebP q（上限 98），按 `blk_p75`（16×16 块高频能量 75 分位）分桶取 95 分位作为保守表值：≤1→98、1–10→93、10–50→93、50–150→92、150–500→88、>500→85。在 184 张原图 / 1152 个样本上回测（与生产特征实现一致）：低于目标 q 比例约 2.4%，补充高分辨率/合成集 0%，平均目标 q 约 91.6（保守）；留一图片交叉验证低于目标比例约 4%。
- 局限：公开照片多数原图本身为 q75 服务端 JPEG；高分辨率稀疏细节图（如 24MP 测试图）会保守落在 98 并可能因输出≥源被跳过；4:4:4/4:2:2 源转 WebP 有损 4:2:0 的色度损失未纳入亮度查表，需后续补充样本/策略。

## 预检空间估算（分段经验模型，未标定）

`SpaceEstimator` 为预检提供粗略的输出体积区间（低/中/高），用于展示“预计可省”与磁盘峰值检查；不是转换承诺，常量位于 `mediaslim/core/quality.py`，后续需用真实样本标定。

- 图片按格式与质量分段：
  - JPEG 始终转有损 WebP：以源 JPEG 估算 quality（未知按 80）为基准，`ratio = 0.72 * 2^((目标quality - 源quality)/18)`，clamp 0.02–2.0；低质量源转到高 quality 时可能预测输出大于源。
  - PNG/BMP/TIFF 且在 `lossless` 预设：无损 WebP 系数 PNG=0.72、TIFF=0.45、BMP=0.12。
  - PNG/BMP/TIFF 其他预设：有损 WebP 以 q82 基准 PNG=0.25，按 `2^((quality-82)/18)` 缩放，TIFF 乘 0.9、BMP 乘 0.18。
  - 区间：中值为点估计，低 = 0.70×、高 = 1.35×（clamp 后）。
- 视频分段：
  - 音频/字幕/封装等流复制部分不缩小：`passthrough_bytes` 优先按 `(total_bitrate - video_bitrate) / total_bitrate × source_size`（含音频与容器开销），否则按音频流码率×时长估算；输出 = passthrough + 视频输出。
  - 目标视频 bppf 基准（CRF 18）= `0.075`，按 CRF 每 +6 码率约减半（`2^((18-CRF)/6)`）；源视频 bppf 按 `sqrt(source_bppf / reference_bppf)` 阻尼缩放，reference 为 H.264 0.08、HEVC 0.05、AV1 0.045、VP9 0.055、其他 0.09。存在分辨率/帧率/时长时用 `predicted_bppf × pixels × fps × duration / 8` 计算视频输出，否则用比例回退。
  - 编码器修正：x265 preset 相对 medium：veryslow 0.92、slower 0.94、slow 0.97、medium 1.0、fast 1.08、faster 1.16、veryfast 1.24、superfast 1.32、ultrafast 1.42；硬件后端 NVENC 1.35、VideoToolbox 1.30；10-bit/HDR 源 1.10。视频比例 clamp 0.05–1.5。
  - 区间：低 = 0.65×、高 = 1.50× 视频输出，passthrough 不变（点估计=passthrough+中值视频输出）。
- 缺失估算上下文的旧数据回退到原固定比例公式（与旧任务报告兼容）。
- 预检 JSON 提供 `estimated_output_bytes`（中值）、`estimated_output_bytes_low/high`；UI 显示节省区间，空间峰值与可用空间检查使用**保守高界**（`peak_bytes` 按 high 输出计算）。`SpaceEstimate.estimated_output_bytes` 仍为点估计以兼容旧字段。

## 低收益
- `saving = (sourceSize - outputSize) / sourceSize`
- 每个任务可配置 `jobs.min_saving_ratio`，默认 `0.10`（10%，图片与视频相同）；CLI `--min-saving-percent`、API `min_saving_percent`、UI“最小节省 %”。
- 要求 `sourceSize > outputSize` 且 `saving >= min_saving_ratio`；不达标 → `SKIPPED LOW_GAIN`（删临时输出、不提交、保留源）。
- 自适应提高质量后若变成低收益，仍跳过；**不能为通过阈值降低已经计算的有效 quality / CRF**，也不能回退到更低基线。唯一例外是 `quality-policy-v6` 起为 `lossless` 预设 JPEG 引入的源画质上限（v8 加 15 跨编码器余量、v7 下限为基线 - 20、v9 改为内容细节保守查表）：它只依据源 JPEG 质量估算降低目标 quality，使其贴合“视觉相对源无损”，不是为了达到节省阈值。
- 阈值可调低（例如默认 10%），但降低门槛只影响是否提交，不会改变有效 quality/CRF。
- 长视频编码中途早停：当编码进度 ≥ 10% 且已编码 ≥ 30 秒后，按当前临时输出大小与进度预测最终大小；若预测节省率低于 `min_saving_ratio - 0.05`（预留 5 个百分点安全余量，避免片头场景差异误判），中止 ffmpeg、删除临时文件、记录尝试并标记 `SKIPPED LOW_GAIN`，保留源文件且不提交/不清理。未触发早停的继续完整编码，最终仍以真实输出大小判定；早停不改变有效 quality/CRF。常量：`LOW_GAIN_EARLY_STOP_MIN_PROGRESS = 0.10`、`LOW_GAIN_EARLY_STOP_MIN_SECONDS = 30.0`、`LOW_GAIN_EARLY_STOP_MARGIN = 0.05`（`engine.py`）。
- 图片 WebP/HEIC/AVIF 等已高效格式在扫描阶段排除；视频在 `lossless` 预设跳过 HEVC/AV1/VP9，其他预设保持现有转换规则（转换前仍做全部安全/元数据校验）。

## 记录

`SourceQualityAssessment`（持久化在 `file_items.source_quality_json`）：`tier`、`signals`、`metrics`（bpp / bppf / 像素 / fps / 码率 / 档位等）、`explanation`、`approximate`、`bitrateSourceLabel`、显示宽高。

`EffectiveQuality`（`effective_params_json`）：`mode`、`baseline`、`effective`、`adaptiveEnabled`、`tier`、`tierBound`、`reason`、`policyVersion`。

任务报告每文件包含两者；预检 / 结果页按档位汇总数量和有效参数范围，并可查看逐文件原因（CLI JSON / 报告 / Web UI 结果表）。

初始阈值与下限来自计划的经验值，尚需迭代 0 用真实样本校准；修改这些常量必须同时更新本文件、快照测试并提升版本号，不能静默改变旧任务报告。
