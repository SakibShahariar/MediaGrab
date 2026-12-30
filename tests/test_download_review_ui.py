"""Regression checks for the Add a download review UI."""
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def test_add_download_shows_editable_filename_and_destination_preview() -> None:
    source = (ROOT / "app/mediagrab/main.py").read_text(encoding="utf-8")
    assert 'filename_entry = Adw.EntryRow(title="Filename (optional)")' in source
    assert 'destination_preview = Gtk.Label()' in source
    assert 'Will be saved to\\n' in source
    assert 'filename_entry.connect("changed", update_destination_preview)' in source
    assert 'destination_entry.connect("changed", update_destination_preview)' in source
    assert 'filename=filename,' in source


def test_manifest_review_remains_an_explicit_stream_selection_flow() -> None:
    source = (ROOT / "app/mediagrab/main.py").read_text(encoding="utf-8")
    assert "Stream manifest detected" in source
    assert "self.inspect_media_url(" in source
    assert "self._show_manifest_choices" in source


def test_download_details_show_destination_and_size_context() -> None:
    source = (ROOT / "app/mediagrab/main.py").read_text(encoding="utf-8")
    assert '("Source host", source_host)' in source
    assert '("Size", format_size(row.expected_size) if row.expected_size is not None else "Unknown")' in source
    assert '("Destination", str(destination_path))' in source
    assert '("Output path", str(output_path))' in source


def test_direct_download_uses_a_separate_confirmation_step() -> None:
    source = (ROOT / "app/mediagrab/main.py").read_text(encoding="utf-8")
    assert "def _show_download_review(" in source
    assert '"Confirm download"' in source
    assert "path_preview.set_text(str(selected_folder / selected_name))" in source
    assert "path_preview.set_selectable(True)" in source
    assert '("File size", "Not checked yet · size is probed after queueing")' in source
    assert "return self.add_download_url(" in source
