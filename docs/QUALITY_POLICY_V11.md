# quality-policy-v11

实现：`mediaslim/core/quality.py`；视频源质量自适应：`mediaslim/video_quality.py`；测试：`tests/test_quality_policy.py`、`tests/test_video_quality.py`、`tests/test_video_adaptive.py` 与集成测试。

版本字符串 `quality-policy-v11`（v11 在 v10 基础上重新标定视频源质量自适应并修复质量/色彩问题：自动指标模式下同时要求 VMAF 与 SSIM 达标，避免 VMAF 在高运动、细纹理与色带场景饱和或漏检细节；修正 VMAF/SSIM 比较输入顺序为“失真视频在前、参考视频在后”，消除分数虚高；收紧各预设阈值并收窄 CRF 候选范围；编码、预览与参考片段对 full-range（pc / yuvj）源显式使用 `scale=in_range=full:out_range=full` 保持 full range 电平与 `color_range` 元数据一致，修复播放时整体色阶/对比度偏移。v10 的预设表、`low_quality`/`custom` 固定基线、图片路径、v9 细节查表、低收益默认 10%、x265 preset、硬件后端原生参数与空间估算保持不变）。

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

| 档位 | 显示方向像素数 | bppf（视频流码率） | v11 有效 CRF |
|---|---|---:|---|
| `very_low` | `< 921,600` | `< 0.03` | 保持基线（不再封顶 18） |
| `low` | `< 2,073,600` | `< 0.06` | 保持基线（不再封顶 20） |
| `normal` | 不满足上述 | | 保持基线 |

`SourceQualityTier` 仍被评估并记录（`source_quality_json`），继续用于无损预检跳过（`bppf >= 0.15` 的 `SOURCE_ALREADY_GOOD`）与空间估算；**v10 起不再用档位上限修改有效 CRF**。`compute_effective_video(baseline, tier, adaptive)` 始终返回 `effective = baseline`、`tier_bound = None`：

- `adaptive=False`：所有预设（`lossless` / `general` / `low_quality` / `custom`）按基线固定，不做试编码选择。
- `low_quality`（27）/ `custom`（用户输入）：固定基线，不做试编码选择，不被档位规则抬高质量。
- `lossless`（基线 18）/ `general`（基线 24）+ `adaptive=True`：预检阶段调用 `video_quality.select_video_target` 选择目标参数；选择失败或关闭自适应时使用基线。

### 源质量自适应试编码（v11）

目标：以当前源视频抽段实际试编码 + 客观指标验证，选择满足视觉阈值下**最高 CRF / 最低质量参数（码率最小）**，而不是无条件沿用固定 CRF；避免为低收益文件做慢速整片编码。

- **抽段**：按分辨率确定性均匀抽取 720p 2×2s、1080p 3×1s、4K 2×1s（短视频按实际时长减少段数）；以**视频流时长**（而非可能被尾部更长音频/字幕拉长的容器时长）规划抽段与体积外推，避免抽段落到视频流结束之后；抽不到有效帧（含 ffmpeg 成功退出但写出 0 帧损坏 MKV）的段跳过，若所有段均无有效帧则回退 `zero_frames`，无视频流则回退 `no_video_stream`。参考片段使用 FFV1 无损重编码抽取（帧精确，禁止 `-c copy`）。
- **预览编码**：仅编码视频流（`-an -sn -dn`），使用与最终整片相同的编码器后端、x265 preset、硬件原生参数、HDR/10-bit `pix_fmt`、颜色参数与轨道名元数据语义；full-range 源（`color_range=pc` 或 `yuvj*` 像素格式）在参考片段、预览与最终整片编码中显式加入 `-vf scale=in_range=full:out_range=full`，输出 `-color_range pc`，避免 FFmpeg 将 yuvj420p 隐式转为 limited range 后又标成 full 导致播放色阶偏移；临时目录在分析结束后清理。
- **指标**：优先 `libvmaf`（VMAF），当前 ffmpeg 不支持时回退 `ssim`；自动指标模式（未显式指定 `metric`）下，若 VMAF 与 SSIM 均可用则**同时要求两项指标均达标**——VMAF 在高运动场景会饱和（分数接近 100 而细节已丢失），且对细纹理/色带/色度不敏感，SSIM 用于补足细节与色度约束。只有 VMAF 可用或显式指定单个 `metric` 时仅使用该指标。若 VMAF 运行期计算失败（如滤镜存在但缺少默认模型/日志解析失败，reason=`metrics_failed`）且尚无已验证候选，切换 SSIM 从头重评（共享同一总预算，仅切换一次；切换后不再有第二指标门槛），SSIM 也不可用/失败才回退基线；第二指标运行期失败按安全方向回退基线/保留已通过候选。显式指定 `metric="vmaf"` 时运行失败不静默切换；超时与预算耗尽不切换 SSIM（避免重复耗时），也不丢弃已实测通过的候选。libvmaf/ssim 滤镜要求**第一个输入为失真视频、第二个输入为参考视频**，`build_metric_command` 按此顺序传参（旧实现参考在前会把 VMAF 分数抬高约 0.5–1 分）。两侧先将时间基统一为 `AVTB` 再以帧序号 `setpts=N` 归一化时间戳（避免 Matroska 1/1000 与 MP4 1/12800 等不同 timebase 下 `N/FRAME_RATE/TB` 浮点取整差异导致 framesync 错帧/虚假低分），并校验参考/预览帧数一致（指标比较帧数不一致按 `metrics_failed` 处理）；SSIM 仅有摘要行、无逐帧统计时以参考帧数补齐帧数（`min_window == mean`，无法细分 1s 窗），仍参与阈值判断与多段合并；同时检查均值与 1s 滑动窗口最低值。
- **目标阈值与候选范围**（与 `VIDEO_ADAPTIVE_TARGET_PROFILES` / `video_quality.TARGET_PROFILES` 一致，进入策略快照）：

