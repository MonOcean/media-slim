# Changelog

## 1.0.1 — 2027-01-02

### Changed

- `quality-policy-v11`：在 720p 公开照片（高运动）、细文字/彩线、合成皮肤+痣、平滑渐变+噪点与 testsrc2 语料上重新标定视频源质量自适应参数，收紧阈值并收窄 CRF 范围：`lossless` 由 VMAF 95/93、SSIM 0.990/0.985、CRF 16–32 调整为 VMAF 96/94、SSIM 0.992/0.990、CRF 16–24；`general` 由 VMAF 93/91、SSIM 0.985/0.980、CRF 18–34 调整为 VMAF 95/93、SSIM 0.988/0.985、CRF 18–28。自动指标模式下同时要求 VMAF 与 SSIM 达标（显式指定单指标时仍按单指标），补足 VMAF 在高运动场景饱和、对细纹理/色带/色度不敏感的盲区；持久化与试样 manifest/UI 增加第二指标字段。
- 更新 `docs/QUALITY_POLICY_V11.md`、README/README_EN 质量预设说明与 CLAUDE/AGENTS/ARCHITECTURE/DEVELOPMENT 策略引用。

### Fixed

- 修复视频编码/播放的整体色阶偏移：源为 full range（`color_range=pc` 或 `yuvj*` 像素格式）时，FFmpeg 将 yuvj420p 隐式转换为 limited range 后又按 `-color_range pc` 标成 full，播放端按 full range 解码导致对比度/亮度偏移（解码 RGB 平均绝对误差约 9–10）。编码（最终整片/预览/参考片段/硬件）现显式加入 `-vf scale=in_range=full:out_range=full` 并输出 `-color_range pc`，电平与元数据保持一致。
- 修复 VMAF/SSIM 比较输入顺序颠倒：`build_metric_command` 旧实现把参考视频放第一个输入、预览输出放第二个，而 libvmaf/ssim 要求失真视频在前、参考在后；顺序颠倒会把 VMAF 分数抬高约 0.5–1.0（实测同一 pan 样本 CRF24：95.01 vs 94.15），导致选中过高的 CRF 并误判质量达标。现按正确顺序传参并新增回归测试。

## 1.0.0 — 2027-01-02

### Fixed

- 修复视频试样对比图有概率不是同一帧：原片流复制片段保留 B 帧起始偏移而重编码片段 `start_time` 不同，旧逻辑按相同时间戳分别抽帧会在边界处落到相邻帧；现按解码帧序号从原片与压缩片段配对抽取（帧数不一致按共同帧序并提示，统计失败才回退时间戳并警告）。
- 修复视频试样对比图细节明显劣于正式成片：试样试编码选择与试样片段编码此前强制使用 `ultrafast`，与正式任务的 x265 preset（`lossless` 默认 medium、其他默认 fast，或用户显式选择）不一致；现试样沿用正式任务解析后的 `x265_preset`（Web API/UI 透传），对比图与正式编码画质一致。

## 0.7.12 — 2027-01-01

### Changed

- `quality-policy-v10`：视频源质量自适应接入预检与最终编码——取消按像素数/bppf 档位把有效 CRF 压到 18/20 的规则（`low_quality`/`custom` 严格保持基线）；`lossless`/`general` 开启自适应时预检调用 `video_quality.select_video_target` 对源视频抽段做真实试编码 + VMAF/SSIM 选择最高可行 CRF / 硬件原生参数，预估节省低于门槛时预检直接 `SKIPPED LOW_GAIN`，试编码失败/超时/无指标支持/取消回退基线不失败任务；硬件编码预览与最终整片共用同一真实后端与原生参数（NVENC cq / VideoToolbox q:v），结果持久化到 `effective_params_json` 与预检 `video_quality_selections`；试样复用同一选择逻辑并展示选择原因/指标/回退提示。
- 更新 `docs/QUALITY_POLICY_V10.md`、README/README_EN 质量预设说明与 CLAUDE/AGENTS/ARCHITECTURE/DEVELOPMENT 策略引用。

### Fixed

