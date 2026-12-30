from __future__ import annotations

import json
import os
import shutil

import pytest

from mediaslim.features import (
    DuplicateOptions, FingerprintStore, KEYFRAME_ALGO, PHASH_ALGO, analyze_duplicates,
    db_path_for_root, extract_features, phash_hex, write_duplicate_report,
)
from mediaslim.platforms import create_filesystem
from mediaslim.tools import ToolSet, discover_tools


def _store(root):
    st = FingerprintStore(db_path_for_root(str(root)))
    st.set_meta(index_state="complete", phash_algo_version=PHASH_ALGO,
                keyframe_algo_version=KEYFRAME_ALGO)
    return st


def _add_image(store, root, name, md5, size, phash, width=1000, height=800,
               lineage=None, needs_reconciliation=False, low_information=False,
               feature_state="ok", algo=PHASH_ALGO):
    return store.add_snapshot({
        "full_path": os.path.join(str(root), name), "content_md5": md5, "size": size,
        "mtime_ns": 1, "media_type": "image", "state": "active",
        "feature_state": feature_state, "feature_origin": "computed",
        "lineage_id": lineage, "needs_reconciliation": int(needs_reconciliation),
        "low_information": int(low_information), "width": width, "height": height,
        "phash": phash_hex(phash), "duration_ms": None, "keyframe_count": None,
        "algo_version": algo, "updated_at": "t",
    })


def _add_video(store, root, name, md5, size, duration_ms, frames, width=1280, height=720,
               lineage=None):
    fid = store.add_snapshot({
        "full_path": os.path.join(str(root), name), "content_md5": md5, "size": size,
        "mtime_ns": 1, "media_type": "video", "state": "active",
        "feature_state": "ok", "feature_origin": "computed", "lineage_id": lineage,
        "needs_reconciliation": 0, "low_information": 0, "width": width, "height": height,
        "phash": None, "duration_ms": duration_ms, "keyframe_count": len(frames),
        "algo_version": KEYFRAME_ALGO, "updated_at": "t",
    })
    store.set_keyframes(fid, [{"phash": phash_hex(f), "timestamp_ms": i * 1000,
                               "scene_score": 0.5, "low_information": 0}
                              for i, f in enumerate(frames)])
    return fid


def test_missing_database_is_not_created(tmp_path):
    with pytest.raises(FileNotFoundError):
        analyze_duplicates(str(tmp_path))
    assert not (tmp_path / "file-fp.db").exists()


def test_exact_groups_use_md5_size_and_exclude_unreconciled(tmp_path):
    with _store(tmp_path) as st:
        _add_image(st, tmp_path, "1.jpg", "same", 500, 1)
        _add_image(st, tmp_path, "2.jpg", "same", 500, 2)
        _add_image(st, tmp_path, "pending.jpg", "same", 500, 3, needs_reconciliation=True)
        _add_image(st, tmp_path, "other.jpg", "same", 600, 4)
        _add_image(st, tmp_path, "lin-a.jpg", "lin", 700, 5, lineage="lin-1")
        _add_image(st, tmp_path, "lin-b.jpg", "lin", 700, 6, lineage="lin-1")
    report = analyze_duplicates(str(tmp_path))
    assert len(report["exactGroups"]) == 1
    g = report["exactGroups"][0]
    assert g["count"] == 2 and g["reclaimableBytes"] == 500
    assert all("pending" not in f["fullPath"] for f in g["files"])
    assert report["needsReconciliation"] == 1


def test_image_similarity_filters_threshold_aspect_low_info_lineage(tmp_path):
    baseline = 0xAAAAAAAAAAAAAAAA
    with _store(tmp_path) as st:
        _add_image(st, tmp_path, "a.jpg", "ma", 100, baseline)
        _add_image(st, tmp_path, "b.jpg", "mb", 101, baseline ^ 0x3)
        _add_image(st, tmp_path, "distant.jpg", "mc", 102, 0x5555555555555555)
        _add_image(st, tmp_path, "lin-a.jpg", "md", 103, baseline, lineage="lineage")
        _add_image(st, tmp_path, "lin-b.jpg", "me", 104, baseline ^ 1, lineage="lineage")
        _add_image(st, tmp_path, "flat.jpg", "mf", 105, baseline ^ 1, low_information=True)
        _add_image(st, tmp_path, "tiny.jpg", "mg", 106, baseline ^ 1, width=32, height=32)
        _add_image(st, tmp_path, "wide.jpg", "mh", 107, baseline ^ 1, width=1600, height=800)
        _add_image(st, tmp_path, "pending.jpg", "mi", 108, baseline ^ 1, needs_reconciliation=True)
    report = analyze_duplicates(str(tmp_path), DuplicateOptions(hamming_threshold=8))
    pairs = report["imageSimilar"]
    assert any(p["a"]["fullPath"].endswith("a.jpg") and p["b"]["fullPath"].endswith("b.jpg")
               and p["hammingDistance"] == 2 for p in pairs)
    assert not any("distant" in p["a"]["fullPath"] or "distant" in p["b"]["fullPath"] for p in pairs)
    assert not any("lin-a" in p["a"]["fullPath"] and "lin-b" in p["b"]["fullPath"] for p in pairs)
    assert not any("flat.jpg" in p["a"]["fullPath"] or "flat.jpg" in p["b"]["fullPath"] for p in pairs)
    assert not any("tiny.jpg" in p["a"]["fullPath"] or "tiny.jpg" in p["b"]["fullPath"] for p in pairs)
    assert not any("wide.jpg" in p["a"]["fullPath"] or "wide.jpg" in p["b"]["fullPath"] for p in pairs)
    assert report["excludedSameLineagePairs"] >= 1
    assert report["excludedLowInformation"] == 2
    assert all(p["confidence"] == "candidate" for p in pairs)
    assert all(p["algorithmVersion"] == PHASH_ALGO for p in pairs)


