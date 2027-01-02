from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from config import APP_DIR
from history_store import DAILY_HISTORY_FILE, record_quota_delta
from quota_provider import QuotaItem, QuotaSnapshot

ATTRIBUTION_FILE = APP_DIR / "attribution_state.json"
DEFAULT_BRAIN_DIR = Path.home() / ".gemini" / "antigravity" / "brain"


@dataclass
class BucketAttribution:
    bucket_key: str
    reset_info: str = ""
    baseline_used_percent: float = 0.0
    my_used_percent: float = 0.0
    others_used_percent: float = 0.0
    my_calls: int = 0
    my_tokens: int = 0
    last_used_percent: float = 0.0
    last_poll_utc: str = ""
    events: List[Dict[str, Any]] = field(default_factory=list)


def _parse_iso_utc(ts: str) -> Optional[datetime]:
    if not ts:
        return None
    try:
        s = ts.strip()
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        return None


def scan_local_gemini_activity(
    since_utc: datetime,
    until_utc: datetime,
    brain_dir: Path = DEFAULT_BRAIN_DIR,
) -> Tuple[int, int]:
    """
    Strictly read-only scan of local Antigravity transcript logs for Gemini calls
    occurring in (since_utc, until_utc].
    Returns (call_count, logged_total_tokens).
    """
    if not brain_dir.is_dir():
        return 0, 0

    calls = 0
    tokens = 0
    since_epoch = since_utc.timestamp()

    for conv_dir in brain_dir.iterdir():
        if not conv_dir.is_dir():
            continue
        log_dir = conv_dir / ".system_generated" / "logs"
        log_file = log_dir / "transcript_full.jsonl"
        if not log_file.is_file():
            log_file = log_dir / "transcript.jsonl"
        if not log_file.is_file():
            continue

        # Fast skip: if file wasn't modified since `since_utc` (with 5s buffer), skip reading
        try:
            if log_file.stat().st_mtime < since_epoch - 5:
                continue
        except OSError:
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
                    ts = _parse_iso_utc(str(obj.get("created_at") or ""))
                    if ts is None:
                        continue
                    if since_utc < ts <= until_utc:
                        calls += 1
                        in_tok = int(obj.get("input_tokens") or 0)
                        out_tok = int(obj.get("output_tokens") or 0)
                        tokens += max(0, in_tok) + max(0, out_tok)
        except OSError:
            continue

    return calls, tokens


