"""Tests for the translator catalog generator."""
import importlib.util
from pathlib import Path

ROOT = Path(__file__).parents[1]
SPEC = importlib.util.spec_from_file_location(
    "extract_translations", ROOT / "scripts/extract_translations.py"
)


def test_collects_ui_strings() -> None:
    assert SPEC and SPEC.loader
    module = importlib.util.module_from_spec(SPEC)
    SPEC.loader.exec_module(module)
    messages = module.collect(
        'row = Adw.ActionRow(title="Download", subtitle="Queued")\n'
        'self.add_toast(Adw.Toast.new("Saved"))\n'
    )
    assert messages == {"Download", "Queued", "Saved"}


def test_committed_catalog_exists() -> None:
    pot = (ROOT / "po/mediagrab.pot").read_text(encoding="utf-8")
    assert 'msgid "Audio only (M4A)"' in pot
    assert (ROOT / "docs/translations.md").is_file()
