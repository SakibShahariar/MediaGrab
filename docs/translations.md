# Translations

MediaGrab's UI strings are not yet wrapped in runtime gettext calls, but a translator catalog is available:

```sh
python scripts/extract_translations.py --output po/mediagrab.pot
```

The script scans `app/mediagrab/*.py` with the Python AST and collects string literals passed to common GTK label/title/description/heading/body parameters and toast messages. Regenerate the POT whenever UI text changes.

To create a translation, copy `po/mediagrab.pot` to `po/<locale>.po` (for example `po/de.po`), fill in `msgstr` values, and compile it with `msgfmt -o <locale>.mo`. Locale loading and layout verification are still outstanding work; see issue #40.
