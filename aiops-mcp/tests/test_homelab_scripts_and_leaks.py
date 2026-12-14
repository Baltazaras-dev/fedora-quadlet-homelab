"""Unit tests for leak auditing, ops_mcp_server handlers/errors, and shell scripts."""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

ROOT_DIR = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT_DIR / "aiops-mcp"))
sys.path.insert(0, str(ROOT_DIR / "scripts"))

import audit_leaks  # noqa: E402, I001
import ops_mcp_server  # noqa: E402, I001


def _find_shellcheck() -> str | None:
    found = shutil.which("shellcheck")
    if found:
        return found
    local_bin = Path.home() / ".local" / "bin" / "shellcheck"
    return str(local_bin) if local_bin.is_file() else None


def _repo_shell_scripts() -> list[Path]:
    scripts = sorted(
        [
            *(ROOT_DIR / "scripts").glob("*.sh"),
            *(ROOT_DIR / "telemetry").glob("*.sh"),
        ]
    )
    assert scripts, "Expected at least one .sh script in scripts/ or telemetry/"
    return scripts


@pytest.mark.parametrize(
    ("expected_tag", "sample_line"),
    [
        ("personal_email", "ALERT_EMAIL=" + "operator" + "@gmail.com"),
        ("personal_email", "CONTACT=" + "admin" + "@outlook.lt"),
        ("lan_ip", "HOST=" + ".".join(["192", "168", "1", "50"])),
        ("wg_private_ip", "WG_PEER=" + ".".join(["10", "66", "66", "4"])),
        ("mac_address", "MAC=" + ":".join(["aa", "bb", "cc", "dd", "ee", "ff"])),
        ("private_key_header", "-----BEGIN " + "OPENSSH PRIVATE KEY-----"),
        ("hardcoded_home", "CONF=" + "/home/" + "alice/.config/homelab"),
    ],
)
def test_audit_leaks_catches_sensitive_patterns(
    tmp_path: Path, expected_tag: str, sample_line: str
) -> None:
    sample_file = tmp_path / "leak.conf"
    sample_file.write_text(sample_line + "\n", encoding="utf-8")

    findings = audit_leaks.scan_repo(tmp_path)
    assert len(findings) == 1
    assert f"[{expected_tag}]" in findings[0]
    assert audit_leaks.main([str(tmp_path)]) == 1


