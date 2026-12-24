"""Credential-free fresh profiles. Only observed tool results count as host evidence."""

from __future__ import annotations

import argparse
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
from tempfile import TemporaryDirectory
from threading import Thread

from indexed.lsp.protocol import notification, read_message, write_message

SOURCES = {
    "py": (
        "python",
        "def target():\n    return 3\n\ndef caller():\n    return target()\n",
        4,
    ),
    "ts": (
        "typescript",
        "function target(){\n    return 3;\n}\nfunction caller(){\n    return target();\n}\n",
        9,
    ),
}


def matches(response, uri, column):
    return response == [
        {
            "uri": uri,
            "range": {
                "start": {"line": 0, "character": column},
                "end": {"line": 0, "character": column + 6},
            },
        }
    ]


def run(command, root, env, data=None, timeout=35):
    try:
        process = subprocess.Popen(
            command,
            env=env,
            cwd=root,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
        )
    except OSError as error:
        return -1, b"", str(error)
    try:
        stdout, stderr = process.communicate(data, timeout=timeout)
    except subprocess.TimeoutExpired:
        os.killpg(process.pid, signal.SIGKILL)
        stdout, stderr = process.communicate()
        return -1, stdout, "timeout"
    return process.returncode, stdout, stderr.decode(errors="replace")[-800:]


def direct(command, root, env):
    frames = io.BytesIO()
    write_message(
        frames,
        {
            **notification(
                "initialize", {"rootUri": root.as_uri(), "capabilities": {}}
            ),
            "id": 1,
        },
    )
    write_message(frames, notification("initialized", {}))
    expected = {}
    for i, (ext, (language, source, col)) in enumerate(SOURCES.items(), 2):
        uri = (root / f"example.{ext}").as_uri()
        expected[i] = (uri, col)
        write_message(
            frames,
            notification(
                "textDocument/didOpen",
                {
                    "textDocument": {
                        "languageId": language,
                        "text": source,
                        "version": 1,
                        "uri": uri,
                    }
                },
            ),
        )
        write_message(
            frames,
            {
                **notification(
                    "textDocument/definition",
                    {
                        "textDocument": {"uri": uri},
                        "position": {"line": 4, "character": 13},
                    },
                ),
                "id": i,
            },
        )
    write_message(frames, {**notification("shutdown", {}), "id": 4})
    write_message(frames, notification("exit", {}))
    code, stdout, error = run(command, root, env, frames.getvalue())
    stream = io.BytesIO(stdout)
    results = {}
    while frame := read_message(stream):
        if "id" in frame:
            results[frame["id"]] = frame
    return {
        "transport": "direct LSP stdio",
        "exit": code,
        "error": error if code else None,
        "responses": results,
        "passed": code == 0
        and 1 in results
        and "result" in results[1]
        and "result" in results.get(4, {})
        and all(
            matches(results.get(i, {}).get("result"), *target)
            for i, target in expected.items()
        ),
    }


