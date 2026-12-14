#!/usr/bin/env bash
# ==============================================================================
# Script:      power-tracker.sh
# Description: Portable Linux hardware telemetry collector. Samples Intel RAPL
#              (if available), NVIDIA NVML (if available), Linux hwmon sensors,
#              CPU load/frequency, RAM, primary NIC traffic, block I/O, and
#              optional DDC/CI monitors every 15s into MariaDB.
# ==============================================================================
set -euo pipefail

readonly SAMPLE_INTERVAL="${SAMPLE_INTERVAL:-15}"
readonly BASE_OVERHEAD_W="${BASE_OVERHEAD_W:-25.00}"
readonly DB_CNF_PATH="${DB_CNF_PATH:-${HOME}/.config/power-tracker/client.cnf}"

readonly RAPL_PKG_DIR="/sys/class/powercap/intel-rapl:0"
readonly RAPL_CORE_DIR="/sys/class/powercap/intel-rapl:0:0"

if [[ ! -r "${DB_CNF_PATH}" ]]; then
    echo "ERROR: MariaDB client config not readable at ${DB_CNF_PATH}" >&2
    exit 1
fi

# Auto-discover primary default-route network interface (override via NET_IFACE)
if [[ -z "${NET_IFACE:-}" ]]; then
    NET_IFACE="$(ip route show default 2>/dev/null | awk '{for(i=1;i<NF;i++) if($i=="dev"){print $(i+1); exit}}' || true)"
fi
readonly NET_IFACE="${NET_IFACE:-lo}"

# Detect Intel RAPL availability gracefully (supports AMD / VMs without failing)
HAS_RAPL=0
PKG_MAX_UJ=0
CORE_MAX_UJ=0
if [[ -r "${RAPL_PKG_DIR}/energy_uj" && -r "${RAPL_CORE_DIR}/energy_uj" ]]; then
    HAS_RAPL=1
    PKG_MAX_UJ="$(<"${RAPL_PKG_DIR}/max_energy_range_uj")"
    CORE_MAX_UJ="$(<"${RAPL_CORE_DIR}/max_energy_range_uj")"
else
    echo "WARN: Intel RAPL counters not readable; CPU package watts will report 0.00W." >&2
fi
readonly HAS_RAPL PKG_MAX_UJ CORE_MAX_UJ

# Dynamically discover hwmon paths by kernel driver name (boot-order safe)
CORETEMP_FILE=""
NVME_TEMP_FILE=""
for hwdir in /sys/class/hwmon/hwmon*; do
    if [[ -r "${hwdir}/name" ]]; then
        hwname="$(<"${hwdir}/name")"
        if [[ ("${hwname}" == "coretemp" || "${hwname}" == "k10temp") && -r "${hwdir}/temp1_input" ]]; then
            CORETEMP_FILE="${hwdir}/temp1_input"
        elif [[ "${hwname}" == "nvme" && -r "${hwdir}/temp1_input" ]]; then
            NVME_TEMP_FILE="${hwdir}/temp1_input"
        fi
    fi
done

# Dynamically discover first two connected DRM outputs + optional DDC/CI I2C buses
DRM_MON1_DPMS=""
DRM_MON2_DPMS=""
for drmdir in /sys/class/drm/card*-*; do
    if [[ -r "${drmdir}/status" && -r "${drmdir}/dpms" ]]; then
        if [[ "$(<"${drmdir}/status")" == "connected" ]]; then
            if [[ -z "${DRM_MON1_DPMS}" ]]; then
                DRM_MON1_DPMS="${drmdir}/dpms"
            elif [[ -z "${DRM_MON2_DPMS}" ]]; then
                DRM_MON2_DPMS="${drmdir}/dpms"
            fi
        fi
    fi
done

MON1_I2C_BUS=""
MON2_I2C_BUS=""
if command -v ddcutil >/dev/null 2>&1; then
    if detect_out="$(ddcutil detect --brief 2>/dev/null)"; then
        mapfile -t detected_buses < <(awk '/I2C bus:/{gsub(/.*i2c-/, "", $3); print $3}' <<< "${detect_out}")
        MON1_I2C_BUS="${detected_buses[0]:-}"
        MON2_I2C_BUS="${detected_buses[1]:-}"
    fi
fi

