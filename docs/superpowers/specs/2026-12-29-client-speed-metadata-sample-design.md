# 客户端化、同并发提速、元数据预扫许可与试样模式设计

日期：2026-12-29
状态：待用户确认

## 1. 目标与动机

当前 v0.3.0 有四个用户确认的问题，本设计一次覆盖：

1. **客户端程序**：打包后启动 Flask 并打开系统默认浏览器，不是独立客户端窗口。用户选择 pywebview 方案。
2. **转换速度**：在**并发参数相同**的前提下，通过减少非编码开销把吞吐至少翻倍；**不得降低画质 / CRF / 编码预设**。并发默认值不因本次改动而变化。
3. **WebP 元数据**：IPTC IIM 与 Photoshop IRB 字段无法写入 WebP。用户要求**不做事中逐文件审批**：在**预扫/预检阶段**一次性提示所有会丢失的字段；用户许可则忽略这些不兼容字段继续压缩，不许可则把不兼容的文件逐个跳过，其余文件照常转换；运行过程中不再要求用户操作。
4. **试样模式**：先做轻量对比再跑完整任务。图片取 **top 5**，视频取**一个**；左右对比后让用户调整参数。

## 2. 非目标 / 反目标

- 不通过提高默认并发、降低 quality/CRF、改用更快的 x265 preset、或硬件编码来达成速度目标。
- 不静默丢弃元数据；不把 missing/changed 字段当作 OK；不削弱 `MetadataComparer` 对非许可字段的严格校验。
- 不修改源文件、不占用正式输出名、不触发清理、不写 F5/F8 journal 来完成试样。
- 不实现硬件编码校准、签名/公证、托盘/通知等已知未完成项。
- 不把 `.tools/`、`.work/`、`artifacts/`、真实媒体或测试临时目录提交进仓库。

## 3. 硬约束

沿用 `AGENTS.md` 的安全底线，其中第 3 条需按本设计明确修订：

- 仅允许忽略**预扫时检测到且用户明确许可**的 WebP 容器不支持字段（当前为 `IPTC:*`、`Photoshop:*`、`File:Comment`，由 `find_fields_unsupported_by_webp` 判定）。
- 许可必须是任务级持久化设置，绑定预扫得到的字段集合；运行时重新读取源元数据，只忽略该集合内的字段。出现预扫未列出的字段、源快照变化或任何其他 required 字段缺失/改写 → 失败或跳过，不提交、不清理。
- 其余字段继续按 `compare_images` 严格比较；F8 前仍要求 `metadata_checks.passed=1` 且摘要一致。
- 试样输出只存在于应用数据目录缓存，永不成为 `final_output_path`，不参与 F0–F8、报告统计或清理。
- `metadata_checks` / 报告必须记录被忽略字段，便于审计。

## 4. 客户端（方案 A：pywebview 原生窗口）

### 设计

- 新增依赖 `pywebview`（`pyproject.toml` dependencies），各平台按 pywebview 要求提供系统 WebView 运行时；Linux 需 GTK/Qt 系统库，写入文档。
- 新入口流程（`mediaslim/gui.py` 或新 `mediaslim/client.py`）：
  1. 解析 `AppPaths`（沿用 `app_paths.py`）。
  2. 在后台线程启动现有 Flask app（仅绑定 `127.0.0.1` 随机空闲端口，`use_reloader=False`）。
  3. 创建 pywebview 窗口加载 `http://127.0.0.1:<port>/`，尺寸/最小尺寸合理；关闭窗口即退出进程，后台 server 为 daemon。
  4. 启动失败时用原生消息框/标准错误输出原因；**不静默退回浏览器**。
- 文件夹选择优先接入 pywebview 原生对话框（js_api），保留现有 `_pick_folder` 作为兜底。
- 保留 `mediaslim ui` 的浏览器模式供开发/CLI 使用；打包入口 `launcher_gui.py` → `mediaslim-gui` 默认使用原生窗口。`MEDIASLIM_NO_BROWSER` 等旧环境变量不再决定客户端形态。
- PyInstaller 构建脚本补齐 pywebview 平台后端隐藏导入/资源；macOS 本地跑通 `.app` 启动冒烟；Windows/Linux 构建验收列为待办，不声称完成。

