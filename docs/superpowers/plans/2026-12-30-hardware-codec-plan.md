# 硬件编解码支持实施计划（Windows RTX 30+ / macOS M1+）

> **状态：计划中，尚未实现。** 本文档记录已确认的产品决策、联网调研到的经验参数、可复用方案与待验证风险。

**Goal:** 在保留 `x265` 软件编码为默认路径和“视觉无损”目标的前提下，为 Windows 的 NVIDIA RTX 30 系及以上、macOS 的 Apple M1 及以上提供**高级选项**可选的硬件编解码路径；自动检测硬件是否在支持清单内；对 HDR10 一类风险较高的源直接跳过并保留原文件，由用户单独建立软件任务处理。

**非目标：**

- 不改变默认行为：默认仍为 `libx265` 软件编码，现有任务与旧数据库保持不变。
- 不承诺硬件编码与 x265 逐字节/逐体积等价；只承诺在标定样本上视觉质量不低于对应质量档，输出体积差异必须记录并可见。
- 不提供 Linux、Intel Mac、AMD/Intel GPU 的硬件路径（当前发行版仅支持 Windows x64 / macOS arm64）。

## 已确认的产品决策

1. **高级选项**：新增视频编码方式选择，默认“软件 x265”；“硬件加速（自动检测）”仅在用户显式选择时启用。选项出现在前端高级选项、Web API 与 CLI；任务创建时冻结并写入任务库与报告。
2. **支持清单**：
   - Windows x64：NVIDIA RTX 30 系（Ampere）及以后（RTX 40 / 50 系）的 NVENC / NVDEC；
   - macOS arm64：Apple M1 及以后（M1/M2/M3/M4…）的 VideoToolbox；
   - 其他硬件或缺少对应 ffmpeg 编解码器时，不提供硬件选项（或预检阻断并给出明确原因），**不静默回退**。
3. **目标仍是视觉无损**：沿用现有 `quality-policy` 的质量档（lossless CRF 18 / general 24 / low_quality 27 + 自适应上限）作为质量参考，按后端与硬件代际标定硬件参数映射；不能用“速度快”换取肉眼可见的质量下降。
4. **HDR10 一类直接跳过**：硬件模式下遇到 HDR（源 `is_hdr`：HDR10 / HLG / mastering display / CLL）、Dolby Vision（现有逻辑已跳过）等高风险源，写为 `SKIPPED` 并给出稳定错误码，保留原文件；用户在预检/结果中看到跳过原因后，可单独对它们新建一个软件编码任务（目录级，见方案 A）。初始阶段对非 4:2:0、非 8-bit 源也采用保守跳过策略，待 10-bit SDR 回归通过后再评估放开。
5. **安全底线与既有跳过规则不变**：F0–F8、源快照/摘要、`compare_videos` 逐字段比对、完整输出解码校验、低收益 10% 门槛、journal 恢复、只有 F8 可删除源文件等全部保留；输出校验继续使用软件解码，不因硬件编码跳过校验。`lossless` 预设原有的已高效编码（HEVC/AV1/VP9）与高 bppf 跳过规则在硬件路径之前继续生效，不能用硬件编码重转原本会跳过的源。
6. **硬件编码并发强制为 1**：选择硬件编码时，单任务内文件并发强制为 `1`（无论前端/API/CLI 传入多少），预检、任务库与报告记录实际值；前端高级选项中并发输入禁用并提示“硬件编码固定并发 1”。进程内再使用硬件会话锁/信号量确保同一时刻只有一个硬件编码会话（含 `run-jobs --parallel` 场景），避免撞 NVENC/VideoToolbox 会话上限。
7. **预检跳过文件按理由分类展示**：预检不仅要列出被跳过的文件，还必须按稳定理由码分组（如硬件模式下的 HDR/不支持格式、既有高效编码跳过、目标已存在、元数据不支持等），每组显示中文理由、数量与文件路径列表；Web UI 折叠分组展示，CLI 分组输出，预检 JSON 保留 `skipped_by_reason` 并新增分组明细结构；完整明细仍写入任务报告。
8. **能力不可用与失败语义**：
   - 用户在前端选择“硬件加速”但检测不到支持清单内的硬件：前端选项禁用并显示原因；绕过 UI 调 API/CLI 时，预检返回明确阻断原因（任务为 `DRAFT`，与缺少外部工具的处理一致），不创建可运行任务，也不静默回退软件。
   - 任务创建时冻结 `video_encoder`；运行时若硬件突然不可用或编码中失败（驱动重置、会话上限等）→ 当前文件 `FAILED` 并记录真实错误与编码器参数，不自动切换软件重编；由用户单独用默认软件任务重试。

