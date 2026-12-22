#!/bin/bash
set -euo pipefail

days="${RAW_RETENTION_DAYS:-365}"
[[ "$days" =~ ^[1-9][0-9]*$ ]] || { echo "RAW_RETENTION_DAYS must be a positive integer, got '$days'" >&2; exit 1; }
nats_url="${NATS_URL:-nats://nats:4222}"
nats_url="${nats_url#nats://}"

ch() {
    clickhouse-client --host 127.0.0.1 --user "${CLICKHOUSE_USER:-default}" --password "${CLICKHOUSE_PASSWORD:-}" --multiquery "$@"
}

ch <<SQL
CREATE DATABASE IF NOT EXISTS analytics;

CREATE TABLE IF NOT EXISTS analytics.raw
(
    timestamp         DateTime('UTC'),
    ingested_at       DateTime('UTC') DEFAULT now(),
    record_id         UUID,
    snssai_sst        LowCardinality(String),
    snssai_sd         LowCardinality(String),
    dnn               LowCardinality(String),
    event             LowCardinality(String),
    tags              Map(LowCardinality(String), String),
    metrics           Map(LowCardinality(String), Float64),
    metrics_other     Map(LowCardinality(String), String),
    metrics_encrypted Map(LowCardinality(String), String),
    is_encrypted      Bool,
    INDEX ingested_at_idx ingested_at TYPE minmax
)
ENGINE = ReplicatedReplacingMergeTree('/clickhouse/tables/{database}/{table}', '{server_uuid}')
PARTITION BY toYYYYMM(timestamp)
ORDER BY (snssai_sst, snssai_sd, dnn, event, timestamp, record_id)
TTL timestamp + INTERVAL $days DAY;

CREATE TABLE IF NOT EXISTS analytics.raw_errors
(
    received_at DateTime('UTC') DEFAULT now(),
    record      String
)
ENGINE = ReplicatedMergeTree('/clickhouse/tables/{database}/{table}', '{server_uuid}')
ORDER BY received_at
TTL received_at + INTERVAL 30 DAY;

CREATE TABLE IF NOT EXISTS analytics.raw_queue
(
    message String
)
ENGINE = NATS
SETTINGS
    nats_url = '$nats_url',
    nats_subjects = 'aion.raw',
    nats_stream = 'RAW',
    nats_consumer_name = 'clickhouse',
    nats_format = 'RawBLOB',
    nats_flush_interval_ms = 1000;

-- Keep raw_mv before raw_errors_mv, or messages are lost on first start
CREATE MATERIALIZED VIEW IF NOT EXISTS analytics.raw_mv TO analytics.raw AS
WITH
    arrayJoin(if(JSONType(message) = 'Array', JSONExtractArrayRaw(message), [message])) AS record,
    parseDateTimeBestEffortOrNull(trim(BOTH '"' FROM JSONExtractRaw(record, 'timestamp')), 'UTC') AS ts,
    JSONExtractKeysAndValuesRaw(record, 'metrics') AS m,
    arrayMap(t -> (t.1, if(JSONType(t.2) = 'String', JSONExtractString(t.2), t.2)),
             JSONExtractKeysAndValuesRaw(record, 'tags')) AS tag_pairs,
    arrayFilter(x -> JSONExtractBool(x.2, '__fhe__'), m) AS encrypted
SELECT
    assumeNotNull(ts) AS timestamp,
    ifNull(toUUIDOrNull(JSONExtractString(record, 'record_id')), generateUUIDv4()) AS record_id,
    CAST(tag_pairs, 'Map(LowCardinality(String), String)') AS tags,
    tags['snssai_sst'] AS snssai_sst,
    tags['snssai_sd'] AS snssai_sd,
    tags['dnn'] AS dnn,
    JSONExtractString(record, 'event') AS event,
    CAST(arrayMap(x -> (x.1, toFloat64(x.2)),
                  arrayFilter(x -> JSONType(x.2) IN ('Int64', 'UInt64', 'Double'), m)),
         'Map(LowCardinality(String), Float64)') AS metrics,
    CAST(arrayFilter(x -> JSONType(x.2) NOT IN ('Int64', 'UInt64', 'Double', 'Null')
                          AND NOT JSONExtractBool(x.2, '__fhe__'), m),
         'Map(LowCardinality(String), String)') AS metrics_other,
    CAST(encrypted, 'Map(LowCardinality(String), String)') AS metrics_encrypted,
    notEmpty(encrypted) OR arrayExists(t -> JSONExtractBool(t.2, '__fhe__'), tag_pairs) AS is_encrypted
FROM analytics.raw_queue
WHERE ts IS NOT NULL;

CREATE MATERIALIZED VIEW IF NOT EXISTS analytics.raw_errors_mv TO analytics.raw_errors AS
WITH arrayJoin(if(JSONType(message) = 'Array', JSONExtractArrayRaw(message), [message])) AS record
SELECT record
FROM analytics.raw_queue
WHERE parseDateTimeBestEffortOrNull(trim(BOTH '"' FROM JSONExtractRaw(record, 'timestamp')), 'UTC') IS NULL;
SQL

current=$(ch -q "SELECT extract(create_table_query, 'TTL timestamp \\\\+ toIntervalDay\\\\((\\\\d+)\\\\)') FROM system.tables WHERE database = 'analytics' AND name = 'raw'")
if [ "$current" != "$days" ]; then
    echo "raw retention: ${current:-unknown} -> $days days"
    ch -q "ALTER TABLE analytics.raw MODIFY TTL timestamp + INTERVAL $days DAY"
fi
