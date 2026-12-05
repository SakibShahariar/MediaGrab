"""Runtime translation support for MediaGrab's GTK interface."""
from __future__ import annotations

import gettext
import os
from pathlib import Path

DOMAIN = "mediagrab"

_translation: gettext.NullTranslations = gettext.NullTranslations()


def locale_directory() -> Path:
    """Return the configured or source-tree locale directory."""
    configured = os.environ.get("MEDIAGRAB_LOCALE_DIR", "").strip()
    if configured:
        return Path(configured).expanduser()
    return Path(__file__).resolve().parents[2] / "locale"


def setup_translations(language: str | None = None) -> gettext.NullTranslations:
    """Load a compiled catalog and install it for UI strings."""
    global _translation
    _translation = gettext.translation(
        DOMAIN,
        localedir=str(locale_directory()),
        languages=[language] if language else None,
        fallback=True,
    )
    return _translation


def _(message: str) -> str:
    """Translate a UI string at runtime."""
    return _translation.gettext(message)
