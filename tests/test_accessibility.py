"""Regression checks for accessible names on icon-only GTK actions."""

import ast
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def test_subtitle_only_manifests_do_not_offer_video_containers() -> None:
    source = (ROOT / "app" / "mediagrab" / "main.py").read_text(encoding="utf-8")
    block = source[source.index("    def _show_manifest_choices("):source.index("    def _variant_label(")]
    # Streams become selectable rows; MP4 is only used for real video.
    assert 'output_format="m4a" if audio_only else "mp4"' in block
    assert "result.has_audio_stream" in block
    assert "audio_only=audio_only" in block
    assert 'output_format="vtt"' in block
    assert 'audio_only=True' in block
    assert 'variant.url, label=label, output_format="mp4",' in block


def test_main_search_is_compact_and_keyboard_accessible() -> None:
    source = (ROOT / "app" / "mediagrab" / "main.py").read_text(encoding="utf-8")
    assert 'self.search_button.set_icon_name("system-search-symbolic")' in source
    assert "self.search_button.set_popover(self.search_popover)" in source
    assert "self.search_popover.set_child(self.search_entry)" in source
    assert "def _focus_search(self)" in source
    assert "self.search_popover.popup()" in source
    assert "self._focus_search()" in source
    assert "self.search_entry.set_width_chars(22)" not in source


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
        "self.more_button",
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
        'set_accessible_label(self.search_entry, "Search downloads")',
        'set_accessible_label(add_button, "Add a download URL")',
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
    assert "width=760, height=600" in source


def test_manifest_selection_preserves_download_title() -> None:
    from pathlib import Path
    source = (Path(__file__).parents[1] / "app/mediagrab/main.py").read_text(encoding="utf-8")
    assert 'base_name = Path(filename or media_title_from_url(original_url)).stem or "media"' in source
    assert 'filename=f"{base_name} - {label}"' in source
    # Detected streams download directly instead of being re-inspected.
    assert "def _on_candidate_action" in source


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
    assert 'title="Start at · YYYY-MM-DD HH:MM"' in source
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
    assert 'label="Mirror URLs · optional, one HTTP(S) URL per line"' in source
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


def test_speed_graph_uses_theme_colors() -> None:
    from pathlib import Path
    source = (Path(__file__).parents[1] / "app/mediagrab/main.py").read_text(encoding="utf-8")
    graph = source.split("def _draw_speed_graph", 1)[1].split("def show_download_details", 1)[0]
    assert "get_style_context()" in graph
    assert 'lookup_color("accent_color")' in graph
    assert "set_source_rgb(" not in graph
    assert "set_source_rgba(" in graph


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
    assert 'title="Save to folder"' in source
    assert 'destination = destination_entry.get_text().strip() or None if destination_entry else None' in source
    assert 'destination=destination' in source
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
    assert 'label=f"Audio - {language}", output_format="m4a"' in main
    assert "audio_only=True" in main
    assert "audio_only=audio_only" in main
    assert "audio_only: bool = False" in factory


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
    # The extension no longer offers a bulk-send control; batches remain
    # available to the desktop through the CLI and native host.
    assert "add-batch" not in popup


def test_quick_actions_toolbar_is_wired() -> None:
    from pathlib import Path
    source = (Path(__file__).parents[1] / "app/mediagrab/main.py").read_text(encoding="utf-8")
    assert '"Pause all", lambda *_: self.pause_all_downloads()' in source
    assert '"Retry failed", lambda *_: self.retry_failed_downloads()' in source
    assert "def pause_all_downloads" in source
    assert "def retry_failed_downloads" in source


def test_failed_download_details_expose_and_clear_error_reason() -> None:
    source = (Path(__file__).parents[1] / "app/mediagrab/main.py").read_text(encoding="utf-8")
    assert "self.error_detail: str | None = None" in source
    assert 'self.error_detail = message if state == "Failed" and message else None' in source
    assert 'fields.append(("Failure reason", row.error_detail))' in source
    assert "self.error_detail = None" in source


def test_add_download_keeps_optional_fields_collapsed_by_default() -> None:
    source = (Path(__file__).parents[1] / "app/mediagrab/main.py").read_text(encoding="utf-8")
    assert 'advanced = Adw.ExpanderRow(' in source
    assert 'title="Advanced options"' in source
    for field in (
        "advanced.add_row(checksum_entry)",
        "advanced.add_row(schedule_entry)",
        "advanced.add_row(self.schedule_repeat_row)",
        "advanced.add_row(mirror_box)",
        "advanced.add_row(destination_entry)",
        "advanced.add_row(speed_limit_entry)",
    ):
        assert field in source


def test_mirror_failover_requires_a_source_failure() -> None:
    source = (Path(__file__).parents[1] / "app/mediagrab/main.py").read_text(encoding="utf-8")
    assert "bool(progress.get(\"source_failure\"))" in source
    assert 'state == "Failed" and source_failure' in source
    assert "not row.remove_after_cancel and row.has_mirror()" in source


def test_queue_adapts_before_the_window_becomes_too_narrow() -> None:
    source = (Path(__file__).parents[1] / "app/mediagrab/main.py").read_text(encoding="utf-8")
    assert "self.set_size_request(560, 480)" in source
    assert 'Adw.BreakpointCondition.parse("max-width: 760px")' in source
    assert "def set_narrow_layout(self, narrow: bool)" in source
    assert "self.type_chip.set_visible(not narrow and not self.is_stream_task)" in source
    assert "self.progress.set_size_request(72 if narrow else 144, -1)" in source
    assert source.index("self.speed_graph.set_draw_func") < source.index(
        'split.connect("notify::collapsed", self._on_split_collapsed)'
    )
    assert "dialog.set_content_width(" in source
    assert "min(width, max(280, available_width - 32))" in source
    assert "min(760, max(320, available_width - 32))" in source
    assert "min(660, max(320, available_width - 32))" in source