## 联网调研：可复用的经验参数

> 以下来自公开资料，仅作为**标定起点**；最终映射必须用本项目合成/真实样本按 GPU 代际与 macOS 版本实测，不能直接照搬数字。

### NVIDIA NVENC（HEVC）

- 常用质量命令模板：
  `-c:v hevc_nvenc -preset p7 -tune hq（或 uhq，取决于 ffmpeg 构建支持）-rc vbr -cq <CQ> -b:v 0`
  或 `-rc constqp -qp <QP>`；`-cq` 不是 x265 CRF 的等价物。
- `-tune uhq` 对画质/效率提升明显：一项 2025 年 VMAF 基准（1080p60、10-bit 4:4:4 源、RTX 4090）中，未加 `uhq` 的 NVENC 输出 8.9–12.3 MB，远差于 libx265 medium 约 6.1 MB；加 `-preset p7 -tune uhq -cq:v 33.4` 后约 4.38 MB，与 libx265 slow CRF 20.6 约 4.23 MB 接近（大 ~3.5%，编码约 2.7 倍快），但作者仍认为细节保真弱于 x265。
- 经验换算：NVENC `CQ` 通常需要比 x265 `CRF` 高 **2–4 点**才接近相同体积/质量；不同显卡代际（Ampere/Ada/Blackwell）与内容差异显著，必须逐代标定。`CQ` 低于约 19 收益递减。
- 关键可选参数：`-multipass`、`-spatial_aq`、`-temporal_aq`、`-rc-lookahead`、`-bf`、`-b_ref_mode`；GOP 长度（`-g`/`-keyint_min`）对体积影响很大。10-bit 输入（`yuv420p10le`）在基准中通常比 8-bit 更省码率，但本项目初始保守只处理 8-bit SDR。
- HDR10：NVENC 支持通过 ffmpeg `-master_display`、`-max_cll`、`-max_fall` 注入 SEI，但必须显式提供，NVENC 不会从源自动推导；按产品决策本阶段直接跳过 HDR 源。

### Apple VideoToolbox（HEVC）

- 编码器：`-c:v hevc_videotoolbox -profile:v main -q:v <Q> -b:v 0`；`-q:v` 为 0–100，**数值越高画质越好**，与 x265 CRF 方向相反且不可直接换算；常见“较好质量”起点约 **50–65**，必须实测。
- `-crf` 对 `hevc_videotoolbox` 无效（会被忽略）；硬件 10-bit 需 Apple Silicon + `-profile:v main10` + 10-bit 输入（`p010le`）。
- 辅助选项：`-allow_sw 0`（避免 VideoToolbox 静默回退软件实现，需确认构建支持）、`-realtime 0`、`-prio_speed 0`（偏质量）；实际可用性以 `ffmpeg -h encoder=hevc_videotoolbox` 为准。
- HDR10：FFmpeg Trac #10844 记录 VideoToolbox HEVC 编码不复制 HDR mastering display/CLL，实际输出缺少 HDR10 元数据 → 按产品决策跳过 HDR10 源，用软件 x265 处理。
- 公开经验普遍认为 Apple HEVC 硬件编码器质量优于其 H.264 编码器，但仍不如 libx265 的码率效率；同观感体积更大，低收益跳过会更常见。
- M1+ 编解码速度通常比软件 x265 快数倍；硬件解码（`-hwaccel videotoolbox`）主要降低 CPU 占用，端到端增益有限。

