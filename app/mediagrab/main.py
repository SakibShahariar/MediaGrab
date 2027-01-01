"""GTK4/libadwaita UI for MediaGrab's basic download workflow."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sys
import threading
import time
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable
from urllib.parse import urlparse

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, GObject, Gtk, Pango  # noqa: E402

from mediagrab import __version__
from mediagrab.downloader import (
    DownloadProgress,
    DownloadTask,
    filename_from_url,
    safe_output_filename,
)
from mediagrab.formatting import file_type_chip, file_type_label, format_eta, media_title_from_url
from mediagrab.media_inspector import (
    ManifestInspection, inspect_manifest, format_dash_representation_label,
    format_duration, format_size, combine_hls_size_estimate,
    hls_audio_choices,
)
from mediagrab.metadata import extract_thumbnail, probe_media
from mediagrab.capture import MediaKind, HLSVariant, classify_media, format_language_name
from mediagrab.categories import CATEGORIES, categorize_url
from mediagrab.task_factory import create_download_task
from mediagrab.task_manager import TaskManager
from mediagrab.transfer_bridge import TransferBridge
from mediagrab.queue_store import load_queue, save_queue
from mediagrab.history_store import append_history, make_history_entry, make_interrupted_history_entry, load_history, save_history, clear_history

from mediagrab.history_filter import matches_history_entry, load_history_filter_preferences, save_history_filter_preferences
from mediagrab.duplicate_detection import (
    has_pending_duplicate,
    find_completed_file_duplicates,
    deduplicate_duplicate_entries,
    describe_duplicate_entry,
    find_completed_url_duplicates,
    capture_replace_signature,
    replace_completed_download,
)
from mediagrab.duplicate_preferences import (
    load_remembered_duplicate_action,
    save_remembered_duplicate_action,
    clear_remembered_duplicate_action,
)
from mediagrab.media_stream import MediaStreamTask
from mediagrab.quality_preferences import load_preferred_video_height, preferred_quality_index, save_preferred_video_height
from mediagrab.settings_store import (
    ACCENTS, DENSITIES, export_settings, import_settings, load_settings,
    restore_settings_backup, save_settings,
)
from mediagrab.file_visibility import is_hidden_download

from mediagrab.schedule import is_due, next_occurrence, parse_schedule, restored_queue_state
from mediagrab.diagnostics import configure_logging, get_logger, log_event, read_diagnostics
from mediagrab.url_utils import is_valid_http_url, parse_mirrors, redact_url
from mediagrab.cli import HELP_TEXT, parse_command
from mediagrab.dbus_api import register_dbus_api
from mediagrab.extractors import (
    ExtractedMedia,
    discover_media_candidates,
    release_extractor_worker,
    reserve_extractor_worker,
)
from mediagrab.shortcuts import COMMAND_PALETTE_ACTIONS, SHORTCUTS
from mediagrab.i18n import _, setup_translations


_APPEARANCE_CSS = """
/* Use GTK/libadwaita theme tokens for every accent and surface. */
window.mg-compact row { min-height: 34px; padding-top: 2px; padding-bottom: 2px; }
window .mg-detected-media-row { min-height: 88px; }
window .mg-detected-media-row image { -gtk-icon-size: 48px; }
window .mg-review-hero { padding: 4px 2px 8px; }
window .mg-review-icon { min-width: 52px; min-height: 52px; padding: 10px; border-radius: 14px; background: alpha(currentColor, 0.07); }
window .mg-review-destination { padding: 12px; border-radius: 12px; }
window .mg-review-destination label.monospace { font-size: 0.9em; }
window .mg-activity-card { padding: 20px; }
window .mg-activity-card .title-1 { font-weight: 700; }
window .mg-compact-row { min-height: 80px; }
window .boxed-list row { min-height: 112px; padding: 8px 10px; }
window .boxed-list row .title { font-weight: 650; }
window .boxed-list row .subtitle { padding-top: 3px; }
window .boxed-list progressbar { min-width: 168px; min-height: 8px; }
window .mg-download-thumb { min-width: 64px; min-height: 64px; }
window .mg-download-speed { padding: 5px 9px; border-radius: 999px; background: alpha(currentColor, 0.08); font-weight: 600; }
window.mg-reduced-motion * { transition: 0s; }
"""

APP_ID = "io.github.SakibShahariar.MediaGrab"
MAX_CONCURRENT_DOWNLOADS = 3
QUEUE_PAGE_SIZE = 100

_QUEUE_ACTION_ICONS = (
    "media-playback-pause-symbolic",
    "media-playback-start-symbolic",
    "view-refresh-symbolic",
    "edit-clear-all-symbolic",
)
_CATEGORY_ICONS = {
    "Videos": "video-x-generic-symbolic",
    "Audio": "audio-x-generic-symbolic",
    "Subtitles": "accessories-text-editor-symbolic",
    "Streams": "network-workgroup-symbolic",
    "Files": "folder-symbolic",
}


def _download_status_group(row: DownloadRow) -> str:
    """Group a queue row into a library view."""
    state = row.status_label.get_text()
    if state == "Completed":
        return "Completed"
    if state in {"Failed", "Cancelled"}:
        return "Failed"
    if state == "Scheduled":
        return "Scheduled"
    if state in {"Paused", "Interrupted"}:
        return "Paused"
    if state == "Detected":
        return "Detected"
    return "Active"


def _rate_limit_bytes_per_second() -> int:
    """Return the saved download speed limit in bytes per second (0 = unlimited)."""
    return int(load_settings().get("download_rate_limit_kbps", 0)) * 1024


def _effective_rate_limit(per_download_kbps: int | None) -> int:
    """Prefer a per-download limit, falling back to the global preference."""
    if per_download_kbps is None:
        return _rate_limit_bytes_per_second()
    return max(0, per_download_kbps) * 1024


def _connections_per_download() -> int:
    return int(load_settings().get("connections_per_download", 4))


def _proxy_url() -> str | None:
    return str(load_settings().get("proxy_url", "")) or None


def state_dir() -> Path:
    configured = os.environ.get("XDG_STATE_HOME", "").strip()
    base = Path(configured) if configured else Path.home() / ".local" / "state"
    if not base.is_absolute():
        base = Path.home() / ".local" / "state"
    return base / "mediagrab"


def _browser_candidate_metadata(url: str) -> dict[str, object]:
    """Load validated poster metadata cached by the native browser bridge."""
    digest = hashlib.sha256(url.encode("utf-8")).hexdigest()
    directory = state_dir() / "thumbnails"
    image = directory / f"browser-{digest}.jpg"
    metadata_file = directory / f"browser-{digest}.json"
    metadata: dict[str, object] = {}
    if image.is_file():
        metadata["thumbnail_path"] = str(image)
    try:
        payload = json.loads(metadata_file.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        payload = {}
    if isinstance(payload, dict):
        duration = payload.get("duration_seconds")
        if isinstance(duration, (int, float)) and not isinstance(duration, bool) and 0 < duration <= 86_400:
            metadata["duration_seconds"] = float(duration)
        for key in ("width", "height"):
            value = payload.get(key)
            if isinstance(value, int) and not isinstance(value, bool) and 0 < value <= 20_000:
                metadata[key] = value
    return metadata


def _routing_rule(url: str) -> dict[str, object] | None:
    """Return the first enabled routing rule whose pattern matches the URL."""
    path = urlparse(url).path.lower().rsplit("/", 1)[-1]
    for rule in load_settings().get("routing_rules", []):
        if not rule.get("enabled"):
            continue
        pattern = str(rule.get("pattern", "")).lower()
        if not pattern:
            continue
        regex = __import__("re").compile("^" + __import__("re").escape(pattern).replace("\\*", ".*") + "$")
        if regex.search(path) or regex.search(url.lower()):
            return rule
    return None


def _effective_bindings() -> dict[str, str]:
    return dict(load_settings().get("key_bindings", SHORTCUTS))

_LOG = get_logger("application")
_DIAGNOSTIC_LEVELS = ("ERROR", "WARNING", "INFO", "DEBUG")


def format_bytes(value: float) -> str:
    units = ("B/s", "KB/s", "MB/s", "GB/s")
    amount = value
    for unit in units:
        if amount < 1024 or unit == units[-1]:
            return f"{amount:.1f} {unit}"
        amount /= 1024
    return f"{amount:.1f} GB/s"


def set_accessible_label(widget: Gtk.Widget, label: str) -> None:
    """Expose a concise name to assistive technology for icon-only controls."""
    widget.update_property([Gtk.AccessibleProperty.LABEL], [label])


def format_elapsed(seconds: float | None) -> str:
    """Format elapsed transfer time for queue and history metadata."""
    if seconds is None or not isinstance(seconds, (int, float)) or seconds < 0:
        return "Unavailable"
    total = int(seconds)
    hours, remainder = divmod(total, 3600)
    minutes, secs = divmod(remainder, 60)
    if hours:
        return f"{hours}h {minutes:02d}m {secs:02d}s"
    if minutes:
        return f"{minutes}m {secs:02d}s"
    return f"{secs}s"


def format_size(value: int) -> str:
    amount = float(value)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if amount < 1024 or unit == "TB":
            return f"{amount:.1f} {unit}"
        amount /= 1024
    return f"{amount:.1f} TB"



def _log_size_handoff(stage: str, **fields: object) -> None:
    """Write privacy-safe size-handoff diagnostics for troubleshooting."""
    try:
        path = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "mediagrab" / "size-handoff-debug.log"
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps({"stage": stage, **fields}, separators=(",", ":")) + "\n")
    except OSError:
        pass

class DownloadRow(Adw.ActionRow):
    """One queue item, including progress, cancellation, and retry controls."""

    def __init__(self, window: "MediaGrabWindow", url: str, task: DownloadTask, *, audio_url: str | None = None, subtitle_url: str | None = None, expected_checksum: str | None = None, replacement_target: str | None = None, replacement_signature: dict[str, int] | None = None, filename: str | None = None, expected_size: int | None = None, estimated_size: int | None = None, category: str | None = None, start_at: str | None = None, mirrors: list[str] | None = None, destination: str | None = None, speed_limit_kbps: int | None = None, task_id: str | None = None) -> None:
        parsed = urlparse(url)
        self.task_id = task_id if isinstance(task_id, str) and task_id else str(uuid.uuid4())
        self.filename = safe_output_filename(filename or media_title_from_url(url))
        title = self.filename
        self.start_at = start_at
        self.repeat = None
        self.destination_override = destination
        self.metadata: dict[str, object] = {}
        self.audio_only = bool(getattr(task, "audio_only", False))
        self.batch_id = getattr(task, "batch_id", None)
        self.mirrors = list(mirrors or [])
        self.mirror_index = 0
        self.resume_urls: list[str] = []
        self.speed_limit_kbps = speed_limit_kbps
        self.interrupted_recorded = False
        self.started_at_monotonic: float | None = None
        self._elapsed_source_id = 0
        self.elapsed_seconds = 0.0
        self.transferred_bytes = 0
        self._last_queue_checkpoint = 0.0
        self.expected_size: int | None = expected_size
        self.estimated_size: int | None = estimated_size
        self.category = category or categorize_url(url, is_stream_task=not isinstance(task, DownloadTask))
        self.file_type = file_type_label(url)
        self.is_stream_task = isinstance(task, MediaStreamTask)
        super().__init__(title=title, subtitle="Size unknown")
        self.set_title_lines(1)
        # Progress text changes frequently (size, ETA, elapsed time). Keep the
        # subtitle to one line so a longer value never changes the row height.
        self.set_subtitle_lines(1)
        self.set_hexpand(True)
        self.set_halign(Gtk.Align.FILL)
        self._progress_text = (
            format_size(expected_size) if expected_size is not None
            else "~" + format_size(estimated_size) if estimated_size is not None
            else "Size unknown"
        )
        if expected_size is not None or estimated_size is not None:
            self.set_subtitle(self._progress_text)
        self.window = window
        self.url = url
        self.audio_url = audio_url
        self.subtitle_url = subtitle_url
        self.expected_checksum = expected_checksum
        self.output_format = getattr(task, "output_format", None)
        self.dash_video_stream_index = getattr(task, "dash_video_stream_index", None)
        self.replacement_target = replacement_target
        self.replacement_signature = replacement_signature
        self.task = task
        self.source_page_url = getattr(task, "source_page_url", None)
        self.output_path: Path | None = None
        self.error_detail: str | None = None
        self.remove_after_cancel = False
        self.delete_after_cancel = False
        self.is_active = False
        self.speed_bps = 0.0
        self.average_speed_bps = 0.0
        self._source_url = redact_url(url)
        self._search_text = f"{title} {url}".casefold()
        self.set_activatable(True)
        self.connect("activated", lambda *_row: self.window.show_download_details(self))
        self.leading_icon = Gtk.Image.new_from_icon_name("folder-download-symbolic")
        self.leading_icon.set_pixel_size(56)
        self.leading_icon.set_size_request(64, 64)
        self.leading_icon.add_css_class("mg-download-thumb")
        self.add_prefix(self.leading_icon)

        self.type_chip = Gtk.Label(label=f"[{file_type_chip(url)}]")
        self.type_chip.add_css_class("dim-label")
        set_accessible_label(self.type_chip, f"File type: {file_type_chip(url)}")
        self.type_chip.set_visible(not self.is_stream_task)
        self.add_suffix(self.type_chip)

        self.status_label = Gtk.Label(label="Queued")
        self.status_label.set_width_chars(12)
        self.status_label.set_max_width_chars(12)
        self.status_label.set_ellipsize(Pango.EllipsizeMode.END)
        self.status_label.set_xalign(1)
        self.status_label.add_css_class("mg-download-speed")
        self.status_label.set_valign(Gtk.Align.CENTER)
        self.add_suffix(self.status_label)

        self.progress = Gtk.ProgressBar()
        set_accessible_label(self.progress, "Download progress")
        self.progress.set_valign(Gtk.Align.CENTER)
        self.progress.set_size_request(168, -1)
        self.progress.add_css_class("mg-download-progress")
        self.add_suffix(self.progress)

        self.more_button = Gtk.Button.new_from_icon_name("view-more-symbolic")
        self.more_button.add_css_class("flat")
        self.more_button.set_tooltip_text("More actions")
        set_accessible_label(self.more_button, f"More actions for {title}")
        self.more_button.connect("clicked", self._on_more_clicked)
        self.add_suffix(self.more_button)

        # Keep queue rows visually quiet; all per-item operations live in a
        # native context menu, available by right-click, long-press, or keyboard.
        self.retry_button = Gtk.Button.new_from_icon_name("view-refresh-symbolic")
        set_accessible_label(self.retry_button, "Retry or resume download")
        self.retry_button.connect("clicked", self._on_retry)
        self.candidate_action_button = Gtk.Button(label="Download")
        self.candidate_action_button.add_css_class("suggested-action")
        set_accessible_label(self.candidate_action_button, "Download detected media")
        self.candidate_action_button.connect("clicked", self._on_candidate_action)
        self.dismiss_candidate_button = Gtk.Button.new_from_icon_name("user-trash-symbolic")
        set_accessible_label(self.dismiss_candidate_button, "Dismiss detected media")
        self.dismiss_candidate_button.connect("clicked", self._on_dismiss_candidate)
        self.add_suffix(self.candidate_action_button)
        # This action is only for detected candidates. Ordinary queue rows
        # must never briefly expose it while they are queued or downloading.
        self.candidate_action_button.set_visible(False)
        self.dismiss_candidate_button.set_visible(False)
        self.pause_button = Gtk.Button.new_from_icon_name("media-playback-pause-symbolic")
        self.pause_button.add_css_class("flat")
        self.pause_button.set_tooltip_text("Pause download")
        set_accessible_label(self.pause_button, "Pause direct download")
        self.pause_button.connect("clicked", self._on_pause)
        self.add_suffix(self.pause_button)
        self.pause_button.set_visible(False)
        self.cancel_button = Gtk.Button.new_from_icon_name("process-stop-symbolic")
        set_accessible_label(self.cancel_button, "Cancel download")
        self.cancel_button.connect("clicked", self._on_cancel)
        self.remove_button = Gtk.Button.new_from_icon_name("user-trash-symbolic")
        set_accessible_label(self.remove_button, "Choose how to remove this download")
        self.remove_button.connect("clicked", self._on_remove)
        # Legacy button objects remain non-rendered for compatibility with
        # accessibility helpers; the row exposes actions only through its menu.

        self._context_actions = Gio.SimpleActionGroup()
        for name, callback in (
            ("pause", self._context_pause),
            ("resume", self._context_resume),
            ("retry", self._context_retry),
            ("cancel", self._context_cancel),
            ("remove", self._context_remove),
            ("delete", self._context_delete),
            ("open", self._context_open),
            ("folder", self._context_open_folder),
            ("dismiss", self._context_dismiss),
        ):
            action = Gio.SimpleAction.new(name, None)
            action.connect("activate", callback)
            self._context_actions.add_action(action)
        self.insert_action_group("download", self._context_actions)
        self._context_menu = Gtk.PopoverMenu.new_from_model(None)
        self._context_menu.set_has_arrow(True)
        # Anchor the popover to the actual overflow control. Parenting it to
        # the full ActionRow and calculating a synthetic row-wide coordinate
        # can detach it from the trigger in GTK's constrained popover layout.
        self._context_menu.set_parent(self.more_button)
        self._context_menu.set_position(Gtk.PositionType.BOTTOM)
        self._context_click = Gtk.GestureClick()
        self._context_click.set_button(3)
        self._context_click.connect("pressed", self._on_context_pressed)
        self.add_controller(self._context_click)
        self._context_long_press = Gtk.GestureLongPress()
        self._context_long_press.connect("pressed", self._on_context_long_press)
        self.add_controller(self._context_long_press)
        self._context_key = Gtk.EventControllerKey()
        self._context_key.connect("key-pressed", self._on_context_key_pressed)
        self.add_controller(self._context_key)
        self.set_narrow_layout(window._narrow_layout)

    def _on_more_clicked(self, _button: Gtk.Button) -> None:
        """Expose the row's context actions through a discoverable button."""
        self._show_context_menu()

    def _on_context_pressed(self, _gesture: Gtk.GestureClick, _presses: int, x: float, y: float) -> None:
        self._show_context_menu()

    def _on_context_long_press(self, _gesture: Gtk.GestureLongPress, _x: float, _y: float) -> None:
        self._show_context_menu()

    def _on_context_key_pressed(self, _controller: Gtk.EventControllerKey, keyval: int, _keycode: int, state: Gdk.ModifierType) -> bool:
        is_menu_key = keyval == Gdk.KEY_Menu
        is_shift_f10 = keyval == Gdk.KEY_F10 and bool(state & Gdk.ModifierType.SHIFT_MASK)
        if is_menu_key or is_shift_f10:
            self._show_context_menu()
            return True
        return False

    def _show_context_menu(self) -> None:
        state = self.status_label.get_text()
        menu = Gio.Menu()
        if state == "Detected":
            menu.append("Download", "download.retry")
            menu.append("Dismiss", "download.dismiss")
        elif state == "Finalizing…":
            menu.append("Remove from queue…", "download.remove")
        elif state in {"Downloading", "Starting…"} or self in self.window._active_downloads:
            if isinstance(self.task, DownloadTask):
                menu.append("Pause", "download.pause")
            menu.append("Cancel", "download.cancel")
            menu.append("Remove from queue…", "download.remove")
        elif state in {"Queued", "Waiting for a network connection"} or self in self.window._pending_downloads:
            menu.append("Cancel", "download.cancel")
            menu.append("Remove from queue…", "download.remove")
        elif state == "Scheduled":
            # A scheduled item must wait for its due time; it is not resumable.
            menu.append("Cancel", "download.cancel")
            menu.append("Remove from queue…", "download.remove")
        elif state in {"Paused", "Interrupted", "Cancelled"}:
            menu.append("Resume", "download.resume")
            menu.append("Remove from queue…", "download.remove")
        elif state == "Failed":
            menu.append("Retry", "download.retry")
            menu.append("Remove from queue…", "download.remove")
        elif state == "Completed":
            if self.output_path and self.output_path.is_file():
                menu.append("Open", "download.open")
                menu.append("Open containing folder", "download.folder")
                menu.append("Delete downloaded file…", "download.delete")
            menu.append("Remove from history", "download.remove")
        else:
            menu.append("Remove from queue…", "download.remove")
        self._context_menu.set_menu_model(menu)

        # Gtk.Popover now uses the overflow button as its anchor, so GTK
        # can constrain it to the window and flip it vertically as needed.
        self._context_menu.set_position(Gtk.PositionType.BOTTOM)
        self._context_menu.popup()

    def _context_pause(self, *_args: object) -> None:
        self.window.pause_download(self)

    def _context_resume(self, *_args: object) -> None:
        self.window.retry_download(self)

    def _context_retry(self, *_args: object) -> None:
        self.window.retry_download(self)

    def _context_cancel(self, *_args: object) -> None:
        self.window.cancel_download(self)

    def _context_remove(self, *_args: object) -> None:
        if self.status_label.get_text() == "Completed":
            self.window.remove_from_history(self)
        else:
            self.window.show_remove_options(self)

    def _context_delete(self, *_args: object) -> None:
        self.window.show_remove_options(self)

    def _context_open(self, *_args: object) -> None:
        if self.output_path and self.output_path.is_file():
            Gio.AppInfo.launch_default_for_uri(self.output_path.as_uri(), None)

    def _context_open_folder(self, *_args: object) -> None:
        if self.output_path and self.output_path.exists():
            Gio.AppInfo.launch_default_for_uri(self.output_path.parent.as_uri(), None)

    def _context_dismiss(self, *_args: object) -> None:
        self.window.dismiss_candidate(self)

    def set_narrow_layout(self, narrow: bool) -> None:
        """Reduce secondary row chrome before the queue becomes horizontally cramped."""
        self.type_chip.set_visible(not narrow and not self.is_stream_task)
        self.status_label.set_width_chars(7 if narrow else 12)
        self.status_label.set_max_width_chars(7 if narrow else 12)
        self.progress.set_size_request(72 if narrow else 144, -1)
        # Keep the subtitle focused on transfer progress; protocol details
        # belong in the download details view, not the primary queue row.
        self.set_subtitle_lines(1)
        if narrow:
            self.add_css_class("mg-compact-row")
        else:
            self.remove_css_class("mg-compact-row")

    def start_timing(self) -> None:
        """Start (or resume refreshing) the row's cumulative elapsed timer."""
        if self.started_at_monotonic is None:
            self.started_at_monotonic = time.monotonic()
        if not self._elapsed_source_id:
            self._elapsed_source_id = GLib.timeout_add_seconds(1, self._refresh_elapsed)
        self._refresh_elapsed()

    def _elapsed_now(self) -> float:
        if self.started_at_monotonic is None:
            return self.elapsed_seconds
        return max(self.elapsed_seconds, time.monotonic() - self.started_at_monotonic)

    def _refresh_elapsed(self) -> bool:
        self.elapsed_seconds = self._elapsed_now()
        if self.is_active:
            suffix = f"Elapsed {format_elapsed(self.elapsed_seconds)}"
            self.set_subtitle(f"{self._progress_text} · {suffix}" if self._progress_text else suffix)
        return bool(self.is_active)

    def stop_timing(self) -> None:
        self.elapsed_seconds = self._elapsed_now()
        if self._elapsed_source_id:
            GLib.source_remove(self._elapsed_source_id)
            self._elapsed_source_id = 0

    def has_mirror(self) -> bool:
        return self.mirror_index < len(self.mirrors)

    def use_next_mirror(self) -> str | None:
        if not self.has_mirror():
            return None
        url = self.mirrors[self.mirror_index]
        self.mirror_index += 1
        # Remember the previous source so its validated partial can be reused
        # on the mirror when the mirror confirms the offset with If-Range.
        self.resume_urls.append(self.url)
        self.url = url
        self._source_url = redact_url(url)
        return url

    def _on_retry(self, _button: Gtk.Button) -> None:
        self.window.retry_download(self)

    def _on_candidate_action(self, _button: Gtk.Button) -> None:
        # Every detected candidate uses the same explicit review step as a
        # manually added URL. Keep the already-resolved stream/format choice.
        self.window._show_download_review(
            self.url,
            filename=self.filename,
            expected_checksum=self.expected_checksum,
            start_at=self.start_at,
            mirrors=self.mirrors,
            destination=self.destination_override,
            repeat=self.repeat,
            speed_limit_kbps=self.speed_limit_kbps,
            audio_url=self.audio_url,
            output_format=self.output_format,
            expected_size=self.expected_size,
            estimated_size=self.estimated_size,
            candidate_row=self,
            source_page_url=getattr(self, "source_page_url", None),
        )

    def _on_dismiss_candidate(self, _button: Gtk.Button) -> None:
        self.window.dismiss_candidate(self)

    def prepare_retry(self, task: DownloadTask) -> None:
        self.task = task
        self.error_detail = None
        self.remove_after_cancel = False
        self.delete_after_cancel = False
        self.remove_button.set_sensitive(True)
        self.status_label.set_text("Queued")
        self.progress.set_fraction(0)
        self.progress.set_text(None)
        self.cancel_button.set_sensitive(True)
        self.cancel_button.set_visible(True)
        self.pause_button.set_visible(False)
        self.pause_button.set_sensitive(True)
        self.set_pause_presentation(False)
        self.retry_button.set_visible(False)
        self.candidate_action_button.set_visible(False)
        self.dismiss_candidate_button.set_visible(False)
        self.progress.set_visible(True)
        self._progress_text = (
            "~" + format_size(self.estimated_size)
            if self.estimated_size is not None else "Size unknown"
        )
        self.set_subtitle(self._progress_text)

    def _on_cancel(self, _button: Gtk.Button) -> None:
        self.window.cancel_download(self)

    def _on_remove(self, _button: Gtk.Button) -> None:
        self.window.show_remove_options(self)

    def _on_pause(self, _button: Gtk.Button) -> None:
        if self.status_label.get_text() in {"Paused", "Interrupted"}:
            self.window.retry_download(self)
        else:
            self.window.pause_download(self)

    def set_pause_presentation(self, paused: bool) -> None:
        self.pause_button.set_icon_name(
            "media-playback-start-symbolic" if paused
            else "media-playback-pause-symbolic"
        )
        action = "Resume" if paused else "Pause"
        self.pause_button.set_tooltip_text(f"{action} download")
        set_accessible_label(self.pause_button, f"{action} download")

    def set_thumbnail(self) -> None:
        """Use a cached browser poster when one is available and readable."""
        thumbnail = self.metadata.get("thumbnail_path")
        if isinstance(thumbnail, str) and Path(thumbnail).is_file():
            try:
                self.leading_icon.set_from_file(thumbnail)
                self.leading_icon.set_pixel_size(64)
                set_accessible_label(self.leading_icon, "Media thumbnail")
            except (GLib.Error, TypeError):
                self.leading_icon.set_from_icon_name("video-x-generic-symbolic")
                self.leading_icon.set_pixel_size(36)

    def set_expected_size(self, size: int) -> None:
        """Display a verified HTTP total while the task is queued."""
        if size < 0:
            return
        self.expected_size = size
        self.estimated_size = None
        if not self.is_active:
            self._progress_text = format_size(size)
            self.set_subtitle(self._progress_text)

    def update_progress(self, progress: DownloadProgress) -> None:
        self.transferred_bytes = max(self.transferred_bytes, progress.received)
        checkpoint_now = time.monotonic()
        if checkpoint_now - self._last_queue_checkpoint >= 5.0:
            self._last_queue_checkpoint = checkpoint_now
            # Persist a bounded checkpoint rather than writing SQLite for every
            # network chunk. The queue JSON and ledger advance together.
            self.window._persist_queue()
        reported_total = progress.total if progress.total and progress.total > 0 else None
        estimated_total = reported_total is None and self.expected_size is None and self.estimated_size is not None
        total = reported_total or self.expected_size or self.estimated_size
        if total and total > 0:
            if reported_total is not None:
                self.expected_size = reported_total
                self.estimated_size = None
            fraction = min(progress.received / total, 1.0)
            self.progress.set_fraction(fraction)
            self.progress.set_show_text(True)
            self.progress.set_text(f"{fraction:.0%}")
            size_text = f"{format_size(progress.received)} / {'~' if estimated_total else ''}{format_size(total)}"
            remaining = total - progress.received
            eta = format_eta(remaining / progress.bytes_per_second) if progress.bytes_per_second > 0 and remaining > 0 else None
            if eta:
                size_text = f"{size_text} · {eta}"
        else:
            self.progress.set_show_text(False)
            self.progress.pulse()
            size_text = f"{format_size(progress.received)} received"

        if progress.state == "completed":
            self.status_label.set_text("Finalizing…")
            self.cancel_button.set_visible(False)
            self.pause_button.set_visible(False)
            self.speed_bps = 0.0
        elif self.is_active:
            self.status_label.set_text(format_bytes(progress.bytes_per_second))
            self.speed_bps = progress.bytes_per_second
            self.pause_button.set_visible(isinstance(self.task, DownloadTask))
            self.set_pause_presentation(False)
        self.window._update_summary()
        self._progress_text = size_text
        self.elapsed_seconds = self._elapsed_now()
        # During an active transfer, show elapsed time but never average speed.
        # Live current speed remains in the status column.
        self.set_subtitle(
            f"{self._progress_text} · Elapsed {format_elapsed(self.elapsed_seconds)}"
        )

    def finish(self, state: str, message: str | None = None) -> None:
        self.stop_timing()
        self.speed_bps = 0.0
        self.error_detail = message if state == "Failed" and message else None
        self.status_label.set_text(state)
        self.cancel_button.set_sensitive(False)
        self.cancel_button.set_visible(False)
        self.remove_button.set_sensitive(True)
        self.pause_button.set_sensitive(True)
        paused = state in {"Paused", "Interrupted"}
        self.pause_button.set_visible(paused and isinstance(self.task, DownloadTask))
        self.set_pause_presentation(paused)
        is_candidate = state == "Detected"
        is_scheduled = state == "Scheduled"
        self.retry_button.set_visible(False)
        self.candidate_action_button.set_visible(is_candidate)
        self.dismiss_candidate_button.set_visible(False)
        self.remove_button.set_visible(False)
        self.progress.set_visible(not is_candidate and not is_scheduled)
        if is_scheduled:
            self.progress.set_fraction(0)
            self.progress.set_text(None)
        if is_candidate:
            self.candidate_action_button.set_tooltip_text("Download this detected option")
        if is_scheduled:
            self.set_subtitle(f"Next run: {self.start_at}" if self.start_at else self._progress_text)
        elif state == "Failed" and message:
            self.set_subtitle(f"{message} · Elapsed {format_elapsed(self.elapsed_seconds)}")
        elif state in {"Cancelled", "Interrupted", "Paused"}:
            self.set_subtitle(f"Partial data may remain in Downloads · Elapsed {format_elapsed(self.elapsed_seconds)}")
        elif state == "Completed":
            actual_size = None
            if self.output_path is not None:
                try:
                    if self.output_path.is_file():
                        actual_size = self.output_path.stat().st_size
                except OSError:
                    actual_size = None
            size_text = format_size(actual_size) if actual_size is not None else "Size unavailable"
            measured_bytes = actual_size if actual_size is not None else self.transferred_bytes
            self.average_speed_bps = (
                measured_bytes / self.elapsed_seconds
                if self.elapsed_seconds > 0 and measured_bytes > 0 else 0.0
            )
            average_text = (
                f"Average {format_bytes(self.average_speed_bps)}"
                if self.average_speed_bps > 0 else "Average speed unavailable"
            )
            self.set_subtitle(
                f"{size_text} · {average_text} · Completed in {format_elapsed(self.elapsed_seconds)}"
            )
        self.window._update_summary()


