"""Per-job manifest.json / manifest.csv report generation."""
from __future__ import annotations

import csv
import json
import os
from datetime import datetime, timezone

from .store import JobStore


def write_report(store: JobStore, job_id: str) -> str:
    job = store.get_job(job_id)
    if job is None:
        raise ValueError(f"任务不存在：{job_id}")
    report_dir = job.get("report_dir") or os.path.join(
        os.path.dirname(os.path.abspath(store.db_path)), "reports", job_id
    )
    os.makedirs(report_dir, exist_ok=True)
    items = store.get_items(job_id)
    counts = store.counts(job_id)
    report_items = []
    for it in items:
        check = store.get_metadata_check(it["id"])
        try:
            ignored = json.loads((check or {}).get("ignored_fields_json") or "[]")
        except (TypeError, ValueError):
            ignored = []
        if not isinstance(ignored, list):
            ignored = []
        report_items.append({
            "id": it["id"], "relative_path": it["relative_path"],
            "original_path": it["original_path"], "final_output_path": it["final_output_path"],
            "backup_path": it.get("backup_path"), "cleanup_target_path": it["cleanup_target_path"],
            "kind": it["kind"], "source_size": it["source_size"], "source_mtime_ns": it["source_mtime_ns"],
            "source_tier": it.get("source_tier"), "source_quality_json": it.get("source_quality_json"),
            "effective_params_json": it.get("effective_params_json"), "state": it["state"],
            "output_size": it.get("output_size"), "output_digest": it.get("output_digest"),
            "error_code": it.get("error_code"), "error_message": it.get("error_message"),
            "ignored_fields": ignored,
            "released_bytes": it["released_bytes"], "trash_path": it.get("trash_path"),
            "updated_at": it["updated_at"],
        })
    video_encoder = job.get("video_encoder") or "software"
    hardware_info: dict = {}
    if video_encoder == "hardware":
        try:
            preflight = json.loads(job.get("preflight_json") or "{}")
            if isinstance(preflight.get("hardware"), dict):
                hardware_info = preflight["hardware"]
        except (TypeError, ValueError):
            hardware_info = {}
    manifest = {
        "schema": "mediaslim-manifest-python-1",
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "job": {
            "id": job["id"], "root_path": job["root_path"], "mode": job["mode"],
            "cleanup": job["cleanup"], "preset": job["preset"], "baseline": job["baseline"],
            "video_encoder": video_encoder,
            "hardware_backend": hardware_info.get("backend") if video_encoder == "hardware" else None,
            "hardware_gpu": hardware_info.get("gpu_name") if video_encoder == "hardware" else None,
            "hardware_quality_mapping": (
                "community-hardware-v1" if video_encoder == "hardware" else None
            ),
            "adaptive": bool(job["adaptive"]), "extract": bool(job["extract"]),
            "allow_metadata_loss": bool(job.get("allow_metadata_loss")),
            "min_saving_ratio": float(job.get("min_saving_ratio") or 0.10),
            "x265_preset": job.get("x265_preset"),
            "concurrency": job["concurrency"], "status": job["status"],
            "created_at": job["created_at"], "started_at": job["started_at"],
            "finished_at": job["finished_at"], "error_message": job.get("error_message"),
        },
        "counts": counts,
        "items": report_items,
    }
    json_path = os.path.join(report_dir, "manifest.json")
    with open(json_path, "w", encoding="utf-8") as f:
        json.dump(manifest, f, ensure_ascii=False, indent=2)
    csv_path = os.path.join(report_dir, "manifest.csv")
    columns = [
        "relative_path", "kind", "source_size", "output_size", "state", "released_bytes",
        "trash_path", "error_code", "error_message", "source_tier", "effective_params_json",
        "ignored_fields", "original_path", "final_output_path", "cleanup_target_path",
    ]
    with open(csv_path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=columns, extrasaction="ignore")
        w.writeheader()
        for it in report_items:
            w.writerow({k: (json.dumps(it.get(k), ensure_ascii=False)
                            if k == "ignored_fields" else it.get(k)) for k in columns})
    store.update_job(job_id, report_dir=report_dir)
    return report_dir
