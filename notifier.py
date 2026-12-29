from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Dict, List, Optional

from config import STATE_FILE, load_alert_state, save_alert_state
from quota_provider import QuotaItem, QuotaSnapshot

APP_ID = "Antigravity 额度提醒"


@dataclass
class AlertEvent:
    item: QuotaItem
    threshold: int
    title: str
    message: str


def send_windows_notification(
    title: str,
    message: str,
    fallback_notify: Optional[Callable[[str, str], None]] = None,
) -> bool:
    try:
        from winotify import Notification, audio

        toast = Notification(
            app_id=APP_ID,
            title=title,
            msg=message,
            duration="short",
        )
        toast.set_audio(audio.Default, loop=False)
        toast.show()
        return True
    except Exception:
        if fallback_notify is not None:
            try:
                fallback_notify(message, title)
                return True
            except Exception:
                return False
        return False


class AlertEngine:
    """Tracks crossed quota thresholds per bucket/reset window to prevent duplicate spam."""

    def __init__(self, state_path: Path = STATE_FILE) -> None:
        self.state_path = state_path
        self.state: Dict[str, dict] = load_alert_state(state_path)

    def evaluate(
        self, snapshot: QuotaSnapshot, thresholds: List[int]
    ) -> List[AlertEvent]:
        if not snapshot.ok or not snapshot.items:
            return []

        sorted_thresholds = sorted({int(t) for t in thresholds if 1 <= int(t) <= 100})
        if not sorted_thresholds:
            return []

        events: List[AlertEvent] = []
        changed = False

        for item in snapshot.items:
            key = item.bucket_key
            prev = self.state.get(key, {})
            prev_reset = prev.get("reset_info", "")
            notified_list: List[int] = list(prev.get("notified", []))

            # If reset window changed (and both non-empty), reset notification history
            if item.reset_info and prev_reset and item.reset_info != prev_reset:
                notified_list = []
                changed = True

            # Drop thresholds that usage has fallen below (e.g. after quota reset)
            still_above = [t for t in notified_list if item.used_percent >= t]
            if still_above != notified_list:
                notified_list = still_above
                changed = True

            crossed_now = [t for t in sorted_thresholds if item.used_percent >= t]
            new_thresholds = [t for t in crossed_now if t not in notified_list]

            if new_thresholds:
                # Notify for the highest newly crossed threshold to avoid 3 back-to-back toasts
                highest_new = max(new_thresholds)
                notified_list = sorted(set(notified_list) | set(crossed_now))
                changed = True

                level_tag = "已耗尽" if highest_new >= 100 else "预警"
                title = f"Antigravity 额度{level_tag}（≥{highest_new}%）"
                reset_suffix = f" · 重置：{item.reset_info}" if item.reset_info else ""
                message = (
                    f"{item.group}（{item.window}）已使用 {item.used_percent:.1f}%，"
                    f"剩余 {item.remaining_percent:.1f}%{reset_suffix}"
                )
                events.append(
                    AlertEvent(
                        item=item,
                        threshold=highest_new,
                        title=title,
                        message=message,
                    )
                )

            new_entry = {
                "reset_info": item.reset_info,
                "notified": notified_list,
                "last_used_percent": item.used_percent,
            }
            if prev != new_entry:
                self.state[key] = new_entry
                changed = True

        if changed:
            save_alert_state(self.state, self.state_path)

        return events

    def reset_state(self) -> None:
        self.state = {}
        save_alert_state(self.state, self.state_path)