def test_main_window_uses_library_sidebar() -> None:
    source = (Path(__file__).parents[1] / "app/mediagrab/main.py").read_text(encoding="utf-8")
    assert "Adw.OverlaySplitView()" in source
    assert "def _build_sidebar" in source
    for label in (
        '_("All downloads"), "folder-download-symbolic"',
        '_("Downloading"), "view-list-symbolic"',
        '_("Completed"), "object-select-symbolic"',
        '_("Failed"), "dialog-error-symbolic"',
    ):
        assert label in source
    assert "self.active_status" in source
    assert "def _on_status_toggled" in source


def test_main_actions_are_not_duplicated() -> None:
    source = (Path(__file__).parents[1] / "app/mediagrab/main.py").read_text(encoding="utf-8")
    # History and Settings live in the sidebar; the header keeps one primary Add.
    assert 'header.pack_start(history_button)' not in source
    assert '("History", self._on_history_clicked)' not in source
    assert '("Settings", self._on_diagnostics_clicked)' not in source
    assert '("Add", self._on_add_clicked)' not in source
    assert "self.destination_label" not in source


def test_empty_state_has_primary_call_to_action() -> None:
    source = (Path(__file__).parents[1] / "app/mediagrab/main.py").read_text(encoding="utf-8")
    assert 'add_button.add_css_class("suggested-action")' in source
    assert "show_all_button.connect(\"clicked\", self._on_show_all_clicked)" in source
    assert "def _update_empty_state" in source
    assert "No matching downloads" in source


def test_queue_actions_are_contextual() -> None:
    source = (Path(__file__).parents[1] / "app/mediagrab/main.py").read_text(encoding="utf-8")
    assert "def _refresh_queue_controls" in source
    assert 'self._queue_action_buttons["Pause all"].set_sensitive(pausable_active)' in source
    assert 'isinstance(row.task, DownloadTask)' in source
    assert 'FFmpeg stream downloads cannot be paused.' in source
    assert 'self._queue_action_buttons["Resume all"].set_sensitive(paused)' in source
    assert 'self._queue_action_buttons["Retry failed"].set_sensitive(failed)' in source
    assert "self._queue_toolbar.set_visible(count > 0)" in source


def test_add_download_url_accepts_recurring_schedule() -> None:
    source = (Path(__file__).parents[1] / "app/mediagrab/main.py").read_text(encoding="utf-8")
    assert "repeat: str | None = None," in source
    assert "self._next_repeat = repeat" in source


def test_queue_new_download_does_not_pass_audio_only_to_row() -> None:
    source = (Path(__file__).parents[1] / "app/mediagrab/main.py").read_text(encoding="utf-8")
    block = source[source.index("    def _queue_new_download("):]
    block = block[:block.index("    def _enqueue_download(")]
    assert "audio_only=audio_only," not in block
    restore = source[source.index("    def _restore_queue("):]
    restore = restore[:restore.index("    def _update_count(")]
    assert "audio_only=entry.get" not in restore.split("row = DownloadRow(")[1]


def test_duplicate_dialog_accepts_audio_only() -> None:
    source = (Path(__file__).parents[1] / "app/mediagrab/main.py").read_text(encoding="utf-8")
    block = source[source.index("    def _show_completed_duplicate_dialog("):]
    block = block[:block.index("    def _present_form_dialog(")] if "    def _present_form_dialog(" in block else block[:2000]
    assert "audio_only: bool = False," in block


def test_routing_rules_ui_is_wired() -> None:
    source = (Path(__file__).parents[1] / "app/mediagrab/main.py").read_text(encoding="utf-8")
    assert "page.add(rules_group)" in source
    for expression in (
        'title="Filename pattern"',
        'title="Destination folder (absolute)"',
        'Adw.SwitchRow(title="Enabled")',
        '"go-up-symbolic", "Move rule up"',
        '"go-down-symbolic", "Move rule down"',
        '"user-trash-symbolic", "Delete rule"',
        'label="Add rule"',
        '"routing_rules": load_settings().get("routing_rules", []),',
    ):
        assert expression in source


def test_network_aware_scheduling_is_wired() -> None:
    source = (Path(__file__).parents[1] / "app/mediagrab/main.py").read_text(encoding="utf-8")
    for expression in (
        'title="Network-aware downloads"',
        '"network_aware": network_aware_row.get_active(),',
        'self._network_monitor = Gio.NetworkMonitor.get_default()',
        '"network-changed", self._on_network_changed',
        "def _on_network_changed",
        "def _network_is_usable",
        "Waiting for a network connection",
    ):
        assert expression in source


def test_link_drop_and_clipboard_paste_are_wired() -> None:
    source = (Path(__file__).parents[1] / "app/mediagrab/main.py").read_text(encoding="utf-8")
    shortcuts = (Path(__file__).parents[1] / "app/mediagrab/shortcuts.py").read_text(encoding="utf-8")
    assert "Gtk.DropTarget.new(GObject.TYPE_STRING, Gdk.DragAction.COPY)" in source
    assert "def _on_link_dropped" in source
    assert "def _add_from_clipboard" in source
    assert 'elif action_name == "add-from-clipboard"' in source
    assert '("Add from clipboard", "add-from-clipboard")' in shortcuts


def test_details_dialog_shows_segment_snapshot_only_when_available() -> None:
    source = (Path(__file__).parents[1] / "app/mediagrab/main.py").read_text(encoding="utf-8")
    downloader = (Path(__file__).parents[1] / "app/mediagrab/downloader.py").read_text(encoding="utf-8")
    details = source.split("    def show_download_details(", 1)[1].split("    def _on_history_clicked(", 1)[0]
    for expression in (
        'title="Segments (snapshot)"',
        'title="Configured connections"',
        'title=f"Segment {index + 1}"',
        "Gtk.ProgressBar()",
        'set_accessible_label(bar, f"Segment {index + 1} progress")',
        'f"{partial_path.name}.segments.json"',
        "isinstance(row.task, DownloadTask)",
        "if segments and isinstance(partial_path, Path):",
        "content.append(connections_group)",
    ):
        assert expression in details
    assert "Live connection/segment map" not in details
    assert "self.partial_path = partial" in downloader


