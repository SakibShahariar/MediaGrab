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
    assert '("Size", format_size(row.expected_size) if row.expected_size is not None else "~" + format_size(row.estimated_size) if row.estimated_size is not None else "Unknown")' in source
    assert '("Destination", str(destination_path))' in source
    assert '("Output path", str(output_path))' in source


def test_direct_download_uses_a_separate_confirmation_step() -> None:
    source = (ROOT / "app/mediagrab/main.py").read_text(encoding="utf-8")
    assert "def _show_download_review(" in source
    assert '"Confirm download"' in source
    assert "path_preview.set_text(str(selected_folder / selected_name))" in source
    assert "path_preview.set_selectable(True)" in source
    assert '"Size unavailable"' in source
    assert 'else "~" + format_size(resolved_estimate) if resolved_estimate is not None' in source
    assert "return self.add_download_url(" in source


def test_detected_media_selection_opens_the_shared_review_dialog() -> None:
    source = (ROOT / "app/mediagrab/main.py").read_text(encoding="utf-8")
    action = source.split("def _on_candidate_action", 1)[1].split("def _on_dismiss_candidate", 1)[0]
    assert "self.window._show_download_review(" in action
    for option in (
        "filename=self.filename",
        "expected_checksum=self.expected_checksum",
        "destination=self.destination_override",
        "audio_url=self.audio_url",
        "output_format=self.output_format",
        "expected_size=self.expected_size",
    ):
        assert option in action


def test_download_review_has_clear_visual_hierarchy_and_destination_card() -> None:
    source = (ROOT / "app/mediagrab/main.py").read_text(encoding="utf-8")
    review = source.split("def _show_download_review(", 1)[1].split("def inspect_media_url(", 1)[0]
    assert 'hero_title = Gtk.Label(label="Ready to download")' in review
    assert 'destination_card.add_css_class("card")' in review
    assert 'destination_label = Gtk.Label(label="FINAL FILE LOCATION")' in review
    assert 'title="Advanced options"' in review
    assert 'title="Speed limit (KB/s; blank = app default, 0 = unlimited)"' in review
    assert "selected_mirrors = parse_mirrors(mirror_text) if mirror_text.strip() else None" in review
    assert "selected_schedule = schedule_entry.get_text().strip() or None" in review
    assert "expected_checksum=selected_checksum" in review
    assert "expected_size: int | None = None" in review



def test_detected_candidate_is_removed_only_after_successful_queue_handoff() -> None:
    source = (ROOT / "app/mediagrab/main.py").read_text(encoding="utf-8")
    review = source.split("def _show_download_review(", 1)[1].split("def inspect_media_url(", 1)[0]
    enqueue = source.split("def add_download_url(", 1)[1].split("def _show_completed_duplicate_dialog(", 1)[0]
    duplicate = source.split("def _show_completed_duplicate_dialog(", 1)[1].split("def _queue_new_download(", 1)[0]
    assert "candidate_row: DownloadRow | None = None" in review
    assert "candidate_row=candidate_row" in review
    assert "candidate_row: DownloadRow | None = None" in enqueue
    assert "self.dismiss_candidate(candidate_row, notify=False)" in enqueue
    assert "candidate_row=candidate_row" in enqueue
    assert 'if response == "download":' in duplicate
    assert 'elif response == "replace"' in duplicate
    assert duplicate.count("self.dismiss_candidate(candidate_row, notify=False)") == 2
    assert 'elif response == "skip":' in duplicate



def test_live_activity_dashboard_uses_theme_native_adwaita_styling() -> None:
    source = (ROOT / "app/mediagrab/main.py").read_text(encoding="utf-8")
    dashboard = source.split("# Theme-native activity dashboard:", 1)[1].split("# Queue toolbar:", 1)[0]
    summary = source.split("def _update_summary(", 1)[1].split("def _refresh_footer_visibility(", 1)[0]
    assert 'self.activity_card.add_css_class("card")' in dashboard
    assert 'self.activity_speed_label.add_css_class("title-1")' in dashboard
    assert 'self.speed_graph.set_draw_func(self._draw_speed_graph)' in dashboard
    assert '("active", _("Active"))' in dashboard
    assert '("queued", _("Queued"))' in dashboard
    assert '("remaining", _("Remaining"))' in dashboard
    assert '("eta", _("Estimated time"))' in dashboard
    assert 'format_eta(remaining / speed)' in summary
    assert "format_size(remaining)" in summary
    assert "#3584e4" not in dashboard
    assert "background-color:" not in dashboard



def test_download_review_checks_available_destination_storage() -> None:
    source = (ROOT / "app/mediagrab/main.py").read_text(encoding="utf-8")
    review = source.split("def _show_download_review(", 1)[1].split("def inspect_media_url(", 1)[0]
    assert "shutil.disk_usage(destination_path).free" in review
    assert '("Available disk space", available_text)' in review
    assert "shutil.disk_usage(selected_folder).free" in review
    assert "if resolved_expected_size > free_bytes:" in review
    assert "Not enough free space:" in review



