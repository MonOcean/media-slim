> 历史文档：当前策略为 `quality-policy-v2`，见 [QUALITY_POLICY_V2.md](QUALITY_POLICY_V2.md)。以下为 v1 原文档。

# quality-policy-v1

实现：`mediaslim/core/quality.py`；测试：`tests/test_quality_policy.py` 与集成测试。

版本字符串 `quality-policy-v1`；每个任务在创建时冻结策略版本、阈值快照、图像下限 / 视频上限。运行中不随全局设置变化；策略版本变化只影响新任务或重新分析。

## 图片

输入信号：文件大小（字节）、宽 / 高、是否 JPEG（有损）。`longEdge = max(width, height)`，`bpp = fileSizeBytes * 8 / (width * height)`。

条件使用**严格小于**，任一满足即命中；先判 `very_low`，否则再判 `low`。

| 档位 | JPEG 文件 | 长边 | JPEG bpp | 有效 quality 下限 |
|---|---|---:|---:|---:|
| `very_low` | `< 0.5 MiB` | `< 1280 px` | `< 0.25` | `>= 93` |
| `low` | `< 1 MiB` | `< 1920 px` | `< 0.5` | `>= 90` |
| `normal` | 不满足上述任何条件 | | | 使用基线 |

PNG / BMP / TIFF 等无损图**不用文件大小 / bpp 推画质**，只用分辨率信号。例：2000×2000、1 KiB 的 PNG 仍是 `normal`；1600×1200 的 PNG 是 `low`；1279×800 的 PNG 是 `very_low`。

有效值：`min(100, max(基线 quality, 档位下限))`。`normal` 使用基线；基线已经高于下限时保持基线。自适应关闭时只用基线（`TierBound=null` 且报告说明不生效）。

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
2. 视频流没有 `bit_rate` 时，读取视频包 `size` 求和 / 时长 → `BitrateSource.PacketEstimate`；标记 “估算 / approximate”。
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

| 预设 | 图片 quality | 视频 CRF / x265 preset |
|---|---:|---|
| recommended | 82 | 24 / medium |
| high | 88 | 21 / slow |
| smaller | 75 | 27 / medium |
| custom | 用户输入（0–100） | 用户输入（0–51） / medium |

图片方法固定 `libwebp method 4`；不缩放、不锐化。视频 SDR 输出 8-bit、HDR 输出 10-bit；不缩放；`faststart`、`hvc1`。

## 低收益

- `saving = (sourceSize - outputSize) / sourceSize`
- 图片要求 `sourceSize > outputSize` 且 `saving >= 0.15`；视频 `>= 0.20`。
- 不达标 → `SKIPPED LOW_GAIN`（删临时输出、不提交、保留源）。
- 自适应提高质量后若变成低收益，仍跳过；**不能为通过阈值降低已经计算的有效 quality / CRF**，也不能回退到更低基线。
- 已由 4.1 跳过的已高效编码（SDR HEVC/AV1/VP9、WebP/HEIC/AVIF）不计算档位、不进入转换。

## 记录

`SourceQualityAssessment`（持久化在 `file_items.source_quality_json`）：`tier`、`signals`、`metrics`（bpp / bppf / 像素 / fps / 码率 / 档位等）、`explanation`、`approximate`、`bitrateSourceLabel`、显示宽高。

`EffectiveQuality`（`effective_params_json`）：`mode`、`baseline`、`effective`、`adaptiveEnabled`、`tier`、`tierBound`、`reason`、`policyVersion`。

任务报告每文件包含两者；预检 / 结果页按档位汇总数量和有效参数范围，并可查看逐文件原因（CLI JSON / 报告 / Web UI 结果表）。

初始阈值与下限来自计划的经验值，尚需迭代 0 用真实样本校准；修改这些常量必须同时更新本文件、快照测试并提升版本号，不能静默改变旧任务报告。