| 目标模式 | VMAF 均值 / 1s 窗最低 | SSIM 均值 / 1s 窗最低 | canonical CRF 候选范围 |
|---|---:|---:|---:|
| `lossless` | 96.0 / 94.0 | 0.992 / 0.990 | 16–24 |
| `general` | 95.0 / 93.0 | 0.988 / 0.985 | 18–28 |

- **搜索**：对候选 CRF 二分查找同时满足主指标与第二指标阈值（均值与窗最低均达标）的最高 CRF，并对边界候选做实测确认；候选评估结果缓存，硬映射同原生参数复用结果；质量单调性异常（主指标或第二指标）会记录到原因但不丢弃已实测通过候选。主循环或边界确认中后续候选超时/异常时保留已有已实测通过候选（仅尚未得到任何已验证候选时才回退；取消仍立即中止并传播）。
- **体积估算**：`video_bitrate = 预览实际字节 * 8 / 预览时长`；视频体积按源时长外推，音频/字幕按源流码率单独估计，再加 0.5% 封装余量；结果标记 `estimate_is_estimate=True` 并附带“估算值，可能有误差”说明（`ESTIMATE_NOTE`）。估算用于预检提前跳过，不替代最终实际体积校验。
- **预估低收益跳过**：为覆盖抽段预览码率的系统性高估（短片段每段关键帧、容器开销与码率控制起始开销；实测整片输出通常比预览外推低约 4%–6%），仅当预估节省率 `< max(0, min_saving_ratio - PREFLIGHT_LOW_GAIN_MARGIN)`（`PREFLIGHT_LOW_GAIN_MARGIN = 0.05`，即默认 10% 门槛下预检跳过线为 5%）时，决策 `skipped=True`、`skip_reason="LOW_GAIN"`；预检直接 `SKIPPED / LOW_GAIN`，中文 `error_message` 记录指标、选中参数、预估节省、误差余量与估算提示，删除的只有预览临时文件，源文件保留、不创建输出/不清理。预估节省介于保守跳过线与门槛之间时不做预检跳过，继续整片编码后按真实输出体积判定（仍可能最终 `SKIPPED LOW_GAIN`）。最终整片完成后仍按真实输出体积、元数据与清理安全规则判定。
- **回退**：缺少工具、无 VMAF+SSIM 支持、抽段/预览编码/指标失败（含 VMAF 运行失败后 SSIM 失败）、超时、预算耗尽、无候选满足阈值、取消或选择器异常都回退到预设基线（`adaptive` 仍为 on 时记录 `video_selection_fallback=1`、`fallback_reason` 与中文原因），不使任务失败；`VideoQualityCancelled` 记为取消回退。预检阶段的用户取消例外：`create_and_prepare` 将取消传播为 `PreflightCancelled`，任务与未开始项标记 `CANCELLED`，清理临时预览目录，不产生输出、journal 或清理，不删除源文件；Web 异步预检任务提供 `POST /api/prepare/cancel/<taskId>` 与界面取消按钮，同时复用任务级 `/api/jobs/<id>/cancel`（`cancel_requested`）。
- **并发与资源**：试编码使用独立临时目录与单候选/总时间预算（标准 45s/120s，4K 120s/240s）；硬件编码复用进程内硬件编码锁串行；预检试编码进程内并发上限 `VIDEO_PREVIEW_CONCURRENCY = 2`（默认视频并发为 1）。预检本身不创建正式输出、不改源媒体；预检扫描、逐文件分析与视频试编码轮询取消检查（Web 异步预检任务取消事件与任务 `cancel_requested`），取消后等待在途预览子进程中止并清理临时目录。
- **不改安全规则**：试编码结果只决定编码参数；F4–F8 元数据、解码、低收益、提交、清理与崩溃恢复规则不变。已选定的 CRF/原生参数不会为了通过低收益门槛再被降低。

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
- 1280×720 的 5 Mbps / 25 fps SDR H.264 → 像素 = 921,600 不 `< 921600`，但 `< 2,073,600` → `low`；lossless/general 有效 CRF 由试编码选择，low_quality/custom 保持基线。
- 1279×720 → 像素 920,880 → `very_low`；同上不再直接封顶 CRF 18。

