"""Tests for the guided browser integration installer."""
from __future__ import annotations

import json
from pathlib import Path

from scripts import install_browser_integration as installer


def test_extension_directory_finds_repository_extension() -> None:
    root = Path(__file__).parents[1]
    assert installer.extension_directory("firefox") == root / "browser-extension" / "firefox"
    assert installer.extension_directory("chromium") == root / "browser-extension" / "chromium"


def test_stage_extension_copies_to_stable_user_location(tmp_path, monkeypatch) -> None:
    source = tmp_path / "source"
    source.mkdir()
    (source / "manifest.json").write_text('{"name":"MediaGrab"}')
    monkeypatch.setattr(installer, "extension_directory", lambda browser: source)
    monkeypatch.setattr(installer, "EXTENSION_INSTALL_ROOT", tmp_path / "installed")

    destination = installer.stage_extension("chromium")
    assert destination == tmp_path / "installed" / "chromium"
    assert json.loads((destination / "manifest.json").read_text()) == {"name": "MediaGrab"}


def test_installer_registers_both_bridges_and_prints_load_steps(
    monkeypatch, capsys, tmp_path
) -> None:
    calls: list[list[str]] = []
    staged = []

    def fake_install(args: list[str]) -> int:
        calls.append(args)
        return 0

    def fake_stage(browser: str) -> Path:
        staged.append(browser)
        return tmp_path / browser

    monkeypatch.setattr(installer, "install_native_host_main", fake_install)
    monkeypatch.setattr(installer, "stage_extension", fake_stage)
    firefox_profile = tmp_path / "firefox-profile"
    chromium_profile = tmp_path / "chromium-profile"
    monkeypatch.setattr(
        installer, "discover_browser_profiles",
        lambda browser: [(browser + " profile", firefox_profile if browser == "firefox" else chromium_profile, True)],
    )

    assert installer.main(["--browser", "both"]) == 0
    assert calls == [["--browser", "both", "--extension-id", installer.CHROMIUM_EXTENSION_ID]]
    assert staged == ["firefox", "chromium"]
    output = capsys.readouterr().out
    assert "about:debugging#/runtime/this-firefox" in output
    assert "Load unpacked" in output
    assert str(tmp_path / "firefox" / "manifest.json") in output
    assert str(tmp_path / "chromium") in output
    assert str(firefox_profile) in output
    assert str(chromium_profile) in output


def test_uninstall_does_not_stage_extensions(monkeypatch, capsys) -> None:
    calls: list[list[str]] = []
    monkeypatch.setattr(
        installer, "install_native_host_main",
        lambda args: calls.append(args) or 0,
    )
    monkeypatch.setattr(
        installer, "stage_extension",
        lambda browser: (_ for _ in ()).throw(AssertionError("must not stage on uninstall")),
    )

    assert installer.main(["--browser", "firefox", "--uninstall"]) == 0
    assert calls == [[
        "--browser", "firefox", "--extension-id", installer.CHROMIUM_EXTENSION_ID,
        "--uninstall",
    ]]
    assert "Load Temporary Add-on" not in capsys.readouterr().out


def test_zen_profile_discovery_uses_default_profile(tmp_path) -> None:
    root = tmp_path / ".zen"
    profile_a = root / "Profiles" / "one"
    profile_b = root / "Profiles" / "two"
    profile_a.mkdir(parents=True)
    profile_b.mkdir(parents=True)
    (profile_a / "extensions.json").write_text('{"addons":[]}')
    (profile_b / "extensions.json").write_text('{"addons":[]}')
    (root / "profiles.ini").write_text(
        "[Profile0]\nName=default\nIsRelative=1\nPath=Profiles/one\nDefault=1\n"
        "[Profile1]\nName=secondary\nIsRelative=1\nPath=Profiles/two\n"
    )
    assert installer.discover_zen_profile(root) == profile_a.resolve()