def test_appearance_controls_are_wired() -> None:
    source = (Path(__file__).parents[1] / "app/mediagrab/main.py").read_text(encoding="utf-8")
    for expression in (
        "_APPEARANCE_CSS",
        "def _apply_appearance",
        'title="Accent"',
        'title="Row density"',
        'title="Reduced motion"',
        '"accent": ACCENTS[accent_row.get_selected()]',
        '"density": DENSITIES[density_row.get_selected()]',
        '"reduced_motion": reduced_motion_row.get_active()',
        "window.mg-compact row",
        "window.mg-reduced-motion * { transition: 0s; }",
    ):
        assert expression in source


def test_mini_window_and_clipboard_monitor_are_wired() -> None:
    source = (Path(__file__).parents[1] / "app/mediagrab/main.py").read_text(encoding="utf-8")
    shortcuts = (Path(__file__).parents[1] / "app/mediagrab/shortcuts.py").read_text(encoding="utf-8")
    for expression in (
        "def _apply_window_mode",
        "def _toggle_mini_window",
        "def _check_clipboard_link",
        'title="Mini window"',
        'title="Monitor clipboard for links"',
        'toast.set_button_label("Download")',
        'elif action_name == "toggle-mini-window"',
    ):
        assert expression in source
    assert '("Toggle mini window", "toggle-mini-window")' in shortcuts


def test_per_download_speed_limit_is_wired() -> None:
    source = (Path(__file__).parents[1] / "app/mediagrab/main.py").read_text(encoding="utf-8")
    for expression in (
        "def _effective_rate_limit",
        'title="Speed limit (KB/s, 0 = default)"',
        "max_bytes_per_second=_effective_rate_limit(speed_limit_kbps)",
        "max_bytes_per_second=_effective_rate_limit(row.speed_limit_kbps)",
        '"speed_limit_kbps": row.speed_limit_kbps',
        '("Speed limit", f"{row.speed_limit_kbps} KB/s")',
    ):
        assert expression in source



def test_each_queue_item_can_be_removed_without_deleting_its_file() -> None:
    source = (Path(__file__).parents[1] / "app/mediagrab/main.py").read_text(encoding="utf-8")
    row_block = source[source.index("class DownloadRow("):source.index("class MediaGrabWindow(")]
    remove_block = source[source.index("    def remove_download("):source.index("    def _on_clear_completed(")]
    cleanup_block = source[source.index("    def _remove_queue_row("):source.index("    def _on_clear_completed(")]
    finish_block = source[source.index("    def _download_finished("):source.index("class MediaGrabApplication(")]
    assert 'self.remove_button = Gtk.Button.new_from_icon_name("user-trash-symbolic")' in row_block
    assert 'self.remove_button.connect("clicked", self._on_remove)' in row_block
    assert "def _on_remove" in row_block
    assert "self.cancel_download(row)" in remove_block
    assert "row.remove_after_cancel = True" in remove_block
    assert "self._rows.remove(row)" in cleanup_block
    assert "self.list_box.remove(row)" in cleanup_block
    assert ".unlink(" not in cleanup_block
    assert "if row.remove_after_cancel:" in finish_block
    assert "not row.remove_after_cancel and row.has_mirror()" in finish_block or "not row.remove_after_cancel" in finish_block


def test_add_url_form_keeps_invalid_input_open_and_has_usable_fields() -> None:
    source = (Path(__file__).parents[1] / "app/mediagrab/main.py").read_text(encoding="utf-8")
    dialog = source[source.index("    def _present_form_dialog("):source.index("    def _on_add_clicked(")]
    add_form = source[source.index("    def _on_add_clicked("):source.index("    def inspect_media_url(")]
    response = source[source.index("    def _on_add_response("):source.index("    def inspect_media_url(")]
    assert "if should_close is not False:" in dialog
    assert "header.set_title_widget(Adw.WindowTitle(title=title))" in dialog
    assert 'entry = Adw.EntryRow(title="Download URL")' in add_form
    assert "entry.set_input_purpose(Gtk.InputPurpose.URL)" in add_form
    assert "entry.add_suffix(paste_button)" in add_form
    assert "mirror_entry = Gtk.TextView()" in add_form
    assert "mirror_scroller = Gtk.ScrolledWindow()" in add_form
    assert "self._on_add_destination_browse" in add_form
    assert "return False" in response
    assert "entry.grab_focus()" in response
    assert "buffer.get_text(start, end, True)" in response
    assert "Enter at least one valid HTTP(S) mirror URL." in response
    assert "speed_limit_kbps < 0" in response
    assert "return self.add_download_url(" in response


def test_add_url_destination_picker_only_sets_the_form_field() -> None:
    source = (Path(__file__).parents[1] / "app/mediagrab/main.py").read_text(encoding="utf-8")
    block = source[source.index("    def _on_add_destination_browse("):source.index("    def _on_paste_clipboard(")]
    assert "Gtk.FileChooserAction.SELECT_FOLDER" in block
    assert "entry.set_text(path)" in block
    assert "self.download_directory =" not in block

def test_download_rows_use_native_state_aware_context_menus() -> None:
    source = (Path(__file__).parents[1] / "app/mediagrab/main.py").read_text(encoding="utf-8")
    row = source[source.index("class DownloadRow("):source.index("class MediaGrabWindow(")]
    for expression in (
        "Gtk.PopoverMenu.new_from_model(None)",
        "Gtk.GestureClick()",
        "self._context_click.set_button(3)",
        "Gtk.GestureLongPress()",
        "Gtk.EventControllerKey()",
        'menu.append("Pause", "download.pause")',
        'menu.append("Resume", "download.resume")',
        'menu.append("Retry", "download.retry")',
        'menu.append("Open containing folder", "download.folder")',
        'menu.append("Delete downloaded file…", "download.delete")',
        'menu.append("Remove from history", "download.remove")',
    ):
        assert expression in row
    assert "self.add_suffix(self.pause_button)" in row
    assert "self.add_suffix(self.cancel_button)" not in row
    assert "self.add_suffix(self.remove_button)" not in row


