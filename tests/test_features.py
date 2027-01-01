from __future__ import annotations

import json
import os
import shutil
import subprocess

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


def _touch(root, name):
    path = os.path.join(str(root), name)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    open(path, "wb").close()
    return path


def _add_image(store, root, name, md5, size, phash, width=1000, height=800,
               lineage=None, needs_reconciliation=False, low_information=False,
               feature_state="ok", algo=PHASH_ALGO):
    _touch(root, name)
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
    _touch(root, name)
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


def test_extract_features_only_hashes_changed_and_new_files(tmp_path, monkeypatch):
    from PIL import Image
    import mediaslim.features as feature_mod
    source = tmp_path / "imgs"
    source.mkdir()
    Image.new("RGB", (64, 64), (10, 20, 30)).save(source / "a.jpg", "JPEG")
    Image.new("RGB", (64, 64), (40, 50, 60)).save(source / "b.jpg", "JPEG")
    Image.new("RGB", (64, 64), (70, 80, 90)).save(source / "c.jpg", "JPEG")
    fs = create_filesystem()
    first = extract_features(fs, ToolSet(), str(source), "image")
    assert first.files_seen == 3 and first.computed == 3 and first.failed == 0

    # User manually deletes b, replaces c with new content, adds d; a is unchanged.
    (source / "b.jpg").unlink()
    Image.new("RGB", (96, 48), (5, 6, 7)).save(source / "c.jpg", "JPEG")
    Image.new("RGB", (64, 64), (100, 110, 120)).save(source / "d.jpg", "JPEG")

    hashed = []
    real_md5 = feature_mod.md5_file

    def tracking_md5(path):
        hashed.append(os.path.basename(path))
        return real_md5(path)

    monkeypatch.setattr(feature_mod, "md5_file", tracking_md5)
    second = extract_features(fs, ToolSet(), str(source), "image")
    assert second.files_seen == 3
    assert second.unchanged == 1
    assert second.computed == 2
    assert second.missing == 1
    assert sorted(hashed) == ["c.jpg", "d.jpg"]
    with FingerprintStore(db_path_for_root(str(source)), read_only=True) as st:
        active = {os.path.basename(r["full_path"]): r for r in st.get_active_rows()}
        assert set(active) == {"a.jpg", "c.jpg", "d.jpg"}
        missing = st._conn.execute(
            "SELECT full_path FROM catalog WHERE state='missing'"
        ).fetchall()
        assert [os.path.basename(r[0]) for r in missing] == ["b.jpg"]


def test_duplicate_analysis_ignores_files_deleted_from_disk_without_modifying_db(tmp_path):
    with _store(tmp_path) as st:
        _add_image(st, tmp_path, "keep1.jpg", "same", 500, 0x0000000000000001)
        _add_image(st, tmp_path, "keep2.jpg", "same", 500, 0xFFFFFFFF00000000)
        _add_image(st, tmp_path, "gone.jpg", "same", 500, 3)
        _add_image(st, tmp_path, "sim-keep.jpg", "s1", 600, 0xAAAAAAAAAAAAAAAA)
        _add_image(st, tmp_path, "sim-gone.jpg", "s2", 601, 0xAAAAAAAAAAAAAAAA ^ 1)
        gone_a = os.path.join(str(tmp_path), "gone.jpg")
        gone_sim = os.path.join(str(tmp_path), "sim-gone.jpg")
        ids = [r["id"] for r in st.get_active_rows() if r["full_path"] in (gone_a, gone_sim)]
    os.remove(gone_a)
    os.remove(gone_sim)

    report = analyze_duplicates(str(tmp_path))
    assert len(report["exactGroups"]) == 1
    assert sorted(f["fullPath"] for f in report["exactGroups"][0]["files"]) == sorted(
        [str(tmp_path / "keep1.jpg"), str(tmp_path / "keep2.jpg")]
    )
    assert report["imageSimilar"] == []
    assert all(f["fullPath"] not in (gone_a, gone_sim) for f in report["files"])
    assert report["excludedMissingFiles"] == 2
    # Read-only analysis must not mark rows missing or otherwise mutate the DB.
    with FingerprintStore(db_path_for_root(str(tmp_path)), read_only=True) as st:
        states = {r["id"]: r["state"] for r in st.get_active_rows()}
        assert all(fid in states and states[fid] == "active" for fid in ids)


