# 客户端化、同并发提速、元数据预扫许可与试样模式 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 把 MediaSlim 改为 pywebview 原生窗口客户端；在同并发且不降画质的前提下通过去除重复进程与文件内并行 I/O 提速；在预检阶段一次性检测并处理 WebP 不兼容元数据；新增图片 top5 / 单视频 1 分钟的试样对比与调参流程。

**Architecture:** 引擎层新增线程私有的 ExifTool 常驻会话、合并 ffprobe 调用与文件内并行摘要/校验；`compare_images` 支持调用方传入的 `ignored_fields`；`jobs.allow_metadata_loss` 与 `metadata_checks.ignored_fields_json` 持久化元数据许可；试样逻辑集中在新模块 `mediaslim/sample.py`，只写应用数据目录缓存；前端复用现有 Flask API 增加预检许可与试样面板；`gui.py` 用 pywebview 加载本地 Flask 页面而不打开浏览器。

**Tech Stack:** Python 3.11+、Flask、Pillow、SQLite、ffmpeg/ffprobe、cwebp、ExifTool、pywebview>=5.0、pytest。

**Spec:** `docs/superpowers/specs/2026-12-29-client-speed-metadata-sample-design.md`

**执行约定（重要）：**
- 用户约定：每次运行测试前先用 `python3 -m py_compile <改动的 .py 文件>` 验证语法。
- 当前会话约定：除非用户明确要求，**不要执行 `git commit`**；每个任务以测试通过和 `git diff --check` 收尾。
- 本机若工具不在 PATH，测试时可临时设置仓库内 `.tools` 路径（不要写入仓库）：`export MEDIASLIM_EXIFTOOL="$PWD/.tools/exiftool-13.44/exiftool" MEDIASLIM_PERL=/usr/bin/perl`。缺少工具时测试应跳过，不得削弱测试。

## Global Constraints

- 不改变 `quality-policy-v1` 常量、阈值、有效 quality/CRF、cwebp `-q/-m`、x265 preset、低收益门槛（图片 15% / 视频 20%）、默认并发值 2。
- 只有 F8 可删除源文件；清理目标必须是重新计算的 `cleanupTargetPath` 且绝不等于 `finalOutputPath`；F8 前置校验、摘要/快照验证、journal 规则不得放宽。
- 元数据：仅当预扫已列出且任务级 `allow_metadata_loss=1` 时忽略 WebP 不支持的字段（IPTC/Photoshop/File:Comment）；其余 required 字段严格比较；新字段/源变化必须失败或跳过，不提交不清理；记录 ignored fields。
- 临时输出只能 `.mediaslim.<uuid>.tmp`；不覆盖已有目标/`.orig`；`released_bytes` 只在 F8 成功后计一次。
- 试样缓存只在 `AppPaths.root/samples/`，不得写源目录、正式输出、job/journal/metadata_checks；不触发 F8。
- 除 `pywebview>=5.0` 外不新增依赖；中文 UI/文档；Python 类型标注；测试只用 `tempfile` 合成样本，不提交 `.tools/`、`.work/`、`artifacts/`、`*.db`、密钥或个人路径。
- 不无依据声称三平台签名/安装包、Windows 真机/SMB/长路径、硬件编码、托盘通知等已知未完成项已完成。

## Review Focus

- 预检后源文件新增不兼容元数据或内容变化：必须 `FAILED`/`SKIPPED` 且不提交不清理（Task 5 测试）。
- ExifTool 常驻进程崩溃、超时或输出损坏：回退 one-shot 仍得到正确 JSON，不能让错误元数据通过校验（Task 1 测试/回退）。
- 试样绝不能写入源目录、创建正式输出/任务状态或被路径穿越读取缓存外文件（Task 7/8 测试）。
- 并行摘要/probe/校验不能改变安全语义：F8 篡改检测、SOURE_CHANGED、元数据严格比较仍通过（Task 2/5 测试 + 既有安全测试）。
- 视频试样 1 分钟区间边界、同步/静态帧降级与 Range 请求必须可用；任何缺失文件都要显式报错（Task 7/8 测试）。
- 客户端必须打开独立窗口且不调用浏览器；缺少 pywebview 时给出明确错误（Task 11 测试）。

---

### Task 1: ExifTool 常驻会话与线程安全池

**Files:**
- Modify: `mediaslim/exiftool.py`
- Test: `tests/test_exiftool_session.py`（新建）

**Interfaces:**
- Consumes: `ToolSet.exiftool_cmd()`、`run_tool`、现有 `read_image_metadata_json(tools, path)`（保持兼容）。
- Produces:
  - `class ExifToolSession: __init__(self, tools: ToolSet, timeout: float = 120.0); read_image_metadata_json(self, path: str) -> str; close(self) -> None; __enter__/__exit__`
  - `class ExifToolPool: __init__(self, tools: ToolSet, timeout: float = 120.0); read_image_metadata_json(self, path: str) -> str; close(self) -> None; __enter__/__exit__`
  - `ExifToolError` 保持现有名称。

- [ ] **Step 1: 写失败测试** `tests/test_exiftool_session.py`

```python
import pytest
from mediaslim.exiftool import ExifToolError, ExifToolPool, ExifToolSession, read_image_metadata_json
from mediaslim.tools import discover_tools


def _tools_or_skip():
    tools = discover_tools()
    if not tools.is_complete:
        pytest.skip("external tools not available")
    return tools


def test_session_matches_one_shot_for_multiple_files(tmp_path):
    tools = _tools_or_skip()
    paths = [str(tmp_path / f"p{i}.jpg") for i in range(3)]
    # 用 ffmpeg 生成 3 个带 Exif 的 JPEG（辅助函数可复用 tests_helpers.make_jpeg）
    from tests_helpers import make_jpeg
    for p in paths:
        make_jpeg(tools, p)
    with ExifToolSession(tools) as session:
        for p in paths:
            assert session.read_image_metadata_json(p) == read_image_metadata_json(tools, p)


def test_pool_reuses_and_recovers_after_broken_session(tmp_path, monkeypatch):
    tools = _tools_or_skip()
    from tests_helpers import make_jpeg
    p = str(tmp_path / "p.jpg")
    make_jpeg(tools, p)
    original = ExifToolSession.read_image_metadata_json
    calls = {"n": 0}

    def flaky(self, path):
        calls["n"] += 1
        if calls["n"] == 1:
            raise ExifToolError("simulated dead session")
        return original(self, path)

    monkeypatch.setattr(ExifToolSession, "read_image_metadata_json", flaky)
    pool = ExifToolPool(tools)
    try:
        assert '"IFD0:Make"' in pool.read_image_metadata_json(p)
        assert '"IFD0:Make"' in pool.read_image_metadata_json(p)
        assert calls["n"] == 2
    finally:
        pool.close()


def test_session_raises_on_missing_file(tmp_path):
    tools = _tools_or_skip()
    with ExifToolSession(tools) as session:
        with pytest.raises(ExifToolError):
            session.read_image_metadata_json(str(tmp_path / "missing.jpg"))
```

- [ ] **Step 2: 运行测试确认失败**

Run: `python3 -m py_compile mediaslim/exiftool.py tests/test_exiftool_session.py && python3 -m pytest tests/test_exiftool_session.py -q`
Expected: FAIL（`ExifToolSession`/`ExifToolPool` 未定义或行为缺失）。

- [ ] **Step 3: 实现常驻会话与池** `mediaslim/exiftool.py`

要点：
- `ExifToolSession` 用 `subprocess.Popen(tools.exiftool_cmd() + ["-stay_open", "True", "-@", "-", "-echo4", "{ready}"], stdin=PIPE, stdout=PIPE, stderr=PIPE, ...)`；Windows 使用 `CREATE_NO_WINDOW`。
- 使用后台线程按块读取 stdout/stderr（避免 select 在 Windows 不支持管道），主线程等待 stdout 队列直到 `{ready}` 标记或 `timeout`；超时/进程退出时杀掉并抛 `ExifToolError`。
- 每次读取发送 `-j\n-G1\n-a\n-n\n--\n<path>\n-execute\n`；把 `{ready}` 之前的内容按 UTF-8 解码作为 JSON 返回；返回值必须与 one-shot 完全一致（去掉 ready 行）。
- `close()` 发送 `-stay_open\nFalse\n`、关闭 stdin、等待短暂时间后 kill；幂等。
- `ExifToolPool` 用线程安全惰性池（`queue.LifoQueue` 或加锁列表）保存空闲 `ExifToolSession`；`read_image_metadata_json(path)` 取一个会话读取，成功放回，异常时关闭坏会话并回退调用一次现有 `read_image_metadata_json(tools, path)`；`close()` 关闭所有空闲会话并阻止后续复用。
- 保持现有模块级 `read_image_metadata_json(tools, path)` 行为不变。

