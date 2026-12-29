"""Tests for the guided browser integration installer."""
from __future__ import annotations

from pathlib import Path

from scripts import install_browser_integration as installer


def test_extension_directory_finds_repository_extension() -> None:
    assert installer.extension_directory("firefox") == (
        Path(__file__).parents[1] / "browser-extension" / "firefox"
    )
    assert installer.extension_directory("chromium") == (
        Path(__file__).parents[1] / "browser-extension" / "chromium"
    )


def test_installer_registers_both_bridges_and_prints_load_steps(
    monkeypatch, capsys
) -> None:
    calls: list[list[str]] = []

    def fake_install(args: list[str]) -> int:
        calls.append(args)
        return 0

    monkeypatch.setattr(installer, "install_native_host_main", fake_install)

    assert installer.main(["--browser", "both"]) == 0
    assert calls == [["--browser", "both", "--extension-id", installer.CHROMIUM_EXTENSION_ID]]
    output = capsys.readouterr().out
    assert "about:debugging#/runtime/this-firefox" in output
    assert "Load unpacked" in output
    assert str(installer.extension_directory("firefox")) in output
    assert str(installer.extension_directory("chromium")) in output


def test_uninstall_does_not_print_extension_install_instructions(
    monkeypatch, capsys
) -> None:
    calls: list[list[str]] = []
    monkeypatch.setattr(
        installer, "install_native_host_main",
        lambda args: calls.append(args) or 0,
    )

    assert installer.main(["--browser", "firefox", "--uninstall"]) == 0
    assert calls == [["--browser", "firefox", "--extension-id", installer.CHROMIUM_EXTENSION_ID, "--uninstall"]]
    assert "Next: load the browser extension" not in capsys.readouterr().out


def test_zen_uses_firefox_bridge_and_zen_profile(monkeypatch, capsys) -> None:
    calls: list[list[str]] = []
    monkeypatch.setattr(
        installer, "install_native_host_main",
        lambda args: calls.append(args) or 0,
    )

    assert installer.main(["--browser", "zen"]) == 0
    assert calls == [[
        "--browser", "firefox",
        "--extension-id", installer.CHROMIUM_EXTENSION_ID,
        "--config-root", str(Path.home() / ".zen"),
    ]]
    output = capsys.readouterr().out
    assert "registered in ~/.zen" in output
    assert "install_zen_extension.py" in output
