#!/usr/bin/env bash
# ==============================================================================
# Script:      install-homelab.sh
# Description: Idempotent rootless installer for fedora-quadlet-homelab.
#              Installs Quadlets, Caddy/Grafana/Homepage configs, user systemd
#              units, and generates 0600 credentials on first run.
# Usage:       ./scripts/install-homelab.sh [--dry-run] [--with-matrix] [--verify]
# ==============================================================================
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DRY_RUN=0
WITH_MATRIX=0
VERIFY_ONLY=0

for arg in "$@"; do
    case "${arg}" in
        --dry-run) DRY_RUN=1 ;;
        --with-matrix) WITH_MATRIX=1 ;;
        --verify) VERIFY_ONLY=1 ;;
        -h|--help)
            echo "Usage: $0 [--dry-run] [--with-matrix] [--verify]"
            exit 0
            ;;
        *)
            echo "ERROR: Unknown option: ${arg}" >&2
            exit 2
            ;;
    esac
done

run_step() {
    if [[ "${DRY_RUN}" -eq 1 ]]; then
        printf '[dry-run] %s\n' "$*"
    else
        "$@"
    fi
}

gen_secret() {
    python3 -c 'import secrets; print(secrets.token_urlsafe(24))'
}

verify_stack() {
    echo "=== Homelab Verification ==="
    if command -v podman >/dev/null 2>&1; then
        podman ps --format "table {{.Names}}\t{{.Status}}" || true
    fi
    for host in hub.localhost grafana.localhost search.localhost dns.localhost ntfy.localhost; do
        code="$(curl -sk --max-time 3 -o /dev/null -w '%{http_code}' "https://${host}" || echo 000)"
        printf '  https://%-20s -> HTTP %s\n' "${host}" "${code}"
    done
}

if [[ "${VERIFY_ONLY}" -eq 1 ]]; then
    verify_stack
    exit 0
fi

# 1. Prerequisite check (never invokes sudo automatically)
unpriv_start="$(sysctl -n net.ipv4.ip_unprivileged_port_start 2>/dev/null || echo 1024)"
if [[ "${unpriv_start}" -gt 53 ]]; then
    echo "NOTE: Rootless AdGuard (:53) and Caddy (:80/:443) require unprivileged ports >= 53."
    echo "      Run once with sudo:"
    printf '%s\n' "      printf 'net.ipv4.ip_unprivileged_port_start=53\\n' | sudo tee /etc/sysctl.d/99-homelab-ports.conf && sudo sysctl --system"
fi

QUADLET_DIR="${HOME}/.config/containers/systemd"
USER_UNIT_DIR="${HOME}/.config/systemd/user"
BIN_DIR="${HOME}/.local/bin"
ENV_FILE="${QUADLET_DIR}/homelab.env"
PT_DIR="${HOME}/.config/power-tracker"
PT_CNF="${PT_DIR}/client.cnf"
GF_DS="${HOME}/.local/share/grafana/provisioning/datasources/mariadb.yaml"

# 2. Provision directory layout
run_step mkdir -p \
    "${QUADLET_DIR}" \
    "${USER_UNIT_DIR}" \
    "${BIN_DIR}" \
    "${PT_DIR}" \
    "${HOME}/.local/share/adguardhome/work" \
    "${HOME}/.local/share/adguardhome/conf" \
    "${HOME}/.local/share/caddy" \
    "${HOME}/.local/share/grafana/provisioning/dashboards/json" \
    "${HOME}/.local/share/grafana/provisioning/datasources" \
    "${HOME}/.local/share/homepage/config" \
    "${HOME}/.local/share/ntfy/cache" \
    "${HOME}/.local/share/ntfy/auth" \
    "${HOME}/.local/share/searxng"

if [[ "${WITH_MATRIX}" -eq 1 ]]; then
    run_step mkdir -p "${HOME}/.local/share/matrix/db"
fi

# 3. Generate 0600 secrets once (idempotent — never overwrites existing files)
db_pw=""
if [[ ! -f "${ENV_FILE}" ]]; then
    if [[ "${DRY_RUN}" -eq 1 ]]; then
        echo "[dry-run] generate 0600 ${ENV_FILE}"
    else
        root_pw="$(gen_secret)"
        db_pw="$(gen_secret)"
        gf_pw="$(gen_secret)"
        (
            umask 077
            printf '%s\n' \
                "MARIADB_ROOT_PASSWORD=${root_pw}" \
                "MARIADB_DATABASE=power_telemetry" \
                "MARIADB_USER=telemetry" \
                "MARIADB_PASSWORD=${db_pw}" \
                "GF_SECURITY_ADMIN_USER=admin" \
                "GF_SECURITY_ADMIN_PASSWORD=${gf_pw}" \
                "NTFY_BASE_URL=https://ntfy.localhost" \
                > "${ENV_FILE}"
            chmod 0600 "${ENV_FILE}"
        )
        echo "INFO: Generated new 0600 credentials at ${ENV_FILE}"
    fi
