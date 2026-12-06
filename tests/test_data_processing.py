from __future__ import annotations

from copy import deepcopy
from datetime import date, timedelta

from data_processing import (
    DeteriorationThresholds,
    compare_periods,
    filter_records,
    prepare_records,
    public_record,
    summarize_dataset,
    summarize_metrics,
)


def observation(
    day: str,
    service: str = "search",
    *,
    requests: int = 1000,
    errors: int = 10,
    p95_ms: int | None = 100,
    cost_usd: float = 10.0,
    region: str = "ap-southeast-1",
) -> dict:
    return {
        "date": day,
        "service": service,
        "region": region,
        "requests": requests,
        "errors": errors,
        "p95_ms": p95_ms,
        "cost_usd": cost_usd,
    }


def test_exact_duplicates_are_removed_without_mutating_source() -> None:
    row = observation("2026-10-01")
    raw = [row, deepcopy(row)]
    before = deepcopy(raw)

    dataset = prepare_records(raw)

    assert len(dataset.records) == 1
    assert dataset.quality_report["raw_record_count"] == 2
    assert dataset.quality_report["deduplicated_record_count"] == 1
    assert dataset.quality_report["exact_duplicate_count"] == 1
    assert raw == before


def test_missing_latency_stays_null_and_is_not_in_latency_median() -> None:
    rows = [
        observation("2026-10-01", p95_ms=None),
        observation("2026-10-02", p95_ms=200),
    ]
    dataset = prepare_records(rows)

    result = summarize_metrics(dataset.records)

    assert dataset.records[0]["p95_ms"] is None
    assert result["median_daily_p95_ms"] == 200
    assert result["valid_latency_samples"] == 1
    assert result["latency_observations"] == 2
    assert result["latency_coverage_pct"] == 50


def test_error_rate_is_weighted_by_requests() -> None:
    dataset = prepare_records(
        [
            observation("2026-10-01", requests=1000, errors=10),
            observation("2026-10-02", requests=10, errors=1),
        ]
    )

    result = summarize_metrics(dataset.records)

    assert result["error_rate_pct"] == (11 / 1010 * 100)
    assert result["error_rate_pct"] != 5.5


def test_zero_request_denominator_returns_unavailable_error_rate() -> None:
    dataset = prepare_records([observation("2026-10-01", requests=0, errors=0)])

    result = summarize_metrics(dataset.records)

    assert result["requests"] == 0
    assert result["error_rate_pct"] is None


def test_ambiguous_service_is_preserved_but_not_attributed() -> None:
    raw = observation("2026-10-19", service="Payments-API", requests=123, errors=7, cost_usd=14.5)
    dataset = prepare_records([raw])

    processed = dataset.records[0]
    public = public_record(processed)

    assert processed["service"] == "Payments-API"
    assert processed["_attributed_service"] is None
    assert public["service"] == "Payments-API"
    assert public["attributed_service"] is None
    assert public["attribution"] == "unattributed"
    assert dataset.quality_report["service_attribution_excluded_count"] == 1
    assert dataset.quality_report["record_excluded_entirely_count"] == 0
    missing = next(issue for issue in dataset.quality_report["issues"] if issue["kind"] == "missing_service_observation")
    assert {"date": "2026-10-19", "service": "web-gateway"} in missing["records"]


def test_signed_cost_is_preserved_and_named_plus_unattributed_reconcile() -> None:
    rows = [
        observation("2026-10-01", service="search", requests=500, errors=5, cost_usd=-130.28),
        observation("2026-10-01", service="Payments-API", requests=300, errors=9, cost_usd=25.0),
    ]
    dataset = prepare_records(rows)
    result = summarize_dataset(
        dataset.records,
        service=None,
        start_date=None,
        end_date=None,
        search=None,
        thresholds=DeteriorationThresholds(),
    )
    named = result["services"]
    unattributed = result["unattributed"]

    assert next(row for row in named if row["service"] == "search")["reported_cost_usd_signed"] == -130.28
    assert unattributed["reported_cost_usd_signed"] == 25.0
    assert sum(row["requests"] for row in named) + unattributed["requests"] == result["metrics"]["requests"]
    assert sum(row["errors"] for row in named) + unattributed["errors"] == result["metrics"]["errors"]
    assert round(sum(row["reported_cost_usd_signed"] for row in named) + unattributed["reported_cost_usd_signed"], 2) == result["metrics"]["reported_cost_usd_signed"]
    assert len(filter_records(dataset.records, service="search")) == 1


def test_service_and_date_filters_are_applied_before_summarizing() -> None:
    dataset = prepare_records(
        [
            observation("2026-10-01", service="search", region="ap-southeast-1"),
            observation("2026-10-02", service="search", region="ap-southeast-1"),
            observation("2026-10-02", service="auth-api", region="ap-south-1"),
        ]
    )

    filtered = filter_records(
        dataset.records,
        service="search",
        start_date=date(2026, 10, 2),
        end_date=date(2026, 10, 2),
        search="southeast",
    )

    assert len(filtered) == 1
    assert filtered[0]["date"] == "2026-10-02"


def test_deterioration_requires_both_metrics_to_cross_thresholds() -> None:
    rows = []
    start = date(2026, 10, 1)
    for day_offset in range(14):
        day = (start + timedelta(days=day_offset)).isoformat()
        if day_offset < 7:
            rows.append(observation(day, requests=10_000, errors=100, p95_ms=100))
        else:
            rows.append(observation(day, requests=10_000, errors=300, p95_ms=300))
    dataset = prepare_records(rows)

    comparison = compare_periods(dataset.records, date(2026, 10, 14), DeteriorationThresholds())

    assert comparison["status"] == "deteriorating"
    assert comparison["error_rate_change_pp"] == 2.0
    assert comparison["error_rate_change_pct"] == 200.0
    assert comparison["latency_change_ms"] == 200
    assert comparison["latency_change_pct"] == 200.0
    assert comparison["previous_period"]["observation_count"] == 7
    assert comparison["current_period"]["valid_latency_samples"] == 7


def test_empty_dataset_returns_unavailable_metrics_and_insufficient_history() -> None:
    dataset = prepare_records([])
    result = summarize_dataset(
        dataset.records,
        service=None,
        start_date=None,
        end_date=None,
        search=None,
        thresholds=DeteriorationThresholds(),
    )

    assert result["metrics"]["requests"] is None
    assert result["metrics"]["error_rate_pct"] is None
    assert result["metrics"]["reported_cost_usd_signed"] is None
    assert result["metrics"]["median_daily_p95_ms"] is None
    assert result["deterioration"]["status"] == "insufficient_data"


def test_comparison_reports_insufficient_coverage() -> None:
    rows = []
    for offset in (0, 1, 2, 3, 7, 8, 9, 10, 11, 12, 13):
        day = (date(2026, 10, 1) + timedelta(days=offset)).isoformat()
        rows.append(observation(day))
    dataset = prepare_records(rows)

    comparison = compare_periods(dataset.records, date(2026, 10, 14), DeteriorationThresholds())

    assert comparison["status"] == "insufficient_data"
    assert comparison["error_rate_change_pp"] is None
    assert comparison["previous_period"]["observation_count"] == 4