- 修复 Windows 兼容性问题：根目录锁 entry 文件改为内容区（`[0, 8192)` 零填充写入规范路径）与锁字节（偏移 8192）分离的固定布局，解决 Windows 强制字节锁导致内容读写失败、目录冲突检测失效的问题；VMAF JSON 的 `pooled_metrics` 均值/调和均值若与逐帧分数范围矛盾（部分 ffmpeg/libvmaf 组合会输出异常 pooled 值）则忽略并回退逐帧计算结果，避免误判质量阈值；相对路径回归测试改用临时目录内相对文件名以兼容跨盘符。
- 视频源质量自适应 VMAF 运行期计算失败（如滤镜存在但缺少默认模型/日志解析失败）且尚无已验证候选时，自动切换到 SSIM 从头重评（共享同一总预算、仅切换一次），SSIM 也不可用/失败才回退基线；显式指定 VMAF 或超时/预算耗尽不切换。主搜索与边界确认中后续候选超时/异常时保留已实测通过候选（仅尚无已验证候选时回退；取消仍中止并传播），不再丢弃已验证结果。
- 修复视频源质量自适应时长口径：抽段与体积外推优先使用视频流时长而非可能被尾部更长音频/字幕拉长的容器时长；抽不到有效帧的 0 帧段（如 ffmpeg 成功写出损坏空 MKV）跳过而非整段回退，全部无有效帧回退 `zero_frames`，无视频流回退 `no_video_stream`，超短视频安全处理。
- 修复 SSIM 仅有摘要行时 `frames=0` 被实测校验拒绝的问题：以参考片段帧数补齐后继续参与阈值判断与多段合并（`min_window == mean`）。修复 NVENC 预检持久化的 `video_nvenc_tune` 未被最终整片编码读取的问题（最终编码优先沿用已持久化的 `hq`/`uhq`，后端不匹配/非法值才重新探测）；修复结果表跳过项不显示“预估低收益跳过”的 UI 提示。
- 预检取消接入：`create_and_prepare` 接受 `cancel_check` 并同时轮询任务 `cancel_requested`，扫描/逐文件分析/视频试编码（含试样 `create_sample` 的 `cancel_check`）均可取消；取消预检将任务与未开始项标记 `CANCELLED`、清理临时预览目录，不产生输出、journal、清理或删除源。Web 异步预检新增 `POST /api/prepare/cancel/<taskId>` 与“取消预检”按钮，`/api/jobs/<id>/cancel` 在 `PREFLIGHTING` 时设置 `cancel_requested`。
- 预检 JSON 的 `video_quality_selections` 明细截断为最多 20 条（保持 `video_quality_selection_count` 完整总数、`video_quality_fallback_count`/`video_quality_skipped_count` 完整计数并新增 `video_quality_selections_truncated` 标记与 warning）；完整逐文件记录仍在 `effective_params_json` 与任务报告。
- 修复视频源质量自适应 VMAF/SSIM 比较的时间戳归一化错帧：旧 `setpts=N/FRAME_RATE/TB` 在 Matroska 参考片段（timebase 1/1000）与 MP4 预览（1/12800）之间因浮点取整产生 1ms 级 PTS 差异，framesync 错配部分帧导致 VMAF 假性跌到 ~34（SSIM 同步偏低），使本可通过阈值的源被误回退基线；改为 `settb=AVTB,setpts=N` 按帧序号统一整数时间戳（新增真实 ffmpeg 回归测试）。
- 预检低收益跳过增加 5 个百分点估算误差安全余量（`PREFLIGHT_LOW_GAIN_MARGIN = 0.05`，默认 10% 门槛下预检跳过线为 5%），避免抽段预览码率系统性偏高于整片实际（实测整片输出低约 4%–6%）时误跳过仍有收益的视频；介于保守线与门槛之间继续整片编码并按真实体积判定；示例/试样提示同步更新。
- 视频自适应预览与指标比较支持相对源路径（先解析为绝对路径再切换临时工作目录），并抽出 `_persisted_hardware_native_params` 显式覆盖旧任务/跨后端不匹配回退路径。
- Web UI 预检面板与结果表展示视频源质量自适应选择/回退/低收益跳过摘要；修正 `docs/DEVELOPMENT.md` 与 `hardware.py` 中“硬件编码未启用/仅检测”的过时说明。
- PNG/TIFF 等源经 cwebp 编码丢失 EXIF/XMP 时，使用 ExifTool 将源元数据写入临时 WebP 并校验图像数据块摘要不变后再按原基线复核，修复 `METADATA_MISMATCH missing=[IFD0/ExifIFD...]`。
- 新增 `MediaSlimData/logs/mediaslim.log` 运行日志（滚动文件 + faulthandler 崩溃栈 + 未捕获异常钩子），记录任务开始/结束、清理阶段及每个 F8 清理文件，便于崩溃/杀毒软件中断后定位。
- 重复分析/特征提取支持异步任务取消（API 与界面取消按钮），并引入根目录级互斥锁协调压缩、特征提取与重复分析，按路径重叠（父子/子孙目录，如 A 与 A/B、A/B/C）阻断并发冲突；特征提取取消时回滚本次事务。

