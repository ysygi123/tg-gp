CREATE TABLE IF NOT EXISTS ml_market_cache (
    series VARCHAR(32) CHARACTER SET ascii NOT NULL,
    symbol VARCHAR(64) COLLATE utf8mb4_bin NOT NULL,
    start_ms BIGINT UNSIGNED NOT NULL,
    payload MEDIUMBLOB NOT NULL,
    PRIMARY KEY (series, symbol, start_ms)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS ml_backtest_runs (
    id CHAR(36) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    payload_sha256 BINARY(32) NOT NULL,
    settings JSON NOT NULL,
    report JSON NOT NULL,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS ml_models (
    run_id CHAR(36) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    variant VARCHAR(32) CHARACTER SET ascii NOT NULL,
    artifact MEDIUMBLOB NOT NULL,
    PRIMARY KEY (run_id, variant),
    FOREIGN KEY (run_id) REFERENCES ml_backtest_runs(id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS ml_backtest_signals (
    run_id CHAR(36) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    signal_id INT NOT NULL,
    signal_ms BIGINT UNSIGNED NOT NULL,
    symbol VARCHAR(64) COLLATE utf8mb4_bin NOT NULL,
    status VARCHAR(32) CHARACTER SET ascii NOT NULL,
    net_return DOUBLE DEFAULT NULL,
    detail JSON NOT NULL,
    PRIMARY KEY (run_id, signal_id),
    KEY ml_signal_runs (signal_id, run_id),
    FOREIGN KEY (run_id) REFERENCES ml_backtest_runs(id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
