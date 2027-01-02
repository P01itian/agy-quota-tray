from __future__ import annotations

import json
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from config import APP_DIR

DAILY_HISTORY_FILE = APP_DIR / "daily_history.json"
DEFAULT_BRAIN_DIR = Path.home() / ".gemini" / "antigravity" / "brain"


@dataclass
class DayUsageRecord:
    date_str: str
    my_5h_pct: float = 0.0
    others_5h_pct: float = 0.0
    my_weekly_pct: float = 0.0
    others_weekly_pct: float = 0.0
    local_calls: int = 0
    local_tokens: int = 0

    @property
    def total_quota_pct(self) -> float:
        """Prefer 5h delta sum (finer granularity) if present, else weekly delta sum."""
        five_h = self.my_5h_pct + self.others_5h_pct
        weekly = self.my_weekly_pct + self.others_weekly_pct
        return round(five_h if five_h > 0 else weekly, 2)

    @property
    def my_quota_pct(self) -> float:
        return round(self.my_5h_pct if self.my_5h_pct > 0 else self.my_weekly_pct, 2)

    @property
    def others_quota_pct(self) -> float:
        return round(
            self.others_5h_pct if self.others_5h_pct > 0 else self.others_weekly_pct, 2
        )


def _parse_local_date(iso_str: str) -> Optional[str]:
    if not iso_str:
        return None
    try:
        s = iso_str.strip()
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone().strftime("%Y-%m-%d")
    except Exception:
        return iso_str[:10] if len(iso_str) >= 10 else None


def load_daily_history(path: Path = DAILY_HISTORY_FILE) -> Dict[str, dict]:
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_daily_history(data: Dict[str, dict], path: Path = DAILY_HISTORY_FILE) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def record_quota_delta(
    bucket_key: str,
    delta_percent: float,
    owner: str,
    local_calls: int = 0,
    local_tokens: int = 0,
    when_local: Optional[datetime] = None,
    path: Path = DAILY_HISTORY_FILE,
) -> None:
    """Append a quota consumption delta to daily_history.json for today's local date."""
    if delta_percent <= 0:
        return
    dt_local = when_local.astimezone() if when_local is not None else datetime.now().astimezone()
    day_str = dt_local.strftime("%Y-%m-%d")
    data = load_daily_history(path)
    entry = data.get(
        day_str,
        {
            "my_5h_pct": 0.0,
            "others_5h_pct": 0.0,
            "my_weekly_pct": 0.0,
            "others_weekly_pct": 0.0,
            "tracked_calls": 0,
            "tracked_tokens": 0,
        },
    )

    is_weekly = ("每周" in bucket_key) or ("week" in bucket_key.lower())
    if is_weekly:
        field = "my_weekly_pct" if owner == "me" else "others_weekly_pct"
    else:
        field = "my_5h_pct" if owner == "me" else "others_5h_pct"

    entry[field] = round(float(entry.get(field) or 0.0) + float(delta_percent), 2)
    if owner == "me":
        entry["tracked_calls"] = int(entry.get("tracked_calls") or 0) + max(0, int(local_calls))
        entry["tracked_tokens"] = int(entry.get("tracked_tokens") or 0) + max(0, int(local_tokens))

    data[day_str] = entry
    save_daily_history(data, path)