class DetectedMediaRow(DownloadRow):
    """A manually selectable media candidate, separate from transfer queue rows."""

    def set_detected_presentation(
        self, media_kind: str, detail: str | None = None, *,
        format_label: str | None = None,
    ) -> None:
        presentation = {
            "video": ("video-x-generic-symbolic", "VIDEO"),
            "audio": ("audio-x-generic-symbolic", "AUDIO"),
            "subtitles": ("text-x-generic-symbolic", "SUBTITLE"),
            "file": ("text-x-generic-symbolic", "FILE"),
        }
        icon_name, chip = presentation.get(media_kind, presentation["file"])
        self.leading_icon.set_from_icon_name(icon_name)
        self.leading_icon.set_pixel_size(36)
        if media_kind == "video":
            self.set_thumbnail()
        self.add_css_class("mg-detected-media-row")
        visible_chip = format_label.upper() if format_label else chip
        self.type_chip.set_text(f"[{visible_chip}]")
        accessible_kind = (
            f"{format_label.upper()} {chip.lower()}" if format_label else chip.lower()
        )
        set_accessible_label(self.type_chip, f"Media type: {accessible_kind}")
        details = [detail] if detail else []
        width, height = self.metadata.get("width"), self.metadata.get("height")
        if isinstance(width, int) and isinstance(height, int):
            details.append(f"{width}×{height}")
        duration = self.metadata.get("duration_seconds")
        if isinstance(duration, (int, float)) and duration > 0:
            duration_label = format_duration(float(duration))
            if not any(duration_label in item for item in details):
                details.append(f"Duration {duration_label}")
        if details:
            self._progress_text = " · ".join(details)
            self.set_subtitle(self._progress_text)