### 调研来源

- x265/HEVC 编码指南与 NVENC 等价讨论：<https://ffmpeg.party/guides/x265/>、<https://www.reddit.com/r/ffmpeg/comments/193r86u/similar_transcode_quality_to_libx265_given_by/>、<https://ffmpeg-encode.com/anime.html>
- VMAF 基准与 NVENC 参数：<https://scottstuff.net/posts/2025/03/17/benchmarking-ffmpeg-h265/>
- NVENC 与 CPU 编码体积/质量对比：<https://ffmpeg-cookbook.com/en/articles/nvenc-vs-cpu-encoding/>
- FFmpeg 编解码器选项：<https://ffmpeg.org/ffmpeg-codecs.html>
- NVIDIA FFmpeg 加速文档：<https://docs.nvidia.com/video-technologies/video-codec-sdk/13.0/ffmpeg-with-nvidia-gpu/index.html>
- NVENC HDR10 SEI 补丁/参数：<https://ffmpeg.org/pipermail/ffmpeg-devel/2019-May/244769.html>、<https://github.com/rigaya/NVEnc/blob/master/NVEncC_Options.en.md>
- VideoToolbox 编码与参数：<https://ffmpeg-cookbook.com/en/articles/hardware-encode-videotoolbox/>、<https://stackoverflow.com/questions/64924728/optimally-using-hevc-videotoolbox-and-ffmpeg-on-osx>
- VideoToolbox HDR 元数据限制：<https://trac.ffmpeg.org/ticket/10844>

## 架构设计

### 1. 能力检测与支持清单

新增 `mediaslim/hardware.py`（纯 Python，不直接依赖平台 UI）：

- `SUPPORTED_HARDWARE_GPUS` 数据表/规则：
  - Windows：解析 `nvidia-smi --query-gpu=name`（失败时回退 PowerShell/CIM 显卡名称）匹配 RTX 30xx / 40xx / 50xx；要求 ffmpeg 同时具备 `hevc_nvenc` 编码器与 `nvdec`/`cuda` 解码能力；再做一次极小合成样本的真实编码自检（确保驱动/会话真的可用）。
  - macOS：`sys.platform == "darwin"` 且 `platform.machine() == "arm64"`，chip 名称以 `Apple M1`…`M4` 开头；要求 ffmpeg 具备 `hevc_videotoolbox` 编码器和 `videotoolbox` hwaccel，并做极小样本真实编码自检。
- 返回 `HardwareCapability` 数据类：`available: bool`、`backend: "nvenc" | "videotoolbox" | None`、`encoder_name`、`gpu_name`、`reason`（不可用原因）、`decoder_args`。检测结果按进程缓存；`MEDIASLIM_FFMPEG` 路径变化时失效。
- `/api/tools`、CLI `tools` 与预检 JSON 暴露能力检测结果，前端据此禁用/展示硬件选项及原因。

### 2. 任务参数与数据模型

- 新增 `jobs.video_encoder TEXT NOT NULL DEFAULT 'software'`（取值 `software` / `hardware`，增量迁移；旧任务为 `software`）。
- `create_and_prepare`、CLI `--video-encoder software|hardware`（默认 `software`）、Web API `video_encoder`、前端高级选项“视频编码方式”（软件 x265 默认 / 硬件加速（自动检测））。
- 选中 `hardware` 时：创建/预检阶段重新执行能力检测；不可用则预检阻断或返回明确错误，**不自动降级为软件**。任务记录实际后端（`videotoolbox` / `nvenc`）与 GPU 名称。
- `attempts.encoder` 记录真实编码器名：`libx265` / `hevc_nvenc` / `hevc_videotoolbox`；报告 `manifest.json` 增加 `video_encoder`、`hardware_backend`、`hardware_gpu` 与每文件实际编码器参数。

### 3. 编码/解码参数构造