class ScriptedModel(BaseHTTPRequestHandler):
    """Loopback fixture emits deterministic tool calls, never answers or locations."""

    def log_message(self, *args):
        pass

    def do_POST(self):
        if (
            not self.path.endswith(("/chat/completions", "/messages", "/responses"))
            and "/messages?" not in self.path
        ):
            self.send_error(404)
            return
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        extra = [
            t
            for m in body.get("input", [])
            if isinstance(m, dict)
            for t in m.get("tools", [])
        ]
        self.server.state["extra"] = [
            [t.get("name"), t.get("type"), [f.get("name") for f in t.get("tools", [])]]
            for t in extra
        ]
        tools = [
            tool.get("function", tool)["name"]
            for tool in body.get("tools", [])
            if "name" in tool.get("function", tool)
        ]
        state = self.server.state
        state["tools"] = sorted(set(state.get("tools", []) + tools))
        calls = state["calls"]
        index = len(calls)
        if index:
            for msg in body.get("messages", body.get("input", [])):
                if not isinstance(msg, dict):
                    continue
                if msg.get("role") == "tool" or msg.get("type") in {
                    "function_call_output",
                    "custom_tool_call_output",
                }:
                    state["results"][msg.get("tool_call_id", msg.get("call_id"))] = (
                        msg.get("content", msg.get("output"))
                    )
                if isinstance(msg.get("content"), list):
                    for part in msg["content"]:
                        if part.get("type") == "tool_result":
                            state["results"][part["tool_use_id"]] = part["content"]
        name = next(
            (x for x in tools if x.lower() == "lsp" or x.endswith("__navigate")), None
        )
        if self.path.endswith("/responses"):
            name = "mcp__indexed__navigate"
        elif "execute" in tools:
            name = "execute"
        tool_id = f"call_{index}"
        offset = int(self.server.host == "opencode-mcp")
        if name and index < 2 + offset:
            file = f"example.{list(SOURCES)[max(0, index - offset)]}"
            args = (
                {
                    "operation": "goToDefinition",
                    "filePath": str(self.server.root / file),
                    "line": 5,
                    "character": 14,
                }
                if name.lower() == "lsp"
                else {
                    "collection": "code",
                    "path": file,
                    "line": 4,
                    "character": 13,
                    "relation": "definition",
                }
            )
            if name == "execute":
                if self.server.host == "opencode-mcp":
                    args = {
                        "code": "return await search('navigate')"
                        if index == 0
                        else "return await tools.indexed.navigate("
                        + json.dumps(args)
                        + ")"
                    }
                else:
                    args = {
                        "code": "return await search('lsp')"
                        if index == 0
                        else "return await search('definition')"
                    }
            calls.append({"name": name, "id": tool_id, "args": args})
        else:
            name = None
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()

        def event(kind="", **data):
            if kind:
                self.wfile.write(f"event: {kind}\n".encode())
                data["type"] = kind
            self.wfile.write(f"data: {json.dumps(data)}\n\n".encode())

        model = body.get("model")
        if self.path.endswith("/chat/completions"):

            def chunk(delta, stop=None):
                event(
                    id="chatcmpl-demo",
                    object="chat.completion.chunk",
                    created=1,
                    model=model,
                    choices=[{"index": 0, "delta": delta, "finish_reason": stop}],
                )

            chunk({"role": "assistant"})
            chunk(
                {
                    "tool_calls": [
                        {
                            "id": tool_id,
                            "index": 0,
                            "type": "function",
                            "function": {"name": name, "arguments": json.dumps(args)},
                        }
                    ]
                }
                if name
                else {"content": "done"}
            )
            chunk({}, "tool_calls" if name else "stop")
            self.wfile.write(b"data: [DONE]\n\n")
        elif self.path.endswith("/responses"):
            event("response.created", response={"id": "resp_" + tool_id})
            event(
                "response.output_item.done",
                item={
                    "id": "fc_" + tool_id,
                    "type": "custom_tool_call",
                    "call_id": tool_id,
                    "name": "exec",
                    "namespace": "functions",
                    "input": "text(await tools.mcp__indexed__navigate("
                    + json.dumps(args)
                    + "))",
                }
                if name
                else {
                    "type": "message",
                    "role": "assistant",
                    "content": [{"type": "output_text", "text": "done"}],
                },
            )
            event(
                "response.completed",
                response={"id": "resp_" + tool_id, "status": "completed"},
            )
        else:
            event(
                "message_start",
                message={
                    "id": "msg_" + tool_id,
                    "type": "message",
                    "role": "assistant",
                    "content": [],
                    "model": model,
                    "usage": {"input_tokens": 10, "output_tokens": 1},
                },
            )
            event(
                "content_block_start",
                index=0,
                content_block={
                    "type": "tool_use",
                    "id": tool_id,
                    "name": name,
                    "input": {},
                }
                if name
                else {"type": "text", "text": ""},
            )
            event(
                "content_block_delta",
                index=0,
                delta={"type": "input_json_delta", "partial_json": json.dumps(args)}
                if name
                else {"type": "text_delta", "text": "done"},
            )
            event("content_block_stop", index=0)
            event(
                "message_delta",
                delta={
                    "stop_reason": "tool_use" if name else "end_turn",
                    "stop_sequence": None,
                },
                usage={"output_tokens": 10},
            )
            event("message_stop")


def profile(home):
    (home / ".codex").mkdir()
    return {
        "HOME": str(home),
        "PATH": os.environ["PATH"],
        "HF_HOME": os.environ.get("HF_HOME", str(home / "hf")),
        "HF_HUB_OFFLINE": "1",
        "TRANSFORMERS_OFFLINE": "1",
        "CLAUDE_CONFIG_DIR": str(home / ".claude"),
        "CODEX_HOME": str(home / ".codex"),
        **{
            "XDG_" + k + "_HOME": str(home / k)
            for k in ("CONFIG", "CACHE", "DATA", "STATE")
        },
    }


