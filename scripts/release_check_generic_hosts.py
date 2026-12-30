"""Verify packaged installers for hosts with offline configuration fixtures."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
from typing import Any

from indexed.cli.installer import formats, spec

BESPOKE = {"claude-code", "codex", "opencode"}


def files(home: Path) -> dict[str, bytes]:
    return {
        str(path.relative_to(home)): path.read_bytes()
        for path in home.rglob("*")
        if path.is_file() and not path.name.endswith(".bak")
    }


def lifecycle(cli: Path, descriptor: spec.HostSpec, home: Path) -> dict[str, Any]:
    home.mkdir()
    os.environ["HOME"] = str(home)
    env = {
        name: value
        for name, value in os.environ.items()
        if name
        not in {
            "HERMES_HOME",
            "OPENCLAW_STATE_DIR",
            "PI_CODING_AGENT_DIR",
            "PI_CONFIG_DIR",
        }
    }
    env["XDG_CONFIG_HOME"] = str(home / "config")
    config = spec.config_path(descriptor, env)
    assert config.is_relative_to(home), config
    config.parent.mkdir(parents=True, exist_ok=True)
    seed = (
        "foreign_setting: untouched\n"
        if descriptor.config_format == "yaml"
        else '{"foreign_setting": "untouched"}\n'
    )
    config.write_text(seed, encoding="utf-8")
    initial = files(home)

    def invoke(*args: str) -> None:
        result = subprocess.run(
            [cli, "install", descriptor.name, *args],
            env=env,
            cwd=home,
            text=True,
            capture_output=True,
            timeout=60,
            check=False,
        )
        print(result.stdout, end="", flush=True)
        if result.returncode:
            raise RuntimeError(
                f"{descriptor.name} installer exited {result.returncode}\n{result.stderr}"
            )

    invoke("--dry-run")
    assert files(home) == initial, descriptor.name
    invoke()
    document = formats.read(
        descriptor.config_format, config.read_text(encoding="utf-8"), config
    )
    entry = formats.entry_of(document, descriptor.server_key)
    assert document["foreign_setting"] == "untouched", document
    assert Path(entry["command"]).resolve() == cli.resolve() and entry["args"] == [
        "mcp",
        "run",
    ], entry
    first = files(home)
    if descriptor.name != "claude-desktop":
        assert any(path.endswith("index-use/SKILL.md") for path in first), sorted(first)
    invoke()
    assert files(home) == first, descriptor.name
    invoke("--remove")
    after = files(home)
    config_path = str(config.relative_to(home))
    assert set(after) == {config_path}, after.keys()
    assert formats.read(
        descriptor.config_format, after[config_path].decode(), config
    ) == {"foreign_setting": "untouched"}
    return {
        "host": descriptor.name,
        "config": config_path,
        "config_format": descriptor.config_format,
        "installed_assets": sorted(set(first) - set(initial)),
        "coverage": "isolated configuration and installed assets",
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("indexed", type=Path)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    checks = [
        lifecycle(args.indexed, spec.get(name), args.out.parent / name)
        for name in spec.names()
        if name not in BESPOKE
    ]
    args.out.write_text(json.dumps(checks, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
