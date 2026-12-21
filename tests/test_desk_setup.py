"""Validate first-run configuration without relying on a developer's CLI installations."""

import hashlib
import socket
import sys
from pathlib import Path

import pytest

from server.desk import client, setup


@pytest.mark.parametrize(
    ("mode", "selection", "message"),
    [
        ("compose", "missing", "make docker-up"),
        ("compose", "other", "省略 --port"),
        ("compose", "same", "工作台未就绪"),
        ("invalid", "missing", "FLUME_DESK_MODE"),
        ("auto", "missing", "make web-build"),
        ("auto", "same", "工作台未就绪"),
    ],
)
def test_skill_offline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str, selection: str, message: str
) -> None:
    monkeypatch.setattr(client, "ROOT", tmp_path)
    monkeypatch.setattr(client, "STACK_PORT", tmp_path / "desk.port")
    monkeypatch.setenv("FLUME_DESK_MODE", mode)
    with socket.socket() as reserved:
        reserved.bind(("127.0.0.1", 0))
        port = reserved.getsockname()[1]
    if selection != "missing":
        client.STACK_PORT.write_text(str(port if selection == "same" else 2028))
    with client.local_client(port) as http, pytest.raises(RuntimeError, match=message):
        client._connect(http, port)
    assert not (tmp_path / ".local/desk").exists()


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


def test_quickstart_upgrades_only_the_unmodified_previous_template(
    checkout: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = checkout / "config.yaml"
    config.write_bytes(b"previous")
    monkeypatch.setattr(setup, "_PREVIOUS_TEMPLATES", {hashlib.sha256(config.read_bytes()).hexdigest()})
    monkeypatch.setattr(setup, "_supports_discussions", lambda program: True)
    setup.configure(checkout)
    assert config.read_text() == "direct"
    config.write_bytes(b"previous\n# local overrides")
    setup.configure(checkout)
    assert config.read_bytes() == b"previous\n# local overrides"


def test_incompatible_explicit_cli_leaves_configuration_intact(checkout: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FLUME_CODEX_PATH", sys.executable)
    env = (checkout / ".env").read_bytes()
    with pytest.raises(ValueError, match="FLUME_CODEX_PATH"):
        setup.configure(checkout)
    assert not (checkout / "config.yaml").exists()
    assert (checkout / ".env").read_bytes() == env
