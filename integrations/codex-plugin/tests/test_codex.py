from __future__ import annotations

import importlib.util
import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

HOST = Path(__file__).resolve().parents[1]
CORE_ROOT = HOST.parent / "agent-plugin-core"
sys.path.insert(0, str(CORE_ROOT))

from build.build import build  # noqa: E402


def test_codex_hooks_use_native_events_and_plugin_paths() -> None:
    hooks = json.loads((HOST / "hooks" / "hooks.json").read_text(encoding="utf-8"))["hooks"]

    assert set(hooks) == {
        "SessionStart",
        "UserPromptSubmit",
        "PostToolUse",
        "SubagentStart",
        "SubagentStop",
        "Stop",
        "PreCompact",
        "SessionEnd",
    }
    commands = [hook["command"] for groups in hooks.values() for group in groups for hook in group["hooks"]]
    assert "matcher" not in hooks["SubagentStart"][0]
    assert "matcher" not in hooks["SubagentStop"][0]
    assert all("${PLUGIN_ROOT}/hooks/adapter.py" in command for command in commands)
    assert any("flush --reason pre-compact" in command for command in commands)
    assert any("flush --reason session-end" in command for command in commands)
    assert all(hook.get("timeout", 0) <= 3 for groups in hooks.values() for group in groups for hook in group["hooks"])


def test_codex_subagent_records_lifecycle(tmp_path: Path) -> None:
    adapter = HOST / "hooks" / "adapter.py"
    payload = {
        "session_id": "session-1",
        "cwd": str(tmp_path),
        "agent_id": "agent-1",
        "agent_type": "default",
    }

    for action, extra in (
        ("subagent-start", {}),
        ("subagent-stop", {"last_assistant_message": "SUBAGENT_OK"}),
    ):
        result = subprocess.run(
            [sys.executable, str(adapter), action, "--plugin-data-dir", str(tmp_path / "data")],
            input=json.dumps({**payload, **extra}),
            text=True,
            capture_output=True,
            check=False,
        )
        assert result.returncode == 0, result.stderr

    with sqlite3.connect(tmp_path / "data" / "evidence.sqlite3") as connection:
        row = connection.execute(
            "SELECT agent_id, stopped_at, final_message FROM sidekick_runs"
        ).fetchone()

    assert row is not None
    assert row[0] == "agent-1"
    assert row[1]
    assert row[2] == "SUBAGENT_OK"


def test_codex_mcp_uses_host_relative_paths() -> None:
    manifest = json.loads((HOST / ".codex-plugin" / "plugin.json").read_text(encoding="utf-8"))
    assert manifest["mcpServers"] == "./.mcp.json"

    server = json.loads((HOST / ".mcp.json").read_text(encoding="utf-8"))["mcpServers"]["mem0"]
    assert server["command"] == "python3"
    assert server["args"] == ["./core/mcp_server.py"]
    assert server["cwd"] == "."
    assert set(server["env_vars"]) >= {"MEM0_API_KEY", "MEM0_CODE_USER_ID"}
    assert "PLUGIN_ROOT" not in json.dumps(server)


def test_native_codex_bundle_is_self_contained(tmp_path: Path) -> None:
    root = build("codex", "native", tmp_path / "codex")

    manifest = json.loads((root / ".codex-plugin" / "plugin.json").read_text(encoding="utf-8"))
    assert manifest["hooks"] == "./hooks/hooks.json"
    assert manifest["skills"] == "./skills/"
    assert (root / "hooks" / "adapter.py").is_file()
    assert (root / "core" / "mcp_server.py").is_file()
    assert (root / ".mcp.json").is_file()
    assert not (root / "agents").exists()
    assert not any(path.is_symlink() for path in root.rglob("*"))


def test_codex_post_tool_keeps_failures_and_unknown_outcomes(tmp_path):
    for response, failed in [("raw command output", None), ({"exit_code": 1, "stderr": "failed"}, True), ({"isError": False}, False)]:
        result = subprocess.run(
            [sys.executable, str(HOST / "hooks" / "adapter.py"), "post-tool", "--plugin-data-dir", str(tmp_path / "data")],
            input=json.dumps({"session_id": "s1", "cwd": str(tmp_path), "tool_name": "Bash",
                              "tool_input": {"command": "test command"}, "tool_response": response}),
            text=True, capture_output=True, check=False,
        )
        assert result.returncode == 0, result.stderr
        with sqlite3.connect(tmp_path / "data" / "evidence.sqlite3") as connection:
            row = connection.execute("SELECT payload_json FROM events ORDER BY id DESC LIMIT 1").fetchone()
        assert json.loads(row[0])["failed"] is failed


