from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, List, Optional, Tuple

from config import default_agy_candidates


@dataclass
class QuotaItem:
    group: str
    window: str
    used_percent: float
    remaining_percent: float
    reset_info: str = ""
    detail: str = ""

    @property
    def bucket_key(self) -> str:
        return f"{self.group}::{self.window}".strip(":")


@dataclass
class QuotaSnapshot:
    ok: bool
    items: List[QuotaItem] = field(default_factory=list)
    plan_summary: str = ""
    error: str = ""
    error_code: str = ""  # "agy_not_found" | "auth_required" | "exec_error" | "parse_error"
    raw_output: str = ""
    fetched_at: str = field(
        default_factory=lambda: datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    )
    source: str = "agy"

    @property
    def max_used_percent(self) -> float:
        if not self.items:
            return 0.0
        return max(item.used_percent for item in self.items)

    @property
    def highest_item(self) -> Optional[QuotaItem]:
        if not self.items:
            return None
        return max(self.items, key=lambda x: x.used_percent)


def find_agy_executable(configured_path: str = "") -> Optional[str]:
    if configured_path:
        p = Path(configured_path)
        if p.is_file():
            return str(p)
        resolved = shutil.which(configured_path)
        if resolved:
            return resolved

    found = shutil.which("agy")
    if found:
        return found

    for candidate in default_agy_candidates():
        if candidate.is_file():
            return str(candidate)
    return None


def _clamp_percent(value: float) -> float:
    return round(max(0.0, min(100.0, float(value))), 1)


def _extract_number(val: Any) -> Optional[float]:
    if isinstance(val, bool) or val is None:
        return None
    if isinstance(val, (int, float)):
        return float(val)
    if isinstance(val, str):
        m = re.search(r"-?\d+(?:\.\d+)?", val)
        if m:
            return float(m.group(0))
    return None


def _normalize_ratio_or_percent(val: float, key_name: str) -> float:
    key_l = key_name.lower()
    if 0.0 <= val <= 1.0 and ("fraction" in key_l or "ratio" in key_l):
        return _clamp_percent(val * 100.0)
    if 0.0 < val < 1.0 and "percent" not in key_l and "pct" not in key_l:
        return _clamp_percent(val * 100.0)
    return _clamp_percent(val)


