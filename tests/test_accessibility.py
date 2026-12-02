"""Regression checks for accessible names on icon-only GTK actions."""

import ast
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def test_icon_only_actions_expose_accessible_names() -> None:
    source = (ROOT / "app" / "mediagrab" / "main.py").read_text(encoding="utf-8")
    assert "widget.update_property([Gtk.AccessibleProperty.LABEL], [label])" in source
    assert 'set_accessible_label(self.progress, "Download progress")' in source
    assert 'set_accessible_label(self.search_entry, "Search downloads")' in source
    for widget in (
        "self.retry_button",
        "self.candidate_action_button",
        "self.dismiss_candidate_button",
        "self.pause_button",
        "self.cancel_button",
        "diagnostics_button",
        "destination_button",
        "add_button",
        "open_button",
    ):
        assert f"set_accessible_label({widget}," in source


def test_form_and_filter_controls_expose_accessible_names() -> None:
    source = (ROOT / "app" / "mediagrab" / "main.py").read_text(encoding="utf-8")
    for expression in (
        'set_accessible_label(search, "Search download history")',
        'set_accessible_label(status_filter, "Filter history by outcome")',
        'set_accessible_label(file_type_filter, "Filter history by file type")',
        'set_accessible_label(date_filter, "Filter history by date")',
        'set_accessible_label(size_filter, "Filter history by file size")',
        'set_accessible_label(domain_filter, "Filter history by source domain")',
        'set_accessible_label(level, "Logging verbosity")',
        'set_accessible_label(concurrency, "Maximum simultaneous downloads")',
        'set_accessible_label(entry, "Download URL")',
        'set_accessible_label(checksum_entry, "Optional checksum")',
        'set_accessible_label(dropdown, "Download quality")',
        'set_accessible_label(audio_dropdown, "Alternate audio track")',
        'set_accessible_label(subtitle_dropdown, "Subtitle track")',
    ):
        assert expression in source


def test_every_icon_only_button_has_an_explicit_accessible_name() -> None:
    source = (ROOT / "app" / "mediagrab" / "main.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    icon_buttons = set()
    labelled_buttons = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Call):
            if ast.unparse(node.value.func) == "Gtk.Button.new_from_icon_name":
                for target in node.targets:
                    if isinstance(target, (ast.Name, ast.Attribute)):
                        icon_buttons.add(ast.unparse(target))
        if isinstance(node, ast.Call) and ast.unparse(node.func) == "set_accessible_label" and node.args:
            labelled_buttons.add(ast.unparse(node.args[0]))
    assert icon_buttons
    assert icon_buttons <= labelled_buttons


def test_media_choices_dialog_uses_large_content_area() -> None:
    from pathlib import Path
    source = (Path(__file__).parents[1] / "app/mediagrab/main.py").read_text(encoding="utf-8")
    assert "height: int | None = None" in source
    assert "dialog.set_content_height(height)" in source
    assert "width=760" in source
    assert "height=620" in source
    assert "width=760, height=560" in source


def test_manifest_selection_preserves_download_title() -> None:
    from pathlib import Path
    source = (Path(__file__).parents[1] / "app/mediagrab/main.py").read_text(encoding="utf-8")
    assert "filename=filename or media_title_from_url(original_url)" in source
    assert "inspect_media_url(self.url, filename=self.filename)" in source


def test_queue_has_category_filter_bar() -> None:
    from pathlib import Path
    source = (Path(__file__).parents[1] / "app/mediagrab/main.py").read_text(encoding="utf-8")
    assert "self.category_buttons" in source
    assert 'active_category = "All"' in source
    assert "def _apply_category_filter" in source
    assert '"category": row.category' in source


def test_scheduling_ui_and_persistence_are_wired() -> None:
    from pathlib import Path
    source = (Path(__file__).parents[1] / "app/mediagrab/main.py").read_text(encoding="utf-8")
    assert 'title="Start at (YYYY-MM-DD HH:MM)"' in source
    assert "GLib.timeout_add_seconds(1, self._check_scheduled)" in source
    assert 'row.finish("Scheduled")' in source
    assert '"Scheduled"' in source


def test_connection_setting_is_wired() -> None:
    from pathlib import Path
    root = Path(__file__).parents[1]
    main = (root / "app/mediagrab/main.py").read_text(encoding="utf-8")
    factory = (root / "app/mediagrab/task_factory.py").read_text(encoding="utf-8")
    assert "Connections per download" in main
    assert "connections=_connections_per_download()" in main
    assert "connections=connections" in factory


def test_mirror_failover_is_wired() -> None:
    from pathlib import Path
    source = (Path(__file__).parents[1] / "app/mediagrab/main.py").read_text(encoding="utf-8")
    assert 'title="Mirror URLs (one per line)"' in source
    assert "def use_next_mirror" in source
    assert 'log_event(_LOG, "mirror_failover"' in source
    assert '**({"mirrors": row.mirrors}' in source


def test_speed_graph_and_detail_panel_are_wired() -> None:
    from pathlib import Path
    source = (Path(__file__).parents[1] / "app/mediagrab/main.py").read_text(encoding="utf-8")
    assert "self.speed_graph = Gtk.DrawingArea()" in source
    assert "def _draw_speed_graph" in source
    assert "def show_download_details" in source
    assert 'set_activatable(True)' in source
    assert 'set_accessible_label(self.speed_graph, "Download speed history")' in source