def test_zen_profile_discovery_requires_choice_when_ambiguous(tmp_path) -> None:
    root = tmp_path / ".zen"
    for name in ("one", "two"):
        profile = root / name
        profile.mkdir(parents=True)
        (profile / "extensions.json").write_text('{"addons":[]}')
    try:
        installer.discover_zen_profile(root)
    except ValueError as exc:
        assert "--profile" in str(exc)
    else:
        raise AssertionError("ambiguous profiles must not be guessed")


def test_zen_guided_setup_installs_profile_xpi_without_editing_extensions_json(
    monkeypatch, capsys, tmp_path
) -> None:
    profile = tmp_path / "zen-profile"
    profile.mkdir()
    metadata = profile / "extensions.json"
    original_metadata = '{"addons": []}'
    metadata.write_text(original_metadata)
    source = tmp_path / "extension"
    source.mkdir()
    (source / "manifest.json").write_text(json.dumps({
        "manifest_version": 2,
        "name": "MediaGrab",
        "version": "0.1.0",
        "permissions": ["nativeMessaging"],
        "browser_specific_settings": {"gecko": {"id": installer.FIREFOX_ID}},
    }))
    (source / "background.js").write_text("// background")
    calls: list[list[str]] = []
    monkeypatch.setattr(
        installer, "install_native_host_main",
        lambda args: calls.append(args) or 0,
    )
    monkeypatch.setattr(installer, "stage_extension", lambda browser: source)

    assert installer.main(["--browser", "zen", "--profile", str(profile)]) == 0
    assert calls == [[
        "--browser", "firefox",
        "--extension-id", installer.CHROMIUM_EXTENSION_ID,
        "--config-root", str(Path.home() / ".zen"),
    ]]
    import zipfile
    xpi = profile / "extensions" / f"{installer.FIREFOX_ID}.xpi"
    assert xpi.is_file()
    with zipfile.ZipFile(xpi) as archive:
        assert "manifest.json" in archive.namelist()
        assert "background.js" in archive.namelist()
        manifest = json.loads(archive.read("manifest.json"))
        assert manifest["browser_specific_settings"]["gecko"]["id"] == installer.FIREFOX_ID
    assert metadata.read_text() == original_metadata
    userjs = (profile / "user.js").read_text()
    assert installer.ZEN_USERJS_BEGIN in userjs
    assert 'user_pref("xpinstall.signatures.required", false);' in userjs
    assert 'user_pref("extensions.autoDisableScopes", 14);' in userjs
    assert 'user_pref("extensions.startupScanScopes", 1);' in userjs
    output = capsys.readouterr().out
    assert "Packaged MediaGrab into the Zen profile" in output
    assert "does not edit extensions.json" in output


def test_zen_uninstall_removes_only_managed_xpi_and_userjs_block(monkeypatch, tmp_path) -> None:
    profile = tmp_path / "zen-profile"
    profile.mkdir()
    (profile / "extensions").mkdir()
    (profile / "extensions.json").write_text('{"addons": []}')
    xpi = profile / "extensions" / f"{installer.FIREFOX_ID}.xpi"
    xpi.write_bytes(b"MediaGrab")
    userjs = profile / "user.js"
    userjs.write_text('user_pref("keep.this", true);\n' + installer._managed_userjs_block())
    calls: list[list[str]] = []
    monkeypatch.setattr(
        installer, "install_native_host_main",
        lambda args: calls.append(args) or 0,
    )

    assert installer.main([
        "--browser", "zen", "--profile", str(profile), "--uninstall"
    ]) == 0
    assert not xpi.exists()
    assert userjs.read_text() == 'user_pref("keep.this", true);\n'
    assert calls[0][-1] == "--uninstall"


def test_zen_profile_discovery_uses_install_default_path(tmp_path) -> None:
    root = tmp_path / ".zen"
    profile = root / "Profiles" / "release"
    profile.mkdir(parents=True)
    (profile / "extensions.json").write_text('{"addons":[]}')
    (root / "profiles.ini").write_text(
        "[Profile0]\nName=old\nIsRelative=1\nPath=Profiles/old\n"
        "[InstallABC]\nDefault=Profiles/release\n"
    )
    assert installer.discover_zen_profile(root) == profile.resolve()