- [ ] **Step 4: 运行测试确认通过**

Run: `python3 -m py_compile mediaslim/exiftool.py tests/test_exiftool_session.py && python3 -m pytest tests/test_exiftool_session.py -q`
Expected: PASS（无工具环境为 skipped）。

---

### Task 2: 合并 ffprobe 调用、文件内并行 I/O 与基准

**Files:**
- Modify: `mediaslim/mediaprobe.py`, `mediaslim/engine.py`
- Test: `tests/test_mediaprobe.py`（新建）、`tests/test_python_app.py`（补充）

**Interfaces:**
- Consumes: 现有 `parse_video_probe`、`ToolSet`、`_sha256_file`、`_convert_image/_convert_video/_convert_item/_analyze_item`、Task 1 的 `ExifToolPool`。
- Produces:
  - `probe_video(tools, path)` 仅启动一次 ffprobe（`-show_format -show_streams -show_chapters -read_intervals %+#1 -show_frames`），返回结构不变。
  - `engine._parallel(functions: Sequence[Callable[[], Any]]) -> list[Any]`（内部辅助，可测试）。
  - `_analyze_item(..., exif_pool: exiftool.ExifToolPool | None = None) -> bool`
  - `_convert_item(..., exif_pool: exiftool.ExifToolPool | None = None) -> None`
  - `_convert_image(..., exif_pool=None, base_meta: str | None = None, source_digest: str | None = None) -> None`
  - `_convert_video(..., source_probe: VideoProbe | None = None, source_digest: str | None = None) -> None`

- [ ] **Step 1: 写失败测试**

`tests/test_mediaprobe.py`：

```python
import json
from mediaslim import mediaprobe
from mediaslim.tools import ToolSet


def test_probe_video_uses_single_ffprobe_call(monkeypatch):
    calls = []
    payload = {
        "format": {"format_name": "mp4", "duration": "1.0", "size": "100"},
        "streams": [{"index": 0, "codec_type": "video", "codec_name": "h264",
                     "width": 320, "height": 240, "avg_frame_rate": "25/1",
                     "r_frame_rate": "25/1", "pix_fmt": "yuv420p"}],
        "chapters": [],
        "frames": [{"side_data_list": []}],
    }

    class R:
        returncode = 0
        stdout = json.dumps(payload)
        stderr = ""

    def fake_run(cmd, timeout=120.0, **kw):
        calls.append(cmd)
        return R()

    monkeypatch.setattr(mediaprobe, "run_tool", fake_run)
    probe = mediaprobe.probe_video(ToolSet(ffprobe="/bin/ffprobe"), "/tmp/x.mp4")
    assert len(calls) == 1
    assert probe.primary_video.width == 320
    assert "-show_frames" in calls[0] and "-show_streams" in calls[0]
```

`tests/test_python_app.py` 补充：

```python
def test_parallel_helper_returns_order_and_propagates_errors():
    import mediaslim.engine as eng
    import time

    def slow():
        time.sleep(0.02)
        return 2

    assert eng._parallel([lambda: 1, slow]) == [1, 2]
    import pytest
    with pytest.raises(ValueError):
        eng._parallel([lambda: (_ for _ in ()).throw(ValueError("boom"))])
```

- [ ] **Step 2: 运行测试确认失败**

Run: `python3 -m py_compile mediaslim/mediaprobe.py mediaslim/engine.py tests/test_mediaprobe.py tests/test_python_app.py && python3 -m pytest tests/test_mediaprobe.py::test_probe_video_uses_single_ffprobe_call tests/test_python_app.py::test_parallel_helper_returns_order_and_propagates_errors -q`
Expected: FAIL（`probe_video` 仍调用两次 / `_parallel` 不存在）。

- [ ] **Step 3: 实现**

1. `mediaprobe.probe_video` 改为单次 ffprobe 调用，`data = json.loads(r.stdout)`，`return parse_video_probe(data, data)`；删除第二次 `-show_frames` 调用。保留原错误处理语义。
2. `engine.py` 增加 `_parallel(functions)`：用 `ThreadPoolExecutor(max_workers=len(functions))` 按顺序返回结果；任一异常向上抛出（使用 `future.result()`），空列表返回 `[]`。
3. 重构 `_convert_item`：
   - 保留入口的 symlink/reparse 检查与 source size/mtime 检查。
   - 按 mode 并行准备 `source_digest` 与初始元数据/视频 probe：
     - 图片：`[lambda: _sha256_file(original), lambda: _read_metadata(tools, original, exif_pool)]`
     - 视频：`[lambda: _sha256_file(original), lambda: mediaprobe.probe_video(tools, original)]`
   - 完成后再次验证 source entry 的 size/mtime 未变化且非链接（否则 `FAILED SOURCE_CHANGED`，保留原件）。
   - 更新 item `state=ENCODING, source_digest=source_digest`，再调用 `_convert_image(..., base_meta=..., source_digest=source_digest)` 或 `_convert_video(..., source_probe=..., source_digest=source_digest)`。
   - 新增内部 helper `_read_metadata(tools, path, exif_pool)`：有 pool 用 `exif_pool.read_image_metadata_json(path)`，否则用 `exiftool.read_image_metadata_json(tools, path)`。
4. `_convert_image`：
   - 若传入 `base_meta is None` 则现场读取（兼容直接调用）；保留后续权限逻辑任务在 Task 5 扩展。
   - 编码后并行执行：输出元数据读取、`mediaprobe.probe_image_size(temp)`、`_sha256_file(temp)`、`fs.entry(temp)`；全部等待后做 `compare_images`、尺寸检查、低收益检查、提交。`source_digest` 使用参数或读取后保存到 item；`save_metadata_check` 传入 `source_digest=item.get("source_digest")`。
5. `_convert_video`：
   - 若 `source_probe is None` 则 probe；保留 `_unsupported_video_reason` 跳过逻辑。
   - 编码后并行执行：解码校验 `run_tool(... -f null -)`、`mediaprobe.probe_video(tools, temp)`、`_sha256_file(temp)`、`fs.entry(temp)`；解码 rc/stderr 非空 → `DECODE_FAILED`；probe 失败按原异常路径失败；其余校验/提交逻辑不变。
6. `_cleanup_file`：把最终输出摘要与清理目标摘要改为 `_parallel` 同时计算，保留全部比较与错误消息。
7. `_run_job_locked`：创建 `exiftool.ExifToolPool(tools)`（仅图片模式且有 exiftool 时），通过 `contextlib.ExitStack` 或 try/finally 关闭；给 `_convert_item` 传入 `exif_pool`。`create_and_prepare` 同样为图片分析池创建并在结束后关闭 pool（Task 5 会进一步使用）。保持并发数与调度语义不变。

- [ ] **Step 4: 运行测试确认通过**

Run: `python3 -m py_compile mediaslim/mediaprobe.py mediaslim/engine.py tests/test_mediaprobe.py tests/test_python_app.py && python3 -m pytest tests/test_mediaprobe.py tests/test_python_app.py -q`
Expected: 新增测试 PASS；现有引擎测试（转换、元数据、HDR、旋转、F8、源变化、恢复）全部 PASS 或按环境跳过，不得新增失败。

- [ ] **Step 5: 同并发基准**

用 `/tmp` 下临时脚本（不提交）生成 12 张 1600×1200 合成 JPEG（带 Make/Model/XMP，清除 Comment），分别以 `concurrency=1` 和 `concurrency=2`、`cleanup=keep` 运行完整 `create_and_prepare + run_job`，记录耗时。改造前基线（本机 8 核）：并发 2 约 1.32s。目标：同并发图片批量吞吐至少 2x；记录实测数字供最终汇报。视频在相同并发下也记录 `probe_video` 合并后的耗时，不修改 preset/CRF。

Run: `python3 -m pytest tests -q`
Expected: 全部通过（除既有跳过）；记录基准对比。

---

### Task 3: `compare_images` 支持显式 `ignored_fields`

**Files:**
- Modify: `mediaslim/core/metadata_compare.py`
- Test: `tests/test_metadata_compare.py`

**Interfaces:**
- Consumes: 现有 `parse_image_metadata`、`is_required_field`、`is_non_empty`。
- Produces: `compare_images(source_json: str, output_json: str, ignored_fields: Iterable[str] | None = None) -> MetadataComparisonResult`；`ImageMetadataComparer.Compare/compare` 引用同一函数。

- [ ] **Step 1: 写失败测试**（追加到 `tests/test_metadata_compare.py`）