## 0.7.10 — 2027-01-01

### Changed

- `quality-policy-v9`：`lossless` 预设 JPEG 且开启源质量自适应时，改用保守的块细节能量查表（JPEG draft 解码并缩放至长边 ≤1024px 的 `blk_p75`：≤1→98、≤10/≤50→93、≤150→92、≤500→88、>500→85）替代 v8 的“源 JPEG 估算 quality + 15”上限公式；标定集 184 张公开/合成原图、1152 个 JPEG 采样点（q60/70/80/90/95/99，含高分辨率/UI/灰度/噪点补充样本及 4:4:4/4:2:2 变体），表值取视觉对等目标 q 的 95 分位。
- 取消图片 lossless 预设按 JPEG 估算 quality ≥ 90 的 `SOURCE_ALREADY_GOOD` 硬跳过，是否提交改由实际输出体积与最小节省门槛判定（视频跳过规则不变）；`EffectiveQuality` 新增 `source_detail_p75` 记录查表输入细节分。

## 0.7.9 — 2026-12-31

### Changed

- `quality-policy-v8`：源质量自适应下调目标 quality 时，WebP 目标不再直接取源 JPEG 估算 quality，而是先加 15 跨编码器余量（`ADAPTIVE_SOURCE_QUALITY_MARGIN = 15`，例如源估算 80 → 上限 95）再受基线 - 20 下限约束，避免等数值 WebP quality 相对 JPEG 造成的局部细节明显丢失；若提高后达不到低收益门槛则跳过并保留源文件。

### Fixed

- 重复分析重新提取特征时按路径 + 大小 + mtime 跳过未变化文件，不再逐一计算 MD5，只对新增/修改/缺失部分做 diff 更新；仅 mtime 变化的同内容文件会刷新记录的时间戳。
- 只读重复分析忽略磁盘上已不存在的文件（用户手动清理后不会继续出现在完全重复/相似候选与文件列表中），且不修改特征库；结果新增 `excludedMissingFiles` 计数并在界面提示。
- 重复分析性能优化：图片相似候选改用 64-bit pHash 分块多索引（鸽巢原理保证阈值内不漏配）替代全量两两比对，预计算宽高比；视频关键帧批量读取并缓存整数 pHash，按视频时长排序缩小候选配对范围；同时校验结果与全量两两算法一致。
- 特征提取性能优化：视频特征改用轻量 ffprobe（仅 streams/format，跳过首帧 side data 与码率估算），按并发余量并行抽取 5 个代表帧；同批次相同内容只计算一次特征，新副本复用当前库/祖先库已有内容特征；donor 查找改为启动时预建索引（避免逐文件扫库）；大批量进程池按块派发；pHash DCT 内积改用 C 层 `map(operator.mul)` 实现且结果逐位一致。

## 0.7.8 — 2026-12-31

### Changed

- `quality-policy-v7`：源质量自适应下调目标 quality 时设下限为基线（预设档位）- 20（`ADAPTIVE_IMAGE_QUALITY_FLOOR_MARGIN = 20`，如 lossless 预设 95 最低 75），避免低质量源 JPEG 估算把目标 quality 拉到 50 等过低值；`source_quality_bound` 记录实际生效的上限。

### Fixed