## 基线预设

| 预设 | 图片 quality / cwebp | 视频基线 CRF / 默认 x265 preset |
|---|---|---|
| lossless（视觉无损，默认） | 95 / `-m 6` | 18 / medium |
| general（一般） | 82 / `-m 4` | 24 / fast |
| low_quality（低质转化） | 75 / `-m 4` | 27 / fast |
| custom | 用户输入（0–100）/ `-m 4` | 用户输入（0–51） / fast |

旧预设 `recommended` / `high` / `smaller` 已移除；新任务/试样只接受上表四个名称。`custom` 需要显式 baseline；`baseline_for` 不再为未知名称回退到默认值。v11 中视频基线也是试编码关闭 / 固定预设 / 回退时的最终参数。

### 视频 x265 编码速度（任务级可选）

- 高级选项 / API `x265_preset` / CLI `--x265-preset` 可选 `auto`（默认）或 `veryslow`、`slower`、`slow`、`medium`、`fast`、`faster`、`veryfast`、`superfast`、`ultrafast`。
- `auto` 按质量预设解析：`lossless` → `medium`，其他预设 → `fast`。创建任务时解析并冻结写入 `jobs.x265_preset`，预检与报告记录实际值。
- 预检试编码与最终整片使用同一 `x265_preset`；试样对比同样沿用正式任务解析后的 `x265_preset`（`auto` → `lossless` 为 medium、其他为 fast，或用户显式选择），视频试编码选择与试样片段编码使用同一 preset，不再强制 `ultrafast`，使对比图与正式成片画质一致（试样片段较短/随机抽取，指标与体积仍可能与整片略有差异）。
- 修改 x265 preset 不改变低收益阈值，只改变编码速度与同等画质下的体积（更快 preset 体积略增）。
- 旧任务迁移（v4 之前数据库）保持原默认映射：`lossless` → `slow`，其他 → `medium`，不会因升级改变行为。

### 硬件编码（v11 源质量自适应）

硬件编码（高级选项“视频编码方式：硬件加速”，支持 Windows NVIDIA RTX 30 系及以上 / macOS Apple M1 及以上）的源质量自适应遵循与软件相同的原则：