```python
def test_ignored_fields_are_skipped_but_other_required_fields_still_fail():
    source = ('[{"IFD0:Make":"Cam","IPTC:Keywords":"k","Photoshop:XResolution":300}]')
    output = '[{"IFD0:Make":"Cam"}]'
    assert not compare_images(source, output).passed
    r = compare_images(source, output, ignored_fields=["IPTC:Keywords", "Photoshop:XResolution"])
    assert r.passed, r.summary
    assert compare_images(source, '[{"IFD0:Make":"Other"}]',
                          ignored_fields=["IPTC:Keywords", "Photoshop:XResolution"]).changed_fields == ["IFD0:Make"]
    # 只忽略列出的字段，其他 unsupported 字段仍失败
    assert not compare_images(source, output, ignored_fields=["IPTC:Keywords"]).passed
```

- [ ] **Step 2: 运行测试确认失败**

Run: `python3 -m py_compile mediaslim/core/metadata_compare.py tests/test_metadata_compare.py && python3 -m pytest tests/test_metadata_compare.py::test_ignored_fields_are_skipped_but_other_required_fields_still_fail -q`
Expected: FAIL（`compare_images` 不接受 `ignored_fields`）。

- [ ] **Step 3: 实现**

在 `compare_images` 签名增加 `ignored_fields: Iterable[str] | None = None`，循环中跳过 `key in set(ignored_fields or ())`；其余逻辑、排序与返回完全不变。确认 class 静态别名自动使用新签名。运行：

Run: `python3 -m py_compile mediaslim/core/metadata_compare.py tests/test_metadata_compare.py && python3 -m pytest tests/test_metadata_compare.py -q`
Expected: PASS。

---

### Task 4: 任务库迁移与元数据字段持久化

**Files:**
- Modify: `mediaslim/store.py`
- Test: `tests/test_metadata_policy.py`（新建）

**Interfaces:**
- Consumes: 现有 `JobStore` 线程本地连接、WAL、`SCHEMA`。
- Produces:
  - `jobs.allow_metadata_loss INTEGER NOT NULL DEFAULT 0`（新库 SCHEMA + 旧库 `ALTER TABLE` 迁移）
  - `metadata_checks.ignored_fields_json TEXT NOT NULL DEFAULT '[]'`
  - `JobStore.create_job(..., allow_metadata_loss: bool = False)`
  - `JobStore.update_job(..., allow_metadata_loss=...)`
  - `JobStore.save_metadata_check(..., ignored_fields: list | None = None)`

- [ ] **Step 1: 写失败测试**（`tests/test_metadata_policy.py`）

```python
import json
import sqlite3
from mediaslim.store import JobStore, utcnow


def test_store_migrates_old_database_and_persists_metadata_policy(tmp_path):
    db = tmp_path / "jobs-python.db"
    conn = sqlite3.connect(str(db))
    conn.executescript("""
    CREATE TABLE jobs (id TEXT PRIMARY KEY, root_path TEXT NOT NULL, mode TEXT NOT NULL,
      cleanup TEXT NOT NULL, preset TEXT NOT NULL, baseline INTEGER NOT NULL,
      adaptive INTEGER NOT NULL, extract INTEGER NOT NULL, concurrency INTEGER NOT NULL,
      status TEXT NOT NULL, created_at TEXT NOT NULL, started_at TEXT, finished_at TEXT,
      pause_requested INTEGER NOT NULL DEFAULT 0, cancel_requested INTEGER NOT NULL DEFAULT 0,
      preflight_json TEXT, error_message TEXT, report_dir TEXT);
    CREATE TABLE metadata_checks (item_id INTEGER PRIMARY KEY, required_fields_json TEXT NOT NULL DEFAULT '[]',
      missing_fields_json TEXT NOT NULL DEFAULT '[]', changed_fields_json TEXT NOT NULL DEFAULT '[]',
      passed INTEGER NOT NULL, source_digest TEXT, output_digest TEXT, checked_at TEXT NOT NULL);
    """)
    conn.close()
    store = JobStore(str(db))
    job = store.create_job(str(tmp_path), "image", "keep", "recommended", 82, True, False, 2,
                           allow_metadata_loss=True)
    assert store.get_job(job["id"])["allow_metadata_loss"] == 1
    store.add_items(job["id"], [{
        "relative_path": "a.jpg", "original_path": "/tmp/a.jpg",
        "final_output_path": "/tmp/a.webp", "backup_path": None,
        "cleanup_target_path": "/tmp/a.jpg", "kind": "JPEG",
        "source_size": 100, "source_mtime_ns": 1,
    }])
    item = store.get_items(job["id"])[0]
    store.save_metadata_check(item["id"], passed=True, ignored_fields=["IPTC:Keywords"],
                              source_digest="s", output_digest="o")
    check = store.get_metadata_check(item["id"])
    assert json.loads(check["ignored_fields_json"]) == ["IPTC:Keywords"]
    assert check["passed"] == 1
```

- [ ] **Step 2: 运行测试确认失败**

Run: `python3 -m py_compile mediaslim/store.py tests/test_metadata_policy.py && python3 -m pytest tests/test_metadata_policy.py::test_store_migrates_old_database_and_persists_metadata_policy -q`
Expected: FAIL（缺列/参数不支持）。

- [ ] **Step 3: 实现**

- 更新 `SCHEMA` 中 `jobs` 和 `metadata_checks` 定义。
- 在 `JobStore.__init__` 执行 `executescript` 后调用 `_migrate()`：用 `PRAGMA table_info(<table>)` 检查缺列并执行 `ALTER TABLE ... ADD COLUMN ...`，最后 commit；仅增量添加，不删除旧数据。
- 更新 `JOBS_COLUMNS`、`create_job` 插入列、`update_job` 对 `allow_metadata_loss` 做 `int(bool(...))` 转换。
- 更新 `save_metadata_check` 的 INSERT/ON CONFLICT 语句写入 `ignored_fields_json`。

Run: `python3 -m py_compile mediaslim/store.py tests/test_metadata_policy.py && python3 -m pytest tests/test_metadata_policy.py::test_store_migrates_old_database_and_persists_metadata_policy tests/test_python_app.py::test_store_records_state_and_counts -q`
Expected: PASS。

---

### Task 5: 引擎预扫、元数据许可与转换/报告审计

**Files:**
- Modify: `mediaslim/engine.py`, `mediaslim/report.py`
- Test: `tests/test_metadata_policy.py`（继续追加）

**Interfaces:**
- Consumes: Task 1 `ExifToolPool`、Task 3 `compare_images(..., ignored_fields=...)`、Task 4 store 字段、现有 `find_fields_unsupported_by_webp`、`ErrorCodes`。
- Produces:
  - `create_and_prepare(..., concurrency: int = 2, allow_metadata_loss: bool = False) -> dict`
  - `engine.set_metadata_policy(store: JobStore, job_id: str, allow: bool) -> dict`
  - 预检 JSON 新增：`allow_metadata_loss: bool`、`metadata_unsupported_count: int`、`metadata_unsupported_items: list[{"item_id": int, "relative_path": str, "fields": list[str]}]`
  - item `extra_json` 为 `{"metadata_unsupported": [...]}`（图片候选在预扫时写入）
  - `_convert_image` 按许可决定跳过/忽略/失败，`save_metadata_check(..., ignored_fields=...)`
  - `report.py` manifest item 增加 `ignored_fields: list[str]`；job 增加 `allow_metadata_loss`；manifest.csv 增加 `ignored_fields` 列（JSON 字符串）

- [ ] **Step 1: 写失败测试**（追加到 `tests/test_metadata_policy.py`）

