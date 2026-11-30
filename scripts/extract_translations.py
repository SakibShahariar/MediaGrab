#!/usr/bin/env python3
"""Generate a gettext POT catalog from user-facing string literals.

UI strings are currently plain literals in the GTK source. This script uses the
Python AST to collect strings passed to common label/title/message parameters so
translators have a usable catalog before runtime gettext wrapping is added.
"""
from __future__ import annotations

import argparse
import ast
from pathlib import Path

LABEL_KEYWORDS = {"title", "subtitle", "label", "text", "description", "heading", "body"}
CALL_NAMES = {"Adw.Toast.new", "Adw.AlertDialog", "Adw.StatusPage"}
TOAST_METHODS = {"add_toast"}


def collect(source: str) -> set[str]:
    tree = ast.parse(source)
    found: set[str] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        for keyword in node.keywords:
            if keyword.arg in LABEL_KEYWORDS and isinstance(keyword.value, ast.Constant):
                value = keyword.value.value
                if isinstance(value, str) and value.strip() and "\n" not in value:
                    found.add(value)
        if isinstance(node.func, ast.Attribute) and node.func.attr in TOAST_METHODS:
            for argument in node.args:
                if isinstance(argument, ast.Call) and isinstance(argument.func, ast.Attribute) and argument.func.attr == "new":
                    for value in argument.args:
                        if isinstance(value, ast.Constant) and isinstance(value.value, str):
                            found.add(value.value)
    return {item for item in found if len(item) <= 300}


def write_pot(messages: set[str], destination: Path) -> None:
    lines = [
        'msgid ""',
        'msgstr ""',
        '"Project-Id-Version: MediaGrab 0.1.0\\n"',
        '"Content-Type: text/plain; charset=UTF-8\\n"',
        '"Content-Transfer-Encoding: 8bit\\n"',
        "",
    ]
    for message in sorted(messages):
        escaped = message.replace("\\", "\\\\").replace('"', '\\"')
        lines.append(f'msgid "{escaped}"')
        lines.append('msgstr ""')
        lines.append("")
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text("\n".join(lines), encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=Path("app/mediagrab"))
    parser.add_argument("--output", type=Path, default=Path("po/mediagrab.pot"))
    args = parser.parse_args()
    messages: set[str] = set()
    for path in sorted(args.source.rglob("*.py")):
        messages |= collect(path.read_text(encoding="utf-8"))
    write_pot(messages, args.output)
    print(f"Wrote {len(messages)} messages to {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