read_temp_celsius() {
    local file_path="$1"
    if [[ -n "${file_path}" && -r "${file_path}" ]]; then
        local millideg
        millideg="$(<"${file_path}")"
        awk -v m="${millideg}" 'BEGIN { printf "%.2f", m / 1000.0 }'
    else
        printf "0.00"
    fi
}

read_cpu_jiffies() {
    awk '/^cpu / {
        idle = $5 + $6;
        total = $2 + $3 + $4 + $5 + $6 + $7 + $8 + $9;
        printf "%s %s\n", total, idle;
        exit;
    }' /proc/stat
}

read_cpu_freq_mhz() {
    awk '{ sum += $1; n++ } END { if (n > 0) printf "%d\n", (sum / n) / 1000; else print 800 }' \
        /sys/devices/system/cpu/cpu*/cpufreq/scaling_cur_freq 2>/dev/null || echo 800
}

read_ram_used_mib() {
    awk '
        /^MemTotal:/ { total = $2 }
        /^MemAvailable:/ { avail = $2 }
        END {
            used = (total - avail) / 1024;
            if (used < 0) used = 0;
            printf "%d\n", used;
        }
    ' /proc/meminfo
}

read_net_counters() {
    local rx_file="/sys/class/net/${NET_IFACE}/statistics/rx_bytes"
    local tx_file="/sys/class/net/${NET_IFACE}/statistics/tx_bytes"
    local rx=0
    local tx=0
    [[ -r "${rx_file}" ]] && rx="$(<"${rx_file}")"
    [[ -r "${tx_file}" ]] && tx="$(<"${tx_file}")"
    printf "%s %s\n" "${rx}" "${tx}"
}

read_disk_sectors() {
    local stat_files=()
    local f
    for f in /sys/block/nvme*/stat /sys/block/sd*/stat /sys/block/vd*/stat; do
        [[ -r "${f}" ]] && stat_files+=("${f}")
    done
    if [[ "${#stat_files[@]}" -eq 0 ]]; then
        echo "0 0"
        return 0
    fi
    awk '{ r += $3; w += $7 } END { printf "%0.f %0.f\n", r, w }' "${stat_files[@]}" 2>/dev/null || echo "0 0"
}

read_monitor_telemetry() {
    local dpms_file="$1"
    local i2c_bus="$2"
    local base_w="$3"
    local max_w="$4"
    local fallback_brt="$5"

    if [[ -z "${dpms_file}" && -z "${i2c_bus}" ]]; then
        printf "0.00 0\n"
        return 0
    fi
    if [[ -n "${dpms_file}" && -r "${dpms_file}" ]]; then
        if [[ "$(<"${dpms_file}")" != "On" ]]; then
            printf "0.30 0\n"
            return 0
        fi
    fi

    local brt="${fallback_brt}"
    local dpm="x01"
    if [[ -n "${i2c_bus}" ]] && command -v ddcutil >/dev/null 2>&1; then
        local vcp_out
        if vcp_out="$(ddcutil --bus "${i2c_bus}" --sleep-multiplier .1 getvcp 10 d6 --brief 2>/dev/null)"; then
            read -r brt dpm < <(
                awk -v fb="${fallback_brt}" '
                    BEGIN { b = fb; p = "x01" }
                    $1 == "VCP" && $2 == "10" && $3 == "C" { b = $4 + 0 }
                    $1 == "VCP" && ($2 == "D6" || $2 == "d6") { p = $4 }
                    END { printf "%d %s\n", b, p }
                ' <<< "${vcp_out}"
            )
        fi
    fi

    if [[ "${dpm}" != "x01" ]]; then
        printf "0.30 0\n"
        return 0
    fi

    awk -v b="${brt}" -v bw="${base_w}" -v mw="${max_w}" 'BEGIN {
        if (b < 0) b = 0;
        if (b > 100) b = 100;
        w = bw + (mw - bw) * (b / 100.0);
        printf "%.2f %d\n", w, b;
    }'
}

echo "INFO: Starting power-tracker (interval=${SAMPLE_INTERVAL}s, iface=${NET_IFACE}, rapl=${HAS_RAPL})"
prev_time="${EPOCHREALTIME}"
prev_pkg_uj=0
prev_core_uj=0
if [[ "${HAS_RAPL}" -eq 1 ]]; then
    prev_pkg_uj="$(<"${RAPL_PKG_DIR}/energy_uj")"
    prev_core_uj="$(<"${RAPL_CORE_DIR}/energy_uj")"
