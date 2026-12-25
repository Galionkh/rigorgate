from __future__ import annotations

import copy
import http.client
import json
import os
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from rigorgate.attention import (
    AssetFeedProvider,
    attach_attention,
    attention_from_series,
    attention_markdown,
)
from rigorgate.http import ProviderError
from rigorgate.providers import Credentials

FIXTURE = json.loads(
    (Path(__file__).parent / "fixtures" / "assetfeed_mentions.json").read_text(encoding="utf-8")
)
DISCOVERY = datetime(2026, 12, 23, 12, 0, tzinfo=timezone.utc)


def series(*values: int | None, start: date = date(2026, 12, 15)) -> list[tuple[date, int | None]]:
    return [(start + timedelta(days=offset), value) for offset, value in enumerate(values)]


def payload_for(symbol: str) -> dict:
    payload = copy.deepcopy(FIXTURE)
    payload["data"]["asset"]["identifier"] = symbol
    return payload


class AttentionReadingTests(unittest.TestCase):
    def test_latest_weekday_is_compared_with_earlier_weekdays(self) -> None:
        reading = attention_from_series(series(110, 90, 100, 100, 30, 25, 340), DISCOVERY)
        self.assertEqual(reading["status"], "elevated")
        self.assertEqual(reading["day"], "2026-12-21")
        self.assertEqual(reading["mentions"], 340)
        self.assertEqual(reading["weekday_median"], 100.0)
        self.assertEqual(reading["ratio"], 3.4)
        self.assertEqual(reading["weekdays_compared"], 4)
        self.assertEqual(reading["days_behind_discovery"], 2)

    def test_weekends_never_create_or_hide_a_spike(self) -> None:
        # One ordinary week, repeated so the window can end on any day.
        usual = {0: 100, 1: 100, 2: 100, 3: 100, 4: 100, 5: 20, 6: 20}
        for shift in range(7):
            days = [date(2026, 12, 7) + timedelta(days=shift + i) for i in range(7)]
            reading = attention_from_series(
                [(day, usual[day.weekday()]) for day in days],
                datetime.combine(days[-1] + timedelta(days=2), datetime.min.time(), timezone.utc),
            )
            self.assertEqual(reading["status"], "usual", days[-1])
            self.assertEqual(reading["ratio"], 1.0, days[-1])
            self.assertLess(date.fromisoformat(reading["day"]).weekday(), 5)

    def test_discovery_day_and_later_are_not_used(self) -> None:
        points = series(100, 100, 100, 100, 20, 20, 100, 100, 900)
        reading = attention_from_series(points, DISCOVERY)
        self.assertEqual(reading["day"], "2026-12-22")
        self.assertEqual(reading["status"], "usual")

    def test_null_days_are_skipped_not_counted_as_zero(self) -> None:
        reading = attention_from_series(series(100, None, 100, 100, 20, 20, None), DISCOVERY)
        self.assertEqual(reading["day"], "2026-12-18")
        self.assertEqual(reading["weekdays_compared"], 2)
        self.assertEqual(reading["status"], "not enough data")
        self.assertIsNone(reading["ratio"])

    def test_no_counts_and_zero_baseline_stay_unjudged(self) -> None:
        empty = attention_from_series([], DISCOVERY)
        self.assertEqual(empty["status"], "not enough data")
        self.assertIsNone(empty["mentions"])
        zeros = attention_from_series(series(0, 0, 0, 0, 0, 0, 12), DISCOVERY)
        self.assertEqual(zeros["status"], "not enough data")
        self.assertIsNone(zeros["ratio"])