class MediaGrabWindow(Adw.ApplicationWindow):
    """Main download window, laid out with Adwaita's toolbar and breakpoint APIs."""

    content_margin = GObject.Property(type=int, default=24)

    def __init__(self, **kwargs: object) -> None:
        super().__init__(**kwargs)
        log_event(_LOG, "window_created", pid=os.getpid(), ppid=os.getppid())
        self.set_title(f"MediaGrab v{__version__}")
        self.set_default_size(1100, 720)
        # Session restore can remember a tiny geometry; keep the shell usable.
        self.set_size_request(560, 480)
        self._rows: list[DownloadRow] = []
        self._task_manager: TaskManager | None = None
        self._shutdown_requested = False
        self._clipboard_source_id = 0
        self._schedule_source_id = 0
        self._network_monitor = None
        self._network_changed_handler_id = 0
        self._narrow_layout = False
        self.batches: dict[str, list[DownloadRow]] = {}
        self._next_repeat: str | None = None
        self._pending_downloads: list[DownloadRow] = []
        self._active_downloads: set[DownloadRow] = set()
        self._service_bridge: TransferBridge | None = None
        self._service_connected = False
        self._service_rows: set[str] = set()
        self._service_submitting: set[str] = set()
        self._interruption_history_attempted: set[str] = set()
        self.connect("close-request", self._on_close_request)
        self.connect("notify::visible", self._on_visibility_changed)
        settings = load_settings()
        self.download_directory = Path(settings["download_directory"])
        self.hidden_file_types = set(settings.get("hidden_file_types", ("documents",)))
        self.max_concurrent_downloads = int(settings["max_concurrent_downloads"])
        self.notifications_enabled = bool(settings["notifications_enabled"])
        self.network_aware = bool(settings.get("network_aware", False))
        self.mini_window = bool(settings.get("mini_window", False))
        self.monitor_clipboard = bool(settings.get("monitor_clipboard", False))
        self._last_clipboard_url: str | None = None
        provider = Gtk.CssProvider()
        provider.load_from_data(_APPEARANCE_CSS.encode("utf-8"))
        display = Gdk.Display.get_default()
        if display is not None:
            Gtk.StyleContext.add_provider_for_display(
                display, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
            )
        self._apply_appearance(settings)
        self._clipboard_source_id = GLib.timeout_add_seconds(2, self._check_clipboard_link)
        self._network_monitor = Gio.NetworkMonitor.get_default()
        if self._network_monitor is not None:
            self._network_changed_handler_id = self._network_monitor.connect(
                "network-changed", self._on_network_changed
            )

        # A persistent library/category sidebar plus a content sheet, matching
        # the layout used by modern download managers (Prism, Motrix, FDM).
        self._sidebar_toggle_buttons: list[Gtk.Button] = []
        split = Adw.OverlaySplitView()
        split.set_min_sidebar_width(200)
        split.set_max_sidebar_width(240)
        split.set_sidebar_width_fraction(0.22)
        self._split_view = split
        split.connect("notify::collapsed", self._on_sidebar_visibility_changed)
        split.connect("notify::show-sidebar", self._on_sidebar_visibility_changed)
        self.set_content(split)

        sidebar_page = Adw.NavigationPage(title="MediaGrab")
        sidebar_page.set_child(self._build_sidebar())
        split.set_sidebar(sidebar_page)

        view = Adw.ToolbarView()
        content_page = Adw.NavigationPage(title="Downloads")
        content_page.set_child(view)
        split.set_content(content_page)
        self._apply_window_mode()

        header = Adw.HeaderBar()
        header.set_title_widget(Adw.WindowTitle(title=_("Downloads"), subtitle=f"MediaGrab v{__version__}"))

        sidebar_toggle = self._create_sidebar_toggle("content")
        header.pack_start(sidebar_toggle)

        # One primary action: every secondary action lives in the sidebar.
        add_button = Gtk.Button(label=_("Add URL"))
        add_button.set_icon_name("list-add-symbolic")
        add_button.set_tooltip_text("Add a download URL (Ctrl+N)")
        set_accessible_label(add_button, "Add a download URL")
        add_button.add_css_class("suggested-action")
        add_button.connect("clicked", self._on_add_clicked)
        header.pack_end(add_button)

        # Keep search available without permanently consuming header width.
        self.search_entry = Gtk.SearchEntry()
        set_accessible_label(self.search_entry, "Search downloads")
        self.search_entry.set_placeholder_text("Search downloads")
        self.search_entry.set_tooltip_text("Search by filename or source URL (Ctrl+F)")
        self.search_entry.set_width_chars(26)
        self.search_entry.connect("search-changed", self._on_search_changed)
        self.search_popover = Gtk.Popover()
        self.search_popover.set_child(self.search_entry)

        self.search_button = Gtk.MenuButton.new()
        self.search_button.set_icon_name("system-search-symbolic")
        self.search_button.set_popover(self.search_popover)
        self.search_button.set_tooltip_text("Search downloads (Ctrl+F)")
        set_accessible_label(self.search_button, "Search downloads")
        header.pack_end(self.search_button)
        view.add_top_bar(header)

        self.command_palette = Gtk.Popover()
        self.command_palette.set_position(Gtk.PositionType.BOTTOM)
        palette_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        for label, action_name in COMMAND_PALETTE_ACTIONS:
            command_button = Gtk.Button(label=label)
            command_button.set_halign(Gtk.Align.FILL)
            command_button.connect("clicked", self._run_palette_action, action_name)
            palette_box.append(command_button)
        self.command_palette.set_child(palette_box)
        self.command_palette.set_parent(self.search_entry)

        # Dropping a browser link (or any HTTP(S) text) onto the window adds
        # it to the queue, like other modern download managers.
        drop_target = Gtk.DropTarget.new(GObject.TYPE_STRING, Gdk.DragAction.COPY)
        drop_target.connect("drop", self._on_link_dropped)
        self.add_controller(drop_target)

        self.toast_overlay = Adw.ToastOverlay()
        view.set_content(self.toast_overlay)

        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        self._content_box = content
        content.set_margin_top(12)
        content.set_margin_bottom(12)
        content.set_margin_start(self.content_margin)
        content.set_margin_end(self.content_margin)
        self.connect("notify::content-margin", self._on_content_margin_changed)
        self._schedule_source_id = GLib.timeout_add_seconds(1, self._check_scheduled)
        self.toast_overlay.set_child(content)

        # Theme-native activity dashboard: hierarchy comes from Adwaita
        # typography and the system accent, never fixed palette values.
        self.activity_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        self.activity_card.add_css_class("card")
        self.activity_card.add_css_class("mg-activity-card")
        self.activity_card.set_margin_bottom(4)

        activity_top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=16)
        activity_top.set_valign(Gtk.Align.CENTER)
        speed_column = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        speed_caption = Gtk.Label(label=_("Live download speed"))
        speed_caption.add_css_class("dim-label")
        speed_caption.set_xalign(0)
        self.activity_speed_label = Gtk.Label(label="0 B/s")
        self.activity_speed_label.add_css_class("title-1")
        self.activity_speed_label.add_css_class("numeric")
        self.activity_speed_label.set_xalign(0)
        self.activity_speed_label.set_size_request(124, -1)
        self.activity_speed_label.set_ellipsize(Pango.EllipsizeMode.END)
        set_accessible_label(self.activity_speed_label, "Combined live download speed")
        speed_column.append(speed_caption)
        speed_column.append(self.activity_speed_label)
        activity_top.append(speed_column)

        self.speed_graph = Gtk.DrawingArea()
        self.speed_graph.set_content_height(54)
        self.speed_graph.set_content_width(180)
        self.speed_graph.set_hexpand(True)
        set_accessible_label(self.speed_graph, "Download speed history")
        self.speed_graph.set_draw_func(self._draw_speed_graph)
        activity_top.append(self.speed_graph)
        self.activity_card.append(activity_top)

        activity_stats = Gtk.Grid()
        activity_stats.set_column_spacing(18)
        activity_stats.set_row_spacing(2)
        activity_stats.set_column_homogeneous(True)
        self.activity_stat_values: dict[str, Gtk.Label] = {}
        self.activity_stat_captions: dict[str, Gtk.Label] = {}
        for column, (key, caption) in enumerate((
            ("active", _("Active")),
            ("queued", _("Queued")),
            ("remaining", _("Remaining")),
            ("eta", _("Estimated time")),
        )):
            value = Gtk.Label(label="0")
            value.add_css_class("title-3")
            value.add_css_class("numeric")
            value.set_xalign(0)
            value.set_size_request(104, -1)
            value.set_ellipsize(Pango.EllipsizeMode.END)
            detail = Gtk.Label(label=caption)
            detail.add_css_class("dim-label")
            detail.set_xalign(0)
            activity_stats.attach(value, column, 0, 1, 1)
            activity_stats.attach(detail, column, 1, 1, 1)
            self.activity_stat_values[key] = value
            self.activity_stat_captions[key] = detail
        self.activity_card.append(activity_stats)
        self.activity_card.set_visible(False)
        content.append(self.activity_card)

        # Queue toolbar: a single row of contextual bulk actions. It only
        # appears when there is a queue, and each action is enabled only when
        # it can actually do something.
        queue_toolbar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        queue_toolbar.set_margin_bottom(4)
        self._queue_toolbar = queue_toolbar
        self._queue_action_buttons: dict[str, Gtk.Button] = {}

        self.count_label = Gtk.Label(label="0 items")
        self.count_label.add_css_class("dim-label")
        queue_toolbar.append(self.count_label)

        queue_actions = (
            ("Pause all", lambda *_: self.pause_all_downloads()),
            ("Resume all", lambda *_: self.resume_all_downloads()),
            ("Retry failed", lambda *_: self.retry_failed_downloads()),
            ("Clear completed", self._on_clear_completed),
        )
        for (label, handler), icon in zip(queue_actions, _QUEUE_ACTION_ICONS):
            # Icon-only with an explicit accessible name, like a modern
            # toolbar; this keeps the queue usable in narrow windows.
            button = Gtk.Button.new_from_icon_name(icon)
            button.add_css_class("flat")
            accessible_label = "Pause active direct downloads" if label == "Pause all" else label
            tooltip = (
                "Pause active direct downloads; FFmpeg stream downloads cannot be paused."
                if label == "Pause all" else label
            )
            set_accessible_label(button, accessible_label)
            button.set_tooltip_text(tooltip)
            button.connect("clicked", handler)
            self._queue_action_buttons[label] = button
            queue_toolbar.append(button)
        queue_toolbar.set_visible(False)
        content.append(queue_toolbar)

        self.list_box = Gtk.ListBox()
        self.list_box.set_selection_mode(Gtk.SelectionMode.NONE)
        self.list_box.add_css_class("boxed-list")
        self.list_box.set_placeholder(self._make_empty_state())

        scroller = Gtk.ScrolledWindow()
        scroller.set_vexpand(True)
        scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroller.set_child(self.list_box)
        content.append(scroller)

        self.visible_limit = QUEUE_PAGE_SIZE
        self.show_more_button = Gtk.Button(label="Show more")
        set_accessible_label(self.show_more_button, "Show more downloads")
        self.show_more_button.connect("clicked", self._on_show_more)
        self.show_more_button.set_visible(False)
        content.append(self.show_more_button)

        footer = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        footer.set_margin_top(6)
        footer.set_margin_bottom(6)
        footer.set_margin_start(self.content_margin)
        footer.set_margin_end(self.content_margin)
        self._footer_box = footer
        footer.set_visible(False)
        self.summary_label = Gtk.Label(label="")
        set_accessible_label(self.summary_label, "Download activity summary")
        self.summary_label.add_css_class("dim-label")
        self.summary_label.set_hexpand(True)
        self.summary_label.set_xalign(1)
        self.summary_label.set_visible(False)
        footer.append(self.summary_label)

        self.batch_label = Gtk.Label(label="")
        set_accessible_label(self.batch_label, "Batch progress")
        self.batch_label.add_css_class("dim-label")
        self.batch_label.set_visible(False)
        footer.append(self.batch_label)

        self.speed_history: list[float] = []
        self.speed_graph.set_visible(False)
        # Connect after the responsive controls exist; mini-window mode is
        # applied earlier during construction.
        split.connect("notify::collapsed", self._on_split_collapsed)
        self._set_narrow_layout(split.get_collapsed())
        view.add_bottom_bar(footer)

        # Collapse the sidebar on narrower windows instead of squeezing the
        # queue into an unreadable column.
        narrow = Adw.Breakpoint.new(Adw.BreakpointCondition.parse("max-width: 760px"))
        narrow.add_setter(self, "content-margin", 8)
        narrow.add_setter(split, "collapsed", True)
        # Keep the queue visible and let the sidebar open as an overlay above it.
        narrow.add_setter(split, "show-sidebar", False)
        self.add_breakpoint(narrow)
        self._restore_queue()
        log_event(_LOG, "window_queue_restored", pid=os.getpid(), rows=len(self._rows), active=len(self._active_downloads), pending=len(self._pending_downloads))
        self._service_bridge = TransferBridge(
            GLib.idle_add,
            self._on_service_snapshot,
            self._on_service_connection,
        )
        self._service_bridge.start()

    def stop_background_callbacks(self) -> None:
        """Disconnect recurring sources before the application shuts down."""
        if self._shutdown_requested:
            return
        self._shutdown_requested = True
        for attribute in ("_clipboard_source_id", "_schedule_source_id"):
            source_id = getattr(self, attribute, 0)
            if source_id:
                GLib.source_remove(source_id)
                setattr(self, attribute, 0)
        if self._network_monitor is not None and self._network_changed_handler_id:
            try:
                self._network_monitor.disconnect(self._network_changed_handler_id)
            except (TypeError, RuntimeError):
                pass
            self._network_changed_handler_id = 0
        if self._service_bridge is not None:
            self._service_bridge.stop()

    def _check_scheduled(self) -> bool:
        if self._shutdown_requested:
            return GLib.SOURCE_REMOVE
        for row in list(self._rows):
            if row.status_label.get_text() == "Scheduled" and row.start_at and is_due(row.start_at):
                self.retry_download(row)
        return True

    def _create_sidebar_toggle(self, location: str) -> Gtk.Button:
        """Create a toggle; only the button on the currently visible page is shown."""
        button = Gtk.Button.new_from_icon_name("sidebar-show-symbolic")
        button.add_css_class("flat")
        button.connect("clicked", self._toggle_sidebar)
        self._sidebar_toggle_buttons.append(button)
        if location == "sidebar":
            self._sidebar_header_toggle = button
        else:
            self._content_header_toggle = button
        self._update_sidebar_toggle(button)
        return button

    def _update_sidebar_toggle(self, button: Gtk.Button) -> None:
        split = self._split_view
        sidebar_visible = split.get_show_sidebar()
        action = _("Hide sidebar") if sidebar_visible else _("Show sidebar")
        # Upstream icon themes ship only sidebar-show-symbolic (there is no
        # hide counterpart); the label conveys the toggle direction.
        button.set_icon_name("sidebar-show-symbolic")
        button.set_tooltip_text(action)
        set_accessible_label(button, action)
        sidebar_button = getattr(self, "_sidebar_header_toggle", None)
        content_button = getattr(self, "_content_header_toggle", None)
        if sidebar_button is not None and content_button is not None:
            sidebar_button.set_visible(sidebar_visible)
            content_button.set_visible(not sidebar_visible)

    def _on_sidebar_visibility_changed(self, *_args: object) -> None:
        for button in self._sidebar_toggle_buttons:
            self._update_sidebar_toggle(button)

    def _toggle_sidebar(self, _button: Gtk.Button) -> None:
        """Toggle the overlay sidebar without replacing the download page."""
        split = self._split_view
        split.set_show_sidebar(not split.get_show_sidebar())

    def _on_split_collapsed(self, split: Adw.OverlaySplitView, _pspec: object) -> None:
        self._set_narrow_layout(split.get_collapsed())

    def _set_narrow_layout(self, narrow: bool) -> None:
        self._narrow_layout = bool(narrow)
        for row in self._rows:
            row.set_narrow_layout(narrow)
        self.speed_graph.set_visible(
            not narrow and self.activity_card.get_visible()
        )
        self._refresh_footer_visibility()

    def _on_content_margin_changed(self, *_args: object) -> None:
        margin = self.content_margin
        self._content_box.set_margin_start(margin)
        self._content_box.set_margin_end(margin)
        self._footer_box.set_margin_start(margin)
        self._footer_box.set_margin_end(margin)

    def _run_palette_action(self, _button: Gtk.Button, action_name: str) -> None:
        self.command_palette.popdown()
        if action_name == "add-download":
            self._on_add_clicked(None)
        elif action_name == "add-from-clipboard":
            self._add_from_clipboard()
        elif action_name == "toggle-mini-window":
            self._toggle_mini_window()
        elif action_name == "focus-search":
            self._focus_search()
        elif action_name == "open-history":
            self._on_history_clicked(None)
        elif action_name == "open-diagnostics":
            self._on_diagnostics_clicked(None)
        elif action_name in {"toggle-focused-download", "retry-focused-download", "cancel-focused-download", "open-focused-file"}:
            self._run_focused_download_action(action_name)

    def _focused_download_row(self) -> DownloadRow | None:
        """Return the queue row containing the current keyboard focus."""
        widget = self.get_focus()
        while widget is not None:
            if isinstance(widget, DownloadRow):
                return widget
            widget = widget.get_parent()
        return None

    def _run_focused_download_action(self, action_name: str) -> None:
        row = self._focused_download_row()
        if row is None:
            self.toast_overlay.add_toast(Adw.Toast.new("Focus a download row or one of its controls first."))
            return
        state = row.status_label.get_text()
        if action_name == "toggle-focused-download":
            if row in self._pending_downloads or row in self._active_downloads:
                self.pause_download(row)
            elif state in {"Paused", "Interrupted"}:
                self.retry_download(row)
            else:
                self.toast_overlay.add_toast(Adw.Toast.new("This download cannot be paused or resumed in its current state."))
        elif action_name == "retry-focused-download":
            if state in {"Failed", "Cancelled", "Interrupted", "Paused"}:
                self.retry_download(row)
            else:
                self.toast_overlay.add_toast(Adw.Toast.new("Only a failed, cancelled, interrupted, or paused download can be retried."))
        elif action_name == "cancel-focused-download":
            if row in self._pending_downloads or row in self._active_downloads:
                self.cancel_download(row)
            else:
                self.toast_overlay.add_toast(Adw.Toast.new("This download is not queued or active."))
        elif action_name == "open-focused-file":
            if state != "Completed" or row.output_path is None or not row.output_path.is_file():
                self.toast_overlay.add_toast(Adw.Toast.new("The focused row has no completed file to open."))
                return
            try:
                Gio.AppInfo.launch_default_for_uri(row.output_path.as_uri(), None)
            except GLib.Error as exc:
                _LOG.warning("Could not open completed download: %s", exc)
                self.toast_overlay.add_toast(Adw.Toast.new("Could not open the completed file."))

    def _section_label(self, text: str) -> Gtk.Widget:
        label = Gtk.Label(label=text)
        label.add_css_class("dim-label")
        label.add_css_class("caption")
        label.set_xalign(0)
        label.set_margin_top(10)
        label.set_margin_bottom(2)
        label.set_margin_start(6)
        return label

    def _nav_toggle(self, label: str, icon: str, accessible: str) -> tuple[Gtk.ToggleButton, Gtk.Label]:
        button = Gtk.ToggleButton()
        set_accessible_label(button, accessible)
        button.add_css_class("flat")
        content = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        image = Gtk.Image.new_from_icon_name(icon)
        image.set_icon_size(Gtk.IconSize.NORMAL)
        content.append(image)
        text = Gtk.Label(label=label)
        text.set_xalign(0)
        text.set_hexpand(True)
        content.append(text)
        count = Gtk.Label(label="0")
        count.add_css_class("dim-label")
        content.append(count)
        button.set_child(content)
        return button, count

    def _build_sidebar(self) -> Gtk.Widget:
        """Build the library/category sidebar used for main-page navigation."""
        view = Adw.ToolbarView()
        header = Adw.HeaderBar()
        header.set_show_start_title_buttons(False)
        header.set_show_end_title_buttons(False)
        header.set_title_widget(Adw.WindowTitle(title="MediaGrab", subtitle=f"v{__version__}"))
        sidebar_toggle = self._create_sidebar_toggle("sidebar")
        header.pack_start(sidebar_toggle)
        view.add_top_bar(header)

        scroller = Gtk.ScrolledWindow()
        scroller.set_vexpand(True)
        nav = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        nav.set_margin_start(10)
        nav.set_margin_end(10)
        nav.set_margin_bottom(10)
        scroller.set_child(nav)

        self.status_buttons: dict[str, Gtk.ToggleButton] = {}
        self.status_count_labels: dict[str, Gtk.Label] = {}
        self.active_status = "All"
        nav.append(self._section_label("LIBRARY"))
        first_status: Gtk.ToggleButton | None = None
        for name, label, icon in (
            ("All", _("All downloads"), "folder-download-symbolic"),
            ("Active", _("Downloading"), "view-list-symbolic"),
            ("Detected", _("Detected media"), "video-x-generic-symbolic"),
            ("Paused", _("Paused"), "media-playback-pause-symbolic"),
            ("Scheduled", _("Scheduled"), "alarm-symbolic"),
            ("Completed", _("Completed"), "object-select-symbolic"),
            ("Failed", _("Failed"), "dialog-error-symbolic"),
        ):
            button, count = self._nav_toggle(label, icon, f"Show {label}")
            if first_status is None:
                first_status = button
                button.set_active(True)
            else:
                button.set_group(first_status)
            button.connect("toggled", self._on_status_toggled, name)
            self.status_buttons[name] = button
            self.status_count_labels[name] = count
            nav.append(button)

        self.category_buttons: dict[str, Gtk.ToggleButton] = {}
        self.category_count_labels: dict[str, Gtk.Label] = {}
        self.active_category = "All"
        nav.append(self._section_label("CATEGORIES"))
        first_category: Gtk.ToggleButton | None = None
        for name in CATEGORIES:
            if name == "All":
                continue
            button, count = self._nav_toggle(
                name, _CATEGORY_ICONS.get(name, "folder-symbolic"), f"Filter by category {name}"
            )
            if first_category is None:
                first_category = button
            else:
                button.set_group(first_category)
            button.connect("toggled", self._on_category_toggled, name)
            self.category_buttons[name] = button
            self.category_count_labels[name] = count
            nav.append(button)

        foot = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        foot.set_margin_start(10)
        foot.set_margin_end(10)
        foot.set_margin_top(6)
        foot.set_margin_bottom(10)
        history_button = Gtk.Button()
        history_content = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        history_content.set_halign(Gtk.Align.START)
        history_content.append(Gtk.Image.new_from_icon_name("document-open-recent-symbolic"))
        history_text = Gtk.Label(label=_("History"))
        history_text.set_xalign(0)
        history_content.append(history_text)
        history_button.set_child(history_content)
        history_button.set_hexpand(True)
        history_button.add_css_class("flat")
        history_button.set_tooltip_text("Download history (Ctrl+Shift+H)")
        set_accessible_label(history_button, "Download history")
        history_button.connect("clicked", self._on_history_clicked)
        foot.append(history_button)

        destination_button = Gtk.Button.new_from_icon_name("folder-open-symbolic")
        destination_button.set_tooltip_text("Choose download folder")
        set_accessible_label(destination_button, "Choose download folder")
        destination_button.add_css_class("flat")
        destination_button.connect("clicked", self._on_choose_destination)
        foot.append(destination_button)

        diagnostics_button = Gtk.Button.new_from_icon_name("preferences-system-symbolic")
        diagnostics_button.set_tooltip_text("Settings and diagnostics")
        set_accessible_label(diagnostics_button, "Settings and diagnostics")
        diagnostics_button.add_css_class("flat")
        diagnostics_button.connect("clicked", self._on_diagnostics_clicked)
        foot.append(diagnostics_button)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        box.append(scroller)
        box.append(Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL))
        box.append(foot)
        view.set_content(box)
        return view

    def _on_status_toggled(self, button: Gtk.ToggleButton, name: str) -> None:
        if not button.get_active():
            return
        self.active_status = name
        self._apply_category_filter()
        self._show_download_content()

    def _refresh_sidebar_counts(self) -> None:
        visible_rows = [
            row for row in self._rows
            if not is_hidden_download(row.filename, row.file_type, self.hidden_file_types, source_url=row.url)
        ]
        status_counts = {"All": len(visible_rows), "Active": 0, "Detected": 0, "Paused": 0, "Scheduled": 0, "Completed": 0, "Failed": 0}
        category_counts = {name: 0 for name in self.category_buttons}
        for row in visible_rows:
            status_counts[_download_status_group(row)] += 1
            if row.category in category_counts:
                category_counts[row.category] += 1
        for name, label in self.status_count_labels.items():
            label.set_text(str(status_counts[name]))
        for name, label in self.category_count_labels.items():
            label.set_text(str(category_counts[name]))

    def _refresh_queue_controls(self) -> None:
        count = len(self._rows)
        self.count_label.set_text(f"{count} item" + ("" if count == 1 else "s"))
        self._queue_toolbar.set_visible(count > 0)
        pausable_active = any(
            isinstance(row.task, DownloadTask)
            and row.status_label.get_text() != "Finalizing…"
            and (row in self._pending_downloads or row in self._active_downloads)
            for row in self._rows
        )
        paused = any(
            row.status_label.get_text() in {"Paused", "Interrupted"}
            for row in self._rows
        )
        failed = any(
            row.status_label.get_text() in {"Failed", "Cancelled"}
            for row in self._rows
        )
        self._queue_action_buttons["Pause all"].set_sensitive(pausable_active)
        self._queue_action_buttons["Resume all"].set_sensitive(paused)
        self._queue_action_buttons["Retry failed"].set_sensitive(failed)
        has_completed = any(row.status_label.get_text() == "Completed" for row in self._rows)
        self._queue_action_buttons["Clear completed"].set_sensitive(has_completed)

    def _on_link_dropped(
        self, _target: Gtk.DropTarget, value: object, _x: float, _y: float
    ) -> bool:
        text = str(value or "").strip()
        urls = [item for item in text.split() if is_valid_http_url(item)]
        if not urls:
            self.toast_overlay.add_toast(
                Adw.Toast.new("Drop an HTTP(S) download link to add it.")
            )
            return False
        for url in urls[:10]:
            self.add_download_url(url)
        return True

    def _add_from_clipboard(self) -> None:
        display = Gdk.Display.get_default()
        if display is None:
            self.toast_overlay.add_toast(Adw.Toast.new("No clipboard is available."))
            return
        clipboard = display.get_clipboard()

        def finished(source: GObject.Object, result: Gio.AsyncResult) -> None:
            try:
                text = clipboard.read_text_finish(result)
            except GLib.Error:
                text = None
            urls = [item for item in (text or "").split() if is_valid_http_url(item)]
            if not urls:
                self.toast_overlay.add_toast(
                    Adw.Toast.new("The clipboard has no HTTP(S) download link.")
                )
                return
            for url in urls[:10]:
                self.add_download_url(url)

        clipboard.read_text_async(None, finished)

    def _update_summary(self) -> None:
        active = [row for row in self._rows if row.is_active]
        speed = sum(row.speed_bps for row in active)
        queued = [
            row for row in self._rows
            if row.status_label.get_text() in {"Queued", "Waiting for a network connection"}
        ]
        live_rows = [
            row for row in self._rows
            if row.is_active or row in self._pending_downloads
            or row.status_label.get_text() in {"Queued", "Waiting for a network connection"}
        ]
        known_rows = [row for row in live_rows if row.expected_size is not None or row.estimated_size is not None]
        unknown_rows = [row for row in live_rows if row.expected_size is None and row.estimated_size is None]
        has_estimates = any(row.expected_size is None and row.estimated_size is not None for row in known_rows)
        remaining = sum(
            max(0, (row.expected_size if row.expected_size is not None else row.estimated_size or 0) - row.transferred_bytes)
            for row in known_rows
        )
        received = sum(row.transferred_bytes for row in live_rows)
        self.activity_speed_label.set_text(format_bytes(speed))
        self.activity_stat_values["active"].set_text(str(len(active)))
        self.activity_stat_values["queued"].set_text(str(len(queued)))
        # Unknown queued items must not hide a useful estimate for a known-size
        # active transfer. Only an active item with no verified total makes the
        # live transfer ETA unknowable; queued unknowns are excluded and the
        # dashboard labels the remaining estimate as partial.
        unknown_active = [row for row in active if row.expected_size is None and row.estimated_size is None]
        partial_estimate = bool(unknown_rows)
        if unknown_active:
            self.activity_stat_captions["remaining"].set_text(_("Received"))
            self.activity_stat_values["remaining"].set_text(format_size(received))
            self.activity_stat_captions["eta"].set_text(_("ETA"))
            self.activity_stat_values["eta"].set_text(_("Unknown size"))
        else:
            self.activity_stat_captions["remaining"].set_text(
                _("Estimated remaining") if has_estimates else (
                    _("Known remaining") if partial_estimate else _("Remaining")
                )
            )
            self.activity_stat_values["remaining"].set_text(
                format_size(remaining) if known_rows else "—"
            )
            self.activity_stat_captions["eta"].set_text(
                _("Estimated ETA") if has_estimates else (
                    _("Known ETA") if partial_estimate else _("Estimated time")
                )
            )
            eta = format_eta(remaining / speed) if known_rows and speed > 0 and remaining else None
            self.activity_stat_values["eta"].set_text(eta or "—")
        has_activity = bool(active or queued)
        self.activity_card.set_visible(has_activity)
        self.summary_label.set_text(format_bytes(speed) if active else "")
        self.summary_label.set_visible(False)
        self._refresh_queue_controls()
        self._refresh_sidebar_counts()
        self.speed_history.append(speed)
        if len(self.speed_history) > 60:
            self.speed_history.pop(0)
        self.speed_graph.set_visible(
            has_activity and not self._narrow_layout
        )
        self.speed_graph.queue_draw()
        self._refresh_footer_visibility()
        application = self.get_application()
        if isinstance(application, MediaGrabApplication):
            application.set_background_activity(
                bool(self._active_downloads or self._pending_downloads)
            )

    def _refresh_footer_visibility(self) -> None:
        self._footer_box.set_visible(self.batch_label.get_visible())

    def _update_batch_label(self) -> None:
        for batch_id, rows in list(self.batches.items()):
            active_rows = [row for row in rows if row in self._rows]
            if not active_rows:
                self.batches.pop(batch_id, None)
                continue
            done = sum(row.status_label.get_text() == "Completed" for row in active_rows)
            failed = sum(row.status_label.get_text() == "Failed" for row in active_rows)
            if done + failed == len(active_rows):
                self.batches.pop(batch_id, None)
                self.batch_label.set_text("")
                self.batch_label.set_visible(False)
                self._refresh_footer_visibility()
                return
            self.batch_label.set_text(
                f"Batch {batch_id[:8]} · {done}/{len(active_rows)} done"
                + (f" · {failed} failed" if failed else "")
            )
            self.batch_label.set_visible(True)
            self._refresh_footer_visibility()
            return
        self.batch_label.set_text("")
        self.batch_label.set_visible(False)
        self._refresh_footer_visibility()

    def _draw_speed_graph(self, _area: Gtk.DrawingArea, cr: object, width: int, height: int) -> None:
        values = self.speed_history or [0.0]
        maximum = max(max(values), 1.0)
        style_context = _area.get_style_context()
        foreground = style_context.get_color()
        has_accent, accent = style_context.lookup_color("accent_color")
        if not has_accent:
            accent = foreground
        cr.set_source_rgba(
            foreground.red, foreground.green, foreground.blue, 0.10
        )
        cr.rectangle(0, 0, width, height)
        cr.fill()
        cr.set_source_rgba(
            accent.red, accent.green, accent.blue, accent.alpha
        )
        cr.set_line_width(2)
        step = width / max(len(values) - 1, 1)
        for index, value in enumerate(values):
            x = index * step
            y = height - (value / maximum) * (height - 4) - 2
            if index == 0:
                cr.move_to(x, y)
            else:
                cr.line_to(x, y)
        cr.stroke()

    def show_download_details(self, row: DownloadRow) -> None:
        group = Adw.PreferencesGroup(title="Download details")
        thumbnail = row.metadata.get("thumbnail_path")
        if isinstance(thumbnail, str) and Path(thumbnail).is_file():
            image = Gtk.Image.new_from_file(thumbnail)
            image.set_size_request(320, -1)
            set_accessible_label(image, "Media thumbnail")
            group.add(image)
        destination_path = Path(
            row.destination_override
            or getattr(row.task, "destination", self.download_directory)
        ).expanduser()
        output_path = row.output_path or destination_path / row.filename
        source_host = urlparse(row.url).hostname or "Unknown host"
        fields = [
            ("File", row.get_title() or "Download"),
            ("Source", row._source_url),
            ("Source host", source_host),
            ("Type", row.file_type),
            ("Category", row.category),
            ("Status", row.status_label.get_text()),
            ("Size", format_size(row.expected_size) if row.expected_size is not None else "~" + format_size(row.estimated_size) if row.estimated_size is not None else "Unknown"),
            ("Destination", str(destination_path)),
            ("Output path", str(output_path)),
            ("Speed", format_bytes(row.speed_bps)),
            ("Total time", format_elapsed(row.elapsed_seconds)),
            ("Average speed", format_bytes(
                row.transferred_bytes / row.elapsed_seconds
                if row.elapsed_seconds > 0 else 0
            )),
        ]
        if row.error_detail:
            fields.append(("Failure reason", row.error_detail))
        if row.mirror_index:
            fields.append((
                "Source attempts",
                f"{row.mirror_index + 1} of {len(row.mirrors) + 1}",
            ))
        if row.speed_limit_kbps is not None:
            fields.append(("Speed limit", f"{row.speed_limit_kbps} KB/s"))
        if row.start_at:
            fields.append(("Scheduled", row.start_at))
        if row.mirrors:
            fields.append(("Mirrors", str(len(row.mirrors))))
        for key in ("title", "duration_seconds", "width", "height", "video_codec", "audio_codec"):
            if key in row.metadata:
                fields.append((key.replace("_", " ").title(), str(row.metadata[key])))
        for label, value in fields:
            group.add(Adw.ActionRow(title=label, subtitle=str(value)))

        # The segment plan is read once when this dialog opens, so describe
        # it as a snapshot and show it only for direct downloads with a plan.
        partial_path = getattr(row.task, "partial_path", None)
        plan_path = (
            partial_path.with_name(f"{partial_path.name}.segments.json")
            if isinstance(partial_path, Path) else None
        )
        segments: list[tuple[int, int]] = []
        if isinstance(row.task, DownloadTask) and plan_path is not None and plan_path.is_file():
            try:
                plan = json.loads(plan_path.read_text(encoding="utf-8"))
                segments = [
                    (int(item[0]), int(item[1]))
                    for item in plan.get("ranges", [])
                    if isinstance(item, list) and len(item) == 2
                ]
            except (OSError, ValueError, TypeError):
                segments = []

        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        content.set_margin_top(12)
        content.set_margin_bottom(12)
        content.set_margin_start(12)
        content.set_margin_end(12)
        content.append(group)

        if segments and isinstance(partial_path, Path):
            connections_group = Adw.PreferencesGroup(
                title="Segments (snapshot)",
                description="Saved segment ranges and on-disk progress when these details were opened.",
            )
            configured = getattr(row.task, "connections", 1)
            connections_group.add(Adw.ActionRow(
                title="Configured connections", subtitle=str(configured)
            ))
            for index, (segment_start, segment_end) in enumerate(segments):
                expected = max(1, segment_end - segment_start + 1)
                segment_file = partial_path.with_name(
                    f"{partial_path.name}.seg{index}"
                )
                try:
                    filled = segment_file.stat().st_size
                except OSError:
                    filled = 0
                connections_group.add(Adw.ActionRow(
                    title=f"Segment {index + 1}",
                    subtitle=f"{segment_start:,}–{segment_end:,} bytes",
                ))
                bar = Gtk.ProgressBar()
                bar.set_fraction(min(1.0, filled / expected))
                bar.set_show_text(True)
                bar.set_text(f"{min(filled, expected):,} / {expected:,} bytes")
                set_accessible_label(bar, f"Segment {index + 1} progress")
                bar_wrapper = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
                bar_wrapper.set_margin_start(12)
                bar_wrapper.set_margin_end(12)
                bar_wrapper.set_margin_bottom(8)
                bar.set_hexpand(True)
                bar_wrapper.append(bar)
                connections_group.add(bar_wrapper)
            content.append(connections_group)

        self._present_form_dialog(
            "Download details", [("close", "Close", None)], content,
            lambda _response, _dialog: None, width=640, height=680,
        )

    def _on_history_clicked(self, _button: Gtk.Button | None) -> None:
        history_window = Adw.Window(
            title="Download history", transient_for=self, modal=True
        )
        available_width = self.get_width()
        history_window.set_default_size(
            min(760, max(320, available_width - 32))
            if available_width > 0 else 760,
            520,
        )
        view = Adw.ToolbarView()
        history_window.set_content(view)

        header = Adw.HeaderBar()
        header.set_title_widget(Adw.WindowTitle(title="Download history", subtitle="Local records"))
        clear_button = Gtk.Button(label="Clear history")
        clear_button.add_css_class("destructive-action")
        header.pack_end(clear_button)
        view.add_top_bar(header)

        preferences = load_history_filter_preferences()
        search = Gtk.SearchEntry()
        set_accessible_label(search, "Search download history")
        search.set_placeholder_text("Search history by filename, URL, or destination")
        search.set_text(preferences["query"])
        search_bar = Gtk.SearchBar()
        search_bar.connect_entry(search)
        search_bar.set_search_mode(True)
        search_bar.set_key_capture_widget(history_window)
        view.add_top_bar(search_bar)

        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        content.set_margin_top(12)
        content.set_margin_bottom(12)
        content.set_margin_start(12)
        content.set_margin_end(12)
        view.set_content(content)

        filters = Adw.PreferencesGroup(
            title="Filters", description="Narrow the history list by outcome, type, and source."
        )
        status_choices = ("All statuses", "Completed", "Failed", "Cancelled", "Paused", "Interrupted")
        status_filter = Adw.ComboRow(
            title="Status", model=Gtk.StringList.new(list(status_choices))
        )
        set_accessible_label(status_filter, "Filter history by outcome")
        status_filter.set_subtitle("Filter history by outcome")
        status_filter.set_selected(status_choices.index(preferences["status"]))
        filters.add(status_filter)

        type_choices = ("All files", "Video", "Audio", "HLS/DASH", "Subtitles", "Other")
        file_type_filter = Adw.ComboRow(
            title="File type", model=Gtk.StringList.new(list(type_choices))
        )
        set_accessible_label(file_type_filter, "Filter history by file type")
        file_type_filter.set_subtitle("Filter by file type")
        file_type_filter.set_selected(type_choices.index(preferences["file_type"]))
        filters.add(file_type_filter)

        date_choices = ("Any time", "Last 24 hours", "Last 7 days", "Last 30 days")
        date_filter = Adw.ComboRow(
            title="Date added", model=Gtk.StringList.new(list(date_choices))
        )
        set_accessible_label(date_filter, "Filter history by date")
        date_filter.set_subtitle("Filter by date")
        date_filter.set_selected(date_choices.index(preferences["date_range"]))
        filters.add(date_filter)

        category_choices = ("All categories", "Direct download", "HLS/DASH stream", "Uncategorized")
        category_filter = Adw.ComboRow(
            title="Category", model=Gtk.StringList.new(list(category_choices))
        )
        set_accessible_label(category_filter, "Filter history by category")
        category_filter.set_subtitle("Filter by download category")
        category_filter.set_selected(category_choices.index(preferences["category"]))
        filters.add(category_filter)

        size_choices = ("Any size", "Unknown size", "Under 100 MB", "100 MB–1 GB", "Over 1 GB")
        size_filter = Adw.ComboRow(
            title="File size", model=Gtk.StringList.new(list(size_choices))
        )
        set_accessible_label(size_filter, "Filter history by file size")
        size_filter.set_subtitle("Filter by file size")
        size_filter.set_selected(size_choices.index(preferences["size_filter"]))
        filters.add(size_filter)

        domain_filter = Adw.EntryRow(title="Source domain")
        set_accessible_label(domain_filter, "Filter history by source domain")
        domain_filter.set_input_purpose(Gtk.InputPurpose.FREE_FORM)
        domain_filter.set_text(preferences["domain"])
        filters.add(domain_filter)

        sort_choices = ("Newest first", "Oldest first", "Name A–Z", "Largest first")
        sort_filter = Adw.ComboRow(
            title="Sort by", model=Gtk.StringList.new(list(sort_choices))
        )
        set_accessible_label(sort_filter, "Sort download history")
        sort_filter.set_subtitle("Change the order of history items")
        filters.add(sort_filter)
        content.append(filters)

        list_box = Gtk.ListBox()
        list_box.set_selection_mode(Gtk.SelectionMode.NONE)
        list_box.add_css_class("boxed-list")
        scroller = Gtk.ScrolledWindow()
        scroller.set_vexpand(True)
        scroller.set_child(list_box)
        content.append(scroller)
        rows: list[tuple[Adw.ActionRow, dict[str, object]]] = []

        def render_history() -> None:
            child = list_box.get_first_child()
            while child is not None:
                following = child.get_next_sibling()
                list_box.remove(child)
                child = following
            rows.clear()
            history = list(reversed(load_history()))
            placeholder = Adw.StatusPage(
                icon_name="view-list-symbolic",
                title="No matching downloads" if history else "No download history yet",
                description=(
                    "Try changing the filters above."
                    if history else "Completed downloads are recorded here automatically."
                ),
            )
            list_box.set_placeholder(placeholder)
            for item in history:
                duration = format_elapsed(item.get("duration_seconds"))
                average = item.get("average_speed_bps")
                timing = f" · {duration}"
                if isinstance(average, (int, float)) and average >= 0:
                    timing += f" · Avg {format_bytes(average)}"
                file_state = ""
                if item["outcome"] == "Completed":
                    saved_path = Path(item["destination"]) / item["filename"]
                    if not saved_path.is_file():
                        file_state = " · File missing"
                subtitle = (
                    f'{item["outcome"]}{file_state}{timing} · {item["timestamp"]} · '
                    f'{item["source_url"]} · {item["destination"]}'
                )
                row = Adw.ActionRow(title=item["filename"], subtitle=subtitle)
                row.set_title_lines(1)
                row.set_subtitle_lines(3)
                rows.append((row, item))
                if item["outcome"] == "Completed":
                    target = Path(item["destination"]) / item["filename"]
                    if target.is_file():
                        open_button = Gtk.Button.new_from_icon_name("document-open-symbolic")
                        open_button.set_tooltip_text("Open downloaded file")
                        set_accessible_label(open_button, "Open downloaded file")
                        open_button.add_css_class("flat")
                        open_button.connect("clicked", lambda _button, path=target: self._open_history_file(path))
                        row.add_suffix(open_button)

                        folder_button = Gtk.Button.new_from_icon_name("folder-open-symbolic")
                        folder_button.set_tooltip_text("Show downloaded file in folder")
                        set_accessible_label(folder_button, "Show downloaded file in folder")
                        folder_button.add_css_class("flat")
                        folder_button.connect(
                            "clicked",
                            lambda _button, path=target: self._open_history_folder(path),
                        )
                        row.add_suffix(folder_button)
                list_box.append(row)
            apply_filter()

        def apply_filter(*_args: object) -> None:
            date_options = (None, 1, 7, 30)
            selected_date = date_filter.get_selected()
            days = date_options[selected_date] if selected_date < len(date_options) else None
            cutoff = datetime.now().astimezone() - timedelta(days=days) if days else None
            statuses = ("All statuses", "Completed", "Failed", "Cancelled", "Paused", "Interrupted")
            status_index = status_filter.get_selected()
            status_value = statuses[status_index] if status_index < len(statuses) else "All statuses"
            file_types = ("All files", "Video", "Audio", "HLS/DASH", "Subtitles", "Other")
            type_index = file_type_filter.get_selected()
            type_value = file_types[type_index] if type_index < len(file_types) else "All files"
            size_options = ("Any size", "Unknown size", "Under 100 MB", "100 MB–1 GB", "Over 1 GB")
            size_index = size_filter.get_selected()
            size_value = size_options[size_index] if size_index < len(size_options) else "Any size"
            categories = ("All categories", "Direct download", "HLS/DASH stream", "Uncategorized")
            category_index = category_filter.get_selected()
            category_value = categories[category_index] if category_index < len(categories) else "All categories"
            for row, item in rows:
                row.set_visible(matches_history_entry(
                    item,
                    query=search.get_text(),
                    status=status_value,
                    file_type=type_value,
                    domain=domain_filter.get_text(),
                    since=cutoff,
                    size_filter=size_value,
                    category=category_value,
                ))

        def apply_sort(*_args: object) -> None:
            selected = sort_filter.get_selected()
            ordered = list(rows)
            if selected == 1:
                ordered.sort(key=lambda pair: history_timestamp(pair[1]))
            elif selected == 2:
                ordered.sort(key=lambda pair: str(pair[1].get("filename", "")).casefold())
            elif selected == 3:
                ordered.sort(key=lambda pair: (
                    pair[1].get("size") is None,
                    -int(pair[1]["size"]) if isinstance(pair[1].get("size"), int) else 0,
                    str(pair[1].get("filename", "")).casefold(),
                ))
            else:
                ordered.sort(key=lambda pair: history_timestamp(pair[1]), reverse=True)
            # Reorder the existing rows; do not recreate widgets or lose their
            # contextual actions and filter visibility.
            for row, _item in ordered:
                list_box.remove(row)
                list_box.append(row)
            apply_filter()

        def history_timestamp(item: dict[str, object]) -> float:
            try:
                value = str(item.get("timestamp", "")).replace("Z", "+00:00")
                return datetime.fromisoformat(value).timestamp()
            except (ValueError, TypeError, OverflowError, OSError):
                return 0.0

        def confirm_clear(_button: Gtk.Button) -> None:
            confirmation = Adw.AlertDialog(
                heading="Clear download history?",
                body="This removes MediaGrab's local history records. Downloaded files will not be deleted.",
            )
            confirmation.add_response("cancel", "Cancel")
            confirmation.add_response("clear", "Clear history")
            confirmation.set_default_response("cancel")
            confirmation.set_close_response("cancel")
            confirmation.set_response_appearance("clear", Adw.ResponseAppearance.DESTRUCTIVE)

            def on_confirmation(_dialog: Adw.AlertDialog, response: str) -> None:
                if response != "clear":
                    return
                try:
                    clear_history()
                except OSError as exc:
                    self.toast_overlay.add_toast(Adw.Toast.new(f"Could not clear history: {exc}"))
                    return
                render_history()
                self.toast_overlay.add_toast(Adw.Toast.new("Download history cleared."))

            confirmation.connect("response", on_confirmation)
            confirmation.present(history_window)

        search.connect("search-changed", apply_filter)
        status_filter.connect("notify::selected", apply_filter)
        file_type_filter.connect("notify::selected", apply_filter)
        date_filter.connect("notify::selected", apply_filter)
        size_filter.connect("notify::selected", apply_filter)
        category_filter.connect("notify::selected", apply_filter)
        domain_filter.connect("changed", apply_filter)
        sort_filter.connect("notify::selected", apply_sort)
        clear_button.connect("clicked", confirm_clear)

        def save_filter_preferences(_window: Adw.Window) -> bool:
            status_options = ("All statuses", "Completed", "Failed", "Cancelled", "Paused", "Interrupted")
            type_options = ("All files", "Video", "Audio", "HLS/DASH", "Subtitles", "Other")
            date_options = ("Any time", "Last 24 hours", "Last 7 days", "Last 30 days")
            size_options = ("Any size", "Unknown size", "Under 100 MB", "100 MB–1 GB", "Over 1 GB")
            category_options = ("All categories", "Direct download", "HLS/DASH stream", "Uncategorized")
            try:
                save_history_filter_preferences({
                    "query": search.get_text(),
                    "status": status_options[status_filter.get_selected()],
                    "file_type": type_options[file_type_filter.get_selected()],
                    "domain": domain_filter.get_text(),
                    "date_range": date_options[date_filter.get_selected()],
                    "size_filter": size_options[size_filter.get_selected()],
                    "category": category_options[category_filter.get_selected()],
                })
            except (OSError, ValueError) as exc:
                self.toast_overlay.add_toast(Adw.Toast.new(f"Could not save history filters: {exc}"))
            return False

        history_window.connect("close-request", save_filter_preferences)
        render_history()
        history_window.present()

    def _open_history_file(self, path: Path) -> None:
        try:
            Gio.AppInfo.launch_default_for_uri(
                Gio.File.new_for_path(str(path)).get_uri(), None
            )
        except GLib.Error as exc:
            self.toast_overlay.add_toast(Adw.Toast.new(f"Could not open downloaded file: {exc}"))

    def _open_history_folder(self, path: Path) -> None:
        try:
            Gio.AppInfo.launch_default_for_uri(
                Gio.File.new_for_path(str(path.parent)).get_uri(), None
            )
        except GLib.Error as exc:
            self.toast_overlay.add_toast(Adw.Toast.new(f"Could not open download folder: {exc}"))

    def _on_diagnostics_clicked(self, _button: Gtk.Button) -> None:
        """Expose settings as an Adwaita preferences window with immediate saves."""
        settings = load_settings()
        window = Adw.PreferencesWindow(
            title="Settings and diagnostics", transient_for=self, modal=True
        )
        window.set_transient_for(self)
        available_width = self.get_width()
        window.set_default_size(
            min(660, max(320, available_width - 32))
            if available_width > 0 else 660,
            640,
        )
        page = Adw.PreferencesPage()
        window.add(page)

        downloads = Adw.PreferencesGroup(
            title="Downloads",
            description="Changes are saved as soon as you make them.",
        )
        concurrency = Adw.SpinRow.new_with_range(1, 10, 1)
        concurrency.set_title("Maximum simultaneous downloads")
        set_accessible_label(concurrency, "Maximum simultaneous downloads")
        concurrency.set_value(int(settings["max_concurrent_downloads"]))
        downloads.add(concurrency)

        rate_limit = Adw.SpinRow.new_with_range(0, 1_000_000, 1)
        rate_limit.set_title("Download speed limit (KB/s)")
        rate_limit.set_subtitle("0 means unlimited; applies to direct HTTP(S) downloads")
        set_accessible_label(rate_limit, "Download speed limit")
        rate_limit.set_value(int(settings["download_rate_limit_kbps"]))
        downloads.add(rate_limit)

        connections_row = Adw.SpinRow.new_with_range(1, 16, 1)
        connections_row.set_title("Connections per download")
        connections_row.set_subtitle("Use multiple ranged connections when supported; 4 is the default")
        set_accessible_label(connections_row, "Connections per download")
        connections_row.set_value(int(settings["connections_per_download"]))
        downloads.add(connections_row)

        proxy_row = Adw.EntryRow(title="Proxy URL (no credentials)")
        set_accessible_label(proxy_row, "Proxy URL")
        proxy_row.set_text(str(settings.get("proxy_url", "")))
        downloads.add(proxy_row)

        notifications = Adw.SwitchRow(
            title="Desktop notifications",
            subtitle="Notify when a download finishes",
        )
        set_accessible_label(notifications, "Enable desktop notifications")
        notifications.set_active(bool(settings["notifications_enabled"]))
        downloads.add(notifications)

        network_aware_row = Adw.SwitchRow(
            title="Network-aware downloads",
            subtitle="Only start on available, unmetered networks; pause when connectivity is lost",
        )
        set_accessible_label(network_aware_row, "Network-aware downloads")
        network_aware_row.set_active(bool(settings.get("network_aware", False)))
        downloads.add(network_aware_row)

        visibility = Adw.PreferencesGroup(
            title="File visibility",
            description="Hide selected file types from the download list. This never deletes files or stops downloads.",
        )
        visibility_rows: dict[str, Adw.SwitchRow] = {}
        for key, title, subtitle in (
            ("documents", "Documents", "PDF, Office, EPUB, text and CSV files"),
            ("images", "Images", "PNG, JPG, GIF, WebP, AVIF, SVG and other common image formats"),
            ("archives", "Archives", "ZIP, 7z, RAR, TAR and compressed archives"),
            ("fonts", "Font files", "WOFF, WOFF2, TTF, OTF and EOT"),
            ("other", "Miscellaneous files", "JSON, XML, HTML, installers, disk images and other non-media files"),
        ):
            row = Adw.SwitchRow(title=title, subtitle=subtitle)
            set_accessible_label(row, "Hide " + title.lower())
            row.set_active(key in settings.get("hidden_file_types", ("documents",)))
            visibility_rows[key] = row
            visibility.add(row)

        diagnostics = Adw.PreferencesGroup(
            title="Diagnostics",
            description=(
                "URLs, credentials, tokens, and personal paths are redacted "
                "before diagnostics are exported or copied."
            ),
        )
        level = Adw.ComboRow(
            title="Logging verbosity",
            model=Gtk.StringList.new(list(_DIAGNOSTIC_LEVELS)),
        )
        set_accessible_label(level, "Logging verbosity")
        level.set_selected(_DIAGNOSTIC_LEVELS.index(settings["diagnostics_level"]))
        diagnostics.add(level)

        def add_action_row(
            group: Adw.PreferencesGroup,
            title: str,
            subtitle: str,
            label: str,
            handler: object,
        ) -> None:
            row = Adw.ActionRow(title=title, subtitle=subtitle)
            button = Gtk.Button(label=label, valign=Gtk.Align.CENTER)
            button.connect("clicked", handler)
            row.add_suffix(button)
            group.add(row)

        def forget_duplicate_preference(_button: Gtk.Button) -> None:
            self.forget_duplicate_choice()

        add_action_row(
            diagnostics,
            "Remembered duplicate choice",
            "Clear the saved answer to future duplicate prompts",
            "Forget",
            forget_duplicate_preference,
        )
        add_action_row(
            diagnostics,
            "Diagnostic log",
            "Copy the redacted log to the clipboard",
            "Copy",
            self._on_copy_diagnostics,
        )

        backup = Adw.PreferencesGroup(
            title="Backup", description="Export or restore local MediaGrab settings."
        )
        self.auto_backup_row = Adw.SwitchRow(
            title="Automatic local backups",
            subtitle="Keep settings.json.bak whenever preferences change",
        )
        set_accessible_label(self.auto_backup_row, "Automatic local backups")
        self.auto_backup_row.set_active(bool(settings.get("automatic_backups", False)))
        backup.add(self.auto_backup_row)

        self.thumbnail_row = Adw.SwitchRow(
            title="Extract local thumbnails",
            subtitle="Create a poster frame for completed media files",
        )
        set_accessible_label(self.thumbnail_row, "Extract local thumbnails")
        self.thumbnail_row.set_active(bool(settings.get("extract_thumbnails", True)))
        backup.add(self.thumbnail_row)

        self.include_queue_row = Adw.SwitchRow(
            title="Include unfinished downloads",
            subtitle="Export and import queue entries with schedules, mirrors, and categories",
        )
        set_accessible_label(self.include_queue_row, "Include unfinished downloads")
        backup.add(self.include_queue_row)

        self.include_history_row = Adw.SwitchRow(
            title="Include download history",
            subtitle="Export and import local history records",
        )
        set_accessible_label(self.include_history_row, "Include download history")
        backup.add(self.include_history_row)
        add_action_row(backup, "Export settings", "Save settings to a JSON file", "Export…", self._on_export_settings)
        add_action_row(backup, "Import settings", "Load settings from a JSON file", "Import…", self._on_import_settings)
        add_action_row(
            backup, "Previous backup", "Restore the most recent settings backup",
            "Restore", self._on_restore_settings_backup,
        )

        appearance = Adw.PreferencesGroup(
            title="Appearance",
            description="Accent, row density, and motion follow your choice immediately.",
        )
        accent_row = Adw.ComboRow(
            title="Accent", model=Gtk.StringList.new(tuple(ACCENTS))
        )
        set_accessible_label(accent_row, "Accent color")
        accent_row.set_selected(
            ACCENTS.index(settings.get("accent", "system"))
            if settings.get("accent", "system") in ACCENTS else 0
        )
        appearance.add(accent_row)

        density_row = Adw.ComboRow(
            title="Row density", model=Gtk.StringList.new(tuple(DENSITIES))
        )
        set_accessible_label(density_row, "Row density")
        density_row.set_selected(
            DENSITIES.index(settings.get("density", "comfortable"))
            if settings.get("density", "comfortable") in DENSITIES else 0
        )
        appearance.add(density_row)

        reduced_motion_row = Adw.SwitchRow(title="Reduced motion")
        set_accessible_label(reduced_motion_row, "Reduced motion")
        reduced_motion_row.set_active(bool(settings.get("reduced_motion", False)))
        appearance.add(reduced_motion_row)

        mini_window_row = Adw.SwitchRow(
            title="Mini window",
            subtitle="Hide the sidebar and use a compact window",
        )
        set_accessible_label(mini_window_row, "Mini window")
        mini_window_row.set_active(bool(settings.get("mini_window", False)))
        appearance.add(mini_window_row)

        clipboard_row = Adw.SwitchRow(
            title="Monitor clipboard for links",
            subtitle="Offer to download HTTP(S) links you copy (local only)",
        )
        set_accessible_label(clipboard_row, "Monitor clipboard for links")
        clipboard_row.set_active(bool(settings.get("monitor_clipboard", False)))
        appearance.add(clipboard_row)

        def preview_appearance(*_args: object) -> None:
            self._apply_appearance({
                "accent": ACCENTS[accent_row.get_selected()],
                "density": DENSITIES[density_row.get_selected()],
                "reduced_motion": reduced_motion_row.get_active(),
            })
            self.mini_window = mini_window_row.get_active()
            self.monitor_clipboard = clipboard_row.get_active()
            self._apply_window_mode()

        accent_row.connect("notify::selected", preview_appearance)
        density_row.connect("notify::selected", preview_appearance)
        reduced_motion_row.connect("notify::active", preview_appearance)
        page.add(appearance)

        shortcuts_group = Adw.PreferencesGroup(
            title="Keyboard shortcuts",
            description="Use GTK accelerator syntax, for example Ctrl+Alt+n."
        )
        binding_entries: dict[str, Adw.EntryRow] = {}
        bindings = _effective_bindings()
        for action_name, accelerator in bindings.items():
            row = Adw.EntryRow(title=action_name.replace("-", " ").title())
            set_accessible_label(row, f"Shortcut for {action_name}")
            row.set_text(accelerator)
            binding_entries[action_name] = row
            shortcuts_group.add(row)

        page.add(downloads)
        page.add(visibility)
        page.add(diagnostics)
        page.add(backup)
        page.add(shortcuts_group)

        # Routing rules get their own preferences page. Rules are ordered,
        # can be disabled, and can carry a per-rule destination and category.
        rules_group = Adw.PreferencesGroup(
            title="Routing rules",
            description=(
                "The first matching enabled rule chooses the download folder. "
                "A destination entered in the Add dialog always overrides these rules."
            ),
        )
        page.add(rules_group)
        rules: list[dict[str, object]] = [
            {
                "pattern": str(rule.get("pattern", "")),
                "enabled": bool(rule.get("enabled", True)),
                "destination": rule.get("destination"),
                "category": rule.get("category"),
            }
            for rule in load_settings().get("routing_rules", [])
        ]
        rule_host = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        rules_group.add(rule_host)

        def persist_rules() -> None:
            try:
                current = load_settings()
                current["routing_rules"] = rules
                save_settings(current)
            except (OSError, ValueError) as exc:
                self.toast_overlay.add_toast(
                    Adw.Toast.new(f"Could not save routing rules: {exc}")
                )

        def move_rule(index: int, delta: int) -> None:
            target = index + delta
            if 0 <= target < len(rules):
                rules[index], rules[target] = rules[target], rules[index]
                persist_rules()
                render_rules()

        def remove_rule(index: int) -> None:
            rules.pop(index)
            persist_rules()
            render_rules()

        def add_rule() -> None:
            rules.append({
                "pattern": "*", "enabled": True, "destination": None, "category": None,
            })
            persist_rules()
            render_rules()

        def render_rules() -> None:
            child = rule_host.get_first_child()
            while child is not None:
                following = child.get_next_sibling()
                rule_host.remove(child)
                child = following
            for index, rule in enumerate(rules):
                group = Adw.PreferencesGroup(title=f"Rule {index + 1}")
                pattern_row = Adw.EntryRow(title="Filename pattern")
                set_accessible_label(pattern_row, f"Routing pattern for rule {index + 1}")
                pattern_row.set_text(str(rule.get("pattern", "")))
                pattern_row.connect("changed", lambda _row, r=rule: (
                    r.__setitem__("pattern", _row.get_text().strip()), persist_rules()
                ))
                group.add(pattern_row)

                destination_row = Adw.EntryRow(title="Destination folder (absolute)")
                set_accessible_label(destination_row, f"Destination for rule {index + 1}")
                destination_row.set_text(str(rule.get("destination") or ""))
                destination_row.connect("changed", lambda _row, r=rule: (
                    r.__setitem__("destination", _row.get_text().strip() or None), persist_rules()
                ))
                group.add(destination_row)

                category_row = Adw.ComboRow(
                    title="Category", model=Gtk.StringList.new(("Any",) + CATEGORIES),
                )
                set_accessible_label(category_row, f"Category for rule {index + 1}")
                selected = rule.get("category")
                category_row.set_selected(
                    CATEGORIES.index(selected) + 1 if selected in CATEGORIES else 0
                )
                category_row.connect("notify::selected", lambda _row, _pspec, r=rule: (
                    r.__setitem__(
                        "category",
                        (CATEGORIES[_row.get_selected() - 1]
                         if 0 < _row.get_selected() <= len(CATEGORIES) else None),
                    ),
                    persist_rules(),
                ))
                group.add(category_row)

                enabled_row = Adw.SwitchRow(title="Enabled")
                set_accessible_label(enabled_row, f"Enable rule {index + 1}")
                enabled_row.set_active(bool(rule.get("enabled", True)))
                enabled_row.connect("notify::active", lambda _row, _pspec, r=rule: (
                    r.__setitem__("enabled", _row.get_active()), persist_rules()
                ))
                group.add(enabled_row)

                actions = Adw.ActionRow()
                for icon, tooltip, accessible, handler in (
                    ("go-up-symbolic", "Move rule up", f"Move rule {index + 1} up",
                     lambda *_a, i=index: move_rule(i, -1)),
                    ("go-down-symbolic", "Move rule down", f"Move rule {index + 1} down",
                     lambda *_a, i=index: move_rule(i, 1)),
                    ("user-trash-symbolic", "Delete rule", f"Delete rule {index + 1}",
                     lambda *_a, i=index: remove_rule(i)),
                ):
                    button = Gtk.Button.new_from_icon_name(icon)
                    button.set_tooltip_text(tooltip)
                    set_accessible_label(button, accessible)
                    button.add_css_class("flat")
                    button.set_valign(Gtk.Align.CENTER)
                    button.connect("clicked", handler)
                    actions.add_suffix(button)
                group.add(actions)
                rule_host.append(group)

            add_group = Adw.PreferencesGroup()
            add_row = Adw.ActionRow(
                title="Add a rule",
                subtitle="Match filenames with * wildcards, for example *.mp4",
            )
            add_button = Gtk.Button(label="Add rule", valign=Gtk.Align.CENTER)
            set_accessible_label(add_button, "Add a routing rule")
            add_button.connect("clicked", lambda *_a: add_rule())
            add_row.add_suffix(add_button)
            add_group.add(add_row)
            rule_host.append(add_group)

        render_rules()

        def save_current(*_args: object) -> None:
            selected = level.get_selected()
            if selected >= len(_DIAGNOSTIC_LEVELS):
                return
            diagnostics_level = _DIAGNOSTIC_LEVELS[selected]
            try:
                save_settings({
                    "download_directory": str(self.download_directory),
                    "diagnostics_level": diagnostics_level,
                    "max_concurrent_downloads": concurrency.get_value_as_int(),
                    "notifications_enabled": notifications.get_active(),
                    "network_aware": network_aware_row.get_active(),
                    "accent": ACCENTS[accent_row.get_selected()],
                    "density": DENSITIES[density_row.get_selected()],
                    "reduced_motion": reduced_motion_row.get_active(),
                    "mini_window": mini_window_row.get_active(),
                    "monitor_clipboard": clipboard_row.get_active(),
                    "hidden_file_types": [
                        key for key, row in visibility_rows.items() if row.get_active()
                    ],
                    "download_rate_limit_kbps": rate_limit.get_value_as_int(),
                    "connections_per_download": connections_row.get_value_as_int(),
                    "proxy_url": proxy_row.get_text().strip(),
                    "automatic_backups": self.auto_backup_row.get_active(),
                    "extract_thumbnails": self.thumbnail_row.get_active(),
                    "routing_rules": load_settings().get("routing_rules", []),
                    "key_bindings": {
                        action: row.get_text().strip()
                        for action, row in binding_entries.items()
                    },
                })
                configure_logging(diagnostics_level)
                preview_appearance()
                self.network_aware = network_aware_row.get_active()
                self.max_concurrent_downloads = concurrency.get_value_as_int()
                self.notifications_enabled = notifications.get_active()
                self.hidden_file_types = {
                    key for key, row in visibility_rows.items() if row.get_active()
                }
                self._apply_category_filter()
                self._refresh_sidebar_counts()
                app = self.get_application()
                if app is not None:
                    for action, row in binding_entries.items():
                        app.set_accels_for_action(f"app.{action}", [row.get_text().strip()])
                self._start_next_downloads()
            except (OSError, ValueError) as exc:
                self.toast_overlay.add_toast(Adw.Toast.new(f"Could not save settings: {exc}"))
                return
            self.toast_overlay.add_toast(Adw.Toast.new("Settings saved."))

        level.connect("notify::selected", save_current)
        concurrency.connect("notify::value", save_current)
        rate_limit.connect("notify::value", save_current)
        connections_row.connect("notify::value", save_current)
        proxy_row.connect("notify::changed", save_current)
        self.auto_backup_row.connect("notify::active", save_current)
        self.thumbnail_row.connect("notify::active", save_current)
        notifications.connect("notify::active", save_current)
        for row in visibility_rows.values():
            row.connect("notify::active", save_current)
        window.present()

    def forget_duplicate_choice(self) -> None:
        try:
            clear_remembered_duplicate_action()
        except OSError as exc:
            self.toast_overlay.add_toast(Adw.Toast.new(f"Could not forget duplicate choice: {exc}"))
            return
        self.toast_overlay.add_toast(Adw.Toast.new("Remembered duplicate choice cleared."))

    def _choose_settings_file(self, *, save: bool) -> None:
        chooser = Gtk.FileChooserNative.new(
            "Export MediaGrab settings" if save else "Import MediaGrab settings",
            self,
            Gtk.FileChooserAction.SAVE if save else Gtk.FileChooserAction.OPEN,
            "Export" if save else "Import",
            "Cancel",
        )
        if save:
            chooser.set_current_name("mediagrab-settings.json")

        def on_response(dialog: Gtk.FileChooserNative, response: int) -> None:
            if response != Gtk.ResponseType.ACCEPT:
                return
            selected = dialog.get_file()
            path = selected.get_path() if selected is not None else None
            if not path:
                self.toast_overlay.add_toast(Adw.Toast.new("Choose a local settings file."))
                return
            try:
                if save:
                    export_settings(
                        path,
                        include_queue=self.include_queue_row.get_active(),
                        include_history=self.include_history_row.get_active(),
                    )
                    message = "Settings exported."
                else:
                    self._confirm_settings_import(path)
                    return
            except (OSError, ValueError) as exc:
                self.toast_overlay.add_toast(Adw.Toast.new(f"Could not {'export' if save else 'import'} settings: {exc}"))
                return
            self.toast_overlay.add_toast(Adw.Toast.new(message))

        chooser.connect("response", on_response)
        chooser.show()

    def _confirm_settings_import(self, path: str) -> None:
        dialog = Adw.AlertDialog(
            heading="Import settings?",
            body="This replaces current preferences. A local backup is saved first. "
                 "Included queue and history entries will also be restored if selected.",
        )
        dialog.add_response("cancel", "Cancel")
        dialog.add_response("import", "Import")
        dialog.set_default_response("cancel")
        dialog.set_close_response("cancel")
        dialog.set_response_appearance("import", Adw.ResponseAppearance.DESTRUCTIVE)

        def on_response(_dialog: Adw.AlertDialog, response: str) -> None:
            if response != "import":
                return
            try:
                import_settings(
                    path,
                    restore_queue=self.include_queue_row.get_active(),
                    restore_history=self.include_history_row.get_active(),
                )
            except (OSError, ValueError) as exc:
                self.toast_overlay.add_toast(Adw.Toast.new(f"Could not import settings: {exc}"))
                return
            settings = load_settings()
            self.download_directory = Path(settings["download_directory"])
            self.max_concurrent_downloads = int(settings["max_concurrent_downloads"])
            self.notifications_enabled = bool(settings["notifications_enabled"])
            configure_logging(settings["diagnostics_level"])
            self._start_next_downloads()
            self.toast_overlay.add_toast(Adw.Toast.new(
                "Settings imported; a local backup was saved when previous settings existed."
            ))

        dialog.present(self)

    def _on_export_settings(self, _button: Gtk.Button) -> None:
        self._choose_settings_file(save=True)

    def _on_import_settings(self, _button: Gtk.Button) -> None:
        self._choose_settings_file(save=False)

    def _on_restore_settings_backup(self, _button: Gtk.Button) -> None:
        dialog = Adw.AlertDialog(
            heading="Restore previous settings?",
            body="This replaces current preferences with the local backup created before the last settings import.",
        )
        dialog.add_response("cancel", "Cancel")
        dialog.add_response("restore", "Restore")
        dialog.set_default_response("cancel")
        dialog.set_close_response("cancel")
        dialog.set_response_appearance("restore", Adw.ResponseAppearance.DESTRUCTIVE)

        def on_response(_dialog: Adw.AlertDialog, response: str) -> None:
            if response != "restore":
                return
            try:
                settings = restore_settings_backup()
                self.download_directory = Path(settings["download_directory"])
                self.max_concurrent_downloads = int(settings["max_concurrent_downloads"])
                self.notifications_enabled = bool(settings["notifications_enabled"])
                configure_logging(settings["diagnostics_level"])
                app = self.get_application()
                if app is not None:
                    for action, row in binding_entries.items():
                        app.set_accels_for_action(f"app.{action}", [row.get_text().strip()])
                self._start_next_downloads()
            except (OSError, ValueError) as exc:
                self.toast_overlay.add_toast(Adw.Toast.new(f"Could not restore settings backup: {exc}"))
                return
            self.toast_overlay.add_toast(Adw.Toast.new("Previous settings restored."))

        dialog.connect("response", on_response)
        dialog.present(self)

    def _on_copy_diagnostics(self, _button: Gtk.Button) -> None:
        try:
            contents = read_diagnostics()
            if not contents.strip():
                self.toast_overlay.add_toast(Adw.Toast.new("No diagnostics have been recorded yet."))
                return
            self.get_display().get_clipboard().set(contents)
        except OSError as exc:
            self.toast_overlay.add_toast(Adw.Toast.new(f"Could not read diagnostics: {exc}"))
            return
        self.toast_overlay.add_toast(Adw.Toast.new("Redacted diagnostics copied to the clipboard."))

    def _on_choose_destination(self, _button: Gtk.Button) -> None:
        dialog = Gtk.FileChooserNative.new(
            "Choose download folder", self, Gtk.FileChooserAction.SELECT_FOLDER,
            "Select", "Cancel",
        )
        try:
            dialog.set_current_folder(Gio.File.new_for_path(str(self.download_directory)))
        except (GLib.Error, TypeError):
            pass
        dialog.connect("response", self._on_destination_response)
        dialog.show()

    def _on_destination_response(self, dialog: Gtk.FileChooserNative, response: int) -> None:
        try:
            if response != Gtk.ResponseType.ACCEPT:
                return
            selected = dialog.get_file()
            path = selected.get_path() if selected is not None else None
            if not path:
                self.toast_overlay.add_toast(Adw.Toast.new("Could not read the selected folder."))
                return
            new_directory = Path(path)
            try:
                settings = load_settings()
                save_settings({
                    "download_directory": str(new_directory),
                    "diagnostics_level": settings["diagnostics_level"],
                    "max_concurrent_downloads": settings["max_concurrent_downloads"],
                    "notifications_enabled": settings["notifications_enabled"],
                    "hidden_file_types": settings.get("hidden_file_types", ["documents"]),
                })
            except (OSError, ValueError) as exc:
                self.toast_overlay.add_toast(Adw.Toast.new(f"Could not save download folder: {exc}"))
                return
            self.download_directory = new_directory
            self.toast_overlay.add_toast(Adw.Toast.new("Download folder updated."))
        finally:
            dialog.destroy()

    def _restore_queue(self) -> None:
        for entry in load_queue():
            url = entry["url"]
            try:
                task = create_download_task(url, entry.get("destination") or self.download_directory, audio_url=entry.get("audio_url"), subtitle_url=entry.get("subtitle_url"), expected_checksum=entry.get("expected_checksum"), output_format=entry.get("output_format"), dash_video_stream_index=entry.get("dash_video_stream_index"), max_bytes_per_second=_effective_rate_limit(entry.get("speed_limit_kbps")), connections=_connections_per_download(), proxy_url=_proxy_url(), filename=entry.get("filename"), audio_only=bool(entry.get("audio_only", False)), source_page_url=entry.get("source_page_url"))
            except ValueError:
                continue
            row = DownloadRow(
                self, url, task,
                audio_url=entry.get("audio_url"),
                subtitle_url=entry.get("subtitle_url"),
                expected_checksum=entry.get("expected_checksum"),
                replacement_target=entry.get("replacement_target"),
                replacement_signature=entry.get("replacement_signature"),
                filename=entry.get("filename"),
                expected_size=entry.get("expected_size"),
                estimated_size=entry.get("estimated_size"),
                category=entry.get("category"),
                start_at=entry.get("start_at"),
                mirrors=entry.get("mirrors"),
                destination=entry.get("destination"),
                task_id=entry.get("task_id"),
            )
            row.mirror_index = int(entry.get("mirror_index", 0))
            row.speed_limit_kbps = entry.get("speed_limit_kbps")
            row.resume_urls = [
                value for value in entry.get("resume_urls", [])
                if is_valid_http_url(value)
            ][:10]
            row.repeat = entry.get("repeat")
            is_candidate = entry.get("candidate") is True
            row.interrupted_recorded = entry.get("interrupted_recorded") is True
            persisted_state = entry.get("state")
            restored_state = restored_queue_state(
                persisted_state, candidate=is_candidate, start_at=row.start_at
            )
            row.finish(restored_state)
            self._rows.append(row)
            self.list_box.append(row)
        self._update_count()
        self._persist_queue()

    def _update_count(self) -> None:
        self._refresh_queue_controls()
        self._refresh_sidebar_counts()
        self._apply_category_filter()

    def _on_category_toggled(self, button: Gtk.ToggleButton, name: str) -> None:
        if not button.get_active():
            return
        self.active_category = name
        self._show_download_content()
        for other_name, other in self.category_buttons.items():
            if other_name != name:
                other.set_active(False)
        self._apply_category_filter()

    def _matching_rows(self) -> list[DownloadRow]:
        query = self.search_entry.get_text().strip().casefold()
        return [
            row for row in self._rows
            if (self.active_status == "All" or _download_status_group(row) == self.active_status)
            and (self.active_category == "All" or row.category == self.active_category)
            and not is_hidden_download(row.filename, row.file_type, self.hidden_file_types, source_url=row.url)
            and (not query or query in row._search_text or query in row.status_label.get_text().casefold())
        ]

    def _update_row_visibility(self) -> None:
        matching = self._matching_rows()
        shown = set(matching[:self.visible_limit])
        for row in self._rows:
            row.set_visible(row in shown)
        remaining = len(matching) - len(shown)
        self._update_empty_state(len(matching))
        self.show_more_button.set_visible(remaining > 0)
        self.show_more_button.set_label(
            f"Show more ({remaining} remaining)" if remaining else "Show more"
        )

    def _on_show_more(self, _button: Gtk.Button) -> None:
        self.visible_limit += QUEUE_PAGE_SIZE
        self._update_row_visibility()

    def _apply_category_filter(self) -> None:
        self.visible_limit = QUEUE_PAGE_SIZE
        self._update_row_visibility()

    def _on_search_changed(self, _entry: Gtk.SearchEntry) -> None:
        self.visible_limit = QUEUE_PAGE_SIZE
        self._update_row_visibility()

    def _focus_search(self) -> None:
        """Open the compact search popover and move keyboard focus into it."""
        self.search_popover.popup()
        GLib.idle_add(lambda: (self.search_entry.grab_focus(), False)[1])

    def show_remove_options(self, row: DownloadRow) -> None:
        """Offer queue-only removal or removal with local-file cleanup."""
        completed = row.status_label.get_text() == "Completed"
        delete_label = "Delete downloaded file" if completed else "Delete partial data"
        body = (
            "The completed file will be permanently deleted from disk."
            if completed else
            "Any resumable partial data for this download will be permanently deleted."
        )
        dialog = Adw.AlertDialog(heading="Remove download?", body=body)
        dialog.add_response("cancel", "Cancel")
        dialog.add_response("remove", "Remove from queue")
        dialog.add_response("delete", delete_label)
        dialog.set_default_response("cancel")
        dialog.set_close_response("cancel")
        dialog.set_response_appearance("delete", Adw.ResponseAppearance.DESTRUCTIVE)

        def on_response(_dialog: Adw.AlertDialog, response: str) -> None:
            if response == "remove":
                self.remove_download(row)
            elif response == "delete":
                self.remove_download(row, delete_files=True)

        dialog.connect("response", on_response)
        dialog.present(self)

    def remove_download(self, row: DownloadRow, *, delete_files: bool = False) -> None:
        """Remove one queue row, optionally deleting completed or partial data."""
        if row not in self._rows:
            return
        row.delete_after_cancel = delete_files
        if row in self._active_downloads:
            if row.remove_after_cancel:
                return
            row.remove_after_cancel = True
            row.remove_button.set_sensitive(False)
            row.cancel_button.set_sensitive(False)
            row.status_label.set_text("Cancelling…")
            self.cancel_download(row)
            self.toast_overlay.add_toast(Adw.Toast.new(
                "Stopping the download before removing it…"
            ))
            return
        if row in self._pending_downloads:
            self._pending_downloads.remove(row)
        self._remove_queue_row(row, delete_files=delete_files)

    def remove_from_history(self, row: DownloadRow) -> None:
        """Remove a completed item's history record and queue row without deleting its file."""
        if row not in self._rows or row.status_label.get_text() != "Completed":
            return
        target = row.output_path
        if target is None:
            target = Path(row.destination_override or self.download_directory) / row.filename
        target_key = target.absolute()
        try:
            save_history([
                entry for entry in load_history()
                if (Path(str(entry["destination"])) / str(entry["filename"])).absolute() != target_key
            ])
        except (OSError, ValueError, KeyError, TypeError) as exc:
            self.toast_overlay.add_toast(Adw.Toast.new(f"Could not remove history record: {exc}"))
            return
        self._remove_queue_row(
            row, toast_message="Removed from history. The downloaded file was kept."
        )

    def _delete_row_files(self, row: DownloadRow) -> str:
        if row.output_path is not None:
            target = row.output_path
            if target.is_symlink():
                raise OSError("The completed output is a symbolic link; it was not deleted.")
            if target.exists():
                if not target.is_file():
                    raise OSError("The completed output is not a regular file; it was not deleted.")
                target.unlink()
            # Keep the completed history record when its output is deleted.
            # History describes what was downloaded; it is not a live inventory
            # of files. The history view and duplicate prompt can then explain
            # that the original path is no longer present instead of forgetting
            # the completed transfer entirely.
            return "Downloaded file deleted. Its history entry was kept."

        partial = getattr(row.task, "partial_path", None)
        removed = 0
        if isinstance(partial, Path):
            candidates = [
                partial,
                partial.with_name(partial.name + ".json"),
                partial.with_name(partial.name + ".segments.json"),
                *partial.parent.glob(partial.name + ".seg*"),
            ]
            for candidate in candidates:
                if candidate.is_symlink():
                    continue
                if candidate.is_file():
                    candidate.unlink()
                    removed += 1
        return "Partial download data deleted." if removed else "No partial data remained."

    def _remove_queue_row(
        self, row: DownloadRow, *, delete_files: bool = False, toast_message: str | None = None
    ) -> None:
        if row not in self._rows:
            return
        file_message = None
        if delete_files:
            try:
                file_message = self._delete_row_files(row)
            except OSError as exc:
                row.delete_after_cancel = False
                self.toast_overlay.add_toast(Adw.Toast.new(f"Could not delete local data: {exc}"))
                return
        self._rows.remove(row)
        self.list_box.remove(row)
        self._update_count()
        self._update_batch_label()
        self._persist_queue()
        message = toast_message or file_message or "Item removed from the queue. Local files were kept."
        self.toast_overlay.add_toast(Adw.Toast.new(message))

    def _on_clear_completed(self, _button: Gtk.Button) -> None:
        # Partition once instead of repeatedly calling list.remove(), which
        # scans the remaining queue for every completed row (quadratic work).
        completed: list[DownloadRow] = []
        remaining: list[DownloadRow] = []
        for row in self._rows:
            if row.status_label.get_text() == "Completed":
                completed.append(row)
            else:
                remaining.append(row)
        if not completed:
            return
        self._rows = remaining
        for row in completed:
            self.list_box.remove(row)
        self._update_count()
        self._persist_queue()
        self.toast_overlay.add_toast(Adw.Toast.new(
            f"Removed {len(completed)} completed download" + ("" if len(completed) == 1 else "s") + " from the list."
        ))

    def _record_task_transition(
        self, row: DownloadRow, state: str, **changes: object
    ) -> None:
        """Persist a guarded lifecycle transition independently of queue snapshots."""
        try:
            if self._task_manager is None:
                self._task_manager = TaskManager()
            manager = self._task_manager
            record = manager.get(row.task_id)
            if record is None:
                initial_state = (
                    "Scheduled"
                    if row.status_label.get_text() == "Scheduled"
                    else "Queued"
                )
                manager.submit(
                    row.url,
                    task_id=row.task_id,
                    payload={
                        "filename": row.filename,
                        "category": row.category,
                    },
                    output_path=str(
                        row.destination_override or self.download_directory
                    ),
                    engine=(
                        "ffmpeg" if isinstance(row.task, MediaStreamTask) else "http"
                    ),
                )
                record = manager.get(row.task_id)
                if record is not None and initial_state == "Scheduled":
                    manager.transition(row.task_id, "Scheduled")
            if record is None:
                raise RuntimeError("task record could not be created")
            if record["state"] != state:
                manager.transition(row.task_id, state, **changes)
        except Exception as exc:
            _LOG.warning(
                "Could not record task lifecycle transition (%s -> %s): %s",
                row.task_id, state, exc,
            )

    def _persist_queue(self) -> None:
        # Completed items are history only; unfinished items are restored as retryable.
        entries: list[dict[str, str | bool | int]] = []
        ledger_entries: list[dict[str, object]] = []
        for row in self._rows:
            state = row.status_label.get_text()
            entry: dict[str, str | bool] = {
                "task_id": row.task_id,
                "url": row.url,
                **({"audio_url": row.audio_url} if row.audio_url else {}),
                **({"subtitle_url": row.subtitle_url} if row.subtitle_url else {}),
                **({"expected_checksum": row.expected_checksum} if row.expected_checksum else {}),
                **({"output_format": row.output_format} if row.output_format else {}),
                **({"filename": row.filename} if row.filename else {}),
                **({"expected_size": row.expected_size} if row.expected_size is not None else {}),
                **({"estimated_size": row.estimated_size} if row.estimated_size is not None else {}),
                "category": row.category,
                **({"mirrors": row.mirrors} if row.mirrors else {}),
                **({"destination": row.destination_override} if row.destination_override else {}),
                **({"audio_only": True} if row.audio_only else {}),
                **({"batch_id": row.batch_id} if row.batch_id else {}),
                **({"mirror_index": row.mirror_index} if row.mirror_index else {}),
                **({"resume_urls": row.resume_urls} if row.resume_urls else {}),
                **({"speed_limit_kbps": row.speed_limit_kbps} if row.speed_limit_kbps is not None else {}),
                **({"start_at": row.start_at} if row.start_at else {}),
                **({"repeat": row.repeat} if row.repeat else {}),
                **({"dash_video_stream_index": row.dash_video_stream_index} if row.dash_video_stream_index is not None else {}),
            }
            if state == "Detected":
                entry["candidate"] = True
            if state in {"Scheduled", "Paused", "Failed", "Cancelled", "Completed"}:
                entry["state"] = state
            elif state != "Detected":
                # Any in-flight or queued attempt becomes Interrupted on restart.
                entry["state"] = "Interrupted"
            if state == "Interrupted" and row.interrupted_recorded:
                entry["interrupted_recorded"] = True
            if row.replacement_target and row.replacement_signature:
                entry["replacement_target"] = row.replacement_target
                entry["replacement_signature"] = row.replacement_signature
            if state != "Completed":
                entries.append(entry)
            if state != "Detected":
                if row in self._active_downloads:
                    ledger_state = "Running"
                elif row in self._pending_downloads:
                    ledger_state = "Queued"
                elif state in {"Queued", "Scheduled", "Paused", "Interrupted", "Failed", "Cancelled", "Completed"}:
                    ledger_state = state
                else:
                    ledger_state = "Interrupted"
                ledger_entry: dict[str, object] = dict(entry)
                ledger_entry["ledger_state"] = ledger_state
                ledger_entry["bytes_received"] = max(0, int(row.transferred_bytes))
                ledger_entry["expected_bytes"] = row.expected_size
                ledger_entry["ledger_destination"] = str(
                    row.output_path.parent
                    if state == "Completed" and row.output_path is not None
                    else getattr(row.task, "destination", row.destination_override or self.download_directory)
                )
                if state == "Completed" and row.output_path is not None:
                    ledger_entry["ledger_filename"] = row.output_path.name
                    try:
                        completed_size = row.output_path.stat().st_size
                    except OSError:
                        completed_size = None
                    if completed_size is not None:
                        ledger_entry["bytes_received"] = completed_size
                        ledger_entry["expected_bytes"] = completed_size
                ledger_entries.append(ledger_entry)
        try:
            save_queue(entries)
        except OSError as exc:
            self.toast_overlay.add_toast(
                Adw.Toast.new(f"Could not save queue state: {exc}")
            )
        try:
            if self._task_manager is None:
                self._task_manager = TaskManager()
            self._task_manager.sync_queue_snapshot(ledger_entries)
        except Exception as exc:
            _LOG.warning("Could not synchronize durable task ledger: %s", exc)

    def _make_empty_state(self) -> Gtk.Widget:
        page = Adw.StatusPage()
        page.set_icon_name(APP_ID + "-symbolic")
        page.set_title(_("Nothing queued"))
        page.set_description(
            "Add a direct file URL, an HLS/DASH manifest, or capture a download in your browser."
        )
        actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        actions.set_halign(Gtk.Align.CENTER)

        add_button = Gtk.Button(label="Add URL")
        add_button.add_css_class("suggested-action")
        set_accessible_label(add_button, "Add a download URL from the empty state")
        add_button.connect("clicked", self._on_add_clicked)
        actions.append(add_button)

        show_all_button = Gtk.Button(label="Show all downloads")
        show_all_button.add_css_class("flat")
        set_accessible_label(show_all_button, "Show all downloads")
        show_all_button.connect("clicked", self._on_show_all_clicked)
        actions.append(show_all_button)

        page.set_child(actions)
        self._empty_page = page
        self._empty_add_button = add_button
        self._empty_show_all_button = show_all_button
        show_all_button.set_visible(False)
        return page

    def _on_show_all_clicked(self, _button: Gtk.Button) -> None:
        self.search_entry.set_text("")
        self.status_buttons["All"].set_active(True)
        for button in self.category_buttons.values():
            button.set_active(False)
        self.active_category = "All"
        self._apply_category_filter()

    def _update_empty_state(self, matching_count: int) -> None:
        filtered = (
            bool(self.search_entry.get_text().strip())
            or self.active_category != "All"
            or self.active_status != "All"
        )
        no_matches = bool(self._rows) and filtered and matching_count == 0
        hidden_only = bool(self._rows) and not filtered and matching_count == 0
        if hidden_only:
            self._empty_page.set_title(_("Files hidden by settings"))
            self._empty_page.set_description(
                "Change File visibility in Settings to show hidden documents, images, and other files."
            )
        elif no_matches:
            self._empty_page.set_title(_("No matching downloads"))
            self._empty_page.set_description(
                "No downloads match the current search or filters."
            )
        else:
            self._empty_page.set_title(_("Nothing queued"))
            self._empty_page.set_description(
                "Add a direct file URL, an HLS/DASH manifest, or capture a download in your browser."
            )
        self._empty_add_button.set_visible(not no_matches)
        self._empty_show_all_button.set_visible(no_matches)

    def _present_form_dialog(
        self,
        title: str,
        responses: list[tuple[str, str, str | None]],
        content: Gtk.Widget,
        on_response: object,
        *,
        width: int = 480,
        height: int | None = None,
    ) -> None:
        """Present a complex form as an Adw.Dialog with standard header actions."""
        dialog = Adw.Dialog(title=title)
        available_width = self.get_width()
        dialog.set_content_width(
            min(width, max(280, available_width - 32))
            if available_width > 0 else width
        )
        if height is not None:
            dialog.set_content_height(height)
        view = Adw.ToolbarView()
        header = Adw.HeaderBar()
        header.set_title_widget(Adw.WindowTitle(title=title))
        header.set_show_start_title_buttons(False)
        header.set_show_end_title_buttons(False)
        for response_id, label, appearance in responses:
            button = Gtk.Button(label=label, valign=Gtk.Align.CENTER)
            if appearance == "suggested":
                button.add_css_class("suggested-action")
            elif appearance == "destructive":
                button.add_css_class("destructive-action")
            def respond(
                _button: Gtk.Button,
                rid: str = response_id,
                current_dialog: Adw.Dialog = dialog,
                callback: object = on_response,
            ) -> None:
                should_close = callback(rid, current_dialog)  # type: ignore[operator]
                if should_close is not False:
                    current_dialog.close()

            button.connect("clicked", respond)
            if response_id == "cancel":
                header.pack_start(button)
            else:
                header.pack_end(button)
        view.add_top_bar(header)
        scroller = Gtk.ScrolledWindow()
        scroller.set_vexpand(True)
        scroller.set_child(content)
        view.set_content(scroller)
        dialog.set_child(view)
        dialog.present(self)

    def _on_add_clicked(self, _button: Gtk.Button | None) -> None:
        group = Adw.PreferencesGroup(
            title="Download",
            description=(
                "Enter a direct file URL or an HLS/DASH manifest. "
                f"Files are saved to {self.download_directory}. "
                "HLS/DASH downloads require FFmpeg."
            ),
        )
        entry = Adw.EntryRow(title="Download URL")
        entry.set_input_purpose(Gtk.InputPurpose.URL)
        entry.set_hexpand(True)
        set_accessible_label(entry, "Download URL")
        paste_button = Gtk.Button(label="Paste", valign=Gtk.Align.CENTER)
        paste_button.set_tooltip_text("Paste a URL from the clipboard")
        paste_button.add_css_class("flat")
        paste_button.connect("clicked", self._on_paste_clipboard, entry)
        entry.add_suffix(paste_button)
        group.add(entry)

        filename_entry = Adw.EntryRow(title="Filename (optional)")
        set_accessible_label(filename_entry, "Output filename, optional")
        group.add(filename_entry)

        destination_preview = Gtk.Label()
        destination_preview.set_xalign(0)
        destination_preview.set_wrap(True)
        destination_preview.set_selectable(True)
        destination_preview.add_css_class("dim-label")
        destination_preview.set_margin_start(12)
        destination_preview.set_margin_end(12)

        def update_destination_preview(*_args: object) -> None:
            raw_url = entry.get_text().strip()
            if not is_valid_http_url(raw_url):
                destination_preview.set_text("Enter a URL to preview the saved filename and destination.")
                return
            if classify_media(raw_url) in {MediaKind.HLS, MediaKind.DASH}:
                destination_preview.set_text(
                    "Stream manifest detected · available quality and output choices will be shown before queueing."
                )
                return
            source_name = filename_from_url(raw_url)
            requested_name = filename_entry.get_text().strip()
            output_name = safe_output_filename(requested_name or source_name)
            if requested_name and Path(output_name).suffix == "":
                source_suffix = Path(source_name).suffix
                if source_suffix:
                    output_name += source_suffix
            raw_destination = destination_entry.get_text().strip()
            routing = _routing_rule(raw_url)
            chosen_destination = raw_destination or (
                str(routing["destination"]) if routing and routing.get("destination")
                else str(self.download_directory)
            )
            destination_preview.set_text(
                "Will be saved to\n" + str(Path(chosen_destination).expanduser() / output_name)
            )

        entry.connect("changed", update_destination_preview)
        filename_entry.connect("changed", update_destination_preview)

        # Keep the common path focused on the URL. Advanced fields remain
        # available without making every ordinary download feel like a form.
        advanced = Adw.ExpanderRow(
            title="Advanced options",
            subtitle="Scheduling, mirrors, checksum, and destination controls",
        )
        checksum_entry = Adw.EntryRow(title="Checksum (optional)")
        set_accessible_label(checksum_entry, "Optional checksum")
        advanced.add_row(checksum_entry)

        schedule_entry = Adw.EntryRow(title="Start at · YYYY-MM-DD HH:MM")
        set_accessible_label(schedule_entry, "Scheduled start time")
        advanced.add_row(schedule_entry)

        self.schedule_repeat_row = Adw.ComboRow(
            title="Repeat", model=Gtk.StringList.new(["Once", "Daily", "Weekly"]),
        )
        set_accessible_label(self.schedule_repeat_row, "Repeat schedule")
        advanced.add_row(self.schedule_repeat_row)

        mirror_entry = Gtk.TextView()
        mirror_entry.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        mirror_entry.set_left_margin(8)
        mirror_entry.set_right_margin(8)
        mirror_entry.set_top_margin(8)
        mirror_entry.set_bottom_margin(8)
        set_accessible_label(mirror_entry, "Mirror URLs, one per line")
        mirror_scroller = Gtk.ScrolledWindow()
        mirror_scroller.set_min_content_height(84)
        mirror_scroller.set_max_content_height(112)
        mirror_scroller.set_child(mirror_entry)
        mirror_scroller.set_hexpand(True)
        mirror_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        mirror_label = Gtk.Label(
            label="Mirror URLs · optional, one HTTP(S) URL per line"
        )
        mirror_label.set_xalign(0)
        mirror_label.add_css_class("dim-label")
        mirror_box.append(mirror_label)
        mirror_box.append(mirror_scroller)
        advanced.add_row(mirror_box)

        destination_entry = Adw.EntryRow(title="Save to folder")
        set_accessible_label(destination_entry, "Destination folder")
        browse_button = Gtk.Button.new_from_icon_name("folder-open-symbolic")
        browse_button.set_tooltip_text("Browse for a destination folder")
        set_accessible_label(browse_button, "Browse for a destination folder")
        browse_button.add_css_class("flat")
        browse_button.set_valign(Gtk.Align.CENTER)
        browse_button.connect(
            "clicked", self._on_add_destination_browse, destination_entry
        )
        destination_entry.add_suffix(browse_button)
        advanced.add_row(destination_entry)
        destination_entry.connect("changed", update_destination_preview)

        speed_limit_entry = Adw.EntryRow(title="Speed limit (KB/s, 0 = default)")
        set_accessible_label(speed_limit_entry, "Per-download speed limit")
        advanced.add_row(speed_limit_entry)
        group.add(advanced)

        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        content.set_margin_top(12)
        content.set_margin_bottom(12)
        content.set_margin_start(12)
        content.set_margin_end(12)
        content.append(group)
        content.append(destination_preview)
        update_destination_preview()

        def on_response(response: str, _dialog: Adw.Dialog) -> bool:
            return self._on_add_response(
                response, entry, checksum_entry, schedule_entry,
                mirror_entry, destination_entry, speed_limit_entry, filename_entry,
            )

        self._present_form_dialog(
            "Add a download",
            [
                ("cancel", "Cancel", None),
                ("add", "Download", "suggested"),
            ],
            content,
            on_response,
            width=640,
            height=620,
        )

    def _on_add_destination_browse(
        self, _button: Gtk.Button, entry: Adw.EntryRow
    ) -> None:
        chooser = Gtk.FileChooserNative.new(
            "Choose destination folder",
            self,
            Gtk.FileChooserAction.SELECT_FOLDER,
            "Select",
            "Cancel",
        )
        current = entry.get_text().strip() or str(self.download_directory)
        try:
            chooser.set_current_folder(Gio.File.new_for_path(current))
        except (GLib.Error, TypeError):
            pass

        def selected(dialog: Gtk.FileChooserNative, response: int) -> None:
            try:
                if response != Gtk.ResponseType.ACCEPT:
                    return
                chosen = dialog.get_file()
                path = chosen.get_path() if chosen is not None else None
                if path:
                    entry.set_text(path)
                else:
                    self.toast_overlay.add_toast(
                        Adw.Toast.new("Could not read the selected destination folder.")
                    )
            finally:
                dialog.destroy()

        chooser.connect("response", selected)
        chooser.show()

    def _on_paste_clipboard(self, _button: Gtk.Button, entry: Adw.EntryRow) -> None:
        """Read clipboard text only after the user explicitly presses Paste."""
        clipboard = self.get_display().get_clipboard()
        clipboard.read_text_async(None, self._on_clipboard_text_read, entry)

    def _on_clipboard_text_read(
        self, clipboard: object, result: object, entry: Adw.EntryRow
    ) -> None:
        try:
            value = clipboard.read_text_finish(result)  # type: ignore[attr-defined]
        except GLib.Error:
            self.toast_overlay.add_toast(Adw.Toast.new("Could not read text from the clipboard."))
            return
        url = value.strip() if isinstance(value, str) else ""
        if not url:
            self.toast_overlay.add_toast(Adw.Toast.new("The clipboard does not contain text."))
            return
        if not is_valid_http_url(url):
            self.toast_overlay.add_toast(Adw.Toast.new("The clipboard does not contain a valid credential-free HTTP(S) URL."))
            return
        entry.set_text(url)
        self.toast_overlay.add_toast(Adw.Toast.new("URL pasted. Review it before adding the download."))

    def _on_add_response(
        self, response: str, entry: Adw.EntryRow, checksum_entry: Adw.EntryRow,
        schedule_entry: Adw.EntryRow | None = None,
        mirror_entry: Gtk.TextView | None = None,
        destination_entry: Adw.EntryRow | None = None,
        speed_limit_entry: Adw.EntryRow | None = None,
        filename_entry: Adw.EntryRow | None = None,
    ) -> bool:
        if response != "add":
            return True

        url = entry.get_text().strip()
        if not is_valid_http_url(url):
            self.toast_overlay.add_toast(Adw.Toast.new("Enter a valid credential-free HTTP(S) URL."))
            entry.grab_focus()
            return False

        start_at: str | None = None
        if schedule_entry is not None:
            raw_schedule = schedule_entry.get_text().strip()
            if raw_schedule:
                try:
                    parse_schedule(raw_schedule)
                except ValueError as exc:
                    self.toast_overlay.add_toast(Adw.Toast.new(str(exc)))
                    schedule_entry.grab_focus()
                    return False
                start_at = raw_schedule
        speed_limit_kbps: int | None = None
        if speed_limit_entry is not None:
            raw_limit = speed_limit_entry.get_text().strip()
            if raw_limit:
                try:
                    speed_limit_kbps = int(raw_limit)
                    if speed_limit_kbps < 0:
                        raise ValueError("negative speed limit")
                except ValueError:
                    self.toast_overlay.add_toast(
                        Adw.Toast.new("Speed limit must be zero or a positive whole number of KB/s.")
                    )
                    speed_limit_entry.grab_focus()
                    return False
        mirror_text = ""
        if mirror_entry is not None:
            buffer = mirror_entry.get_buffer()
            start, end = buffer.get_bounds()
            mirror_text = buffer.get_text(start, end, True)
        mirrors = parse_mirrors(mirror_text) if mirror_text.strip() else None
        if mirror_text.strip() and not mirrors:
            self.toast_overlay.add_toast(
                Adw.Toast.new("Enter at least one valid HTTP(S) mirror URL.")
            )
            mirror_entry.grab_focus()
            return False
        destination = destination_entry.get_text().strip() or None if destination_entry else None
        repeat = (
            {"Daily": "daily", "Weekly": "weekly"}.get(
                self.schedule_repeat_row.get_selected_item().get_string()
            )
            if start_at else None
        )
        expected_checksum = checksum_entry.get_text().strip() or None
        filename = filename_entry.get_text().strip() or None if filename_entry else None

        # Manifest URLs enter the same manual-selection flow as browser-detected
        # candidates. Direct files continue straight into the download queue.
        if classify_media(url) in {MediaKind.HLS, MediaKind.DASH}:
            self.inspect_media_url(
                url,
                expected_checksum=expected_checksum,
                start_at=start_at,
                mirrors=mirrors,
                destination=destination,
                repeat=repeat,
                speed_limit_kbps=speed_limit_kbps,
                filename=filename,
            )
            return True

        return self._show_download_review(
            url,
            filename=filename,
            expected_checksum=expected_checksum,
            start_at=start_at,
            mirrors=mirrors,
            destination=destination,
            repeat=repeat,
            speed_limit_kbps=speed_limit_kbps,
        )

    def _show_download_review(
        self,
        url: str,
        *,
        filename: str | None = None,
        expected_checksum: str | None = None,
        start_at: str | None = None,
        mirrors: list[str] | None = None,
        destination: str | None = None,
        repeat: str | None = None,
        speed_limit_kbps: int | None = None,
        audio_url: str | None = None,
        audio_only: bool = False,
        output_format: str | None = None,
        expected_size: int | None = None,
        estimated_size: int | None = None,
        candidate_row: DownloadRow | None = None,
        source_page_url: str | None = None,
    ) -> bool:
        """Show a polished review before a direct or detected media download enters the queue."""
        routing = _routing_rule(url)
        chosen_destination = destination or (
            str(routing["destination"]) if routing and routing.get("destination")
            else str(self.download_directory)
        )
        destination_path = Path(chosen_destination).expanduser()
        if not destination_path.is_absolute() or not destination_path.is_dir():
            self.toast_overlay.add_toast(
                Adw.Toast.new("Choose an existing absolute destination folder.")
            )
            return False

        source_name = filename_from_url(url)
        output_name = safe_output_filename(filename or source_name)
        if filename and not Path(output_name).suffix:
            suffix = Path(source_name).suffix
            if suffix:
                output_name += suffix
        try:
            available_bytes = shutil.disk_usage(destination_path).free
            available_text = format_size(available_bytes)
        except OSError:
            available_bytes = None
            available_text = "Unavailable"

        group = Adw.PreferencesGroup(
            title="Download details",
            description="Check the selected media and choose where to save it.",
        )
        filename_row = Adw.EntryRow(title="File name")
        set_accessible_label(filename_row, "Download file name")
        filename_row.set_text(output_name)
        group.add(filename_row)

        destination_row = Adw.EntryRow(title="Save to folder")
        set_accessible_label(destination_row, "Download destination folder")
        destination_row.set_text(str(destination_path))
        browse_button = Gtk.Button.new_from_icon_name("folder-open-symbolic")
        browse_button.set_tooltip_text("Browse for a destination folder")
        set_accessible_label(browse_button, "Browse for a destination folder")
        browse_button.add_css_class("flat")
        browse_button.set_valign(Gtk.Align.CENTER)
        browse_button.connect("clicked", self._on_add_destination_browse, destination_row)
        destination_row.add_suffix(browse_button)
        group.add(destination_row)

        for label, value in (
            ("File type", output_format.upper() if output_format else file_type_label(url)),
            ("Source", redact_url(url)),
            *((("Audio source", redact_url(audio_url)),) if audio_url else ()),
            ("Available disk space", available_text),
        ):
            group.add(Adw.ActionRow(title=label, subtitle=value))
        resolved_estimate = (
            estimated_size if estimated_size is not None
            else candidate_row.estimated_size if candidate_row is not None else None
        )
        file_size_row = Adw.ActionRow(
            title="File size",
            subtitle=(
                format_size(expected_size) if expected_size is not None
                else "~" + format_size(resolved_estimate) if resolved_estimate is not None
                else "Size unavailable"
            ),
        )
        group.add(file_size_row)

        path_preview = Gtk.Label()
        path_preview.set_xalign(0)
        path_preview.set_wrap(True)
        path_preview.set_selectable(True)
        path_preview.add_css_class("dim-label")
        path_preview.set_margin_start(12)
        path_preview.set_margin_end(12)

        def update_path_preview(*_args: object) -> None:
            selected_name = safe_output_filename(filename_row.get_text().strip())
            selected_folder = Path(destination_row.get_text().strip()).expanduser()
            path_preview.set_text(str(selected_folder / selected_name))

        filename_row.connect("changed", update_path_preview)
        destination_row.connect("changed", update_path_preview)

        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        content.set_margin_top(18)
        content.set_margin_bottom(18)
        content.set_margin_start(18)
        content.set_margin_end(18)

        # A compact visual summary gives the dialog a clear hierarchy before
        # the editable fields, without hiding important details in a wizard.
        hero = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        hero.add_css_class("mg-review-hero")
        hero.set_margin_bottom(2)
        hero_icon_name = (
            "audio-x-generic-symbolic" if output_format in {"m4a", "mp3", "aac"}
            else "video-x-generic-symbolic" if output_format in {"mp4", "mkv", "webm"}
            else "folder-download-symbolic"
        )
        hero_icon = Gtk.Image.new_from_icon_name(hero_icon_name)
        hero_icon.set_pixel_size(32)
        hero_icon.add_css_class("mg-review-icon")
        hero.append(hero_icon)
        hero_text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
        hero_text.set_hexpand(True)
        hero_title = Gtk.Label(label="Ready to download")
        hero_title.set_xalign(0)
        hero_title.add_css_class("title-3")
        hero_subtitle = Gtk.Label(label=output_name)
        hero_subtitle.set_xalign(0)
        hero_subtitle.set_ellipsize(Pango.EllipsizeMode.MIDDLE)
        hero_subtitle.add_css_class("dim-label")
        hero_text.append(hero_title)
        hero_text.append(hero_subtitle)
        hero.append(hero_text)
        content.append(hero)
        content.append(group)

        advanced_group = Adw.PreferencesGroup()
        advanced = Adw.ExpanderRow(
            title="Advanced options",
            subtitle="Checksum, scheduling, mirrors and transfer limit",
        )
        checksum_entry = Adw.EntryRow(title="Checksum (optional)")
        set_accessible_label(checksum_entry, "Optional checksum")
        checksum_entry.set_text(expected_checksum or "")
        advanced.add_row(checksum_entry)

        schedule_entry = Adw.EntryRow(title="Start at · YYYY-MM-DD HH:MM")
        set_accessible_label(schedule_entry, "Scheduled start time")
        schedule_entry.set_text(start_at or "")
        advanced.add_row(schedule_entry)

        repeat_row = Adw.ComboRow(
            title="Repeat",
            model=Gtk.StringList.new(["Once", "Daily", "Weekly"]),
        )
        set_accessible_label(repeat_row, "Repeat schedule")
        repeat_row.set_selected({"daily": 1, "weekly": 2}.get(repeat or "", 0))
        advanced.add_row(repeat_row)

        mirror_entry = Gtk.TextView()
        mirror_entry.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        mirror_entry.set_left_margin(8)
        mirror_entry.set_right_margin(8)
        mirror_entry.set_top_margin(8)
        mirror_entry.set_bottom_margin(8)
        set_accessible_label(mirror_entry, "Mirror URLs, one per line")
        mirror_buffer = mirror_entry.get_buffer()
        mirror_buffer.set_text("\n".join(mirrors or []))
        mirror_scroller = Gtk.ScrolledWindow()
        mirror_scroller.set_min_content_height(76)
        mirror_scroller.set_max_content_height(104)
        mirror_scroller.set_child(mirror_entry)
        mirror_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        mirror_label = Gtk.Label(label="Mirror URLs · optional, one HTTP(S) URL per line")
        mirror_label.set_xalign(0)
        mirror_label.add_css_class("dim-label")
        mirror_box.append(mirror_label)
        mirror_box.append(mirror_scroller)
        advanced.add_row(mirror_box)

        speed_limit_entry = Adw.EntryRow(
            title="Speed limit (KB/s; blank = app default, 0 = unlimited)"
        )
        set_accessible_label(speed_limit_entry, "Per-download speed limit in kilobytes per second")
        speed_limit_entry.set_text(str(speed_limit_kbps) if speed_limit_kbps is not None else "")
        advanced.add_row(speed_limit_entry)
        advanced_group.add(advanced)
        content.append(advanced_group)

        destination_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        destination_card.add_css_class("card")
        destination_card.add_css_class("mg-review-destination")
        destination_card.set_margin_top(2)
        destination_label = Gtk.Label(label="FINAL FILE LOCATION")
        destination_label.set_xalign(0)
        destination_label.add_css_class("caption")
        destination_label.add_css_class("dim-label")
        path_preview.set_margin_start(0)
        path_preview.set_margin_end(0)
        path_preview.add_css_class("monospace")
        destination_card.append(destination_label)
        destination_card.append(path_preview)
        content.append(destination_card)
        update_path_preview()

        probed_review_size: int | None = None

        def confirm(response: str, _dialog: Adw.Dialog) -> bool:
            if response != "download":
                return True
            selected_name = safe_output_filename(filename_row.get_text().strip())
            if not selected_name:
                self.toast_overlay.add_toast(Adw.Toast.new("Enter a valid output filename."))
                filename_row.grab_focus()
                return False
            if not Path(selected_name).suffix and Path(source_name).suffix:
                selected_name += Path(source_name).suffix
            selected_folder = Path(destination_row.get_text().strip()).expanduser()
            if not selected_folder.is_absolute() or not selected_folder.is_dir():
                self.toast_overlay.add_toast(Adw.Toast.new("Choose an existing absolute destination folder."))
                destination_row.grab_focus()
                return False
            resolved_expected_size = (
                expected_size
                if expected_size is not None
                else candidate_row.expected_size if candidate_row is not None
                else probed_review_size
            )
            resolved_estimated_size = (
                resolved_estimate if resolved_expected_size is None else None
            )
            if resolved_expected_size is not None:
                try:
                    free_bytes = shutil.disk_usage(selected_folder).free
                except OSError as exc:
                    self.toast_overlay.add_toast(Adw.Toast.new(
                        f"Could not check free space: {exc}"
                    ))
                    destination_row.grab_focus()
                    return False
                if resolved_expected_size > free_bytes:
                    self.toast_overlay.add_toast(Adw.Toast.new(
                        f"Not enough free space: {format_size(resolved_expected_size)} required, "
                        f"{format_size(free_bytes)} available."
                    ))
                    destination_row.grab_focus()
                    return False
            selected_checksum = checksum_entry.get_text().strip() or None
            selected_schedule = schedule_entry.get_text().strip() or None
            if selected_schedule:
                try:
                    parse_schedule(selected_schedule)
                except ValueError as exc:
                    self.toast_overlay.add_toast(Adw.Toast.new(str(exc)))
                    schedule_entry.grab_focus()
                    return False
            selected_repeat = (
                {1: "daily", 2: "weekly"}.get(repeat_row.get_selected())
                if selected_schedule else None
            )
            raw_limit = speed_limit_entry.get_text().strip()
            selected_speed_limit: int | None = None
            if raw_limit:
                try:
                    selected_speed_limit = int(raw_limit)
                    if selected_speed_limit < 0:
                        raise ValueError
                except ValueError:
                    self.toast_overlay.add_toast(Adw.Toast.new(
                        "Speed limit must be zero or a positive whole number of KB/s."
                    ))
                    speed_limit_entry.grab_focus()
                    return False
            mirror_start, mirror_end = mirror_buffer.get_bounds()
            mirror_text = mirror_buffer.get_text(mirror_start, mirror_end, True)
            selected_mirrors = parse_mirrors(mirror_text) if mirror_text.strip() else None
            if mirror_text.strip() and not selected_mirrors:
                self.toast_overlay.add_toast(Adw.Toast.new(
                    "Enter at least one valid HTTP(S) mirror URL."
                ))
                mirror_entry.grab_focus()
                return False
            return self.add_download_url(
                url,
                audio_url=audio_url,
                audio_only=audio_only,
                output_format=output_format,
                expected_checksum=selected_checksum,
                filename=selected_name,
                start_at=selected_schedule,
                mirrors=selected_mirrors,
                destination=str(selected_folder),
                repeat=selected_repeat,
                speed_limit_kbps=selected_speed_limit,
                expected_size=resolved_expected_size,
                estimated_size=resolved_estimated_size,
                candidate_row=candidate_row,
                source_page_url=source_page_url or getattr(candidate_row, "source_page_url", None),
            )

        if expected_size is None and resolved_estimate is None:
            # Browser CORS can hide Content-Length even when the media server
            # exposes it to MediaGrab's native HTTP client. A direct
            # review-url handoff has no DetectedMediaRow, so probe the URL here
            # instead of leaving its confirmation dialog permanently unknown.
            if candidate_row is not None:
                self._start_candidate_size_probe(
                    candidate_row,
                    on_size=lambda size: file_size_row.set_subtitle(format_size(size)),
                )
            else:
                try:
                    review_probe_task = create_download_task(
                        url, destination_path, filename=output_name,
                        max_bytes_per_second=_rate_limit_bytes_per_second(),
                        connections=_connections_per_download(),
                        proxy_url=_proxy_url(),
                    )
                except (ValueError, OSError):
                    review_probe_task = None
                if isinstance(review_probe_task, DownloadTask):
                    def probe_review_size() -> None:
                        size = review_probe_task.probe_size()

                        def apply_review_size() -> bool:
                            nonlocal probed_review_size
                            if size is not None and size >= 0:
                                probed_review_size = size
                                file_size_row.set_subtitle(format_size(size))
                            return GLib.SOURCE_REMOVE

                        GLib.idle_add(apply_review_size)

                    threading.Thread(
                        target=probe_review_size,
                        daemon=True,
                        name="mediagrab-review-size-probe",
                    ).start()
        self._present_form_dialog(
            "Confirm download",
            [("cancel", "Cancel", None), ("download", "Download", "suggested")],
            content,
            confirm,
            width=640,
            height=520,
        )
        return True

    def inspect_media_url(
        self, url: str, filename: str | None = None, *,
        expected_checksum: str | None = None, start_at: str | None = None,
        mirrors: list[str] | None = None, destination: str | None = None,
        repeat: str | None = None, speed_limit_kbps: int | None = None,
        source_page_url: str | None = None,
    ) -> None:
        """Resolve a stream manifest off the GTK thread and present its available choices."""
        if not is_valid_http_url(url):
            self.toast_overlay.add_toast(Adw.Toast.new("Enter a valid credential-free HTTP(S) URL."))
            return
        log_event(_LOG, "manifest_inspection_started", url=url)
        self.toast_overlay.add_toast(Adw.Toast.new("Inspecting media manifest…"))

        def worker() -> None:
            try:
                result = inspect_manifest(url, source_page_url=source_page_url)
                GLib.idle_add(
                    self._show_manifest_choices, url, result, None, filename,
                    expected_checksum, start_at, mirrors, destination, repeat,
                    speed_limit_kbps, source_page_url,
                )
            except (ValueError, OSError) as exc:
                log_event(_LOG, "manifest_inspection_failed", level=40, url=url, error=str(exc))
                GLib.idle_add(
                    self._show_manifest_choices, url, None, str(exc), filename,
                    expected_checksum, start_at, mirrors, destination, repeat,
                    speed_limit_kbps, source_page_url,
                )

        threading.Thread(target=worker, daemon=True, name="mediagrab-inspect").start()

    def _show_manifest_choices(
        self, original_url: str, result: ManifestInspection | None,
        error: str | None, filename: str | None = None,
        expected_checksum: str | None = None, start_at: str | None = None,
        mirrors: list[str] | None = None, destination: str | None = None,
        repeat: str | None = None, speed_limit_kbps: int | None = None,
        source_page_url: str | None = None,
    ) -> bool:
        """Show every declared manifest stream as a detected item; never enqueue it."""
        if error or result is None:
            self.toast_overlay.add_toast(Adw.Toast.new("Could not inspect manifest: " + (error or "unknown error")))
            return GLib.SOURCE_REMOVE

        base_name = Path(filename or media_title_from_url(original_url)).stem or "media"
        detected = 0
        skipped = 0

        def present(url: str, *, label: str, output_format: str | None = None,
                    stream_index: int | None = None, audio_only: bool = False,
                    audio_url: str | None = None, metadata: str = "",
                    expected_size: int | None = None,
                    estimated_size: int | None = None) -> None:
            nonlocal detected, skipped
            if not url or not is_valid_http_url(url):
                skipped += 1
                return
            if any(
                row.url == url
                and row.status_label.get_text() == "Detected"
                and row.dash_video_stream_index == stream_index
                and row.audio_url == audio_url
                and row.audio_only == audio_only
                and row.output_format == output_format
                for row in self._rows
            ):
                skipped += 1
                return
            try:
                task = create_download_task(
                    url, destination or self.download_directory,
                    expected_checksum=expected_checksum,
                    output_format=output_format,
                    audio_url=audio_url,
                    dash_video_stream_index=stream_index,
                    max_bytes_per_second=_effective_rate_limit(speed_limit_kbps),
                    connections=_connections_per_download(),
                    proxy_url=_proxy_url(),
                    filename=f"{base_name} - {label}",
                    audio_only=audio_only,
                    source_page_url=source_page_url,
                )
            except ValueError:
                skipped += 1
                return
            row = DetectedMediaRow(
                self, url, task, audio_url=audio_url,
                expected_checksum=expected_checksum,
                start_at=start_at, mirrors=mirrors, destination=destination,
                speed_limit_kbps=speed_limit_kbps,
                filename=f"{base_name} - {label}",
            )
            row.repeat = repeat
            row.source_page_url = source_page_url
            if output_format is not None:
                # Direct subtitle URLs use the HTTP engine, which has no
                # container field of its own; preserve the explicit HLS
                # rendition format for review, retry and confirmation UI.
                row.output_format = output_format
            row.metadata.update(_browser_candidate_metadata(original_url))
            row.finish("Detected")
            detail = label + ((" · " + metadata) if metadata else "")
            kind = "subtitles" if label.casefold().startswith("subtitles") or output_format == "vtt" else (
                "audio" if audio_only or output_format == "m4a" else (
                    "video" if output_format == "mp4" else "file"
                )
            )
            row.set_detected_presentation(
                kind, detail,
                format_label=output_format if output_format == "vtt" else None,
            )
            if expected_size is not None and expected_size >= 0:
                row.expected_size = expected_size
            elif estimated_size is not None and estimated_size > 0:
                row.estimated_size = estimated_size
            self._rows.append(row)
            self.list_box.append(row)
            detected += 1

        if result.kind is MediaKind.HLS:
            variants = sorted(result.variants, key=lambda item: (item.height or 0, item.bandwidth or 0), reverse=True)
            for variant in variants:
                quality_label = f"{variant.height}p" if variant.height else (
                    str(round(variant.bandwidth / 1000)) + "kbps" if variant.bandwidth else "Video"
                )
                # A quality can have multiple playable language combinations.
                # Do not silently select only DEFAULT and hide the other audio.
                audio_choices = hls_audio_choices(variant, result.renditions)
                for selected_audio in audio_choices:
                    language = (
                        format_language_name(selected_audio.language)
                        or selected_audio.name
                        or "Unknown language"
                    ) if selected_audio else None
                    label = (
                        f"{quality_label} · {language}"
                        if language else quality_label
                    )
                    combined_size, combined_exact = combine_hls_size_estimate(
                        variant, selected_audio,
                    )
                    details = self._variant_label(variant).replace(
                        "Unknown resolution", "",
                    ).strip(" ·")
                    if selected_audio is not None:
                        details += " · Audio " + self._rendition_label(
                            selected_audio, "Audio",
                        )
                    if combined_size is not None:
                        prefix = "" if combined_exact else "~"
                        details += f" · Total {prefix}{format_size(combined_size)}"
                    present(
                        variant.url, label=label, output_format="mp4",
                        audio_url=selected_audio.url if selected_audio else None,
                        metadata=details,
                        expected_size=combined_size if combined_exact else None,
                        estimated_size=(
                            combined_size
                            if combined_size is not None and not combined_exact else None
                        ),
                    )
            if not variants and (result.has_video_stream or result.has_audio_stream):
                details = []
                if result.duration_seconds is not None:
                    duration_label = format_duration(result.duration_seconds)
                    if duration_label:
                        details.append("Duration " + duration_label)
                if result.segment_count is not None:
                    details.append(f"{result.segment_count} parts")
                audio_only = result.has_audio_stream and not result.has_video_stream
                present(
                    original_url,
                    label="Audio" if audio_only else "Video",
                    output_format="m4a" if audio_only else "mp4",
                    audio_only=audio_only,
                    metadata=" · ".join(details),
                    expected_size=(
                        result.estimated_size_bytes if result.size_is_exact else None
                    ),
                    estimated_size=(
                        result.estimated_size_bytes if not result.size_is_exact else None
                    ),
                )
            for item in result.renditions:
                if not item.url:
                    continue
                if item.kind == "audio":
                    language = format_language_name(item.language) or item.name or "Unknown language"
                    present(
                        item.url, label=f"Audio - {language}", output_format="m4a",
                        audio_only=True,
                        metadata=self._rendition_label(item, "Audio"),
                        expected_size=(
                            item.estimated_size_bytes if item.size_is_exact else None
                        ),
                        estimated_size=(
                            item.estimated_size_bytes
                            if item.estimated_size_bytes is not None and not item.size_is_exact
                            else None
                        ),
                    )
                elif item.kind == "subtitles":
                    language = format_language_name(item.language) or item.name or "Unknown language"
                    present(
                        item.url, label=f"Subtitles (VTT) - {language}",
                        output_format="vtt",
                        metadata="WebVTT · " + self._rendition_label(item, "Subtitles"),
                    )
            if not variants and not result.renditions and not (result.has_video_stream or result.has_audio_stream):
                present(original_url, label="Stream", output_format=None)

        elif result.kind is MediaKind.DASH:
            representations = sorted(result.representations, key=lambda item: (item.height or 0, item.bandwidth or 0), reverse=True)
            video_reps = [item for item in representations if item.mime_type and item.mime_type.lower().startswith("video/")]
            audio_reps = [item for item in representations if item.mime_type and item.mime_type.lower().startswith("audio/")]
            subtitle_reps = [item for item in representations if
                (item.mime_type or "").lower().startswith(("text/", "application/ttml"))
                or any(token in (item.codecs or "").lower() for token in ("stpp", "wvtt"))]
            for item in video_reps:
                label = f"{item.height}p" if item.height else (
                    str(round(item.bandwidth / 1000)) + "kbps" if item.bandwidth else "Video"
                )
                if item.url:
                    present(item.url, label=label, output_format="mp4",
                            metadata=format_dash_representation_label(item))
                elif item.stream_index is not None and item.mpd_type == "static":
                    present(original_url, label=label, output_format="mp4", stream_index=item.stream_index,
                            metadata=format_dash_representation_label(item))
            for item in audio_reps:
                language = format_language_name(item.language) or "Unknown language"
                if item.url:
                    present(item.url, label=f"Audio - {language}", output_format="m4a", audio_only=True,
                            metadata=format_dash_representation_label(item))
            for item in subtitle_reps:
                language = format_language_name(item.language) or "Unknown language"
                if item.url:
                    present(item.url, label=f"Subtitles - {language}",
                            metadata=format_dash_representation_label(item))
            if not video_reps and not audio_reps and not subtitle_reps:
                present(original_url, label="Stream")

        if detected:
            # Replace the opaque manifest candidate with its concrete stream rows.
            self.dismiss_candidate_by_url(original_url)
            self._update_count()
            self._persist_queue()
            self.toast_overlay.add_toast(Adw.Toast.new(
                f"{detected} media item{'s' if detected != 1 else ''} detected."
            ))
            log_event(_LOG, "manifest_streams_detected", kind=result.kind.value, detected=detected, skipped=skipped)
        else:
            self.toast_overlay.add_toast(Adw.Toast.new("No new downloadable stream options were found."))
            log_event(_LOG, "manifest_stream_detection_empty", kind=result.kind.value, skipped=skipped)
        return GLib.SOURCE_REMOVE

    @staticmethod
    def _variant_label(variant: HLSVariant) -> str:
        resolution = str(variant.width) + "×" + str(variant.height) if variant.width and variant.height else "Unknown resolution"
        bitrate = " · " + str(round(variant.bandwidth / 1000)) + " kb/s" if variant.bandwidth else ""
        duration = format_duration(variant.duration_seconds) if variant.duration_is_complete else None
        duration_label = " · " + duration if duration else ""
        size = format_size(variant.estimated_size_bytes)
        size_label = (" · " + size) if size and variant.size_is_exact else (" · ~" + size if size else "")
        parts_label = f" · {variant.segment_count} parts" if variant.segment_count is not None else ""
        codecs = " · " + variant.codecs if variant.codecs else ""
        return resolution + bitrate + duration_label + size_label + parts_label + codecs

    @staticmethod
    def _rendition_label(item: object, fallback: str) -> str:
        name = getattr(item, "name", None)
        language = getattr(item, "language", None)
        readable_language = format_language_name(language)
        label = name or readable_language or fallback
        if readable_language and readable_language.casefold() != label.casefold():
            label += " · " + readable_language
        if getattr(item, "is_default", False):
            label += " · Default"
        if getattr(item, "forced", False):
            label += " · Forced"
        duration = getattr(item, "duration_seconds", None)
        if duration is not None:
            duration_label = format_duration(duration)
            if duration_label:
                label += " · " + duration_label
        size = getattr(item, "estimated_size_bytes", None)
        if size is not None:
            label += " · " + ("" if getattr(item, "size_is_exact", False) else "~") + format_size(size)
        segment_count = getattr(item, "segment_count", None)
        if segment_count is not None:
            label += f" · {segment_count} parts"
        group_id = getattr(item, "group_id", None)
        if group_id:
            label += " · group " + group_id
        return label

    def _start_candidate_size_probe(
        self, row: DetectedMediaRow, *, on_size: Callable[[int], None] | None = None
    ) -> None:
        """Resolve a candidate's size natively and update its row and any open review."""
        if row.expected_size is not None:
            if on_size is not None:
                on_size(row.expected_size)
            return
        # An extension-provided estimate is already useful; don't replace it
        # with a redundant probe or leave the review UI stuck on "Checking".
        if row.estimated_size is not None:
            return
        callbacks = getattr(row, "_size_probe_callbacks", None)
        if callbacks is None:
            callbacks = []
            row._size_probe_callbacks = callbacks
        if on_size is not None:
            callbacks.append(on_size)
        if getattr(row, "_size_probe_started", False):
            return
        if not isinstance(row.task, DownloadTask):
            return
        row._size_probe_started = True

        def worker() -> None:
            size = row.task.probe_size()

            def apply_result() -> bool:
                if size is None or size < 0:
                    return GLib.SOURCE_REMOVE
                if row in self._rows and row.status_label.get_text() == "Detected":
                    row.set_expected_size(size)
                    self._persist_queue()
                else:
                    queued = next((
                        item for item in self._rows
                        if item is not row and item.url == row.url
                        and item.status_label.get_text() != "Detected"
                        and isinstance(item.task, DownloadTask)
                    ), None)
                    if queued is not None:
                        queued.set_expected_size(size)
                        self._persist_queue()
                for callback in tuple(getattr(row, "_size_probe_callbacks", ())):
                    callback(size)
                row._size_probe_callbacks = []
                return GLib.SOURCE_REMOVE

            GLib.idle_add(apply_result)

        threading.Thread(
            target=worker,
            daemon=True,
            name="mediagrab-candidate-size-probe",
        ).start()

    def add_candidate_url(self, url: str, *, filename: str | None = None, media_kind: MediaKind | None = None, expected_size: int | None = None, estimated_size: int | None = None, source_page_url: str | None = None) -> bool:
        """Route browser-detected streams to quality selection and files to the queue."""
        if not is_valid_http_url(url):
            self.toast_overlay.add_toast(Adw.Toast.new("Enter a valid credential-free HTTP(S) URL."))
            return False
        media_kind = media_kind or classify_media(url)
        if media_kind in {MediaKind.HLS, MediaKind.DASH}:
            self.inspect_media_url(url, filename=filename, source_page_url=source_page_url)
            return True
        if any(row.url == url and row.status_label.get_text() == "Detected" for row in self._rows):
            self.toast_overlay.add_toast(Adw.Toast.new("This media candidate is already waiting for review."))
            return True
        try:
            task = create_download_task(url, self.download_directory, max_bytes_per_second=_rate_limit_bytes_per_second(), connections=_connections_per_download(), proxy_url=_proxy_url(), filename=filename, audio_only=False, source_page_url=source_page_url)
        except ValueError as exc:
            self.toast_overlay.add_toast(Adw.Toast.new(str(exc)))
            return False
        row = DetectedMediaRow(self, url, task, filename=filename, expected_size=expected_size, estimated_size=estimated_size)
        row.metadata.update(_browser_candidate_metadata(url))
        row.finish("Detected")
        row.set_detected_presentation("video" if row.metadata.get("thumbnail_path") else "file")
        self._rows.append(row)
        self.list_box.append(row)
        self._update_count()
        self._persist_queue()

        # Browser fetch probes can be blocked by CORS; use the native HTTP client.
        self._start_candidate_size_probe(row)

        log_event(_LOG, "capture_candidate_added", url=url)
        self.toast_overlay.add_toast(Adw.Toast.new("Media candidate added for review."))
        if reserve_extractor_worker():
            worker = threading.Thread(
                target=self._discover_plugin_candidates,
                args=(url,),
                daemon=True,
                name="mediagrab-site-extractors",
            )
            try:
                worker.start()
            except RuntimeError:
                release_extractor_worker()
                _LOG.warning("Could not start the site extractor worker.")
        return True

    def _discover_plugin_candidates(self, source_url: str) -> None:
        """Run optional site extractors off the GTK thread in a bounded worker slot."""
        try:
            candidates = discover_media_candidates(source_url)
            if candidates:
                GLib.idle_add(self._append_extracted_candidates, candidates)
        finally:
            release_extractor_worker()

    def _append_extracted_candidates(self, candidates: list[ExtractedMedia]) -> bool:
        added = 0
        for candidate in candidates:
            if not is_valid_http_url(candidate.url):
                continue
            if any(row.url == candidate.url for row in self._rows):
                continue
            try:
                task = create_download_task(candidate.url, self.download_directory, max_bytes_per_second=_rate_limit_bytes_per_second(), connections=_connections_per_download(), proxy_url=_proxy_url(), source_page_url=getattr(candidate, "source_page_url", None))
            except ValueError:
                continue
            row = DetectedMediaRow(self, candidate.url, task)
            if candidate.title:
                row.set_title(candidate.title)
            row.finish("Detected")
            row.set_detected_presentation("file")
            self._rows.append(row)
            self.list_box.append(row)
            self._start_candidate_size_probe(row)
            added += 1
        if added:
            self._update_count()
            self._persist_queue()
            log_event(_LOG, "site_extractor_candidates_added", count=added)
            self.toast_overlay.add_toast(
                Adw.Toast.new(f"Site extractors found {added} additional candidate" + ("" if added == 1 else "s") + ".")
            )
        return GLib.SOURCE_REMOVE

    def dismiss_candidate(self, row: DownloadRow, *, notify: bool = True) -> None:
        if row not in self._rows or row.status_label.get_text() != "Detected":
            return
        self.list_box.remove(row)
        self._rows.remove(row)
        self._update_count()
        self._persist_queue()
        log_event(_LOG, "capture_candidate_dismissed", url=row.url)
        if notify:
            self.toast_overlay.add_toast(Adw.Toast.new("Media candidate dismissed."))

    def dismiss_candidate_by_url(self, url: str) -> None:
        row = next(
            (item for item in self._rows if item.url == url and item.status_label.get_text() == "Detected"),
            None,
        )
        if row is not None:
            self.dismiss_candidate(row)

    def add_download_url(
        self, url: str, *, audio_url: str | None = None,
        subtitle_url: str | None = None, expected_checksum: str | None = None,
        output_format: str | None = None, dash_video_stream_index: int | None = None,
        filename: str | None = None,
        start_at: str | None = None,
        mirrors: list[str] | None = None,
        destination: str | None = None,
        audio_only: bool = False,
        repeat: str | None = None,
        speed_limit_kbps: int | None = None,
        expected_size: int | None = None,
        estimated_size: int | None = None,
        candidate_row: DownloadRow | None = None,
        source_page_url: str | None = None,
    ) -> bool:
        """Validate and enqueue a URL from either the UI or browser bridge."""
        if not is_valid_http_url(url):
            self.toast_overlay.add_toast(Adw.Toast.new("Enter a valid credential-free HTTP(S) URL."))
            return False
        if has_pending_duplicate(
            url,
            (
                (item.url, item.status_label.get_text())
                for item in self._rows
            ),
        ):
            self.toast_overlay.add_toast(
                Adw.Toast.new("This URL is already queued or downloading.")
            )
            return False
        self._next_repeat = repeat if repeat in {"daily", "weekly"} else None
        routing = _routing_rule(url)
        if destination is None and routing and routing.get("destination"):
            destination = str(routing["destination"])
        if destination is not None:
            candidate = Path(destination).expanduser()
            if not candidate.is_absolute() or not candidate.is_dir():
                self.toast_overlay.add_toast(Adw.Toast.new("Choose an existing absolute destination folder."))
                return False
            destination = str(candidate)
        try:
            task = create_download_task(url, destination or self.download_directory, audio_url=audio_url, subtitle_url=None if audio_only else subtitle_url, expected_checksum=expected_checksum, output_format=output_format, dash_video_stream_index=dash_video_stream_index, max_bytes_per_second=_effective_rate_limit(speed_limit_kbps), connections=_connections_per_download(), proxy_url=_proxy_url(), filename=filename, audio_only=audio_only, source_page_url=source_page_url or getattr(candidate_row, "source_page_url", None))
        except ValueError as exc:
            self.toast_overlay.add_toast(Adw.Toast.new(str(exc)))
            return False

        original_name = filename_from_url(url)
        requested_name = getattr(task, "filename", None) or original_name
        if isinstance(task, MediaStreamTask):
            filename = f"{Path(requested_name).stem or 'media'}.{'m4a' if audio_only else task.output_format}"
        else:
            suffix = Path(original_name).suffix
            filename = (
                requested_name + suffix
                if suffix and not Path(requested_name).suffix
                else requested_name
            )
        # Resolve the actual output path before consulting history. If the
        # destination already exists, that concrete file is sufficient to
        # prompt; history cannot add useful information about this same target.
        if isinstance(task, MediaStreamTask):
            planned_stem = Path(getattr(task, "filename", None) or original_name).stem or "media"
            planned_extension = "m4a" if audio_only else task.output_format
            planned_target = Path(task.destination) / f"{planned_stem}.{planned_extension}"
        else:
            planned_target = Path(task.destination) / filename
        if planned_target.is_file() and not planned_target.is_symlink():
            duplicates = [{
                "destination": str(planned_target.parent),
                "filename": planned_target.name,
                "outcome": "Existing file",
            }]
            file_duplicates = []
        else:
            history = load_history()
            file_duplicates = find_completed_file_duplicates(
                filename, history, expected_checksum=expected_checksum
            )
            duplicates = list(file_duplicates)
            for entry in find_completed_url_duplicates(url, history):
                if entry not in duplicates:
                    duplicates.append(entry)
            duplicates = deduplicate_duplicate_entries(duplicates)
        if duplicates:
            remembered_action = load_remembered_duplicate_action()
            if remembered_action == "skip":
                self.toast_overlay.add_toast(Adw.Toast.new("Duplicate download skipped (remembered choice)."))
                return True
            if remembered_action == "keep-both":
                self._queue_new_download(
                    url, task,
                    audio_url=audio_url,
                    subtitle_url=subtitle_url,
                    expected_checksum=expected_checksum,
                    filename=filename,
                    start_at=start_at,
                    mirrors=mirrors,
                    destination=destination,
                    audio_only=audio_only,
                    speed_limit_kbps=speed_limit_kbps,
                    expected_size=expected_size,
                    estimated_size=estimated_size,
                )
                if candidate_row is not None:
                    self.dismiss_candidate(candidate_row, notify=False)
                return True
            self._show_completed_duplicate_dialog(
                url, task, duplicates, file_duplicates=file_duplicates,
                planned_target=planned_target,
                audio_url=audio_url,
                subtitle_url=subtitle_url,
                expected_checksum=expected_checksum,
                filename=filename,
                start_at=start_at,
                mirrors=mirrors,
                destination=destination,
                audio_only=audio_only,
                speed_limit_kbps=speed_limit_kbps,
                expected_size=expected_size,
                estimated_size=estimated_size,
                candidate_row=candidate_row,
            )
            return True

        self._queue_new_download(
            url, task,
            audio_url=audio_url,
            subtitle_url=subtitle_url,
            expected_checksum=expected_checksum,
            filename=filename,
            start_at=start_at,
            mirrors=mirrors,
            destination=destination,
            audio_only=audio_only,
            speed_limit_kbps=speed_limit_kbps,
            expected_size=expected_size,
            estimated_size=estimated_size,
        )
        if candidate_row is not None:
            self.dismiss_candidate(candidate_row, notify=False)
        return True

    def _show_completed_duplicate_dialog(
        self,
        url: str,
        task: DownloadTask | MediaStreamTask,
        duplicates: list[dict[str, object]],
        *,
        file_duplicates: list[dict[str, object]],
        planned_target: Path,
        audio_url: str | None = None,
        subtitle_url: str | None = None,
        expected_checksum: str | None = None,
        filename: str | None = None,
        start_at: str | None = None,
        mirrors: list[str] | None = None,
        destination: str | None = None,
        audio_only: bool = False,
        speed_limit_kbps: int | None = None,
        expected_size: int | None = None,
        estimated_size: int | None = None,
        candidate_row: DownloadRow | None = None,
    ) -> None:
        """Ask before downloading when history or the destination shows a duplicate."""
        # Only the exact intended destination can be overwritten. Its regular
        # file identity is captured now and checked again after the new transfer.
        candidate_paths = {
            str(Path(str(entry["destination"])) / str(entry["filename"]))
            for entry in file_duplicates
        }
        replacement_target = (
            str(planned_target)
            if planned_target.is_file() and not planned_target.is_symlink()
            else next(iter(candidate_paths)) if len(candidate_paths) == 1 else None
        )
        replacement_signature = (
            capture_replace_signature(replacement_target)
            if replacement_target is not None else None
        )

        group = Adw.PreferencesGroup(
            title="Possible duplicate download",
            description=(
                "A completed history record or a matching saved file was found. "
                "These are signals, not proof that the media is identical."
            ),
        )
        remember_choice = Adw.SwitchRow(
            title="Remember this choice",
            subtitle="Apply Keep both or Skip to future duplicate prompts",
        )
        group.add(remember_choice)
        for entry in duplicates[:4]:
            row_title, row_subtitle = describe_duplicate_entry(entry)
            group.add(Adw.ActionRow(title=row_title, subtitle=row_subtitle))
        if len(duplicates) > 4:
            group.add(Adw.ActionRow(
                title=f"And {len(duplicates) - 4} more matching history entries"
            ))

        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        content.set_margin_top(12)
        content.set_margin_bottom(12)
        content.set_margin_start(12)
        content.set_margin_end(12)
        content.append(group)

        responses: list[tuple[str, str, str | None]] = [("cancel", "Cancel", None)]
        if replacement_target is not None and replacement_signature is not None:
            responses.append(("replace", "Overwrite existing", "destructive"))
        responses.append(("skip", "Skip download", None))
        responses.append(("download", "Keep both (new filename)", "suggested"))

        def response_cb(response: str, _dialog: Adw.Dialog) -> None:
            if response == "download":
                if remember_choice.get_active():
                    try:
                        save_remembered_duplicate_action("keep-both")
                    except OSError as exc:
                        self.toast_overlay.add_toast(Adw.Toast.new(f"Could not remember this choice: {exc}"))
                self._queue_new_download(
                    url, task,
                    audio_url=audio_url,
                    subtitle_url=subtitle_url,
                    expected_checksum=expected_checksum,
                    filename=filename,
                    start_at=start_at,
                    mirrors=mirrors,
                    destination=destination,
                    audio_only=audio_only,
                    speed_limit_kbps=speed_limit_kbps,
                    expected_size=expected_size,
                    estimated_size=estimated_size,
                )
                if candidate_row is not None:
                    self.dismiss_candidate(candidate_row, notify=False)
            elif response == "replace" and replacement_target and replacement_signature:
                self._queue_new_download(
                    url, task,
                    audio_url=audio_url,
                    subtitle_url=subtitle_url,
                    expected_checksum=expected_checksum,
                    replacement_target=replacement_target,
                    replacement_signature=replacement_signature,
                    filename=filename,
                    start_at=start_at,
                    mirrors=mirrors,
                    destination=destination,
                    audio_only=audio_only,
                    speed_limit_kbps=speed_limit_kbps,
                    expected_size=expected_size,
                    estimated_size=estimated_size,
                )
                if candidate_row is not None:
                    self.dismiss_candidate(candidate_row, notify=False)
            elif response == "skip":
                if remember_choice.get_active():
                    try:
                        save_remembered_duplicate_action("skip")
                    except OSError as exc:
                        self.toast_overlay.add_toast(Adw.Toast.new(f"Could not remember this choice: {exc}"))
                self.toast_overlay.add_toast(Adw.Toast.new("Duplicate download skipped."))

        self._present_form_dialog(
            "Possible duplicate download", responses, content, response_cb,
            width=760, height=600,
        )

    def _queue_new_download(
        self,
        url: str,
        task: DownloadTask | MediaStreamTask,
        *,
        audio_url: str | None = None,
        subtitle_url: str | None = None,
        expected_checksum: str | None = None,
        replacement_target: str | None = None,
        replacement_signature: dict[str, int] | None = None,
        filename: str | None = None,
        category: str | None = None,
        start_at: str | None = None,
        mirrors: list[str] | None = None,
        destination: str | None = None,
        audio_only: bool = False,
        speed_limit_kbps: int | None = None,
        expected_size: int | None = None,
        estimated_size: int | None = None,
    ) -> None:
        row = DownloadRow(
            self, url, task,
            audio_url=audio_url,
            subtitle_url=subtitle_url,
            expected_checksum=expected_checksum,
            replacement_target=replacement_target,
            replacement_signature=replacement_signature,
            filename=filename,
            expected_size=expected_size,
            estimated_size=estimated_size,
            category=category,
            start_at=start_at,
            mirrors=mirrors,
            destination=destination,
            speed_limit_kbps=speed_limit_kbps,
        )
        row.source_page_url = getattr(task, "source_page_url", None)
        row.metadata.update(_browser_candidate_metadata(url))
        row.set_thumbnail()
        row.repeat = self._next_repeat
        self._next_repeat = None
        self._rows.append(row)
        self.list_box.append(row)
        self._update_count()
        self._persist_queue()
        if isinstance(task, DownloadTask):
            def probe() -> None:
                size = task.probe_size()
                if size is not None:
                    GLib.idle_add(row.set_expected_size, size)
            threading.Thread(target=probe, daemon=True, name="mediagrab-size-probe").start()
        self._enqueue_download(row)
        self.toast_overlay.add_toast(Adw.Toast.new("Added to download queue."))

    def _enqueue_download(self, row: DownloadRow) -> None:
        if row in self._pending_downloads or row in self._active_downloads:
            return
        self._pending_downloads.append(row)
        row.status_label.set_text("Queued")
        self._update_summary()
        self._start_next_downloads()

    def _apply_window_mode(self) -> None:
        split = getattr(self, "_split_view", None)
        if split is not None:
            split.set_collapsed(self.mini_window)
            split.set_show_sidebar(not self.mini_window)
        if self.mini_window:
            self.set_size_request(320, 240)
            self.set_default_size(520, 400)
        else:
            self.set_size_request(560, 480)
            self.set_default_size(1100, 720)

    def _toggle_mini_window(self) -> None:
        self.mini_window = not self.mini_window
        self._apply_window_mode()

    def _check_clipboard_link(self) -> bool:
        if self._shutdown_requested:
            return GLib.SOURCE_REMOVE
        if not self.monitor_clipboard:
            return True
        display = Gdk.Display.get_default()
        if display is None:
            return True
        clipboard = display.get_clipboard()

        def finished(source: GObject.Object, result: Gio.AsyncResult) -> None:
            try:
                text = clipboard.read_text_finish(result)
            except GLib.Error:
                return
            urls = [item for item in (text or "").split() if is_valid_http_url(item)]
            if not urls:
                return
            url = urls[0]
            if url == self._last_clipboard_url:
                return
            self._last_clipboard_url = url
            toast = Adw.Toast.new("A download link was copied to the clipboard.")
            toast.set_button_label("Download")
            toast.connect("button-clicked", lambda *_a, link=url: self.add_download_url(link))
            self.toast_overlay.add_toast(toast)

        clipboard.read_text_async(None, finished)
        return True

    def _apply_appearance(self, settings: dict[str, object]) -> None:
        for name in (*ACCENTS, "compact", "reduced-motion"):
            self.remove_css_class(f"mg-accent-{name}" if name in ACCENTS else f"mg-{name}")
        accent = settings.get("accent", "system")
        self.add_css_class(f"mg-accent-{accent if accent in ACCENTS else 'system'}")
        if settings.get("density") == "compact":
            self.add_css_class("mg-compact")
        if settings.get("reduced_motion") is True:
            self.add_css_class("mg-reduced-motion")

    def _network_is_usable(self) -> bool:
        if not self.network_aware:
            return True
        monitor = Gio.NetworkMonitor.get_default()
        if monitor is None:
            return True
        return bool(monitor.get_network_available()) and not bool(monitor.get_network_metered())

    def _on_network_changed(self, _monitor: Gio.NetworkMonitor, *_args: object) -> None:
        if self._shutdown_requested or not self.network_aware:
            return
        if self._network_is_usable():
            self._start_next_downloads()
        else:
            for row in list(self._active_downloads):
                self.pause_download(row)

    def _on_service_connection(self, connected: bool, error: str | None = None) -> bool:
        if self._shutdown_requested:
            return GLib.SOURCE_REMOVE
        self._service_connected = connected
        log_event(
            _LOG, "transfer_service_connection",
            connected=connected, error=error,
        )
        if connected:
            self._start_next_downloads()
        elif error:
            _LOG.warning("Transfer service connection lost: %s", error)
        return GLib.SOURCE_REMOVE

    def _service_control_finished(
        self, row: DownloadRow, action: str, response: dict[str, object]
    ) -> bool:
        if self._shutdown_requested:
            return GLib.SOURCE_REMOVE
        if response.get("ok") is not True and row in self._active_downloads:
            row.status_label.set_text("Running")
            row.pause_button.set_sensitive(True)
            row.cancel_button.set_sensitive(True)
            self.toast_overlay.add_toast(Adw.Toast.new(
                f"Could not {action} download: {response.get('error', 'service rejected the request')}"
            ))
        return GLib.SOURCE_REMOVE

    def _service_submit_finished(
        self, row: DownloadRow, response: dict[str, object]
    ) -> bool:
        if self._shutdown_requested:
            return GLib.SOURCE_REMOVE
        self._service_submitting.discard(row.task_id)
        if response.get("ok") is True:
            self._service_rows.add(row.task_id)
            log_event(_LOG, "service_transfer_submitted", task_id=row.task_id)
            self._persist_queue()
            return GLib.SOURCE_REMOVE
        if response.get("transport_error") is True:
            # The request may have reached the service before the socket failed.
            # Re-submit the same stable ID after reconnect: the service treats
            # that as an idempotent duplicate if it already owns the task.
            self._service_rows.discard(row.task_id)
            self._active_downloads.discard(row)
            row.is_active = False
            row.finish("Queued")
            if row not in self._pending_downloads:
                self._pending_downloads.insert(0, row)
            self._persist_queue()
            return GLib.SOURCE_REMOVE
        # A duplicate ID can mean the service accepted an earlier request but
        # its reply was lost. Let the next snapshot reconcile it before failing.
        error = str(response.get("error", "Transfer service rejected the task"))
        if "task ID already exists" in error:
            return GLib.SOURCE_REMOVE
        self._service_rows.discard(row.task_id)
        self._active_downloads.discard(row)
        row.is_active = False
        row.finish("Failed", error)
        self._record_task_transition(row, "Failed", error=error, process_pid=None)
        self._persist_queue()
        self._start_next_downloads()
        return GLib.SOURCE_REMOVE

    def _on_service_snapshot(self, records: list[dict[str, object]]) -> bool:
        if self._shutdown_requested:
            return GLib.SOURCE_REMOVE
        by_id = {
            str(record.get("task_id")): record
            for record in records
            if isinstance(record, dict) and record.get("task_id")
        }
        for row in list(self._rows):
            record = by_id.get(row.task_id)
            if record is None:
                continue
            state = str(record.get("state", ""))
            progress = record.get("progress")
            progress = progress if isinstance(progress, dict) else {}
            temporary_path = record.get("temporary_path")
            if isinstance(temporary_path, str) and hasattr(row.task, "partial_path"):
                row.task.partial_path = Path(temporary_path)
            if state == "Running":
                self._service_submitting.discard(row.task_id)
                self._service_rows.add(row.task_id)
                if row in self._pending_downloads:
                    self._pending_downloads.remove(row)
                if row not in self._active_downloads:
                    self._active_downloads.add(row)
                    row.is_active = True
                    row.start_timing()
                    row.pause_button.set_visible(isinstance(row.task, DownloadTask))
                    row.set_pause_presentation(False)
                received = progress.get("bytes_received", record.get("bytes_received", 0))
                total = progress.get("expected_bytes", record.get("expected_bytes"))
                speed = progress.get("bytes_per_second", 0.0)
                if isinstance(received, int) and not isinstance(received, bool):
                    if total is not None and (
                        not isinstance(total, int) or isinstance(total, bool) or total < 0
                    ):
                        total = None
                    try:
                        rate = max(0.0, float(speed))
                    except (TypeError, ValueError):
                        rate = 0.0
                    row.update_progress(DownloadProgress(
                        max(0, received), total, rate, "running",
                    ))
                elif row.status_label.get_text() in {"Interrupted", "Queued", "Starting…"}:
                    row.status_label.set_text("Running")
                continue

            if state in {"Completed", "Failed", "Cancelled", "Paused"}:
                if (
                    row.task_id in self._service_rows
                    or row.status_label.get_text() != state
                ):
                    self._service_submitting.discard(row.task_id)
                    if row not in self._active_downloads:
                        self._active_downloads.add(row)
                        row.is_active = True
                        row.start_timing()
                    detail = (
                        str(record.get("output_path") or "")
                        if state == "Completed"
                        else str(record.get("error") or progress.get("detail") or state)
                    )
                    self._download_finished(
                        row, state, detail,
                        bool(progress.get("source_failure")),
                    )
                continue

            if state == "Interrupted":
                was_service_owned = row.task_id in self._service_rows
                needs_persist = (
                    was_service_owned
                    or row.status_label.get_text() != "Interrupted"
                )
                self._service_rows.discard(row.task_id)
                self._service_submitting.discard(row.task_id)
                self._active_downloads.discard(row)
                row.is_active = False
                if row.status_label.get_text() != "Interrupted":
                    row.finish("Interrupted", str(record.get("error") or "Transfer interrupted"))
                if (
                    not row.interrupted_recorded
                    and row.task_id not in self._interruption_history_attempted
                ):
                    self._interruption_history_attempted.add(row.task_id)
                    try:
                        append_history(make_interrupted_history_entry({
                            "url": row.url,
                            "filename": row.filename,
                            "destination": row.destination_override,
                            "expected_checksum": row.expected_checksum,
                            "category": row.category,
                        }, default_destination=str(self.download_directory)))
                    except (OSError, ValueError) as exc:
                        _LOG.warning("Could not record interrupted download: %s", exc)
                    else:
                        row.interrupted_recorded = True
                        needs_persist = True
                if needs_persist:
                    self._persist_queue()
                    self._start_next_downloads()
                continue
        self._update_summary()
        return GLib.SOURCE_REMOVE

    def _start_next_downloads(self) -> None:
        if self._shutdown_requested or not self._service_connected or self._service_bridge is None:
            return
        if not self._network_is_usable():
            self.summary_label.set_text("Waiting for a network connection")
            return
        while (
            self._pending_downloads
            and len(self._active_downloads) < self.max_concurrent_downloads
        ):
            row = self._pending_downloads.pop(0)
            if row.start_at and not is_due(row.start_at):
                row.status_label.set_text("Scheduled")
                row.finish("Scheduled")
                self._persist_queue()
                continue
            if row.task_id in self._service_submitting or row.task_id in self._service_rows:
                continue
            self._active_downloads.add(row)
            self._service_rows.add(row.task_id)
            self._service_submitting.add(row.task_id)
            row.is_active = True
            row.start_timing()
            row.pause_button.set_visible(isinstance(row.task, DownloadTask))
            row.set_pause_presentation(False)
            row.status_label.set_text("Starting…")
            options = {
                "audio_url": row.audio_url,
                "subtitle_url": row.subtitle_url,
                "expected_checksum": row.expected_checksum,
                "output_format": row.output_format,
                "dash_video_stream_index": row.dash_video_stream_index,
                "max_bytes_per_second": _effective_rate_limit(row.speed_limit_kbps),
                "filename": row.filename,
                "connections": _connections_per_download(),
                "proxy_url": _proxy_url(),
                "audio_only": row.audio_only,
                "resume_urls": list(row.resume_urls),
                "source_page_url": getattr(row, "source_page_url", None),
            }
            log_event(
                _LOG, "service_transfer_submit_requested",
                task_id=row.task_id,
                task_kind="media_stream" if isinstance(row.task, MediaStreamTask) else "direct_http",
                active=len(self._active_downloads),
                pending=len(self._pending_downloads),
                url=row.url,
            )
            self._service_bridge.submit(
                row.task_id, row.url,
                str(row.destination_override or self.download_directory),
                options,
                callback=lambda response, item=row: self._service_submit_finished(item, response),
            )
        self._update_summary()

    def pause_all_downloads(self) -> None:
        for row in list(self._rows):
            if (
                isinstance(row.task, DownloadTask)
                and row.status_label.get_text() != "Finalizing…"
                and (row in self._active_downloads or row in self._pending_downloads)
            ):
                self.pause_download(row)

    def resume_all_downloads(self) -> None:
        for row in list(self._rows):
            if row.status_label.get_text() in {"Paused", "Interrupted"}:
                self.retry_download(row)

    def retry_failed_downloads(self) -> None:
        for row in list(self._rows):
            if row.status_label.get_text() in {"Failed", "Cancelled"}:
                self.retry_download(row)

    def cancel_download(self, row: DownloadRow) -> None:
        if row.status_label.get_text() == "Scheduled":
            self._record_task_transition(row, "Cancelled", process_pid=None)
            row.finish("Cancelled")
            self._persist_queue()
            self.toast_overlay.add_toast(Adw.Toast.new("Scheduled download cancelled."))
            return
        if row in self._pending_downloads:
            self._pending_downloads.remove(row)
            self._record_task_transition(row, "Cancelled", process_pid=None)
            row.finish("Cancelled")
            self._persist_queue()
            self.toast_overlay.add_toast(Adw.Toast.new("Queued download cancelled."))
            return
        if row in self._active_downloads:
            row.status_label.set_text("Cancelling…")
            row.cancel_button.set_sensitive(False)
            if row.task_id in self._service_rows and self._service_bridge is not None:
                self._service_bridge.cancel(
                    row.task_id,
                    callback=lambda response, item=row: self._service_control_finished(item, "cancel", response),
                )
            else:
                row.task.cancel()

    def pause_download(self, row: DownloadRow) -> None:
        """Pause a queued or active direct HTTP transfer without losing its partial."""
        if row.status_label.get_text() == "Finalizing…":
            return
        if not isinstance(row.task, DownloadTask):
            self.toast_overlay.add_toast(Adw.Toast.new("Pause is not available for FFmpeg stream downloads."))
            return
        if row in self._pending_downloads:
            self._pending_downloads.remove(row)
            self._record_task_transition(row, "Paused", process_pid=None)
            row.finish("Paused")
            self._persist_queue()
            self._start_next_downloads()
            return
        if row in self._active_downloads:
            row.status_label.set_text("Pausing…")
            row.pause_button.set_sensitive(False)
            row.cancel_button.set_sensitive(True)
            if row.task_id in self._service_rows and self._service_bridge is not None:
                self._service_bridge.pause(
                    row.task_id,
                    callback=lambda response, item=row: self._service_control_finished(item, "pause", response),
                )
            else:
                row.task.pause()

    def retry_download(self, row: DownloadRow) -> None:
        if self._shutdown_requested:
            return
        if row in self._pending_downloads or row in self._active_downloads:
            return
        if row.status_label.get_text() == "Scheduled" and row.start_at and not is_due(row.start_at):
            self.toast_overlay.add_toast(Adw.Toast.new("This download is scheduled and is not due yet."))
            return
        was_detected = row.status_label.get_text() == "Detected"
        try:
            task = create_download_task(row.url, row.destination_override or self.download_directory, audio_url=row.audio_url, subtitle_url=row.subtitle_url, expected_checksum=row.expected_checksum, output_format=row.output_format or "mp4", dash_video_stream_index=row.dash_video_stream_index, connections=_connections_per_download(), proxy_url=_proxy_url(), filename=row.filename, resume_urls=tuple(row.resume_urls), audio_only=row.audio_only, max_bytes_per_second=_effective_rate_limit(row.speed_limit_kbps), source_page_url=getattr(row, "source_page_url", None))
        except ValueError as exc:
            self.toast_overlay.add_toast(Adw.Toast.new(str(exc)))
            return
        row.prepare_retry(task)
        self._record_task_transition(row, "Queued", process_pid=None, error=None)
        log_event(_LOG, "detected_stream_download_queued" if was_detected else "download_retry_queued", url=row.url)
        self._persist_queue()
        self._enqueue_download(row)
        message = "Download added to queue." if was_detected else "Retry added to queue."
        self.toast_overlay.add_toast(Adw.Toast.new(message))

    def _send_download_notification(self, row: DownloadRow, state: str, detail: str) -> None:
        if not self.notifications_enabled or state not in {"Completed", "Failed", "Paused"}:
            return
        application = self.get_application()
        if not isinstance(application, Gio.Application):
            return
        if state == "Completed":
            title = "Download completed"
            filename = Path(detail).name
            body = f"Saved {filename}."
        elif state == "Failed":
            title = "Download failed"
            body = "MediaGrab could not finish a download. Open the app to retry."
        else:
            title = "Download paused"
            body = "A download was paused. Open the app to resume it."

        notification = Gio.Notification.new(title)
        notification.set_body(body)
        notification.set_default_action("app.show-window")
        if state == "Completed":
            target = Path(detail)
            if target.is_file():
                notification.add_button_with_target(
                    "Open file",
                    "app.open-file",
                    GLib.Variant.new_string(Gio.File.new_for_path(str(target)).get_uri()),
                )
        application.send_notification(f"mediagrab-download-{id(row)}", notification)

    def _download_finished(
        self, row: DownloadRow, state: str, detail: str, source_failure: bool = False
    ) -> bool:
        service_owned = row.task_id in self._service_rows
        if (
            state == "Failed" and source_failure
            and not row.remove_after_cancel and row.has_mirror()
        ):
            mirror = row.use_next_mirror()
            # retry_download() deliberately refuses rows still registered as
            # active. Release this worker and settle its timer before retrying.
            row.is_active = False
            self._active_downloads.discard(row)
            if not service_owned:
                self._record_task_transition(row, "Failed", error=detail, process_pid=None)
            self._service_rows.discard(row.task_id)
            row.finish("Failed", detail)
            log_event(_LOG, "mirror_failover", url=mirror, attempt=row.mirror_index)
            self.toast_overlay.add_toast(Adw.Toast.new(
                f"Primary source failed. Retrying with mirror {row.mirror_index}."
            ))
            self.retry_download(row)
            return True
        row.is_active = False
        self._active_downloads.discard(row)
        if state == "Completed" and row.replacement_target and row.replacement_signature:
            try:
                replace_completed_download(detail, row.replacement_target, row.replacement_signature)
                detail = row.replacement_target
                log_event(_LOG, "duplicate_file_replaced", url=row.url, destination=detail)
            except (OSError, ValueError) as exc:
                log_event(_LOG, "duplicate_file_replace_skipped", level=30, url=row.url, error=str(exc))
                self.toast_overlay.add_toast(Adw.Toast.new(
                    f"Original file was preserved; the new copy was saved as {Path(detail).name}."
                ))
        if state == "Completed":
            row.output_path = Path(detail)
        transition_changes: dict[str, object] = {"process_pid": None}
        if state == "Completed":
            transition_changes["output_path"] = detail
        elif state == "Failed":
            transition_changes["error"] = detail
        if not service_owned:
            self._record_task_transition(row, state, **transition_changes)
        self._service_rows.discard(row.task_id)
        row.finish(state, detail if state == "Failed" else None)
        if state in {"Completed", "Failed", "Cancelled", "Paused"}:
            if state == "Completed":
                target = Path(detail)
                filename = target.name
                destination = str(target.parent)
                try:
                    size = target.stat().st_size
                except OSError:
                    size = None
            else:
                parsed = urlparse(row.url)
                filename = Path(parsed.path).name or parsed.netloc or "download"
                destination = str(self.download_directory)
                size = None
            if state == "Completed":
                try:
                    row.metadata = probe_media(target)
                    thumbnails = Path(state_dir()) / "thumbnails"
                    thumb = thumbnails / f"{hashlib.sha256(str(target).encode()).hexdigest()[:16]}.png"
                    if load_settings().get("extract_thumbnails", True) and extract_thumbnail(target, thumb):
                        row.metadata["thumbnail_path"] = str(thumb)
                except (OSError, ValueError):
                    row.metadata = {}
            expected_checksum = getattr(row.task, "expected_checksum", None)
            if expected_checksum is None:
                checksum_status = "not-requested"
            elif state == "Completed":
                checksum_status = "passed"
            elif state == "Failed" and "checksum verification failed" in detail.casefold():
                checksum_status = "failed"
            else:
                checksum_status = "incomplete"
            try:
                append_history(make_history_entry(
                    source_url=row.url,
                    filename=filename,
                    destination=destination,
                    size=size,
                    outcome=state,
                    checksum_status=checksum_status,
                    category=("HLS/DASH stream" if isinstance(row.task, MediaStreamTask) else "Direct download"),
                    metadata=row.metadata or None,
                    duration_seconds=row.elapsed_seconds,
                    average_speed_bps=(
                        round((size if size is not None else row.transferred_bytes) / row.elapsed_seconds, 3)
                        if row.elapsed_seconds > 0 and (size is not None or row.transferred_bytes > 0)
                        else None
                    ),
                ))
            except (OSError, ValueError) as exc:
                _LOG.warning("Could not persist download history: %s", exc)
        self._send_download_notification(row, state, detail)
        if state == "Completed":
            self.toast_overlay.add_toast(Adw.Toast.new(f"Saved: {detail}"))
        elif state == "Failed":
            self.toast_overlay.add_toast(Adw.Toast.new(f"Download failed: {detail}"))
        elif state == "Cancelled":
            self.toast_overlay.add_toast(Adw.Toast.new("Download cancelled."))
        elif state == "Paused":
            self.toast_overlay.add_toast(Adw.Toast.new("Download paused. Resume to continue from the saved partial when supported."))
        if (
            not row.remove_after_cancel
            and state in {"Completed", "Failed"}
            and row.repeat in {"daily", "weekly"}
            and row.start_at
            and not row.remove_after_cancel
        ):
            # Close out this occurrence under its own task ID before the row
            # becomes the next scheduled occurrence.
            self._persist_queue()
            try:
                next_start = next_occurrence(row.start_at, row.repeat)
            except ValueError:
                row.repeat = None
            else:
                row.task_id = str(uuid.uuid4())
                row.start_at = next_start
                # The previous occurrence remains a completed history item;
                # this row now represents only the next scheduled occurrence.
                row.output_path = None
                row.metadata = {}
                row.finish("Scheduled")
        if row.remove_after_cancel:
            self._remove_queue_row(row, delete_files=row.delete_after_cancel)
        else:
            self._persist_queue()
        self._start_next_downloads()
        return GLib.SOURCE_REMOVE

    def _on_visibility_changed(self, *_args: object) -> None:
        log_event(_LOG, "window_visibility_changed", pid=os.getpid(), visible=self.get_visible(), active=len(self._active_downloads), pending=len(self._pending_downloads))

    def _on_close_request(self, *_args: object) -> bool:
        """Hide the window while downloads continue in the application."""
        log_event(_LOG, "window_close_requested", pid=os.getpid(), active=len(self._active_downloads), pending=len(self._pending_downloads), visible=self.get_visible())
        if self._active_downloads or self._pending_downloads:
            self._persist_queue()
            self.set_visible(False)
            log_event(
                _LOG, "window_hidden_for_background_downloads",
                active=len(self._active_downloads),
                pending=len(self._pending_downloads),
            )
            return True
        return False


