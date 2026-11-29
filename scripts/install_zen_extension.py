#!/usr/bin/env python3
"""Register the Firefox extension permanently in a Zen Browser profile.

Zen is Firefox-based and already ships with ``xpinstall.signatures.required=false``
in its user.js, so an unpacked extension can be registered directly in the
profile's ``extensions.json``. The extension is loaded from the checkout, so
keep the repository in place and restart Zen after source changes.

Usage:
    python scripts/install_zen_extension.py
    python scripts/install_zen_extension.py --profile /path/to/profile
"""
from __future__ import annotations

import argparse
import json
import time
import uuid
from pathlib import Path

ID = "mediagrab@github.com"


def build_entry(source: Path, manifest: dict[str, object]) -> dict[str, object]:
    now = int(time.time() * 1000)
    gecko = manifest.get("browser_specific_settings", {}).get("gecko", {})
    return {
        "id": ID,
        "syncGUID": str(uuid.uuid4()),
        "version": manifest["version"],
        "type": "extension",
        "loader": None,
        "updateURL": None,
        "installOrigins": None,
        "manifestVersion": manifest.get("manifest_version", 2),
        "optionsURL": None,
        "optionsType": None,
        "optionsBrowserStyle": True,
        "aboutURL": None,
        "defaultLocale": {
            "name": manifest.get("name", "MediaGrab"),
            "description": manifest.get("description", ""),
            "creator": None,
            "developers": None,
            "translators": None,
            "contributors": None,
        },
        "visible": True,
        "active": True,
        "userDisabled": False,
        "appDisabled": False,
        "embedderDisabled": False,
        "installDate": now,
        "updateDate": now,
        "applyBackgroundUpdates": 0,
        "path": str(source),
        "skinnable": False,
        "sourceURI": None,
        "releaseNotesURI": None,
        "softDisabled": False,
        "foreignInstall": True,
        "strictCompatibility": True,
        "locales": [],
        "targetApplications": [{
            "id": "toolkit@mozilla.org",
            "minVersion": gecko.get("strict_min_version", "115.0"),
            "maxVersion": None,
        }],
        "targetPlatforms": [],
        "signedState": -1,
        "signedDate": None,
        "seen": True,
        "dependencies": [],
        "incognito": "spanning",
        "userPermissions": {
            "permissions": manifest.get("permissions", []),
            "origins": [],
            "data_collection": [],
        },
        "optionalPermissions": {
            "permissions": [],
            "origins": manifest.get("optional_permissions", []),
            "data_collection": [],
        },
        "requestedPermissions": {"permissions": [], "origins": [], "data_collection": []},
        "icons": {},
        "iconURL": None,
        "blocklistAttentionDismissed": False,
        "blocklistState": 0,
        "blocklistURL": None,
        "startupData": None,
        "hidden": False,
        "installTelemetryInfo": {"source": "file"},
        "recommendationState": None,
        "rootURI": source.as_uri() + "/" if not source.as_uri().endswith("/") else source.as_uri(),
        "location": "app-profile",
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", type=Path, help="Zen profile directory")
    parser.add_argument("--source", type=Path, help="Unpacked Firefox extension directory")
    args = parser.parse_args()
    repo = Path(__file__).resolve().parents[1]
    source = (args.source or repo / "browser-extension/firefox").expanduser().resolve()
    profile = (args.profile or Path.home() / ".zen/xm5pwzyv.test").expanduser().resolve()
    manifest = json.loads((source / "manifest.json").read_text(encoding="utf-8"))
    extensions_json = profile / "extensions.json"
    data = json.loads(extensions_json.read_text(encoding="utf-8"))
    data["addons"] = [addon for addon in data.get("addons", []) if addon.get("id") != ID]
    data["addons"].append(build_entry(source, manifest))
    extensions_json.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    print(f"Registered {ID} from {source} in {extensions_json}. Restart Zen to load it.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