- 修复 cwebp 仅保留第一个标准 EXIF/XMP APP1 段导致的 `METADATA_MISMATCH`：当 JPEG 含重复或非标准 EXIF/XMP 段时，用 ExifTool 将源文件合并元数据重建到临时副本后再编码，并按原始基线重新完整校验。
- 修复 EXIF 布局偏移字段（如 `InteropIFD:OtherImageStart` / `ExifIFD:OtherImageStart`）在 JPEG→WebP 容器切换后被误判为元数据改变的问题；对应长度与内嵌数据仍参与校验。
- 修复 BMP 源文件必然 `ENCODE_FAILED` 的问题：cwebp 不支持 BMP 输入，改为 Pillow 无损解码为临时 PNG 后交给 cwebp；无损预设继续对原始 BMP 逐像素校验。

## 0.7.7 — 2026-12-31

### Changed

- 扫描与预检进度与性能优化：`scan_tree` 并行读取媒体文件头并支持进度回调；`/api/prepare` 新增 `async` 模式与 `/api/prepare/status/<taskId>` 轮询接口，新任务页显示扫描/分析/收尾进度条；预检分析并发遵循任务并发设置（上限 8）。
- 试样选择改为有界扫描：图片/视频试样最多扫描 4000 个目录项或 2 秒（超限时提示），并限制图片尝试数与视频探测数，大目录下不再遍历整个文件夹。

### Fixed

- 修复有界扫描预算未覆盖跳过条目、嗅探阶段超时可被慢速读取无限阻塞的问题；试样探测次数不再被已存在输出/冲突文件占用；预检分析并发改为遵循任务并发设置（上限 8）。

## 0.7.6 — 2026-12-30

### Changed

- 特征提取多并发优化：大批量特征计算（≥ 64 项且并发 > 1）改用 `ProcessPoolExecutor` 绕过 Python GIL；提取过程通过 `FingerprintStore.batch()` 延迟批量提交 SQLite 写入，避免逐行 `synchronous=FULL` fsync；CLI/GUI 入口调用 `multiprocessing.freeze_support()` 以支持打包应用。

## 0.7.5 — 2026-12-30

### Changed

- `quality-policy-v6`：`lossless` 预设且启用源质量自适应时，JPEG 的有效 WebP quality 会按源 JPEG 量化表估算 quality 上限动态下调（`EffectiveQuality.source_quality_bound`），以“视觉相对源无损”为目标，避免用高于源画质的 quality 重编码导致体积增大；其他预设与视频规则不变，自适应关闭时仍使用基线。

### Added

- 重复分析的特征提取增加进度条：`extract_features` 支持进度回调（扫描 → 校验/复用 → 计算 pHash/代表帧 → 完成），Web API 新增 `async` 模式与 `/api/features/extract/status/<taskId>` 轮询接口，重复分析页实时显示进度百分比与当前文件。

## 0.7.4 — 2026-12-30

### Changed

- Release 工作流新增 macOS arm64 构建任务（`macos-latest` 上校验 arm64 后构建 onedir `.app` 并打包 `MediaSlim-<版本>-macos-arm64.zip`），与 Windows 资产一起发布。

## 0.7.3 — 2026-12-30

### Changed

- 独立应用的所有运行数据、缓存与临时文件统一写入可执行文件同级 `MediaSlimData/`（macOS 为 `.app` 同级；含 `tmp/` 与 WebView `cache/`），不再写 `%LOCALAPPDATA%`、`Application Support` 或系统临时目录；Python `tempfile` 与子进程 `TMP`/`TEMP`/`TMPDIR` 同步重定向。打包默认改为 onedir 目录包（避免 onefile 启动时向系统临时目录解压），Windows 发布 zip 布局调整为 `MediaSlim/MediaSlim.exe`。
- 预检空间估算改为分段经验模型并输出区间：图片按格式/估算 JPEG quality 与预设估算；视频分离流复制的音频/容器字节，按源编码 bppf、分辨率/帧率/时长、有效 CRF、x265 preset、硬件后端与 10-bit 调整目标码率；UI 显示“预计可省”区间，空间峰值与可用空间检查改用保守高界，并明确标注为估算。
- Windows 打包加固以降低杀毒软件误报：PyInstaller 固定 `--noupx`，补充 PE 版本资源与 manifest（`asInvoker`、`longPathAware`）；Release 工作流支持通过 `WINDOWS_SIGNING_CERT_PFX_BASE64` / `WINDOWS_SIGNING_CERT_PASSWORD` 配置可选的 Authenticode 签名。

