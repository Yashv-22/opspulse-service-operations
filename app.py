"""FastAPI application and API routes for the OpsPulse dashboard."""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from data_processing import (
    EXPECTED_SERVICES,
    DeteriorationThresholds,
    filter_records,
    load_dataset,
    public_record,
    summarize_dataset,
)


BASE_DIR = Path(__file__).resolve().parent
DEFAULT_DATA_PATH = BASE_DIR / "service-usage.json"


def create_app(
    data_path: str | Path = DEFAULT_DATA_PATH,
    thresholds: DeteriorationThresholds | None = None,
) -> FastAPI:
    dataset = load_dataset(data_path)
    configured_thresholds = thresholds or DeteriorationThresholds.from_environment()
    application = FastAPI(
        title="OpsPulse",
        description="Historical service operations intelligence from daily usage aggregates.",
        version="1.0.0",
    )
    application.state.dataset = dataset
    application.state.thresholds = configured_thresholds
    application.mount("/static", StaticFiles(directory=BASE_DIR / "static"), name="static")

    def validate_filters(
        service: str | None,
        start_date: date | None,
        end_date: date | None,
    ) -> None:
        if service is not None and service not in EXPECTED_SERVICES:
            raise HTTPException(status_code=422, detail=f"Unsupported service: {service}")
        if start_date and end_date and start_date > end_date:
            raise HTTPException(status_code=422, detail="start_date must be on or before end_date.")

    @application.get("/", include_in_schema=False)
    def dashboard() -> FileResponse:
        return FileResponse(BASE_DIR / "static" / "index.html")

    @application.get("/api/services")
    def get_services() -> dict[str, Any]:
        regions = {
            service: sorted(
                {
                    record["region"]
                    for record in dataset.records
                    if record["_attributed_service"] == service
                }
            )
            for service in EXPECTED_SERVICES
        }
        return {
            "services": list(dataset.services),
            "regions": regions,
            "start_date": dataset.start_date.isoformat() if dataset.start_date else None,
            "end_date": dataset.end_date.isoformat() if dataset.end_date else None,
            "is_live": False,
        }

    @application.get("/api/usage")
    def get_usage(
        service: str | None = None,
        start_date: date | None = None,
        end_date: date | None = None,
        search: str | None = Query(default=None, max_length=100),
    ) -> dict[str, Any]:
        validate_filters(service, start_date, end_date)
        records = filter_records(dataset.records, service, start_date, end_date, search)
        return {"count": len(records), "records": [public_record(record) for record in records]}

    @application.get("/api/summary")
    def get_summary(
        service: str | None = None,
        start_date: date | None = None,
        end_date: date | None = None,
        search: str | None = Query(default=None, max_length=100),
    ) -> dict[str, Any]:
        validate_filters(service, start_date, end_date)
        result = summarize_dataset(
            dataset.records,
            service=service,
            start_date=start_date,
            end_date=end_date,
            search=search,
            thresholds=configured_thresholds,
        )
        result["filters"] = {
            "service": service,
            "start_date": start_date.isoformat() if start_date else None,
            "end_date": end_date.isoformat() if end_date else None,
            "search": search.strip() if search and search.strip() else None,
        }
        return result

    @application.get("/api/data-quality")
    def get_data_quality() -> dict[str, Any]:
        return {
            "start_date": dataset.start_date.isoformat() if dataset.start_date else None,
            "end_date": dataset.end_date.isoformat() if dataset.end_date else None,
            "excluded_from_service_attribution": dataset.quality_report["service_attribution_excluded_count"],
            "excluded_entirely": dataset.quality_report["record_excluded_entirely_count"],
            **dataset.quality_report,
        }

    return application


app = create_app()
