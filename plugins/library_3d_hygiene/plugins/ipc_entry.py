"""Standalone IPC Action Entrypoint for Plugin 3 — Drift Library & 3D Hygiene."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path


def _bootstrap_paths() -> None:
    here = Path(__file__).resolve().parent
    bundle = here / "_bundle"
    if bundle.is_dir() and str(bundle) not in sys.path:
        sys.path.insert(0, str(bundle))
    if str(here) not in sys.path:
        sys.path.insert(0, str(here))
    for p in here.parents:
        if (p / "tools" / "kicad_toolkit_core").is_dir():
            if str(p) not in sys.path:
                sys.path.insert(0, str(p))
            break


def main(argv: list[str] | None = None) -> int:
    _bootstrap_paths()
    parser = argparse.ArgumentParser(description="Drift Library & 3D Hygiene (KiCad 9/10 Plugin)")
    parser.add_argument("--project-dir", default="", help="Project or library root directory")
    args = parser.parse_args(argv)

    import wx
    from frame import Library3DHygieneFrame

    app = wx.App(False)
    frame = Library3DHygieneFrame(None, project_dir=args.project_dir or None)
    frame.Show()
    app.MainLoop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