## 0.7.2 — 2026-12-30

### Added

- 视频编码中途低收益早停：编码进度 ≥ 10% 且已编码 ≥ 30 秒后按临时输出大小预测最终节省率，低于任务门槛减 5 个百分点安全余量时提前中止 ffmpeg、删除临时文件并以 `SKIPPED / LOW_GAIN` 保留源文件；未触发早停仍按真实输出大小判定，不改变有效 quality/CRF，也不触发提交或清理。

### Fixed

- 修复视频流 `name` 标签在转换为 MP4 后丢失导致 `METADATA_MISMATCH` 的问题：将源流 `name` 映射为 ffmpeg 流 `title` 元数据以写出轨道 `udta/name` atom；对于 MP4 封装无法保留的流级 `title`、`name`+`title` 冲突及 QuickTime 语言后缀轨道名（`name-<lang>`/`title-<lang>`），在预检阶段以 `VIDEO_METADATA_UNSUPPORTED` 分组跳过并保留源文件，不再编码后误报元数据缺失；试样模式同步跳过。
- NVIDIA NVENC 自检在驱动/GPU 运行时不支持 `-tune uhq` 时自动回退到 `hq` 重试并缓存所选 tune，避免硬件加速被永久判为不可用。

## 0.7.1 — 2026-12-30

### Fixed

- 修复 Windows NVIDIA NVENC 硬件编码自检在 RTX 30/40/50 系显卡上必然失败（`Invalid argument`）的问题：自检合成画面由 `128x72` 调整为 `256x144`，满足 Turing 及更新架构 HEVC 编码最小宽度 129 px 的要求；同时放宽自检错误详情截断长度，避免真正的 NVENC 初始化错误行被尾部线程错误覆盖。

## 0.7.0 — 2026-12-30

### Changed

- 移除 Linux 支持，仅支持 Windows 和 macOS：不支持平台在 CLI/平台适配入口明确拒绝；CI 改为 Windows，Release 流程移除 Linux 构建与打包；文档与数据目录说明同步收敛。
- 硬件编解码 Phase 1（能力检测与选项）：Windows NVIDIA RTX 30+ / macOS Apple M1+ 支持清单与能力自检；高级选项新增“视频编码方式”（默认软件 x265，硬件加速自动检测），硬件模式强制单任务并发 1；预检对硬件不可用或转换后端未启用给出明确阻断（引擎拒绝静默回退软件），并按原因分组展示所有跳过文件（Web UI/CLI/预检 JSON/报告）。Phase 2 已接入硬件解码路径（Windows `-hwaccel cuda` / macOS `-hwaccel videotoolbox`）；Phase 3/4 接入硬件编码路径（NVENC `hevc_nvenc` / Apple `hevc_videotoolbox`）与 `quality-policy-v5` 社区基线映射 `community-hardware-v1`（standard / lossless 略保守上调），编码参数 `p7 + tune uhq/hq + rc vbr + cq` 与 `-profile:v main -q:v -b:v 0 -allow_sw 0 -realtime 0 -prio_speed 0`；硬件模式仅支持 H.264/HEVC、8-bit 4:2:0 SDR 源，HDR/10-bit/其他编码直接跳过并保留源文件；输出校验继续软件解码、硬件模式强制单并发；试样模式同步支持 `video_encoder`（硬件可用时使用同一硬件后端，HDR/不支持格式回退软件预览并提示）；macOS Apple M2 本机硬件解码+编码已验证，Windows NVIDIA RTX 30+ 实机验收仍待补齐。

## 0.6.0 — 2026-12-30

### Changed

