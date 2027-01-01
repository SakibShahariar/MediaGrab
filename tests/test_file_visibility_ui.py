"""Desktop UI wiring tests for file visibility preferences."""

from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def test_desktop_settings_exposes_persistent_file_visibility_switches() -> None:
    source = (ROOT / "app" / "mediagrab" / "main.py").read_text(encoding="utf-8")
    assert 'title="File visibility"' in source
    assert 'Gtk.Button.new_from_icon_name("preferences-system-symbolic")' in source
    for key in ("documents", "png", "other_images", "archives", "fonts", "other"):
        assert f'("{key}",' in source
    assert '"hidden_file_types": [' in source
    assert "self.hidden_file_types = {" in source
    assert "is_hidden_download(row.filename, row.file_type, self.hidden_file_types, source_url=row.url)" in source
    assert "visible_rows = [" in source
    assert "self._refresh_sidebar_counts()" in source
    assert "Files hidden by settings" in source
    assert "This never deletes files or stops downloads." in source


def test_download_folder_changes_preserve_file_visibility_preferences() -> None:
    source = (ROOT / "app" / "mediagrab" / "main.py").read_text(encoding="utf-8")
    assert '"hidden_file_types": settings.get("hidden_file_types", ["documents", "png"])' in source
