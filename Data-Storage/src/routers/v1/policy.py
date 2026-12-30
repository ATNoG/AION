"""
Endpoints for policy service queries
"""

from fastapi import APIRouter, HTTPException, Query

from src.services.databases import ClickHouse

router = APIRouter()


@router.get("/fields")
def get_available_fields():
    """
    Get available fields from ClickHouse.

    Returns:
        Dictionary with the 'clickhouse' field list.
    """
    try:
        clickhouse_metrics = ClickHouse.service.get_metric_keys()
    except Exception as e:
        clickhouse_metrics = []
        print(f"Warning: Failed to get ClickHouse metrics: {e}")

    return {
        "clickhouse": clickhouse_metrics
    }
