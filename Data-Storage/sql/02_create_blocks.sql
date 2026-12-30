-- The block with the most samples wins, so a replica that is still catching up cannot replace a complete one
CREATE TABLE IF NOT EXISTS analytics.blocks_10s
(
    block_start  DateTime('UTC'),
    snssai_sst   LowCardinality(String),
    snssai_sd    LowCardinality(String),
    dnn          LowCardinality(String),
    event        LowCardinality(String),
    sample_count UInt64,
    counts       Map(LowCardinality(String), UInt64),
    sums         Map(LowCardinality(String), Float64),
    sums_sq      Map(LowCardinality(String), Float64),
    mins         Map(LowCardinality(String), Float64),
    maxs         Map(LowCardinality(String), Float64),
    is_encrypted Bool,
    computed_at  DateTime('UTC')
)
ENGINE = ReplicatedReplacingMergeTree('/clickhouse/tables/{database}/{table}', '{server_uuid}', sample_count)
PARTITION BY toYYYYMM(block_start)
ORDER BY (snssai_sst, snssai_sd, dnn, event, block_start)
TTL block_start + INTERVAL 365 DAY
SETTINGS index_granularity = 256;

-- Recomputes every block that received records since 2 minutes before the last run, so late data is included
CREATE MATERIALIZED VIEW IF NOT EXISTS analytics.blocks_10s_mv
REFRESH EVERY 10 SECOND APPEND TO analytics.blocks_10s AS
WITH
    (SELECT toUnixTimestamp(max(computed_at)) FROM analytics.blocks_10s) AS last_run,
    touched AS
    (
        SELECT DISTINCT toStartOfInterval(timestamp, INTERVAL 10 SECOND) AS block
        FROM analytics.raw
        WHERE ingested_at >= toDateTime(greatest(last_run, 120) - 120, 'UTC')
    )
SELECT
    toStartOfInterval(timestamp, INTERVAL 10 SECOND) AS block_start,
    snssai_sst,
    snssai_sd,
    dnn,
    event,
    count() AS sample_count,
    countMap(metrics) AS counts,
    sumMap(metrics) AS sums,
    sumMap(mapApply((k, v) -> (k, v * v), metrics)) AS sums_sq,
    minMap(metrics) AS mins,
    maxMap(metrics) AS maxs,
    max(is_encrypted) AS is_encrypted,
    now('UTC') AS computed_at
FROM analytics.raw FINAL
WHERE timestamp >= (SELECT min(block) FROM touched)
  AND timestamp < (SELECT max(block) FROM touched) + INTERVAL 10 SECOND
  AND toStartOfInterval(timestamp, INTERVAL 10 SECOND) IN (SELECT block FROM touched)
  AND snssai_sst != ''
  AND dnn != ''
GROUP BY block_start, snssai_sst, snssai_sd, dnn, event
HAVING (block_start, snssai_sst, snssai_sd, dnn, event, sample_count) NOT IN
(
    SELECT block_start, snssai_sst, snssai_sd, dnn, event, sample_count
    FROM analytics.blocks_10s
    WHERE block_start IN (SELECT block FROM touched)
);
