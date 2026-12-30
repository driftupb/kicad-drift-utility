"""Standalone IPC Action Entrypoint for Plugin 1 — Drift Fab & Layout Assistant."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path


def _bootstrap_paths() -> None:
    here = Path(__file__).resolve().parent
    # 1. Bundled PCM payload (`_bundle/tools/...`) when installed via KiCad PCM
    bundle = here / "_bundle"
    if bundle.is_dir() and str(bundle) not in sys.path:
        sys.path.insert(0, str(bundle))
    # 2. Local plugin dir so `import frame` always works inside PCM install dir
    if str(here) not in sys.path:
        sys.path.insert(0, str(here))
    # 3. Development repo fallback when running directly from source checkout
    for p in here.parents:
        if (p / "tools" / "kicad_toolkit_core").is_dir():
            if str(p) not in sys.path:
                sys.path.insert(0, str(p))
            break


def main(argv: list[str] | None = None) -> int:
    _bootstrap_paths()
    parser = argparse.ArgumentParser(description="Drift Fab & Layout Assistant (KiCad 9/10 IPC Plugin)")
    parser.add_argument("--pcb", default="", help="Path to .kicad_pcb file")
    args = parser.parse_args(argv)

    import wx
    from frame import FabLayoutAssistantFrame

    app = wx.App(False)
    frame = FabLayoutAssistantFrame(None, pcb_path=args.pcb or None)
    frame.Show()
    app.MainLoop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