- 预检使用**真实硬件后端**（NVENC / VideoToolbox）与最终编码相同的原生参数做抽段试编码与 VMAF/SSIM 测量，候选通过 `hardware_quality_params(backend, canonical_crf)` 映射到原生参数（`cq` / `q:v`），选中结果持久化 `mode` / `value` / `canonical_crf`；最终整片直接使用该原生值，不再用 `hardware_quality_params(effective)` 二次映射，避免偏差。预检解析的 NVENC tune 持久化在 `video_nvenc_tune`，最终整片优先沿用该值（仅接受 `hq` / `uhq` 且后端一致；否则重新探测），保证预览与正式编码参数一致。
- 硬件预览编码沿用最终编码的编码器与参数：NVENC `hevc_nvenc -profile:v main -preset p7 -tune uhq（不支持时 hq）-rc vbr -cq <值> -b:v 0 -pix_fmt yuv420p`；VideoToolbox `hevc_videotoolbox -profile:v main -q:v <值> -b:v 0 -allow_sw 0 -realtime 0 -prio_speed 0 -pix_fmt yuv420p`；硬件编码锁保证预览/正式编码串行。
- `low_quality` / `custom` / `adaptive=False` / 试编码回退 / 旧任务仍使用 `community-hardware-v1` 的 CRF→原生参数映射（provisional / 社区经验基线，未完成真实设备矩阵标定）：standard `NVENC CQ = clamp(19, 51, 有效CRF + 3)`、`VideoToolbox q:v = clamp(45, 75, 82 - 有效CRF)`；lossless（有效 CRF <= 18）`NVENC CQ = clamp(19, 51, 有效CRF + 2)`、`VideoToolbox q:v = clamp(45, 75, 82 - 有效CRF + 4)`。
- 硬件模式仅接受 H.264 / HEVC、8-bit 4:2:0 SDR 源；HDR、Dolby Vision、10-bit SDR、非 4:2:0 与其他源编码直接 `SKIPPED` 并保留源文件（`HARDWARE_HDR_UNSUPPORTED` / `HARDWARE_UNSUPPORTED_FORMAT`）；硬件不可用或未就绪不静默回退软件编码（预检阻断；试编码选择器记录回退基线并等待预检阻断）。硬件模式强制单任务并发 1；输出校验继续使用软件解码；元数据逐字段校验、低收益门槛、F0–F8 清理安全规则不变。
- 实际编码器、参数与映射版本记录在 attempts / 预检 / 报告（`video_encoder`、`hardware_backend`、`hardware_gpu`、`hardware_quality_mapping`、`video_quality_selections`）中。

### 视觉无损（lossless）规则

- 图片 JPEG：不按 `quantization` 量化表估算 quality ≥ 90 直接跳过；自适应开启时由细节查表给出目标 quality 并编码，实际输出体积与最小节省门槛决定提交/跳过；自适应关闭时使用基线 95。
- 图片 PNG / BMP / TIFF：`cwebp -lossless -z 9` 输出无损 WebP；提交前 Pillow 解码源与输出并逐字节比较像素，不一致 → `FAILED / OUTPUT_MISMATCH`。仅支持 8 位模式 `1/L/LA/P/PA/RGB/RGBA`；16 位、CMYK 等 → `SKIPPED / LOSSLESS_UNSUPPORTED`。
- 视频：源编码为 `hevc` / `av1` / `vp9` → `SKIPPED / ALREADY_EFFICIENT`；视频流码率（`STREAM` / `PACKET_ESTIMATE`，不能是容器总码率上界）`bppf >= 0.15` 表示原档码率与质量已充足、继续转换收益较小 → `SKIPPED / SOURCE_ALREADY_GOOD`（保留源档）。其后，若 `adaptive=True`，用抽段试编码 + VMAF 96/94 与 SSIM 0.992/0.990（或 VMAF 95/93 与 SSIM 0.988/0.985）选择最高可行 CRF（lossless 16–24 / general 18–28）或对应硬件原生参数；自适应关闭保持基线 18。
- 视频色彩：源位深 > 8（含 10-bit SDR 与 HDR）输出 `yuv420p10le`；HDR10 参数、色彩标记、mastering display / CLL 校验保持不变。full-range（`pc` / `yuvj*`）源保留 full range 电平并写入 `color_range=pc`。无损预设下源非 4:2:0 或位深 > 10 → `SKIPPED / LOSSLESS_UNSUPPORTED`。
- 视频音频/字幕：继续流复制；`compare_videos` 增加音频 `profile` 与 `bit_rate`（源存在时输出必须存在且误差 ≤1%）比对。
- 非无损预设（general / low_quality / custom）不跳过已优质源；预检会把非无损预设 + 清理删除/回收站的风险写入 warnings 与 `preset_risk_warning`。

图片方法：`lossless` 用 `libwebp -m 6`（无损图源用 `-lossless -z 9`），其他预设用 `-m 4`；不缩放、不锐化。视频源位深 > 8（HDR 或 10-bit SDR）输出 `yuv420p10le`，否则 8-bit；不缩放；`faststart`、`hvc1`。

