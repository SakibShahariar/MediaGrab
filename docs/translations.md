# Translations

MediaGrab wraps its main UI strings in runtime gettext calls and ships a
pseudo-locale used to verify that catalogs load correctly.

```sh
python scripts/extract_translations.py --output po/mediagrab.pot
msgfmt -o locale/<locale>/LC_MESSAGES/mediagrab.mo po/<locale>.po
```

The extractor scans `app/mediagrab/*.py` with the Python AST and collects string
literals passed to common GTK label/title/description/heading/body parameters and
toast messages. Regenerate the POT whenever UI text changes.

To create a translation, copy `po/mediagrab.pot` to `po/<locale>.po` (for example
`po/de.po`), fill in `msgstr` values, and compile the `.mo` file into
`locale/<locale>/LC_MESSAGES/`. At startup the app loads the catalog matching
`LANGUAGE`/`LANG` via `mediagrab.i18n.setup_translations()` and falls back to
English when no catalog is available. `MEDIAGRAB_LOCALE_DIR` overrides the
catalog location (useful for installed packages and tests).

A pseudo-locale at `locale/pseudo/LC_MESSAGES/` provides accented strings so
translation loading can be checked at runtime:

```sh
LANGUAGE=pseudo mediagrab
```

Layout verification for translated strings in other locales is still
outstanding work; see issue #40.
