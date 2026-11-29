"""Tests for the permanent Zen Browser extension registration helper."""
import importlib.util
import json
from pathlib import Path

ROOT = Path(__file__).parents[1]
SPEC = importlib.util.spec_from_file_location(
    "install_zen_extension", ROOT / "scripts/install_zen_extension.py"
)


def _module():
    assert SPEC and SPEC.loader
    module = importlib.util.module_from_spec(SPEC)
    SPEC.loader.exec_module(module)
    return module


def test_script_registers_extension_in_profile(tmp_path: Path, monkeypatch) -> None:
    module = _module()
    profile = tmp_path / "profile"
    profile.mkdir()
    (profile / "extensions.json").write_text('{"addons": []}')
    monkeypatch.setattr(
        "sys.argv",
        ["install_zen_extension.py", "--profile", str(profile)],
    )
    assert module.main() == 0
    addons = json.loads((profile / "extensions.json").read_text())["addons"]
    assert len(addons) == 1
    entry = addons[0]
    assert entry["id"] == "mediagrab@github.com"
    assert entry["active"] is True
    assert entry["location"] == "app-profile"
    assert entry["signedState"] == -1
    assert str(ROOT / "browser-extension/firefox") == entry["path"]