def test_threshold_is_configurable(tmp_path):
    with _store(tmp_path) as st:
        _add_image(st, tmp_path, "a.jpg", "m1", 1, 0xFFFFFFFF00000000)
        _add_image(st, tmp_path, "b.jpg", "m2", 1, 0xFFFFFFFF00000000 ^ 0x1FF)
    assert analyze_duplicates(str(tmp_path), DuplicateOptions(hamming_threshold=8))["imageSimilar"] == []
    assert len(analyze_duplicates(str(tmp_path), DuplicateOptions(hamming_threshold=10))["imageSimilar"]) == 1


def test_video_similarity_requires_duration_and_three_frames(tmp_path):
    frames = [0x1111000011110000, 0x2222000022220000, 0x3333000033330000,
              0x4444000044440000, 0x5555000055550000]
    with _store(tmp_path) as st:
        _add_video(st, tmp_path, "a.mp4", "va", 5000, 10000, frames)
        _add_video(st, tmp_path, "b.mp4", "vb", 5001, 10500, [f ^ 3 for f in frames])
        _add_video(st, tmp_path, "lin-a.mp4", "vd", 5003, 10000, frames, lineage="vl")
        _add_video(st, tmp_path, "lin-b.mp4", "ve", 5004, 10000, frames, lineage="vl")
        _add_video(st, tmp_path, "long.mp4", "vf", 5005, 13000, frames)
        _add_video(st, tmp_path, "few.mp4", "vg", 5006, 10000, frames[:2])
    report = analyze_duplicates(str(tmp_path))
    pairs = report["videoSimilar"]
    assert any(p["a"]["fullPath"].endswith("a.mp4") and p["b"]["fullPath"].endswith("b.mp4")
               and p["matchedKeyframes"] == 5 and p["comparedFrames"] == 5 for p in pairs)
    assert not any("long.mp4" in p["a"]["fullPath"] or "long.mp4" in p["b"]["fullPath"] for p in pairs)
    assert not any("few.mp4" in p["a"]["fullPath"] or "few.mp4" in p["b"]["fullPath"] for p in pairs)
    assert report["excludedSameLineagePairs"] >= 1
    assert all(p["confidence"] == "candidate" for p in pairs)


def test_duplicate_exporters_write_json_csv(tmp_path):
    with _store(tmp_path) as st:
        _add_image(st, tmp_path, "dup1.jpg", "dup", 100, 1)
        _add_image(st, tmp_path, "dup2.jpg", "dup", 100, 2)
        _add_image(st, tmp_path, "sim1.jpg", "s1", 101, 0xAAAAAAAAAAAAAAAA)
        _add_image(st, tmp_path, "sim2.jpg", "s2", 102, 0xAAAAAAAAAAAAAAAA ^ 1)
    report = analyze_duplicates(str(tmp_path))
    jp, cp = write_duplicate_report(report, str(tmp_path / "out"))
    with open(jp, encoding="utf-8") as f:
        text = f.read()
    assert '"exactGroups"' in text and "sim1.jpg" in text
    lines = open(cp, encoding="utf-8-sig").read().splitlines()
    assert "image_similar_candidate" in "\n".join(lines)
    assert "exact" in lines[1]


def test_extract_images_then_duplicates_finds_identical_copies(tmp_path):
    tools = discover_tools()
    if not tools.is_complete:
        pytest.skip("external tools not available")
    from tests_helpers import make_jpeg
    src = tmp_path / "src"
    src.mkdir()
    make_jpeg(tools, str(src / "a.jpg"))
    shutil.copyfile(src / "a.jpg", src / "b.jpg")
    summary = extract_features(create_filesystem(), tools, str(src), "image")
    assert summary.computed == 2, summary.errors
    assert os.path.isfile(db_path_for_root(str(src)))
    report = analyze_duplicates(str(src))
    assert report["exactGroups"] and report["exactGroups"][0]["count"] >= 2
    # The feature database itself is never scanned as a media candidate.
    scan_files = {i["relative_path"] for i in __import__("mediaslim.scanner", fromlist=["scan_tree"]).scan_tree(
        create_filesystem(), str(src), "image").items}
    assert "file-fp.db" not in scan_files


