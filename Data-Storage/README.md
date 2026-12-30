# Data Storage Service

Read-only REST API over ClickHouse. This service does not consume from NATS.

## Databases

| Database | Port | Used For |
|---|---|---|
| ClickHouse | `8123` (HTTP), `9000` (TCP) | Raw records, blocks and decisions |

ClickHouse itself consumes `aion.raw` from NATS JetStream into `analytics.raw`. `sql/01_create_raw.sh`
sets this up and runs on every start. Records are kept for `RAW_RETENTION_DAYS` (default 365).
Records without a valid timestamp go to `analytics.raw_errors` (30 days).

NATS can deliver a message twice, so queries on `analytics.raw` must use `FINAL` or `LIMIT 1 BY record_id`.

`analytics.blocks_10s` holds 10 second aggregates of `raw`, refreshed every 10 seconds. Query it with `FINAL` too.
Encrypted values are not aggregated. Blocks that contain encrypted records have `is_encrypted = true`.

`sql/05_create_decisions.sh` does the same for `aion.decisions`, into `analytics.decisions` (365 days).

### Replication

Two ClickHouse nodes (`clickhouse`, `clickhouse-2`) hold a full copy of every table. They share the work of
reading from NATS, and the API spreads its queries over the nodes that are up. If one node stops, the
others carry on and it catches up when it returns.

To add a node, copy the `clickhouse-2` service in `docker-compose.yml` with the next number, add its volume, and run
`docker compose up -d --build`. It copies the existing data by itself, and the API starts using it within its next few
hundred queries.

`clickhouse-keeper` coordinates the nodes. While it is down, queries still work but nothing new is stored. NATS keeps
the records for up to 24 hours and they are stored when it returns. A node that restarts meanwhile only comes up once
Keeper is back. In production run 3 keepers, on different machines.

After removing a node for good, run `SYSTEM DROP REPLICA '<name>'` on another one. The name is the one with value 0 in
`SELECT replica_is_active FROM system.replicas`.

## API

Base path: `/api/v1`

| Method | Endpoint | Database | Description |
|---|---|---|---|
| `GET` | `/processed` | ClickHouse | Sliding windows built from `blocks_10s` |
| `GET` | `/processed/fields` | ClickHouse | Known metric fields and their events |
| `GET` | `/decisions` | ClickHouse | Query decision data |

### `/processed` Query Parameters

| Parameter | Required | Description |
|---|---|---|
| `start_time`, `end_time` | yes | Unix timestamps (seconds). Only windows fully inside the range are returned |
| `window_duration_seconds` | no | 1 to 3600 (default: 60), rounded to the nearest multiple of 10 |
| `snssai_sst`, `snssai_sd`, `dnn`, `event` | no | Filters |
| `offset`, `limit` | no | Pagination (default: 0 and 100, max limit: 1000) |

The window size actually used is in `window_duration_seconds` of each row and in the
`X-Window-Duration-Seconds` header. The step between windows is `SLIDE_INTERVAL`.
Windows appear as soon as they end, and late records can still change them.

### `/decisions` Query Parameters

| Parameter | Required | Description |
|---|---|---|
| `start_time` | yes | Unix timestamp (seconds) |
| `end_time` | yes | Unix timestamp (seconds) |
| `offset` | no | Pagination offset (default: 0) |
| `limit` | no | Max records (default: 100, max: 1000) |

**Response** — returns compressed decision records:
```json
[
  {
    "id": 1234567890123456789,
    "timestamp": "2026-03-20T21:06:33.482000",
    "compression_method": "gzip",
    "compressed_data": "<base64-encoded gzip>"
  }
]
```

To decompress: base64-decode `compressed_data`, then gzip-decompress.

## Configuration

| Variable | Default | Description |
|---|---|---|
| `CLICKHOUSE_HOST` | `clickhouse` | ClickHouse hostname |
| `CLICKHOUSE_PORT` | — | ClickHouse HTTP port |
| `CLICKHOUSE_USER` | — | ClickHouse user |
| `CLICKHOUSE_PASSWORD` | — | ClickHouse password |
| `SLIDE_INTERVAL` | `20` | Sliding window step (seconds), multiple of 10 |

## Running

```bash
docker compose up --build
```