- 重构 `engine._video_encode_args`：按 `video_encoder` 分派到：
  - `libx265`：保持现有参数完全不变；
  - `hevc_nvenc`：输出 `-c:v hevc_nvenc -preset p7 -tune <hq|uhq> -rc vbr -cq <mapped> -b:v 0` + 探测到的可用质量增强参数（`-spatial_aq`、`-temporal_aq`、`-multipass`、`-rc-lookahead`、`-bf` 等，按 `ffmpeg -h encoder` 实际支持探测，不支持则不传），`-pix_fmt yuv420p`，全局 `-tag:v hvc1`、`-movflags +faststart`、`-c:a copy`、`-c:s copy`、`-fps_mode passthrough`、`-progress pipe:1` 与现有参数保持一致；
  - `hevc_videotoolbox`：`-c:v hevc_videotoolbox -profile:v main -q:v <mapped> -b:v 0 -realtime 0 -prio_speed 0 -allow_sw 0`，`-pix_fmt nv12/yuv420p`（以 `ffmpeg -h` 支持为准），其余复用公共参数。
- 硬件解码（如启用）：输入侧按后端加 `-hwaccel cuda`（NVENC 路径，Windows）或 `-hwaccel videotoolbox`（macOS），显式保持 `-noautorotate`；输出校验解码继续走软件 ffmpeg，避免硬件解码器掩盖坏码流。
- 硬件编码与现有进度、超时、取消机制复用 `run_tool_progress`（`-progress pipe:1`、`cancel_check`、超时错误可读化须在计划测试中覆盖）。
- 色彩/元数据标记继续按现有 `probe` 结果显式传 `-color_primaries/-color_trc/-colorspace/-color_range`；硬件路径必须保持与输出探测字段一致，仍由 `compare_videos` 严格校验。
- 硬件会话并发：`video_encoder=hardware` 时单任务并发强制为 `1`（前端禁用并发输入，API/CLI 传入值被规范化为 1 并在任务/预检记录），同时进程内硬件会话锁/信号量确保同一时刻只有一个硬件编码会话，`run-jobs --parallel` 的多个硬件任务也串行使用硬件编码会话；会话不可用按硬件失败处理，不回退软件。

### 4. 质量映射与策略版本

- 新策略版本 `quality-policy-v5`（同步更新 `docs/QUALITY_POLICY_V5.md`、`models.py`/`quality.py`、快照与测试）；软件 x265 的质量档、CRF、阈值、低收益逻辑完全不变。
- 新增按后端+硬件代际的质量映射表（初始待标定）：
  - NVIDIA：按 Ampere / Ada / Blackwell 分别记录 `CRF 18/24/27/自适应上限 18/20 → CQ / preset / tune` 候选值；初始起点参考公开经验的 `CQ ≈ CRF + 2~4`，但必须用样本回归确定。
  - Apple：按 Apple Silicon（M1/M2/M3/M4 分组或统一初值）记录 `CRF → -q:v` 候选值；公开经验起点约 `q:v 50–65`，需回归确定。
- 标定方法：新增/复用离线脚本（不提交个人样本）：
  - 使用合成视频（ffmpeg 生成不同分辨率/运动/暗部/纹理）+ 用户自备真实样本做本地标定；
  - 对比 libx265 同档输出：测量 VMAF（含 NEG）/SSIM、文件大小、编码耗时；人工抽检暗部色带、细节涂抹；
  - 通过标准（Phase 0 初始基线，可按实测微调但不得放宽方向）：同一源同一档位上，硬件输出 VMAF 不低于 x265 参考值减 0.5、SSIM 不低于参考值，且人工抽检暗部色带/细节涂抹无新增可见问题；未达标时提高质量参数（降低 CQ / 提高 `-q:v`）后重新测试。
  - 体积差异如实记录在标定报告中，不强行用降低质量换体积；低收益门槛保持 10%，硬件编码体积变大导致跳过属于可接受结果；预检在硬件模式下增加“硬件编码体积通常更大、可能更多触发低收益跳过”的提示。