```python
import os
import subprocess
import pytest
from mediaslim.app_paths import AppPaths
from mediaslim.engine import create_and_prepare, run_job, set_metadata_policy
from mediaslim.platforms import create_filesystem
from mediaslim.store import JobStore
from mediaslim.core.models import MetadataComparisonResult
from mediaslim.tools import discover_tools


def _tools_or_skip():
    tools = discover_tools()
    if not tools.is_complete:
        pytest.skip("external tools not available")
    return tools


def _store(tmp_path):
    paths = AppPaths(str(tmp_path / "data"))
    paths.ensure()
    return JobStore(paths.jobs_db), paths


def _make_jpeg(tools, path):
    from tests_helpers import make_jpeg
    make_jpeg(tools, path)


def _add_iptc(tools, path):
    r = subprocess.run([*tools.exiftool_cmd(), "-overwrite_original",
                        "-IPTC:Keywords=Test", str(path)], capture_output=True, text=True)
    if r.returncode != 0:
        pytest.skip("ExifTool cannot write IPTC: " + r.stderr[:200])


def test_preflight_lists_unsupported_and_default_skips_only_bad_file(tmp_path):
    tools = _tools_or_skip()
    source = tmp_path / "src"; source.mkdir()
    good = source / "good.jpg"; bad = source / "bad.jpg"
    _make_jpeg(tools, str(good)); _make_jpeg(tools, str(bad)); _add_iptc(tools, bad)
    store, _ = _store(tmp_path); fs = create_filesystem()
    job = create_and_prepare(store, fs, tools, str(source), mode="image", cleanup="keep",
                             preset="recommended", adaptive=True, extract=False, concurrency=1)
    pre = json.loads(job["preflight_json"])
    assert pre["passed"] is True
    assert pre["metadata_unsupported_count"] == 1
    entry = pre["metadata_unsupported_items"][0]
    assert entry["relative_path"] == "bad.jpg" and "IPTC:Keywords" in entry["fields"]
    out = run_job(store, fs, tools, job["id"])
    by_name = {i["relative_path"]: i for i in store.get_items(job["id"])}
    assert by_name["good.jpg"]["state"] == "COMMITTED"
    assert by_name["bad.jpg"]["state"] == "SKIPPED"
    assert by_name["bad.jpg"]["error_code"] == "METADATA_UNSUPPORTED"
    assert bad.exists() and not (source / "bad.webp").exists()
    assert (source / "good.webp").exists()


def test_allow_metadata_loss_converts_and_reports_ignored_fields(tmp_path):
    tools = _tools_or_skip()
    source = tmp_path / "src"; source.mkdir()
    bad = source / "bad.jpg"; _make_jpeg(tools, str(bad)); _add_iptc(tools, bad)
    store, _ = _store(tmp_path); fs = create_filesystem()
    job = create_and_prepare(store, fs, tools, str(source), mode="image", cleanup="keep",
                             preset="recommended", adaptive=True, extract=False, concurrency=1)
    set_metadata_policy(store, job["id"], True)
    assert json.loads(store.get_job(job["id"])["preflight_json"])["allow_metadata_loss"] is True
    out = run_job(store, fs, tools, job["id"])
    item = store.get_items(job["id"])[0]
    assert out["status"] == "COMPLETED", item["error_message"]
    assert item["state"] == "COMMITTED" and (source / "bad.webp").exists()
    check = store.get_metadata_check(item["id"])
    assert check["passed"] == 1
    assert "IPTC:Keywords" in json.loads(check["ignored_fields_json"])
    with open(os.path.join(out["report_dir"], "manifest.json"), encoding="utf-8") as f:
        manifest = json.load(f)
    assert manifest["items"][0]["ignored_fields"] and "IPTC:Keywords" in manifest["items"][0]["ignored_fields"]
    assert manifest["job"]["allow_metadata_loss"] is True


def test_allow_metadata_loss_rejects_new_unapproved_fields(tmp_path):
    tools = _tools_or_skip()
    source = tmp_path / "src"; source.mkdir()
    photo = source / "photo.jpg"; _make_jpeg(tools, str(photo))
    store, _ = _store(tmp_path); fs = create_filesystem()
    job = create_and_prepare(store, fs, tools, str(source), mode="image", cleanup="keep",
                             preset="recommended", adaptive=True, extract=False, concurrency=1)
    _add_iptc(tools, photo)
    item = store.get_items(job["id"])[0]
    st = fs.entry(str(photo))
    store.update_item(item["id"], source_size=st.size, source_mtime_ns=st.mtime_ns)
    set_metadata_policy(store, job["id"], True)
    out = run_job(store, fs, tools, job["id"])
    after = store.get_items(job["id"])[0]
    assert after["state"] == "FAILED" and after["error_code"] == "METADATA_UNSUPPORTED"
    assert out["status"] == "FAILED"
    assert photo.exists() and not (source / "photo.webp").exists()


def test_allow_metadata_loss_still_fails_other_metadata_mismatch(tmp_path, monkeypatch):
    tools = _tools_or_skip()
    import mediaslim.engine as eng
    source = tmp_path / "src"; source.mkdir()
    photo = source / "photo.jpg"; _make_jpeg(tools, str(photo)); _add_iptc(tools, photo)
    store, _ = _store(tmp_path); fs = create_filesystem()
    job = create_and_prepare(store, fs, tools, str(source), mode="image", cleanup="after",
                             preset="recommended", adaptive=True, extract=False, concurrency=1)
    set_metadata_policy(store, job["id"], True)
    monkeypatch.setattr(eng, "compare_images",
                        lambda a, b, ignored_fields=None: MetadataComparisonResult(False, ["IFD0:Make"], []))
    out = run_job(store, fs, tools, job["id"])
    item = store.get_items(job["id"])[0]
    assert item["state"] == "FAILED" and item["error_code"] == "METADATA_MISMATCH"
    assert out["status"] == "FAILED"
    assert photo.exists() and not (source / "photo.webp").exists()


def test_metadata_policy_only_allowed_before_run(tmp_path):
    tools = _tools_or_skip()
    source = tmp_path / "src"; source.mkdir(); _make_jpeg(tools, str(source / "a.jpg"))
    store, _ = _store(tmp_path); fs = create_filesystem()
    job = create_and_prepare(store, fs, tools, str(source), mode="image", cleanup="keep",
                             preset="recommended", adaptive=True, extract=False, concurrency=1)
    store.update_job(job["id"], status="RUNNING")
    with pytest.raises(ValueError):
        set_metadata_policy(store, job["id"], True)
```

（测试文件顶部加 `import json`。）

- [ ] **Step 2: 运行测试确认失败**

Run: `python3 -m py_compile mediaslim/engine.py mediaslim/report.py tests/test_metadata_policy.py && python3 -m pytest tests/test_metadata_policy.py -q`
Expected: FAIL（预扫字段/许可逻辑未实现）。

- [ ] **Step 3: 实现**

1. `create_and_prepare` 增加 `allow_metadata_loss: bool = False`，传给 `store.create_job(..., allow_metadata_loss=allow_metadata_loss)`。图片模式且有 `tools.exiftool` 时创建 `ExifToolPool` 供分析池使用并最终 `close()`。
2. `_analyze_item`：图片分析成功后（在 store.update_item 之前/同时），若 `tools.exiftool` 存在，调用 `_read_metadata` 读取源元数据；`ExifToolError` → `_skip_item(..., ErrorCodes.METADATA_READ_FAILED, ...)` 并返回 False；否则计算 `find_fields_unsupported_by_webp`，把 `{"metadata_unsupported": fields}` 写入 `extra_json`。工具缺失时不报错跳过（预检工具阻断逻辑保留）。
3. `_build_preflight`：解析每个 queued item 的 `extra_json`，构造 `metadata_unsupported_items`（按 relative_path 排序，仅非空字段项），加入 `metadata_unsupported_count` 和 `allow_metadata_loss` 到返回 dict。
4. 新增 `set_metadata_policy(store, job_id, allow)`：job 不存在抛 ValueError；状态不是 `DRAFT`/`READY` 抛 ValueError；更新 `allow_metadata_loss`；同时更新 `preflight_json` 中的 `allow_metadata_loss`；返回更新后的 job。
5. `_convert_image`：
   - 计算 `current = find_fields_unsupported_by_webp(base_meta)`。
   - `ignored_fields: list[str] = []`。
   - 若 `current` 非空：
     - `if not bool(job.get("allow_metadata_loss"))`: `_skip_item(..., ErrorCodes.METADATA_UNSUPPORTED, "WebP 无法保留以下元数据：" + ", ".join(current[:12]))`; return。
     - 读取预扫 `pre_fields = _load_extra(item).get("metadata_unsupported") or []`；若存在 `set(current) - set(pre_fields)`：`_fail_item(..., ErrorCodes.METADATA_UNSUPPORTED, "预检未许可的 WebP 不兼容元数据：" + ...)`; return。
     - `ignored_fields = sorted(current)`。
   - 调用 `compare_images(base_meta, out_meta, ignored_fields=ignored_fields)`；其余失败路径不变。
   - `save_metadata_check(..., ignored_fields=ignored_fields)`。
6. `report.py`：读取每个 item 的 `metadata_check`，解析 `ignored_fields_json`；manifest job 增加 `allow_metadata_loss`；item 增加 `ignored_fields`；CSV 增加 `ignored_fields` 列（`json.dumps(fields, ensure_ascii=False)`）。
7. 更新 `docs/ARCHITECTURE.md`、`AGENTS.md` 第 3 条（按设计文档允许预扫许可例外，并写明审计字段）在最终文档任务统一处理，本任务先保证代码和测试。