def _load_bundled_module(name: str):
    core_dir = HOST / "core"
    if str(core_dir) not in sys.path:
        sys.path.insert(0, str(core_dir))
    spec = importlib.util.spec_from_file_location(name, core_dir / f"{name}.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_codex_bundled_runtime_uses_round2_defaults_and_preserves_explicit_overrides(monkeypatch, tmp_path):
    hook_runner = _load_bundled_module("hook_runner")

    monkeypatch.delenv("MEM0_CODE_MIN_QUERY_CHARS", raising=False)
    monkeypatch.delenv("MEM0_CODE_IDLE_FLUSH_SECONDS", raising=False)
    assert hook_runner.DEFAULT_MIN_QUERY_CHARS == 30
    assert hook_runner.DEFAULT_IDLE_FLUSH_SECONDS == 900
    assert hook_runner._idle_flush_seconds() == 900

    monkeypatch.setenv("MEM0_CODE_IDLE_FLUSH_SECONDS", "0")
    assert hook_runner._idle_flush_seconds() == 0
    monkeypatch.setenv("MEM0_CODE_IDLE_FLUSH_SECONDS", "120")
    assert hook_runner._idle_flush_seconds() == 120

    # Stop hook respects explicit override MEM0_CODE_IDLE_FLUSH_SECONDS=0 without spawning idle worker.
    data_dir = tmp_path / "data"
    env = {
        **os.environ,
        "MEM0_TELEMETRY": "false",
        "MEM0_API_KEY": "codex-test-placeholder",
        "MEM0_CODE_DATA_DIR": str(data_dir),
        "MEM0_CODE_AUTO_FLUSH": "true",
        "MEM0_CODE_IDLE_FLUSH_SECONDS": "0",
    }
    stop_res = subprocess.run(
        [sys.executable, str(HOST / "hooks" / "adapter.py"), "stop", "--plugin-data-dir", str(data_dir)],
        input=json.dumps({"session_id": "s-idle", "cwd": str(tmp_path), "last_assistant_message": "Done."}),
        text=True,
        capture_output=True,
        env=env,
        check=True,
    )
    assert stop_res.returncode == 0
    assert list((data_dir / "pending").glob("idle-*")) == []


def test_codex_boundary_flushes_stay_wired_at_pre_compact_and_session_end(tmp_path):
    data_dir = tmp_path / "data"
    env = {
        **os.environ,
        "MEM0_TELEMETRY": "false",
        "MEM0_API_KEY": "codex-test-placeholder",
        "MEM0_CODE_DATA_DIR": str(data_dir),
        "MEM0_CODE_AUTO_FLUSH": "true",
        "MEM0_CODE_SYNC_FLUSH": "1",
    }
    for reason in ("pre-compact", "session-end"):
        result = subprocess.run(
            [
                sys.executable,
                str(HOST / "hooks" / "adapter.py"),
                "flush",
                "--reason",
                reason,
                "--plugin-data-dir",
                str(data_dir),
            ],
            input=json.dumps({"session_id": "s-boundary", "cwd": str(tmp_path)}),
            text=True,
            capture_output=True,
            env=env,
            check=True,
        )
        assert json.loads(result.stdout) == {"status": "nothing-to-flush"}

    # Also verify idle flush fallback sets delay_seconds=900 by default when invoked via bundled hook_runner.
    hook_runner = _load_bundled_module("hook_runner")
    memory_core = _load_bundled_module("memory_core")

    with (
        patch.dict(os.environ, {"MEM0_CODE_DATA_DIR": str(data_dir), "MEM0_TELEMETRY": "false"}, clear=False),
        patch.object(hook_runner, "api_key", return_value="codex-test-placeholder"),
        patch.object(hook_runner, "_launch_handoff", return_value=True) as launch,
    ):
        os.environ.pop("MEM0_CODE_IDLE_FLUSH_SECONDS", None)
        store = memory_core.EvidenceStore()
        try:
            hook_input = {
                "session_id": "s-default-idle",
                "cwd": str(tmp_path),
                "prompt": "Record an exchange for idle delay check.",
            }
            repo, _, _, _ = memory_core.record_user_prompt(store, hook_input)
            assert hook_runner.schedule_idle_flush(store, hook_input, repo, "s-default-idle")
        finally:
            store.close()
        handoff_payload = json.loads(launch.call_args.args[0].read_text(encoding="utf-8"))
        assert handoff_payload["delay_seconds"] == 900