- 若某代 GPU/macOS 版本无法通过标定：该组合不进入支持清单（能力探测返回不可用），而不是降低质量目标。

### 5. 跳过规则（HDR10 等）

- 在 `_analyze_item`（硬件模式）或预检阶段检查 `source_probe`：
  - `is_hdr`（HDR10/HLG/mastering display/CLL）、Dolby Vision（已有路径）→ `SKIPPED / HARDWARE_HDR_UNSUPPORTED`，保留原文件；
  - 非 4:2:0、非 8-bit SDR（初始阶段）→ `SKIPPED / HARDWARE_UNSUPPORTED_FORMAT`（或待回归后放开 10-bit SDR）；
  - 其他不支持特性沿用现有跳过码。
- 预检按理由分类聚合跳过项，结构化返回 `skipped_groups`：每项包含 `reason_code`、中文 `label`、`count`、`items`（至少含 `item_id`、`relative_path`、`original_path`，大列表可按上限截断并给出总数）；同时保留既有 `skipped_by_reason` 计数字段兼容旧调用方。
  - 硬件模式重点分类：`HARDWARE_HDR_UNSUPPORTED`（HDR10/HLG 等）、`HARDWARE_UNSUPPORTED_FORMAT`（非 4:2:0/非 8-bit 等）；
  - 既有分类同样分组展示：`ALREADY_EFFICIENT`、`SOURCE_ALREADY_GOOD`、`LOSSLESS_UNSUPPORTED`、`TARGET_EXISTS`、`ORIG_EXISTS` 等。
  - 前端预检面板按理由分组（可折叠）展示中文理由、数量和文件路径；CLI `prepare --json` 输出同一结构，文本模式按理由分组打印；任务报告保留逐文件 `error_code/error_message`，保证完整明细可查。
  - 提示文案：“硬件模式跳过了 N 个 HDR/不支持格式文件，可单独对它们新建软件任务”。
- 跳过项不提交、不清理、不生成临时输出；`released_bytes` 不变。
- 单文件选择现状说明：当前任务入口只支持选择目录；初始版本按方案 A 不新增单文件选择器，用户需将文件所在目录（或仅含该文件的目录）作为新任务目录并用软件编码。若后续确认需要“直接指定单个文件/仅处理被跳过文件”的快捷入口，需单独扩展任务选择模型。

### 6. 前端、CLI 与报告

- 高级选项新增“视频编码方式”下拉：`软件 x265（默认）` / `硬件加速（自动检测）`；检测不可用时禁用硬件项并显示原因（如“未检测到 RTX 30 系以上 NVIDIA 显卡”或“当前 ffmpeg 缺少 hevc_nvenc”）。
- 预检面板显示：检测到的 GPU/后端、支持状态、因 HDR/格式跳过的文件数量；切换硬件选项使已有预检失效（沿用现有 `invalidatePrepared`）。
- 任务详情/报告/attempts 显示实际编码器（`libx265` / `hevc_nvenc` / `hevc_videotoolbox`）与映射后的实际参数，便于复现与排障。
- 试样模式：`/api/samples` 增加 `video_encoder` 参数并选用与任务相同的后端（硬件可用时）；HDR/不支持格式的试样视频在硬件模式下不进入硬件编码，提示原因并保留/回退到软件试样（只影响预览，正式任务会跳过该文件）。

### 7. 测试与验收

- **单元测试（CI 可跑）**：支持清单匹配规则、能力探测输出解析与缓存、不可用原因、参数构造（NVENC/VT 参数与公共参数、HDR 跳过、`-progress`、`cancel_check`）、数据库迁移与旧任务默认软件、API/CLI/前端配置、报告字段、质量映射快照。
- **无硬件回退**：CI Windows runner 无 NVIDIA GPU；测试应验证“硬件请求但能力不可用 → 预检阻断/明确错误，不静默回退软件”，以及软件路径完全不受影响。不得通过跳过真实硬件测试来声称硬件路径已验收。
- **实机验收清单**（不依赖 CI，按发布前手工执行）：
  - Windows NVIDIA RTX 30 系（至少一张 Ampere）和 RTX 40/50 系（至少一张 Ada 或更新）各跑：能力检测、SDR 8-bit 视频转换成功、`compare_videos` 全字段通过、输出软件解码校验通过、取消/超时/进度正常；
  - macOS Apple Silicon（至少 M1 一台；有条件再测一台更新 M 系）：同上，并确认 HDR 源被跳过且保留源文件；
  - HDR10 样本验证 `HARDWARE_HDR_UNSUPPORTED` 跳过、源文件不被修改、重新用软件任务可正常转换；
  - 体积/质量对比报告归档（不提交个人样本）。