class MediaGrabApplication(Adw.Application):
    def __init__(self) -> None:
        super().__init__(
            application_id=APP_ID,
            flags=Gio.ApplicationFlags.HANDLES_COMMAND_LINE,
        )
        self._main_window: MediaGrabWindow | None = None
        self._service_activity_active = False
        try:
            configure_logging(load_settings()["diagnostics_level"])
        except OSError:
            # Diagnostics must never prevent the download manager from starting.
            pass
        log_event(_LOG, "application_process_started", pid=os.getpid(), ppid=os.getppid(), app_id=APP_ID)
        self.connect("activate", self._on_activate)
        self.connect("shutdown", self._on_shutdown)
        self.connect("startup", self._on_dbus_startup)
        self.connect("command-line", self._on_command_line)
        show_action = Gio.SimpleAction.new("show-window", None)
        show_action.connect("activate", lambda *_args: self._on_activate(self))
        self.add_action(show_action)
        open_action = Gio.SimpleAction.new("open-file", GLib.VariantType.new("s"))
        open_action.connect("activate", self._on_open_file)
        self.add_action(open_action)
        bindings = _effective_bindings()
        for action_name, accelerator in bindings.items():
            action = Gio.SimpleAction.new(action_name, None)
            action.connect("activate", self._on_shortcut, action_name)
            self.add_action(action)
            self.set_accels_for_action(f"app.{action_name}", [accelerator])

    def _on_shortcut(
        self, _action: Gio.SimpleAction, _parameter: GLib.Variant | None,
        action_name: str,
    ) -> None:
        window = self.get_active_window()
        if not isinstance(window, MediaGrabWindow):
            self._on_activate(self)
            window = self.get_active_window()
        if not isinstance(window, MediaGrabWindow):
            return
        if action_name == "add-download":
            window._on_add_clicked(None)
        elif action_name == "focus-search":
            window.search_entry.grab_focus()
        elif action_name == "open-history":
            window._on_history_clicked(None)
        elif action_name == "open-diagnostics":
            window._on_diagnostics_clicked(None)
        elif action_name in {"toggle-focused-download", "retry-focused-download", "cancel-focused-download", "open-focused-file"}:
            window._run_focused_download_action(action_name)
        elif action_name == "open-command-palette":
            window.command_palette.popup()

    def _on_open_file(self, _action: Gio.SimpleAction, parameter: GLib.Variant | None) -> None:
        if parameter is None:
            return
        uri = parameter.get_string()
        file = Gio.File.new_for_uri(uri)
        if not uri.startswith("file://") or not file.query_exists(None):
            return
        try:
            Gio.AppInfo.launch_default_for_uri(uri, None)
        except GLib.Error as exc:
            _LOG.warning("Could not open completed download: %s", exc)

    def _get_main_window(self) -> MediaGrabWindow:
        """Reuse the existing window, including when it is hidden for downloads."""
        active = self.get_active_window()
        if isinstance(active, MediaGrabWindow):
            return active
        for window in self.get_windows():
            if isinstance(window, MediaGrabWindow):
                self._main_window = window
                return window
        # Keep a strong reference to the live window. If GTK temporarily
        # unregisters it while background workers are still alive, activation
        # should reuse that same in-memory queue rather than restore stale JSON.
        cached = getattr(self, "_main_window", None)
        if isinstance(cached, MediaGrabWindow) and cached.get_application() is self:
            return cached
        window = MediaGrabWindow(application=self)
        self._main_window = window
        return window

    def set_background_activity(self, active: bool) -> None:
        """Track service activity without keeping the GTK process alive."""
        active = bool(active)
        if active == self._service_activity_active:
            return
        self._service_activity_active = active
        log_event(
            _LOG, "application_service_activity_changed",
            pid=os.getpid(), active=active, gtk_process_held=False,
        )
    def _on_activate(self, app: Adw.Application) -> None:
        existing_windows = len(app.get_windows())
        window = app._get_main_window()
        log_event(_LOG, "application_activate", pid=os.getpid(), existing_windows=existing_windows, window_visible=window.get_visible(), rows=len(window._rows), active=len(window._active_downloads), pending=len(window._pending_downloads))
        window.present()

    def _on_shutdown(self, _app: Adw.Application) -> None:
        window = self._main_window
        if isinstance(window, MediaGrabWindow):
            # Persist resumable queue state before stopping active workers. A
            # normal window close hides the UI and does not reach this path;
            # this is for an actual application quit or system shutdown.
            try:
                window._persist_queue()
            except (OSError, ValueError) as exc:
                _LOG.warning("Could not persist queue during application shutdown: %s", exc)
            finally:
                window.stop_background_callbacks()
                for row in list(window._active_downloads):
                    if row.task_id in window._service_rows:
                        # The independent service owns this transfer. Exiting
                        # GTK must not cancel its HTTP worker or FFmpeg child.
                        continue
                    try:
                        row.task.cancel()
                    except Exception as exc:
                        _LOG.warning("Could not cancel a download during application shutdown: %s", exc)
        log_event(_LOG, "application_shutdown", pid=os.getpid(), ppid=os.getppid())

    def _on_dbus_startup(self, _app: Adw.Application) -> None:
        try:
            register_dbus_api(self, Gio, GLib)
        except (GLib.Error, RuntimeError, ValueError) as exc:
            _LOG.warning("Could not export the public D-Bus API: %s", exc)

    def _execute_external_command(self, action: str, argument: str | None = None, title: str | None = None, output_format: str | None = None) -> str:
        """Execute one validated CLI/D-Bus operation through the same queue path."""
        if action == "help":
            return HELP_TEXT.rstrip()
        if action == "activate":
            self._on_activate(self)
            return "MediaGrab window activated."

        if action not in {"list", "status", "progress"}:
            self._on_activate(self)
        window = self._get_main_window()

        if action == "add-batch":
            if argument is None:
                raise ValueError("A batch payload is required")
            payload = json.loads(argument)
            batch_id = str(payload["batch"])[:40]
            accepted = 0
            rows = []
            for item in payload["items"]:
                if window.add_download_url(
                    item["url"], filename=item.get("title"), output_format=item.get("format") or "mkv"
                ):
                    accepted += 1
                    if window._rows:
                        window._rows[-1].batch_id = batch_id
                        rows.append(window._rows[-1])
            if rows:
                self.batches[batch_id] = rows
                self._update_batch_label()
            return f"batch {batch_id}: {accepted} added"

        if action in {"list", "status", "progress"}:
            rows = [
                {"id": index, "url": row._source_url, "status": row.status_label.get_text()}
                for index, row in enumerate(window._rows, start=1)
            ]
            if action == "list":
                return json.dumps(rows, ensure_ascii=False)
            counts = {
                "total": len(rows),
                "active": sum(row.is_active for row in window._rows),
                "queued": sum(row.status_label.get_text() == "Queued" for row in window._rows),
                "completed": sum(row.status_label.get_text() == "Completed" for row in window._rows),
                "failed": sum(row.status_label.get_text() == "Failed" for row in window._rows),
            }
            if action == "progress":
                counts["items"] = [
                    {
                        "id": index,
                        "title": row.get_title() or "Download",
                        "status": row.status_label.get_text(),
                        "percent": round(row.progress.get_fraction() * 100) if row.is_active else None,
                        "speed_bps": row.speed_bps if row.is_active else 0,
                    }
                    for index, row in enumerate(window._rows, start=1)
                ]
            return json.dumps(counts, ensure_ascii=False)

        if action in {"add-url-metadata", "add-candidate-metadata", "review-url-metadata"}:
            if argument is None:
                raise ValueError("A metadata handoff payload is required.")
            payload = json.loads(argument)
            expected_size = payload.get("expected_size")
            estimated_size = payload.get("estimated_size")
            _log_size_handoff(
                "desktop-received",
                action=action,
                expected_size=expected_size,
                estimated_size=estimated_size,
                expected_present="expected_size" in payload,
                estimated_present="estimated_size" in payload,
            )
            if action == "review-url-metadata":
                accepted = window._show_download_review(
                    payload["url"], filename=payload.get("title"),
                    output_format=payload.get("format"), expected_size=expected_size,
                    estimated_size=estimated_size,
                    source_page_url=payload.get("source_page_url"),
                    audio_only=payload.get("audio_only") is True,
                )
            elif action == "add-candidate-metadata":
                accepted = window.add_candidate_url(
                    payload["url"], filename=payload.get("title"),
                    media_kind={"hls": MediaKind.HLS, "dash": MediaKind.DASH}.get(payload.get("media_kind")),
                    expected_size=expected_size,
                    estimated_size=estimated_size,
                    source_page_url=payload.get("source_page_url"),
                )
            else:
                accepted = window.add_download_url(
                    payload["url"], filename=payload.get("title"),
                    output_format=payload.get("format") or "mp4", expected_size=expected_size,
                    estimated_size=estimated_size,
                    source_page_url=payload.get("source_page_url"),
                    audio_only=payload.get("audio_only") is True,
                )
            if not accepted:
                raise ValueError("The browser download handoff was rejected.")
            return "Browser download metadata accepted."

        if action == "review-stream":
            if argument is None:
                raise ValueError("A stream payload is required.")
            payload = json.loads(argument)
            if not window._show_download_review(
                payload["url"], filename=payload.get("title"),
                audio_url=payload["audio_url"],
                output_format=payload.get("format", "mp4"),
                estimated_size=payload.get("estimated_size"),
                source_page_url=payload.get("source_page_url"),
                audio_only=payload.get("audio_only") is True,
            ):
                raise ValueError("The stream download could not be opened for review.")
            return "Stream download confirmation opened."

        if action == "add-stream":
            if argument is None:
                raise ValueError("A stream payload is required.")
            payload = json.loads(argument)
            accepted = window.add_download_url(
                payload["url"], audio_url=payload["audio_url"],
                filename=payload.get("title"), output_format=payload.get("format", "mp4"),
                estimated_size=payload.get("estimated_size"),
                source_page_url=payload.get("source_page_url"),
                audio_only=payload.get("audio_only") is True,
            )
            if not accepted:
                raise ValueError("The selected stream was rejected or is already queued.")
            return "Selected stream accepted."

        if action in {"review-url", "review-url-hls", "review-url-dash"}:
            if argument is None:
                raise ValueError("A URL argument is required.")
            # The extension sends the selected HLS/DASH representation, not
            # the master manifest. Review that exact choice instead of asking
            # the user to select a quality a second time.
            if not window._show_download_review(
                argument, filename=title, output_format=output_format,
            ):
                raise ValueError("The download could not be opened for review.")
            return "Download confirmation opened."

        if action in {"add-url", "add-candidate", "add-candidate-hls", "add-candidate-dash"}:
            if argument is None:
                raise ValueError("A URL argument is required.")
            accepted = (
                window.add_candidate_url(
                    argument, filename=title,
                    media_kind={"add-candidate-hls": MediaKind.HLS, "add-candidate-dash": MediaKind.DASH}.get(action),
                )
                if action in {"add-candidate", "add-candidate-hls", "add-candidate-dash"}
                else window.add_download_url(argument, filename=title, output_format=output_format or "mp4")
            )
            if not accepted:
                raise ValueError("The URL was rejected or is already queued.")
            return f"{action} accepted."

        if argument is None:
            raise ValueError("A queue item ID is required.")
        try:
            row_id = int(argument)
        except (TypeError, ValueError) as exc:
            raise ValueError("Queue ID must be a positive integer.") from exc
        if row_id < 1:
            raise ValueError("Queue ID must be a positive integer.")
        if row_id > len(window._rows):
            raise LookupError(f"No queue item with ID {row_id}.")
        row = window._rows[row_id - 1]
        if action == "pause":
            if not isinstance(row.task, DownloadTask):
                raise ValueError("Pause is only supported for direct HTTP downloads.")
            if row not in window._pending_downloads and row not in window._active_downloads:
                raise RuntimeError(f"Queue item {row_id} is not active or queued.")
            window.pause_download(row)
        elif action == "cancel":
            if row not in window._pending_downloads and row not in window._active_downloads:
                raise RuntimeError(f"Queue item {row_id} is not active or queued.")
            window.cancel_download(row)
        elif action in {"resume", "retry"}:
            if row in window._pending_downloads or row in window._active_downloads:
                raise RuntimeError(f"Queue item {row_id} is already active or queued.")
            if row.status_label.get_text() not in {"Failed", "Cancelled", "Interrupted", "Paused", "Detected", "Scheduled"}:
                raise RuntimeError(f"Queue item {row_id} cannot be resumed from its current state.")
            window.retry_download(row)
        else:
            raise ValueError(f"Unsupported operation: {action}")
        return f"{action} requested for queue item {row_id}."

    def _on_command_line(self, _app: Adw.Application, command_line: Gio.ApplicationCommandLine) -> int:
        args = command_line.get_arguments()[1:]
        try:
            action, argument, title, output_format = parse_command(args)
            result = self._execute_external_command(action, argument, title, output_format)
        except (ValueError, LookupError, RuntimeError) as exc:
            command_line.print_literal(f"{exc}\n")
            return 2
        if action in {"help", "list", "status", "progress"}:
            command_line.print_literal(result + "\n")
        return 0


def main() -> int:
    setup_translations()
    app = MediaGrabApplication()
    return app.run(sys.argv)

if __name__ == "__main__":
    raise SystemExit(main())