### 测试

- 单元测试 mock `webview.create_window/start`，验证客户端入口创建窗口、不调用 `webbrowser.open`，端口绑定 `127.0.0.1`。
- 现有 Flask API 测试不变；Web 前端改动见第 6、7 节。
- 手动冒烟：`python3 -m mediaslim-gui` / 打包产物打开独立窗口，可完成目录选择、预检、运行、试样对比。

## 5. 同并发提速（不降画质）

### 现状瓶颈（本机 8 核实测）

- 12 张 1600×1200 合成 JPEG、keep 策略：并发 2 = 1.32s，并发 4 = 0.70s，并发 8 = 0.59s。提升并发不属于本次方案。
- 每张图片串行执行：源 SHA-256、**两次 ExifTool 进程启动**（源/输出各一次，本机约 55ms/次）、cwebp（约 110ms）、Pillow 输出探测、输出 SHA-256。
- 视频每文件存在重复 `ffprobe`：预检一次 `probe_video`（内部两次 ffprobe）、转换时再次 `probe_video`；编码 `libx265 medium` 占主导，完整解码校验另跑一次。

### 设计

保持 quality/CRF、cwebp `-q/-m`、x265 preset、低收益阈值、并发数含义全部不变，只优化非编码开销：

1. **ExifTool 常驻会话**（`mediaslim/exiftool.py`）：
   - 实现线程专属的 `ExifToolSession`（`-stay_open True -@ -` + `-execute` 协议，带超时、进程退出检测、关闭清理），单次读取源/输出元数据不再启动进程。
   - 每个转换工作线程/预扫线程使用独立会话，线程间不共享；异常/超时需要时杀掉并回退一次 one-shot 子进程读取，保证结果可靠。
   - `tool_selftests.py` 可继续用一次性调用；自检与真实读取逻辑保持同一解析。
2. **文件内并发 I/O**（不改外部工具参数）：
   - 编码前：源 SHA-256 与源元数据/视频 probe 并行，全部完成后再编码；快照校验语义不变。
   - 编码后：输出元数据读取、输出尺寸/probe、输出 SHA-256 并行；视频的解码校验与 probe/摘要并行；全部成功后再比对/提交。
   - F8 清理：最终输出摘要与清理目标摘要并行计算；全部 F8 前置校验保留。
   - 可用同一 job 的有界线程资源或小线程池完成文件内并行；不增加同时处理的文件数上限。
3. **减少重复探测**：
   - `mediaprobe.probe_video` 合并 ffprobe 调用：一次调用同时取 format/streams/chapters + 首帧 side data（`-read_intervals %+#1 -show_frames`），解析逻辑保持字段等价；用现有视频样本测试验证 HDR/旋转/章节结果不变。
   - 转换前源文件新鲜 probe 仍保留（不直接信任预检快照），只去掉进程次数。
4. **预扫开销控制**：新增的预检元数据读取全部走常驻 ExifTool，并与现有分析池并行；不增加每文件外部进程数。

### 验收与诚实边界

- 使用同一合成媒体、相同并发（至少并发 1 和 2）记录改造前后耗时；图片批量目标 ≥2x 吞吐。
- 视频在 `compact` 约束下只减少 probe/摘要/校验的额外开销；x265 编码仍占主导。若实测无法达到 2x，按实际数字汇报，不通过改 preset/CRF 或提高并发凑数。
- 新增测试：常驻会话与 one-shot 输出一致；会话异常回退；并行摘要/校验结果与串行等价；ffprobe 合并后 HDR/旋转/章节元数据比较测试通过。

## 6. 元数据预扫许可

### 数据模型

