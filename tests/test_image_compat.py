"""Image compatibility regressions: BMP input, non-standard/duplicate EXIF+XMP."""
from __future__ import annotations

import json
import os
import struct
import subprocess

import pytest

from mediaslim.app_paths import AppPaths
from mediaslim.core.metadata_compare import compare_images
from mediaslim.engine import create_and_prepare, run_job
from mediaslim.exiftool import read_image_metadata_json
from mediaslim.platforms import create_filesystem
from mediaslim.store import JobStore
from mediaslim.tools import discover_tools


def _tools_or_skip():
    tools = discover_tools()
    if not tools.is_complete:
        pytest.skip("external tools not available: " + ", ".join(tools.missing()))
    return tools


def _store(tmp_path):
    paths = AppPaths(str(tmp_path / "data"))
    paths.ensure()
    return JobStore(paths.jobs_db)


def _make_pattern_jpeg(path, width=320, height=240):
    from PIL import Image
    im = Image.new("RGB", (width, height))
    px = im.load()
    for y in range(height):
        for x in range(width):
            px[x, y] = ((x * 3 + y) % 256, (y * 5) % 256, (x + y * 2) % 256)
    im.save(path, "JPEG", quality=88)


def _make_pattern_bmp(path, width=160, height=120, mode="RGB"):
    from PIL import Image
    im = Image.new("RGB", (width, height))
    px = im.load()
    for y in range(height):
        for x in range(width):
            px[x, y] = ((x * 3 + y) % 256, (y * 5) % 256, (x + y * 2) % 256)
    if mode == "P":
        im = im.quantize(colors=16)
    elif mode == "1":
        im = im.convert("1")
    im.save(path, "BMP")


def _jpeg_segments(data: bytes):
    """Split a JPEG file into marker segments plus the trailing scan data."""
    assert data[:2] == b"\xff\xd8"
    segments = []
    i = 2
    while i < len(data):
        assert data[i] == 0xFF, "invalid JPEG marker"
        marker = data[i + 1]
        if marker == 0xDA:
            segments.append(data[i:])
            break
        length = struct.unpack(">H", data[i + 2:i + 4])[0]
        segments.append(data[i:i + 2 + length])
        i += 2 + length
    return segments


def _join_segments(segments) -> bytes:
    return b"\xff\xd8" + b"".join(segments)


def _app1(payload: bytes) -> bytes:
    return b"\xff\xe1" + struct.pack(">H", len(payload) + 2) + payload


def _tagged_jpeg(tools, path):
    _make_pattern_jpeg(path)
    subprocess.run(
        [*tools.exiftool_cmd(), "-overwrite_original",
         "-Make=TestCam", "-Model=Model X",
         "-DateTimeOriginal=2017:04:16 03:32:47", "-ApertureValue=2.8",
         "-XMP-dc:Creator=Alice", "-XMP-xmp:ModifyDate=2020:01:02 03:04:05Z",
         str(path)],
        check=True, stdout=subprocess.DEVNULL,
    )
    return open(path, "rb").read()


def _xmp_packet(fields: dict[str, str]) -> bytes:
    attrs = "".join(f' {key}="{value}"' for key, value in fields.items())
    return (
        '<?xpacket begin="\xef\xbb\xbf" id="W5M0MpCehiHzreSzNTczkc9d"?>\n'
        '<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF '
        'xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
        '<rdf:Description rdf:about="" '
        'xmlns:dc="http://purl.org/dc/elements/1.1/" '
        'xmlns:xmp="http://ns.adobe.com/xap/1.0/" '
        'xmlns:exif="http://ns.adobe.com/exif/1.0/"'
        f'{attrs}/></rdf:RDF></x:xmpmeta>\n'
        '<?xpacket end="w"?>'
    ).encode("utf-8")


def _minimal_exif_only_make() -> bytes:
    make = b"TestCam\x00"
    ifd0 = (
        b"\x01\x00" + struct.pack("<HHI", 0x010F, 2, len(make))
        + struct.pack("<I", 8 + 2 + 12 + 4) + b"\x00\x00\x00\x00"
    )
    return b"II*\x00" + struct.pack("<I", 8) + ifd0 + make