def probe(host, root, env, command, url, home):
    binary = shutil.which(host.split("-")[0])
    if not binary:
        return {"status": "unavailable"}
    version = run([binary, "--version"], root, env)[1].decode().strip()
    row = {
        "version": version,
        "transport": "native LSP",
        "status": "unverified",
        "diagnostics": "unverified",
        "restart": "unverified",
        "removal": "disposable profile",
    }
    prompt = "Use goToDefinition on target in example.py and example.ts at line 5, character 14."
    if host in ("codex", "opencode-mcp"):
        row["transport"] = "MCP"
        init = run(
            [
                command[0],
                "index",
                "create",
                "files",
                "--collection",
                "code",
                "--path",
                ".",
                "--checkout-index",
            ],
            root,
            env,
            timeout=120,
        )
        row["index"] = [init[0], init[2], init[1].decode(errors="replace")[-500:]]
        (root / "indexed.toml").write_text(
            'version = 1\n[collections]\nuse = ["code"]\n'
        )
        update = run([command[0], "index", "update", "code"], root, env, timeout=120)
        row["update"] = [
            update[0],
            update[2],
            update[1].decode(errors="replace")[-500:],
        ]
        cli = run(
            [
                command[0],
                "index",
                "navigate",
                "example.py",
                "--collection",
                "code",
                "--line",
                "4",
                "--character",
                "13",
            ],
            root,
            env,
        )
        row["cli"] = [cli[0], cli[2], cli[1].decode(errors="replace")[-1000:]]
    if host == "claude":
        plugin = home / "plugin"
        (plugin / ".claude-plugin").mkdir(parents=True, exist_ok=True)
        (plugin / ".claude-plugin/plugin.json").write_text(
            json.dumps(
                {
                    "name": "indexed-probe",
                    "version": "0.1.0",
                    "lspServers": {
                        "indexed": {
                            "command": command[0],
                            "args": command[1:],
                            "extensionToLanguage": {
                                ".py": "python",
                                ".ts": "typescript",
                            },
                        }
                    },
                }
            )
        )
        env.update(
            ANTHROPIC_BASE_URL=url,
            ANTHROPIC_API_KEY="fixture",
            CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1",
            ENABLE_TOOL_SEARCH="false",
        )
        code, out, error = run([binary, "plugin", "validate", str(plugin)], root, env)
        row["validate"] = [code, out.decode(errors="replace"), error]
        args = [
            "-p",
            "--plugin-dir",
            str(plugin),
            "--strict-mcp-config",
            "--tools",
            "LSP",
            "--allowedTools",
            "LSP",
            "--no-session-persistence",
            "--output-format",
            "json",
            "--",
            prompt,
        ]
    elif host.startswith("opencode"):
        cfg = home / "opencode.json"
        cfg.write_text(
            json.dumps(
                {
                    "enabled_providers": ["probe"],
                    "provider": {
                        "probe": {
                            "npm": "@ai-sdk/openai-compatible",
                            "name": "Probe",
                            "options": {"baseURL": url + "/v1", "apiKey": "fixture"},
                            "models": {"probe": {"name": "Probe", "tool_call": True}},
                        }
                    },
                    "lsp": {
                        "indexed": {"command": command, "extensions": [".py", ".ts"]}
                    },
                    "permission": {
                        "lsp": "allow",
                        "bash": "deny",
                        "edit": "deny",
                        "webfetch": "deny",
                    },
                }
            )
        )
        if host == "opencode-mcp":
            options = json.loads(cfg.read_text())
            options["mcp"] = {
                "indexed": {
                    "type": "local",
                    "command": [command[0], "mcp", "run", "--workspace", str(root)],
                }
            }
            options["permission"]["indexed*"] = "allow"
            cfg.write_text(json.dumps(options))
        env.update(
            OPENCODE_CONFIG=str(cfg),
            OPENCODE_DISABLE_MODELS_FETCH="1",
            OPENCODE_DISABLE_LSP_DOWNLOAD="1",
            OPENCODE_EXPERIMENTAL_LSP_TOOL="1",
            OPENCODE_DISABLE_AUTOUPDATE="1",
        )
        args = [
            "--standalone",
            "run",
            "--format",
            "json",
            "--model",
            "probe/probe",
            prompt,
        ]
    else:
        code, out, error = run([binary, "features", "list"], root, env)
        row["native_discovery"] = {
            "exit": code,
            "lsp_features": [
                line for line in out.decode().splitlines() if "lsp" in line.lower()
            ],
            "status": "unverified",
        }
        row["transport"] = "MCP"
        options = {
            "model_provider": "probe",
            "model_providers.probe.name": "Probe",
            "model_providers.probe.base_url": url + "/v1",
            "model_providers.probe.wire_api": "responses",
            "mcp_servers.indexed.required": True,
            "mcp_servers.indexed.cwd": str(root),
            "mcp_servers.indexed.command": command[0],
            "mcp_servers.indexed.args": ["mcp", "run", "--workspace", str(root)],
            "mcp_servers.indexed.enabled_tools": ["navigate"],
            "mcp_servers.indexed.env_vars": [
                "INDEXED__DEVELOPER__PYTHON_SERVER",
                "INDEXED__DEVELOPER__TYPESCRIPT_SERVER",
            ],
            "mcp_servers.indexed.default_tools_approval_mode": "approve",
            "mcp_servers.indexed.env.HOME": str(home),
        }
        args = [
            "-a",
            "never",
            "exec",
            "--ephemeral",
            "-m",
            "gpt-6.2-sol",
            "--ignore-user-config",
            "--ignore-rules",
            "--skip-git-repo-check",
            "--sandbox",
            "read-only",
            "--json",
            *[
                arg
                for k, v in options.items()
                for arg in ("-c", k + "=" + json.dumps(v))
            ],
            prompt,
        ]
    code, out, error = run([binary, *args], root, env)
    row.update(exit=code, error=error, output=out.decode(errors="replace")[-2500:])
    return row