def test_speed_graph_uses_gtk4_draw_func() -> None:
    from pathlib import Path
    source = (Path(__file__).parents[1] / "app/mediagrab/main.py").read_text(encoding="utf-8")
    assert 'set_draw_func(self._draw_speed_graph)' in source
    assert 'from mediagrab.categories import CATEGORIES, categorize_url' in source


def test_queue_pages_visible_rows() -> None:
    from pathlib import Path
    source = (Path(__file__).parents[1] / "app/mediagrab/main.py").read_text(encoding="utf-8")
    assert "QUEUE_PAGE_SIZE = 100" in source
    assert "matching[:self.visible_limit]" in source
    assert "def _on_show_more" in source


def test_proxy_setting_is_wired() -> None:
    from pathlib import Path
    source = (Path(__file__).parents[1] / "app/mediagrab/main.py").read_text(encoding="utf-8")
    assert 'title="Proxy URL (no credentials)"' in source
    assert "proxy_url=_proxy_url()" in source


def test_custom_shortcuts_ui_is_wired() -> None:
    from pathlib import Path
    source = (Path(__file__).parents[1] / "app/mediagrab/main.py").read_text(encoding="utf-8")
    assert 'title="Keyboard shortcuts"' in source
    assert "set_accels_for_action(f\"app.{action}\"" in source
    assert '"key_bindings": {' in source


def test_per_download_destination_is_wired() -> None:
    from pathlib import Path
    source = (Path(__file__).parents[1] / "app/mediagrab/main.py").read_text(encoding="utf-8")
    assert 'title="Destination folder (optional)"' in source
    assert 'destination=destination_entry.get_text().strip() or None' in source
    assert '"destination": row.destination_override' in source
    assert 'row.destination_override or self.download_directory' in source


def test_media_metadata_is_shown_in_detail_dialog() -> None:
    from pathlib import Path
    source = (Path(__file__).parents[1] / "app/mediagrab/main.py").read_text(encoding="utf-8")
    assert "from mediagrab.metadata import extract_thumbnail, probe_media" in source
    assert "row.metadata = probe_media(target)" in source
    assert 'if key in row.metadata' in source


def test_audio_only_option_is_wired() -> None:
    from pathlib import Path
    root = Path(__file__).parents[1]
    main = (root / "app/mediagrab/main.py").read_text(encoding="utf-8")
    factory = (root / "app/mediagrab/task_factory.py").read_text(encoding="utf-8")
    assert 'title="Audio only (M4A)"' in main
    assert "audio_only=audio_only" in main
    assert "audio_only=audio_only" in factory


def test_queue_export_import_toggle_is_wired() -> None:
    from pathlib import Path
    source = (Path(__file__).parents[1] / "app/mediagrab/main.py").read_text(encoding="utf-8")
    assert 'title="Include unfinished downloads"' in source
    assert "include_queue=self.include_queue_row.get_active()" in source
    assert "restore_queue=self.include_queue_row.get_active()" in source


def test_history_export_toggle_is_wired() -> None:
    from pathlib import Path
    source = (Path(__file__).parents[1] / "app/mediagrab/main.py").read_text(encoding="utf-8")
    assert 'title="Include download history"' in source
    assert "include_history=self.include_history_row.get_active()" in source
    assert "restore_history=self.include_history_row.get_active()" in source


def test_progress_cli_action_is_wired() -> None:
    from pathlib import Path
    root = Path(__file__).parents[1]
    main = (root / "app/mediagrab/main.py").read_text(encoding="utf-8")
    host = (root / "app/mediagrab/native_host.py").read_text(encoding="utf-8")
    assert '"progress"' in main
    assert '"items"' in main
    assert '"--progress"' in host


def test_automatic_backup_setting_is_wired() -> None:
    from pathlib import Path
    source = (Path(__file__).parents[1] / "app/mediagrab/main.py").read_text(encoding="utf-8")
    assert 'title="Automatic local backups"' in source
    assert '"automatic_backups": self.auto_backup_row.get_active()' in source


def test_import_confirmation_is_wired() -> None:
    from pathlib import Path
    source = (Path(__file__).parents[1] / "app/mediagrab/main.py").read_text(encoding="utf-8")
    assert "def _confirm_settings_import" in source
    assert 'heading="Import settings?"' in source
    assert 'response != "import"' in source


def test_thumbnail_toggle_is_wired() -> None:
    from pathlib import Path
    source = (Path(__file__).parents[1] / "app/mediagrab/main.py").read_text(encoding="utf-8")
    assert 'title="Extract local thumbnails"' in source
    assert '"extract_thumbnails": self.thumbnail_row.get_active()' in source
    assert 'load_settings().get("extract_thumbnails", True)' in source


def test_batch_progress_ui_is_wired() -> None:
    from pathlib import Path
    root = Path(__file__).parents[1]
    main = (root / "app/mediagrab/main.py").read_text(encoding="utf-8")
    popup = (root / "browser-extension/chromium/popup.js").read_text(encoding="utf-8")
    assert "action == \"add-batch\"" in main
    assert "def _update_batch_label" in main
    assert "type: \"add-batch\"" in popup


def test_quick_actions_toolbar_is_wired() -> None:
    from pathlib import Path
    source = (Path(__file__).parents[1] / "app/mediagrab/main.py").read_text(encoding="utf-8")
    assert '"Pause all", lambda *_: self.pause_all_downloads()' in source
    assert '"Retry failed", lambda *_: self.retry_failed_downloads()' in source
    assert "def pause_all_downloads" in source
    assert "def retry_failed_downloads" in source
