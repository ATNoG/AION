#!/bin/bash
# The API can reach this node once these scripts end, so first copy the blocks it is missing
clickhouse-client --host 127.0.0.1 --user "${CLICKHOUSE_USER:-default}" --password "${CLICKHOUSE_PASSWORD:-}" \
    --receive_timeout 30 -q "SYSTEM SYNC REPLICA analytics.blocks_10s LIGHTWEIGHT" \
    || echo "still copying blocks from the other replicas, starting anyway"