def _make_duplicate_xmp_jpeg(tools, path):
    data = _tagged_jpeg(tools, path)
    segments = _jpeg_segments(data)
    xmp_index = next(
        i for i, seg in enumerate(segments)
        if seg[1] == 0xE1 and seg[4:33].startswith(b"http://ns.adobe.com/xap/1.0/")
    )
    first_xmp = _app1(
        b"http://ns.adobe.com/xap/1.0/\x00"
        + _xmp_packet({"xmp:ModifyDate": "2020:01:02 03:04:05Z"})
    )
    segments.insert(xmp_index, first_xmp)
    with open(path, "wb") as f:
        f.write(_join_segments(segments))


def _make_duplicate_exif_jpeg(tools, path):
    data = _tagged_jpeg(tools, path)
    segments = _jpeg_segments(data)
    exif_index = next(
        i for i, seg in enumerate(segments)
        if seg[1] == 0xE1 and seg[4:9] == b"Exif\x00"
    )
    segments.insert(exif_index, _app1(b"Exif\x00\x00" + _minimal_exif_only_make()))
    with open(path, "wb") as f:
        f.write(_join_segments(segments))


def _make_nonstandard_xmp_header_jpeg(tools, path):
    data = _tagged_jpeg(tools, path)
    segments = _jpeg_segments(data)
    for i, seg in enumerate(segments):
        if seg[1] == 0xE1 and seg[4:33].startswith(b"http://ns.adobe.com/xap/1.0/"):
            payload = seg[4:]
            nonstandard = (
                b"http://ns.adobe.com/xap/1.0/"
                + payload[len(b"http://ns.adobe.com/xap/1.0/\x00"):]
            )
            segments[i] = _app1(nonstandard)
            break
    else:
        raise AssertionError("XMP APP1 marker not found")
    with open(path, "wb") as f:
        f.write(_join_segments(segments))


def _make_lowercase_exif_header_jpeg(tools, path):
    data = _tagged_jpeg(tools, path)
    segments = _jpeg_segments(data)
    for i, seg in enumerate(segments):
        if seg[1] == 0xE1 and seg[4:9] == b"Exif\x00":
            payload = b"exif\x00\x00" + seg[4 + 6:]
            segments[i] = _app1(payload)
            break
    else:
        raise AssertionError("EXIF APP1 marker not found")
    with open(path, "wb") as f:
        f.write(_join_segments(segments))


def _run_single_image_job(tmp_path, tools, source_path, *, preset="general"):
    root = tmp_path / "src"
    root.mkdir(exist_ok=True)
    target = root / os.path.basename(source_path)
    if not target.exists():
        os.replace(source_path, target)
    store = _store(tmp_path)
    fs = create_filesystem()
    job = create_and_prepare(
        store, fs, tools, str(root), mode="image", cleanup="keep", preset=preset,
        adaptive=False, extract=False, concurrency=1, min_saving_ratio=0.0,
    )
    pre = json.loads(job["preflight_json"])
    assert pre["passed"], pre["reasons"]
    out = run_job(store, fs, tools, job["id"])
    assert out["status"] == "COMPLETED"
    item = store.get_items(job["id"])[0]
    return root, item, store


def test_bmp_converts_through_lossless_intermediate_and_keeps_pixels(tmp_path):
    tools = _tools_or_skip()
    source = tmp_path / "photo.bmp"
    _make_pattern_bmp(source)

    root, item, store = _run_single_image_job(tmp_path, tools, source, preset="lossless")
    assert item["state"] == "COMMITTED", item["error_message"]
    output = root / "photo.webp"
    assert output.exists() and (root / "photo.bmp").exists()
    assert not list(root.glob(".mediaslim.*"))

    from PIL import Image
    with Image.open(root / "photo.bmp") as src_im, Image.open(output) as out_im:
        assert src_im.size == out_im.size
        assert src_im.convert("RGBA").tobytes() == out_im.convert("RGBA").tobytes()


def test_bmp_palette_and_monochrome_convert(tmp_path):
    tools = _tools_or_skip()
    for mode in ("P", "1"):
        case_dir = tmp_path / mode
        case_dir.mkdir()
        source = case_dir / f"palette_{mode}.bmp"
        _make_pattern_bmp(source, mode=mode)
        root, item, _ = _run_single_image_job(
            case_dir, tools, source, preset="lossless",
        )
        assert item["state"] == "COMMITTED", (mode, item["error_message"])
        assert (root / f"palette_{mode}.webp").exists()