class AssetFeedProviderTests(unittest.TestCase):
    def test_requests_seven_days_with_the_key_in_a_header(self) -> None:
        with patch("rigorgate.attention.get_json", return_value=FIXTURE) as mocked:
            evidence = AssetFeedProvider("test-key").attention("DEMO", DISCOVERY)
        args, kwargs = mocked.call_args
        self.assertEqual(args[0], "https://api.assetfeed.com/api/v2/get_chart_data")
        self.assertEqual(
            kwargs["params"],
            {"class": "stock", "identifier": "DEMO", "kind": "mentions", "days": 7},
        )
        self.assertEqual(kwargs["headers"], {"Authorization": "Bearer test-key"})
        self.assertEqual(evidence["provider"], "AssetFeed")
        self.assertEqual(
            evidence["source_url"],
            "https://assetfeed.com/market-data/api"
            "?utm_source=github&utm_medium=pr"
            "&utm_campaign=integrations&utm_content=rigorgate",
        )
        self.assertEqual(evidence["discovery_time_utc"], DISCOVERY.isoformat())
        self.assertEqual(evidence["status"], "elevated")

    def test_days_can_be_raised_through_the_environment(self) -> None:
        for raw, expected in (("", 7), ("30", 30), ("365", 365)):
            with patch.dict(os.environ, {"ASSETFEED_DAYS": raw}), patch(
                "rigorgate.attention.get_json", return_value=FIXTURE
            ) as mocked:
                AssetFeedProvider("test-key").attention("DEMO", DISCOVERY)
            self.assertEqual(mocked.call_args.kwargs["params"]["days"], expected)

    def test_unsupported_days_value_is_reported_without_a_request(self) -> None:
        for raw in ("10", "week"):
            with patch.dict(os.environ, {"ASSETFEED_DAYS": raw}), patch(
                "rigorgate.attention.get_json"
            ) as mocked:
                with self.assertRaisesRegex(ProviderError, "ASSETFEED_DAYS must be one of"):
                    AssetFeedProvider("test-key").attention("DEMO", DISCOVERY)
            mocked.assert_not_called()

    def test_refused_requests_say_what_to_do(self) -> None:
        cases = [
            (401, "invalid_api_key", "this key was not accepted, check ASSETFEED_API_KEY"),
            (403, "tier_restricted", "set ASSETFEED_DAYS to 7 or fewer"),
            (403, "account_blocked", "this request was refused for this key"),
            (429, "credits_exhausted", "this key has no requests left for now"),
            (429, "insufficient_credits", "this key has no requests left for now"),
            (429, "rate_limited", "this key has no requests left for now"),
            (429, "too_many_invalid_keys", "this key was not accepted"),
        ]
        for status, code, expected in cases:
            body = json.dumps({"success": False, "error": {"code": code, "message": "x"}}, separators=(",", ":"))
            if code == "account_blocked":
                body = '{"error":"account_blocked"}'
            raw = ProviderError(f"Request failed for url: HTTP {status} from url: {body}")
            with patch("rigorgate.attention.get_json", side_effect=raw):
                with self.assertRaises(ProviderError) as caught:
                    AssetFeedProvider("test-key").daily_mentions("DEMO")
            self.assertIn(expected, str(caught.exception), code)
            self.assertIn(f"HTTP {status}", str(caught.exception))

    def test_malformed_payloads_raise_provider_error(self) -> None:
        wrong_symbol = payload_for("OTHER")
        bad_value = payload_for("DEMO")
        bad_value["data"]["series"][0]["value"] = "many"
        bad_date = payload_for("DEMO")
        bad_date["data"]["series"][0]["date"] = "yesterday"
        for payload in ({"success": False}, {"success": True, "data": {}}, wrong_symbol, bad_value, bad_date):
            with self.subTest(payload=str(payload)[:60]):
                with patch("rigorgate.attention.get_json", return_value=payload):
                    with self.assertRaises(ProviderError):
                        AssetFeedProvider("test-key").attention("DEMO", DISCOVERY)


class BrokenReplyTests(unittest.TestCase):
    def test_a_cut_off_reply_does_not_stop_the_scan(self) -> None:
        errors = (
            http.client.IncompleteRead(b"{"),
            ConnectionResetError("reset by peer"),
            UnicodeDecodeError("utf-8", bytes([0xD0]), 0, 1, "unexpected end of data"),
        )
        for error in errors:
            with self.subTest(error=type(error).__name__):
                candidates = [{"symbol": "AAA"}, {"symbol": "DEMO"}]
                warnings: list[str] = []
                with patch("urllib.request.urlopen") as opened:
                    opened.return_value.__enter__.return_value.read.side_effect = [
                        error,
                        json.dumps(FIXTURE).encode(),
                    ]
                    attach_attention(AssetFeedProvider("test-key"), candidates, DISCOVERY, warnings)
                self.assertEqual(candidates[0]["attention_evidence"]["status"], "unavailable")
                self.assertEqual(candidates[1]["attention_evidence"]["status"], "elevated")
                self.assertEqual(len(warnings), 1)

    def test_impossible_counts_are_refused(self) -> None:
        for value in (float("inf"), float("nan"), 10**400, -1):
            with self.subTest(value=str(value)[:12]):
                payload = payload_for("DEMO")
                for row in payload["data"]["series"]:
                    row["value"] = value
                with patch("rigorgate.attention.get_json", return_value=payload):
                    with self.assertRaises(ProviderError):
                        AssetFeedProvider("test-key").attention("DEMO", DISCOVERY)