def test_audit_leaks_passes_clean_configs(tmp_path: Path) -> None:
    clean_cfg = tmp_path / "homelab.conf"
    clean_cfg.write_text(
        "\n".join(
            [
                "BASE_URL=https://hub.localhost",
                "DB_HOST=127.0.0.1",
                "CONFIG_DIR=${HOME}/.config/containers/systemd",
                "PASSWORD=CHANGE_ME_STRONG_DB_PASSWORD",
                "ADMIN_EMAIL=admin@example.com",
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    assert audit_leaks.scan_repo(tmp_path) == []
    assert audit_leaks.main([str(tmp_path)]) == 0


def test_handle_homelab_status_parses_containers_units_and_disk() -> None:
    def fake_run_cmd(cmd: list[str], *, timeout: float = 8.0) -> tuple[int, str, str]:
        if cmd[:2] == ["podman", "ps"]:
            return (
                0,
                "systemd-caddy\tUp 2 hours\tghcr.io/caddy:2\n"
                "systemd-mariadb\tUp 2 hours\tdocker.io/mariadb:11\n",
                "",
            )
        if cmd[:3] == ["systemctl", "--user", "is-active"]:
            unit = cmd[3]
            return (0, "active", "") if unit == "caddy.service" else (3, "inactive", "")
        return 1, "", ""

    fake_usage = SimpleNamespace(total=100 * 1024**3, used=40 * 1024**3, free=60 * 1024**3)
    with (
        patch.object(ops_mcp_server, "run_cmd", side_effect=fake_run_cmd),
        patch.object(ops_mcp_server.shutil, "disk_usage", return_value=fake_usage),
    ):
        status = ops_mcp_server.handle_homelab_status()

    assert len(status["containers"]) == 2
    assert status["containers"][0] == {
        "name": "systemd-caddy",
        "status": "Up 2 hours",
        "image": "ghcr.io/caddy:2",
    }
    assert status["systemd_user_units"]["caddy.service"] == "active"
    assert status["systemd_user_units"]["mariadb.service"] == "inactive"
    assert set(status["systemd_user_units"]) == set(ops_mcp_server.ALLOWED_UNITS)
    assert status["disk_free_gib"] == 60.0


def test_handle_homelab_status_handles_podman_and_disk_errors() -> None:
    def failing_run_cmd(cmd: list[str], *, timeout: float = 8.0) -> tuple[int, str, str]:
        if cmd[:2] == ["podman", "ps"]:
            return 1, "unexpected stdout noise\ta\tb", "socket unavailable"
        return 1, "", ""

    with (
        patch.object(ops_mcp_server, "run_cmd", side_effect=failing_run_cmd),
        patch.object(ops_mcp_server.shutil, "disk_usage", side_effect=OSError("io error")),
    ):
        status = ops_mcp_server.handle_homelab_status()

    assert status["containers"] == []
    assert status["disk_free_gib"] == 0.0
    assert all(state == "inactive" for state in status["systemd_user_units"].values())


def test_mcp_tools_list_and_error_handling() -> None:
    list_resp = ops_mcp_server.handle_rpc_request(
        {"jsonrpc": "2.0", "id": 10, "method": "tools/list"}
    )
    assert list_resp is not None
    tools = list_resp["result"]["tools"]
    assert len(tools) == 8
    for tool in tools:
        assert "name" in tool
        assert tool["inputSchema"]["type"] == "object"

    notif_resp = ops_mcp_server.handle_rpc_request(
        {"jsonrpc": "2.0", "method": "notifications/initialized"}
    )
    assert notif_resp is None

    unknown_method = ops_mcp_server.handle_rpc_request(
        {"jsonrpc": "2.0", "id": 11, "method": "resources/list"}
    )
    assert unknown_method is not None
    assert unknown_method["error"]["code"] == -32601
    assert "Method not found" in unknown_method["error"]["message"]

    unknown_tool = ops_mcp_server.handle_rpc_request(
        {
            "jsonrpc": "2.0",
            "id": 12,
            "method": "tools/call",
            "params": {"name": "nonexistent_tool", "arguments": {}},
        }
    )
    assert unknown_tool is not None
    assert unknown_tool["result"]["isError"] is True
    assert "Unknown tool: nonexistent_tool" in unknown_tool["result"]["content"][0]["text"]

    bad_arg_type = ops_mcp_server.handle_rpc_request(
        {
            "jsonrpc": "2.0",
            "id": 13,
            "method": "tools/call",
            "params": {"name": "power_telemetry", "arguments": {"hours": "not-an-int"}},
        }
    )
    assert bad_arg_type is not None
    assert bad_arg_type["result"]["isError"] is True


def test_redact_secrets_standalone_bearer_token() -> None:
    cleaned = ops_mcp_server.redact_secrets("curl failed with Bearer my_top_secret_jwt_123")
    assert "my_top_secret_jwt_123" not in cleaned
    assert "Bearer [REDACTED]" in cleaned


def test_shell_scripts_bash_syntax_and_shellcheck() -> None:
    scripts = _repo_shell_scripts()
    for script in scripts:
        syntax = subprocess.run(
            ["bash", "-n", str(script)],
            capture_output=True,
            text=True,
            check=False,
        )
        assert syntax.returncode == 0, f"bash -n failed for {script}: {syntax.stderr}"

    shellcheck_bin = _find_shellcheck()
    if shellcheck_bin is None:
        pytest.skip("shellcheck binary not installed")

    sc = subprocess.run(
        [shellcheck_bin, "-S", "warning", *(str(s) for s in scripts)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert sc.returncode == 0, f"shellcheck failed:\n{sc.stdout}\n{sc.stderr}"
