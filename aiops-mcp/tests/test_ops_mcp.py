"""Unit tests for ops-mcp-server and ops-sentinel."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from unittest.mock import patch

ROOT_DIR = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT_DIR / "aiops-mcp"))
sys.path.insert(0, str(ROOT_DIR / "sentinel"))

import ops_sentinel  # noqa: E402, I001
import ops_mcp_server  # noqa: E402, I001


def test_mcp_initialize_and_tools_list() -> None:
    init_resp = ops_mcp_server.handle_rpc_request(
        {"jsonrpc": "2.0", "id": 1, "method": "initialize"}
    )
    assert init_resp is not None
    assert init_resp["result"]["serverInfo"]["name"] == "ops-homelab"

    list_resp = ops_mcp_server.handle_rpc_request(
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}
    )
    assert list_resp is not None
    tools = list_resp["result"]["tools"]
    assert len(tools) == 8
    names = {t["name"] for t in tools}
    assert "homelab_status" in names
    assert "power_telemetry" in names
    assert "homelab_action" in names


def test_secret_redaction() -> None:
    raw = "Environment=MARIADB_ROOT_PASSWORD=SuperSecret123\nAuthorization: Bearer eyJhbGciOi"
    cleaned = ops_mcp_server.redact_secrets(raw)
    assert "SuperSecret123" not in cleaned
    assert "eyJhbGciOi" not in cleaned
    assert "[REDACTED]" in cleaned


def test_homelab_action_allowlist_guard() -> None:
    blocked_unit = ops_mcp_server.handle_homelab_action("sshd.service", "restart")
    assert blocked_unit["ok"] is False
    assert "ALLOWED_UNITS" in blocked_unit["error"]

    blocked_act = ops_mcp_server.handle_homelab_action("caddy.service", "disable")
    assert blocked_act["ok"] is False
    assert "ALLOWED_ACTIONS" in blocked_act["error"]


def test_sentinel_circuit_breaker(tmp_path: Path) -> None:
    state_file = tmp_path / "state.json"

    def fake_run_cmd(cmd: list[str], *, timeout: float = 10.0) -> tuple[int, str, str]:
        if "is-active" in cmd:
            return 3, "failed", ""
        return 0, "", ""

    with patch.object(ops_sentinel, "run_cmd", side_effect=fake_run_cmd), patch(
        "time.sleep", return_value=None
    ):
        r1 = ops_sentinel.check_and_heal(
            state_path=state_file, units=("caddy.service",), now_ts=1000.0
        )
        assert r1["failed"] == ["caddy.service (failed)"]

        r2 = ops_sentinel.check_and_heal(
            state_path=state_file, units=("caddy.service",), now_ts=1100.0
        )
        assert r2["failed"] == ["caddy.service (failed)"]

        # 3rd failure within 60m trips the circuit breaker (no further restart storm)
        r3 = ops_sentinel.check_and_heal(
            state_path=state_file, units=("caddy.service",), now_ts=1200.0
        )
        assert r3["circuit_open"] == ["caddy.service"]
        saved = json.loads(state_file.read_text(encoding="utf-8"))
        assert len(saved["restarts"]["caddy.service"]) == 2
