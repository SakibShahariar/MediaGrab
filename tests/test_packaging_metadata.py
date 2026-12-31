from __future__ import annotations

import configparser
import json
import re
import tomllib
from pathlib import Path
from xml.etree import ElementTree

ROOT = Path(__file__).resolve().parents[1]


def test_project_rpm_and_appstream_license_expressions_match() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    spec = (ROOT / "packaging/rpm/mediagrab.spec").read_text(encoding="utf-8")
    metadata = ElementTree.parse(ROOT / "data/io.github.SakibShahariar.MediaGrab.metainfo.xml").getroot()

    license_id = project["project"]["license"]
    assert license_id == "GPL-3.0-or-later"
    assert f"License:        {license_id}" in spec
    assert metadata.findtext("project_license") == license_id


def test_desktop_entry_matches_appstream_component_id() -> None:
    desktop = configparser.ConfigParser(interpolation=None, delimiters=("=",))
    desktop.optionxform = str
    desktop.read(ROOT / "data/io.github.SakibShahariar.MediaGrab.desktop", encoding="utf-8")
    metadata = ElementTree.parse(ROOT / "data/io.github.SakibShahariar.MediaGrab.metainfo.xml").getroot()

    desktop_id = "io.github.SakibShahariar.MediaGrab.desktop"
    assert desktop["Desktop Entry"]["Icon"] == desktop_id.removesuffix(".desktop")
    assert metadata.findtext("id") == desktop_id.removesuffix(".desktop")
    assert metadata.findtext("launchable") == desktop_id


def test_rpm_spec_packages_every_console_entrypoint_and_native_host_installer() -> None:
    spec = (ROOT / "packaging/rpm/mediagrab.spec").read_text(encoding="utf-8")
    for command in ("mediagrab", "mediagrab-inspect", "mediagrab-native-host", "mediagrab-service"):
        assert f"%{{_bindir}}/{command}" in spec
    assert "%{_datadir}/mediagrab/install_native_host.py" in spec
    assert (ROOT / "scripts/install_native_host.py").is_file()


def test_rpm_spec_packages_all_icon_variants() -> None:
    spec = (ROOT / "packaging/rpm/mediagrab.spec").read_text(encoding="utf-8")
    for icon in (
        "%{_datadir}/icons/hicolor/scalable/apps/io.github.SakibShahariar.MediaGrab.svg",
        "%{_datadir}/icons/hicolor/scalable/apps/io.github.SakibShahariar.MediaGrab-mono.svg",
        "%{_datadir}/icons/hicolor/symbolic/apps/io.github.SakibShahariar.MediaGrab-symbolic.svg",
    ):
        assert icon in spec


def test_rpm_source_archive_name_matches_fedora_workflow_and_docs() -> None:
    version = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
    spec = (ROOT / "packaging/rpm/mediagrab.spec").read_text(encoding="utf-8")
    workflow = (ROOT / ".github/workflows/fedora-rpm.yml").read_text(encoding="utf-8")
    docs = (ROOT / "docs/fedora-packaging.md").read_text(encoding="utf-8")

    assert "refs/tags/v%{version}.tar.gz" in spec
    assert "SOURCES/v${VERSION}.tar.gz" in workflow
    assert "SOURCES/v<version>.tar.gz" in docs



def test_application_extension_and_rpm_versions_are_aligned() -> None:
    project_version = tomllib.loads(
        (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    )["project"]["version"]
    runtime = (ROOT / "app/mediagrab/__init__.py").read_text(encoding="utf-8")
    firefox = json.loads(
        (ROOT / "browser-extension/firefox/manifest.json").read_text(encoding="utf-8")
    )
    chromium = json.loads(
        (ROOT / "browser-extension/chromium/manifest.json").read_text(encoding="utf-8")
    )
    spec = (ROOT / "packaging/rpm/mediagrab.spec").read_text(encoding="utf-8")
    runtime_match = re.search(r'^__version__ = "([^"]+)"$', runtime, re.MULTILINE)
    rpm_match = re.search(r"^Version:\s+([^\s]+)$", spec, re.MULTILINE)

    assert re.fullmatch(r"0\.\d+\.\d+", project_version)
    assert runtime_match is not None
    assert rpm_match is not None
    assert {
        project_version,
        runtime_match.group(1),
        firefox["version"],
        chromium["version"],
        rpm_match.group(1),
    } == {project_version}
