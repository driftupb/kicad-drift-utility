"""Verify PCM repository feeds, official KiCad schemas, SHA-256 hashes, and isolated ZIP installs."""

from __future__ import annotations

import hashlib
import json
import subprocess
import zipfile
from pathlib import Path

import pytest

from scripts.build_pcm_repo import (
    PLUGIN_ORDER,
    REPO_ROOT,
    validate_json_against_schema,
)
from tools.kicad_common.kicad_env import find_kicad_python


def _sha256(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def test_public_and_local_pcm_feeds_match_official_kicad_schemas() -> None:
    repo_json = REPO_ROOT / "repository.json"
    pkg_json = REPO_ROOT / "packages.json"
    res_zip = REPO_ROOT / "resources.zip"
    assert repo_json.is_file() and pkg_json.is_file() and res_zip.is_file()

    repo_doc = json.loads(repo_json.read_text(encoding="utf-8"))
    pkg_doc = json.loads(pkg_json.read_text(encoding="utf-8"))

    assert validate_json_against_schema(repo_doc, "pcm.v1.schema.json", "Repository") == []
    assert validate_json_against_schema(pkg_doc, "pcm.v1.schema.json", "PackageArray") == []

    # Verify cryptographic hashes in repository.json match files on disk
    assert repo_doc["packages"]["sha256"] == _sha256(pkg_json)
    assert repo_doc["resources"]["sha256"] == _sha256(res_zip)

    # Verify all 4 packages in packages.json match dist/*.zip hashes & sizes
    pkgs = pkg_doc["packages"]
    assert len(pkgs) == 4
    with zipfile.ZipFile(res_zip, "r") as rzf:
        res_names = set(rzf.namelist())

    for pkg in pkgs:
        assert validate_json_against_schema(pkg, "pcm.v1.schema.json", "Package") == []
        ident = pkg["identifier"]
        assert f"{ident}/icon.png" in res_names
        v0 = pkg["versions"][0]
        assert v0["runtime"] == "ipc"
        zip_name = v0["download_url"].rsplit("/", 1)[-1]
        zpath = REPO_ROOT / "dist" / zip_name
        assert zpath.is_file()
        assert v0["download_sha256"] == _sha256(zpath)
        assert v0["download_size"] == zpath.stat().st_size

    # Also verify local-pcm offline feed if generated
    local_repo = REPO_ROOT / "local-pcm" / "repository.json"
    if local_repo.is_file():
        ldoc = json.loads(local_repo.read_text(encoding="utf-8"))
        assert validate_json_against_schema(ldoc, "pcm.v1.schema.json", "Repository") == []
        assert ldoc["packages"]["url"].startswith("file:///")


def test_every_pcm_zip_boots_completely_isolated_in_kicad_wxpython(tmp_path: Path) -> None:
    """Extract each PCM ZIP to an isolated temp dir (zero repo paths on sys.path) and verify bootstrap (+ wx.Frame when wx is present)."""
    import sys

    kicad_py = find_kicad_python() or sys.executable
    has_wx = (
        subprocess.run(
            [kicad_py, "-c", "import wx"],
            capture_output=True,
            timeout=10,
            check=False,
        ).returncode
        == 0
    )

    frame_class_by_plugin = {
        "fab_layout_assistant": "FabLayoutAssistantFrame",
        "schematic_ee_inspector": "SchematicEEInspectorFrame",
        "library_3d_hygiene": "Library3DHygieneFrame",
        "stm32cubemx_bridge": "Stm32CubeMxBridgeFrame",
    }

    pkg_doc = json.loads((REPO_ROOT / "packages.json").read_text(encoding="utf-8"))
    ver_by_slug = {
        pkg["versions"][0]["download_url"].rsplit("/", 1)[-1].rsplit("-", 1)[0]: pkg["versions"][0]["version"]
        for pkg in pkg_doc["packages"]
    }

    for pname in PLUGIN_ORDER:
        slug = pname.replace("_", "-")
        ver = ver_by_slug[slug]
        zpath = REPO_ROOT / "dist" / f"{slug}-{ver}.zip"
        assert zpath.is_file()

        install_dir = tmp_path / f"pcm_install_{pname}"
        with zipfile.ZipFile(zpath, "r") as zf:
            zf.extractall(install_dir)

        entry = install_dir / "plugins" / "ipc_entry.py"
        pjson = json.loads((install_dir / "plugins" / "plugin.json").read_text(encoding="utf-8"))
        assert validate_json_against_schema(pjson, "api.v1.schema.json", "Plugin") == []
        assert entry.is_file()

        cls_name = frame_class_by_plugin[pname]
        wx_block = (
            f"import wx\n"
            f"from frame import {cls_name}\n"
            f"app = wx.App(False)\n"
            f"f = {cls_name}(None)\n"
            f"f.Layout()\n"
            f"f.Destroy()\n"
            if has_wx
            else "import tools.kicad_toolkit_core.pcb_ipc, tools.kicad_toolkit_core.via_stitch\n"
        )
        # Strip workspace paths to prove 100% standalone PCM installation
        probe = f"""
import importlib.util, sys
sys.path = [p for p in sys.path if "kicad-drift-utility" not in p and "DrifTicks" not in p]
spec = importlib.util.spec_from_file_location("ipc_entry", r"{entry}")
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
mod._bootstrap_paths()
{wx_block}
print("ISOLATED_OK:{pname}")
"""
        proc = subprocess.run(
            [kicad_py, "-c", probe],
            cwd=str(install_dir),
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        assert proc.returncode == 0, f"Isolated PCM boot failed for {pname}:\n{proc.stderr}\n{proc.stdout}"
        assert f"ISOLATED_OK:{pname}" in proc.stdout
