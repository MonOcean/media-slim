"""Command-line entry for the Python MediaSlim implementation."""
from __future__ import annotations

import argparse
import json
import os
import sys

from . import __version__, display_version, hardware
from .app_paths import resolve_data_paths
from .core.quality import VERSION as QUALITY_POLICY_VERSION
from .oplog import configure_logging
from .engine import create_and_prepare, retry_cleanup, run_job, run_jobs, set_metadata_policy
from .platforms import create_filesystem
from .store import JobStore
from .tools import discover_tools, tool_versions


def _json(obj) -> None:
    print(json.dumps(obj, ensure_ascii=False, indent=2))


def _store(args) -> tuple[JobStore, object, object]:
    paths = resolve_data_paths(args.data_dir)
    return JobStore(paths.jobs_db), create_filesystem(), discover_tools()


def _job_line(j: dict) -> str:
    return f"{j['id']}  {j.get('status', ''):<10}  {j.get('mode', '')}  {j.get('root_path', '')}"


def cmd_tools(args) -> int:
    from .tool_selftests import video_metrics_selftest

    tools = discover_tools()
    capability = hardware.detect_hardware(tools)
    metrics_report = video_metrics_selftest(tools)
    if args.json:
        _json({"tools": tools.to_dict(), "versions": tool_versions(tools),
               "hardware": capability.to_dict(),
               "video_metrics": metrics_report})
    else:
        print("ffmpeg:  ", tools.ffmpeg or "未找到")
        print("ffprobe: ", tools.ffprobe or "未找到")
        print("cwebp:   ", tools.cwebp or "未找到")
        print("exiftool:", tools.exiftool or "未找到")
        if capability.available:
            print(f"硬件加速: 可用（{capability.gpu_name} / {capability.backend_label}）")
        else:
            print(f"硬件加速: 不可用（{capability.reason}）")
        print("视频质量指标:", metrics_report.get("detail") or "")
        for metric_name in ("vmaf", "ssim"):
            entry = metrics_report.get(metric_name) or {}
            print(f"  {metric_name.upper()}: {entry.get('detail') or ''}")
        print("工具齐全。" if tools.is_complete else "有工具缺失；可用 MEDIASLIM_* 环境变量指定路径。")
    return 0 if tools.is_complete else 4


def cmd_scan(args) -> int:
    fs = create_filesystem()
    from .scanner import scan_tree
    res = scan_tree(fs, fs.normalize(args.root), args.mode)
    if args.json:
        _json({"root": args.root, "mode": args.mode, "candidate_count": len(res.items),
               "items": res.items, "skipped": res.skipped, "issues": res.issues})
    else:
        print(f"候选 {len(res.items)} 个；跳过 {sum(res.skipped.values())} 个")
        for reason, count in sorted(res.skipped.items(), key=lambda kv: -kv[1]):
            print(f"  {reason}: {count}")
        for it in res.items[:20]:
            print("  " + it["relative_path"])
        if len(res.items) > 20:
            print(f"  … 共 {len(res.items)} 个")
    return 0


