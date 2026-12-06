from __future__ import annotations

import json
from pathlib import Path

from fastapi.testclient import TestClient

from app import create_app


PROJECT_ROOT = Path(__file__).resolve().parents[1]
DATA_PATH = PROJECT_ROOT / "service-usage.json"


def test_dashboard_and_service_catalog_are_served() -> None:
    client = TestClient(create_app(DATA_PATH))

    page = client.get("/")
    services = client.get("/api/services")

    assert page.status_code == 200
    assert "OpsPulse" in page.text
    assert services.status_code == 200
    assert len(services.json()["services"]) == 8
    assert services.json()["start_date"] == "2026-10-01"
    assert services.json()["end_date"] == "2026-10-30"
    assert services.json()["is_live"] is False


def test_usage_endpoint_filters_by_service_date_and_search() -> None:
    client = TestClient(create_app(DATA_PATH))

    response = client.get(
        "/api/usage",
        params={
            "service": "search",
            "start_date": "2026-10-24",
            "end_date": "2026-10-30",
            "search": "ap-southeast-1",
        },
    )

    payload = response.json()
    assert response.status_code == 200
    assert payload["count"] == 7
    assert all(record["service"] == "search" for record in payload["records"])
    assert all(record["date"] >= "2026-10-24" for record in payload["records"])


def test_named_service_summary_excludes_quarantined_row() -> None:
    client = TestClient(create_app(DATA_PATH))

    payload = client.get(
        "/api/summary",
        params={"service": "payments-api", "start_date": "2026-10-19", "end_date": "2026-10-19"},
    ).json()

    assert payload["metrics"]["observation_count"] == 1
    assert payload["metrics"]["requests"] == 95_398
    assert payload["unattributed"] is None


def test_summary_reconciles_global_named_and_unattributed_totals() -> None:
    client = TestClient(create_app(DATA_PATH))

    response = client.get("/api/summary")
    payload = response.json()

    assert response.status_code == 200
    assert payload["metrics"]["observation_count"] == 240
    assert payload["metrics"]["requests"] == 44_817_354
    assert payload["metrics"]["errors"] == 168_255
    assert payload["metrics"]["reported_cost_usd_signed"] == 16_730.0
    assert len(payload["services"]) == 8
    assert payload["unattributed"]["observation_count"] == 1
    assert sum(service["requests"] for service in payload["services"]) + payload["unattributed"]["requests"] == payload["metrics"]["requests"]
    assert sum(service["errors"] for service in payload["services"]) + payload["unattributed"]["errors"] == payload["metrics"]["errors"]
    assert round(
        sum(service["reported_cost_usd_signed"] for service in payload["services"])
        + payload["unattributed"]["reported_cost_usd_signed"],
        2,
    ) == payload["metrics"]["reported_cost_usd_signed"]


def test_summary_detects_search_deterioration_from_dataset() -> None:
    client = TestClient(create_app(DATA_PATH))

    response = client.get("/api/summary", params={"service": "search"})
    payload = response.json()

    assert response.status_code == 200
    signal = payload["deterioration"]["highest_priority"]
    assert signal["service"] == "search"
    assert signal["status"] == "deteriorating"
    assert round(signal["previous_period"]["error_rate_pct"], 2) == 0.84
    assert round(signal["current_period"]["error_rate_pct"], 2) == 2.70
    assert signal["previous_period"]["median_daily_p95_ms"] == 264
    assert signal["current_period"]["median_daily_p95_ms"] == 1102
    assert round(signal["error_rate_change_pp"], 2) == 1.85
    assert round(signal["error_rate_change_pct"], 1) == 220.6
    assert round(signal["latency_change_pct"], 1) == 317.4


def test_data_quality_endpoint_describes_quarantine_and_negative_cost() -> None:
    client = TestClient(create_app(DATA_PATH))

    payload = client.get("/api/data-quality").json()
    kinds = {issue["kind"]: issue for issue in payload["issues"]}

    assert payload["excluded_from_service_attribution"] == 1
    assert payload["excluded_entirely"] == 0
    assert kinds["negative_cost"]["records"][0]["cost_usd"] == -130.28
    assert {"date": "2026-10-19", "service": "web-gateway"} in kinds["missing_service_observation"]["records"]


def test_invalid_query_parameters_return_422() -> None:
    client = TestClient(create_app(DATA_PATH))

    unsupported = client.get("/api/usage", params={"service": "Payments-API"})
    reversed_dates = client.get(
        "/api/summary",
        params={"start_date": "2026-10-20", "end_date": "2026-10-01"},
    )
    malformed_date = client.get("/api/usage", params={"start_date": "not-a-date"})

    assert unsupported.status_code == 422
    assert reversed_dates.status_code == 422
    assert malformed_date.status_code == 422


def test_empty_dataset_api_returns_unavailable_metrics(tmp_path: Path) -> None:
    empty_file = tmp_path / "empty.json"
    empty_file.write_text(json.dumps([]), encoding="utf-8")
    client = TestClient(create_app(empty_file))

    summary = client.get("/api/summary").json()
    usage = client.get("/api/usage").json()

    assert usage == {"count": 0, "records": []}
    assert summary["metrics"]["requests"] is None
    assert summary["metrics"]["error_rate_pct"] is None
    assert summary["metrics"]["reported_cost_usd_signed"] is None
    assert summary["daily_trends"] == []
    assert summary["deterioration"]["status"] == "insufficient_data"
