#!/usr/bin/env python3
"""Install the optional MediaGrab GNOME Quick Settings extension."""
from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path


def main() -> int:
    repo = Path(__file__).resolve().parents[1]
    source = repo / "gnome-extension" / "mediagrab@github.com"
    target = Path.home() / ".local/share/gnome-shell/extensions/mediagrab@github.com"
    if not (source / "metadata.json").is_file():
        print("GNOME extension sources are missing", file=sys.stderr)
        return 1
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        shutil.rmtree(target)
    shutil.copytree(source, target)
    print(f"Installed GNOME extension to {target}")
    if shutil.which("gnome-extensions"):
        result = subprocess.run(
            ["gnome-extensions", "enable", "mediagrab@github.com"], check=False
        )
        if result.returncode:
            print("Could not enable automatically; use GNOME Tweaks or gnome-extensions enable")
    print("Log out and back in (or restart GNOME Shell on X11) to load the extension.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