def test_optimized_image_similarity_index_matches_naive_pairwise(tmp_path):
    import random
    rng = random.Random(7)
    rows = []
    dims = [(1200, 800), (1600, 1000), (900, 700), (1000, 800)]
    with _store(tmp_path) as st:
        for i in range(140):
            w, h = rng.choice(dims)
            ph = rng.choice([
                0xAAAAAAAAAAAAAAAA, 0x5555555555555555, 0x0F0F0F0F0F0F0F0F,
            ]) ^ rng.getrandbits(12)
            lineage = f"line-{rng.randrange(8)}" if rng.random() < 0.2 else None
            fid = _add_image(st, tmp_path, f"img{i}.jpg", f"m{i}", 100 + i, ph,
                             width=w, height=h, lineage=lineage)
            rows.append((fid, ph, w / h, lineage))
    tolerance = 0.05
    expected = []
    excluded_same_lineage = 0
    for i in range(len(rows)):
        ia, pa, ara, la = rows[i]
        for j in range(i + 1, len(rows)):
            ib, pb, arb, lb = rows[j]
            ardiff = abs(ara - arb) / max(ara, arb)
            if ardiff > tolerance:
                continue
            if la and la == lb:
                excluded_same_lineage += 1
                continue
            d = (pa ^ pb).bit_count()
            if d <= 8:
                expected.append((ia, ib, d, round(ardiff, 5)))
    expected.sort(key=lambda x: (x[2], x[0], x[1]))
    report = analyze_duplicates(str(tmp_path), DuplicateOptions(hamming_threshold=8))
    got = [(p["a"]["fileId"], p["b"]["fileId"], p["hammingDistance"],
            p["aspectRatioDifference"]) for p in report["imageSimilar"]]
    assert got == expected
    assert report["excludedSameLineagePairs"] == excluded_same_lineage


def test_extract_features_computes_identical_content_once_per_batch(tmp_path, monkeypatch):
    from PIL import Image
    import mediaslim.features as feature_mod
    source = tmp_path / "imgs"
    source.mkdir()
    Image.new("RGB", (64, 64), (10, 20, 30)).save(source / "a.jpg", "JPEG")
    shutil.copyfile(source / "a.jpg", source / "b.jpg")
    Image.new("RGB", (64, 64), (90, 80, 70)).save(source / "c.jpg", "JPEG")

    calls = []
    real_compute = feature_mod.compute_image_features

    def tracking_compute(path):
        calls.append(os.path.basename(path))
        return real_compute(path)

    monkeypatch.setattr(feature_mod, "compute_image_features", tracking_compute)
    summary = extract_features(create_filesystem(), ToolSet(), str(source), "image")
    assert summary.files_seen == 3 and summary.computed == 3 and summary.failed == 0
    assert len(calls) == 2
    with FingerprintStore(db_path_for_root(str(source)), read_only=True) as st:
        rows = {os.path.basename(r["full_path"]): r for r in st.get_active_rows()}
        assert rows["a.jpg"]["phash"] == rows["b.jpg"]["phash"]
        assert rows["a.jpg"]["phash"] != rows["c.jpg"]["phash"]


def test_extract_features_reuses_existing_same_store_features_for_new_copy(
    tmp_path, monkeypatch,
):
    from PIL import Image
    import mediaslim.features as feature_mod
    source = tmp_path / "imgs"
    source.mkdir()
    Image.new("RGB", (64, 64), (10, 20, 30)).save(source / "a.jpg", "JPEG")
    fs = create_filesystem()
    first = extract_features(fs, ToolSet(), str(source), "image")
    assert first.computed == 1 and first.reused == 0
    shutil.copyfile(source / "a.jpg", source / "b.jpg")

    def fail_compute(path):
        raise AssertionError("identical existing content must be reused, not recomputed")

    monkeypatch.setattr(feature_mod, "compute_image_features", fail_compute)
    second = extract_features(fs, ToolSet(), str(source), "image")
    assert second.files_seen == 2
    assert second.unchanged == 1 and second.reused == 1 and second.computed == 0
    assert second.failed == 0
    with FingerprintStore(db_path_for_root(str(source)), read_only=True) as st:
        rows = {os.path.basename(r["full_path"]): r for r in st.get_active_rows()}
        assert rows["b.jpg"]["feature_origin"] == "reused"
        assert rows["b.jpg"]["feature_source_db"] == db_path_for_root(str(source))