def _try_parse_quota_dict(
    obj: dict, parent_group: str = ""
) -> Optional[QuotaItem]:
    if not isinstance(obj, dict):
        return None

    lower_map = {str(k).lower(): (k, v) for k, v in obj.items()}

    def get_first_str(keys: Tuple[str, ...]) -> str:
        for k in keys:
            if k in lower_map and isinstance(lower_map[k][1], str):
                val = lower_map[k][1].strip()
                if val:
                    return val
        return ""

    group = get_first_str(
        (
            "modelgroup",
            "model_group",
            "group",
            "model",
            "modelname",
            "model_name",
            "displayname",
            "display_name",
            "name",
            "label",
            "title",
            "bucket",
        )
    )
    window = get_first_str(
        (
            "window",
            "period",
            "limitwindow",
            "limit_window",
            "limittype",
            "limit_type",
            "interval",
            "cadence",
            "type",
            "scope",
        )
    )
    reset_info = get_first_str(
        (
            "resettime",
            "reset_time",
            "resetat",
            "reset_at",
            "resetsat",
            "resets_at",
            "resetsin",
            "resets_in",
            "reset",
            "nextreset",
            "next_reset",
        )
    )

    used_pct: Optional[float] = None
    rem_pct: Optional[float] = None

    for key in (
        "usedpercent",
        "used_percent",
        "percentused",
        "percent_used",
        "usagepercent",
        "usage_percent",
        "usedpct",
        "used_pct",
        "usedfraction",
        "used_fraction",
        "usedratio",
        "used_ratio",
    ):
        if key in lower_map:
            num = _extract_number(lower_map[key][1])
            if num is not None:
                used_pct = _normalize_ratio_or_percent(num, key)
                break

    for key in (
        "remainingpercent",
        "remaining_percent",
        "percentremaining",
        "percent_remaining",
        "leftpercent",
        "left_percent",
        "remainingpct",
        "remaining_pct",
        "remainingfraction",
        "remaining_fraction",
        "remainingratio",
        "remaining_ratio",
        "availablepercent",
        "available_percent",
    ):
        if key in lower_map:
            num = _extract_number(lower_map[key][1])
            if num is not None:
                rem_pct = _normalize_ratio_or_percent(num, key)
                break

    if used_pct is None and rem_pct is None:
        used_count = None
        rem_count = None
        limit_count = None
        for k in ("used", "consumed", "current"):
            if k in lower_map:
                used_count = _extract_number(lower_map[k][1])
                if used_count is not None:
                    break
        for k in ("remaining", "left", "available"):
            if k in lower_map:
                rem_count = _extract_number(lower_map[k][1])
                if rem_count is not None:
                    break
        for k in ("limit", "total", "max", "quota", "capacity"):
            if k in lower_map:
                limit_count = _extract_number(lower_map[k][1])
                if limit_count is not None:
                    break

        if limit_count and limit_count > 0:
            if used_count is not None:
                used_pct = _clamp_percent((used_count / limit_count) * 100.0)
            elif rem_count is not None:
                rem_pct = _clamp_percent((rem_count / limit_count) * 100.0)
        elif "percentage" in lower_map or "percent" in lower_map:
            key = "percentage" if "percentage" in lower_map else "percent"
            num = _extract_number(lower_map[key][1])
            if num is not None:
                # Antigravity /usage reports "how much is left" by default
                rem_pct = _normalize_ratio_or_percent(num, key)

    if used_pct is None and rem_pct is None:
        return None

    if used_pct is None and rem_pct is not None:
        used_pct = _clamp_percent(100.0 - rem_pct)
    elif rem_pct is None and used_pct is not None:
        rem_pct = _clamp_percent(100.0 - used_pct)

    final_group = group or parent_group or "Antigravity 额度"
    final_window = window or "默认周期"
    return QuotaItem(
        group=final_group,
        window=final_window,
        used_percent=used_pct,
        remaining_percent=rem_pct,
        reset_info=reset_info,
    )


def parse_usage_json(raw: str) -> Tuple[List[QuotaItem], str]:
    text = raw.strip()
    if not text:
        return [], ""

    # Support JSON or stream-json (JSONL): try full JSON first, then line-by-line
    payloads: List[Any] = []
    try:
        payloads.append(json.loads(text))
    except json.JSONDecodeError:
        for line in text.splitlines():
            line = line.strip()
            if not line or not (line.startswith("{") or line.startswith("[")):
                continue
            try:
                payloads.append(json.loads(line))
            except json.JSONDecodeError:
                continue

    if not payloads:
        return [], ""

    items: List[QuotaItem] = []
    plan_parts: List[str] = []
    seen_keys = set()

    # Fast-path for official `agy usage --json` structure: command.data.groups[].buckets[]
    for payload in payloads:
        if isinstance(payload, dict):
            cmd_data = payload.get("command", {}).get("data", {}) if isinstance(payload.get("command"), dict) else {}
            groups = cmd_data.get("groups") if isinstance(cmd_data, dict) else None
            if isinstance(groups, list):
                for grp in groups:
                    if not isinstance(grp, dict):
                        continue
                    gname = str(grp.get("name") or "Antigravity 额度").strip()
                    # Ignore Claude and GPT models group per user preference
                    if "claude" in gname.lower() or "gpt" in gname.lower():
                        continue
                    buckets = grp.get("buckets")
                    if not isinstance(buckets, list):
                        continue
                    for b in buckets:
                        if not isinstance(b, dict) or b.get("disabled") is True:
                            continue
                        rem_frac = b.get("remaining_fraction")
                        if not isinstance(rem_frac, (int, float)):
                            continue
                        rem_pct = _clamp_percent(float(rem_frac) * 100.0)
                        used_pct = _clamp_percent(100.0 - rem_pct)
                        win_raw = str(b.get("window") or b.get("name") or "默认周期").strip()
                        win_label = {"weekly": "每周额度", "5h": "5小时额度"}.get(win_raw.lower(), win_raw)
                        reset_raw = str(b.get("reset_time") or "").strip()
                        reset_display = reset_raw
                        if reset_raw:
                            try:
                                dt = datetime.fromisoformat(reset_raw.replace("Z", "+00:00")).astimezone()
                                reset_display = dt.strftime("%m-%d %H:%M")
                            except Exception:
                                pass
                        items.append(
                            QuotaItem(
                                group=gname,
                                window=win_label,
                                used_percent=used_pct,
                                remaining_percent=rem_pct,
                                reset_info=reset_display,
                                detail=str(b.get("description") or ""),
                            )
                        )
    if items:
        return items, "Antigravity CLI (agy)"

    def walk(node: Any, parent_group: str = "") -> None:
        if isinstance(node, list):
            for entry in node:
                walk(entry, parent_group)
            return
        if not isinstance(node, dict):
            return

        # Extract plan/credits summary if present
        for k in ("plan", "planName", "plan_name", "tier", "accountPlan"):
            val = node.get(k)
            if isinstance(val, str) and val.strip() and val.strip() not in plan_parts:
                plan_parts.append(val.strip())

        cur_group = parent_group
        for k in ("modelGroup", "model_group", "group", "name", "label", "model"):
            val = node.get(k)
            if isinstance(val, str) and val.strip():
                cur_group = val.strip()
                break

        parsed = _try_parse_quota_dict(node, parent_group=parent_group)
        if parsed is not None:
            dedup_key = (
                parsed.group,
                parsed.window,
                parsed.used_percent,
                parsed.reset_info,
            )
            if dedup_key not in seen_keys:
                seen_keys.add(dedup_key)
                items.append(parsed)

        for k, v in node.items():
            if isinstance(v, (dict, list)):
                next_group = cur_group
                if (
                    isinstance(v, dict)
                    and not cur_group
                    and k.lower()
                    not in (
                        "quotas",
                        "limits",
                        "models",
                        "groups",
                        "items",
                        "data",
                        "result",
                        "usage",
                    )
                ):
                    next_group = str(k)
                walk(v, next_group)

    for payload in payloads:
        walk(payload)

    return items, " · ".join(plan_parts)


