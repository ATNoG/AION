#!/bin/bash
set -euo pipefail

nats_url="${NATS_URL:-nats://nats:4222}"
nats_url="${nats_url#nats://}"

clickhouse-client --host 127.0.0.1 --user "${CLICKHOUSE_USER:-default}" --password "${CLICKHOUSE_PASSWORD:-}" --multiquery <<SQL
CREATE TABLE IF NOT EXISTS analytics.decisions
(
    id                 UInt64,
    timestamp          DateTime64(3, 'UTC'),
    compression_method LowCardinality(String),
    compressed_data    String
)
ENGINE = ReplicatedReplacingMergeTree('/clickhouse/tables/{database}/{table}', '{server_uuid}')
PARTITION BY toYYYYMM(timestamp)
ORDER BY (timestamp, id)
TTL toDateTime(timestamp) + INTERVAL 365 DAY;

CREATE TABLE IF NOT EXISTS analytics.decisions_queue
(
    message String
)
ENGINE = NATS
SETTINGS
    nats_url = '$nats_url',
    nats_subjects = 'aion.decisions',
    nats_stream = 'DECISIONS',
    nats_consumer_name = 'clickhouse',
    nats_format = 'RawBLOB',
    nats_flush_interval_ms = 1000;

-- The id is a hash of the content, so a message delivered twice is stored once
CREATE MATERIALIZED VIEW IF NOT EXISTS analytics.decisions_mv TO analytics.decisions AS
SELECT
    cityHash64(compressed_data) AS id,
    ifNull(parseDateTime64BestEffortOrNull(JSONExtractString(message, 'timestamp'), 3, 'UTC'), now64(3, 'UTC')) AS timestamp,
    JSONExtractString(message, 'compression') AS compression_method,
    JSONExtractString(message, 'data') AS compressed_data
FROM analytics.decisions_queue
WHERE compressed_data != '';
SQL