def test_video_feature_extraction_uses_lightweight_probe_and_parallel_frames(tmp_path):
    tools = discover_tools()
    if not (tools.ffmpeg and tools.ffprobe):
        pytest.skip("ffmpeg/ffprobe not available")
    from mediaslim import mediaprobe
    from mediaslim.features import (
        _frame_gray_binary, compute_video_features, is_low_information, phash_64,
        phash_hex,
    )
    clip = tmp_path / "clip.mp4"
    r = subprocess.run(
        [tools.ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
         "-f", "lavfi", "-i", "testsrc2=size=320x240:rate=10", "-t", "1",
         "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", str(clip)],
        capture_output=True, text=True,
    )
    if r.returncode != 0:
        pytest.skip("ffmpeg cannot create test video: " + (r.stderr or "")[:200])
    full = mediaprobe.probe_video(tools, str(clip))
    basic = mediaprobe.probe_video_basic(tools, str(clip))
    fv = full.primary_video
    bv = basic.primary_video
    assert basic.duration_seconds == full.duration_seconds
    assert (bv.width, bv.height, bv.rotation) == (fv.width, fv.height, fv.rotation)

    feat = compute_video_features(tools, str(clip), frame_workers=5)
    assert feat["keyframe_count"] == 5 and feat["duration_ms"] == 1000
    fracs = (0.1, 0.3, 0.5, 0.7, 0.9)
    expected = []
    for frac in fracs:
        gray = _frame_gray_binary(tools, str(clip), full.duration_seconds * frac)
        assert gray is not None
        expected.append((phash_hex(phash_64(gray)), is_low_information(gray)))
    assert [(f["phash"], bool(f["low_information"])) for f in feat["frames"]] == expected


def test_extract_features_cancel_rolls_back_and_raises(tmp_path):
    import threading
    from PIL import Image
    from mediaslim.features import FeatureOperationCancelled
    source = tmp_path / "imgs"
    source.mkdir()
    for i in range(4):
        Image.new("RGB", (64, 64), (i * 20, 40, 80)).save(source / f"p{i}.jpg", "JPEG")
    fs = create_filesystem()
    with pytest.raises(FeatureOperationCancelled):
        extract_features(fs, ToolSet(), str(source), "image",
                         cancel_check=lambda: True)
    assert not os.path.exists(db_path_for_root(str(source)))

    first = extract_features(fs, ToolSet(), str(source), "image")
    assert first.computed == 4
    # Change all files so compute starts, then cancel; prior DB rows must remain intact.
    for i, p in enumerate(sorted(source.glob("*.jpg"))):
        Image.new("RGB", (64, 64), (250 - i * 15, 20, 90)).save(p, "JPEG")
    import mediaslim.features as feature_mod
    cancel = threading.Event()
    original_compute = feature_mod._compute_feature_task

    def cancelling_compute(mode, path, tools, frame_workers=1):
        cancel.set()
        return original_compute(mode, path, tools, frame_workers)

    original_batch = feature_mod._compute_feature_batch

    def cancelling_batch(tasks):
        cancel.set()
        return original_batch(tasks)

    feature_mod._compute_feature_batch = cancelling_batch
    try:
        with pytest.raises(FeatureOperationCancelled):
            extract_features(fs, ToolSet(), str(source), "image",
                             concurrency=2, cancel_check=cancel.is_set)
    finally:
        feature_mod._compute_feature_batch = original_batch
    with FingerprintStore(db_path_for_root(str(source)), read_only=True) as st:
        rows = st.get_active_rows()
        assert len(rows) == 4 and all(r["feature_state"] == "ok" for r in rows)


def test_feature_and_duplicate_root_lock_conflict(tmp_path):
    from mediaslim.filelock import RootLockError, acquire_root_lock
    from PIL import Image
    source = tmp_path / "imgs"
    child = source / "sub" / "deeper"
    child.mkdir(parents=True)
    Image.new("RGB", (64, 64), (10, 20, 30)).save(source / "a.jpg", "JPEG")
    Image.new("RGB", (64, 64), (10, 20, 30)).save(child / "b.jpg", "JPEG")
    fs = create_filesystem()
    extract_features(fs, ToolSet(), str(source), "image")
    extract_features(fs, ToolSet(), str(child), "image")
    lock_db = str(tmp_path / "jobs.db")
    lock = acquire_root_lock(lock_db, str(source))
    try:
        for target in (source, child):
            with pytest.raises(RootLockError):
                extract_features(fs, ToolSet(), str(target), "image", lock_db_path=lock_db)
            with pytest.raises(RootLockError):
                analyze_duplicates(str(target), lock_db_path=lock_db)
        sibling = tmp_path / "sibling"
        sibling.mkdir()
        Image.new("RGB", (64, 64), (10, 20, 30)).save(sibling / "c.jpg", "JPEG")
        sibling_lock = acquire_root_lock(lock_db, str(sibling))
        sibling_lock.release()
    finally:
        lock.release()
    # A child lock also blocks an ancestor root, and release frees it.
    child_lock = acquire_root_lock(lock_db, str(child))
    try:
        with pytest.raises(RootLockError):
            extract_features(fs, ToolSet(), str(source), "image", lock_db_path=lock_db)
    finally:
        child_lock.release()
    unlocked = acquire_root_lock(lock_db, str(source))
    unlocked.release()