class AttachAttentionTests(unittest.TestCase):
    def test_evidence_is_added_without_touching_scores(self) -> None:
        candidates = [{"symbol": "DEMO", "composite_screen_score": 61.5}]
        warnings: list[str] = []
        with patch("rigorgate.attention.get_json", return_value=FIXTURE):
            attach_attention(AssetFeedProvider("test-key"), candidates, DISCOVERY, warnings)
        self.assertEqual(candidates[0]["composite_screen_score"], 61.5)
        self.assertEqual(candidates[0]["attention_evidence"]["status"], "elevated")
        self.assertEqual(warnings, [])

    def test_failure_stays_visible_and_other_symbols_continue(self) -> None:
        candidates = [{"symbol": "AAA"}, {"symbol": "DEMO"}]
        warnings: list[str] = []
        responses = [ProviderError("HTTP 422 from the API"), FIXTURE]
        with patch("rigorgate.attention.get_json", side_effect=responses):
            attach_attention(AssetFeedProvider("test-key"), candidates, DISCOVERY, warnings)
        self.assertEqual(candidates[0]["attention_evidence"]["status"], "unavailable")
        self.assertEqual(candidates[1]["attention_evidence"]["status"], "elevated")
        self.assertEqual(warnings, ["AAA: AssetFeed attention unavailable: HTTP 422 from the API"])

    def test_refused_key_or_rate_limit_stops_further_calls(self) -> None:
        for code in (401, 403, 429):
            candidates = [{"symbol": "AAA"}, {"symbol": "BBB"}]
            warnings: list[str] = []
            error = ProviderError(f"Request failed: HTTP {code} from the API")
            with patch("rigorgate.attention.get_json", side_effect=error) as mocked:
                attach_attention(AssetFeedProvider("test-key"), candidates, DISCOVERY, warnings)
            self.assertEqual(mocked.call_count, 1)
            self.assertEqual(candidates[1]["attention_evidence"]["status"], "unavailable")

    def test_without_a_provider_candidates_are_unchanged(self) -> None:
        candidates = [{"symbol": "DEMO"}]
        attach_attention(None, candidates, DISCOVERY, [])
        self.assertEqual(candidates, [{"symbol": "DEMO"}])


class ReportTests(unittest.TestCase):
    def test_markdown_lists_readings_only_when_present(self) -> None:
        self.assertEqual(attention_markdown([{"symbol": "DEMO"}]), [])
        candidates = [{"symbol": "DEMO"}]
        with patch("rigorgate.attention.get_json", return_value=FIXTURE):
            attach_attention(AssetFeedProvider("test-key"), candidates, DISCOVERY, [])
        text = "\n".join(attention_markdown(candidates))
        self.assertIn(
            "- DEMO: elevated: 340 mentions on 2026-12-21, 3.4x the median of 4 earlier weekdays", text
        )


class CredentialsTests(unittest.TestCase):
    def test_assetfeed_key_is_optional(self) -> None:
        required = {"APCA_API_KEY_ID": "a", "APCA_API_SECRET_KEY": "b"}
        with patch.dict(os.environ, required, clear=True):
            self.assertIsNone(Credentials.from_environment().assetfeed_key)
        with patch.dict(os.environ, {**required, "ASSETFEED_API_KEY": "test-key"}, clear=True):
            self.assertEqual(Credentials.from_environment().assetfeed_key, "test-key")


if __name__ == "__main__":
    unittest.main()