fi
read -r prev_cpu_total prev_cpu_idle < <(read_cpu_jiffies)
read -r prev_net_rx prev_net_tx < <(read_net_counters)
read -r prev_disk_rsect prev_disk_wsect < <(read_disk_sectors)
last_mon1_brt=100
last_mon2_brt=100
next_sleep=2

while true; do
    sleep "${next_sleep}"
    next_sleep="${SAMPLE_INTERVAL}"

    curr_time="${EPOCHREALTIME}"
    curr_pkg_uj=0
    curr_core_uj=0
    if [[ "${HAS_RAPL}" -eq 1 ]]; then
        curr_pkg_uj="$(<"${RAPL_PKG_DIR}/energy_uj")"
        curr_core_uj="$(<"${RAPL_CORE_DIR}/energy_uj")"
    fi
    read -r curr_cpu_total curr_cpu_idle < <(read_cpu_jiffies)
    read -r curr_net_rx curr_net_tx < <(read_net_counters)
    read -r curr_disk_rsect curr_disk_wsect < <(read_disk_sectors)

    read -r dt_sec cpu_pkg_w cpu_core_w cpu_load_pct net_rx_bytes net_tx_bytes net_rx_mbps net_tx_mbps disk_read_bytes disk_write_bytes disk_read_mbps disk_write_mbps < <(
        awk -v has_rapl="${HAS_RAPL}" -v t1="${prev_time}" -v t2="${curr_time}" \
            -v p1="${prev_pkg_uj}" -v p2="${curr_pkg_uj}" -v pmax="${PKG_MAX_UJ}" \
            -v c1="${prev_core_uj}" -v c2="${curr_core_uj}" -v cmax="${CORE_MAX_UJ}" \
            -v ct1="${prev_cpu_total}" -v ct2="${curr_cpu_total}" \
            -v ci1="${prev_cpu_idle}" -v ci2="${curr_cpu_idle}" \
            -v rx1="${prev_net_rx}" -v rx2="${curr_net_rx}" \
            -v tx1="${prev_net_tx}" -v tx2="${curr_net_tx}" \
            -v dr1="${prev_disk_rsect}" -v dr2="${curr_disk_rsect}" \
            -v dw1="${prev_disk_wsect}" -v dw2="${curr_disk_wsect}" \
            'BEGIN {
                dt = t2 - t1;
                if (dt <= 0.1) dt = 1.0;
                pkg_w = 0.0;
                core_w = 0.0;
                if (has_rapl == 1) {
                    dp = (p2 >= p1) ? (p2 - p1) : (pmax - p1 + p2);
                    dc = (c2 >= c1) ? (c2 - c1) : (cmax - c1 + c2);
                    pkg_w = (dp / 1000000.0) / dt;
                    core_w = (dc / 1000000.0) / dt;
                    if (core_w > pkg_w) core_w = pkg_w;
                }

                d_total = ct2 - ct1;
                d_idle = ci2 - ci1;
                cpu_pct = (d_total > 0) ? (100.0 * (d_total - d_idle) / d_total) : 0.0;
                if (cpu_pct < 0.0) cpu_pct = 0.0;
                if (cpu_pct > 100.0) cpu_pct = 100.0;

                nrx = (rx2 >= rx1) ? (rx2 - rx1) : 0;
                ntx = (tx2 >= tx1) ? (tx2 - tx1) : 0;
                rx_mbps = (nrx * 8.0 / 1000000.0) / dt;
                tx_mbps = (ntx * 8.0 / 1000000.0) / dt;

                dread = (dr2 >= dr1) ? ((dr2 - dr1) * 512) : 0;
                dwrite = (dw2 >= dw1) ? ((dw2 - dw1) * 512) : 0;
                read_mbps = (dread / 1048576.0) / dt;
                write_mbps = (dwrite / 1048576.0) / dt;

                printf "%.2f %.2f %.2f %.2f %.0f %.0f %.2f %.2f %.0f %.0f %.2f %.2f\n",
                    dt, pkg_w, core_w, cpu_pct, nrx, ntx, rx_mbps, tx_mbps, dread, dwrite, read_mbps, write_mbps;
            }'
    )

    prev_time="${curr_time}"
    prev_pkg_uj="${curr_pkg_uj}"
    prev_core_uj="${curr_core_uj}"
    prev_cpu_total="${curr_cpu_total}"
    prev_cpu_idle="${curr_cpu_idle}"
    prev_net_rx="${curr_net_rx}"
    prev_net_tx="${curr_net_tx}"
    prev_disk_rsect="${curr_disk_rsect}"
    prev_disk_wsect="${curr_disk_wsect}"

    cpu_freq_mhz="$(read_cpu_freq_mhz)"
    ram_used_mib="$(read_ram_used_mib)"

    gpu_w="0.00"
    gpu_temp_c="0.00"
    gpu_util_pct="0"
    gpu_vram_mib="0"
    gpu_fan_pct="0"
    gpu_clock_mhz="300"
    gpu_pstate="8"
    if command -v nvidia-smi >/dev/null 2>&1; then
        if gpu_raw="$(nvidia-smi --query-gpu=power.draw,temperature.gpu,utilization.gpu,memory.used,fan.speed,clocks.current.graphics,pstate --format=csv,noheader,nounits 2>/dev/null | head -n 1)"; then
            if [[ -n "${gpu_raw}" ]]; then
                read -r gpu_w gpu_temp_c gpu_util_pct gpu_vram_mib gpu_fan_pct gpu_clock_mhz gpu_pstate < <(
                    awk -F',' '{
                        for (i=1; i<=NF; i++) gsub(/^[ \t]+|[ \t]+$/, "", $i);
                        gsub(/[^0-9]/, "", $7);
                        pstate = ($7 != "") ? ($7 + 0) : 8;
                        printf "%.2f %.2f %d %d %d %d %d\n",
                            $1 + 0.0, $2 + 0.0, $3 + 0, $4 + 0, $5 + 0, $6 + 0, pstate;
                    }' <<< "${gpu_raw}"
                )
            fi
        fi
    fi

    read -r mon_hdmi_w mon_hdmi_brt < <(read_monitor_telemetry "${DRM_MON1_DPMS}" "${MON1_I2C_BUS}" "9.00" "22.00" "${last_mon1_brt}")
    read -r mon_dvi_w mon_dvi_brt < <(read_monitor_telemetry "${DRM_MON2_DPMS}" "${MON2_I2C_BUS}" "8.50" "21.00" "${last_mon2_brt}")
    [[ "${mon_hdmi_brt}" -gt 0 ]] && last_mon1_brt="${mon_hdmi_brt}"
    [[ "${mon_dvi_brt}" -gt 0 ]] && last_mon2_brt="${mon_dvi_brt}"

    cpu_temp_c="$(read_temp_celsius "${CORETEMP_FILE}")"
    nvme_temp_c="$(read_temp_celsius "${NVME_TEMP_FILE}")"

    sql_stmt="INSERT INTO power_samples (interval_sec, cpu_pkg_w, cpu_core_w, gpu_w, base_overhead_w, mon_hdmi_w, mon_dvi_w, mon_hdmi_brt, mon_dvi_brt, cpu_temp_c, gpu_temp_c, nvme_temp_c, cpu_load_pct, cpu_freq_mhz, ram_used_mib, gpu_util_pct, gpu_vram_mib, gpu_fan_pct, gpu_clock_mhz, gpu_pstate, net_rx_bytes, net_tx_bytes, net_rx_mbps, net_tx_mbps, disk_read_bytes, disk_write_bytes, disk_read_mbps, disk_write_mbps) VALUES (${dt_sec}, ${cpu_pkg_w}, ${cpu_core_w}, ${gpu_w}, ${BASE_OVERHEAD_W}, ${mon_hdmi_w}, ${mon_dvi_w}, ${mon_hdmi_brt}, ${mon_dvi_brt}, ${cpu_temp_c}, ${gpu_temp_c}, ${nvme_temp_c}, ${cpu_load_pct}, ${cpu_freq_mhz}, ${ram_used_mib}, ${gpu_util_pct}, ${gpu_vram_mib}, ${gpu_fan_pct}, ${gpu_clock_mhz}, ${gpu_pstate}, ${net_rx_bytes}, ${net_tx_bytes}, ${net_rx_mbps}, ${net_tx_mbps}, ${disk_read_bytes}, ${disk_write_bytes}, ${disk_read_mbps}, ${disk_write_mbps});"

    if ! mariadb --defaults-extra-file="${DB_CNF_PATH}" --batch --skip-column-names -e "${sql_stmt}"; then
        echo "WARN: Failed to insert telemetry sample into MariaDB (will retry next cycle)" >&2
    fi
done