- `jobs` 新增列 `allow_metadata_loss INTEGER NOT NULL DEFAULT 0`。`JobStore.__init__` 对既有 DB 检测缺列并 `ALTER TABLE` 迁移，更新 `JOBS_COLUMNS`。
- `items.extra_json` 写入 `{"metadata_unsupported": [...排序字段...]}`（预扫结果）；不改变现有列语义。
- `metadata_checks` 新增列 `ignored_fields_json TEXT NOT NULL DEFAULT '[]'`（同样增量迁移）；`save_metadata_check`/`get_metadata_check` 支持记录。
- `MetadataComparer`/`compare_images` 新增可选参数 `ignored_fields: Iterable[str] | None = None`：只跳过调用方明确传入的字段；默认行为与现有完全一致；`changed`/`missing` 中过滤这些字段；不改变其他比较规则。只允许引擎传入预扫确认过的 unsupported 字段。

### 预扫与预检流程

1. `create_and_prepare(..., allow_metadata_loss: bool = False)`（CLI `--allow-metadata-loss`，Web/客户端预检 API 同名字段）。
2. 图片任务在 `_analyze_item` / 分析池中读取每个候选的 ExifTool 元数据，计算 `find_fields_unsupported_by_webp`，写入 `items.extra_json`；读取失败按元数据不可验证处理：该 item 标记失败/跳过（`METADATA_READ_FAILED` 或 `SOURCE_UNREADABLE`），不进入转换与清理。
3. `_build_preflight` 输出：
   - `allow_metadata_loss`；
   - `metadata_unsupported_count`；
   - `metadata_unsupported_items`: `[{item_id, relative_path, fields}]`；
   - `metadata_unsupported_total_fields` 或按项列表。
   预检本身不因存在可忽略字段而阻断（空间/工具/探针原因仍阻断）。
4. 预检界面/CLI 明确提示：列出每个文件将丢失的字段，并说明“许可则忽略这些字段并压缩；不许可则这些文件逐个跳过，其余文件照常处理”。用户许可时把 `allow_metadata_loss` 置为 true（准备阶段提交或提供更新 API，仅允许在 `DRAFT`/`READY` 状态修改）；不许可保持 false。运行过程中不再交互。

### 转换阶段

- `_convert_image` 重新读取源元数据得到当前 unsupported 字段集合：
  - 当前集合为空：按原严格流程转换。
  - 当前集合非空且 `allow_metadata_loss == false`：`SKIPPED METADATA_UNSUPPORTED`（保留源、不编码），与现行为一致。
  - 当前集合非空且 `allow_metadata_loss == true`：
    - 与预扫记录的集合比较；若出现预扫未列出的字段（或源快照不一致），按未获许可处理 → `FAILED`（`METADATA_UNSUPPORTED` / `SOURCE_CHANGED`），不提交、不清理；
    - 否则以 `ignored_fields=当前集合` 调用 `compare_images`，其余必需字段仍严格校验；通过后 `save_metadata_check(..., passed=True, ignored_fields=...)`；
    - 失败（其他字段缺失/改写）→ `FAILED METADATA_MISMATCH`，不提交、不清理。
- 报告（`report.py`）与 item 详情展示 `ignored_fields` 和被跳过的字段；不把被忽略字段写成“校验通过”的完整字段集。
- 更新 `AGENTS.md` 第 3 条，明确唯一的新例外：预扫检测 + 任务级用户许可 + 字段集合绑定 + 审计记录；其余规则不放宽。

### 测试

- `compare_images(..., ignored_fields=...)` 只忽略指定字段；未指定字段缺失/改写仍失败。
- 预检检测并展示字段；`allow=false` 时只有不兼容文件被单独跳过，兼容文件正常转换/清理；`allow=true` 时不兼容文件转换成功、metadata_check 记录 ignored fields、F8 正常；其他字段被改写仍失败。
- 预检后源文件新增不兼容字段或变化 → 不提交不清理。
- 既有 `test_iptc_metadata_is_skipped_before_encoding` 在默认 `allow=false` 下仍通过。
- CLI/API 设置与迁移测试（含从旧 `jobs-python.db` 升级）。

## 7. 试样模式

### 选择规则

- 图片：从扫描得到的可处理图片候选中按 `source_size` 降序取 **top 5**（并列按 `relative_path`），不足 5 个取全部；跳过预检会直接排除的项（如目标已存在、动画）。
- 视频：取最大的 1 个可处理视频候选（跳过明确不支持的特性）；若源时长 > 60s，随机选 1 分钟区间（记录 start/end 以便界面显示），否则取全片。
- 试样只读扫描，不写 `file-fp.db`，不创建 job/item/journal 记录。