- macOS 手动 CI（`.github/workflows/macos.yml`）确认 Apple Silicon runner 是否可运行 VideoToolbox 硬件编码；若不可用则在文档明确实机验收为发布门槛。

## 分阶段任务

### Phase 0：标定基础（决策：社区经验基线）
- [x] `quality-policy-v5` 映射表结构与文档：`docs/QUALITY_POLICY_V5.md`。
- [x] 用户决策：缺少足量实机，按社区经验作为 standard，lossless 略微上调质量兼顾体积性价比，固化为 `community-hardware-v1`（provisional，不声称完成实机校准）：
  - NVENC：standard `CQ=clamp(19,51,CRF+3)`；lossless（有效 CRF<=18）`CQ=clamp(19,51,CRF+2)` → CRF18 CQ20；
  - VideoToolbox：standard `q:v=clamp(45,75,82-CRF)`；lossless `q:v=clamp(45,75,82-CRF+4)` → CRF18 q68。
- [ ] 后续可选：在真实 RTX 30/40/50 与多台 M 系列机器上采集 VMAF/SSIM/体积/速度，升级映射版本。

### Phase 1：能力检测与选项 plumbing（已完成，后端转换将在 Phase 2–4 接入）
- [x] 新增 `mediaslim/hardware.py` 与单元测试（支持清单、探测、缓存、不可用原因；`hardware_encode_lock`）。
- [x] 任务库 `video_encoder` 字段与迁移；API/CLI/前端高级选项/预检展示；旧任务默认软件。
- [x] 硬件编码强制单任务并发 1：创建/预检/调度/前端禁用与提示；进程内硬件会话锁（后续接入编码后端）。
- [x] 预检跳过原因分组：`skipped_groups` 结构、既有跳过码中文标签、前端折叠分组/CLI 分组/报告明细与测试。
- [x] 预检能力校验：硬件不可用/转换后端未启用阻断并给出原因；引擎显式拒绝静默回退软件。
- [x] 报告记录 `video_encoder` 骨架（硬件编码接入后补实际编码器参数）。

### Phase 2：硬件解码（输出仍为 x265，先降低风险）（已完成）
- [x] Windows NVIDIA NVDEC 输入解码参数（`-hwaccel cuda`）与 macOS VideoToolbox（`-hwaccel videotoolbox`）；能力不可用/不支持编码（仅 H.264/HEVC、8-bit 4:2:0 SDR）跳过或阻断，不静默回退。
- [x] 保留软件输出解码校验；HDR 源按决策跳过；硬件模式强制并发 1。
- [x] 实机回归（macOS Apple M2）：8-bit H.264 + AAC 转 HEVC 成功、`compare_videos` 全字段通过、attempts 记录 `-hwaccel`；Windows NVDEC 实机仍需在 RTX 30+/40/50 机器验收。

### Phase 3：NVIDIA NVENC 编码（代码与单测完成；Windows 实机验收待补）
- [x] 实现 `hevc_nvenc` 参数构造（p7 / tune uhq（不支持时 hq）/ rc vbr / cq / b:v 0 / profile main）、进度/取消/超时/硬件会话锁、attempts/报告记录。
- [x] 接入 `community-hardware-v1` 质量映射、HDR/格式/编码跳过规则。
- [ ] **待实机验收**：RTX 30 与 RTX 40/50 各一台运行完整流程并归档质量/体积/速度数据（当前无可用 N 卡）。
- [x] 硬件失败语义（明确错误失败、不静默回退软件）。

