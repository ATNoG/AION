class QueryCH:
    metric_fields = """
    SELECT metric, arraySort(groupUniqArray(event)) AS events
    FROM analytics.metric_fields
    GROUP BY metric
    ORDER BY metric
    """

    _window_ends = """
    range(
        intDiv(toUnixTimestamp(block_start) + 9 + {step:UInt32}, {step:UInt32}) * {step:UInt32},
        toUnixTimestamp(block_start) + {window:UInt32} + 1,
        {step:UInt32}
    )
    """

    # Each block belongs to every window that fully contains it. `page` picks the requested
    # windows without reading metrics, so only their blocks are aggregated.
    processed = f"""
    WITH page AS
    (
        SELECT window_end, snssai_sst, snssai_sd, dnn, event
        FROM analytics.blocks_10s
        ARRAY JOIN {_window_ends} AS window_end
        WHERE block_start >= toDateTime({{start_time:UInt32}})
          AND block_start < toDateTime({{end_time:UInt32}})
          AND window_end >= {{start_time:UInt32}} + {{window:UInt32}}
          AND window_end <= {{end_time:UInt32}}
          /*filters*/
        GROUP BY window_end, snssai_sst, snssai_sd, dnn, event
        ORDER BY window_end DESC, snssai_sst, snssai_sd, dnn, event
        LIMIT {{limit:UInt32}} OFFSET {{offset:UInt32}}
    )
    SELECT
        window_end,
        snssai_sst,
        snssai_sd,
        dnn,
        event,
        sum(sample_count) AS sample_count,
        sumMap(counts) AS counts,
        sumMap(sums) AS sums,
        sumMap(sums_sq) AS sums_sq,
        minMap(mins) AS mins,
        maxMap(maxs) AS maxs,
        max(is_encrypted) AS is_encrypted
    FROM analytics.blocks_10s FINAL
    ARRAY JOIN {_window_ends} AS window_end
    WHERE block_start >= toDateTime((SELECT min(window_end) FROM page) - {{window:UInt32}})
      AND block_start < toDateTime((SELECT max(window_end) FROM page))
      AND (window_end, snssai_sst, snssai_sd, dnn, event) IN (SELECT * FROM page)
    GROUP BY window_end, snssai_sst, snssai_sd, dnn, event
    ORDER BY window_end DESC, snssai_sst, snssai_sd, dnn, event
    """

    decisions = """
    SELECT
        cell_id,
        id,
        timestamp,
        compression_method,
        compressed_data
    FROM analytics.decisions
    WHERE cell_id = {cell_id:Int32}
      AND toUnixTimestamp(timestamp) >= {start_time:Int64}
      AND toUnixTimestamp(timestamp) <= {end_time:Int64}
    ORDER BY timestamp DESC
    LIMIT {limit:Int32}
    OFFSET {offset:Int32}
    """

    decisions_all = """
    SELECT
        cell_id,
        id,
        timestamp,
        compression_method,
        compressed_data
    FROM analytics.decisions
    WHERE toUnixTimestamp(timestamp) >= {start_time:Int64}
      AND toUnixTimestamp(timestamp) <= {end_time:Int64}
    ORDER BY timestamp DESC
    LIMIT {limit:Int32}
    OFFSET {offset:Int32}
    """