def test_queue_remove_offers_keep_or_delete_options() -> None:
    from pathlib import Path
    source = (Path(__file__).parents[1] / "app/mediagrab/main.py").read_text(encoding="utf-8")
    assert "def show_remove_options(self, row: DownloadRow)" in source
    assert 'dialog.add_response("remove", "Remove from queue")' in source
    assert 'dialog.add_response("delete", delete_label)' in source
    assert '"Delete downloaded file" if completed else "Delete partial data"' in source
    assert "delete_files=row.delete_after_cancel" in source
    assert "def _delete_row_files(self, row: DownloadRow)" in source


def test_add_url_dialog_uses_adwaita_rows_and_usable_size() -> None:
    from pathlib import Path
    source = (Path(__file__).parents[1] / "app/mediagrab/main.py").read_text(encoding="utf-8")
    assert 'entry = Adw.EntryRow(title="Download URL")' in source
    assert 'entry.add_suffix(paste_button)' in source
    assert "group.add(entry)" in source
    assert "width=640" in source
    assert "height=620" in source


def test_existing_destination_can_be_safely_overwritten() -> None:
    from pathlib import Path
    source = (Path(__file__).parents[1] / "app/mediagrab/main.py").read_text(encoding="utf-8")
    assert 'planned_target = Path(task.destination) / f"{planned_stem}.{planned_extension}"' in source
    assert "planned_target = Path(task.destination) / filename" in source
    assert "planned_target.is_file() and not planned_target.is_symlink()" in source
    assert 'responses.append(("replace", "Overwrite existing", "destructive"))' in source
    assert "capture_replace_signature(replacement_target)" in source


def test_detail_and_settings_windows_use_adwaita_navigation_patterns() -> None:
    from pathlib import Path
    source = (Path(__file__).parents[1] / "app/mediagrab/main.py").read_text(encoding="utf-8")
    assert '"Download details", [("close", "Close", None)]' in source
    assert "window.add(page)" in source
    assert "history_window = Adw.Window(" in source
    assert "view = Adw.ToolbarView()" in source




def test_download_rows_constrain_long_filenames_and_overflow() -> None:
    source = (ROOT / "app" / "mediagrab" / "main.py").read_text(encoding="utf-8")
    row = source.split("class DownloadRow(", 1)[1].split("class MediaGrabWindow(", 1)[0]
    assert "self.set_title_lines(1)" in row
    assert "self.set_hexpand(True)" in row
    assert "self.set_halign(Gtk.Align.FILL)" in row
    assert "self.progress.set_size_request(72 if narrow else 144, -1)" in row
    assert "scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)" in source


def test_download_timing_is_live_and_persisted_to_history() -> None:
    source = (ROOT / "app" / "mediagrab" / "main.py").read_text(encoding="utf-8")
    assert "GLib.timeout_add_seconds(1, self._refresh_elapsed)" in source
    assert "row.start_timing()" in source
    assert "duration_seconds=row.elapsed_seconds" in source
    assert '"Total time", format_elapsed(row.elapsed_seconds)' in source
    assert 'duration = format_elapsed(item.get("duration_seconds"))' in source



def test_sidebar_toggle_is_available_from_both_pages_and_toggles_both_directions() -> None:
    source = (ROOT / "app" / "mediagrab" / "main.py").read_text(encoding="utf-8")
    assert "self._sidebar_toggle_buttons: list[Gtk.Button] = []" in source
    assert 'sidebar_toggle = self._create_sidebar_toggle("content")' in source
    assert 'sidebar_toggle = self._create_sidebar_toggle("sidebar")' in source
    assert 'button.connect("clicked", self._toggle_sidebar)' in source
    assert 'split.set_show_sidebar(not split.get_show_sidebar())' in source
    assert 'button.set_icon_name("sidebar-show-symbolic")' in source
    assert 'split.connect("notify::show-sidebar", self._on_sidebar_visibility_changed)' in source
    assert 'sidebar_button.set_visible(sidebar_visible)' in source
    assert "sidebar_visible = split.get_show_sidebar()" in source
    assert "sidebar_visible = not split.get_collapsed() or split.get_show_sidebar()" not in source
    assert 'content_button.set_visible(not sidebar_visible)' in source
    assert 'self._sidebar_header_toggle = button' in source
    assert 'self._content_header_toggle = button' in source
    assert "Adw.OverlaySplitView()" in source
    assert "Adw.NavigationSplitView()" not in source
    assert "def _show_download_content(" not in source


def test_sidebar_toggle_uses_overlay_split_api() -> None:
    source = (Path(__file__).parents[1] / "app/mediagrab/main.py").read_text(encoding="utf-8")
    assert "split.get_show_sidebar()" in source
    assert "get_show_content" not in source
    assert "set_show_content" not in source


def test_sidebar_toggle_uses_show_icon_for_both_states() -> None:
    source = (Path(__file__).parents[1] / "app/mediagrab/main.py").read_text(encoding="utf-8")
    assert 'Gtk.Button.new_from_icon_name("sidebar-show-symbolic")' in source
    assert 'button.set_icon_name("sidebar-show-symbolic")' in source
    assert "sidebar-hide-symbolic" not in source
    assert "_sidebar_hide_icon_name" not in source


def test_download_row_context_menu_uses_standard_keyboard_shortcuts() -> None:
    source = (ROOT / "app" / "mediagrab" / "main.py").read_text(encoding="utf-8")
    row = source.split("class DownloadRow(", 1)[1].split("class MediaGrabWindow(", 1)[0]
    handler = row.split("def _on_context_key_pressed", 1)[1].split("def _show_context_menu", 1)[0]
    assert "keyval == Gdk.KEY_Menu" in handler
    assert "keyval == Gdk.KEY_F10" in handler
    assert "state & Gdk.ModifierType.SHIFT_MASK" in handler
    assert "keyval in (Gdk.KEY_Menu, Gdk.KEY_F10)" not in handler