def test_active_download_rows_expose_primary_pause_resume_and_progress() -> None:
    source = (ROOT / "app/mediagrab/main.py").read_text(encoding="utf-8")
    row = source.split("class DownloadRow", 1)[1].split("class DetectedMediaRow", 1)[0]
    assert "self.add_suffix(self.pause_button)" in row
    assert "self.pause_button.set_visible(paused and isinstance(self.task, DownloadTask))" in row
    assert 'self.set_pause_presentation(False)' in row
    assert 'self.set_pause_presentation(paused)' in row
    assert 'self.progress.set_text(f"{fraction:.0%}")' in row
    assert "self.progress.set_size_request(72 if narrow else 144, -1)" in row


def test_unknown_size_downloads_show_received_bytes_not_empty_metrics() -> None:
    source = (ROOT / "app/mediagrab/main.py").read_text(encoding="utf-8")
    summary = source.split("def _update_summary(", 1)[1].split("def _refresh_footer_visibility(", 1)[0]
    assert 'self.activity_stat_captions["remaining"].set_text(_("Received"))' in summary
    assert 'self.activity_stat_values["remaining"].set_text(format_size(received))' in summary
    assert 'self.activity_stat_values["eta"].set_text(_("Unknown size"))' in summary
    assert 'self.summary_label.set_text(format_bytes(speed) if active else "")' in summary
    assert 'format_bytes(speed) + "/s"' not in summary


def test_detected_candidates_probe_size_natively_before_review() -> None:
    source = (ROOT / "app/mediagrab/main.py").read_text(encoding="utf-8")
    probe = source.split("def _start_candidate_size_probe(", 1)[1].split(
        "def add_candidate_url(", 1
    )[0]
    candidate = source.split("def add_candidate_url(", 1)[1].split(
        "def _discover_plugin_candidates(", 1
    )[0]
    extracted = source.split("def _append_extracted_candidates(", 1)[1].split(
        "def dismiss_candidate(", 1
    )[0]
    review = source.split("def _show_download_review(", 1)[1].split(
        "def inspect_media_url(", 1
    )[0]
    assert "row.task.probe_size()" in probe
    assert "row.set_expected_size(size)" in probe
    assert "callback(size)" in probe
    assert "_size_probe_callbacks" in probe
    assert "queued.set_expected_size(size)" in probe
    assert '"mediagrab-candidate-size-probe"' in probe
    assert "self._start_candidate_size_probe(row)" in candidate
    assert "self._start_candidate_size_probe(row)" in extracted
    assert 'else "~" + format_size(resolved_estimate) if resolved_estimate is not None' in review
    assert "if expected_size is None and resolved_estimate is None:" in review
    assert "if candidate_row is not None:" in review
    assert "on_size=lambda size: file_size_row.set_subtitle(format_size(size))" in review
    assert "review_probe_task = create_download_task(" in review
    assert "size = review_probe_task.probe_size()" in review
    assert "if isinstance(review_probe_task, DownloadTask):" in review
    assert "probed_review_size = size" in review
    assert "else probed_review_size" in review
    assert 'name="mediagrab-review-size-probe"' in review
    assert "resolved_expected_size = (" in review
    assert "candidate_row.expected_size" in review
    assert "expected_size=resolved_expected_size" in review


def test_browser_size_metadata_reaches_review_and_queue_rows() -> None:
    source = (ROOT / "app/mediagrab/main.py").read_text(encoding="utf-8")
    queue = source.split("def _queue_new_download(", 1)[1].split("def _enqueue_download(", 1)[0]
    assert "expected_size: int | None = None" in source
    assert "estimated_size: int | None = None" in source
    assert "payload.get(\"expected_size\")" in source
    assert "payload.get(\"estimated_size\")" in source
    assert '"add-url-metadata"' in source
    assert '"add-candidate-metadata"' in source
    assert '"review-url-metadata"' in source
    assert "expected_size=expected_size" in queue
    assert "expected_size=self.expected_size" in source
    assert "estimated_size=self.estimated_size" in source
    assert '"expected_size": row.expected_size' in source
    assert '"estimated_size": row.estimated_size' in source

    source = (ROOT / "app/mediagrab/main.py").read_text(encoding="utf-8")
    queue = source.split("def _queue_new_download(", 1)[1].split("def _enqueue_download(", 1)[0]
    assert "expected_size: int | None = None" in source
    assert "payload.get(\"expected_size\")" in source
    assert '"add-url-metadata"' in source
    assert '"add-candidate-metadata"' in source
    assert '"review-url-metadata"' in source
    assert "expected_size=expected_size" in queue
    assert "expected_size=self.expected_size" in source
    assert '"expected_size": row.expected_size' in source



