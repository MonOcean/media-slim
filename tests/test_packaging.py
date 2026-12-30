from __future__ import annotations

import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _build_script():
    spec = importlib.util.spec_from_file_location(
        "mediaslim_build_python_app", ROOT / "scripts" / "build_python_app.py"
    )
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def test_windows_build_metadata_is_complete_and_matches_version():
    script = _build_script()
    version = script.project_version(ROOT)
    from mediaslim import __version__
    assert version == __version__
    values = script._version_tuple(version)
    four = ".".join(str(n) for n in values)
    three = ".".join(str(n) for n in values[:3])
    info = script.windows_version_info(version)
    assert f"filevers={values}" in info
    assert "StringStruct(u'ProductName', u'MediaSlim')" in info
    assert "StringStruct(u'OriginalFilename', u'MediaSlim.exe')" in info
    assert f"StringStruct(u'ProductVersion', u'{four}')" in info
    manifest = script.windows_manifest(version)
    assert 'level="asInvoker"' in manifest
    assert "<longPathAware" in manifest
    assert f'version="{four}"' in manifest
    assert three in info


def test_pyinstaller_args_disable_upx_and_embed_windows_resources(tmp_path):
    script = _build_script()
    version_file = tmp_path / "version.txt"
    manifest_file = tmp_path / "MediaSlim.manifest"
    args = script.build_pyinstaller_args(
        ROOT, name="MediaSlim", console=False, onedir=False,
        dist_dir=tmp_path / "dist", build_dir=tmp_path / "build",
        version_file=version_file, manifest_file=manifest_file,
    )
    assert "--noupx" in args
    assert "--onefile" in args and "--windowed" in args
    assert args[args.index("--version-file") + 1] == str(version_file)
    assert args[args.index("--manifest") + 1] == str(manifest_file)
    assert args[-1] == str(ROOT / "launcher_gui.py")

    onedir = script.build_pyinstaller_args(
        ROOT, name="MediaSlim", console=True, onedir=True,
        dist_dir=tmp_path / "dist", build_dir=tmp_path / "build",
    )
    assert "--onedir" in onedir and "--console" in onedir
    assert "--version-file" not in onedir and "--manifest" not in onedir


def test_build_script_defaults_to_onedir_and_keeps_onefile_opt_in():
    script = _build_script()
    parser = script.build_parser()
    default = parser.parse_args([])
    assert default.onefile is False
    explicit = parser.parse_args(["--onefile"])
    assert explicit.onefile is True
    assert not (explicit.onefile and explicit.onedir)
    assert script.build_pyinstaller_args(
        ROOT, name="MediaSlim", console=False, onedir=not default.onefile,
        dist_dir=Path("dist"), build_dir=Path("build"),
    ).count("--onedir") == 1
