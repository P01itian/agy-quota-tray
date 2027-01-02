from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from datetime import datetime, timedelta, timezone

from config import AppConfig, load_config, save_config
from history_store import (
    DayUsageRecord,
    build_merged_daily_history,
    compute_history_summary,
    record_quota_delta,
)
from history_view import level_for_value
from notifier import AlertEngine
from quota_provider import QuotaItem, QuotaSnapshot, parse_usage_json, parse_usage_text
from tray_app import create_tray_icon_image
from usage_attribution import FamilyAttributionTracker


class TestQuotaParser(unittest.TestCase):
    def test_parse_json_remaining_percent(self) -> None:
        raw = json.dumps(
            {
                "plan": "Google AI Pro",
                "quotas": [
                    {
                        "modelGroup": "Gemini Pro / Neon",
                        "window": "5-hour",
                        "remainingPercent": 15,
                        "resetTime": "2h 10m",
                    },
                    {
                        "modelGroup": "Claude / GPT",
                        "window": "Weekly",
                        "usedPercent": 92.5,
                        "resetAt": "2026-12-30T00:00:00Z",
                    },
                ],
            }
        )
        items, plan = parse_usage_json(raw)
        self.assertEqual(plan, "Google AI Pro")
        self.assertEqual(len(items), 2)
        self.assertAlmostEqual(items[0].used_percent, 85.0)
        self.assertAlmostEqual(items[0].remaining_percent, 15.0)
        self.assertEqual(items[0].reset_info, "2h 10m")
        self.assertAlmostEqual(items[1].used_percent, 92.5)
        self.assertAlmostEqual(items[1].remaining_percent, 7.5)

    def test_parse_json_counts_and_ratio(self) -> None:
        raw = json.dumps(
            {
                "limits": [
                    {"name": "Gemini", "period": "5h", "remaining": 20, "limit": 100},
                    {"name": "Claude", "period": "weekly", "remainingFraction": 0.1},
                ]
            }
        )
        items, _ = parse_usage_json(raw)
        self.assertEqual(len(items), 2)
        self.assertAlmostEqual(items[0].used_percent, 80.0)
        self.assertAlmostEqual(items[1].used_percent, 90.0)

    def test_parse_text_fallback(self) -> None:
        raw = (
            "Gemini Pro (5-hour)   18% left   resets in 1h 20m\n"
            "Claude / GPT (Weekly) 95% used   resets in 2d\n"
        )
        items = parse_usage_text(raw)
        self.assertEqual(len(items), 2)
        self.assertAlmostEqual(items[0].used_percent, 82.0)
        self.assertEqual(items[0].window, "5-hour")
        self.assertEqual(items[0].reset_info, "1h 20m")
        self.assertAlmostEqual(items[1].used_percent, 95.0)


