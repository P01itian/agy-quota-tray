from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Dict, List

APP_DIR = Path(__file__).resolve().parent
CONFIG_FILE = APP_DIR / "config.json"
STATE_FILE = APP_DIR / "state.json"

MIN_INTERVAL_MINUTES = 5
DEFAULT_THRESHOLDS = [80, 90, 100]


@dataclass
class AppConfig:
    thresholds: List[int] = field(default_factory=lambda: list(DEFAULT_THRESHOLDS))
    interval_minutes: int = 10
    agy_path: str = ""
    notify_on_error: bool = False
    demo_mode: bool = False

    def normalized(self) -> "AppConfig":
        cleaned_thresholds = sorted(
            {
                int(t)
                for t in self.thresholds
                if isinstance(t, (int, float)) and 1 <= int(t) <= 100
            }
        )
        if not cleaned_thresholds:
            cleaned_thresholds = list(DEFAULT_THRESHOLDS)
        interval = max(MIN_INTERVAL_MINUTES, int(self.interval_minutes or 10))
        return AppConfig(
            thresholds=cleaned_thresholds,
            interval_minutes=interval,
            agy_path=(self.agy_path or "").strip(),
            notify_on_error=bool(self.notify_on_error),
            demo_mode=bool(self.demo_mode),
        )


def load_config(path: Path = CONFIG_FILE) -> AppConfig:
    if not path.exists():
        cfg = AppConfig().normalized()
        save_config(cfg, path)
        return cfg
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        cfg = AppConfig(
            thresholds=data.get("thresholds", DEFAULT_THRESHOLDS),
            interval_minutes=data.get("interval_minutes", 10),
            agy_path=data.get("agy_path", ""),
            notify_on_error=data.get("notify_on_error", False),
            demo_mode=data.get("demo_mode", False),
        ).normalized()
        return cfg
    except Exception:
        return AppConfig().normalized()


def save_config(cfg: AppConfig, path: Path = CONFIG_FILE) -> None:
    normalized = cfg.normalized()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(asdict(normalized), ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def load_alert_state(path: Path = STATE_FILE) -> Dict[str, dict]:
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_alert_state(state: Dict[str, dict], path: Path = STATE_FILE) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(state, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def default_agy_candidates() -> List[Path]:
    local_app_data = os.environ.get("LOCALAPPDATA", "")
    user_profile = os.environ.get("USERPROFILE", "")
    candidates = []
    if local_app_data:
        candidates.append(Path(local_app_data) / "agy" / "bin" / "agy.exe")
        candidates.append(Path(local_app_data) / "agy" / "bin" / "agy.cmd")
    if user_profile:
        candidates.append(Path(user_profile) / ".local" / "bin" / "agy.exe")
    return candidates
