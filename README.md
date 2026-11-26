# Fedora Rootless Podman Quadlet Homelab & Telemetry Platform

[![CI](https://img.shields.io/badge/CI-audit%20%7C%20ruff%20%7C%20pytest%20%7C%20shellcheck-00e5ff)](.github/workflows/ci.yml)
[![Runtime](https://img.shields.io/badge/OCI-Rootless%20Podman%20Quadlets-8a2be2)](quadlets/)
[![Ingress](https://img.shields.io/badge/Ingress-Caddy%202%20Internal%20PKI-00ff9d)](configs/caddy/Caddyfile)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

A **100% rootless, replicable** self-hosted homelab and hardware observability stack for Fedora Linux (`systemd --user` + Podman Quadlets).

Built to be cloned and deployed cleanly on any Fedora workstation or home server via a single idempotent installer (`scripts/install-homelab.sh`) with zero hardcoded usernames, IPs, or secrets.

---

## Architecture

```mermaid
flowchart LR
    subgraph Ingress["Rootless Ingress & DNS"]
        AG["AdGuard Home (DoH Sinkhole)"]
        CD["Caddy 2 Reverse Proxy (Internal PKI TLS)"]
    end

    subgraph Core["7 Core Rootless Podman Quadlets (dev-net 10.89.0.0/24)"]
        HP["Homepage (Ops Portal)"]
        GF["Grafana OSS (Dashboards)"]
        MDB[("MariaDB LTS (Telemetry DB)")]
        SX["SearXNG (Private Search)"]
        NT["ntfy (Push Broker)"]
    end

    subgraph Host["Bare-Metal Telemetry & Ops Control Plane"]
        PT["power-tracker.service (RAPL / hwmon / NVML -> SQL)"]
        SN["ops-sentinel.timer (Circuit-Breaker Watchdog)"]
        MCP["ops_mcp_server.py (8-Tool Read/Heal SRE MCP)"]
    end

    AG --> CD
    CD --> HP & GF & SX & NT
    PT -->|"--defaults-extra-file (0600)"| MDB
    MDB --> GF
    SN -->|"systemctl --user restart"| Core
    SN -->|"Webhook alert"| NT
    MCP -->|"Allowlisted inspect & heal"| Core & MDB
```

*(Optional self-hosted **Matrix Continuwuity + Cinny** Quadlets live under `quadlets/optional/` and can be enabled with `--with-matrix`.)*

---

## Key Engineering Highlights

- **Rootless Podman Quadlets (`quadlets/`):** Daemonless containers running in user namespaces with SELinux `:Z` bind mounts, `MemoryMax=` cgroup guardrails, `AutoUpdate=registry`, and a declarative `dev-net` bridge (`10.89.0.0/24`) solving rootless `pasta` runtime network limitations.
- **Portable Hardware Telemetry (`telemetry/power-tracker.sh`):** Dynamically discovers `/sys/class/hwmon/hwmon*/name`, default-route NIC, block devices, Intel RAPL counters, NVIDIA NVML, and optional DDC/CI monitors — degrading cleanly on AMD CPUs, VMs, or laptops without GPUs. Uses `chmod 0600` `--defaults-extra-file` so DB passwords never appear in `/proc/<pid>/cmdline`.
- **Circuit-Breaker Watchdog (`sentinel/ops_sentinel.py`):** 5-minute `systemd --user` watchdog with a 60-minute sliding-window circuit breaker (max 2 auto-restarts per unit) and `ntfy` alerting.
- **Pure-SRE AIOps MCP (`aiops-mcp/ops_mcp_server.py`):** Zero-dependency JSON-RPC 2.0 MCP server exposing 8 allowlisted observability & recovery tools with regex secret redaction.
- **Zero-Leak CI Gate (`scripts/audit_leaks.py`):** Blocks personal emails, LAN/WAN IPs, MACs, private keys, and hardcoded home paths in CI.

---

## Quick Start (Any Fedora Host)

```bash
# 1. Preview what will be installed (non-destructive)
./scripts/install-homelab.sh --dry-run

# 2. Install Quadlets, configs, systemd units, and generate 0600 secrets
./scripts/install-homelab.sh          # add --with-matrix to include Matrix + Cinny

# 3. Allow rootless ports >= 53 (AdGuard :53 + Caddy :80/:443) once
printf 'net.ipv4.ip_unprivileged_port_start=53\n' | sudo tee /etc/sysctl.d/99-homelab-ports.conf
sudo sysctl --system

# 4. Start core services, initialize telemetry DB, and enable daemons
systemctl --user start mariadb.service caddy.service grafana.service homepage.service adguardhome.service searxng.service ntfy.service
mariadb --defaults-extra-file=~/.config/power-tracker/client.cnf < ~/.config/power-tracker/schema.sql
systemctl --user enable --now power-tracker.service ops-sentinel.timer

# 5. Verify live stack
./scripts/install-homelab.sh --verify
```

---

## Validation & Tests

```bash
python3 scripts/audit_leaks.py .
shellcheck -S warning telemetry/power-tracker.sh scripts/install-homelab.sh
ruff check aiops-mcp sentinel scripts
pytest -q aiops-mcp/tests
```