- `quality-policy-v4`: 视频默认 x265 preset 调整为 lossless=`medium`、其他预设=`fast`（原为 slow/medium），并新增任务级视频编码速度选项（`veryslow`..`ultrafast`，默认自动），在高级选项、Web API（`x265_preset`）与 CLI（`--x265-preset`）中可配置；旧任务迁移保持原映射。
- 单任务文件并发默认值按模式区分：图片 8、视频 1（原统一为 2），前端高级选项随模式切换默认值，仍可手动覆盖为 1–16。

### Fixed

- 视频编码改用 ffmpeg `-progress pipe:1` 实时解析进度：任务总进度按文件内编码百分比平滑推进，活动文件行显示“转换中 N%”，并记录 attempts 的真实开始/结束时间。
- 修复长视频编码在 1 小时固定超时后被中止、且错误信息被截断成 ffmpeg 命令而看不出“超时”的问题：编码超时上限提升至 24 小时，超时错误明确标注并附带 stderr 尾部，同时记录失败尝试。
- 修复取消任务后长时间卡在“正在取消”且 CPU 继续满载：取消请求现在会轮询中止正在编码/校验的视频子进程，丢弃临时文件并将该项标记为 CANCELLED，源文件保留、不提交、不触发清理，任务随后立即进入已取消终态。

## 0.5.0 — 2026-12-29

### Added

- `quality-policy-v3`: visual-lossless `lossless` default preset, `general`, `low_quality`, `custom`; skip already reasonably compressed sources; lossless WebP with pixel verification; configurable minimum-saving ratio (default 10%) exposed in UI/API/CLI.
- Trash cleanup mode (`cleanup=trash`) moving originals to sibling `<root>-trash` with F8/journal recovery and no automatic release of released bytes.
- Risk warnings for non-lossless presets; source-quality adaptation explanations; aggregated preflight metadata-loss display with default-allowed metadata override.
- Active-task newest-first progress table with auto-follow, failure report, pending pause/cancel states, destructive-action confirmations, and bounded job detail payloads for 10k+ file libraries.
- Faster samples: adaptive 2–10s video preview, fast sample presets; visible blue comparison divider and fullscreen zoom/pan viewer; auto refresh on parameter changes with requested-to-effective adaptive quality display.
- Duplicate analysis: WebP feature indexing, directory-tree results with collapsed cross-directory similar groups, clickable folders opening the system file manager, configurable feature-extraction concurrency (default 8).
- Sampled packet-bitrate estimate (start + middle, 60s budget), bundled sample test media in `tests/sample_media/` and release archives.

### Fixed

- Windows: cwebp output via stdout, ExifTool CRLF ready markers, hidden subprocess consoles, Tk/PowerShell folder pickers, long/Unicode temp path handling, UNC paths, forced desktop exit and child-process cleanup.
- Metadata comparison ignores layout-derived `IFD1:ThumbnailOffset` while still verifying thumbnail data.
- UI version display with source revision and disabled stale asset caching; corrected documented module launch command.

## 0.4.1 — 2026-12-29

### Fixed

- Windows folder picker did nothing in the native client: pywebview 6 removed the module-level `create_file_dialog`, so both the new-job and duplicate-analysis pickers now use the window's `create_file_dialog(FileDialog.FOLDER)` (with legacy constant fallback).
- Duplicate-analysis picker no longer flashes a console window: it uses the native pywebview dialog, and the browser fallback runs PowerShell with hidden/no-console flags.
- Default preset is now `lossless` (visual lossless) across the web form, CLI, Web API, sample mode, and engine defaults.
- Simplified the desktop UI copy: removed the hero tagline, decorative kickers, step/privacy descriptions, and long helper paragraphs; kept functional risk warnings and preflight results.

## 0.4.0 — 2026-12-29

### Added