### Phase 4：Apple VideoToolbox 编码（已完成代码与本机 M2 验证）
- [x] 实现 `hevc_videotoolbox` 参数构造（`-profile:v main`、`-q:v`、`-b:v 0`、`-allow_sw 0`、`-realtime 0`、`-prio_speed 0`）。
- [x] 接入 `community-hardware-v1` 质量映射、HDR/格式/编码跳过规则。
- [x] 本机 Apple M2 实机验证：硬件解码 + VideoToolbox 编码、`compare_videos` 全字段校验通过、yuv420p 8-bit/音频流保留、attempts/报告记录正确。
- [ ] 待补：M1 / M3 / M4 等其他机型与 macOS 版本回归记录。

### Phase 5：发布与回归（部分完成）
- [x] 更新 `quality-policy-v5` 文档、README/README_EN、AGENTS/CLAUDE、CHANGELOG。
- [x] 全量测试、`git diff --check`；macOS M2 实机验证已通过。
- [x] 试样模式支持 `video_encoder`：硬件可用时用同一硬件后端预览；HDR/不支持格式源提示原因并回退软件 x265 预览（只影响预览）。
- [ ] 待补：Windows RTX 30+/40/50 实机验收清单归档（当前无可用 N 卡）。
- [ ] 待补：M1 / M3 / M4 等其他 Apple 机型与 macOS 版本回归记录（当前仅有 Apple M2）。
- [x] 默认软件路径性能/安全回归无变化；硬件选项保持高级可选。

## 风险与开放问题

1. **质量映射不是通用常数**：NVENC 的 `tune uhq`/CQ 与 VideoToolbox `q:v` 随驱动/GPU 代际/macOS 版本变化；映射必须按代际测试，无法通过时把该代际移出支持清单。
2. **体积变大导致低收益跳过**：硬件编码文件更大，10% 节省门槛会跳过更多文件；保持门槛不降低是保守正确行为，但需要预检提示与后续评估“试编预判”是否值得。
3. **Apple HDR 元数据**：已按决策跳过 HDR 源；若未来要支持须重新评估 FFmpeg Trac #10844 的修复版本。
4. **ffmpeg 构建差异**：Windows 内置 Gyan 构建需确认 `hevc_nvenc`/`nvenc`、`-tune uhq` 等选项；macOS 用户构建需探测 VideoToolbox 编码器与 `-allow_sw`/`-prio_speed` 支持。
5. **CI 缺真实 GPU**：硬件路径的真实编码测试只能在实机或自托管 runner 执行；CI 只验证无硬件拒绝与软件路径回归，不能把跳过当验收。
6. **取消/超时/进度**：硬件编码也需要接入已有 `run_tool_progress` 机制，并验证取消能及时杀掉子进程、临时文件清理、源文件保留。
7. **10-bit SDR / 4:2:2**：初始策略保守跳过；是否放开需待对应后端实机回归后按新策略版本决定。
8. **笔记本 Optimus / 独显休眠 / 其他程序占用 GPU**：Windows 笔记本首次初始化 NVENC 可能唤醒独显或受电源策略影响；能力自检与运行失败需给出明确原因，不能假定所有 RTX 30+ 环境都可用。
9. **质量映射与校准样本**：公开参数只能作为起点；若无法在目标 GPU/macOS 组合上完成标定与验收，则将该组合移出支持清单，不能用未标定参数发布。
10. **单文件选择**：当前只有目录级任务入口；初始按方案 A 不新增单文件选择器，如需要“仅处理被跳过的 HDR 文件/指定单个文件”的快捷流程，需要单独评估 UI 与扫描/任务 API 的改动。
11. **硬件编码强制并发 1 对吞吐的影响**：硬件编码速度快，但单会话串行仍可能受 GPU 编码容量限制；后续若需提升多文件吞吐，必须重新评估会话上限与质量/稳定性，不在初始版本放开。