class TestAlertEngine(unittest.TestCase):
    def test_threshold_dedup_and_reset(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_file = Path(tmp) / "state.json"
            engine = AlertEngine(state_path=state_file)
            thresholds = [80, 90, 100]

            # 1) 75% -> no alert
            snap1 = QuotaSnapshot(
                ok=True,
                items=[QuotaItem("Gemini", "5h", 75.0, 25.0, reset_info="3h")],
            )
            self.assertEqual(engine.evaluate(snap1, thresholds), [])

            # 2) 82% -> alerts 80%
            snap2 = QuotaSnapshot(
                ok=True,
                items=[QuotaItem("Gemini", "5h", 82.0, 18.0, reset_info="3h")],
            )
            ev2 = engine.evaluate(snap2, thresholds)
            self.assertEqual(len(ev2), 1)
            self.assertEqual(ev2[0].threshold, 80)

            # 3) 85% same window -> no duplicate alert
            snap3 = QuotaSnapshot(
                ok=True,
                items=[QuotaItem("Gemini", "5h", 85.0, 15.0, reset_info="3h")],
            )
            self.assertEqual(engine.evaluate(snap3, thresholds), [])

            # 4) Jump to 100% -> single highest alert (100%), not two toasts
            snap4 = QuotaSnapshot(
                ok=True,
                items=[QuotaItem("Gemini", "5h", 100.0, 0.0, reset_info="3h")],
            )
            ev4 = engine.evaluate(snap4, thresholds)
            self.assertEqual(len(ev4), 1)
            self.assertEqual(ev4[0].threshold, 100)

            # 5) Quota resets to 10%, then rises back to 81% -> alerts 80% again
            snap5 = QuotaSnapshot(
                ok=True,
                items=[QuotaItem("Gemini", "5h", 10.0, 90.0, reset_info="5h")],
            )
            self.assertEqual(engine.evaluate(snap5, thresholds), [])
            snap6 = QuotaSnapshot(
                ok=True,
                items=[QuotaItem("Gemini", "5h", 81.0, 19.0, reset_info="5h")],
            )
            ev6 = engine.evaluate(snap6, thresholds)
            self.assertEqual(len(ev6), 1)
            self.assertEqual(ev6[0].threshold, 80)


class TestConfigAndIcon(unittest.TestCase):
    def test_config_roundtrip_and_min_interval(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_file = Path(tmp) / "config.json"
            save_config(AppConfig(thresholds=[90, 80, 100], interval_minutes=1), cfg_file)
            loaded = load_config(cfg_file)
            self.assertEqual(loaded.thresholds, [80, 90, 100])
            self.assertEqual(loaded.interval_minutes, 5)

    def test_tray_icon_renders(self) -> None:
        img = create_tray_icon_image(85.0, 45.0, ok=True)
        self.assertEqual(img.size, (64, 64))
        # Top half (green) vs bottom half (red)
        self.assertEqual(img.getpixel((32, 16)), (16, 185, 129, 255))
        self.assertEqual(img.getpixel((32, 48)), (239, 68, 68, 255))
        # <= 10% turns black
        black_img = create_tray_icon_image(55.0, 10.0, ok=True)
        self.assertEqual(black_img.getpixel((32, 16)), (245, 158, 11, 255))
        self.assertEqual(black_img.getpixel((32, 48)), (17, 24, 39, 255))
        err_img = create_tray_icon_image(None, None, ok=False)
        self.assertEqual(err_img.size, (64, 64))


class TestFamilyAttribution(unittest.TestCase):
    def test_me_vs_others_and_reset(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_path = Path(tmp) / "attr.json"
            tracker = FamilyAttributionTracker(state_path=state_path, brain_dir=Path(tmp) / "empty")
            t0 = datetime(2027, 1, 2, 8, 0, tzinfo=timezone.utc)

            # 1) Initial baseline at 20% used
            s1 = QuotaSnapshot(ok=True, items=[QuotaItem("Gemini Models", "每周额度", 20.0, 80.0, "01-05 12:00")])
            tracker.update(s1, now_utc=t0)
            a1 = tracker.get("Gemini Models::每周额度")
            self.assertAlmostEqual(a1.baseline_used_percent, 20.0)
            self.assertAlmostEqual(a1.my_used_percent, 0.0)
            self.assertAlmostEqual(a1.others_used_percent, 0.0)

            # 2) +5% with 0 local calls => others
            s2 = QuotaSnapshot(ok=True, items=[QuotaItem("Gemini Models", "每周额度", 25.0, 75.0, "01-05 12:00")])
            tracker.update(s2, now_utc=t0 + timedelta(minutes=10), activity_override=(0, 0))
            a2 = tracker.get("Gemini Models::每周额度")
            self.assertAlmostEqual(a2.others_used_percent, 5.0)
            self.assertAlmostEqual(a2.my_used_percent, 0.0)

            # 3) +3.5% with 4 local calls => me
            s3 = QuotaSnapshot(ok=True, items=[QuotaItem("Gemini Models", "每周额度", 28.5, 71.5, "01-05 12:00")])
            tracker.update(s3, now_utc=t0 + timedelta(minutes=20), activity_override=(4, 5000))
            a3 = tracker.get("Gemini Models::每周额度")
            self.assertAlmostEqual(a3.my_used_percent, 3.5)
            self.assertEqual(a3.my_calls, 4)
            self.assertAlmostEqual(a3.others_used_percent, 5.0)

            # 4) Reset window changes & used drops to 1.0% with 0 local calls => baseline=0, others=1.0
            s4 = QuotaSnapshot(ok=True, items=[QuotaItem("Gemini Models", "每周额度", 1.0, 99.0, "01-12 12:00")])
            tracker.update(s4, now_utc=t0 + timedelta(hours=1), activity_override=(0, 0))
            a4 = tracker.get("Gemini Models::每周额度")
            self.assertAlmostEqual(a4.baseline_used_percent, 0.0)
            self.assertAlmostEqual(a4.my_used_percent, 0.0)
            self.assertAlmostEqual(a4.others_used_percent, 1.0)


class TestHistoryStoreAndHeatmap(unittest.TestCase):
    def test_daily_record_and_summary(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            hpath = Path(tmp) / "daily_history.json"
            t_day = datetime(2027, 1, 2, 16, 0, tzinfo=timezone.utc)
            record_quota_delta("Gemini Models::5小时额度", 4.5, "me", local_calls=5, local_tokens=8000, when_local=t_day, path=hpath)
            record_quota_delta("Gemini Models::5小时额度", 2.0, "others", when_local=t_day, path=hpath)
            records = build_merged_daily_history(history_path=hpath, brain_dir=Path(tmp) / "none")
            day_key = t_day.astimezone().strftime("%Y-%m-%d")
            self.assertIn(day_key, records)
            rec = records[day_key]
            self.assertAlmostEqual(rec.my_quota_pct, 4.5)
            self.assertAlmostEqual(rec.others_quota_pct, 2.0)
            self.assertAlmostEqual(rec.total_quota_pct, 6.5)

            summary = compute_history_summary(records, today_date=t_day.astimezone().date())
            self.assertEqual(summary["streak"], 1)
            self.assertEqual(summary["active_days_count"], 1)
            self.assertAlmostEqual(summary["last7_pct"], 6.5)

    def test_heatmap_levels(self) -> None:
        self.assertEqual(level_for_value(0, 10), 0)
        self.assertEqual(level_for_value(2, 10), 1)
        self.assertEqual(level_for_value(5, 10), 2)
        self.assertEqual(level_for_value(7, 10), 3)
        self.assertEqual(level_for_value(10, 10), 4)


if __name__ == "__main__":
    unittest.main()