class FamilyAttributionTracker:
    """
    Tracks 'My usage (this PC)' vs 'Others / other devices' for Family Sharing Pro
    by correlating quota drops from `agy usage --json` with local Antigravity logs.
    """

    def __init__(
        self,
        state_path: Path = ATTRIBUTION_FILE,
        brain_dir: Path = DEFAULT_BRAIN_DIR,
        history_path: Path = DAILY_HISTORY_FILE,
    ) -> None:
        self.state_path = state_path
        self.brain_dir = brain_dir
        self.history_path = history_path
        self.state: Dict[str, dict] = self._load()

    def _load(self) -> Dict[str, dict]:
        if not self.state_path.exists():
            return {}
        try:
            data = json.loads(self.state_path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def _save(self) -> None:
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        self.state_path.write_text(
            json.dumps(self.state, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    def update(
        self,
        snapshot: QuotaSnapshot,
        now_utc: Optional[datetime] = None,
        activity_override: Optional[Tuple[int, int]] = None,
    ) -> Dict[str, BucketAttribution]:
        if not snapshot.ok or not snapshot.items or snapshot.source == "demo":
            return self.get_all()

        now = now_utc or datetime.now(timezone.utc)
        now_iso = now.isoformat().replace("+00:00", "Z")
        changed = False

        for item in snapshot.items:
            key = item.bucket_key
            prev = self.state.get(key)

            if not prev:
                # First observation of this bucket: mark existing usage as pre-tracking baseline
                self.state[key] = {
                    "reset_info": item.reset_info,
                    "baseline_used_percent": round(item.used_percent, 2),
                    "my_used_percent": 0.0,
                    "others_used_percent": 0.0,
                    "my_calls": 0,
                    "my_tokens": 0,
                    "last_used_percent": round(item.used_percent, 2),
                    "last_poll_utc": now_iso,
                    "events": [],
                }
                changed = True
                continue

            prev_reset = str(prev.get("reset_info") or "")
            prev_used = float(prev.get("last_used_percent") or 0.0)
            prev_poll = _parse_iso_utc(str(prev.get("last_poll_utc") or ""))

            # Detect quota reset (reset_info changed or used_percent dropped significantly)
            reset_happened = (
                bool(item.reset_info and prev_reset and item.reset_info != prev_reset)
                or (item.used_percent + 1.0 < prev_used)
            )

            if reset_happened:
                prev = {
                    "reset_info": item.reset_info,
                    "baseline_used_percent": 0.0,
                    "my_used_percent": 0.0,
                    "others_used_percent": 0.0,
                    "my_calls": 0,
                    "my_tokens": 0,
                    "last_used_percent": 0.0,
                    "last_poll_utc": prev.get("last_poll_utc", now_iso),
                    "events": [],
                }
                prev_used = 0.0
                changed = True

            delta = round(item.used_percent - prev_used, 2)
            if delta > 0.05:
                if activity_override is not None:
                    local_calls, local_tokens = activity_override
                elif prev_poll is not None and prev_poll < now:
                    local_calls, local_tokens = scan_local_gemini_activity(
                        prev_poll, now, brain_dir=self.brain_dir
                    )
                else:
                    local_calls, local_tokens = 0, 0

                if local_calls > 0:
                    prev["my_used_percent"] = round(
                        float(prev.get("my_used_percent") or 0.0) + delta, 2
                    )
                    prev["my_calls"] = int(prev.get("my_calls") or 0) + local_calls
                    prev["my_tokens"] = int(prev.get("my_tokens") or 0) + local_tokens
                    owner = "me"
                else:
                    prev["others_used_percent"] = round(
                        float(prev.get("others_used_percent") or 0.0) + delta, 2
                    )
                    owner = "others"

                events: List[Dict[str, Any]] = list(prev.get("events") or [])
                events.append(
                    {
                        "time": now.astimezone().strftime("%m-%d %H:%M"),
                        "delta_percent": delta,
                        "owner": owner,
                        "local_calls": local_calls,
                    }
                )
                prev["events"] = events[-25:]
                record_quota_delta(
                    bucket_key=key,
                    delta_percent=delta,
                    owner=owner,
                    local_calls=local_calls,
                    local_tokens=local_tokens,
                    when_local=now.astimezone(),
                    path=self.history_path,
                )
                changed = True

            if prev.get("last_used_percent") != round(item.used_percent, 2) or prev.get("last_poll_utc") != now_iso:
                prev["last_used_percent"] = round(item.used_percent, 2)
                prev["last_poll_utc"] = now_iso
                prev["reset_info"] = item.reset_info
                changed = True

            self.state[key] = prev

        if changed:
            self._save()

        return self.get_all()

    def get(self, bucket_key: str) -> Optional[BucketAttribution]:
        raw = self.state.get(bucket_key)
        if not raw:
            return None
        return BucketAttribution(
            bucket_key=bucket_key,
            reset_info=str(raw.get("reset_info") or ""),
            baseline_used_percent=float(raw.get("baseline_used_percent") or 0.0),
            my_used_percent=float(raw.get("my_used_percent") or 0.0),
            others_used_percent=float(raw.get("others_used_percent") or 0.0),
            my_calls=int(raw.get("my_calls") or 0),
            my_tokens=int(raw.get("my_tokens") or 0),
            last_used_percent=float(raw.get("last_used_percent") or 0.0),
            last_poll_utc=str(raw.get("last_poll_utc") or ""),
            events=list(raw.get("events") or []),
        )

    def get_all(self) -> Dict[str, BucketAttribution]:
        return {
            k: self.get(k)
            for k in self.state
            if self.get(k) is not None
        }

    def reset_state(self) -> None:
        self.state = {}
        self._save()