def score_host(host, root, state):
    outputs = {}
    for i, (ext, (_, _, column)) in enumerate(SOURCES.items()):
        offset = int(host == "opencode-mcp")
        result = state["results"].get(f"call_{i + offset}")
        outputs[ext] = "unverified"
        if host == "claude":
            if result == f"Defined in example.{ext}:1:{column + 1}":
                outputs[ext] = "verified-start"
        elif host in {"codex", "opencode-mcp"} and result:
            try:
                payload = (
                    json.loads(result[-1]["text"])["structuredContent"]
                    if host == "codex"
                    else json.loads(result)
                )
                if matches(
                    [edge["target"] for edge in payload["edges"]],
                    (root / f"example.{ext}").as_uri(),
                    column,
                ):
                    outputs[ext] = "verified-range"
            except (ValueError, TypeError, KeyError, IndexError):
                pass
    return outputs


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ["indexed", "providers", "out", "wheel"]:
        parser.add_argument("--" + key, type=Path, required=key != "wheel")
    args = parser.parse_args()
    args.out.mkdir(parents=True, mode=0o700)
    wheel = hashlib.sha256(args.wheel.read_bytes()).hexdigest() if args.wheel else None
    for host in ("direct", "claude", "opencode", "codex", "opencode-mcp"):
        if wheel and hashlib.sha256(args.wheel.read_bytes()).hexdigest() != wheel:
            raise ValueError("Wheel changed")
        with TemporaryDirectory() as d:
            home = Path(d).resolve()
            root = home / "repo"
            root.mkdir()
            env = profile(home)
            if host in ("codex", "opencode-mcp"):
                subprocess.run(
                    [
                        "git",
                        "clone",
                        "--quiet",
                        "--local",
                        "--no-checkout",
                        str(Path.cwd()),
                        str(root),
                    ],
                    env=env,
                    check=True,
                )
            for ext, (_, source, _) in SOURCES.items():
                (root / f"example.{ext}").write_text(source)
            command = [
                str(args.indexed.absolute()),
                "lsp",
                "--workspace-root",
                str(root),
            ]
            for lang, exe in [
                ("python", "pyright-langserver"),
                ("typescript", "typescript-language-server"),
            ]:
                path = str(args.providers.absolute() / exe)
                command.extend(["--" + lang + "-server", path])
                env["INDEXED__DEVELOPER__" + lang.upper() + "_SERVER"] = path
            if host == "direct":
                row = direct(command, root, env)
            else:
                with ThreadingHTTPServer(("127.0.0.1", 0), ScriptedModel) as server:
                    server.root = root
                    server.host = host
                    server.state = {"calls": [], "results": {}}
                    Thread(target=server.serve_forever, daemon=True).start()
                    try:
                        row = probe(
                            host,
                            root,
                            env,
                            command,
                            f"http://127.0.0.1:{server.server_port}",
                            home,
                        )
                        row["scripted_model"] = server.state
                        row["definition"] = score_host(host, root, server.state)
                        if row.get("exit") == 0 and all(
                            r.startswith("verified") for r in row["definition"].values()
                        ):
                            row["status"] = "definition observed"
                            server.state = {"calls": [], "results": {}}
                            again = (
                                probe(
                                    host,
                                    root,
                                    env,
                                    command,
                                    f"http://127.0.0.1:{server.server_port}",
                                    home,
                                )
                                if host == "claude"
                                else None
                            )
                            if again:
                                row["restart"] = {
                                    "exit": again.get("exit"),
                                    "results": server.state["results"],
                                    "definition": score_host(host, root, server.state),
                                }
                    finally:
                        server.shutdown()
        row["wheel_sha256"] = wheel
        (args.out / (host + ".json")).write_text(json.dumps(row, indent=2))
        print(host, row.get("exit"), row.get("passed", row.get("status")), flush=True)


if __name__ == "__main__":
    main()