def test_running_browser_prompt_retries_until_closed(monkeypatch, capsys) -> None:
    states = iter([True, True, False])
    answers = iter(["r", "r"])
    monkeypatch.setattr(installer, "browser_is_running", lambda browser: next(states))
    monkeypatch.setattr("builtins.input", lambda prompt: next(answers))

    assert installer.wait_for_browser_to_close("firefox") is True
    output = capsys.readouterr().out
    assert "Firefox is still running" in output
    assert "Close the browser completely" in output
    assert "[R] Retry" in output


def test_running_browser_prompt_can_be_cancelled_without_changes(monkeypatch, capsys) -> None:
    monkeypatch.setattr(installer, "browser_is_running", lambda browser: True)
    monkeypatch.setattr("builtins.input", lambda prompt: "c")

    assert installer.wait_for_browser_to_close("brave") is False
    output = capsys.readouterr().out
    assert "Brave is still running" in output
    assert "Setup cancelled" in output


def test_running_browser_prompt_handles_eof_as_cancel(monkeypatch, capsys) -> None:
    monkeypatch.setattr(installer, "browser_is_running", lambda browser: True)
    monkeypatch.setattr(
        "builtins.input",
        lambda prompt: (_ for _ in ()).throw(EOFError()),
    )

    assert installer.wait_for_browser_to_close("zen") is False
    assert "Setup cancelled" in capsys.readouterr().out


def test_zen_setup_does_not_mutate_a_running_profile(monkeypatch, tmp_path) -> None:
    profile = tmp_path / "zen-profile"
    profile.mkdir()
    (profile / "extensions.json").write_text('{"addons":[]}')
    monkeypatch.setattr(installer, "browser_is_running", lambda browser: True)
    monkeypatch.setattr("builtins.input", lambda prompt: "c")
    calls = []
    monkeypatch.setattr(
        installer, "install_native_host_main",
        lambda args: calls.append(args) or 0,
    )

    assert installer.main(["--browser", "zen", "--profile", str(profile)]) == 1
    assert calls == []



def test_chromium_profile_discovery_uses_local_state_last_used(tmp_path, monkeypatch) -> None:
    root = tmp_path / "chromium"
    default = root / "Default"
    work = root / "Profile 2"
    default.mkdir(parents=True)
    work.mkdir()
    (default / "Preferences").write_text("{}")
    (work / "Preferences").write_text("{}")
    (root / "Local State").write_text(json.dumps({
        "profile": {
            "last_used": "Profile 2",
            "info_cache": {
                "Default": {"name": "Personal"},
                "Profile 2": {"name": "Work"},
            },
        }
    }))
    monkeypatch.setattr(installer, "browser_profile_root", lambda browser: root)
    profiles = installer.discover_browser_profiles("chromium")
    assert [(name, path, default) for name, path, default in profiles] == [
        ("Personal", default.resolve(), False),
        ("Work", work.resolve(), True),
    ]


def test_profile_chooser_selects_user_choice(monkeypatch, capsys, tmp_path) -> None:
    profiles = [
        ("Personal", tmp_path / "Default", True),
        ("Work", tmp_path / "Profile 2", False),
    ]
    monkeypatch.setattr("builtins.input", lambda prompt: "2")
    assert installer.choose_browser_profile("chrome", profiles) == profiles[1][1]
    output = capsys.readouterr().out
    assert "Personal  ★ recommended" in output
    assert "Work" in output


def test_profile_chooser_uses_suggested_default_on_empty_input(monkeypatch, tmp_path) -> None:
    profiles = [
        ("Personal", tmp_path / "Default", True),
        ("Work", tmp_path / "Profile 2", False),
    ]
    monkeypatch.setattr("builtins.input", lambda prompt: "")
    assert installer.choose_browser_profile("firefox", profiles) == profiles[0][1]