@pytest.mark.parametrize(
    "builder, field",
    [
        (_make_duplicate_xmp_jpeg, "XMP-dc:Creator"),
        (_make_duplicate_exif_jpeg, "ExifIFD:DateTimeOriginal"),
        (_make_nonstandard_xmp_header_jpeg, "XMP-dc:Creator"),
        (_make_lowercase_exif_header_jpeg, "IFD0:Make"),
    ],
    ids=["duplicate-xmp", "duplicate-exif", "nonstandard-xmp-header",
         "lowercase-exif-header"],
)
def test_jpeg_nonstandard_or_duplicate_metadata_segments_are_preserved(
    tmp_path, builder, field,
):
    tools = _tools_or_skip()
    source = tmp_path / f"{builder.__name__}.jpg"
    builder(tools, source)
    source_meta = read_image_metadata_json(tools, str(source))
    assert field in json.loads(source_meta)[0]

    root, item, _ = _run_single_image_job(tmp_path, tools, source)
    assert item["state"] == "COMMITTED", item["error_message"]
    output = root / source.name.replace(".jpg", ".webp")
    assert output.exists()
    out_meta = read_image_metadata_json(tools, str(output))
    assert field in json.loads(out_meta)[0]
    assert compare_images(source_meta, out_meta).passed
    assert not list(root.glob(".mediaslim.*"))


def test_truncated_jpeg_fails_safely_and_keeps_source(tmp_path):
    tools = _tools_or_skip()
    root = tmp_path / "src"
    root.mkdir()
    source = root / "broken.jpg"
    _make_pattern_jpeg(source)
    data = source.read_bytes()
    source.write_bytes(data[:-2])

    store = _store(tmp_path)
    fs = create_filesystem()
    job = create_and_prepare(
        store, fs, tools, str(root), mode="image", cleanup="after",
        preset="general", adaptive=False, extract=False, concurrency=1,
        min_saving_ratio=0.0,
    )
    run_job(store, fs, tools, job["id"])
    item = store.get_items(job["id"])[0]
    assert item["state"] in ("FAILED", "SKIPPED")
    assert item["state"] != "CLEANED"
    assert source.exists()
    assert not (root / "broken.webp").exists()
    assert not list(root.glob(".mediaslim.*"))


def test_png_exif_xmp_metadata_preserved_after_cwebp_drop(tmp_path):
    tools = _tools_or_skip()
    root = tmp_path / "src"
    root.mkdir()
    photo = root / "photo.png"
    from PIL import Image
    Image.effect_noise((640, 480), 50).convert("RGB").save(photo, "PNG")
    subprocess.run(
        [*tools.exiftool_cmd(), "-overwrite_original",
         "-Orientation#=6", "-XResolution=300", "-YResolution=300",
         "-ResolutionUnit=2", "-ExifImageWidth=640", "-ExifImageHeight=480",
         "-DateTimeOriginal=2020:01:02 03:04:05", "-ColorSpace=sRGB",
         "-XMP-dc:Creator=Alice", str(photo)],
        check=True, stdout=subprocess.DEVNULL,
    )
    source_meta = read_image_metadata_json(tools, str(photo))
    source_json = json.loads(source_meta)[0]
    assert "IFD0:Orientation" in source_json
    assert "ExifIFD:DateTimeOriginal" in source_json
    store = _store(tmp_path)
    fs = create_filesystem()
    job = create_and_prepare(
        store, fs, tools, str(root), mode="image", cleanup="keep",
        preset="general", adaptive=True, extract=False, concurrency=1,
        min_saving_ratio=0.0,
    )
    pre = json.loads(job["preflight_json"])
    assert pre["passed"], pre["reasons"]
    out = run_job(store, fs, tools, job["id"])
    assert out["status"] == "COMPLETED"
    item = store.get_items(job["id"])[0]
    assert item["state"] == "COMMITTED", item["error_message"]
    output = root / "photo.webp"
    assert output.exists()
    out_meta = read_image_metadata_json(tools, str(output))
    out_json = json.loads(out_meta)[0]
    assert out_json.get("IFD0:Orientation") == 6
    assert out_json.get("ExifIFD:DateTimeOriginal") == "2020:01:02 03:04:05"
    assert out_json.get("XMP-dc:Creator") == "Alice"
    assert compare_images(source_meta, out_meta).passed