def test_manifest_handoff_presents_detected_streams_without_queueing():
    source = (ROOT / "app" / "mediagrab" / "main.py").read_text(encoding="utf-8")
    block = source[source.index("    def _show_manifest_choices("):source.index("    @staticmethod\n    def _variant_label")]
    assert "def present(" in block
    assert "DownloadTask" not in block
    assert "self.add_download_url(" not in block
    assert 'row.finish("Detected")' in block
    assert "media item" in block
    assert "manifest_streams_detected" in block
    assert "manifest_streams_auto_queued" not in block
    assert "for variant in variants:" in block
    assert "for item in result.renditions:" in block
    assert "for item in video_reps:" in block
    assert "for item in audio_reps:" in block
    assert "for item in subtitle_reps:" in block
    assert "hls_audio_choices(variant, result.renditions)" in block
    assert "selected_audio.url if selected_audio else None" in block


def test_detected_manifest_options_have_individual_download_actions():
    source = (ROOT / "app" / "mediagrab" / "main.py").read_text(encoding="utf-8")
    row = source[source.index("class DownloadRow("):source.index("class MediaGrabWindow(")]
    assert 'menu.append("Download", "download.retry")' in row
    assert "self.window.retry_download(self)" in row
    assert "self.window.inspect_media_url(self.url, filename=self.filename)" not in row






def test_download_rows_show_live_speed_while_active_and_average_only_after_completion() -> None:
    source = (Path(__file__).parents[1] / "app/mediagrab/main.py").read_text(encoding="utf-8")
    progress = source.split("def update_progress(self, progress: DownloadProgress)", 1)[1].split("def finish(", 1)[0]
    completion = source.split("def finish(", 1)[1].split("class MediaGrabWindow(", 1)[0]
    assert 'self.status_label.set_text(format_bytes(progress.bytes_per_second))' in progress
    assert 'f"{self._progress_text} · Elapsed {format_elapsed(self.elapsed_seconds)}"' in progress
    assert "average_text" not in progress
    assert 'f"Average {format_bytes(self.average_speed_bps)}"' in completion
    assert "measured_bytes / self.elapsed_seconds" in completion


def test_detected_media_rows_have_a_separate_presentation_class() -> None:
    source = (ROOT / "app" / "mediagrab" / "main.py").read_text(encoding="utf-8")
    detected = source.split("class DetectedMediaRow(", 1)[1].split("class MediaGrabWindow(", 1)[0]
    assert "class DetectedMediaRow(DownloadRow)" in source
    assert "def set_detected_presentation(" in detected
    assert '"video-x-generic-symbolic"' in detected
    assert '"audio-x-generic-symbolic"' in detected
    assert '"text-x-generic-symbolic"' in detected
    assert 'self.add_css_class("mg-detected-media-row")' in detected
    assert "DetectedMediaRow(self, url, task" in source
    assert "DetectedMediaRow(self, candidate.url, task)" in source
    assert "window .mg-detected-media-row { min-height: 88px; }" in source


def test_queue_context_menu_uses_button_anchor_and_gtk_placement() -> None:
    source = (ROOT / "app" / "mediagrab" / "main.py").read_text(encoding="utf-8")
    row = source.split("class DownloadRow(", 1)[1].split("class MediaGrabWindow(", 1)[0]
    menu = row.split("def _show_context_menu", 1)[1].split("def _context_pause", 1)[0]
    assert "self._context_menu.set_parent(self.more_button)" in row
    assert "self._context_menu.set_position(Gtk.PositionType.BOTTOM)" in menu
    assert "self._context_menu.popup()" in menu
    assert "self._context_menu.set_pointing_to(" not in row
    assert "self.get_width() - 220" not in row


def test_candidate_download_button_is_hidden_on_new_queue_rows() -> None:
    source = (ROOT / "app" / "mediagrab" / "main.py").read_text(encoding="utf-8")
    row = source.split("class DownloadRow(", 1)[1].split("class MediaGrabWindow(", 1)[0]
    init = row.split("def __init__(", 1)[1].split("def _on_more_clicked", 1)[0]
    assert "self.candidate_action_button.set_visible(False)" in init
    assert "self.candidate_action_button.set_visible(is_candidate)" in row


def test_mirror_failover_releases_active_row_before_retry() -> None:
    source = (ROOT / "app" / "mediagrab" / "main.py").read_text(encoding="utf-8")
    block = source.split("    def _download_finished(", 1)[1].split("    def _send_download_notification", 1)[0]
    failover = block.split('state == "Failed" and source_failure', 1)[1].split("row.is_active = False", 1)[0]
    assert "row.has_mirror()" in failover
    assert "row.is_active = False" in block
    assert "self._active_downloads.discard(row)" in block
    assert block.index("self._active_downloads.discard(row)") < block.index('row.finish("Failed", detail)')
    assert block.index('row.finish("Failed", detail)') < block.index("self.retry_download(row)")
    assert "return True" in block


def test_scheduled_downloads_cannot_be_resumed_early() -> None:
    source = (ROOT / "app" / "mediagrab" / "main.py").read_text(encoding="utf-8")
    row = source.split("class DownloadRow(", 1)[1].split("class MediaGrabWindow(", 1)[0]
    menu = row.split("def _show_context_menu", 1)[1].split("def _context_pause", 1)[0]
    scheduled_menu = menu.split('elif state == "Scheduled":', 1)[1].split('elif state in {"Paused"', 1)[0]
    assert 'menu.append("Cancel", "download.cancel")' in scheduled_menu
    assert 'menu.append("Resume", "download.resume")' not in scheduled_menu

    resume_all = source.split("    def resume_all_downloads(", 1)[1].split("    def retry_failed_downloads(", 1)[0]
    assert '"Paused", "Interrupted"' in resume_all
    assert '"Cancelled"' not in resume_all
    assert '"Scheduled"' not in resume_all

    retry_failed = source.split("    def retry_failed_downloads(", 1)[1].split("    def cancel_download(", 1)[0]
    assert '"Failed", "Cancelled"' in retry_failed

    controls = source.split("    def _refresh_queue_controls(", 1)[1].split("    def _on_link_dropped(", 1)[0]
    paused = controls.split("paused = any(", 1)[1].split("        failed = any(", 1)[0]
    assert '"Paused", "Interrupted"' in paused
    assert '"Scheduled"' not in paused

    retry = source.split("    def retry_download(", 1)[1].split("    def _run_download(", 1)[0]
    assert 'row.status_label.get_text() == "Scheduled"' in retry
    assert "not is_due(row.start_at)" in retry


