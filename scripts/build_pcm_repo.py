"""Build KiCad 9/10 Plugin & Content Manager (PCM) repository artifacts.

Generates:
  - `dist/<plugin>-<version>.zip`  (self-contained PCM plugin archives with bundled `_bundle/tools/`)
  - `resources.zip`                (`<identifier>/icon.png` icons for PCM catalog display)
  - `packages.json`                (PCM v1 PackageArray with exact download_url, sha256, sizes)
  - `repository.json`              (PCM v1 Repository entry point for KiCad PCM -> Manage Repositories)

Supports both public hosting URLs (default: GitHub raw URL on `main`) and local `file:///`
feeds (`--local-dir local-pcm`) for instant offline testing in KiCad PCM.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import time
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
PLUGINS_DIR = REPO_ROOT / "plugins"
TOOLS_DIR = REPO_ROOT / "tools"
DEFAULT_BASE_URL = "https://raw.githubusercontent.com/driftupb/kicad-drift-utility/main"
MAINTAINER_NAME = "Alex-C-EE (driftupb)"
MAINTAINER_WEB = "https://github.com/driftupb/kicad-drift-utility"

PLUGIN_ORDER = [
    "fab_layout_assistant",
    "schematic_ee_inspector",
    "library_3d_hygiene",
    "stm32cubemx_bridge",
]

KICAD_SCHEMA_DIRS = [
    Path(r"C:\Program Files\KiCad\10.0\share\kicad\schemas"),
    Path(r"C:\Program Files\KiCad\9.0\share\kicad\schemas"),
    Path("/usr/share/kicad/schemas"),
]

# Deterministic timestamp for reproducible ZIP SHA-256 hashes
_ZIP_DT = (2026, 1, 1, 0, 0, 0)


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path: Path) -> str:
    return _sha256_bytes(path.read_bytes())


def _write_zip_entry(zf: zipfile.ZipFile, src: Path, arcname: str) -> int:
    data = src.read_bytes()
    zi = zipfile.ZipInfo(filename=arcname, date_time=_ZIP_DT)
    zi.compress_type = zipfile.ZIP_DEFLATED
    zi.external_attr = 0o644 << 16
    zf.writestr(zi, data)
    return len(data)


def find_kicad_schema(filename: str) -> Path | None:
    for d in KICAD_SCHEMA_DIRS:
        p = d / filename
        if p.is_file():
            return p
    return None


def validate_json_against_schema(instance: dict[str, Any], schema_file: str, def_name: str | None = None) -> list[str]:
    schema_path = find_kicad_schema(schema_file)
    if schema_path is None:
        return []
    try:
        import jsonschema
    except ImportError:
        return []
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    if def_name:
        schema = dict(schema)
        schema["$ref"] = f"#/definitions/{def_name}"
    try:
        jsonschema.validate(instance=instance, schema=schema)
    except jsonschema.ValidationError as exc:
        return [f"{schema_file} ({def_name or 'root'}): {exc.message}"]
    return []


def build_plugin_zip(plugin_name: str, dist_dir: Path) -> dict[str, Any]:
    """Build a standalone PCM ZIP archive for `plugin_name` with bundled `plugins/_bundle/tools/`."""
    pdir = PLUGINS_DIR / plugin_name
    meta_path = pdir / "metadata.json"
    pjson_path = pdir / "plugins" / "plugin.json"

    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    pjson = json.loads(pjson_path.read_text(encoding="utf-8"))

    errs = validate_json_against_schema(meta, "pcm.v1.schema.json", "Package")
    errs += validate_json_against_schema(pjson, "api.v1.schema.json", "Plugin")
    if meta.get("identifier") != pjson.get("identifier"):
        errs.append(f"Identifier mismatch: {meta.get('identifier')} != {pjson.get('identifier')}")
    if errs:
        raise ValueError(f"Plugin '{plugin_name}' manifest validation failed: {errs}")

    ver = meta["versions"][0]["version"]
    slug = plugin_name.replace("_", "-")
    zip_name = f"{slug}-{ver}.zip"
    dist_dir.mkdir(parents=True, exist_ok=True)
    zip_path = dist_dir / zip_name

    install_size = 0
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        # 1. Plugin own files (`metadata.json`, `resources/icon.png`, `plugins/*`)
        for f in sorted(pdir.rglob("*")):
            if not f.is_file() or "__pycache__" in f.parts or f.suffix == ".pyc":
                continue
            arc = f.relative_to(pdir).as_posix()
            install_size += _write_zip_entry(zf, f, arc)

        # 2. Bundled self-contained runtime under `plugins/_bundle/tools/...`
        for f in sorted(TOOLS_DIR.rglob("*")):
            if not f.is_file() or "__pycache__" in f.parts or f.suffix == ".pyc":
                continue
            rel = f.relative_to(REPO_ROOT).as_posix()
            arc = f"plugins/_bundle/{rel}"
            install_size += _write_zip_entry(zf, f, arc)

    zip_bytes = zip_path.read_bytes()
    return {
        "plugin": plugin_name,
        "zip_name": zip_name,
        "zip_path": zip_path,
        "meta": meta,
        "download_size": len(zip_bytes),
        "install_size": install_size,
        "download_sha256": _sha256_bytes(zip_bytes),
    }


def build_resources_zip(built_plugins: list[dict[str, Any]], out_zip: Path) -> Path:
    """Create PCM `resources.zip` containing `<identifier>/icon.png` for every plugin."""
    out_zip.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for bp in built_plugins:
            ident = bp["meta"]["identifier"]
            icon = PLUGINS_DIR / bp["plugin"] / "resources" / "icon.png"
            if icon.is_file():
                _write_zip_entry(zf, icon, f"{ident}/icon.png")
    return out_zip


def write_pcm_feed(
    built_plugins: list[dict[str, Any]],
    out_dir: Path,
    *,
    base_url: str,
    dist_url_prefix: str,
) -> dict[str, Any]:
    """Write `resources.zip`, `packages.json`, and `repository.json` to `out_dir` and validate all schemas."""
    out_dir.mkdir(parents=True, exist_ok=True)
    now_ts = int(time.time())
    now_utc = datetime.fromtimestamp(now_ts, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S")

    res_zip = build_resources_zip(built_plugins, out_dir / "resources.zip")

    packages_list: list[dict[str, Any]] = []
    for bp in built_plugins:
        pkg = json.loads(json.dumps(bp["meta"]))
        pkg.pop("$schema", None)
        v0 = pkg["versions"][0]
        v0["download_url"] = f"{dist_url_prefix.rstrip('/')}/{bp['zip_name']}"
        v0["download_sha256"] = bp["download_sha256"]
        v0["download_size"] = bp["download_size"]
        v0["install_size"] = bp["install_size"]
        packages_list.append(pkg)

    packages_doc: dict[str, Any] = {"packages": packages_list}
    pkg_errs = validate_json_against_schema(packages_doc, "pcm.v1.schema.json", "PackageArray")
    if pkg_errs:
        raise ValueError(f"packages.json failed schema validation: {pkg_errs}")

    packages_path = out_dir / "packages.json"
    packages_path.write_text(json.dumps(packages_doc, indent=2) + "\n", encoding="utf-8", newline="\n")

    repo_doc: dict[str, Any] = {
        "$schema": "https://go.kicad.org/pcm/schemas/v1",
        "name": "KiCad Drift Utility Plugins",
        "maintainer": {
            "name": MAINTAINER_NAME,
            "contact": {"web": MAINTAINER_WEB},
        },
        "packages": {
            "url": f"{base_url.rstrip('/')}/packages.json",
            "sha256": _sha256_file(packages_path),
            "update_timestamp": now_ts,
            "update_time_utc": now_utc,
        },
        "resources": {
            "url": f"{base_url.rstrip('/')}/resources.zip",
            "sha256": _sha256_file(res_zip),
            "update_timestamp": now_ts,
            "update_time_utc": now_utc,
        },
    }
    repo_errs = validate_json_against_schema(repo_doc, "pcm.v1.schema.json", "Repository")
    if repo_errs:
        raise ValueError(f"repository.json failed schema validation: {repo_errs}")

    repo_path = out_dir / "repository.json"
    repo_path.write_text(json.dumps(repo_doc, indent=2) + "\n", encoding="utf-8", newline="\n")

    return {
        "repository_json": str(repo_path),
        "packages_json": str(packages_path),
        "resources_zip": str(res_zip),
        "plugin_count": len(packages_list),
    }


def _path_to_file_url(path: Path) -> str:
    p = path.resolve().as_posix()
    if not p.startswith("/"):
        return f"file:///{p}"
    return f"file://{p}"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build KiCad PCM repository archives & manifests")
    parser.add_argument("--base-url", default=DEFAULT_BASE_URL, help="Public base URL serving repository.json")
    parser.add_argument("--dist-url", default="", help="Optional separate base URL for dist/*.zip (defaults to <base-url>/dist)")
    parser.add_argument("--local-dir", default="local-pcm", help="Also write a file:/// PCM feed here for offline testing (empty to skip)")
    args = parser.parse_args(argv)

    dist_dir = REPO_ROOT / "dist"
    built = [build_plugin_zip(name, dist_dir) for name in PLUGIN_ORDER]

    dist_url = args.dist_url or f"{args.base_url.rstrip('/')}/dist"
    pub = write_pcm_feed(built, REPO_ROOT, base_url=args.base_url, dist_url_prefix=dist_url)
    print(f"Built {pub['plugin_count']} PCM plugins -> {pub['repository_json']}")
    for bp in built:
        print(f"  - {bp['zip_name']} ({bp['download_size'] // 1024} KB, sha256={bp['download_sha256'][:12]}...)")

    if args.local_dir:
        local_out = (REPO_ROOT / args.local_dir).resolve()
        loc = write_pcm_feed(
            built,
            local_out,
            base_url=_path_to_file_url(local_out),
            dist_url_prefix=_path_to_file_url(dist_dir),
        )
        print(f"Local offline PCM feed -> {_path_to_file_url(Path(loc['repository_json']))}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
