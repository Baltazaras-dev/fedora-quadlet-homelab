-- =============================================================================
-- MariaDB Schema: Workstation Energy & Thermal Telemetry (power_telemetry)
-- =============================================================================
CREATE DATABASE IF NOT EXISTS power_telemetry CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
USE power_telemetry;

CREATE TABLE IF NOT EXISTS power_samples (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
    sampled_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    interval_sec DECIMAL(6,2) NOT NULL,
    cpu_pkg_w DECIMAL(6,2) NOT NULL,
    cpu_core_w DECIMAL(6,2) NOT NULL,
    gpu_w DECIMAL(6,2) NOT NULL,
    base_overhead_w DECIMAL(6,2) NOT NULL DEFAULT 25.00,
    mon_hdmi_w DECIMAL(5,2) NOT NULL DEFAULT 0.00,
    mon_dvi_w DECIMAL(5,2) NOT NULL DEFAULT 0.00,
    mon_hdmi_brt TINYINT UNSIGNED NOT NULL DEFAULT 100,
    mon_dvi_brt TINYINT UNSIGNED NOT NULL DEFAULT 100,
    total_w DECIMAL(7,2) AS (cpu_pkg_w + gpu_w + base_overhead_w + mon_hdmi_w + mon_dvi_w) STORED,
    cpu_temp_c DECIMAL(5,2) NOT NULL DEFAULT 0.00,
    gpu_temp_c DECIMAL(5,2) NOT NULL DEFAULT 0.00,
    nvme_temp_c DECIMAL(5,2) NOT NULL DEFAULT 0.00,
    cpu_load_pct DECIMAL(5,2) NOT NULL DEFAULT 0.00,
    cpu_freq_mhz SMALLINT UNSIGNED NOT NULL DEFAULT 800,
    ram_used_mib INT UNSIGNED NOT NULL DEFAULT 0,
    gpu_util_pct TINYINT UNSIGNED NOT NULL DEFAULT 0,
    gpu_vram_mib INT UNSIGNED NOT NULL DEFAULT 0,
    gpu_fan_pct TINYINT UNSIGNED NOT NULL DEFAULT 0,
    gpu_clock_mhz SMALLINT UNSIGNED NOT NULL DEFAULT 300,
    gpu_pstate TINYINT UNSIGNED NOT NULL DEFAULT 8,
    net_rx_bytes BIGINT UNSIGNED NOT NULL DEFAULT 0,
    net_tx_bytes BIGINT UNSIGNED NOT NULL DEFAULT 0,
    net_rx_mbps DECIMAL(8,2) NOT NULL DEFAULT 0.00,
    net_tx_mbps DECIMAL(8,2) NOT NULL DEFAULT 0.00,
    disk_read_bytes BIGINT UNSIGNED NOT NULL DEFAULT 0,
    disk_write_bytes BIGINT UNSIGNED NOT NULL DEFAULT 0,
    disk_read_mbps DECIMAL(8,2) NOT NULL DEFAULT 0.00,
    disk_write_mbps DECIMAL(8,2) NOT NULL DEFAULT 0.00,
    PRIMARY KEY (id),
    KEY idx_sampled_at (sampled_at)
) ENGINE=InnoDB;
