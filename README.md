# OpsPulse

OpsPulse is a small, read-only service operations dashboard for reviewing 30 days of historical daily usage data. It gives an operations lead a quick view of request volume, request-weighted errors, signed reported cost, service latency summaries, and deterministic deterioration signals. It is a take-home demonstration, not a live monitoring platform.

## Run the application

With Docker installed, start the full application from the project directory:

```sh
docker compose up --build
```

Open <http://localhost:8000>. Stop it with `Ctrl+C`; use `docker compose down` to remove the container.

For local Python development, use Python 3.10 or newer:

```powershell
py -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements.txt
.\.venv\Scripts\python -m uvicorn app:app --reload
```

On macOS or Linux, replace `py` with `python3` and use `.venv/bin/python` for the commands after creating the environment. The interactive API documentation is available at <http://localhost:8000/docs>.

## Run the tests

```sh
py -m pytest -q
```

On macOS or Linux, use `python3 -m pytest -q`. The tests cover processing and calculation rules with synthetic records, and exercise the API against the supplied dataset.

## Architecture

- `data_processing.py` loads, validates, deduplicates, attributes, filters, and summarizes observations.
- `app.py` serves the static dashboard and the JSON API from one FastAPI application.
- `static/` contains the HTML, responsive CSS, and vanilla JavaScript. Charts use native SVG; no external chart service or CDN is required.
- `tests/` contains isolated data-processing tests and API integration tests.
- `service-usage.json` is the original supplied dataset. Processing never writes to it.

### API

- `GET /api/services` returns the eight known service names and the source reporting period.
- `GET /api/usage` returns filtered observations, including attribution metadata.
- `GET /api/summary` returns selected-period metrics, service summaries, daily chart data, coverage, and deterioration signals.
- `GET /api/data-quality` returns issue counts, affected observations, and the applied handling policy.

Usage and summary accept `service`, `start_date`, `end_date`, and `search`. Dates use `YYYY-MM-DD`; invalid ranges and unsupported service names return HTTP 422. Search matches service and region names. The default dashboard selection uses the full reporting period and all services.

## Metric definitions

- **Total requests:** sum of requests in the selected, deduplicated observations. All-services totals include the unattributed observation; a named-service selection does not.
- **Request-weighted error rate:** `sum(errors) / sum(requests) * 100`. The API returns an unavailable value when there are no observations or the request denominator is zero.
- **Reported cost (signed):** sum of the original `cost_usd` values, including negative amounts. It is not presented as confirmed expenditure.
- **Median daily p95:** the median of available daily `p95_ms` observations over the selected window. The sample count and coverage are returned alongside it. This is not the true overall request-level p95: the dataset has daily aggregates, not individual request latency distributions.
- **Latency trend:** on each date, the median of available service-level daily p95 values in the selection. It is labeled as a median of reported daily p95 values and does not combine request-level distributions. Missing latency remains null and appears as a gap.
- **Daily error trend:** daily errors divided by daily requests, weighted by request volume across the selected observations.

Unavailable calculations are represented as `null` in the API and displayed as “Unavailable” in the dashboard rather than as zero.

## Data-quality decisions

The source contains 241 rows. One exact duplicate is removed from calculations, leaving 240 unique observations across October 1–30, 2026. The source file remains unchanged, and processed observations are sorted chronologically.

- Two missing `p95_ms` values (media-resize on October 5 and auth-api on October 15) remain null. They are excluded only from latency calculations; coverage reports the valid sample count.
- The October 9 search cost of **−$130.28** remains negative and is included in the signed reported-cost total. Its meaning is unknown; OpsPulse does not assume it is a credit, refund, or incorrect entry. It is called out separately in the data-quality section so its effect is visible.
- The October 19 service name `Payments-API` is not an exact match for the known `payments-api` identity. The row is retained with its original values and shown as **Unattributed**. Its requests, errors, and cost contribute to all-services totals, while named-service metrics and deterioration checks exclude it. Therefore, named-service totals plus the Unattributed row reconcile with global totals.
- On October 19, the expected web-gateway observation is absent. The ambiguous row resembles web-gateway activity, but the dataset cannot prove that attribution. Automatically normalizing the spelling or relabeling the row could assign the same requests, errors, latency, and cost to the wrong service, so OpsPulse makes no such inference.
- The source has one date-order inversion around October 25–26. Analysis sorts records without rewriting the source.
- No unique record is excluded entirely for invalid fields. The duplicate copy is separately counted as an exact duplicate; the ambiguous record is excluded from service attribution only.

## Deterioration methodology

For each named service, OpsPulse compares the latest seven calendar days with the preceding seven days, anchored to the latest observed date in the selected range. Each period needs at least five observations, five valid latency samples, and a non-zero request denominator. Coverage and both periods’ values are returned by the API.

A service is flagged when **both** conditions hold:

1. Request-weighted error rate is at least 1.5 times the previous rate and rises by at least 0.5 percentage points.
2. Median daily p95 is at least 50% higher and rises by at least 100 ms.

These are configurable demonstration heuristics, not production SLOs. Configure them with `OPSPULSE_MIN_OBSERVATIONS_PER_WEEK`, `OPSPULSE_MIN_LATENCY_SAMPLES_PER_WEEK`, `OPSPULSE_ERROR_INCREASE_PP`, `OPSPULSE_ERROR_MULTIPLIER`, `OPSPULSE_LATENCY_INCREASE_PERCENT`, and `OPSPULSE_LATENCY_INCREASE_MS`. The dashboard shows previous and current values, percent changes, and percentage-point error changes. An alert suggests investigation areas; it does not claim a root cause.

## Known limitations

- The dataset covers one month and is static; there is no live ingestion, alert delivery, or authentication.
- Daily aggregate p95 values cannot be combined into an overall request-level p95 or used to inspect within-day latency distributions.
- The Payments-API attribution and negative cost meaning remain unresolved in the source data.
- The alert thresholds are illustrative and should be reviewed against service-specific operating expectations before production use.

## One useful next improvement

Connect a versioned daily export with stable service IDs and latency histograms or request-level samples. That would resolve uncertain attribution through an authoritative mapping and support defensible request-level latency analysis.