Run: `python3 -m py_compile mediaslim/engine.py mediaslim/report.py tests/test_metadata_policy.py && python3 -m pytest tests/test_metadata_policy.py tests/test_python_app.py::test_iptc_metadata_is_skipped_before_encoding tests/test_python_app.py::test_report_is_written_on_terminal_with_manifest_json_and_csv -q`
Expected: 全部 PASS（无工具跳过）。

---

### Task 6: CLI 与 Web API 元数据许可入口

**Files:**
- Modify: `mediaslim/cli.py`, `mediaslim/web/server.py`
- Test: `tests/test_metadata_policy.py`、`tests/test_app_paths_web.py`

**Interfaces:**
- Consumes: Task 5 `set_metadata_policy`、`create_and_prepare(..., allow_metadata_loss=...)`。
- Produces:
  - CLI `prepare`/`convert` 增加 `--allow-metadata-loss`；新增 `metadata-policy <job_id> (--allow | --deny) [--json]`
  - `POST /api/prepare` 接受 `allow_metadata_loss` 布尔；`POST /api/jobs/<id>/metadata-policy` body `{"allow": bool}` 返回 `Runtime.detail(job_id)`；`Runtime.job_dict` 暴露 `allow_metadata_loss` 布尔。

- [ ] **Step 1: 写失败测试**

在 `tests/test_metadata_policy.py` 添加：

```python
def test_cli_metadata_policy_toggle(tmp_path):
    from mediaslim import cli
    tools = _tools_or_skip()
    source = tmp_path / "src"; source.mkdir(); _make_jpeg(tools, str(source / "a.jpg"))
    store, paths = _store(tmp_path); fs = create_filesystem()
    job = create_and_prepare(store, fs, tools, str(source), mode="image", cleanup="keep",
                             preset="recommended", adaptive=True, extract=False, concurrency=1)
    assert cli.main(["--data-dir", str(paths.root), "metadata-policy", job["id"], "--allow"]) == 0
    assert store.get_job(job["id"])["allow_metadata_loss"] == 1
    assert cli.main(["--data-dir", str(paths.root), "metadata-policy", job["id"], "--deny"]) == 0
    assert store.get_job(job["id"])["allow_metadata_loss"] == 0
```

在 `tests/test_app_paths_web.py` 添加：

```python
def test_web_metadata_policy_endpoint_updates_job(tmp_path):
    from mediaslim.tools import discover_tools
    if not discover_tools().is_complete:
        pytest.skip("external tools not available")
    from tests_helpers import make_jpeg
    tools = discover_tools(); src = tmp_path / "src"; src.mkdir()
    make_jpeg(tools, str(src / "photo.jpg"))
    paths = AppPaths(str(tmp_path / "data")); paths.ensure()
    client = create_app(paths).test_client()
    r = client.post("/api/prepare", json={
        "root_path": str(src), "mode": "image", "cleanup": "keep",
        "preset": "recommended", "adaptive": True, "extract": False, "concurrency": 1,
        "allow_metadata_loss": False,
    })
    assert r.status_code == 200
    job_id = r.get_json()["job"]["id"]
    r = client.post(f"/api/jobs/{job_id}/metadata-policy", json={"allow": True})
    assert r.status_code == 200
    assert r.get_json()["job"]["allow_metadata_loss"] is True
    assert r.get_json()["preflight"]["allow_metadata_loss"] is True
```

- [ ] **Step 2: 运行测试确认失败**

Run: `python3 -m py_compile mediaslim/cli.py mediaslim/web/server.py tests/test_metadata_policy.py tests/test_app_paths_web.py && python3 -m pytest tests/test_metadata_policy.py::test_cli_metadata_policy_toggle tests/test_app_paths_web.py::test_web_metadata_policy_endpoint_updates_job -q`
Expected: FAIL（子命令/路由不存在）。

- [ ] **Step 3: 实现**

- `cli.py`：`add_job_options` 增加 `--allow-metadata-loss`；`cmd_prepare`/`cmd_convert` 将值传入 `create_and_prepare`；`cmd_prepare` 文本输出显示 `metadata_unsupported_count` 和提示可运行 `metadata-policy`（`--json` 已有 job 输出自动包含预检 JSON）。新增子命令 `metadata-policy`（互斥 `--allow`/`--deny`，可选 `--json`），调用 `set_metadata_policy`，失败返回非零并打印原因。
- `web/server.py`：`Runtime.job_dict` 把 `allow_metadata_loss` 转为 bool；`api_prepare` 解析 `bool(body.get("allow_metadata_loss", False))` 传入；新增路由 `POST /api/jobs/<job_id>/metadata-policy`：校验 body 含 `allow`，调用 `set_metadata_policy`，ValueError/不存在返回 400/404 JSON error，成功返回 `rt().detail(job_id)`。

Run: `python3 -m py_compile mediaslim/cli.py mediaslim/web/server.py && python3 -m pytest tests/test_metadata_policy.py tests/test_app_paths_web.py -q`
Expected: PASS。

---

### Task 7: 试样模块 `mediaslim/sample.py`

**Files:**
- Create: `mediaslim/sample.py`
- Test: `tests/test_samples.py`（新建）

**Interfaces:**
- Consumes: `AppPaths`、`scan_tree`、`mediaprobe.probe_image_size/probe_video/video_quality_signals`、`core.quality.evaluate_image/evaluate_video/compute_effective_image/compute_effective_video`、`engine.baseline_for/normalize_mode/validate_options/_video_encode_args/_unsupported_video_reason`、`exiftool`、`find_fields_unsupported_by_webp`、`run_tool`。
- Produces:

```python
@dataclass
class SampleItem:
    kind: str                      # "image" | "video"
    relative_path: str
    original_path: str
    original_preview: str          # 缓存内文件名
    converted_preview: str         # 缓存内文件名
    source_size: int
    output_size: int
    effective: int
    source_tier: str = ""
    width: int = 0
    height: int = 0
    duration_seconds: float = 0.0
    segment_start: float = 0.0
    segment_end: float = 0.0
    unsupported_metadata: list[str] = field(default_factory=list)
    frames: list[dict[str, str]] = field(default_factory=list)  # [{"original": name, "converted": name}]

@dataclass
class SampleResult:
    id: str
    mode: str
    root_path: str
    created_at: str
    preset: str
    baseline: int
    adaptive: bool
    items: list[SampleItem]
    warnings: list[str] = field(default_factory=list)

def samples_root(paths: AppPaths) -> str
def cleanup_sample_cache(paths: AppPaths) -> None
def _choose_segment(duration_seconds: float, rng: random.Random | None = None) -> tuple[float, float]
def create_sample(paths: AppPaths, fs, tools: ToolSet, root: str, mode: str,
                  preset: str = "recommended", baseline: int | None = None,
                  adaptive: bool = True) -> SampleResult
def load_sample(paths: AppPaths, sample_id: str) -> SampleResult
def sample_file_path(paths: AppPaths, sample_id: str, name: str) -> str
```

- [ ] **Step 1: 写失败测试** `tests/test_samples.py`