def cmd_prepare(args) -> int:
    store, fs, tools = _store(args)
    job = create_and_prepare(
        store, fs, tools, args.root, mode=args.mode, cleanup=args.cleanup, preset=args.preset,
        baseline=args.baseline, adaptive=args.adaptive, extract=False, concurrency=args.concurrency,
        allow_metadata_loss=getattr(args, "allow_metadata_loss", True),
        min_saving_ratio=getattr(args, "min_saving_percent", 10.0) / 100.0,
        x265_preset=getattr(args, "x265_preset", "auto"),
        video_encoder=getattr(args, "video_encoder", "software"),
    )
    if args.json:
        _json(job)
    else:
        print(f"任务：{job['id']}")
        print(f"状态：{job['status']}")
        pf = json.loads(job.get("preflight_json") or "{}")
        print(f"候选：{pf.get('candidate_count', 0)}；已跳过：{pf.get('skipped_count', 0)}")
        unsupported = int(pf.get("metadata_unsupported_count", 0) or 0)
        if unsupported:
            print(f"WebP 不兼容元数据：{unsupported} 个文件；当前"
                  + ("允许丢弃并压缩" if pf.get("allow_metadata_loss") else "不许可（这些文件将单独跳过）")
                  + f"。可用 metadata-policy {job['id']} --allow/--deny 调整。")
        print(f"开始按钮：{pf.get('start_button_text', '')}")
        groups = pf.get("skipped_groups") or []
        if groups:
            print(f"跳过文件（{sum(int(g.get('count', 0)) for g in groups)} 个，按原因分类）：")
            for g in groups:
                print(f"  [{g.get('label') or g.get('reason_code')}] {g.get('count', 0)} 个")
                for it in (g.get("items") or [])[:10]:
                    print("    - " + str(it.get("relative_path") or ""))
                if len(g.get("items") or []) > 10 or g.get("truncated"):
                    print("    … 其余文件见报告/预检 JSON")
        if pf.get("reasons"):
            print("预检阻断：")
            for r in pf["reasons"]:
                print("  ✗ " + r)
        elif pf.get("warnings"):
            print("提示：")
            for w in pf["warnings"][:5]:
                print("  · " + w)
    return 0 if job["status"] == "READY" else 4


def cmd_run(args) -> int:
    store, fs, tools = _store(args)
    job = store.get_job(args.job_id)
    if job is None:
        print(f"任务不存在：{args.job_id}", file=sys.stderr)
        return 2
    if job["status"] == "PAUSED":
        store.set_pause(args.job_id, False)
    out = run_job(store, fs, tools, args.job_id)
    counts = store.counts(args.job_id)
    if args.json:
        _json({"job": out, "counts": counts})
    else:
        print(f"任务 {out['id']}：{out['status']}")
        trashed = counts.get("trashed_bytes", 0)
        suffix = f"，移入回收站 {trashed} 字节" if trashed else ""
        print(f"已转换 {counts['converted']}，已清理 {counts['cleaned']}，跳过 {counts['skipped']}，失败 {counts['failed']}，释放 {counts['released_bytes']} 字节{suffix}")
    return 0 if out["status"] == "COMPLETED" else (1 if out["status"] in ("PARTIAL", "FAILED") else 3)


def cmd_convert(args) -> int:
    store, fs, tools = _store(args)
    job = create_and_prepare(
        store, fs, tools, args.root, mode=args.mode, cleanup=args.cleanup, preset=args.preset,
        baseline=args.baseline, adaptive=args.adaptive, extract=False, concurrency=args.concurrency,
        allow_metadata_loss=getattr(args, "allow_metadata_loss", True),
        min_saving_ratio=getattr(args, "min_saving_percent", 10.0) / 100.0,
        x265_preset=getattr(args, "x265_preset", "auto"),
        video_encoder=getattr(args, "video_encoder", "software"),
    )
    pf = json.loads(job.get("preflight_json") or "{}")
    if not pf.get("passed"):
        if args.json:
            _json(job)
        else:
            print("预检阻断：")
            for r in pf.get("reasons", []):
                print("  ✗ " + r)
        return 4
    out = run_job(store, fs, tools, job["id"])
    counts = store.counts(job["id"])
    if args.json:
        _json({"job": out, "counts": counts})
    else:
        print(f"任务 {out['id']}：{out['status']}")
        trashed = counts.get("trashed_bytes", 0)
        suffix = f"，移入回收站 {trashed} 字节" if trashed else ""
        print(f"已转换 {counts['converted']}，已清理 {counts['cleaned']}，跳过 {counts['skipped']}，失败 {counts['failed']}，释放 {counts['released_bytes']} 字节{suffix}")
    return 0 if out["status"] == "COMPLETED" else (1 if out["status"] in ("PARTIAL", "FAILED") else 3)


