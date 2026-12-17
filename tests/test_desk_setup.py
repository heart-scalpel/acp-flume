"""Validate first-run configuration without relying on a developer's CLI installations."""

import sys
from pathlib import Path

import pytest

from server.desk import setup


@pytest.fixture
def checkout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    (tmp_path / "examples").mkdir()
    (tmp_path / "examples/cli.yaml").write_text("direct")
    (tmp_path / "config.example.yaml").write_text("echo")
    (tmp_path / ".env").write_text("# FLUME_CODEX_PATH=/example\nKEEP=this\n")
    commands = tmp_path / "CLI tools"
    commands.mkdir()
    for cli in ("agy", "claude", "codex"):
        (commands / cli).symlink_to(sys.executable)
    monkeypatch.setenv("PATH", str(commands))
    for key in ("FLUME_CODEX_PATH", "FLUME_CLAUDE_PATH", "CODEX_APP_RUNTIME_CLI_PATH"):
        monkeypatch.delenv(key, raising=False)
    return tmp_path


@pytest.mark.parametrize("echo", [False, True])
def test_quickstart_configures_cli_paths_once(checkout: Path, monkeypatch: pytest.MonkeyPatch, echo: bool) -> None:
    monkeypatch.setattr(setup, "_supports_discussions", lambda program: True)
    config = checkout / "config.yaml"
    if echo:
        config.write_text("echo")
    setup.configure(checkout)
    setup.configure(checkout)
    assert config.read_text() == "direct"
    variables = (checkout / ".env").read_text().splitlines()
    assert "KEEP=this" in variables
    for cli in ("codex", "claude"):
        assert variables.count(f"FLUME_{cli.upper()}_PATH='{checkout / 'CLI tools' / cli}'") == 1


def test_quickstart_preserves_custom_configuration(checkout: Path) -> None:
    config = checkout / "config.yaml"
    config.write_text("my own routes")
    env = (checkout / ".env").read_bytes()
    setup.configure(checkout)
    assert config.read_text() == "my own routes"
    assert (checkout / ".env").read_bytes() == env


def test_incompatible_explicit_cli_leaves_configuration_intact(checkout: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FLUME_CODEX_PATH", sys.executable)
    env = (checkout / ".env").read_bytes()
    with pytest.raises(ValueError, match="FLUME_CODEX_PATH"):
        setup.configure(checkout)
    assert not (checkout / "config.yaml").exists()
    assert (checkout / ".env").read_bytes() == env
