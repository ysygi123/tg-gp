-- 按 settings.implementation_version 的数值保留最高的三个版本，包含这三个版本的所有批次。
-- 版本号缺失或不是正整数的批次显示为 keep_unknown_version，供人工核对。
-- 在选定目标数据库后，用 mysql 批处理模式运行此文件，遇到错误时停止执行。
-- 默认预览。核对候选批次并归档三张表的对应记录后，可用以下命令启用删除：
-- mysql --host=127.0.0.1 --port=33306 --user=root --password \
--   --init-command='SET @gp_cleanup_apply = 1' gp < docs/cleanup-old-backtest-versions.sql

SET @gp_cleanup_apply = COALESCE(@gp_cleanup_apply, 0);

DROP TEMPORARY TABLE IF EXISTS gp_backtest_cleanup_plan;
CREATE TEMPORARY TABLE gp_backtest_cleanup_plan (
    run_id CHAR(36) CHARACTER SET ascii COLLATE ascii_bin NOT NULL PRIMARY KEY,
    created_at TIMESTAMP(6) NOT NULL,
    implementation_version BIGINT UNSIGNED NULL,
    delete_batch BOOLEAN NOT NULL
) ENGINE=InnoDB;

START TRANSACTION;

INSERT INTO gp_backtest_cleanup_plan (run_id, created_at, implementation_version, delete_batch)
WITH version_text AS (
    SELECT id, created_at, settings->>'$.implementation_version' AS value
    FROM ml_backtest_runs
), versions AS (
    SELECT id, created_at,
           CASE WHEN REGEXP_LIKE(value, '^[1-9][0-9]{0,17}$')
                THEN CAST(value AS UNSIGNED) END AS implementation_version
    FROM version_text
), ranked AS (
    SELECT id, created_at, implementation_version,
           DENSE_RANK() OVER (ORDER BY implementation_version DESC) AS version_rank
    FROM versions
)
SELECT id, created_at, implementation_version,
       implementation_version IS NOT NULL AND version_rank > 3
FROM ranked;

SELECT IF(@gp_cleanup_apply = 1, 'apply', 'preview') AS cleanup_mode;

SELECT CASE
           WHEN implementation_version IS NULL THEN 'keep_unknown_version'
           WHEN delete_batch THEN 'delete'
           ELSE 'keep'
       END AS planned_action,
       implementation_version, COUNT(*) AS batches
FROM gp_backtest_cleanup_plan
GROUP BY planned_action, implementation_version
ORDER BY implementation_version DESC;

SELECT run_id, implementation_version, created_at
FROM gp_backtest_cleanup_plan
WHERE delete_batch
ORDER BY implementation_version, created_at, run_id;

SELECT COUNT(*) AS candidate_signal_rows
FROM ml_backtest_signals AS s
JOIN gp_backtest_cleanup_plan AS plan ON plan.run_id = s.run_id
WHERE plan.delete_batch;

SELECT COUNT(*) AS candidate_model_rows
FROM ml_models AS m
JOIN gp_backtest_cleanup_plan AS plan ON plan.run_id = m.run_id
WHERE plan.delete_batch;

DELETE s FROM ml_backtest_signals AS s
JOIN gp_backtest_cleanup_plan AS plan ON plan.run_id = s.run_id
WHERE plan.delete_batch AND @gp_cleanup_apply = 1;
SET @gp_cleanup_deleted_signals = ROW_COUNT();

DELETE m FROM ml_models AS m
JOIN gp_backtest_cleanup_plan AS plan ON plan.run_id = m.run_id
WHERE plan.delete_batch AND @gp_cleanup_apply = 1;
SET @gp_cleanup_deleted_models = ROW_COUNT();

DELETE r FROM ml_backtest_runs AS r
JOIN gp_backtest_cleanup_plan AS plan ON plan.run_id = r.id
WHERE plan.delete_batch AND @gp_cleanup_apply = 1;
SET @gp_cleanup_deleted_runs = ROW_COUNT();

COMMIT;

SELECT @gp_cleanup_deleted_signals AS deleted_signal_rows,
       @gp_cleanup_deleted_models AS deleted_model_rows,
       @gp_cleanup_deleted_runs AS deleted_batches;

SET @gp_cleanup_apply = 0;
DROP TEMPORARY TABLE gp_backtest_cleanup_plan;

-- 如需将释放的表空间返还给操作系统，可另行择时执行：
-- OPTIMIZE TABLE ml_backtest_signals;