def test_queue_context_menu_is_anchored_to_its_overflow_button() -> None:
    from pathlib import Path
    source = (Path(__file__).parents[1] / "app/mediagrab/main.py").read_text(encoding="utf-8")
    row = source[source.index("class DownloadRow("):source.index("class MediaGrabWindow(")]
    assert "self._context_menu.set_parent(self.more_button)" in row
    assert "self._context_menu.set_pointing_to(" not in row
    assert "self._context_menu.popup()" in row
    assert "def _on_context_pressed" in row
    assert "def _on_context_long_press" in row
    assert "def _on_context_key_pressed" in row
    for handler in ("def _on_more_clicked", "def _on_context_pressed", "def _on_context_long_press", "def _on_context_key_pressed"):
        block = row.split(handler, 1)[1].split("\n    def ", 1)[0]
        if handler == "def _on_context_key_pressed":
            assert "self._show_context_menu()" in block
        else:
            assert "self._show_context_menu()" in block
            assert "self._show_context_menu(x, y)" not in block


def test_scheduled_downloads_have_a_separate_library_filter() -> None:
    from pathlib import Path
    source = (Path(__file__).parents[1] / "app/mediagrab/main.py").read_text(encoding="utf-8")
    grouping = source.split("def _download_status_group(", 1)[1].split("def _rate_limit_bytes_per_second", 1)[0]
    assert 'if state == "Scheduled":' in grouping
    assert 'return "Scheduled"' in grouping

    counts = source.split("    def _refresh_sidebar_counts(", 1)[1].split("    def _refresh_queue_controls", 1)[0]
    assert '"Scheduled": 0' in counts

    sidebar = source.split("    def _build_sidebar(", 1)[1].split("    def _build_", 1)[0]
    assert '("Scheduled", _("Scheduled"), "alarm-symbolic")' in sidebar
    assert 'self.status_buttons[name] = button' in sidebar


def test_library_groups_detected_and_paused_rows_separately() -> None:
    source = (ROOT / "app" / "mediagrab" / "main.py").read_text(encoding="utf-8")
    grouping = source.split("def _download_status_group(", 1)[1].split("def _rate_limit_bytes_per_second", 1)[0]
    assert 'if state in {"Paused", "Interrupted"}:' in grouping
    assert 'return "Paused"' in grouping
    assert 'if state == "Detected":' in grouping
    assert 'return "Detected"' in grouping
    assert 'if state == "Scheduled":' in grouping

    counts = source.split("    def _refresh_sidebar_counts(", 1)[1].split("    def _refresh_queue_controls", 1)[0]
    for state in ("Active", "Detected", "Paused", "Scheduled", "Completed", "Failed"):
        assert f'"{state}": 0' in counts

    sidebar = source.split("    def _build_sidebar(", 1)[1].split("    def _build_", 1)[0]
    assert '("Detected", _("Detected media"), "video-x-generic-symbolic")' in sidebar
    assert '("Paused", _("Paused"), "media-playback-pause-symbolic")' in sidebar


def test_scheduled_queue_entries_restore_without_interrupted_history() -> None:
    source = (ROOT / "app" / "mediagrab" / "main.py").read_text(encoding="utf-8")
    restore = source.split("    def _restore_queue(", 1)[1].split("    def _update_count(", 1)[0]
    assert 'persisted_state = entry.get("state")' in restore
    assert "restored_state = restored_queue_state(" in restore
    assert "persisted_state, candidate=is_candidate, start_at=row.start_at" in restore
    assert "row.finish(restored_state)" in restore
    assert "should_record_interrupted_history" not in restore
    assert "append_history(make_interrupted_history_entry(" not in restore
    snapshot = source.split("    def _on_service_snapshot(", 1)[1].split("    def _service_control_finished(", 1)[0]
    assert 'if state == "Interrupted":' in snapshot
    assert "self._interruption_history_attempted.add(row.task_id)" in snapshot

    persist = source.split("    def _persist_queue(", 1)[1].split("    def _make_empty_state(", 1)[0]
    assert 'if state in {"Scheduled", "Paused", "Failed", "Cancelled", "Completed"}:' in persist
    assert 'elif state != "Detected":' in persist
    assert 'entry["state"] = "Interrupted"' in persist
    assert 'entry["state"] = state' in persist


def test_recurring_completion_returns_to_a_scheduled_row_without_completed_count_drift() -> None:
    source = (ROOT / "app" / "mediagrab" / "main.py").read_text(encoding="utf-8")
    finished = source.split("    def _download_finished(", 1)[1].split("class MediaGrabApplication(", 1)[0]
    repeat = finished.split('row.repeat in {"daily", "weekly"}', 1)[1].split("if row.remove_after_cancel:", 1)[0]
    assert 'row.finish("Scheduled")' in repeat
    assert "row.output_path = None" in repeat
    assert "_completed_count" not in source
    controls = source.split("    def _refresh_queue_controls(", 1)[1].split("    def _on_link_dropped(", 1)[0]
    assert 'row.status_label.get_text() == "Completed" for row in self._rows' in controls


def test_queue_restore_preserves_outcomes_without_duplicate_interrupted_history() -> None:
    source = (ROOT / "app" / "mediagrab" / "main.py").read_text(encoding="utf-8")
    restore = source.split("    def _restore_queue(", 1)[1].split("    def _update_count(", 1)[0]
    assert "should_record_interrupted_history" not in restore
    assert "restored_state = restored_queue_state(" in restore


def test_recurring_rows_drop_previous_output_before_next_scheduled_run() -> None:
    source = (ROOT / "app" / "mediagrab" / "main.py").read_text(encoding="utf-8")
    finished = source.split("    def _download_finished(", 1)[1].split("class MediaGrabApplication(", 1)[0]
    repeat = finished.split('row.repeat in {"daily", "weekly"}', 1)[1].split("if row.remove_after_cancel:", 1)[0]
    assert "row.output_path = None" in repeat
    assert "row.metadata = {}" in repeat
    assert repeat.index("row.output_path = None") < repeat.index('row.finish("Scheduled")')


