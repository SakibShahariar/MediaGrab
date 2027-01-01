"""Browser native-messaging protocol and safe MediaGrab handoff.

The host is deliberately GTK-free. Browser input is untrusted and is never
interpreted as a shell command; the application is launched with an argv list.
"""
from __future__ import annotations

import base64
import hashlib
import json
import math
import os
import re
import struct
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import BinaryIO
from urllib.parse import urlsplit

def _log_size_handoff(stage: str, **fields: object) -> None:
    """Write privacy-safe size-handoff diagnostics for troubleshooting."""
    try:
        path = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "mediagrab" / "size-handoff-debug.log"
        path.parent.mkdir(parents=True, exist_ok=True)
        record = {"stage": stage, **fields}
        with path.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(record, separators=(",", ":")) + "\n")
    except OSError:
        pass


PROTOCOL_VERSION = 1
MAX_MESSAGE_BYTES = 1024 * 1024
# Chromium-family browsers require native host names to be lowercase.
HOST_NAME = "io.github.sakibshahariar.mediagrab"


class ProtocolError(ValueError):
    """Invalid or unsupported native-messaging input."""


def _validated_size(message: dict[str, object], field: str) -> int | None:
    value = message.get(field)
    if value is None:
        return None
    minimum = 0 if field == "expected_size" else 1
    if isinstance(value, bool) or not isinstance(value, int) or not minimum <= value <= 2**53 - 1:
        qualifier = "non-negative" if minimum == 0 else "positive"
        raise ProtocolError(f"{field} must be a {qualifier} safe integer")
    return value


def _validated_source_page_url(message: dict[str, object]) -> str | None:
    """Return a credential-free page URL without query or fragment secrets."""
    value = message.get("source_page_url")
    if value is None:
        return None
    if not isinstance(value, str) or not value or len(value) > 16_384:
        raise ProtocolError("source_page_url must be a valid HTTP(S) URL")
    try:
        parsed = urlsplit(value)
        _ = parsed.port
    except ValueError as exc:
        raise ProtocolError("malformed source_page_url") from exc
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ProtocolError("source_page_url must use HTTP(S)")
    if parsed.username is not None or parsed.password is not None:
        raise ProtocolError("source_page_url cannot contain embedded credentials")
    if any(ord(char) < 32 for char in value):
        raise ProtocolError("source_page_url contains control characters")
    # Query strings and fragments can carry session identifiers; never forward them.
    from urllib.parse import urlunsplit
    return urlunsplit((parsed.scheme, parsed.netloc, parsed.path or "/", "", ""))


def validate_message(message: object) -> str:
    """Return the URL from a supported add-url message or reject it."""
    if not isinstance(message, dict):
        raise ProtocolError("message must be a JSON object")
    if message.get("version") != PROTOCOL_VERSION:
        raise ProtocolError("unsupported protocol version")
    message_type = message.get("type")
    if not isinstance(message_type, str) or message_type not in {"add-url", "add-candidate", "review-url"}:
        raise ProtocolError("unsupported message type")
    url = message.get("url")
    if not isinstance(url, str) or not url or len(url) > 16_384:
        raise ProtocolError("url must be a non-empty string of at most 16384 characters")
    try:
        parsed = urlsplit(url)
        _ = parsed.port
    except ValueError as exc:
        raise ProtocolError("malformed URL") from exc
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ProtocolError("only HTTP(S) URLs are accepted")
    if parsed.username is not None or parsed.password is not None:
        raise ProtocolError("URLs containing embedded credentials are not accepted")
    if any(ord(char) < 32 for char in url):
        raise ProtocolError("URL contains control characters")
    return url


