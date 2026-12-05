# Internal Market Data API v1

The ledger FastAPI service calls these endpoints over the private Docker network. Every endpoint requires `Authorization: Bearer <shared-secret>`. A missing, empty, malformed, or incorrect token returns HTTP 401. The public React application continues to call the ledger API and must never receive this token.

All request and response bodies are UTF-8 JSON. Dates use `YYYY-MM-DD`. Timestamps use RFC 3339 with an explicit UTC offset. A provider timestamp without an offset is interpreted as `Asia/Shanghai` during normalization. Monetary and price values in the canonical payload are decimal strings. Clients may derive floating-point convenience fields for display, but must retain the decimal strings and record ID as calculation evidence.

## `POST /internal/v1/quotes/batch`

Request fields:

```json
{
  "codes": ["sh600036", "600000.SH"],
  "scope": "portfolio",
  "universe_codes": ["sh600036", "sh600000"]
}
```

`codes` is required and accepts up to 500 stock identifiers. `scope` is optional and accepts `portfolio` or `watchlist`. When `scope` is present, `universe_codes` supplies the complete deduplicated collection universe for that scope. The service stores normalized asset codes only, without account or user identifiers. The response includes one item per normalized requested code. Alias forms that normalize to the same code are deduplicated.

Response envelope:

```json
{
  "contract_version": "1",
  "items": {
    "sh600036": {
      "status": "recent",
      "quote": {
        "record_id": "stock:sh600036:realtime_quote:2026-12-01:...",
        "canonical": {
          "asset": {"market": "sh", "code": "600036", "type": "stock"},
          "quote": {"price": "12.3400", "prev_close": "12.0000", "currency": "CNY", "price_basis": "raw", "data_type": "realtime_quote"},
          "dates": {"quote_time": "2026-12-01T10:00:00+08:00", "trading_date": "2026-12-01", "collected_at": "2026-12-01T02:00:01+00:00"},
          "source": "provider-name"
        },
        "integrity": {"complete": true, "missing_fields": [], "freshness": "recent", "calendar": "CN_equity_SSE_2026"}
      }
    }
  },
  "refresh_job_id": null,
  "refresh_unavailable": false
}
```

`status` is one of `recent`, `expired`, `unverified`, `incomplete`, `missing`, or `invalid`. `recent` and `expired` are based on the quote timestamp, trading date, and configured exchange calendar, never on collection time alone. `unverified` means the service cannot establish freshness, including when its calendar does not cover the requested trading date. A missing item has `quote_status: missing`, null source and timestamps, and an integrity object listing the absent quote. A genuine numeric zero is retained as the decimal string `"0"` and is not a missing value. `expired` quotes are returned with their original dates and source for diagnosis, with `quote_status: stale`.

Stock canonical records identify market, code, asset type, price, previous close, currency, raw or adjusted price basis, quote timestamp, trading date, collection timestamp, source, integrity and immutable record ID. Only records matching the requested code, CNY currency and the stored price basis are eligible for in-place provider updates. A quote from an older trading date or timestamp cannot replace a newer quote.

## `POST /internal/v1/fund-navs/batch`

Request fields:

```json
{
  "codes": ["000001", "000002"],
  "nav_date": "2026-11-30",
  "scope": "portfolio",
  "universe_codes": ["000001", "000002"]
}
```

`codes` is required and accepts up to 500 fund identifiers. `nav_date` is optional. With a date, the service looks up that exact official NAV date. Without a date, it returns the latest stored official NAV while marking its freshness `unverified` because the caller has not supplied the valuation date against which freshness can be checked. The collector stores official NAV and intraday estimate as separate data types. This batch endpoint returns official NAV only. It never substitutes an intraday estimate for an official NAV.

Each item has `status` and `nav`. Status is `available` only when an exact-date request returns a complete official NAV. For a latest request, a complete row has `unverified` status. `incomplete`, `missing`, and `invalid` have the same explicit meaning as in the quote endpoint. NAV records expose `record_id`, source, unit NAV, previous NAV and its date, NAV date, collection timestamp, `data_type: official_nav`, and integrity information. Different requested NAV dates remain separate records and must remain separate in calculations.

## `POST /internal/v1/refresh`

Request:

```json
{"kind": "fund_navs", "codes": ["000001"], "nav_date": "2026-11-30"}
```

`kind` is `quotes` or `fund_navs`. `codes` must contain at least one and at most 500 valid identifiers. `nav_date` is optional and only valid for `fund_navs`. A successful enqueue returns HTTP 202 with `contract_version`, `task_id`, and `status: accepted`. It does not wait for a provider. Requests are deduplicated by kind, code, and date. A queue failure returns HTTP 503. Invalid input returns HTTP 422.

Batch endpoints return cached or persisted history immediately and enqueue deduplicated refresh work for missing, expired, unverified, or incomplete results. `refresh_job_id` is null when no work was needed. `refresh_unavailable: true` indicates a refresh was needed but the queue could not accept it. Callers must preserve the returned status and evidence and must not silently fill a missing row from a different date, currency, price basis, or NAV data type.

## Errors and compatibility

HTTP 401 indicates failed internal authentication. HTTP 422 indicates invalid request shape, date, scope, or refresh kind. HTTP 503 indicates the explicit refresh endpoint could not enqueue work. An unavailable HTTP service is a client-side transport failure and must be represented as `unavailable` by the ledger adapter, never as a successful legacy fallback in service mode. Unknown `contract_version` is rejected by clients. Additive response fields are compatible within version 1. Changes to normalization, status meanings, required canonical fields, or date semantics require a new contract version.
