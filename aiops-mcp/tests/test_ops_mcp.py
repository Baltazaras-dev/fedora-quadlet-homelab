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


def test_power_telemetry_sql_columns(tmp_path: Path) -> None:
    cnf_dir = tmp_path / ".config" / "power-tracker"
    cnf_dir.mkdir(parents=True)
    (cnf_dir / "client.cnf").write_text("[client]\n", encoding="utf-8")

    captured_cmds: list[list[str]] = []

    def fake_run_cmd(cmd: list[str], *, timeout: float = 8.0) -> tuple[int, str, str]:
        captured_cmds.append(cmd)
        return 0, "45.2\t120.5\t42.0\t38.5\t1.234", ""

    with (
        patch.object(ops_mcp_server.Path, "home", return_value=tmp_path),
        patch.object(ops_mcp_server, "run_cmd", side_effect=fake_run_cmd),
    ):
        res = ops_mcp_server.handle_power_telemetry(hours=12)

    assert res["ok"] is True
    assert res["window_hours"] == 12
    assert res["avg_watts"] == "45.2"
    assert res["peak_watts"] == "120.5"
    assert res["total_kwh"] == "1.234"
    sql = captured_cmds[0][-1]
    assert "total_est_w" in sql
    assert "energy_wh" in sql
    assert "total_w" not in sql


def test_non_dict_json_rpc_payloads() -> None:
    for invalid_req in ([], None):
        resp = ops_mcp_server.handle_rpc_request(invalid_req)
        assert resp is not None
        assert resp["error"]["code"] == -32600

    bad_params_resp = ops_mcp_server.handle_rpc_request(
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": []}
    )
    assert bad_params_resp is not None
    assert bad_params_resp["id"] == 3
    assert bad_params_resp["result"]["isError"] is True

    with patch.object(
        ops_mcp_server,
        "handle_homelab_status",
        return_value={"containers": [], "systemd_user_units": {}, "disk_free_gib": 10.0},
    ):
        bad_args_resp = ops_mcp_server.handle_rpc_request(
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {"name": "homelab_status", "arguments": []},
            }
        )
    assert bad_args_resp is not None
    assert bad_args_resp["id"] == 4
    assert bad_args_resp["result"]["isError"] is False
