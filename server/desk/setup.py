"""Prepare the local CLI template for a new checkout without copying machine state."""

import hashlib
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

_METHODS = ("InjectItems", "QueueAdd", "QueueDelete", "QueueList", "QueueStart", "TurnsList")
# Upgrade only unmodified quickstart templates. Preserve every local override.
_PREVIOUS_TEMPLATES = {
    "39cd1539e31d69938546c173bc66afd4d2ab09e79718672b91c2d023e634c1eb",
    "40b62fb3cd9d03dd17790b70319b9661919d90d6df45d17943e5cf771635d1c1",
}


def _supports_discussions(executable: str) -> bool:
    # Only inspect the local protocol. Do not start a chat or use model credits.
    with TemporaryDirectory(prefix="flume-schema-") as directory:
        try:
            result = subprocess.run(
                [executable, "app-server", "generate-json-schema", "--experimental", "--out", directory],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=20,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            return False
        return result.returncode == 0 and all(
            (Path(directory) / "v2" / f"Thread{method}Params.json").is_file() for method in _METHODS
        )


def _codex() -> str:
    configured = os.getenv("FLUME_CODEX_PATH")
    candidates = [configured] if configured else [os.getenv("CODEX_APP_RUNTIME_CLI_PATH"), "codex"]
    if not configured and sys.platform == "darwin":
        for app in ("Codex", "ChatGPT"):
            resources = Path("/Applications") / f"{app}.app/Contents/Resources"
            candidates.extend(
                [str(resources / "codex-cli/CodexCLI.app/Contents/MacOS/codex"), str(resources / "codex")]
            )
    for candidate in candidates:
        if candidate and (program := shutil.which(candidate)) and _supports_discussions(program):
            return str(Path(program).absolute())
    raise ValueError("未找到支持静默注入和队列的 Codex CLI。请升级或在 .env 指定 FLUME_CODEX_PATH。")


def configure(root: Path) -> None:
    config = root / "config.yaml"
    template = (root / "examples/cli.yaml").read_bytes()
    existing = config.read_bytes() if config.exists() else None
    generated = existing is not None and hashlib.sha256(existing).hexdigest() in _PREVIOUS_TEMPLATES
    if config.is_symlink() or (
        not generated and existing not in (None, template, (root / "config.example.yaml").read_bytes())
    ):
        print("保留自定义 config.yaml。请确认已启用至少两个评审助手。")
        return
    if not shutil.which("agy"):
        raise ValueError("未找到 agy，请先安装 Antigravity CLI 并将 agy 加入 PATH。")
    claude = shutil.which(os.getenv("FLUME_CLAUDE_PATH", "claude"))
    if not claude:
        raise ValueError("未找到 Claude Code。请安装 claude 或在 .env 指定 FLUME_CLAUDE_PATH。")
    programs = {"FLUME_CODEX_PATH": _codex(), "FLUME_CLAUDE_PATH": str(Path(claude).absolute())}
    env = root / ".env"
    content = env.read_text()
    additions: list[str] = []
    for name, value in programs.items():
        if re.search(rf"(?m)^[ \t]*(?:export[ \t]+)?{name}[ \t]*=", content):
            continue
        if any(char in value for char in "'\r\n"):
            raise ValueError(f"路径包含特殊字符，请手动在 .env 中指定 {name}。")
        additions.append(f"{name}='{value}'")
    if additions:
        with env.open("a") as output:
            output.write("\n" + "\n".join(additions) + "\n")
    if existing != template:
        config.write_bytes(template)
    print("本机 CLI 已就绪 · Codex 支持静默注入和队列 · 请确保三个 CLI 均已登录")


if __name__ == "__main__":
    try:
        configure(Path.cwd())
    except (OSError, ValueError) as exc:
        sys.exit(f"工作台配置失败 · {exc}")
