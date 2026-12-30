CREATE TABLE IF NOT EXISTS analytics.metric_fields
(
    event  LowCardinality(String),
    metric String
)
ENGINE = ReplicatedReplacingMergeTree('/clickhouse/tables/{database}/{table}', '{server_uuid}')
ORDER BY (event, metric);

CREATE MATERIALIZED VIEW IF NOT EXISTS analytics.metric_fields_mv TO analytics.metric_fields AS
SELECT DISTINCT event, arrayJoin(mapKeys(counts)) AS metric
FROM analytics.blocks_10s;

INSERT INTO analytics.metric_fields
SELECT DISTINCT event, arrayJoin(mapKeys(counts)) AS metric
FROM analytics.blocks_10s;