def test_root_lock_entry_layout_separates_content_and_lock_byte(tmp_path):
    from pathlib import Path
    from mediaslim import filelock
    from mediaslim.filelock import RootLockError, acquire_root_lock, root_lock_path

    assert filelock.ROOT_LOCK_OFFSET >= filelock.ROOT_LOCK_CONTENT_BYTES
    assert filelock.ROOT_LOCK_SIZE == filelock.ROOT_LOCK_OFFSET + 1
    lock_db = str(tmp_path / "jobs.db")
    source = tmp_path / "src"
    source.mkdir()
    child = source / "child"
    child.mkdir()
    sibling = tmp_path / "sibling"
    sibling.mkdir()

    lock = acquire_root_lock(lock_db, str(source))
    entry_path = Path(root_lock_path(lock_db, str(source)))
    try:
        # Windows 字节锁为强制锁：只读取内容区，不触碰被锁定的偏移字节。
        assert entry_path.stat().st_size == filelock.ROOT_LOCK_SIZE
        with open(entry_path, "rb") as handle:
            content_region = handle.read(filelock.ROOT_LOCK_CONTENT_BYTES)
        assert len(content_region) == filelock.ROOT_LOCK_CONTENT_BYTES
        content = content_region.split(b"\x00", 1)[0]
        expected = filelock._canonical_root(str(source)).encode("utf-8")
        assert content == expected
        # 锁字节位于内容区之外，内容区尾部为固定长度零填充。
        assert content_region[len(expected) :] == (
            b"\x00" * (filelock.ROOT_LOCK_CONTENT_BYTES - len(expected))
        )
        with pytest.raises(RootLockError):
            acquire_root_lock(lock_db, str(child))
        with acquire_root_lock(lock_db, str(sibling)) as sibling_lock:
            assert sibling_lock.root == filelock._canonical_root(str(sibling))
    finally:
        lock.release()
    assert not entry_path.exists()
    # 释放后可重新获取。
    reacquired = acquire_root_lock(lock_db, str(source))
    try:
        assert entry_path.exists()
    finally:
        reacquired.release()


def test_root_lock_cleans_stale_entries(tmp_path):
    from pathlib import Path
    from mediaslim import filelock
    from mediaslim.filelock import RootLockError, acquire_root_lock, root_lock_path

    lock_db = str(tmp_path / "jobs.db")
    locks_dir = Path(lock_db).parent / "locks"
    locks_dir.mkdir(parents=True)
    stale_root = tmp_path / "stale"
    stale_root.mkdir()
    stale_path = Path(root_lock_path(lock_db, str(stale_root)))
    payload = filelock._canonical_root(str(stale_root)).encode("utf-8")
    stale_path.write_bytes(
        payload + b"\x00" * (filelock.ROOT_LOCK_SIZE - len(payload))
    )
    legacy_stale = locks_dir / "root-legacy-stale.lock"
    legacy_stale.write_bytes(b"/old/legacy/root")

    other = tmp_path / "other"
    other.mkdir()
    with acquire_root_lock(lock_db, str(other)):
        assert not stale_path.exists()
        assert not legacy_stale.exists()
        with pytest.raises(RootLockError):
            acquire_root_lock(lock_db, str(other))


def test_root_lock_fails_closed_when_active_entry_content_unreadable(tmp_path, monkeypatch):
    from mediaslim import filelock
    from mediaslim.filelock import RootLockError, acquire_root_lock

    lock_db = str(tmp_path / "jobs.db")
    source = tmp_path / "src"
    source.mkdir()
    sibling = tmp_path / "sibling"
    sibling.mkdir()
    lock = acquire_root_lock(lock_db, str(source))
    try:
        def _fail(_fd):
            raise OSError("simulated read failure")

        monkeypatch.setattr(filelock, "_read_root_content", _fail)
        with pytest.raises(RootLockError):
            acquire_root_lock(lock_db, str(sibling))
        monkeypatch.setattr(filelock, "_read_root_content", lambda _fd: b"")
        with pytest.raises(RootLockError):
            acquire_root_lock(lock_db, str(sibling))
    finally:
        lock.release()


def test_analyze_duplicates_cancel_check(tmp_path):
    from mediaslim.features import FeatureOperationCancelled
    with _store(tmp_path) as st:
        _add_image(st, tmp_path, "a.jpg", "same", 100, 1)
        _add_image(st, tmp_path, "b.jpg", "same", 100, 2)
    with pytest.raises(FeatureOperationCancelled):
        analyze_duplicates(str(tmp_path), cancel_check=lambda: True)
