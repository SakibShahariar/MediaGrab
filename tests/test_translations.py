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


def test_runtime_catalog_translates_ui_strings() -> None:
    from mediagrab.i18n import _, locale_directory, setup_translations

    assert (locale_directory() / "pseudo" / "LC_MESSAGES" / "mediagrab.mo").is_file()
    translation = setup_translations("pseudo")
    assert type(translation).__name__ == "GNUTranslations"
    assert _("Downloads") == "Ðöwnlöads"
    assert _("Add URL") == "Ådd ÜRĻ"
    setup_translations(None)
    assert _("Downloads") == "Downloads"


def test_main_window_uses_runtime_translations() -> None:
    source = (ROOT / "app" / "mediagrab" / "main.py").read_text(encoding="utf-8")
    assert "from mediagrab.i18n import _, setup_translations" in source
    assert "setup_translations()" in source
    assert 'header.set_title_widget(Adw.WindowTitle(title=_("Downloads"), subtitle=f"MediaGrab v{__version__}"))' in source
    assert 'sidebar_page = Adw.NavigationPage(title="MediaGrab")' in source
    assert 'subtitle=_("Downloads")' not in source
    assert 'Gtk.Button(label=_("Add URL"))' in source