def cmd_run_jobs(args) -> int:
    store, fs, tools = _store(args)
    if not args.job_ids:
        print("至少需要一个 jobId", file=sys.stderr)
        return 2
    results = run_jobs(store, fs, tools, list(args.job_ids), args.parallel)
    if args.json:
        _json(results)
    else:
        for r in results:
            if r.get("error"):
                print(f"{r['jobId']}  错误：{r['error']}")
            else:
                c = r.get("counts", {})
                print(f"{r['jobId']}  {r.get('status')}  转换 {c.get('converted', 0)} / 清理 {c.get('cleaned', 0)} / 跳过 {c.get('skipped', 0)} / 失败 {c.get('failed', 0)}")
    return 0 if all(r.get("status") == "COMPLETED" for r in results) else 1


def cmd_retry_cleanup(args) -> int:
    store, fs, tools = _store(args)
    try:
        job = retry_cleanup(store, fs, tools, args.job_id)
    except Exception as exc:
        print(f"重试清理失败：{exc}", file=sys.stderr)
        return 1
    print(f"任务 {job['id']} → {job['status']}")
    return 0 if job["status"] == "COMPLETED" else 1


def cmd_jobs(args) -> int:
    store, _, _ = _store(args)
    jobs = store.list_jobs(200)
    if args.json:
        _json(jobs)
    else:
        for j in jobs:
            print(_job_line(j))
    return 0


def cmd_status(args) -> int:
    store, _, _ = _store(args)
    job = store.get_job(args.job_id)
    if job is None:
        print("任务不存在", file=sys.stderr)
        return 2
    counts = store.counts(args.job_id)
    if args.json:
        _json({"job": job, "counts": counts,
               "preflight": json.loads(job.get("preflight_json") or "null")})
    else:
        print(_job_line(job))
        print(f"已转换 {counts['converted']}，已清理 {counts['cleaned']}，跳过 {counts['skipped']}，失败 {counts['failed']}")
        if job.get("error_message"):
            print("错误：" + job["error_message"])
    return 0


def cmd_pause(args) -> int:
    store, _, _ = _store(args)
    store.set_pause(args.job_id, True)
    print("已请求暂停；运行中的 run-job 会在文件边界停下。")
    return 0


def cmd_cancel(args) -> int:
    store, _, _ = _store(args)
    store.set_cancel(args.job_id, True)
    print("已请求取消；运行中的 run-job 会在文件边界停下，未开始的项将取消。")
    return 0


def cmd_metadata_policy(args) -> int:
    store, _, _ = _store(args)
    try:
        job = set_metadata_policy(store, args.job_id, bool(args.allow))
    except ValueError as exc:
        print(f"设置元数据许可失败：{exc}", file=sys.stderr)
        return 1
    if args.json:
        _json(job)
    else:
        state = "允许丢弃并压缩" if job.get("allow_metadata_loss") else "不许可（不兼容文件单独跳过）"
        print(f"任务 {job['id']}：{state}")
    return 0


def cmd_recover(args) -> int:
    store, fs, _ = _store(args)
    from .recovery import recover_incomplete
    messages = recover_incomplete(store, fs)
    if args.json:
        _json({"messages": messages})
    else:
        if not messages:
            print("没有需要恢复的 journal 或中断任务。")
        for m in messages:
            print(m)
    return 0


def cmd_extract(args) -> int:
    paths = resolve_data_paths(args.data_dir)
    configure_logging(paths.logs)
    fs = create_filesystem()
    tools = discover_tools()
    from .features import extract_features
    try:
        summary = extract_features(
            fs, tools, args.root, args.mode,
            concurrency=getattr(args, "concurrency", 8),
            lock_db_path=paths.jobs_db,
        )
    except Exception as exc:
        print(f"特征提取失败：{exc}", file=sys.stderr)
        return 1
    if args.json:
        import dataclasses
        _json(dataclasses.asdict(summary))
    else:
        print(f"已扫描 {summary.files_seen} 个文件；计算 {summary.computed}；复用父库 {summary.reused}；未变 {summary.unchanged}；失败 {summary.failed}")
        for e in summary.errors[:10]:
            print("  " + e)
    return 0 if summary.failed == 0 else 1


