#!/usr/bin/env python3
"""Self-Healing Systemd & Podman Quadlet Watchdog (ops-sentinel).

Periodically inspects core rootless Podman Quadlets, user daemons, GPU thermals,
and NVMe disk capacity. When a monitored unit enters a failed or inactive state,
ops-sentinel executes a bounded self-healing restart protected by a sliding-window
circuit breaker (max 2 restarts per unit per 60 minutes) and emits structured alerts.
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

STATE_PATH_DEFAULT = Path.home() / ".cache" / "ops-sentinel" / "state.json"
CIRCUIT_MAX_RESTARTS = 2
CIRCUIT_WINDOW_SECS = 3600
GPU_WARN_TEMP_C = 85.0
DISK_WARN_PCT = 90.0

WATCHED_UNITS: tuple[str, ...] = (
    "caddy.service",
    "homepage.service",
    "grafana.service",
    "searxng.service",
    "adguardhome.service",
    "mariadb.service",
    "ntfy.service",
    "power-tracker.service",
)


def run_cmd(cmd: list[str], *, timeout: float = 10.0) -> tuple[int, str, str]:
    """Execute a subprocess command with strict timeout and UTF-8 capture."""
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        return proc.returncode, proc.stdout, proc.stderr
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 1, "", str(exc)


def _load_state(state_path: Path) -> dict[str, Any]:
    if not state_path.is_file():
        return {"restarts": {}, "alerts": {}}
    try:
        data = json.loads(state_path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            data.setdefault("restarts", {})
            data.setdefault("alerts", {})
            return data
    except (OSError, ValueError):
        pass
    return {"restarts": {}, "alerts": {}}


def _save_state(state_path: Path, state: dict[str, Any]) -> None:
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")


def _recent_restarts(state: dict[str, Any], unit: str, now_ts: float) -> list[float]:
    raw = state.get("restarts", {}).get(unit, [])
    recent = [float(t) for t in raw if now_ts - float(t) < CIRCUIT_WINDOW_SECS]
    state["restarts"][unit] = recent
    return recent


def check_and_heal(
    *,
    dry_run: bool = False,
    state_path: Path = STATE_PATH_DEFAULT,
    units: tuple[str, ...] = WATCHED_UNITS,
    now_ts: float | None = None,
) -> dict[str, Any]:
    """Inspect watched units, GPU thermals, and disk usage; heal tripped units safely."""
    ts = now_ts if now_ts is not None else time.time()
    state = _load_state(state_path)

    healthy: list[str] = []
    healed: list[str] = []
    failed: list[str] = []
    circuit_open: list[str] = []
    warnings: list[str] = []

    for unit in units:
        rc, out, _ = run_cmd(["systemctl", "--user", "is-active", unit], timeout=4.0)
        status = out.strip() or "unknown"
        if rc == 0 and status == "active":
            healthy.append(unit)
            continue

        recent = _recent_restarts(state, unit, ts)
        if len(recent) >= CIRCUIT_MAX_RESTARTS:
            circuit_open.append(unit)
            continue

        if dry_run:
            failed.append(f"{unit} ({status})")
            continue

        recent.append(ts)
        state["restarts"][unit] = recent
        run_cmd(["systemctl", "--user", "restart", unit], timeout=15.0)
        time.sleep(1.0)
        rc_after, out_after, _ = run_cmd(["systemctl", "--user", "is-active", unit], timeout=4.0)
        if rc_after == 0 and out_after.strip() == "active":
            healed.append(unit)
        else:
            failed.append(f"{unit} ({out_after.strip() or 'unknown'})")

    gpu_temp_c: float | None = None
    rc_g, g_out, _ = run_cmd(
        ["nvidia-smi", "--query-gpu=temperature.gpu", "--format=csv,noheader,nounits"],
        timeout=4.0,
    )
    if rc_g == 0 and g_out.strip():
        try:
            gpu_temp_c = float(g_out.strip().splitlines()[0])
            if gpu_temp_c >= GPU_WARN_TEMP_C:
                warnings.append(f"GPU thermal high: {gpu_temp_c:.0f}C")
        except ValueError:
            pass

    disk_pct: float | None = None
    try:
        usage = shutil.disk_usage(Path.home())
        disk_pct = round((usage.used / usage.total) * 100.0, 1)
        if disk_pct >= DISK_WARN_PCT:
            warnings.append(f"Home NVMe disk high: {disk_pct}%")
    except OSError:
        pass

    if not dry_run:
        state["last_sweep"] = datetime.now(UTC).isoformat(timespec="seconds")
        _save_state(state_path, state)

    return {
        "ok": not failed and not circuit_open,
        "dry_run": dry_run,
        "checked": len(units),
        "healthy": len(healthy),
        "healed": healed,
        "failed": failed,
        "circuit_open": circuit_open,
        "gpu_temp_c": gpu_temp_c,
        "home_disk_pct": disk_pct,
        "warnings": warnings,
    }


def main(argv: list[str] | None = None) -> int:
    """CLI entry point for ops-sentinel."""
    parser = argparse.ArgumentParser(description="Self-Healing Homelab Watchdog.")
    parser.add_argument("--dry-run", action="store_true", help="Inspect without restarting units.")
    parser.add_argument("--json", action="store_true", help="Emit JSON summary.")
    args = parser.parse_args(argv)

    result = check_and_heal(dry_run=args.dry_run)
    if args.json:
        sys.stdout.write(json.dumps(result, indent=2) + "\n")
    else:
        sys.stdout.write(
            f"ops-sentinel: {result['healthy']}/{result['checked']} healthy"
            f" | healed={len(result['healed'])}"
            f" | failed={len(result['failed'])}\n"
        )
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
