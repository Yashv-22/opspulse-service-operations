"""Loading, validating, cleaning, and summarizing OpsPulse usage data."""

from __future__ import annotations

import json
import math
import os
from collections import defaultdict
from dataclasses import asdict, dataclass
from datetime import date, timedelta
from pathlib import Path
from statistics import median
from typing import Any, Iterable, Sequence


EXPECTED_SERVICES = (
    "auth-api",
    "ledger",
    "media-resize",
    "notifications",
    "payments-api",
    "reports",
    "search",
    "web-gateway",
)
REQUIRED_FIELDS = ("date", "service", "region", "requests", "errors", "p95_ms", "cost_usd")


@dataclass(frozen=True)
class DeteriorationThresholds:
    """Demonstration heuristics, not production service-level objectives."""

    min_observations_per_week: int = 5
    min_latency_samples_per_week: int = 5
    error_rate_increase_pp: float = 0.5
    error_rate_multiplier: float = 1.5
    latency_increase_percent: float = 50.0
    latency_increase_ms: float = 100.0

    def __post_init__(self) -> None:
        numeric_thresholds = (
            self.error_rate_increase_pp,
            self.error_rate_multiplier,
            self.latency_increase_percent,
            self.latency_increase_ms,
        )
        if not all(math.isfinite(value) for value in numeric_thresholds):
            raise ValueError("Deterioration thresholds must be finite numbers.")
        if not 1 <= self.min_observations_per_week <= 7:
            raise ValueError("min_observations_per_week must be between 1 and 7.")
        if not 1 <= self.min_latency_samples_per_week <= 7:
            raise ValueError("min_latency_samples_per_week must be between 1 and 7.")
        if self.error_rate_increase_pp <= 0 or self.error_rate_multiplier <= 1:
            raise ValueError("Error deterioration thresholds must be positive and the multiplier must exceed 1.")
        if self.latency_increase_percent <= 0 or self.latency_increase_ms <= 0:
            raise ValueError("Latency deterioration thresholds must be positive.")

    @classmethod
    def from_environment(cls) -> "DeteriorationThresholds":
        return cls(
            min_observations_per_week=int(os.getenv("OPSPULSE_MIN_OBSERVATIONS_PER_WEEK", "5")),
            min_latency_samples_per_week=int(os.getenv("OPSPULSE_MIN_LATENCY_SAMPLES_PER_WEEK", "5")),
            error_rate_increase_pp=float(os.getenv("OPSPULSE_ERROR_INCREASE_PP", "0.5")),
            error_rate_multiplier=float(os.getenv("OPSPULSE_ERROR_MULTIPLIER", "1.5")),
            latency_increase_percent=float(os.getenv("OPSPULSE_LATENCY_INCREASE_PERCENT", "50")),
            latency_increase_ms=float(os.getenv("OPSPULSE_LATENCY_INCREASE_MS", "100")),
        )


@dataclass
class Dataset:
    records: list[dict[str, Any]]
    services: tuple[str, ...]
    start_date: date | None
    end_date: date | None
    quality_report: dict[str, Any]


