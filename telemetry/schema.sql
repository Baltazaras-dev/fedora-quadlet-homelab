-- =============================================================================
-- MariaDB Schema: Workstation Energy & Thermal Telemetry (power_telemetry)
-- =============================================================================
CREATE DATABASE IF NOT EXISTS power_telemetry CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
USE power_telemetry;

CREATE TABLE IF NOT EXISTS power_samples (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
    sampled_at DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
    interval_sec DECIMAL(6,2) NOT NULL,
    cpu_pkg_w DECIMAL(6,2) NOT NULL,
    cpu_core_w DECIMAL(6,2) NOT NULL,
    gpu_w DECIMAL(6,2) NOT NULL,
    base_overhead_w DECIMAL(6,2) NOT NULL DEFAULT 25.00,
    mon_hdmi_w DECIMAL(5,2) NOT NULL DEFAULT 0.00,
    mon_dvi_w DECIMAL(5,2) NOT NULL DEFAULT 0.00,
    mon_hdmi_brt TINYINT UNSIGNED NOT NULL DEFAULT 100,
    mon_dvi_brt TINYINT UNSIGNED NOT NULL DEFAULT 100,
    monitors_w DECIMAL(7,2) GENERATED ALWAYS AS (mon_hdmi_w + mon_dvi_w) STORED,
    pc_tower_w DECIMAL(7,2) GENERATED ALWAYS AS (cpu_pkg_w + gpu_w + base_overhead_w) STORED,
    total_est_w DECIMAL(7,2) GENERATED ALWAYS AS (cpu_pkg_w + gpu_w + base_overhead_w + mon_hdmi_w + mon_dvi_w) STORED,
    energy_wh DECIMAL(10,6) GENERATED ALWAYS AS ((cpu_pkg_w + gpu_w + base_overhead_w + mon_hdmi_w + mon_dvi_w) * (interval_sec / 3600.0)) STORED,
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

CREATE OR REPLACE VIEW v_daily_power AS
SELECT
    DATE(sampled_at) AS day_date,
    COUNT(*) AS sample_count,
    ROUND(SUM(interval_sec) / 3600.0, 2) AS active_hours,
    ROUND(AVG(cpu_pkg_w), 2) AS avg_cpu_w,
    ROUND(AVG(gpu_w), 2) AS avg_gpu_w,
    ROUND(AVG(monitors_w), 2) AS avg_monitors_w,
    ROUND(AVG(pc_tower_w), 2) AS avg_pc_tower_w,
    ROUND(AVG(total_est_w), 2) AS avg_total_w,
    MAX(total_est_w) AS peak_total_w,
    ROUND(SUM(energy_wh), 2) AS total_wh,
    ROUND(SUM(energy_wh) / 1000.0, 4) AS total_kwh
FROM power_samples
GROUP BY DATE(sampled_at);

CREATE OR REPLACE VIEW v_weekly_power AS
SELECT
    YEARWEEK(sampled_at, 3) AS iso_year_week,
    MIN(DATE(sampled_at)) AS week_start,
    MAX(DATE(sampled_at)) AS week_end,
    COUNT(*) AS sample_count,
    ROUND(SUM(interval_sec) / 3600.0, 2) AS active_hours,
    ROUND(AVG(monitors_w), 2) AS avg_monitors_w,
    ROUND(AVG(pc_tower_w), 2) AS avg_pc_tower_w,
    ROUND(AVG(total_est_w), 2) AS avg_total_w,
    MAX(total_est_w) AS peak_total_w,
    ROUND(SUM(energy_wh) / 1000.0, 4) AS total_kwh
FROM power_samples
GROUP BY YEARWEEK(sampled_at, 3);