def test_manifest_choice_deduplication_keeps_distinct_dash_stream_indexes() -> None:
    source = (ROOT / "app" / "mediagrab" / "main.py").read_text(encoding="utf-8")
    present = source.split("        def present(", 1)[1].split("\n        if result.kind is MediaKind.HLS:", 1)[0]
    assert "row.url == url" in present
    assert "row.dash_video_stream_index == stream_index" in present
    assert "row.audio_url == audio_url" in present
    assert "row.audio_only == audio_only" in present
    assert "row.output_format == output_format" in present


def test_completed_row_remove_from_history_keeps_the_downloaded_file() -> None:
    source = (ROOT / "app" / "mediagrab" / "main.py").read_text(encoding="utf-8")
    row = source.split("class DownloadRow(", 1)[1].split("class MediaGrabWindow(", 1)[0]
    context = row.split("def _context_remove(", 1)[1].split("def _context_delete(", 1)[0]
    assert 'self.status_label.get_text() == "Completed"' in context
    assert "self.window.remove_from_history(self)" in context

    method = source.split("    def remove_from_history(", 1)[1].split("    def _delete_row_files(", 1)[0]
    assert "save_history(" in method and "load_history()" in method
    assert "target.absolute()" in method
    assert "self._remove_queue_row(" in method
    assert "The downloaded file was kept." in method
    assert "target.unlink()" not in method


def test_main_header_does_not_repeat_the_downloads_page_title() -> None:
    source = (ROOT / "app" / "mediagrab" / "main.py").read_text(encoding="utf-8")
    assert 'header.set_title_widget(Adw.WindowTitle(title=_("Downloads"), subtitle=f"MediaGrab v{__version__}"))' in source
    assert 'Adw.WindowTitle(title="MediaGrab", subtitle=_("Downloads"))' not in source
    assert 'title = Gtk.Label(label=_("Downloads"))' not in source
    assert 'self.count_label = Gtk.Label(label="0 items")' in source


def test_download_row_finish_refreshes_counts_after_setting_status() -> None:
    source = (ROOT / "app" / "mediagrab" / "main.py").read_text(encoding="utf-8")
    finish = source.split("    def finish(", 1)[1].split("class MediaGrabWindow(", 1)[0]
    assert finish.index("self.status_label.set_text(state)") < finish.index("self.window._update_summary()")


def test_scheduled_rows_hide_and_reset_old_progress() -> None:
    source = (ROOT / "app" / "mediagrab" / "main.py").read_text(encoding="utf-8")
    finish = source.split("    def finish(", 1)[1].split("class MediaGrabWindow(", 1)[0]
    assert 'is_scheduled = state == "Scheduled"' in finish
    assert "self.progress.set_visible(not is_candidate and not is_scheduled)" in finish
    assert "self.progress.set_fraction(0)" in finish
    assert "self.progress.set_text(None)" in finish
    assert 'self.set_subtitle(f"Next run: {self.start_at}" if self.start_at else self._progress_text)' in finish


def test_deferred_future_schedules_are_persisted_immediately() -> None:
    source = (ROOT / "app" / "mediagrab" / "main.py").read_text(encoding="utf-8")
    start = source.split("    def _start_next_downloads(", 1)[1].split("    def pause_all_downloads(", 1)[0]
    deferred = start.split("if row.start_at and not is_due(row.start_at):", 1)[1].split("continue", 1)[0]
    assert 'row.finish("Scheduled")' in deferred
    assert "self._persist_queue()" in deferred


def test_removal_requested_during_recurring_transfer_skips_next_occurrence() -> None:
    source = (ROOT / "app" / "mediagrab" / "main.py").read_text(encoding="utf-8")
    finished = source.split("    def _download_finished(", 1)[1].split("class MediaGrabApplication(", 1)[0]
    repeat = finished.split('row.repeat in {"daily", "weekly"}', 1)[1].split("if row.remove_after_cancel:", 1)[0]
    assert "and not row.remove_after_cancel" in repeat
    assert repeat.index("and not row.remove_after_cancel") < repeat.index("row.output_path = None")


def test_enqueue_refreshes_filters_before_network_gate_can_return() -> None:
    source = (ROOT / "app" / "mediagrab" / "main.py").read_text(encoding="utf-8")
    enqueue = source.split("    def _enqueue_download(", 1)[1].split("    def _apply_window_mode(", 1)[0]
    assert enqueue.index('row.status_label.set_text("Queued")') < enqueue.index("self._update_summary()")
    assert enqueue.index("self._update_summary()") < enqueue.index("self._start_next_downloads()")


def test_download_is_not_marked_completed_until_final_callback() -> None:
    source = (ROOT / "app" / "mediagrab" / "main.py").read_text(encoding="utf-8")
    progress = source.split("    def update_progress(", 1)[1].split("    def finish(", 1)[0]
    assert 'self.status_label.set_text("Finalizing…")' in progress
    assert 'self.status_label.set_text("Completed")' not in progress
    finish = source.split("    def finish(", 1)[1].split("class MediaGrabWindow(", 1)[0]
    assert "self.status_label.set_text(state)" in finish
    controls = source.split("    def _refresh_queue_controls(", 1)[1].split("    def _on_link_dropped(", 1)[0]
    assert 'row.status_label.get_text() != "Finalizing…"' in controls