def _store_browser_thumbnail(url: str, message: dict[str, object]) -> None:
    """Persist a small browser-captured JPEG and its declared page metadata."""
    encoded = message.get("thumbnail_data")
    image: bytes | None = None
    if message.get("type") not in {"add-url", "add-candidate", "review-url"}:
        if encoded is not None:
            raise ProtocolError("thumbnail_data is supported only for URL handoffs")
        return
    if encoded is not None:
        if not isinstance(encoded, str):
            raise ProtocolError("thumbnail_data must be a small JPEG data URL")
        prefix = "data:image/jpeg;base64,"
        if not encoded.startswith(prefix) or len(encoded) > 140_000:
            raise ProtocolError("thumbnail_data must be a small JPEG data URL")
        try:
            image = base64.b64decode(encoded[len(prefix):], validate=True)
        except (ValueError, base64.binascii.Error) as exc:
            raise ProtocolError("thumbnail_data is not valid base64") from exc
        if not image.startswith(b"\xff\xd8\xff") or len(image) > 96 * 1024:
            raise ProtocolError("thumbnail_data must be a JPEG no larger than 96 KiB")

    state_home = os.environ.get("XDG_STATE_HOME", "").strip()
    base = Path(state_home) if state_home else Path.home() / ".local" / "state"
    if not base.is_absolute():
        base = Path.home() / ".local" / "state"
    directory = base / "mediagrab" / "thumbnails"
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    digest = hashlib.sha256(url.encode("utf-8")).hexdigest()
    image_path = directory / f"browser-{digest}.jpg"
    metadata_path = directory / f"browser-{digest}.json"

    metadata: dict[str, int | float] = {}
    duration = message.get("duration_seconds")
    if isinstance(duration, (int, float)) and not isinstance(duration, bool) and math.isfinite(duration) and 0 < duration <= 86_400:
        metadata["duration_seconds"] = round(float(duration), 1)
    for key in ("width", "height"):
        value = message.get(key)
        if isinstance(value, int) and not isinstance(value, bool) and 0 < value <= 20_000:
            metadata[key] = value

    if image is None and not metadata:
        return
    temporary_paths: list[str] = []
    try:
        if image is not None:
            with tempfile.NamedTemporaryFile(dir=directory, prefix=".mediagrab-thumb-", delete=False) as output:
                temporary_paths.append(output.name)
                output.write(image)
                output.flush()
                os.fsync(output.fileno())
            os.replace(temporary_paths.pop(), image_path)
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=directory, prefix=".mediagrab-meta-", delete=False) as output:
            temporary_paths.append(output.name)
            json.dump(metadata, output, separators=(",", ":"))
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary_paths.pop(), metadata_path)
    finally:
        for temporary in temporary_paths:
            try:
                os.unlink(temporary)
            except OSError:
                pass


def read_message(stream: BinaryIO) -> object | None:
    """Read one Chrome/Firefox native-messaging frame; None means clean EOF."""
    header = stream.read(4)
    if not header:
        return None
    if len(header) != 4:
        raise ProtocolError("truncated message length")
    length = struct.unpack("<I", header)[0]
    if length == 0 or length > MAX_MESSAGE_BYTES:
        raise ProtocolError("message size is invalid")
    payload = stream.read(length)
    if len(payload) != length:
        raise ProtocolError("truncated message body")
    try:
        return json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ProtocolError("message is not valid UTF-8 JSON") from exc