```python
import json
import os
import shutil
import subprocess
import random
import pytest
from mediaslim.app_paths import AppPaths
from mediaslim.platforms import create_filesystem
from mediaslim.sample import (_choose_segment, cleanup_sample_cache, create_sample,
                              load_sample, sample_file_path)
from mediaslim.tools import discover_tools


def _tools_or_skip():
    tools = discover_tools()
    if not tools.is_complete:
        pytest.skip("external tools not available")
    return tools


def _make_jpeg(tools, path, size="640x480"):
    subprocess.run([tools.ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi",
                    "-i", f"testsrc2=size={size}:rate=1", "-frames:v", "1", "-q:v", "2", str(path)],
                   check=True)


def test_choose_segment_limits_to_sixty_seconds():
    assert _choose_segment(30.0, random.Random(0)) == (0.0, 30.0)
    start, length = _choose_segment(120.0, random.Random(0))
    assert length == 60.0 and 0.0 <= start <= 60.0
    assert _choose_segment(60.0, random.Random(0)) == (0.0, 60.0)


def test_image_sample_selects_top5_largest_without_touching_source(tmp_path):
    tools = _tools_or_skip()
    source = tmp_path / "src"; source.mkdir()
    sizes = ["320x240", "400x300", "480x360", "560x420", "640x480", "800x600"]
    for i, size in enumerate(sizes):
        _make_jpeg(tools, source / f"p{i}.jpg", size)
    paths = AppPaths(str(tmp_path / "data")); paths.ensure()
    fs = create_filesystem()
    result = create_sample(paths, fs, tools, str(source), "image", "recommended", None, True)
    expected = [p.name for p in sorted(source.glob("*.jpg"),
                                        key=lambda p: (-p.stat().st_size, p.name))[:5]]
    assert [it.relative_path for it in result.items] == expected
    assert all(it.kind == "image" and it.output_size > 0 for it in result.items)
    assert not list(source.glob("*.webp")) and not (source / "file-fp.db").exists()
    assert os.path.isdir(os.path.join(paths.root, "samples", result.id))
    loaded = load_sample(paths, result.id)
    assert [it.relative_path for it in loaded.items] == expected
    assert sample_file_path(paths, result.id, result.items[0].converted_preview).endswith(result.items[0].converted_preview)
    with pytest.raises(ValueError):
        sample_file_path(paths, result.id, "../outside")


def test_video_sample_uses_one_largest_video_and_creates_frames(tmp_path):
    tools = _tools_or_skip()
    if "libx265" not in (subprocess.run([tools.ffmpeg, "-hide_banner", "-encoders"],
                                        capture_output=True, text=True).stdout or ""):
        pytest.skip("ffmpeg has no libx265")
    source = tmp_path / "src"; source.mkdir()
    for name, size in (("small.mp4", "160x120"), ("big.mp4", "320x240")):
        r = subprocess.run([tools.ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
                            "-f", "lavfi", "-i", f"testsrc2=size={size}:rate=25",
                            "-t", "1", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                            str(source / name)], capture_output=True, text=True)
        if r.returncode != 0:
            pytest.skip("fixture encode failed: " + r.stderr[:200])
    paths = AppPaths(str(tmp_path / "data")); paths.ensure()
    result = create_sample(paths, create_filesystem(), tools, str(source), "video",
                           "recommended", None, True)
    assert len(result.items) == 1
    item = result.items[0]
    assert item.relative_path == "big.mp4" and item.kind == "video"
    assert item.segment_start == 0.0 and item.segment_end > 0
    assert os.path.isfile(sample_file_path(paths, result.id, item.original_preview))
    assert os.path.isfile(sample_file_path(paths, result.id, item.converted_preview))
    assert item.frames and all(
        os.path.isfile(sample_file_path(paths, result.id, f["original"])) and
        os.path.isfile(sample_file_path(paths, result.id, f["converted"]))
        for f in item.frames
    )
    assert not (source / "file-fp.db").exists()
    assert (source / "big.mp4").exists()


def test_new_sample_cleans_previous_cache(tmp_path):
    tools = _tools_or_skip()
    source = tmp_path / "src"; source.mkdir(); _make_jpeg(tools, str(source / "a.jpg"))
    paths = AppPaths(str(tmp_path / "data")); paths.ensure()
    first = create_sample(paths, create_filesystem(), tools, str(source), "image")
    second = create_sample(paths, create_filesystem(), tools, str(source), "image")
    assert not os.path.exists(os.path.join(paths.root, "samples", first.id))
    assert os.path.isdir(os.path.join(paths.root, "samples", second.id))
    cleanup_sample_cache(paths)
    assert not os.path.exists(os.path.join(paths.root, "samples", second.id))
```

- [ ] **Step 2: 运行测试确认失败**

Run: `python3 -m py_compile mediaslim/sample.py tests/test_samples.py && python3 -m pytest tests/test_samples.py -q`
Expected: FAIL（模块不存在）。

- [ ] **Step 3: 实现** `mediaslim/sample.py`

要点：
- `samples_root` = `os.path.join(paths.root, "samples")`；`cleanup_sample_cache` 仅遍历并删除该目录下子项（目录 `shutil.rmtree`，文件 `os.unlink`，忽略 OSError）；不得触碰其他路径。
- `sample_id` 格式 `%Y%m%d-%H%M%S-<8hex>`；`load_sample` 校验 id 正则并读取 `manifest.json`（`dataclasses.asdict` 写入）；`sample_file_path` 校验 id 与 `name` 为纯文件名、无路径分隔，并确认 `os.path.realpath(candidate)` 位于 `realpath(sample_dir)` 内，否则 `ValueError`；不存在由调用方/`FileNotFoundError` 处理。
- `_choose_segment`：`duration <= 60` → `(0.0, max(0.0, duration))`；否则 `(rng.uniform(0.0, duration - 60.0), 60.0)`。
- `create_sample`：
  1. 校验 mode/preset/baseline（用 `engine.baseline_for`、`validate_options(mode, preset, baseline, 1)`），根目录存在；按 mode 检查必需工具（image：cwebp、exiftool；video：ffmpeg、ffprobe），缺失抛 `ValueError("缺少必需工具：...")`。
  2. 先 `cleanup_sample_cache(paths)`，创建新 sample 目录；写结果到 `manifest.json`。
  3. 图片：`scan_tree` 得候选，按 `(-source_size, relative_path)` 排序；逐项跳过 `fs.exists(final_output_path)`、动画（`probe_image_size``animated`）、读取失败；直到收集 5 个或耗尽。计算 `ImageQualitySignals`（与 `_analyze_item` 相同：size/width/height/is_lossy=(kind=="JPEG")/format=pillow_fmt or kind）→ `evaluate_image` → `compute_effective_image`。读取源元数据（ExifTool one-shot 或临时 pool）得 unsupported fields 记录到 `unsupported_metadata`（读取失败记 warning 并跳过该图）。复制原图到缓存 `img-{i}-original{ext}`（非 jpg/jpeg/png/webp/gif 用 Pillow 转 PNG 到 `...-original.png`）；调用与正式转换完全相同参数 `[cwebp, "-quiet", "-q", str(effective), "-m", "4", "-metadata", "all", "-mt", original, "-o", converted_path]`，rc!=0/缺输出则记录 warning 并跳过，继续补足到 5 个。输出 `img-{i}-converted.webp`。
  4. 视频：`scan_tree` 候选按 `(-source_size, relative_path)`；逐个 `probe_video` 跳过 `_unsupported_video_reason` 非空或 probe 失败；取第一个可用视频（找不到抛 ValueError）。`duration = probe.duration_seconds`；`start, length = _choose_segment(duration)`；流复制原片段到 `original.mp4`（`-ss {start:.3f} -i source -t {length:.3f} -map 0 -c copy -avoid_negative_ts make_zero -movflags +faststart`）；失败则回退 H.264 重编码片段并记 warning。对 `original.mp4` 再 `probe_video` 得到 clip_probe；计算质量评估/effective（基于源 probe 的 `video_quality_signals`/`evaluate_video`/`compute_effective_video`）；调用 `engine._video_encode_args(tools, original_clip, converted_clip, clip_probe, effective, preset)` 生成 `converted.mp4`（rc!=0/缺输出抛异常）。按时长比例 0.25/0.5/0.75（至少 3 个点，时长 >0）用 ffmpeg 各抽一帧 JPEG 到 `video-frame-{i}-original.jpg` / `video-frame-{i}-converted.jpg`，成功项写入 `frames`（失败记 warning 不致命）。`segment_start=start`, `segment_end=start+length`, `duration_seconds=length`, width/height 取 clip_probe.primary_video。
  5. 保存 manifest 返回 `SampleResult`。
- 不创建任何 job/item/journal/metadata_checks/报告；不写源目录。
- 图片 `unsupported_metadata` 只是提示信息，样例预览不写正式 metadata proof。

Run: `python3 -m py_compile mediaslim/sample.py tests/test_samples.py && python3 -m pytest tests/test_samples.py -q`
Expected: PASS（无工具跳过）。

---

### Task 8: 试样 Web API 与缓存清理

**Files:**
- Modify: `mediaslim/web/server.py`
- Test: `tests/test_app_paths_web.py`（追加）

**Interfaces:**
- Consumes: Task 7 `create_sample`、`load_sample`、`sample_file_path`、`cleanup_sample_cache`。
- Produces:
  - `POST /api/samples` body `{root_path, mode, preset, baseline?, adaptive?}` → `dataclasses.asdict(SampleResult)`；错误 400 `{"error": ...}`
  - `GET /api/samples/<sample_id>` → 同上；不存在/非法 404
  - `GET /api/samples/<sample_id>/file/<name>` → 用 `flask.send_file(path, conditional=True, max_age=0)`（支持 Range）；非法/缺失 404
  - `Runtime.__init__` 启动时调用 `cleanup_sample_cache(self.paths)`（异常不影响启动，可加入 recovery_messages 或忽略）。

- [ ] **Step 1: 写失败测试**（追加到 `tests/test_app_paths_web.py`）

