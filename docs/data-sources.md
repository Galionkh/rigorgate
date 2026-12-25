# Data Sources

RigorGate keeps providers modular because no free source is complete, equally timely, and suitable for every research layer.

| Source | Role | Credential | Important limitation |
|---|---|---|---|
| SEC EDGAR/XBRL | Official filings and company facts | None; descriptive user agent required | Automated cloud traffic may be throttled or blocked |
| Alpaca | Assets and historical market data | API key | Free feed coverage and consolidated-volume behavior vary by plan |
| FRED | Macro observations | API key | Macro series are revised and have publication lags |
| Alpha Vantage | Financial statement fallback | API key | Free request limits and coverage constraints |
| Financial Modeling Prep | Optional financial fallback | API key | Free endpoints and quotas may change |
| AssetFeed | Optional attention evidence (daily stock mention counts) | API key | Daily counts that can lag by about two days; attention is not direction or quality |

## Attention evidence

Set `ASSETFEED_API_KEY` to add `attention_evidence` to each candidate of a live scan. It is off otherwise, and the offline demo never uses it. It does not change scores, gates, or statuses.

- **Provenance:** one [AssetFeed](https://assetfeed.com/market-data/api?utm_source=github&utm_medium=pr&utm_campaign=integrations&utm_content=rigorgate) `get_chart_data` request per candidate, kind `mentions`, last 7 days by default. `ASSETFEED_DAYS` raises that to 14, 30, 90, 180 or 365 where the key includes it.
- **Refused requests:** a rejected key, a range the key does not include, or no requests left are named in `provider_warnings`, and no further requests are made in that run.
- **Comparison:** the latest weekday before discovery against the median of the earlier weekdays. `elevated` means at least 2x. Weekends are left out because stock mentions drop then. Market holidays are not detected.
- **Freshness:** `day` and `days_behind_discovery` show how old the count is. The discovery day and anything later are ignored.
- **Missing values:** a missing day is skipped, never read as zero. With fewer than 3 earlier weekdays the status is `not enough data`; a failed request is `unavailable` and listed in `provider_warnings`.
- **Look-ahead:** counts are read at scan time. They are not a point-in-time snapshot and should not be backfilled into older runs.

## Provider policy

1. Prefer authoritative primary sources for company claims.
2. Validate payload content, not only response status.
3. Record the source and retrieval time for every material input.
4. Expose fallback use and missing coverage in the report.
5. Cache responsibly and honor provider terms and rate limits.
6. Never ship credentials, copied proprietary datasets, or data that cannot be redistributed.

## SEC user agent

SEC requests must identify the application and include a monitored contact address. Set a descriptive value such as:

```bash
export SEC_USER_AGENT="RigorGate Research your-email@example.com"
```

Do not copy the placeholder unchanged. Review the SEC fair-access guidance before running large jobs.

## Free versus professional coverage

Free sources are useful for reproducible discovery, but fragmented coverage changes what the engine can prove. A missing field should lower data quality or block advancement; it should not be converted into a favorable assumption. Users who add licensed data remain responsible for its terms and must keep redistributable fixtures separate from proprietary payloads.