def scan_local_daily_activity(
    brain_dir: Path = DEFAULT_BRAIN_DIR,
) -> Dict[str, Dict[str, int]]:
    """
    Strictly read-only scan of local Antigravity transcripts to backfill daily
    Gemini calls & logged tokens for all past days.
    """
    daily: Dict[str, Dict[str, int]] = defaultdict(lambda: {"calls": 0, "tokens": 0})
    if not brain_dir.is_dir():
        return {}

    for conv_dir in brain_dir.iterdir():
        if not conv_dir.is_dir():
            continue
        log_dir = conv_dir / ".system_generated" / "logs"
        log_file = log_dir / "transcript_full.jsonl"
        if not log_file.is_file():
            log_file = log_dir / "transcript.jsonl"
        if not log_file.is_file():
            continue

        try:
            with log_file.open("r", encoding="utf-8", errors="replace") as f:
                for line in f:
                    if '"PLANNER_RESPONSE"' not in line:
                        continue
                    try:
                        obj = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if not isinstance(obj, dict) or obj.get("type") != "PLANNER_RESPONSE":
                        continue
                    model = str(obj.get("model") or "").lower()
                    if "claude" in model or "gpt" in model:
                        continue
                    day_str = _parse_local_date(str(obj.get("created_at") or ""))
                    if not day_str:
                        continue
                    in_tok = max(0, int(obj.get("input_tokens") or 0))
                    out_tok = max(0, int(obj.get("output_tokens") or 0))
                    daily[day_str]["calls"] += 1
                    daily[day_str]["tokens"] += in_tok + out_tok
        except OSError:
            continue

    return dict(daily)


def build_merged_daily_history(
    history_path: Path = DAILY_HISTORY_FILE,
    brain_dir: Path = DEFAULT_BRAIN_DIR,
) -> Dict[str, DayUsageRecord]:
    """Merges tracked daily quota % deltas with read-only local transcript history."""
    tracked = load_daily_history(history_path)
    local_logs = scan_local_daily_activity(brain_dir)

    all_days = set(tracked.keys()) | set(local_logs.keys())
    merged: Dict[str, DayUsageRecord] = {}
    for day_str in sorted(all_days):
        t = tracked.get(day_str, {})
        l = local_logs.get(day_str, {})
        merged[day_str] = DayUsageRecord(
            date_str=day_str,
            my_5h_pct=float(t.get("my_5h_pct") or 0.0),
            others_5h_pct=float(t.get("others_5h_pct") or 0.0),
            my_weekly_pct=float(t.get("my_weekly_pct") or 0.0),
            others_weekly_pct=float(t.get("others_weekly_pct") or 0.0),
            local_calls=max(int(l.get("calls") or 0), int(t.get("tracked_calls") or 0)),
            local_tokens=max(int(l.get("tokens") or 0), int(t.get("tracked_tokens") or 0)),
        )
    return merged


def compute_history_summary(
    records: Dict[str, DayUsageRecord],
    today_date: Optional[date] = None,
) -> Dict[str, Any]:
    today = today_date or datetime.now().astimezone().date()
    today_str = today.strftime("%Y-%m-%d")
    today_rec = records.get(today_str, DayUsageRecord(date_str=today_str))

    # Last 7 days (including today)
    last7_pct = 0.0
    last7_my_pct = 0.0
    last7_others_pct = 0.0
    last7_calls = 0
    for i in range(7):
        d_str = (today - timedelta(days=i)).strftime("%Y-%m-%d")
        rec = records.get(d_str)
        if rec:
            last7_pct += rec.total_quota_pct
            last7_my_pct += rec.my_quota_pct
            last7_others_pct += rec.others_quota_pct
            last7_calls += rec.local_calls

    active_days = [
        r for r in records.values() if r.total_quota_pct > 0 or r.local_calls > 0
    ]
    active_set = {r.date_str for r in active_days}

    # Streak ending today (or yesterday if today has no activity yet)
    streak = 0
    cursor = today if today_str in active_set else (today - timedelta(days=1))
    while cursor.strftime("%Y-%m-%d") in active_set:
        streak += 1
        cursor -= timedelta(days=1)

    peak_rec: Optional[DayUsageRecord] = None
    if active_days:
        peak_rec = max(
            active_days,
            key=lambda r: (r.total_quota_pct, r.local_calls, r.date_str),
        )

    return {
        "today": today_rec,
        "last7_pct": round(last7_pct, 1),
        "last7_my_pct": round(last7_my_pct, 1),
        "last7_others_pct": round(last7_others_pct, 1),
        "last7_calls": last7_calls,
        "active_days_count": len(active_days),
        "streak": streak,
        "peak": peak_rec,
    }