def _canonical_record(record: dict[str, Any]) -> str:
    return json.dumps(record, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _validate_record(record: Any, index: int) -> tuple[dict[str, Any], date]:
    if not isinstance(record, dict):
        raise ValueError(f"Record {index} must be a JSON object.")
    missing = [field for field in REQUIRED_FIELDS if field not in record]
    if missing:
        raise ValueError(f"Record {index} is missing required fields: {', '.join(missing)}.")

    raw_date = record["date"]
    if not isinstance(raw_date, str):
        raise ValueError(f"Record {index} date must be an ISO date string.")
    try:
        parsed_date = date.fromisoformat(raw_date)
    except ValueError as exc:
        raise ValueError(f"Record {index} has an invalid ISO date: {raw_date!r}.") from exc
    if parsed_date.isoformat() != raw_date:
        raise ValueError(f"Record {index} date must use YYYY-MM-DD format.")

    for field in ("service", "region"):
        if not isinstance(record[field], str) or not record[field].strip():
            raise ValueError(f"Record {index} {field} must be a non-empty string.")

    for field in ("requests", "errors"):
        value = record[field]
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ValueError(f"Record {index} {field} must be a non-negative integer.")
    if record["errors"] > record["requests"]:
        raise ValueError(f"Record {index} errors cannot exceed requests.")

    latency = record["p95_ms"]
    if latency is not None and (
        isinstance(latency, bool)
        or not isinstance(latency, (int, float))
        or not math.isfinite(latency)
        or latency < 0
    ):
        raise ValueError(f"Record {index} p95_ms must be null or a finite non-negative number.")

    cost = record["cost_usd"]
    if isinstance(cost, bool) or not isinstance(cost, (int, float)) or not math.isfinite(cost):
        raise ValueError(f"Record {index} cost_usd must be a finite number.")

    # Copy before adding private processing metadata so the source JSON row is never changed.
    clean = dict(record)
    return clean, parsed_date


def prepare_records(raw_records: Sequence[dict[str, Any]]) -> Dataset:
    """Validate and prepare records while retaining every unique source observation."""
    validated: list[tuple[dict[str, Any], date, int]] = []
    previous_date: date | None = None
    ordering_issues: list[dict[str, Any]] = []
    for index, raw in enumerate(raw_records):
        record, parsed_date = _validate_record(raw, index)
        if previous_date is not None and parsed_date < previous_date:
            ordering_issues.append(
                {
                    "previous_date": previous_date.isoformat(),
                    "date": parsed_date.isoformat(),
                    "service": record["service"],
                }
            )
        previous_date = parsed_date
        validated.append((record, parsed_date, index))

    unique: list[tuple[dict[str, Any], date, int]] = []
    seen: set[str] = set()
    duplicate_details: list[dict[str, Any]] = []
    for record, parsed_date, index in validated:
        key = _canonical_record(record)
        if key in seen:
            duplicate_details.append({"date": record["date"], "service": record["service"], "duplicate_index": index})
            continue
        seen.add(key)
        unique.append((record, parsed_date, index))

    unique.sort(key=lambda item: (item[1], item[0]["service"], item[0]["region"]))
    records: list[dict[str, Any]] = []
    for record, parsed_date, _ in unique:
        record["_date"] = parsed_date
        record["_attributed_service"] = record["service"] if record["service"] in EXPECTED_SERVICES else None
        records.append(record)

    observed_dates = sorted({record["_date"] for record in records})
    missing_service_days: list[dict[str, str]] = []
    if observed_dates:
        by_service_date = {
            (record["_attributed_service"], record["_date"])
            for record in records
            if record["_attributed_service"] is not None
        }
        for observed_date in observed_dates:
            for service in EXPECTED_SERVICES:
                if (service, observed_date) not in by_service_date:
                    missing_service_days.append(
                        {"date": observed_date.isoformat(), "service": service}
                    )

    missing_latency = [
        {"date": record["date"], "service": record["service"]}
        for record in records
        if record["p95_ms"] is None
    ]
    negative_costs = [
        {"date": record["date"], "service": record["service"], "cost_usd": record["cost_usd"]}
        for record in records
        if record["cost_usd"] < 0
    ]
    unattributed = [
        {"date": record["date"], "original_service": record["service"], "region": record["region"]}
        for record in records
        if record["_attributed_service"] is None
    ]

    issues: list[dict[str, Any]] = []
    if duplicate_details:
        issues.append(
            {
                "kind": "exact_duplicates",
                "count": len(duplicate_details),
                "summary": "Field-for-field exact duplicates were counted once.",
                "handling": "The duplicate copies were removed from calculations; the source file remains unchanged.",
                "records": duplicate_details,
            }
        )
    if missing_latency:
        issues.append(
            {
                "kind": "missing_latency",
                "count": len(missing_latency),
                "summary": "Some p95_ms observations are missing.",
                "handling": "Null values remain null and are omitted from latency statistics. Coverage is reported separately.",
                "records": missing_latency,
            }
        )
    if negative_costs:
        issues.append(
            {
                "kind": "negative_cost",
                "count": len(negative_costs),
                "summary": "A reported cost is negative; its meaning cannot be established from this dataset.",
                "handling": "The signed value is preserved and included in reported-cost totals. It is not assumed to be a credit, refund, or error.",
                "records": negative_costs,
            }
        )
    if unattributed:
        issues.append(
            {
                "kind": "unattributed_service",
                "count": len(unattributed),
                "summary": "The source service identity does not exactly match a known service.",
                "handling": "Original values remain available in an Unattributed roll-up. These records are excluded from named-service summaries and deterioration detection.",
                "records": unattributed,
            }
        )
    if missing_service_days:
        issues.append(
            {
                "kind": "missing_service_observation",
                "count": len(missing_service_days),
                "summary": "An expected service-day observation is absent.",
                "handling": "No row is synthesized. In particular, web-gateway has no observation on 2026-10-19, the date with the quarantined Payments-API record.",
                "records": missing_service_days,
            }
        )
    if ordering_issues:
        issues.append(
            {
                "kind": "input_order",
                "count": len(ordering_issues),
                "summary": "The source is not fully chronological.",
                "handling": "Unique records are sorted by date for processing; the source file is unchanged.",
                "records": ordering_issues,
            }
        )

    dates = [record["_date"] for record in records]
    quality_report = {
        "raw_record_count": len(raw_records),
        "deduplicated_record_count": len(records),
        "exact_duplicate_count": len(duplicate_details),
        "service_attribution_excluded_count": len(unattributed),
        "record_excluded_entirely_count": 0,
        "missing_latency_count": len(missing_latency),
        "issue_count": sum(issue["count"] for issue in issues),
        "issues": issues,
    }
    return Dataset(
        records=records,
        services=EXPECTED_SERVICES,
        start_date=min(dates) if dates else None,
        end_date=max(dates) if dates else None,
        quality_report=quality_report,
    )


def load_dataset(path: str | Path) -> Dataset:
    """Load and prepare a JSON array from disk."""
    source = Path(path)
    with source.open("r", encoding="utf-8") as handle:
        raw_records = json.load(handle)
    if not isinstance(raw_records, list):
        raise ValueError("The usage data file must contain a JSON array.")
    return prepare_records(raw_records)


def filter_records(
    records: Iterable[dict[str, Any]],
    service: str | None = None,
    start_date: date | None = None,
    end_date: date | None = None,
    search: str | None = None,
) -> list[dict[str, Any]]:
    """Apply the same service, date, and free-text filters across API views."""
    needle = search.strip().casefold() if search else ""
    filtered = []
    for record in records:
        if service is not None and record["_attributed_service"] != service:
            continue
        if start_date is not None and record["_date"] < start_date:
            continue
        if end_date is not None and record["_date"] > end_date:
            continue
        if needle and needle not in f"{record['service']} {record['region']}".casefold():
            continue
        filtered.append(record)
    return filtered


def public_record(record: dict[str, Any]) -> dict[str, Any]:
    """Return source fields plus explicit attribution metadata for API clients."""
    result = {key: value for key, value in record.items() if not key.startswith("_")}
    result["attributed_service"] = record["_attributed_service"]
    result["attribution"] = "attributed" if record["_attributed_service"] is not None else "unattributed"
    return result


def summarize_metrics(records: Sequence[dict[str, Any]]) -> dict[str, Any]:
    requests = sum(record["requests"] for record in records) if records else None
    errors = sum(record["errors"] for record in records) if records else None
    latency_values = [record["p95_ms"] for record in records if record["p95_ms"] is not None]
    costs = math.fsum(float(record["cost_usd"]) for record in records)
    observed_dates = sorted({record["_date"] for record in records})
    return {
        "observation_count": len(records),
        "date_count": len(observed_dates),
        "requests": requests,
        "errors": errors,
        "error_rate_pct": (errors / requests * 100) if requests else None,
        "reported_cost_usd_signed": round(costs, 2) if records else None,
        "median_daily_p95_ms": float(median(latency_values)) if latency_values else None,
        "valid_latency_samples": len(latency_values),
        "latency_observations": len(records),
        "latency_coverage_pct": (len(latency_values) / len(records) * 100) if records else None,
    }


def _period_stats(records: Sequence[dict[str, Any]]) -> dict[str, Any]:
    stats = summarize_metrics(records)
    return {
        "observation_count": stats["observation_count"],
        "observation_coverage_pct": stats["observation_count"] / 7 * 100,
        "valid_latency_samples": stats["valid_latency_samples"],
        "latency_coverage_pct": stats["valid_latency_samples"] / 7 * 100,
        "requests": stats["requests"],
        "errors": stats["errors"],
        "error_rate_pct": stats["error_rate_pct"],
        "median_daily_p95_ms": stats["median_daily_p95_ms"],
    }


def compare_periods(
    records: Sequence[dict[str, Any]],
    anchor_date: date | None,
    thresholds: DeteriorationThresholds,
) -> dict[str, Any]:
    """Compare consecutive seven-calendar-day periods for one named service."""
    if anchor_date is None:
        return {"status": "insufficient_data", "reason": "No observations are available in the selected range."}

    current_start = anchor_date - timedelta(days=6)
    previous_start = anchor_date - timedelta(days=13)
    previous_end = anchor_date - timedelta(days=7)
    previous_rows = [row for row in records if previous_start <= row["_date"] <= previous_end]
    current_rows = [row for row in records if current_start <= row["_date"] <= anchor_date]
    previous = _period_stats(previous_rows)
    current = _period_stats(current_rows)
    minimum_observations = thresholds.min_observations_per_week
    minimum_latency = thresholds.min_latency_samples_per_week

    enough_history = all(
        period["observation_count"] >= minimum_observations
        and period["valid_latency_samples"] >= minimum_latency
        and period["requests"] is not None
        and period["requests"] > 0
        for period in (previous, current)
    )
    result: dict[str, Any] = {
        "anchor_date": anchor_date.isoformat(),
        "previous_period": {"start_date": previous_start.isoformat(), "end_date": previous_end.isoformat(), **previous},
        "current_period": {"start_date": current_start.isoformat(), "end_date": anchor_date.isoformat(), **current},
    }
    if not enough_history:
        result.update(
            {
                "status": "insufficient_data",
                "reason": (
                    f"Comparison needs at least {minimum_observations} observations and "
                    f"{minimum_latency} valid latency samples in each seven-day period."
                ),
                "error_rate_change_pp": None,
                "error_rate_change_pct": None,
                "latency_change_ms": None,
                "latency_change_pct": None,
                "deteriorating": False,
            }
        )
        return result

    previous_error = previous["error_rate_pct"]
    current_error = current["error_rate_pct"]
    previous_latency = previous["median_daily_p95_ms"]
    current_latency = current["median_daily_p95_ms"]
    error_delta_pp = current_error - previous_error
    error_change_pct = ((current_error - previous_error) / previous_error * 100) if previous_error > 0 else None
    latency_delta = current_latency - previous_latency
    latency_change_pct = ((current_latency - previous_latency) / previous_latency * 100) if previous_latency > 0 else None
    error_worsened = (
        current_error >= previous_error * thresholds.error_rate_multiplier
        and error_delta_pp >= thresholds.error_rate_increase_pp
    )
    latency_worsened = (
        latency_delta >= thresholds.latency_increase_ms
        and latency_change_pct is not None
        and latency_change_pct >= thresholds.latency_increase_percent
    )
    deteriorating = error_worsened and latency_worsened
    result.update(
        {
            "status": "deteriorating" if deteriorating else "no_simultaneous_deterioration",
            "reason": (
                "Both request-weighted error rate and median daily p95 increased beyond the configured demonstration thresholds."
                if deteriorating
                else "The configured simultaneous error-rate and latency thresholds were not both exceeded."
            ),
            "error_rate_change_pp": error_delta_pp,
            "error_rate_change_pct": error_change_pct,
            "latency_change_ms": latency_delta,
            "latency_change_pct": latency_change_pct,
            "deteriorating": deteriorating,
        }
    )
    return result


def summarize_dataset(
    records: Sequence[dict[str, Any]],
    service: str | None,
    start_date: date | None,
    end_date: date | None,
    search: str | None,
    thresholds: DeteriorationThresholds,
) -> dict[str, Any]:
    filtered = filter_records(records, service, start_date, end_date, search)
    anchor_date = max((row["_date"] for row in filtered), default=None)
    metrics = summarize_metrics(filtered)

    named_rows: dict[str, list[dict[str, Any]]] = defaultdict(list)
    unattributed_rows: list[dict[str, Any]] = []
    for row in filtered:
        attributed = row["_attributed_service"]
        if attributed is None:
            unattributed_rows.append(row)
        else:
            named_rows[attributed].append(row)

    service_summaries: list[dict[str, Any]] = []
    comparison_results: list[dict[str, Any]] = []
    for service_name in EXPECTED_SERVICES:
        service_records = named_rows.get(service_name, [])
        if not service_records:
            continue
        comparison = compare_periods(service_records, anchor_date, thresholds)
        service_summary = {
            "service": service_name,
            "region": service_records[0]["region"],
            **summarize_metrics(service_records),
            "week_over_week": comparison,
        }
        service_summaries.append(service_summary)
        if comparison.get("status") == "deteriorating":
            comparison_results.append({"service": service_name, **comparison})

    unattributed_summary = None
    if service is None and unattributed_rows:
        unattributed_summary = {
            "label": "Unattributed",
            "original_services": sorted({row["service"] for row in unattributed_rows}),
            **summarize_metrics(unattributed_rows),
        }

    trends: list[dict[str, Any]] = []
    if filtered:
        first_day = min(row["_date"] for row in filtered)
        last_day = max(row["_date"] for row in filtered)
        for day in (first_day + timedelta(days=offset) for offset in range((last_day - first_day).days + 1)):
            daily_rows = [row for row in filtered if row["_date"] == day]
            daily_metrics = summarize_metrics(daily_rows)
            trends.append(
                {
                    "date": day.isoformat(),
                    "requests": daily_metrics["requests"],
                    "errors": daily_metrics["errors"],
                    "error_rate_pct": daily_metrics["error_rate_pct"],
                    "median_daily_p95_ms": daily_metrics["median_daily_p95_ms"],
                    "valid_latency_samples": daily_metrics["valid_latency_samples"],
                    "latency_observations": daily_metrics["latency_observations"],
                }
            )

    if comparison_results:
        highest_priority = max(
            comparison_results,
            key=lambda item: (item["error_rate_change_pp"] or 0, item["latency_change_pct"] or 0),
        )
        attention_status = "alert"
        attention_message = (
            f"{highest_priority['service']} is deteriorating across both error rate and latency. "
            "Review recent deployments, dependency health, and workload changes; the data does not establish a root cause."
        )
    elif not service_summaries:
        highest_priority = None
        attention_status = "insufficient_data"
        attention_message = "No named-service observations are available for a comparison in this selection."
    elif all(item["week_over_week"].get("status") == "insufficient_data" for item in service_summaries):
        highest_priority = None
        attention_status = "insufficient_data"
        attention_message = "There is not enough history or latency coverage for a seven-day comparison in this selection."
    else:
        highest_priority = None
        attention_status = "clear"
        attention_message = "No named service exceeded both configured deterioration thresholds. Continue routine monitoring."

    return {
        "anchor_date": anchor_date.isoformat() if anchor_date else None,
        "metrics": metrics,
        "services": service_summaries,
        "unattributed": unattributed_summary,
        "daily_trends": trends,
        "deterioration": {
            "status": attention_status,
            "message": attention_message,
            "highest_priority": highest_priority,
            "signals": comparison_results,
            "thresholds": asdict(thresholds),
            "threshold_note": "Configurable demonstration heuristics; not production SLOs.",
        },
    }