else
    echo "INFO: Preserving existing ${ENV_FILE}"
    if [[ ( ! -f "${PT_CNF}" || ! -f "${GF_DS}" ) && "${DRY_RUN}" -eq 0 ]]; then
        db_pw="$(sed -n 's/^MARIADB_PASSWORD=//p' "${ENV_FILE}" | head -n 1)"
        if [[ -z "${db_pw}" ]]; then
            echo "ERROR: MARIADB_PASSWORD not found in ${ENV_FILE}" >&2
            exit 1
        fi
    fi
fi

if [[ ! -f "${PT_CNF}" ]]; then
    if [[ "${DRY_RUN}" -eq 1 ]]; then
        echo "[dry-run] generate 0600 ${PT_CNF}"
    else
        (
            umask 077
            printf '%s\n' \
                "[client]" \
                "host=127.0.0.1" \
                "port=3306" \
                "user=telemetry" \
                "password=${db_pw}" \
                "database=power_telemetry" \
                > "${PT_CNF}"
            chmod 0600 "${PT_CNF}"
        )
        echo "INFO: Generated new 0600 credentials at ${PT_CNF}"
    fi
else
    echo "INFO: Preserving existing ${PT_CNF}"
fi

if [[ ! -f "${GF_DS}" ]]; then
    if [[ "${DRY_RUN}" -eq 1 ]]; then
        echo "[dry-run] generate 0644 ${GF_DS}"
    else
        # Grafana runs as subordinate container UID 472 inside rootless Podman;
        # keep file readable by container UID (home dir itself is 0700).
        sed "s|CHANGE_ME_STRONG_DB_PASSWORD|${db_pw}|g" \
            "${REPO_ROOT}/configs/grafana/datasources/mariadb.yaml.example" \
            > "${GF_DS}"
        chmod 0644 "${GF_DS}"
        echo "INFO: Generated Grafana datasource at ${GF_DS}"
    fi
else
    echo "INFO: Preserving existing ${GF_DS}"
fi

# 4. Install Quadlets, configs, telemetry, and sentinel
for f in "${REPO_ROOT}"/quadlets/*.network "${REPO_ROOT}"/quadlets/*.container; do
    run_step cp "${f}" "${QUADLET_DIR}/"
done
if [[ "${WITH_MATRIX}" -eq 1 ]]; then
    for f in "${REPO_ROOT}"/quadlets/optional/*.container; do
        run_step cp "${f}" "${QUADLET_DIR}/"
    done
fi

run_step cp "${REPO_ROOT}/configs/caddy/Caddyfile" "${HOME}/.local/share/caddy/Caddyfile"
for hp in "${REPO_ROOT}"/configs/homepage/*; do
    [[ -f "${hp}" ]] && run_step install -m 0644 "${hp}" "${HOME}/.local/share/homepage/config/"
done
run_step cp "${REPO_ROOT}/configs/grafana/dashboards/provider.yaml" "${HOME}/.local/share/grafana/provisioning/dashboards/provider.yaml"
for j in "${REPO_ROOT}"/configs/grafana/dashboards/*.json; do
    run_step cp "${j}" "${HOME}/.local/share/grafana/provisioning/dashboards/json/"
done

run_step install -m 0755 "${REPO_ROOT}/telemetry/power-tracker.sh" "${BIN_DIR}/power-tracker"
run_step cp "${REPO_ROOT}/telemetry/schema.sql" "${PT_DIR}/schema.sql"
run_step cp "${REPO_ROOT}/telemetry/systemd/power-tracker.service" "${USER_UNIT_DIR}/"
run_step install -m 0755 "${REPO_ROOT}/sentinel/ops_sentinel.py" "${BIN_DIR}/ops-sentinel"
run_step cp "${REPO_ROOT}/sentinel/systemd/ops-sentinel.service" "${USER_UNIT_DIR}/"
run_step cp "${REPO_ROOT}/sentinel/systemd/ops-sentinel.timer" "${USER_UNIT_DIR}/"

# 5. Reload systemd user generator & ensure rootless podman.socket is active
if command -v systemctl >/dev/null 2>&1; then
    run_step systemctl --user daemon-reload
    run_step systemctl --user enable --now podman.socket || true
    START_UNITS="mariadb.service caddy.service grafana.service homepage.service adguardhome.service searxng.service ntfy.service"
    if [[ "${WITH_MATRIX}" -eq 1 ]]; then
        START_UNITS="${START_UNITS} matrix.service cinny.service"
    fi
    echo "INFO: Quadlets installed. Start core services with:"
    echo "      systemctl --user start ${START_UNITS}"
    if command -v mariadb >/dev/null 2>&1; then
        echo "      mariadb --defaults-extra-file=${PT_CNF} < ${PT_DIR}/schema.sql"
    else
        echo "      # Install host 'mariadb' client (for power-tracker.sh) or import via container:"
        echo "      podman exec -i systemd-mariadb mariadb -u root -p\"\$(grep ^MARIADB_ROOT_PASSWORD= ${ENV_FILE} | cut -d= -f2-)\" power_telemetry < ${PT_DIR}/schema.sql"
    fi
    echo "      systemctl --user enable --now power-tracker.service ops-sentinel.timer"
fi