def test_window_close_hides_while_background_downloads_continue() -> None:
    source = (ROOT / "app" / "mediagrab" / "main.py").read_text(encoding="utf-8")
    init = source.split("class MediaGrabWindow(", 1)[1].split("def _check_scheduled(", 1)[0]
    assert 'self.connect("close-request", self._on_close_request)' in init
    assert "self._service_bridge: TransferBridge | None = None" in init
    assert "self._service_rows: set[str] = set()" in init
    assert "_run_download(" not in source
    start = source.split("    def _start_next_downloads(", 1)[1].split("    def pause_all_downloads(", 1)[0]
    assert "if self._shutdown_requested or not self._service_connected" in start
    assert "self._service_bridge.submit(" in start
    assert "daemon=False" not in start
    close = source.split("    def _on_close_request(", 1)[1].split("class MediaGrabApplication(", 1)[0]
    assert "self._persist_queue()" in close
    assert "self.set_visible(False)" in close
    assert "return True" in close
    assert "row.task.cancel()" not in close
    assert 'row.finish("Interrupted")' not in close
    assert "window.set_background_activity" not in close
    assert "set_background_activity(" in source
    shutdown = source.split("    def _on_shutdown(", 1)[1].split("    def _on_dbus_startup(", 1)[0]
    assert "if row.task_id in window._service_rows:" in shutdown
    assert "continue" in shutdown


def test_shutdown_stops_schedule_network_and_retry_callbacks() -> None:
    source = (ROOT / "app" / "mediagrab" / "main.py").read_text(encoding="utf-8")
    scheduled = source.split("    def _check_scheduled(", 1)[1].split("    def _create_sidebar_toggle(", 1)[0]
    assert "if self._shutdown_requested:" in scheduled
    assert "return GLib.SOURCE_REMOVE" in scheduled
    network = source.split("    def _on_network_changed(", 1)[1].split("    def _start_next_downloads(", 1)[0]
    assert "if self._shutdown_requested or not self.network_aware:" in network
    retry = source.split("    def retry_download(", 1)[1].split("    def _run_download(", 1)[0]
    assert "if self._shutdown_requested:" in retry


def test_add_dialog_uses_one_submission_action_and_inspects_manifests_automatically() -> None:
    source = (ROOT / "app" / "mediagrab" / "main.py").read_text(encoding="utf-8")
    dialog = source.split("    def _on_add_clicked(", 1)[1].split("    def _on_add_destination_browse(", 1)[0]
    assert '("cancel", "Cancel", None)' in dialog
    assert '("add", "Download", "suggested")' in dialog
    assert '"Inspect"' not in dialog
    response = source.split("    def _on_add_response(", 1)[1].split("    def inspect_media_url(", 1)[0]
    assert 'if classify_media(url) in {MediaKind.HLS, MediaKind.DASH}:' in response
    assert "self.inspect_media_url(" in response
    assert "return self.add_download_url(" in response
    assert 'if response != "add":' in response


def test_footer_shows_only_active_speed_and_active_batch_progress() -> None:
    source = (ROOT / "app/mediagrab/main.py").read_text(encoding="utf-8")
    assert "self.footer_label" not in source
    assert 'self.activity_card.set_visible(has_activity)' in source
    assert 'self.activity_speed_label.set_text(format_bytes(speed))' in source
    assert 'self.summary_label.set_visible(False)' in source
    assert 'self.summary_label.set_text(format_bytes(speed) if active else "")' in source
    assert 'self.batch_label.set_visible(True)' in source
    assert 'self.batch_label.set_visible(False)' in source
    assert "self.speed_graph.set_visible(" in source
    assert "footer.set_visible(False)" in source
    assert "def _refresh_footer_visibility(self)" in source
    assert "self._footer_box.set_visible(" in source


def test_queue_rows_keep_subtitles_focused_on_transfer_information() -> None:
    source = (ROOT / "app/mediagrab/main.py").read_text(encoding="utf-8")
    row = source.split("class DownloadRow(", 1)[1].split("class DetectedMediaRow(", 1)[0]
    narrow = row.split("def set_narrow_layout(", 1)[1].split("def start_timing(", 1)[0]
    assert "self.type_chip.set_visible(not narrow and not self.is_stream_task)" in narrow
    assert "self.status_label.set_width_chars(7 if narrow else 12)" in narrow
    assert "self.progress.set_size_request(72 if narrow else 144, -1)" in narrow
    assert 'else "Size unknown"' in row
    assert "format_size(expected_size) if expected_size is not None" in row
    assert "self._progress_text = size_text" in row
    assert "self.file_type" not in row.split("def finish(", 1)[1].split("class DetectedMediaRow(", 1)[0]


def test_ffmpeg_stream_rows_hide_the_input_manifest_type_chip() -> None:
    source = (ROOT / "app/mediagrab/main.py").read_text(encoding="utf-8")
    row = source.split("class DownloadRow(", 1)[1].split("class DetectedMediaRow(", 1)[0]
    assert "self.is_stream_task = isinstance(task, MediaStreamTask)" in row
    assert "self.type_chip.set_visible(not self.is_stream_task)" in row


def test_browser_poster_metadata_is_attached_to_detected_and_queued_rows() -> None:
    source = (ROOT / "app" / "mediagrab" / "main.py").read_text(encoding="utf-8")
    assert "def _browser_candidate_metadata(url: str)" in source
    assert 'f"browser-{digest}.jpg"' in source
    assert 'f"browser-{digest}.json"' in source
    assert 'row.metadata.update(_browser_candidate_metadata(original_url))' in source
    assert 'row.metadata.update(_browser_candidate_metadata(url))' in source
    assert "def set_thumbnail(self)" in source
    assert "self.leading_icon.set_from_file(thumbnail)" in source
    detected = source.split("class DetectedMediaRow(", 1)[1].split("class MediaGrabWindow(", 1)[0]
    assert 'if media_kind == "video":' in detected
    assert 'details.append(f"{width}×{height}")' in detected
    assert 'details.append(f"Duration {duration_label}")' in detected


def test_download_card_styling_uses_theme_native_tokens() -> None:
    source = (Path(__file__).parents[1] / "app/mediagrab/main.py").read_text(encoding="utf-8")
    css = source.split("_APPEARANCE_CSS = \"\"\"", 1)[1].split('\"\"\"', 1)[0]
    assert "background-color: #" not in css
    assert "color: #" not in css
    assert "alpha(currentColor" in css
    assert "window .boxed-list row { min-height: 112px" in css
    assert "window .mg-download-thumb" in css
    assert "window .mg-download-speed" in css
    assert "window .boxed-list progressbar { min-width: 168px" in css