## lossless JPEG 细节查表标定（v9，v10 不变）

- 标定数据：184 张原图（110 张 Picsum/Unsplash 公开照片、15 张 Wikimedia 原图、16 张 12MP 级 Picsum 高分辨率照片、3 张 GitHub 公开测试图、2 张 Kodak、2 张仓库示例、高分辨率/文字 UI/彩色细线/灰度文档/噪点/纹理/平滑渐变等合成图），每张生成 q=60/70/80/90/95/99（补充高分辨率/合成集部分取 60/80/95/99）受控 JPEG，共 1152 个源样本（含代表图的 4:4:4/4:2:2 变体）。
- 视觉对等指标：灰度 SSIM ≥ 0.985；细节块（16×16 高频 Laplacian/高斯残差，取能量最高约 10% 且 ≥1 的块）对称能量保留中位数 ≥ 0.97 且 P10 ≥ 0.90；细细节不足时退化为 SSIM + 平均绝对误差 ≤1.5。
- 对每个源二分搜索满足视觉对等的最小 WebP q（上限 98），按 `blk_p75`（16×16 块高频能量 75 分位）分桶取 95 分位作为保守表值：≤1→98、1–10→93、10–50→93、50–150→92、150–500→88、>500→85。在 184 张原图 / 1152 个样本上回测（与生产特征实现一致）：低于目标 q 比例约 2.4%，补充高分辨率/合成集 0%，平均目标 q 约 91.6（保守）；留一图片交叉验证低于目标比例约 4%。
- 局限：公开照片多数原图本身为 q75 服务端 JPEG；高分辨率稀疏细节图（如 24MP 测试图）会保守落在 98 并可能因输出≥源被跳过；4:4:4/4:2:2 源转 WebP 有损 4:2:0 的色度损失未纳入亮度查表，需后续补充样本/策略。

### 视频自适应阈值标定说明（v11 重标定）

- v11 标定样本：1280×720 合成/公开照片语料，含真实公开照片平移（高运动，VMAF 饱和到 99.9+ 而 SSIM 随 CRF 从 0.995 降到 0.974）、细文字/彩线（细节）、合成皮肤+痣（细节/低对比度）、平滑渐变+轻微噪点（色带敏感）、testsrc2 测试图；x265 fast / medium 各跑 CRF 18–32，同时记录 VMAF、SSIM、RGB 平均绝对误差、高频能量保留（hp_ratio）、暗部细节对比保留（dark_ratio）与平滑区阶梯比例。
- 标定发现：① VMAF 在高运动场景会饱和到接近 100（照片平移 CRF 32 时 VMAF 99.86，但 SSIM 0.974、RGB MAE 3.5），不能单独作为画质门；② VMAF/SSIM 输入顺序颠倒会把 VMAF 抬高约 0.5–1.0 分（同一 pan 样本 CRF24：错误顺序 95.01，正确顺序 94.15）；③ 旧阈值下 `general` 会在皮肤+痣样本选到 CRF 34（SSIM 0.883，高频能量仅保留约 70%），`lossless` 会选到 CRF 22–24（SSIM 0.972–0.982，细节明显下降）；④ full-range 源编码会被隐式压到 limited range 仍标 `pc`，解码 RGB 平均绝对误差约 9–10，导致整体色阶偏移。
- 采用新阈值与双指标门槛后：高运动照片 `lossless` 选 CRF 21（SSIM 0.993）、`general` 选 CRF 24（SSIM 0.989）；文字 `general` 选 CRF 24（VMAF 95.5 / SSIM 0.989）；皮肤+痣 `lossless` 选 CRF 18（VMAF 96.4 / SSIM 0.993，高频能量保留 0.978）、`general` 选 CRF 19（VMAF 95.9 / SSIM 0.988）；渐变+噪点因 VMAF 不达标回退基线（不强行降质）。阈值通过 `VIDEO_ADAPTIVE_TARGET_PROFILES`（`quality.py`）与 `TARGET_PROFILES`（`video_quality.py`）保持同步（测试校验）。
- 局限：语料为公开照片与合成视频，尚未用大量真实相机/业务视频校准；真实样式的暗部/肤色/高光仍建议按用户样本抽检；阈值偏保守，高细节视频更常回退基线或因低收益跳过，这是为视觉无损/不明显降质付出的体积代价。
- 抽段预算（720p 2×2s / 1080p 3×1s / 4K 2×1s）、单候选与总预算（标准 45s/120s、4K 120s/240s）、封装开销 0.5%、预检低收益跳过保守余量 5 个百分点（`PREFLIGHT_LOW_GAIN_MARGIN`，与中途早停 `LOW_GAIN_EARLY_STOP_MARGIN = 0.05` 一致）均为保守经验常量，后续可用真实样本调整。