```python
def test_web_sample_api_creates_and_serves_samples(tmp_path):
    from mediaslim.tools import discover_tools
    if not discover_tools().is_complete:
        pytest.skip("external tools not available")
    from tests_helpers import make_jpeg
    tools = discover_tools(); src = tmp_path / "src"; src.mkdir()
    make_jpeg(tools, str(src / "photo.jpg"))
    paths = AppPaths(str(tmp_path / "data")); paths.ensure()
    client = create_app(paths).test_client()
    r = client.post("/api/samples", json={
        "root_path": str(src), "mode": "image", "preset": "recommended",
        "baseline": 82, "adaptive": True,
    })
    assert r.status_code == 200, r.get_data(as_text=True)[:500]
    sample = r.get_json()
    assert sample["id"] and sample["items"][0]["kind"] == "image"
    item = sample["items"][0]
    r = client.get(f"/api/samples/{sample['id']}")
    assert r.status_code == 200 and r.get_json()["id"] == sample["id"]
    name = item["original_preview"]
    r = client.get(f"/api/samples/{sample['id']}/file/{name}", headers={"Range": "bytes=0-9"})
    assert r.status_code == 206 and len(r.data) == 10
    r = client.get(f"/api/samples/{sample['id']}/file/..%2Foutside")
    assert r.status_code == 404
    assert (src / "photo.jpg").exists() and not list(src.glob("*.webp"))
```

- [ ] **Step 2: 运行测试确认失败**

Run: `python3 -m py_compile mediaslim/web/server.py tests/test_app_paths_web.py && python3 -m pytest tests/test_app_paths_web.py::test_web_sample_api_creates_and_serves_samples -q`
Expected: FAIL（404）。

- [ ] **Step 3: 实现**

在 `create_app` 增加三个路由；导入 `send_file`、`dataclasses.asdict`、sample 函数。`/api/samples` 用 `normalize_mode` 校验 mode，`baseline` 为空时用 `baseline_for`；异常统一 400。文件路由捕获 `ValueError/FileNotFoundError` 返回 404。`Runtime.__init__` 在确保 paths 可用后调用 `cleanup_sample_cache(self.paths)`（try/except 记录到 `recovery_messages` 也可，但不能影响启动）。

Run: `python3 -m py_compile mediaslim/web/server.py tests/test_app_paths_web.py && python3 -m pytest tests/test_app_paths_web.py -q`
Expected: PASS。

---

### Task 9: 前端预检元数据损失提示与许可开关

**Files:**
- Modify: `mediaslim/web/templates/index.html`（如仅动态渲染则无需改结构，可加样式/容器）
- Modify: `mediaslim/web/static/app.js`, `mediaslim/web/static/app.css`
- Test: 手动冒烟（无现成 JS 测试框架；API 已由 Task 6 覆盖）

**Interfaces:**
- Consumes: `preflight.metadata_unsupported_count`、`metadata_unsupported_items`、`allow_metadata_loss`；`POST /api/jobs/<id>/metadata-policy`。
- Produces: `preflightHTML()` 渲染元数据警告与复选框 `#allowMetadataLoss`；`setMetadataPolicy(allow)` 更新 `S.newDetail` 后重渲染。

- [ ] **Step 1: 实现 UI**

在 `app.js` 的 `preflightHTML()` 中，当 `Number(pf.metadata_unsupported_count || 0) > 0` 时，在预检卡片内插入（`esc` 所有路径/字段）：
- 标题“需要确认的元数据损失”；
- 每个 item 显示 `relative_path` 与字段列表（最多展示 20 个，超出显示省略号）；
- checkbox `id="allowMetadataLoss"`，checked=`!!pf.allow_metadata_loss`，文案“允许丢弃这些不兼容字段并继续压缩”；
- 说明：“不勾选时，这些文件会被单独跳过并保留源文件；其余文件照常处理。运行过程中不再询问。”
- 在 `bindGlobalEvents()` 挂载委托监听：
```js
$("#preflightPanel").addEventListener("change", async (event) => {
  if (event.target && event.target.id === "allowMetadataLoss") {
    await setMetadataPolicy(event.target.checked);
  }
});
```
- 新增：
```js
async function setMetadataPolicy(allow) {
  if (!S.newDetail) return;
  const jobId = S.newDetail.job.id;
  try {
    const d = await postJSON("/api/jobs/" + encodeURIComponent(jobId) + "/metadata-policy",
                             { allow: !!allow });
    S.newDetail = d;
    renderPreflight();
  } catch (err) { toast(err.message); renderPreflight(); }
}
```
- `collectConfig()` 保持发送 `allow_metadata_loss: false`（新任务默认不许可；已有任务通过预检面板切换）。
- `app.css` 为元数据列表/警告添加简洁样式（可复用 `.panel-box`/`.reason-list`/`.check-row`，不足时新增 `.metadata-warn`、`.metadata-file`）。
- 保持开始按钮文案仍完全由 `pf.start_button_text` 决定，不随元数据策略变化。

- [ ] **Step 2: 验证**

Run: `python3 -m py_compile mediaslim/web/server.py && python3 -m pytest tests/test_metadata_policy.py tests/test_app_paths_web.py -q`
手动冒烟：准备含 IPTC 的 JPEG 目录 → 预检面板出现文件名与字段列表；取消勾选→运行后该文件 `SKIPPED METADATA_UNSUPPORTED`、其余文件转换；勾选→运行后文件转换成功、报告含 ignored fields；运行中无弹窗/询问。

---

### Task 10: 前端试样模式（top5 图片 / 单视频对比 / 调参应用）

**Files:**
- Modify: `mediaslim/web/templates/index.html`, `mediaslim/web/static/app.js`, `mediaslim/web/static/app.css`
- Test: 手动冒烟（API 由 Task 8 覆盖）

**Interfaces:**
- Consumes: Task 8 三个 `/api/samples...` 路由；现有表单 `S.mode/S.preset/#baseline/#adaptive/#rootPath`；`PRESETS`、`setPreset`、`setMode`。
- Produces: 新建任务页按钮 `#sampleBtn`（“试样对比”）、动态面板 `#samplePanel`、状态 `S.sample/S.sampleLoading`；函数 `generateSample()`、`renderSample()`、`applySampleParams()`。

- [ ] **Step 1: 实现结构**

`index.html` 在新建任务页 `prepareBtn` 附近增加：
```html
<div class="sample-actions">
  <button id="sampleBtn" class="btn quiet" type="button">试样对比（图片 top5 / 视频 1 分钟）</button>
</div>
<section id="samplePanel" class="card sample-panel" hidden></section>
```
（放在 `#view-new` 内合适位置；保持原有 `prepareBtn` id 和清理策略按钮行为不变。）

- [ ] **Step 2: 实现 JS**

- `S` 增加 `sample: null, sampleLoading: false`；`bindGlobalEvents` 绑定 `#sampleBtn` 点击调用 `generateSample()`；在 `invalidatePrepared` 中同时隐藏/清空样例（路径或模式变化时 `S.sample=null; renderSample();`）。
- `generateSample(params)`：
  - 读取 `rootPath`；若为空 toast 提示。
  - 使用样例状态 `S.sampleParams`（初始从表单读取 `{preset:S.preset, baseline:Number($("#baseline").value), adaptive:$("#adaptive").checked}`）；POST `/api/samples` `{root_path, mode:S.mode, ...S.sampleParams}`；按钮 loading；成功 `S.sample=r; S.sampleLoading=false; renderSample();`，错误 toast 并保留面板。
- `renderSample()`：
  - 无 `S.sample` 时隐藏 `#samplePanel`；否则显示并渲染：
    - 顶部显示模式/参数与警告（`sample.warnings`）；参数控件：预设按钮组 `data-sample-preset`、`#sampleBaseline` 数字输入（范围同主表单）、`#sampleAdaptive` 复选框、按钮 `#sampleRetryBtn` “重新试样”、`#sampleApplyBtn` “应用参数到任务”、`#sampleCloseBtn` “收起”。
    - 图片 items：每项卡片显示 `relative_path`、源/输出大小与节省比例、`effective`、`unsupported_metadata` 提示（如有）；对比区使用两个 `<img>`（原图 `original_preview`、输出 `converted_preview`）和 `<input type="range" class="compare-range" min="0" max="100" value="50">`；`oninput` 更新上层 converted 图片的 `clip-path: inset(0 0 0 ${v}%)`（原图完整在底，WebP 覆盖右侧或左侧；保证左右可拖动对比）。
    - 视频 item：并排两个 `<video controls preload="metadata">`（left=original_preview，right=converted_preview），JS 同步 play/pause/seek（用事件监听互相设置 `currentTime`/调用 play/pause，带 `syncing` 标志避免递归）；同时显示 `frames` 静态帧对（原/转）作为降级与快速对比；显示 `segment_start`–`segment_end`、源/输出大小。
  - 事件委托/重新绑定：预设/基线输入更新 `S.sampleParams`，同时高亮按钮；`#sampleRetryBtn` 调用 `generateSample()`；`#sampleApplyBtn` 写回主表单：`S.preset`/对应按钮 active、`#baseline.value`、范围/标签、`#adaptive.checked`、`updateModeCopy()`、`invalidatePrepared()`、隐藏样例面板并 toast“已应用试样参数”；`#sampleCloseBtn` 隐藏面板。
  - 样例面板内的控件不得写入 `S.detail`/jobs；应用参数只更新新建任务表单，仍需用户手动“扫描并预检”。