def write_message(stream: BinaryIO, message: dict[str, object]) -> None:
    payload = json.dumps(message, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    stream.write(struct.pack("<I", len(payload)))
    stream.write(payload)
    stream.flush()


def _status_response(executable: str) -> dict[str, object]:
    """Return queue counts and redacted per-download progress; no URLs."""
    try:
        result = subprocess.run(
            [executable, "--progress"],
            check=False,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=15,
            env=os.environ.copy(),
        )
        status = json.loads(result.stdout.strip()) if result.returncode == 0 else None
    except (OSError, subprocess.TimeoutExpired, json.JSONDecodeError):
        status = None
    if not isinstance(status, dict):
        return {"version": PROTOCOL_VERSION, "ok": False, "error": "Could not read MediaGrab status"}
    return {"version": PROTOCOL_VERSION, "ok": True, "status": status}


def _batch_response(message: dict[str, object], executable: str) -> dict[str, object]:
    batch = message.get("batch")
    items = message.get("items")
    if not isinstance(batch, str) or not re.fullmatch(r"[a-zA-Z0-9-]{1,40}", batch):
        raise ProtocolError("batch must be a short identifier")
    if not isinstance(items, list) or not 1 <= len(items) <= 1000:
        raise ProtocolError("batch must contain 1 to 1000 items")
    validated: list[dict[str, object]] = []
    for item in items:
        if not isinstance(item, dict):
            raise ProtocolError("batch items must be objects")
        url = validate_message({"version": PROTOCOL_VERSION, "type": "add-url", "url": item.get("url")})
        entry: dict[str, object] = {"url": url}
        title = item.get("title")
        if isinstance(title, str) and title.strip() and len(title) <= 200 and not any(ord(c) < 32 for c in title):
            entry["title"] = title.strip()
        output_format = item.get("format")
        if output_format is not None:
            if output_format not in {"mkv", "mp4", "m4a", "vtt"}:
                raise ProtocolError("format must be mkv, mp4, m4a or vtt")
            entry["format"] = output_format
        validated.append(entry)
    payload = json.dumps({"batch": batch, "items": validated}, separators=(",", ":"), ensure_ascii=False)
    try:
        result = subprocess.run(
            [executable, "--add-batch", payload],
            check=False, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE, text=True, timeout=30, env=os.environ.copy(),
        )
    except (OSError, subprocess.TimeoutExpired):
        return {"version": PROTOCOL_VERSION, "ok": False, "error": "Could not contact MediaGrab"}
    if result.returncode:
        return {"version": PROTOCOL_VERSION, "ok": False, "error": "MediaGrab rejected the batch"}
    return {"version": PROTOCOL_VERSION, "ok": True}

def handle_message(message: object, *, executable: str = "mediagrab") -> dict[str, object]:
    """Validate a URL handoff, review candidate, or status request."""
    if (
        isinstance(message, dict)
        and message.get("version") == PROTOCOL_VERSION
        and message.get("type") == "add-batch"
    ):
        return _batch_response(message, executable)
    if (
        isinstance(message, dict)
        and message.get("version") == PROTOCOL_VERSION
        and message.get("type") == "get-status"
    ):
        return _status_response(executable)
    url = validate_message(message)
    message_type = message.get("type") if isinstance(message, dict) else None
    if isinstance(message, dict):
        _store_browser_thumbnail(url, message)
    argument = "--review-url" if message_type == "review-url" else "--add-candidate" if message_type == "add-candidate" else "--add-url"
    media_kind = message.get("media_kind") if isinstance(message, dict) else None
    source_page_url = (
        _validated_source_page_url(message)
        if isinstance(message, dict) and message_type in {"add-url", "add-candidate", "review-url"}
        else None
    )
    audio_only = message.get("audio_only", False) if isinstance(message, dict) else False
    if not isinstance(audio_only, bool):
        raise ProtocolError("audio_only must be a boolean")
    if message_type in {"add-candidate", "review-url"} and media_kind is not None:
        if media_kind not in {"hls", "dash"}:
            raise ProtocolError("media_kind must be hls or dash")
        argument = ("--review-url-" if message_type == "review-url" else "--add-candidate-") + media_kind
    title = message.get("title") if isinstance(message, dict) else None
    output_format = message.get("format")
    expected_size = _validated_size(message, "expected_size") if isinstance(message, dict) else None
    estimated_size = _validated_size(message, "estimated_size") if isinstance(message, dict) else None
    _log_size_handoff(
        "native-host-received",
        message_type=message_type,
        expected_size=expected_size,
        estimated_size=estimated_size,
        raw_expected_type=type(message.get("expected_size")).__name__ if isinstance(message, dict) and "expected_size" in message else "missing",
        raw_estimated_type=type(message.get("estimated_size")).__name__ if isinstance(message, dict) and "estimated_size" in message else "missing",
    )
    if output_format is not None and output_format not in {"mkv", "mp4", "m4a", "vtt"}:
        raise ProtocolError("format must be mkv, mp4, m4a or vtt")
    audio_url = message.get("audio_url") if isinstance(message, dict) else None
    if audio_url is not None:
        if message_type not in {"add-url", "review-url"}:
            raise ProtocolError("audio_url is supported only for add-url or review-url messages")
        audio_url = validate_message({"version": PROTOCOL_VERSION, "type": "add-url", "url": audio_url})
        if title is not None and (
            not isinstance(title, str) or len(title) > 200
            or any(ord(char) < 32 for char in title)
            or "/" in title or "\\" in title
        ):
            raise ProtocolError("title must be a safe string of at most 200 characters")
        payload = {"url": url, "audio_url": audio_url}
        if isinstance(title, str) and title.strip():
            payload["title"] = title.strip()
        if output_format is not None:
            payload["format"] = output_format
        if expected_size is not None:
            payload["expected_size"] = expected_size
        # Preserve the browser's approximate video-stream size for review.
        # It is an estimate, not a verified muxed-file size.
        if estimated_size is not None:
            payload["estimated_size"] = estimated_size
        if source_page_url is not None:
            payload["source_page_url"] = source_page_url
        if audio_only:
            payload["audio_only"] = True
        command = [executable, "--review-stream" if message_type == "review-url" else "--add-stream", json.dumps(payload, separators=(",", ":"), ensure_ascii=False)]
    else:
        payload: dict[str, object] = {"url": url}
        if title is not None:
            if (
                not isinstance(title, str) or len(title) > 200
                or any(ord(char) < 32 for char in title)
                or "/" in title or "\\" in title
            ):
                raise ProtocolError("title must be a safe string of at most 200 characters")
            if title.strip():
                payload["title"] = title.strip()
        if output_format is not None:
            payload["format"] = output_format
        if expected_size is not None:
            payload["expected_size"] = expected_size
        if estimated_size is not None:
            payload["estimated_size"] = estimated_size
        if media_kind is not None:
            payload["media_kind"] = media_kind
        if source_page_url is not None:
            payload["source_page_url"] = source_page_url
        if audio_only:
            payload["audio_only"] = True
        metadata_action = (
            "review-url-metadata" if message_type == "review-url"
            else "add-candidate-metadata" if message_type == "add-candidate"
            else "add-url-metadata"
        )
        command = [
            executable, "--" + metadata_action,
            json.dumps(payload, separators=(",", ":"), ensure_ascii=False),
        ]
    _log_size_handoff(
        "native-host-forward",
        action=command[1] if len(command) > 1 else "unknown",
        expected_size=payload.get("expected_size"),
        estimated_size=payload.get("estimated_size"),
    )
    try:
        result = subprocess.run(
            command,
            check=False,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
            timeout=15,
            env=os.environ.copy(),
        )
    except (OSError, subprocess.TimeoutExpired):
        return {"version": PROTOCOL_VERSION, "ok": False, "error": "Could not contact MediaGrab"}
    if result.returncode:
        # Do not echo URLs or subprocess output: either may contain signed tokens.
        return {"version": PROTOCOL_VERSION, "ok": False, "error": "MediaGrab rejected the request"}
    return {"version": PROTOCOL_VERSION, "ok": True}


def main() -> int:
    source, sink = sys.stdin.buffer, sys.stdout.buffer
    try:
        while True:
            message = read_message(source)
            if message is None:
                return 0
            try:
                response = handle_message(message)
            except ProtocolError as exc:
                response = {"version": PROTOCOL_VERSION, "ok": False, "error": str(exc)}
            write_message(sink, response)
    except ProtocolError:
        # stdout is reserved for native-messaging frames; diagnostics go to stderr.
        print("MediaGrab native host: malformed input frame", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