def parse_usage_text(raw: str) -> List[QuotaItem]:
    items: List[QuotaItem] = []
    seen = set()
    for line in raw.splitlines():
        clean = re.sub(r"\x1b\[[0-9;]*m", "", line).strip()
        if not clean or "%" not in clean:
            continue

        pct_match = re.search(
            r"(\d+(?:\.\d+)?)\s*%\s*(left|remaining|available|used|已用|剩余)?",
            clean,
            re.IGNORECASE,
        )
        if not pct_match:
            continue

        pct_val = _clamp_percent(float(pct_match.group(1)))
        qualifier = (pct_match.group(2) or "").lower()
        if qualifier in ("used", "已用"):
            used_pct = pct_val
            rem_pct = _clamp_percent(100.0 - pct_val)
        else:
            # agy usage prints "how much is left"
            rem_pct = pct_val
            used_pct = _clamp_percent(100.0 - pct_val)

        reset_match = re.search(
            r"(?:resets?\s*(?:in|at)?\s*[:：]?\s*)([^|,\n]+)",
            clean,
            re.IGNORECASE,
        )
        reset_info = reset_match.group(1).strip() if reset_match else ""

        window = "默认周期"
        win_match = re.search(
            r"\b(5[- ]?hour|5h|weekly|daily|monthly|hourly)\b",
            clean,
            re.IGNORECASE,
        )
        if win_match:
            window = win_match.group(1)

        prefix = clean[: pct_match.start()].strip(" |-•·:\t")
        if win_match and prefix:
            prefix = re.sub(
                r"\b(5[- ]?hour|5h|weekly|daily|monthly|hourly)\b",
                "",
                prefix,
                flags=re.IGNORECASE,
            ).strip(" |-•·:()\t")
        group = prefix or "Antigravity 额度"

        key = (group, window, used_pct)
        if key not in seen:
            seen.add(key)
            items.append(
                QuotaItem(
                    group=group,
                    window=window,
                    used_percent=used_pct,
                    remaining_percent=rem_pct,
                    reset_info=reset_info,
                    detail=clean,
                )
            )
    return items


def _run_subprocess(cmd: List[str], timeout: int = 25) -> subprocess.CompletedProcess:
    creationflags = 0
    if os.name == "nt":
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
    return subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        creationflags=creationflags,
    )