- `app.css` 添加样例面板、对比滑块、并排视频与帧网格样式，保持移动端可用（列布局）。

- [ ] **Step 3: 验证**

Run: `python3 -m py_compile mediaslim/sample.py mediaslim/web/server.py && python3 -m pytest tests/test_samples.py tests/test_app_paths_web.py -q`
手动冒烟：
1. 图片目录 >5 张 → 试样显示 5 张最大的图，滑块可见原图/WebP，调整质量重新试样后输出大小变化；应用参数后主表单值同步。
2. 视频目录 → 显示一个视频的 1 分钟（或全片）左右播放器与静态帧；同步播放/暂停；源目录不出现 webp/mp4 新输出、无 `file-fp.db`。
3. 试样缓存位于应用数据目录 `samples/`；重新试样旧目录被清理。

---

### Task 11: pywebview 原生客户端、打包与文档

**Files:**
- Modify: `pyproject.toml`, `mediaslim/gui.py`, `scripts/build_python_app.py`
- Modify: `README.md`, `docs/DEVELOPMENT.md`, `docs/ARCHITECTURE.md`, `AGENTS.md`, `CLAUDE.md`
- Test: `tests/test_client.py`（新建）

**Interfaces:**
- Consumes: `app_paths.resolve_data_paths`、`web.server.create_app/find_free_port`。
- Produces:
  - `gui.main() -> int` 打开 pywebview 原生窗口；模块级可导入 `resolve_data_paths`、`find_free_port`、`_start_server(paths, port)`、`_wait_for_server(port, timeout=10.0)` 以便测试 monkeypatch。
  - pywebview `js_api` 提供 `pick_folder() -> str | None`（使用原生文件夹对话框）；前端 `pickFolder()` 优先用 `window.pywebview.api.pick_folder()`，不可用时回退 `/api/pick-folder`。
  - `pyproject.toml` dependencies 增加 `"pywebview>=5.0"`。
  - `scripts/build_python_app.py` 增加 `--collect-all webview`。

- [ ] **Step 1: 写失败测试** `tests/test_client.py`

```python
import sys
import types
import pytest
from mediaslim.app_paths import AppPaths


def _fake_webview():
    created = {}
    started = []
    mod = types.ModuleType("webview")

    def create_window(title, url, **kwargs):
        created["title"] = title
        created["url"] = url
        created["kwargs"] = kwargs
        return object()

    mod.create_window = create_window
    mod.start = lambda *a, **k: started.append(True)
    return mod, created, started


def test_gui_opens_native_window_without_browser(tmp_path, monkeypatch):
    import webbrowser
    import mediaslim.gui as gui
    fake, created, started = _fake_webview()
    paths = AppPaths(str(tmp_path / "data")); paths.ensure()
    monkeypatch.setitem(sys.modules, "webview", fake)
    monkeypatch.setattr(gui, "resolve_data_paths", lambda: paths)
    monkeypatch.setattr(gui, "_start_server", lambda paths, port: None)
    monkeypatch.setattr(gui, "_wait_for_server", lambda port, timeout=10.0: None)
    monkeypatch.setattr(webbrowser, "open",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("browser opened")))
    assert gui.main() == 0
    assert created["title"] == "MediaSlim"
    assert created["url"].startswith("http://127.0.0.1:")
    assert started == [True]


def test_gui_reports_missing_pywebview(monkeypatch, capsys):
    import mediaslim.gui as gui
    monkeypatch.setitem(sys.modules, "webview", None)
    assert gui.main() == 1
    captured = capsys.readouterr()
    assert "pywebview" in (captured.err + captured.out)
```

- [ ] **Step 2: 运行测试确认失败**

Run: `python3 -m py_compile mediaslim/gui.py tests/test_client.py && python3 -m pytest tests/test_client.py -q`
Expected: FAIL（gui 仍调用 Flask serve/浏览器）。

- [ ] **Step 3: 实现客户端与打包**

- 重写 `mediaslim/gui.py`：
  - 模块导入 `resolve_data_paths`、`create_app`、`find_free_port`、`os`、`socket`、`sys`、`threading`、`time`。
  - `_start_server(paths, port)` 创建 Flask app 并在 daemon 线程中 `app.run(host="127.0.0.1", port=port, debug=False, use_reloader=False, threaded=True)`。
  - `_wait_for_server(port, timeout=10.0)` 轮询 `socket.create_connection(("127.0.0.1", port), 0.2)`，超时抛 RuntimeError。
  - `main()`：
    1. `try: import webview except Exception: _show_error("MediaSlim 需要 pywebview ... 请运行 python3 -m pip install pywebview"); return 1`
    2. 解析 `AppPaths`；端口取 `MEDIASLIM_UI_PORT`（有效数字）否则 `find_free_port(8765)`；`_start_server` + `_wait_for_server`；定义 `Api.pick_folder()`（`webview.create_file_dialog(webview.FOLDER_DIALOG)`，取消返回 None），`webview.create_window("MediaSlim", f"http://127.0.0.1:{port}/", width=1280, height=860, min_size=(1024, 720), js_api=Api())`；`webview.start()`；成功返回 0。
    3. 任何异常显示原生 messagebox（tkinter 兜底）/stderr 并返回 1；**不调用 `webbrowser.open`，不静默回退浏览器**。
    4. `app.js` 的 `pickFolder()`：若 `window.pywebview && window.pywebview.api && window.pywebview.api.pick_folder` 存在则调用它并填入 `#rootPath`，否则沿用 `/api/pick-folder`。
  - 保留 `__main__` 入口。
- `pyproject.toml` 依赖加入 `pywebview>=5.0`（保留 Flask/Pillow）。
- `scripts/build_python_app.py` 的 PyInstaller `py_args` 加入 `["--collect-all", "webview"]`。
- 文档更新：
  - `README.md`：独立应用打开原生 pywebview 窗口（不打开浏览器）；`python3 -m mediaslim-gui` / `python3 -m mediaslim.gui`；pywebview 依赖及平台 WebView 运行时说明；试样模式、元数据预扫许可要点。
  - `docs/DEVELOPMENT.md` 代码地图加 `sample.py`、`gui.py` 说明；测试范围加客户端/试样/元数据许可；注明 pywebview 打包验证仅 macOS 本地完成，Windows/Linux 待验收。
  - `docs/ARCHITECTURE.md` 增加客户端窗口、试样缓存、元数据预扫许可流程和 `metadata_checks.ignored_fields_json`。
  - `AGENTS.md` 第 3 条改为设计文档规定的明确例外（预扫检测 + 任务级许可 + 字段绑定 + 审计），并补充代码地图 `sample.py`。
  - `CLAUDE.md` 更新架构/命令/安全说明与新的 `metadata-policy`、`--allow-metadata-loss`、手动试样入口（保持简洁）。

- [ ] **Step 4: 运行测试确认通过**

Run: `python3 -m py_compile mediaslim/gui.py tests/test_client.py && python3 -m pytest tests/test_client.py -q`
Expected: PASS。

- [ ] **Step 5: 全量验证与收尾**

Run:
```bash
python3 -m py_compile mediaslim/*.py mediaslim/core/*.py mediaslim/platforms/*.py mediaslim/web/*.py
python3 -m pytest tests -q
git diff --check
```
Expected: 全部测试通过（无工具环境按既有规则跳过）；`git diff --check` 无输出。手动在 macOS 用 pywebview（若已安装）启动 `python3 -m mediaslim.gui` 验证独立窗口；若未安装 pywebview，记录为待本机安装后验证，不声称已冒烟。不要执行 `git commit`，除非用户明确要求。

---

## Self-Review Notes

- 覆盖检查：客户端（Task 11 + Task 9/10 前端）、同并发提速（Task 1/2）、元数据预扫许可（Task 3/4/5/6/9）、试样模式（Task 7/8/10）、文档与安全规则（Task 11）均有对应任务。
- 关键接口在任务间保持一致：`ExifToolPool`（Task 1 → 2/5）、`compare_images(..., ignored_fields=...)`（Task 3 → 5）、`allow_metadata_loss`/`ignored_fields_json`（Task 4 → 5/6）、`SampleResult`/`SampleItem` 字段（Task 7 → 8/10）。
- 测试均为 `tempfile` 合成样本；外部工具缺失时沿用 `pytest.skip`，不削弱断言。