- Native pywebview desktop client (`mediaslim-gui`) and faster conversion pipeline: thread-local persistent ExifTool sessions, merged single-call ffprobe metadata/first-frame probing, and parallel digest/metadata/probe work per file without lowering quality/CRF or concurrency safety.
- WebP metadata pre-scan consent at preflight: WebP-incompatible fields (IPTC/Photoshop/File:Comment) must be explicitly allowed per job; unknown fields and other required metadata still fail or skip.
- Sample comparison mode: top-5 images or one 1-minute video clip cached under the app data directory, with side-by-side comparison and parameter apply.
- `quality-policy-v2` presets: `lossless` (visual lossless: WebP q95 / method 6, HEVC CRF 18 / slow), `general` (82/24), `low_quality` (75/27), `custom`. Removed legacy `recommended` / `high` / `smaller`.
- Visual-lossless safeguards: skip JPEGs with estimated quality ≥ 90, HEVC/AV1/VP9 and high-bppf (≥ 0.15) videos; lossless WebP for PNG/BMP/TIFF with byte-for-byte pixel verification; preserve 10-bit/HDR colour metadata and copy audio with profile/bitrate verification.
- Risk warnings in UI, preflight warnings, and CLI when a non-lossless preset is combined with deleting or trash cleanup.
- Trash cleanup mode (`cleanup=trash`): successful originals move to a sibling `A-trash` directory preserving relative paths, never overwrite, record `trash_path`/`trashed_bytes`, release 0 bytes, and reconcile through F8 journals/recovery.
- English README (`README_EN.md`) and a storage-saving section for digital hoarders.

### Changed

- `quality-policy-v2` replaces `quality-policy-v1` in reports/snapshots; v1 tier thresholds and 15%/20% low-gain gates remain unchanged.
- `cleanup=trash` uses the same F8 verification gates as deletion and is supported by `retry-cleanup` and recovery.
- Docs updated: `docs/QUALITY_POLICY_V2.md`, README (Chinese/English), ARCHITECTURE, DEVELOPMENT, AGENTS, CLAUDE.

### Tests

- **167 Python tests** covering presets/lossless skip rules, lossless WebP pixel verification, audio metadata strengthening, trash path/F8/recovery, and bilingual UI labels.

## 0.3.0 — 2026-12-28

Python cross-platform implementation (replaces the legacy .NET/WPF line).

### Added

- `mediaslim/` Python 3.11+ package at the repository root: pure quality/path/state/metadata core, SQLite `jobs-python.db` store, scan/preflight, image WebP + video HEVC pipeline, reports, journal recovery, and CLI.
- Cross-platform filesystem adapters (Windows / macOS / POSIX) behind one port; real root write/delete probe instead of OS-specific .NET file calls.
- Local Flask web UI: New task, Current task, History, Duplicate analysis. Preview → preflight → start, progress, per-file states, pause/resume/cancel, batch `run-jobs`.
- Journal intents persisted before F5 commit and F8 delete; crash recovery reconciles completed commits/cleanups and restores source backups when needed; forward-recovery of a commit requires a passed metadata proof, otherwise same-name backups are rolled back; recovery never starts a new delete automatically.
- Per-job `manifest.json` + `manifest.csv` reports; real cwebp EXIF/XMP and ffmpeg 10-bit HDR HEVC capability self-tests.
- F8 re-verifies the persisted metadata-check record plus source/output digests and re-hashes both files before deleting. `retry-cleanup` retries only CLEANUP_FAILED items of an uncancelled PARTIAL job without re-encoding.
- Per-root `file-fp.db` feature catalog, read-only exact/image/video duplicate candidate analysis, JSON/CSV export, and a Duplicates tab. Child roots reuse admitted fingerprint rows from ancestor databases.
- Exclusive cross-process job lock (fcntl / msvcrt); bounded analysis, per-task file concurrency and multi-job `run-jobs --parallel`.
- PyInstaller build script; macOS arm64 one-file `.app` built and smoke-tested, including a full prepare → convert → report run.
- Repository layout: Python package and tests live at the top level (`mediaslim/`, `tests/`). Removed legacy .NET/WPF source, tests, solution, installer, .NET scripts/workflows, pinned .NET toolchain, and old-only docs. README/DEVELOPMENT/ARCHITECTURE now document the Python implementation only.

### Fixed

- `Filesystem.write_new_file()` no longer unlinks a pre-existing target when `O_EXCL` fails; the probe cleanup also only touches files it created. Found by the new platform adapter contract tests.

### Tests

- **121 Python tests** (core policy/path/metadata port, adapters, store, engine, interruption/pause, recovery, duplicates, web API/CLI, tool self-tests; includes F8 digest/metadata-check gates).
