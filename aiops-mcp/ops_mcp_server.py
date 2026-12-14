#!/usr/bin/env python3
"""AIOps Homelab Telemetry & Remediation MCP Server (ops-mcp-server).

Zero-dependency JSON-RPC 2.0 stdio Model Context Protocol server exposing
8 structured DevOps & SRE tools for rootless Podman Quadlets, Caddy TLS endpoints,
MariaDB RAPL power telemetry, systemd journal introspection, and allowlisted
service remediation with automatic secret redaction.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

SERVER_NAME = "ops-homelab"
SERVER_VERSION = "1.0.0"
PROTOCOL_VERSION = "2024-11-05"

ALLOWED_UNITS: frozenset[str] = frozenset(
    {
        "caddy.service",
        "homepage.service",
        "grafana.service",
        "searxng.service",
        "adguardhome.service",
        "mariadb.service",
        "ntfy.service",
        "power-tracker.service",
    }
)
ALLOWED_ACTIONS: frozenset[str] = frozenset({"restart", "start", "stop", "status"})

ENDPOINTS: tuple[tuple[str, str], ...] = (
    ("Homepage Portal", "https://hub.localhost"),
    ("Grafana Telemetry", "https://grafana.localhost/api/health"),
    ("SearXNG Search", "https://search.localhost"),
    ("AdGuard Home DNS", "https://dns.localhost"),
    ("Ntfy Push Broker", "https://ntfy.localhost/v1/health"),
)

_KEY_SECRET_RE = re.compile(
    r"(?i)(password|passwd|secret|token|api_key|authorization)\s*[:=]\s*(?:Bearer\s+)?\S+"
)
_BEARER_RE = re.compile(r"Bearer\s+[A-Za-z0-9._\-]+")
SECRET_PATTERNS: tuple[re.Pattern[str], ...] = (_KEY_SECRET_RE, _BEARER_RE)


def redact_secrets(text: str) -> str:
    """Redact credentials, tokens, and authorization headers from output strings."""
    cleaned = _KEY_SECRET_RE.sub(
        lambda m: m.group(0).split("=")[0].split(":")[0] + "=[REDACTED]",
        text,
    )
    return _BEARER_RE.sub("Bearer [REDACTED]", cleaned)


def run_cmd(cmd: list[str], *, timeout: float = 8.0) -> tuple[int, str, str]:
    """Run a non-privileged command with timeout and output capture."""
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        return proc.returncode, proc.stdout.strip(), proc.stderr.strip()
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 1, "", str(exc)


def handle_homelab_status() -> dict[str, Any]:
    """Return active rootless Podman containers and core systemd user unit states."""
    rc_pod, pod_out, _ = run_cmd(
        ["podman", "ps", "--format", "{{.Names}}\t{{.Status}}\t{{.Image}}"],
    )
    containers = []
    if rc_pod == 0:
        for line in pod_out.splitlines():
            parts = line.split("\t")
            if len(parts) >= 3:
                containers.append({"name": parts[0], "status": parts[1], "image": parts[2]})

    units: dict[str, str] = {}
    for unit in sorted(ALLOWED_UNITS):
        _, u_out, _ = run_cmd(["systemctl", "--user", "is-active", unit], timeout=3.0)
        units[unit] = u_out or "inactive"

    try:
        usage = shutil.disk_usage(Path.home())
        disk_free_gib = round(usage.free / (1024**3), 2)
    except OSError:
        disk_free_gib = 0.0
    return {
        "containers": containers,
        "systemd_user_units": units,
        "disk_free_gib": disk_free_gib,
    }


def handle_power_telemetry(hours: int = 24) -> dict[str, Any]:
    """Query MariaDB power_telemetry via --defaults-extra-file for recent energy stats."""
    safe_hours = max(1, min(int(hours), 720))
    cnf = Path.home() / ".config" / "power-tracker" / "client.cnf"
    if not cnf.is_file():
        return {"ok": False, "error": f"Credential file not found at {cnf}"}

    sql = (
        "SELECT ROUND(AVG(total_est_w),1), ROUND(MAX(total_est_w),1), "
        "ROUND(AVG(cpu_temp_c),1), ROUND(AVG(gpu_temp_c),1), "
        "ROUND(SUM(energy_wh) / 1000.0, 3) "
        f"FROM power_samples WHERE sampled_at >= NOW() - INTERVAL {safe_hours} HOUR;"
    )
    rc, out, err = run_cmd(
        ["mariadb", f"--defaults-extra-file={cnf}", "-N", "-B", "-e", sql],
    )
    if rc != 0 or not out:
        return {"ok": False, "error": redact_secrets(err or "No telemetry rows returned")}
    cols = out.split("\t")
    if len(cols) < 5:
        return {"ok": False, "error": "Unexpected column count"}
    return {
        "ok": True,
        "window_hours": safe_hours,
        "avg_watts": cols[0],
        "peak_watts": cols[1],
        "avg_cpu_temp_c": cols[2],
        "avg_gpu_temp_c": cols[3],
        "total_kwh": cols[4],
    }


def handle_homelab_endpoints() -> dict[str, Any]:
    """Probe *.localhost HTTPS endpoints behind rootless Caddy."""
    results = []
    for name, url in ENDPOINTS:
        rc, out, _ = run_cmd(
            ["curl", "-sk", "-o", "/dev/null", "-w", "%{http_code}", "--max-time", "4", url],
        )
        code = int(out) if rc == 0 and out.isdigit() else 0
        results.append(
            {
                "name": name,
                "url": url,
                "http_code": code,
                "healthy": 200 <= code < 400,
            }
        )
    return {"endpoints": results}


def handle_homelab_action(unit: str, action: str) -> dict[str, Any]:
    """Execute an allowlisted systemctl --user action on a homelab unit."""
    norm_unit = unit if unit.endswith(".service") else f"{unit}.service"
    if norm_unit not in ALLOWED_UNITS:
        return {"ok": False, "error": f"Unit '{norm_unit}' is not in ALLOWED_UNITS"}
    if action not in ALLOWED_ACTIONS:
        return {"ok": False, "error": f"Action '{action}' is not in ALLOWED_ACTIONS"}

    rc, out, err = run_cmd(["systemctl", "--user", action, norm_unit], timeout=15.0)
    _, active_state, _ = run_cmd(["systemctl", "--user", "is-active", norm_unit], timeout=3.0)
    return {
        "ok": rc == 0,
        "unit": norm_unit,
        "action": action,
        "active_state": active_state,
        "output": redact_secrets(out or err),
    }


def handle_service_logs(unit: str, lines: int = 40) -> dict[str, Any]:
    """Fetch redacted systemd --user journal logs for an allowlisted unit."""
    norm_unit = unit if unit.endswith(".service") else f"{unit}.service"
    if norm_unit not in ALLOWED_UNITS:
        return {"ok": False, "error": f"Unit '{norm_unit}' is not in ALLOWED_UNITS"}
    safe_lines = max(5, min(int(lines), 200))
    rc, out, err = run_cmd(
        ["journalctl", "--user", "-u", norm_unit, "-n", str(safe_lines), "--no-pager"],
    )
    return {
        "ok": rc == 0,
        "unit": norm_unit,
        "lines": safe_lines,
        "logs": redact_secrets(out or err),
    }


def handle_network_intel() -> dict[str, Any]:
    """Inspect rootless Podman bridge network and listening sockets."""
    _, net_out, _ = run_cmd(["podman", "network", "inspect", "dev-net"])
    _, ss_out, _ = run_cmd(["ss", "-tuln"])
    return {
        "podman_network": "dev-net",
        "network_present": bool(net_out),
        "listening_sockets_sample": ss_out.splitlines()[:25],
    }


def handle_unit_reader(name: str) -> dict[str, Any]:
    """Read a rootless Podman Quadlet or systemd user unit definition with secret redaction."""
    safe_name = Path(name).name
    candidates = [
        Path.home() / ".config" / "containers" / "systemd" / safe_name,
        Path.home() / ".config" / "systemd" / "user" / safe_name,
    ]
    for path in candidates:
        if path.is_file():
            return {
                "ok": True,
                "path": str(path),
                "content": redact_secrets(path.read_text(encoding="utf-8")),
            }
    return {"ok": False, "error": f"Unit file '{safe_name}' not found"}


def handle_gpu_and_timers() -> dict[str, Any]:
    """Report NVIDIA GPU telemetry and active systemd --user timers."""
    _, gpu_out, _ = run_cmd(
        [
            "nvidia-smi",
            "--query-gpu=name,temperature.gpu,power.draw,memory.used,memory.total,utilization.gpu",
            "--format=csv,noheader",
        ]
    )
    _, tmr_out, _ = run_cmd(["systemctl", "--user", "list-timers", "--no-pager"])
    return {
        "gpu": gpu_out or "unavailable",
        "timers": tmr_out.splitlines()[:20],
    }


TOOLS: list[dict[str, Any]] = [
    {
        "name": "homelab_status",
        "description": "Get live status of rootless Podman containers, systemd units, and disk.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "power_telemetry",
        "description": "Query MariaDB RAPL & NVML energy telemetry for a time window.",
        "inputSchema": {
            "type": "object",
            "properties": {"hours": {"type": "integer", "default": 24}},
        },
    },
    {
        "name": "homelab_endpoints",
        "description": "Probe *.localhost TLS reverse-proxy endpoints behind Caddy.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "homelab_action",
        "description": "Execute allowlisted systemctl --user start/stop/restart/status action.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "unit": {"type": "string"},
                "action": {"type": "string", "enum": ["restart", "start", "stop", "status"]},
            },
            "required": ["unit", "action"],
        },
    },
    {
        "name": "service_logs",
        "description": "Fetch redacted journalctl --user logs for an allowlisted unit.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "unit": {"type": "string"},
                "lines": {"type": "integer", "default": 40},
            },
            "required": ["unit"],
        },
    },
    {
        "name": "network_intel",
        "description": "Inspect Podman dev-net bridge and listening TCP/UDP ports.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "unit_reader",
        "description": "Read a Podman Quadlet or systemd user unit with secret redaction.",
        "inputSchema": {
            "type": "object",
            "properties": {"name": {"type": "string"}},
            "required": ["name"],
        },
    },
    {
        "name": "gpu_and_timers",
        "description": "Inspect NVIDIA GPU telemetry and systemd user timers.",
        "inputSchema": {"type": "object", "properties": {}},
    },
]


def dispatch_tool(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    """Route an MCP tools/call invocation to its handler."""
    if name == "homelab_status":
        return handle_homelab_status()
    if name == "power_telemetry":
        return handle_power_telemetry(int(arguments.get("hours", 24)))
    if name == "homelab_endpoints":
        return handle_homelab_endpoints()
    if name == "homelab_action":
        return handle_homelab_action(
            str(arguments.get("unit", "")),
            str(arguments.get("action", "")),
        )
    if name == "service_logs":
        return handle_service_logs(str(arguments.get("unit", "")), int(arguments.get("lines", 40)))
    if name == "network_intel":
        return handle_network_intel()
    if name == "unit_reader":
        return handle_unit_reader(str(arguments.get("name", "")))
    if name == "gpu_and_timers":
        return handle_gpu_and_timers()
    raise KeyError(f"Unknown tool: {name}")


def handle_rpc_request(req: Any) -> dict[str, Any] | None:
    """Process a single JSON-RPC 2.0 request dictionary."""
    if not isinstance(req, dict):
        return {
            "jsonrpc": "2.0",
            "id": None,
            "error": {"code": -32600, "message": "Invalid Request"},
        }
    raw_method = req.get("method", "")
    method = raw_method if isinstance(raw_method, str) else ""
    req_id = req.get("id")
    params = req.get("params")
    if not isinstance(params, dict):
        params = {}

    if method.startswith("notifications/"):
        return None
    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
            },
        }
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS}}
    if method == "tools/call":
        tool_name = str(params.get("name", ""))
        tool_args = params.get("arguments")
        if not isinstance(tool_args, dict):
            tool_args = {}
        try:
            payload = dispatch_tool(tool_name, tool_args)
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": json.dumps(payload, indent=2)}],
                    "isError": False,
                },
            }
        except Exception as exc:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": f"Error: {exc}"}],
                    "isError": True,
                },
            }
    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }


def main() -> int:
    """Run the stdio JSON-RPC 2.0 loop."""
    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except ValueError:
            continue
        resp = handle_rpc_request(req)
        if resp is not None:
            sys.stdout.write(json.dumps(resp) + "\n")
            sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