def test_unknown_queued_items_do_not_hide_known_active_download_eta() -> None:
    source = (ROOT / "app/mediagrab/main.py").read_text(encoding="utf-8")
    summary = source.split("def _update_summary(", 1)[1].split(
        "def _refresh_footer_visibility(", 1
    )[0]
    assert 'known_rows = [row for row in live_rows if row.expected_size is not None or row.estimated_size is not None]' in summary
    assert 'unknown_active = [row for row in active if row.expected_size is None and row.estimated_size is None]' in summary
    assert 'partial_estimate = bool(unknown_rows)' in summary
    assert 'if unknown_active:' in summary
    assert '_("Known remaining") if partial_estimate else _("Remaining")' in summary
    assert '_("Known ETA") if partial_estimate else _("Estimated time")' in summary
    assert 'self.activity_stat_values["eta"].set_text(_("Unknown size"))' in summary



def test_hls_estimated_size_is_used_for_approximate_eta() -> None:
    source = (ROOT / "app/mediagrab/main.py").read_text(encoding="utf-8")
    assert "self.estimated_size: int | None = estimated_size" in source
    assert "estimated_total = reported_total is None" in source
    assert "self.estimated_size = None" in source
    assert "estimated_size=combined_size if combined_size is not None and not combined_exact else None" in source
    assert "expected_size=combined_size if combined_exact else None" in source
    assert '_("Estimated ETA") if has_estimates else (' in source
    assert "row.estimated_size is not None" in source



def test_extension_estimated_size_skips_confirmation_probe_and_reaches_download_row() -> None:
    source = (ROOT / "app/mediagrab/main.py").read_text(encoding="utf-8")
    review = source.split("def _show_download_review(", 1)[1].split("def inspect_media_url(", 1)[0]
    candidate = source.split("def _on_candidate_action(", 1)[1].split("def _on_dismiss_candidate(", 1)[0]
    assert "estimated_size: int | None = None" in review
    assert "else candidate_row.estimated_size if candidate_row is not None else None" in review
    assert 'else "~" + format_size(resolved_estimate)' in review
    assert "if expected_size is None and resolved_estimate is None:" in review
    assert "if candidate_row is not None:" in review
    assert "estimated_size=self.estimated_size" in candidate
    probe = source.split("def _start_candidate_size_probe(", 1)[1].split("def add_candidate_url(", 1)[0]
    assert "if row.estimated_size is not None:" in probe
    metadata_dispatch = source.split('if action in {"add-url-metadata", "add-candidate-metadata", "review-url-metadata"}:', 1)[1].split('if action == "review-stream":', 1)[0]
    assert 'estimated_size = payload.get("estimated_size")' in metadata_dispatch
    assert "estimated_size=estimated_size" in metadata_dispatch
    assert "estimated_size=estimated_size" in source.split("def add_download_url(", 1)[1].split("def _show_completed_duplicate_dialog(", 1)[0]


def test_desktop_application_displays_its_build_version() -> None:
    source = (ROOT / "app/mediagrab/main.py").read_text(encoding="utf-8")
    assert "from mediagrab import __version__" in source
    assert 'self.set_title(f"MediaGrab v{__version__}")' in source
    assert 'subtitle=f"MediaGrab v{__version__}"' in source
    assert 'subtitle=f"v{__version__}"' in source


def test_direct_browser_review_probes_size_without_a_detected_candidate_row() -> None:
    source = (ROOT / "app/mediagrab/main.py").read_text(encoding="utf-8")
    review = source.split("def _show_download_review(", 1)[1].split("def inspect_media_url(", 1)[0]
    assert "if expected_size is None and resolved_estimate is None:" in review
    assert "review_probe_task = create_download_task(" in review
    assert "size = review_probe_task.probe_size()" in review
    assert 'name="mediagrab-review-size-probe"' in review
    assert "file_size_row.set_subtitle(format_size(size))" in review


def test_download_rows_reserve_one_subtitle_line_at_every_window_width() -> None:
    source = (ROOT / "app/mediagrab/main.py").read_text(encoding="utf-8")
    row = source.split("class DownloadRow", 1)[1].split("class DetectedMediaRow", 1)[0]
    assert "self.set_subtitle_lines(1)" in row
    assert "self.set_subtitle_lines(2)" not in row
    narrow_layout = row.split("def set_narrow_layout", 1)[1].split("def start_timing", 1)[0]
    assert "self.set_subtitle_lines(1)" in narrow_layout
    assert "self.status_label.set_max_width_chars(7 if narrow else 12)" in narrow_layout


def test_closing_window_hides_it_without_stopping_background_downloads() -> None:
    source = (ROOT / "app/mediagrab/main.py").read_text(encoding="utf-8")
    close = source.split("def _on_close_request", 1)[1].split("class MediaGrabApplication", 1)[0]
    assert "self._active_downloads or self._pending_downloads" in close
    assert "self.set_visible(False)" in close
    assert "row.task.cancel()" not in close
    assert "self._shutdown_requested" not in close
    assert "window.stop_background_callbacks()" in source
    assert "for row in list(window._active_downloads):" in source


def test_reopening_background_downloads_reuses_the_hidden_main_window() -> None:
    source = (ROOT / "app/mediagrab/main.py").read_text(encoding="utf-8")
    helper = source.split("def _get_main_window", 1)[1].split("def _on_activate", 1)[0]
    assert "self.get_windows()" in helper
    assert "isinstance(window, MediaGrabWindow)" in helper
