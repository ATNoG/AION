# Data Storage Service

Read-only REST API over ClickHouse. This service does not consume from NATS.

## Databases

| Database | Port | Used For |
|---|---|---|
| ClickHouse | `8123` (HTTP), `9000` (TCP) | Raw records (`analytics.raw`) |

ClickHouse itself consumes `aion.raw` from NATS JetStream into `analytics.raw`. `sql/01_create_raw.sh`
sets this up and runs on every start. Records are kept for `RAW_RETENTION_DAYS` (default 365).
Records without a valid timestamp go to `analytics.raw_errors` (30 days).

NATS can deliver a message twice, so queries on `analytics.raw` must use `FINAL` or `LIMIT 1 BY record_id`.

`analytics.blocks_10s` holds 10 second aggregates of `raw`, refreshed every 10 seconds. Query it with `FINAL` too.
Encrypted values are not aggregated. Blocks that contain encrypted records have `is_encrypted = true`.

## API

Base path: `/api/v1`

| Method | Endpoint | Database | Description |
|---|---|---|---|
| `GET` | `/processed` | ClickHouse | Query processed/aggregated data |
| `GET` | `/processed/example` | ClickHouse | Example response schema |
| `GET` | `/decisions` | ClickHouse | Query decision data |

### `/decisions` Query Parameters

| Parameter | Required | Description |
|---|---|---|
| `start_time` | yes | Unix timestamp (seconds) |
| `end_time` | yes | Unix timestamp (seconds) |
| `cell_id` | no | Filter by cell (omit for all cells) |
| `offset` | no | Pagination offset (default: 0) |
| `limit` | no | Max records (default: 100, max: 1000) |

**Response** — returns compressed decision records:
```json
[
  {
    "cell_id": 1,
    "id": 1,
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

## Running

```bash
docker compose up --build
```