## 试样（sample）

- 视频试样继续截取 2–10 秒片段做对比，不创建 job/item/journal/proof，不写源目录。
- `adaptive=False`、`low_quality`、`custom`：按 v11 基线（27 / 用户值 / 24），不做试编码选择。
- `lossless` / `general` + `adaptive=True`：在试样片段上复用 `video_quality.select_video_target`（较小预算 `SAMPLE_VIDEO_PREVIEW_PER_CANDIDATE_TIMEOUT = 25s`、`SAMPLE_VIDEO_PREVIEW_TOTAL_BUDGET = 75s`）；软件路径的试编码与试样片段编码均使用与正式任务一致的解析后 `x265_preset`（`/api/samples` 接受 `x265_preset`，缺省/`auto` 按预设解析），硬件路径使用同一硬件后端与原生参数并直接用于试样片段编码；试编码失败/超时会回退基线并写入 warnings。自动指标模式同样同时校验 VMAF 与 SSIM（`selection_metric` 为主指标，`selection_secondary_metric` 为第二指标）。full-range 源试样片段编码同样保持 full range（`color_range=pc`）电平。视频对比帧按解码帧序号配对抽取原片与压缩片段（两片段帧数不一致时按共同帧序并写入 warning；帧数统计失败才回退时间戳抽帧并提示可能错帧），避免流复制片段（保留 B 帧起始偏移）与重编码片段 `start_time` 不同时按时间抽到相邻的不同帧。试样 manifest 记录解析后的 `x265_preset`。
- 试样 manifest / UI 展示 `effective`、`selection_reason`、指标（主/第二指标均值、最低窗与阈值）、选中参数与预估节省率/估算说明；试样预估节省基于试样片段的预览码率与片段体积估算。若预估节省低于预检保守跳过线（门槛 − 5% 估算误差余量），只提示“正式任务预检可能直接跳过”，试样仍生成对比片段。`create_sample` / `_sample_video` 接受可选 `cancel_check` 并透传给扫描与 `select_video_target`；取消时抛出 `SampleCancelled` 并清理本次 `samples/<id>/` 缓存目录，不触碰源文件。
- 硬件不可用时试样按原有逻辑提示并回退软件 x265 预览；M1 以下或非受支持 GPU 仍拒绝硬件任务。

## 预检空间估算（分段经验模型，未标定）