def test_child_extraction_reuses_feature_rows_from_parent_database(tmp_path):
    tools = discover_tools()
    if not tools.is_complete:
        pytest.skip("external tools not available")
    from tests_helpers import make_jpeg
    child = tmp_path / "child"
    child.mkdir()
    make_jpeg(tools, str(child / "photo.jpg"))
    fs = create_filesystem()
    parent = extract_features(fs, tools, str(tmp_path), "image")
    assert parent.computed == 1
    parent_db = db_path_for_root(str(tmp_path))
    child_summary = extract_features(fs, tools, str(child), "image")
    assert child_summary.files_seen == 1
    assert child_summary.reused == 1 and child_summary.computed == 0
    assert parent_db in child_summary.donor_databases
    child_db = db_path_for_root(str(child))
    with FingerprintStore(child_db, read_only=True) as st:
        rows = st.get_active_rows()
        assert len(rows) == 1
        row = rows[0]
        assert row["feature_origin"] == "reused"
        assert row["feature_source_db"] == parent_db
        assert row["feature_state"] == "ok" and row["phash"]
        assert row["width"] > 0 and row["height"] > 0


def test_feature_extraction_indexes_webp_images_for_duplicates(tmp_path):
    from PIL import Image
    from mediaslim.platforms import create_filesystem
    from mediaslim.features import db_path_for_root, extract_features, analyze_duplicates
    tools = discover_tools()
    if not tools.is_complete:
        pytest.skip("external tools not available")
    source = tmp_path / "webps"
    source.mkdir()
    Image.new("RGB", (96, 96), (12, 34, 56)).save(source / "a.webp", "WEBP", lossless=True)
    (source / "b.webp").write_bytes((source / "a.webp").read_bytes())
    fs = create_filesystem()
    summary = extract_features(fs, tools, str(source), "image")
    assert summary.files_seen == 2 and summary.computed == 2 and summary.failed == 0
    assert os.path.isfile(db_path_for_root(str(source)))
    report = analyze_duplicates(str(source))
    assert len(report["exactGroups"]) == 1
    assert sorted(f["fullPath"] for f in report["exactGroups"][0]["files"]) == sorted(
        [str(source / "a.webp"), str(source / "b.webp")]
    )
    # Conversion scan must still skip already-efficient WebP outputs.
    from mediaslim.scanner import scan_tree
    assert scan_tree(fs, str(source), "image").items == []


def test_extract_features_emits_monotonic_progress(tmp_path):
    from PIL import Image
    source = tmp_path / "imgs"
    source.mkdir()
    for i in range(3):
        Image.new("RGB", (64, 64), (i * 30, 50, 90)).save(source / f"p{i}.jpg", "JPEG")
    events = []
    summary = extract_features(
        create_filesystem(), ToolSet(), str(source), "image",
        progress_callback=events.append,
    )
    assert summary.files_seen == 3 and summary.computed == 3 and summary.failed == 0
    percents = [e["percent"] for e in events]
    assert percents == sorted(percents)
    assert events[0]["phase"] == "scan"
    assert events[-1]["phase"] == "done" and events[-1]["percent"] == 100.0
    hash_events = [e for e in events if e["phase"] == "hash"]
    compute_events = [e for e in events if e["phase"] == "compute"]
    assert hash_events and hash_events[-1]["completed"] == 3 and hash_events[-1]["total"] == 3
    assert compute_events and compute_events[-1]["completed"] == 3 and compute_events[-1]["total"] == 3
    assert all(e["percent"] <= 30.0 for e in hash_events)
    assert compute_events[-1]["percent"] == 100.0


def test_extract_features_large_image_batch_uses_process_pool(tmp_path):
    from PIL import Image
    source = tmp_path / "many"
    source.mkdir()
    for i in range(64):
        Image.effect_noise((96, 96), 60).convert("RGB").save(
            source / f"p{i}.jpg", "JPEG", quality=85
        )
    events = []
    summary = extract_features(
        create_filesystem(), ToolSet(), str(source), "image",
        concurrency=2, progress_callback=events.append,
    )
    assert summary.files_seen == 64 and summary.computed == 64 and summary.failed == 0
    with FingerprintStore(db_path_for_root(str(source))) as st:
        rows = st.get_active_rows()
        assert len(rows) == 64 and all(r["feature_state"] == "ok" for r in rows)
    assert events[-1]["phase"] == "done" and events[-1]["percent"] == 100.0


def test_extract_features_concurrency_validation_and_parallel(tmp_path):
    from PIL import Image
    from mediaslim.platforms import create_filesystem
    tools = discover_tools()
    if not tools.is_complete:
        pytest.skip("external tools not available")
    source = tmp_path / "imgs"; source.mkdir()
    for i in range(4):
        Image.new("RGB", (48, 48), (i * 20, 40, 80)).save(source / f"p{i}.jpg", "JPEG")
    fs = create_filesystem()
    with pytest.raises(ValueError):
        extract_features(fs, tools, str(source), "image", concurrency=0)
    with pytest.raises(ValueError):
        extract_features(fs, tools, str(source), "image", concurrency=17)
    summary = extract_features(fs, tools, str(source), "image", concurrency=4)
    assert summary.files_seen == 4 and summary.computed == 4 and summary.failed == 0
