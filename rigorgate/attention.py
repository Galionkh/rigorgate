"""Optional attention evidence from AssetFeed daily mention counts.

The reading answers one question: were posts about a stock unusually frequent
before discovery time? It is recorded next to a candidate and never changes a
score, a gate, or a status.

Stock mentions fall sharply on weekends, so only weekdays are compared with
each other. A missing count stays missing and is never read as zero.
"""

from __future__ import annotations

import os
import re
from datetime import date, datetime, timezone
from http.client import HTTPException
from statistics import median
from typing import Any

from .http import ProviderError, get_json

ASSETFEED_URL = "https://api.assetfeed.com/api/v2/get_chart_data"
ASSETFEED_DOCS_URL = (
    "https://assetfeed.com/market-data/api"
    "?utm_source=github&utm_medium=pr"
    "&utm_campaign=integrations&utm_content=rigorgate"
)
DEFAULT_DAYS = 7
ALLOWED_DAYS = (3, 7, 14, 30, 90, 180, 365)
MIN_EARLIER_WEEKDAYS = 3
ELEVATED_RATIO = 2.0
MAX_COUNT = 10**12


def attention_from_series(
    points: list[tuple[date, float | None]], discovery_time: datetime
) -> dict[str, Any]:
    """Compare the latest weekday before discovery with the earlier weekdays."""
    discovery_day = discovery_time.astimezone(timezone.utc).date()
    weekdays = sorted(
        (day, value)
        for day, value in points
        if value is not None and day < discovery_day and day.weekday() < 5
    )
    reading: dict[str, Any] = {
        "status": "not enough data",
        "day": None,
        "mentions": None,
        "weekday_median": None,
        "ratio": None,
        "weekdays_compared": 0,
        "days_behind_discovery": None,
    }
    if not weekdays:
        return reading
    latest_day, latest = weekdays[-1]
    earlier = [value for _, value in weekdays[:-1]]
    reading.update(
        day=latest_day.isoformat(),
        mentions=latest,
        weekdays_compared=len(earlier),
        days_behind_discovery=(discovery_day - latest_day).days,
    )
    if len(earlier) < MIN_EARLIER_WEEKDAYS:
        return reading
    usual = float(median(earlier))
    if usual <= 0:
        return reading
    ratio = latest / usual
    reading.update(
        status="elevated" if ratio >= ELEVATED_RATIO else "usual",
        weekday_median=usual,
        ratio=round(ratio, 2),
    )
    return reading


def history_days() -> int:
    """Days of history to request: ASSETFEED_DAYS, or 7 when it is not set."""
    raw = os.getenv("ASSETFEED_DAYS", "").strip()
    if not raw:
        return DEFAULT_DAYS
    if raw.isdigit() and int(raw) in ALLOWED_DAYS:
        return int(raw)
    raise ProviderError(f"AssetFeed: ASSETFEED_DAYS must be one of {', '.join(map(str, ALLOWED_DAYS))}")


def refusal_message(error: str) -> str | None:
    """Turn a refused request into a short explanation, or None for other failures."""
    match = re.search(r"HTTP (401|403|429) ", error)
    if not match:
        return None
    status = match.group(1)
    if status == "401" or "too_many_invalid_keys" in error:
        text = "this key was not accepted, check ASSETFEED_API_KEY"
    elif "tier_restricted" in error:
        text = "this key does not include that many days, set ASSETFEED_DAYS to 7 or fewer"
    elif status == "403":
        text = "this request was refused for this key"
    else:
        text = "this key has no requests left for now"
    return f"AssetFeed: {text} (HTTP {status})"


class AssetFeedProvider:
    """Daily mention counts for one US stock from the AssetFeed API."""

    def __init__(self, api_key: str) -> None:
        self.api_key = api_key

    def daily_mentions(self, symbol: str) -> list[tuple[date, float | None]]:
        days = history_days()
        try:
            payload = get_json(
                ASSETFEED_URL,
                params={"class": "stock", "identifier": symbol, "kind": "mentions", "days": days},
                headers={"Authorization": f"Bearer {self.api_key}"},
            )
        except ProviderError as exc:
            message = refusal_message(str(exc))
            if message is None:
                raise
            raise ProviderError(message) from exc
        except (OSError, HTTPException, ValueError) as exc:
            # A connection lost while the body is read gets past get_json; keep it to this symbol.
            raise ProviderError(f"AssetFeed reply could not be read: {type(exc).__name__}") from exc
        data = payload.get("data") if isinstance(payload, dict) and payload.get("success") is True else None
        if not isinstance(data, dict) or not isinstance(data.get("series"), list):
            raise ProviderError("AssetFeed returned no mention series")
        asset = data.get("asset")
        returned = str(asset.get("identifier") or "") if isinstance(asset, dict) else ""
        if data.get("kind") != "mentions" or returned.upper() != symbol.upper():
            raise ProviderError("AssetFeed returned a series for a different request")

        points: list[tuple[date, float | None]] = []
        for row in data["series"]:
            try:
                day = date.fromisoformat(row["date"])
                value = row["value"]
            except (KeyError, TypeError, ValueError) as exc:
                raise ProviderError("AssetFeed returned a malformed series point") from exc
            if value is not None and (
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not 0 <= value <= MAX_COUNT  # also refuses NaN and infinity
            ):
                raise ProviderError("AssetFeed returned a malformed mention count")
            points.append((day, value))
        return points

    def attention(self, symbol: str, discovery_time: datetime) -> dict[str, Any]:
        return {
            "provider": "AssetFeed",
            "source_url": ASSETFEED_DOCS_URL,
            "discovery_time_utc": discovery_time.isoformat(),
            **attention_from_series(self.daily_mentions(symbol), discovery_time),
        }


def attach_attention(
    provider: AssetFeedProvider | None,
    candidates: list[dict[str, Any]],
    discovery_time: datetime,
    warnings: list[str],
) -> None:
    """Add `attention_evidence` to each candidate; do nothing without a provider."""
    if provider is None:
        return
    refused: str | None = None
    for candidate in candidates:
        symbol = str(candidate["symbol"])
        reason = refused
        if reason is None:
            try:
                candidate["attention_evidence"] = provider.attention(symbol, discovery_time)
                continue
            except ProviderError as exc:
                reason = str(exc)
                warnings.append(f"{symbol}: AssetFeed attention unavailable: {reason}")
                # A refused key or an exhausted limit will not recover within this run.
                if any(f"HTTP {code}" in reason for code in (401, 403, 429)):
                    refused = reason
        candidate["attention_evidence"] = {
            "provider": "AssetFeed",
            "status": "unavailable",
            "reason": reason,
        }


def attention_markdown(candidates: list[dict[str, Any]]) -> list[str]:
    """Report lines for candidates that carry attention evidence."""
    lines: list[str] = []
    for candidate in candidates:
        evidence = candidate.get("attention_evidence")
        if not evidence:
            continue
        if evidence["status"] == "unavailable":
            text = "unavailable"
        elif evidence["ratio"] is None:
            text = "not enough data"
        else:
            text = (
                f"{evidence['status']}: {evidence['mentions']} mentions on {evidence['day']}, "
                f"{evidence['ratio']}x the median of {evidence['weekdays_compared']} earlier weekdays"
            )
        lines.append(f"- {candidate['symbol']}: {text}")
    if not lines:
        return []
    return [
        "",
        "## Attention before discovery",
        "",
        "AssetFeed daily mention counts, weekdays only. Context for review, not part of any score.",
        "",
        *lines,
    ]