`SpaceEstimator` 为预检提供粗略的输出体积区间（低/中/高），用于展示“预计可省”与磁盘峰值检查；不是转换承诺，常量位于 `mediaslim/core/quality.py`，后续需用真实样本标定。v11 中成功选中的视频 `effective` 使用选中的 canonical CRF，空间估算同步反映所选参数；试编码预估体积用于提前 `LOW_GAIN` 跳过并在预检 JSON/界面作为估算提示，不替代实际输出校验。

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
- v11 视频：预检试编码估算输出体积，若预估节省率 `< max(0, min_saving_ratio - 0.05)`（预留 5 个百分点估算误差余量），在预检阶段直接 `SKIPPED LOW_GAIN`（中文原因包含指标、选中参数、预估节省、误差余量与“估算值，可能有误差”提示；保留源文件，不启动整片编码）。预估节省介于保守跳过线与门槛之间时不做预检跳过，整片编码后仍以真实临时输出大小与同一门槛执行现有判定；中途早停规则不变（见下）。
- 自适应提高质量后若变成低收益，仍跳过；**不能为通过阈值降低已经计算的有效 quality / CRF**，也不能回退到更低基线。唯一例外是 `quality-policy-v6` 起为 `lossless` 预设 JPEG 引入的源画质上限（v8 加 15 跨编码器余量、v7 下限为基线 - 20、v9 改为内容细节保守查表）：它只依据源 JPEG 质量估算降低目标 quality，使其贴合“视觉相对源无损”，不是为了达到节省阈值。v11 视频试编码按视觉阈值选择目标 CRF 是实现“相对源质量”的策略本身，选中后同样不得再为通过低收益门槛下调。
- 阈值可调低（例如默认 10%），但降低门槛只影响是否提交/预检跳过，不会改变有效 quality/CRF。
- 长视频编码中途早停：当编码进度 ≥ 10% 且已编码 ≥ 30 秒后，按当前临时输出大小与进度预测最终大小；若预测节省率低于 `min_saving_ratio - 0.05`（预留 5 个百分点安全余量，避免片头场景差异误判），中止 ffmpeg、删除临时文件、记录尝试并标记 `SKIPPED LOW_GAIN`，保留源文件且不提交/不清理。未触发早停的继续完整编码，最终仍以真实输出大小判定；早停不改变有效 quality/CRF。常量：`LOW_GAIN_EARLY_STOP_MIN_PROGRESS = 0.10`、`LOW_GAIN_EARLY_STOP_MIN_SECONDS = 30.0`、`LOW_GAIN_EARLY_STOP_MARGIN = 0.05`（`engine.py`）。
- 图片 WebP/HEIC/AVIF 等已高效格式在扫描阶段排除；视频在 `lossless` 预设跳过 HEVC/AV1/VP9，其他预设保持现有转换规则（转换前仍做全部安全/元数据校验）。

## 记录

`SourceQualityAssessment`（持久化在 `file_items.source_quality_json`）：`tier`、`signals`、`metrics`（bpp / bppf / 像素 / fps / 码率 / 档位等）、`explanation`、`approximate`、`bitrateSourceLabel`、显示宽高。

`EffectiveQuality`（`effective_params_json`）：`mode`、`baseline`、`effective`、`adaptiveEnabled`、`tier`、`tierBound`、`reason`、`policyVersion`，以及 v10 视频源质量自适应字段（旧任务 JSON 缺少时按 None 兼容）：

- 选择结果：`video_target_mode`、`video_backend`（`x265`/`nvenc`/`videotoolbox`）、`video_native_mode`（`crf`/`cq`/`q:v`）、`video_native_value`、`video_canonical_crf`、`video_x265_preset`、`video_nvenc_tune`；
- 指标与阈值：`video_metric`（`vmaf`/`ssim`）、`video_metric_mean`、`video_metric_min_window`、`video_metric_frames`、`video_mean_threshold`、`video_min_window_threshold`；自动双指标模式下另有 `video_secondary_metric`、`video_secondary_metric_mean`、`video_secondary_metric_min_window`、`video_secondary_metric_frames`、`video_secondary_mean_threshold`、`video_secondary_min_window_threshold`；
- 体积估算：`video_predicted_output_bytes`、`video_predicted_saving_ratio`、`video_estimate_is_estimate`、`video_estimate_note`；
- 回退/跳过与原因：`video_selection_fallback`、`video_selection_fallback_reason`、`video_selection_cancelled`、`video_selection_skipped`、`video_selection_skip_reason`、`video_selection_reason`、`video_selection_seconds`。

预检 JSON 新增 `video_quality_selections`（逐文件选择/回退/跳过记录明细，最多 20 条，含原因、指标、阈值、选中参数、预估字节/节省率与估算说明）、`video_quality_selection_count`（完整总数）、`video_quality_selections_truncated`（明细是否截断）、`video_quality_fallback_count`、`video_quality_skipped_count`，并在 warnings 中汇总成功选择、预检低收益跳过与回退原因；超过 20 个视频时预检 JSON/API 只保留前 20 条明细并给出截断提示，完整逐文件记录仍保存在每个 item 的 `effective_params_json` 与任务报告 manifest 中。

任务报告每文件包含 `source_quality_json` 与 `effective_params_json`；预检 JSON 的 `video_quality_selections` 明细最多 20 条（完整逐文件记录见每个 item 的 `effective_params_json` 与任务报告 manifest），Web UI 预检面板展示视频源质量自适应选择/回退/低收益跳过摘要并在截断时提示总数，结果表展示每文件状态、有效参数与视频选择/回退/低收益跳过提示。

修改这些常量必须同时更新本文件、快照测试并提升版本号，不能静默改变旧任务报告。