def get_demo_snapshot() -> QuotaSnapshot:
    return QuotaSnapshot(
        ok=True,
        plan_summary="Demo 模拟数据（用于测试提醒）",
        source="demo",
        items=[
            QuotaItem(
                group="Gemini Pro / Neon",
                window="5-hour",
                used_percent=82.0,
                remaining_percent=18.0,
                reset_info="2h 15m",
            ),
            QuotaItem(
                group="Gemini Pro / Neon",
                window="Weekly",
                used_percent=45.0,
                remaining_percent=55.0,
                reset_info="3d 10h",
            ),
            QuotaItem(
                group="Claude / GPT",
                window="5-hour",
                used_percent=91.5,
                remaining_percent=8.5,
                reset_info="48m",
            ),
        ],
        raw_output="[Demo Mode] Synthetic quota data for testing UI and notifications.",
    )


def fetch_quota(configured_agy_path: str = "", demo_mode: bool = False) -> QuotaSnapshot:
    if demo_mode:
        return get_demo_snapshot()

    agy_exe = find_agy_executable(configured_agy_path)
    if not agy_exe:
        return QuotaSnapshot(
            ok=False,
            error_code="agy_not_found",
            error=(
                "未检测到 Antigravity CLI (agy)。请先在 PowerShell 运行安装命令：\n"
                "irm https://antigravity.google/cli/install.ps1 | iex\n"
                "安装后执行 agy 完成登录，再点击刷新。"
            ),
        )

    # 1) Try official machine-readable JSON output first
    try:
        proc = _run_subprocess([agy_exe, "usage", "--json"])
    except subprocess.TimeoutExpired:
        return QuotaSnapshot(
            ok=False,
            error_code="exec_error",
            error="执行 `agy usage --json` 超时（超过 25 秒），请检查网络连接。",
        )
    except Exception as exc:
        return QuotaSnapshot(
            ok=False,
            error_code="exec_error",
            error=f"无法启动 agy CLI：{exc}",
        )

    combined = "\n".join(
        part for part in (proc.stdout.strip(), proc.stderr.strip()) if part
    ).strip()

    lower_out = combined.lower()
    if proc.returncode != 0:
        if any(
            kw in lower_out
            for kw in (
                "not logged in",
                "sign in",
                "authenticate",
                "login",
                "unauthorized",
                "unauthenticated",
            )
        ):
            return QuotaSnapshot(
                ok=False,
                error_code="auth_required",
                error="Antigravity CLI 尚未登录。请在终端运行 `agy` 完成 Google 账号登录后刷新。",
                raw_output=combined,
            )

    if proc.stdout.strip():
        items, plan = parse_usage_json(proc.stdout)
        if items:
            return QuotaSnapshot(
                ok=True,
                items=items,
                plan_summary=plan,
                raw_output=proc.stdout,
                source="agy --json",
            )
        # Some CLI versions print text even if --json returned text wrapper
        text_items = parse_usage_text(proc.stdout)
        if text_items:
            return QuotaSnapshot(
                ok=True,
                items=text_items,
                plan_summary=plan,
                raw_output=proc.stdout,
                source="agy --json (text)",
            )

    # 2) Fallback to plain `agy usage`
    try:
        proc_txt = _run_subprocess([agy_exe, "usage"])
        combined_txt = "\n".join(
            part for part in (proc_txt.stdout.strip(), proc_txt.stderr.strip()) if part
        ).strip()
        text_items = parse_usage_text(proc_txt.stdout or combined_txt)
        if text_items:
            return QuotaSnapshot(
                ok=True,
                items=text_items,
                raw_output=combined_txt,
                source="agy usage",
            )
        return QuotaSnapshot(
            ok=False,
            error_code="parse_error",
            error="未能从 `agy usage` 输出中解析出百分比额度（可能是企业/API Key 账号或输出格式变化）。请在详情窗口查看原始输出。",
            raw_output=combined_txt or combined,
        )
    except Exception as exc:
        return QuotaSnapshot(
            ok=False,
            error_code="exec_error",
            error=f"执行 `agy usage` 失败：{exc}",
            raw_output=combined,
        )