def cmd_duplicates(args) -> int:
    from .features import DuplicateOptions, analyze_duplicates, write_duplicate_report
    paths = resolve_data_paths(args.data_dir)
    configure_logging(paths.logs)
    try:
        opts = DuplicateOptions(hamming_threshold=args.threshold,
                                video_duration_tolerance=args.duration_tolerance)
        report = analyze_duplicates(args.root, opts, lock_db_path=paths.jobs_db)
        if args.out:
            write_duplicate_report(report, args.out)
    except Exception as exc:
        print(f"重复分析失败：{exc}", file=sys.stderr)
        return 1
    if args.json:
        _json(report)
    else:
        print(f"完全重复组：{len(report['exactGroups'])}；图片相似候选：{len(report['imageSimilar'])}；视频相似候选：{len(report['videoSimilar'])}")
        print("只读分析，不删除任何文件。")
    return 0


def cmd_version(args) -> int:
    payload = {
        "version": __version__,
        "display_version": display_version(),
        "quality_policy": QUALITY_POLICY_VERSION,
    }
    if getattr(args, "json", False):
        _json(payload)
    else:
        print(f"MediaSlim Python {display_version()} ({QUALITY_POLICY_VERSION})")
    return 0


def cmd_ui(args) -> int:
    from .web.server import serve
    serve(resolve_data_paths(args.data_dir), open_browser=not args.no_browser, port=args.port or None)
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="mediaslim", description="MediaSlim Python edition（本地媒体压缩）")
    p.add_argument("--data-dir", default=None,
                   help="本地任务库/日志/临时目录（默认可执行文件同级 MediaSlimData）")
    sub = p.add_subparsers(dest="command")

    t = sub.add_parser("tools", help="查看外部工具")
    t.add_argument("--json", action="store_true")
    t.set_defaults(func=cmd_tools)

    v = sub.add_parser("version", help="显示版本")
    v.add_argument("--json", action="store_true")
    v.set_defaults(func=cmd_version)

    sc = sub.add_parser("scan", help="只读扫描")
    sc.add_argument("root")
    sc.add_argument("--mode", choices=["image", "video"], default="image")
    sc.add_argument("--json", action="store_true")
    sc.set_defaults(func=cmd_scan)

    def add_job_options(sp):
        sp.add_argument("root")
        sp.add_argument("--mode", choices=["image", "video"], default="image")
        sp.add_argument("--cleanup", choices=["after", "oncommit", "keep", "trash"], default="after")
        sp.add_argument("--preset", choices=["lossless", "general", "low_quality", "custom"], default="lossless")
        sp.add_argument("--baseline", type=int, default=None)
        sp.add_argument("--adaptive", action=argparse.BooleanOptionalAction, default=True)
        sp.add_argument("--concurrency", type=int, default=None,
                        help="单任务文件并发（1–16；默认图片 8、视频 1）")
        sp.add_argument("--min-saving-percent", type=float, default=10.0,
                        help="最小节省比例（0-100，默认 10%%）")
        sp.add_argument("--x265-preset",
                        choices=["auto", "veryslow", "slower", "slow", "medium", "fast",
                                 "faster", "veryfast", "superfast", "ultrafast"],
                        default="auto",
                        help="视频 x265 编码速度（auto：无损=medium，其他=fast）")
        sp.add_argument("--video-encoder", choices=["software", "hardware"], default="software",
                        help="视频编码方式（software=x265；hardware=硬件加速，自动检测；硬件模式固定并发 1）")
        sp.add_argument("--allow-metadata-loss", action=argparse.BooleanOptionalAction, default=True,
                        help="允许丢弃 WebP 不兼容元数据并继续压缩（默认允许；用 --no-allow-metadata-loss 禁止）")

    pr = sub.add_parser("prepare", help="创建任务 + 扫描 + 预检")
    add_job_options(pr)
    pr.add_argument("--json", action="store_true")
    pr.set_defaults(func=cmd_prepare)

    cv = sub.add_parser("convert", help="创建 + 预检 + 执行")
    add_job_options(cv)
    cv.add_argument("--json", action="store_true")
    cv.set_defaults(func=cmd_convert)

    r = sub.add_parser("run-job", help="运行一个已预检通过的任务")
    r.add_argument("job_id")
    r.add_argument("--json", action="store_true")
    r.set_defaults(func=cmd_run)

    rj = sub.add_parser("run-jobs", help="并行运行多个已预检通过的任务")
    rj.add_argument("job_ids", nargs="+")
    rj.add_argument("--parallel", type=int, default=2)
    rj.add_argument("--json", action="store_true")
    rj.set_defaults(func=cmd_run_jobs)

    rc = sub.add_parser("retry-cleanup", help="只重试 PARTIAL 任务中 CLEANUP_FAILED 的 F8 清理，不重编码")
    rc.add_argument("job_id")
    rc.set_defaults(func=cmd_retry_cleanup)

    js = sub.add_parser("jobs", help="列出任务")
    js.add_argument("--json", action="store_true")
    js.set_defaults(func=cmd_jobs)

    st = sub.add_parser("status", help="查看任务状态")
    st.add_argument("job_id")
    st.add_argument("--json", action="store_true")
    st.set_defaults(func=cmd_status)

    for name, fn in (("pause", cmd_pause), ("cancel", cmd_cancel)):
        sp = sub.add_parser(name, help=name)
        sp.add_argument("job_id")
        sp.set_defaults(func=fn)

    mp = sub.add_parser("metadata-policy", help="设置预检阶段是否允许丢弃 WebP 不兼容元数据")
    mp.add_argument("job_id")
    mp_group = mp.add_mutually_exclusive_group(required=True)
    mp_group.add_argument("--allow", dest="allow", action="store_true")
    mp_group.add_argument("--deny", dest="allow", action="store_false")
    mp.add_argument("--json", action="store_true")
    mp.set_defaults(func=cmd_metadata_policy)

    rec = sub.add_parser("recover", help="对账崩溃后的 journal / 中断任务")
    rec.add_argument("--json", action="store_true")
    rec.set_defaults(func=cmd_recover)

    ex = sub.add_parser("extract", help="计算并写入 <root>/file-fp.db 特征库")
    ex.add_argument("root")
    ex.add_argument("--mode", choices=["image", "video", "both"], default="both")
    ex.add_argument("--concurrency", type=int, default=8, help="特征提取并发（1–16，默认 8）")
    ex.add_argument("--json", action="store_true")
    ex.set_defaults(func=cmd_extract)

    du = sub.add_parser("duplicates", help="只读重复/相似候选分析")
    du.add_argument("root")
    du.add_argument("--threshold", type=int, default=8)
    du.add_argument("--duration-tolerance", type=float, default=0.10)
    du.add_argument("--out", default="")
    du.add_argument("--json", action="store_true")
    du.set_defaults(func=cmd_duplicates)

    ui = sub.add_parser("ui", help="打开本地图形界面")
    ui.add_argument("--port", type=int, default=0)
    ui.add_argument("--no-browser", action="store_true")
    ui.set_defaults(func=cmd_ui)
    return p


def main(argv: list[str] | None = None) -> int:
    import multiprocessing
    multiprocessing.freeze_support()
    if sys.platform not in ("win32", "darwin"):
        print("MediaSlim 仅支持 Windows 和 macOS。", file=sys.stderr)
        return 2
    p = build_parser()
    args = p.parse_args(argv)
    if not getattr(args, "command", None):
        p.print_help()
        return 0
    try:
        if getattr(args, "command", None) not in (None, "version", "scan", "duplicates"):
            paths = resolve_data_paths(getattr(args, "data_dir", None))
            configure_logging(paths.logs)
        return int(args.func(args))
    except KeyboardInterrupt:
        print("已中断", file=sys.stderr)
        return 130
    except Exception as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