### 执行与缓存

- 新模块 `mediaslim/sample.py`，缓存目录 `AppPaths.root/samples/<sample_id>/`（应用数据目录内，绝不在源目录）。
- 图片样例：按当前 quality 预设/基线/自适应计算有效 quality，调用与正式转换完全相同的 cwebp 参数输出到缓存；返回源/输出大小、质量参数、WebP 不兼容字段提示（预览可忽略这些字段，仅作展示，不写任何 metadata proof）。
- 视频样例：
  1. 先从源视频随机 1 分钟流复制（`-ss`/`-t`，stream copy，失败时可精确重编码片段）到缓存 `original.mp4`；
  2. 以 `original.mp4` 为输入，使用与正式转换完全相同的 HEVC 参数（同一 CRF/preset/pix_fmt/HDR 参数）输出 `converted.mp4` 到缓存；
  3. 两侧片段内容与时长一致，便于同步播放；若 WebView 无法解码源片段编码，降级为抽取若干帧做静态左右对比并提示原因。
- 新样例创建时删除本应用缓存中的旧样例目录；启动时清理残留的旧样例缓存。任何缓存失败不影响正式任务，但错误要显示给用户。

### 界面与参数调整

- 新建任务页增加“试样对比”入口：使用当前目录/模式/预设/基线/自适应生成对比，不要求先通过预检；生成中显示进度/禁用重复点击。
- 试样面板展示：
  - 图片：top 5 列表，左右对比（原图 / WebP，滑块或分栏），源/输出大小与节省比例；
  - 视频：1 分钟左右并排播放器（同步播放/暂停/进度），源/输出大小；
  - 可调参数：预设、quality/CRF 基线、源质量自适应（与任务表单一致）；调整后点“重新试样”；不会改变已保存任务。
  - “应用参数”把参数写回新建任务表单（清理策略、并发等其余字段不变），用户再走正常的“扫描并预检 → 开始转换”。
- 客户端与 Flask API 共用：
  - `POST /api/samples`（root_path, mode, preset, baseline, adaptive）→ 生成并返回 manifest；
  - `GET /api/samples/<id>`、`GET /api/samples/<id>/file/<name>`（严格限定在缓存目录内，防路径穿越）。
- 试样不改变正式任务的预检、元数据许可和 F0–F8 流程；正式任务仍需用户确认元数据许可。

### 测试

- top 5 选择（按大小、不足 5 个、排除项）、视频单候选 + 60s 区间边界。
- 试样不删除/修改源文件、不生成正式输出、不写 job/journal/metadata_checks、不写源目录。
- 缓存路径限制与清理；API 返回字段；无外部工具时给出明确错误/跳过。
- 视频样例编码参数与正式 `_video_encode_args` 一致（复用 helper，不复制常量）。
- 前端手动冒烟：图片滑块、视频同步播放、调整参数重新试样、应用参数。

## 8. 实施顺序

1. 引擎与数据层：ExifTool 常驻会话、文件内并行摘要/probe、ffprobe 合并；元数据预扫 + `allow_metadata_loss` + `ignored_fields` + 迁移 + 测试；同并发基准记录。
2. 试样模块与 API：选择、缓存、样例编码、测试。
3. Web 前端：预检元数据提示与许可开关、试样面板与对比播放、参数应用。
4. 客户端：pywebview 窗口入口、原生文件夹选择、打包脚本与 macOS 冒烟；更新 README/DEVELOPMENT/ARCHITECTURE/AGENTS。
5. 全量测试、`git diff --check`、按约定更新策略/文档（不改变 `quality-policy-v1` 阈值）。

## 9. 由实现者按常识决定的细节（已定）

- 图片 top 5 按源文件字节数降序；视频取最大可处理视频，60s 区间起点随机并记录。
- 试样缓存放在应用数据目录 `samples/`，不复用任务报告目录。
- 元数据许可为任务级一次性设置（覆盖预检列出的所有不兼容文件），不提供逐文件运行中审批。
- 未安装 pywebview 时显示明确错误，不静默打开浏览器。
