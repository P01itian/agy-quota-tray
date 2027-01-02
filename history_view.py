from __future__ import annotations

import tkinter as tk
from datetime import date, datetime, timedelta
from tkinter import ttk
from typing import Dict, List, Optional, Tuple

from history_store import (
    DAILY_HISTORY_FILE,
    DEFAULT_BRAIN_DIR,
    DayUsageRecord,
    build_merged_daily_history,
    compute_history_summary,
)

PALETTES = {
    "overall": ["#EBEDF0", "#9BE9A8", "#40C463", "#30A14E", "#216E39"],
    "calls": ["#EBEDF0", "#BFDBFE", "#60A5FA", "#2563EB", "#1E3A8A"],
    "others": ["#EBEDF0", "#FED7AA", "#FB923C", "#EA580C", "#9A3412"],
}

WEEKDAY_CN = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]


def level_for_value(value: float, max_value: float) -> int:
    if value <= 0 or max_value <= 0:
        return 0
    ratio = value / max_value
    if ratio <= 0.25:
        return 1
    if ratio <= 0.50:
        return 2
    if ratio <= 0.75:
        return 3
    return 4


class HistoryHeatmapWindow:
    """GitHub-style contribution heatmap and daily usage history dialog."""

    def __init__(self, parent: tk.Tk) -> None:
        self.parent = parent
        self.win: Optional[tk.Toplevel] = None
        self.mode: str = "overall"  # "overall" | "calls" | "others"
        self.records: Dict[str, DayUsageRecord] = {}
        self.cell_meta: Dict[int, Tuple[date, Optional[DayUsageRecord]]] = {}
        self.hover_label: Optional[tk.Label] = None
        self.canvas: Optional[tk.Canvas] = None
        self.mode_buttons: Dict[str, tk.Button] = {}

    def open(self) -> None:
        if self.win is not None and self.win.winfo_exists():
            self.refresh()
            self.win.deiconify()
            self.win.lift()
            self.win.focus_force()
            return

        win = tk.Toplevel(self.parent)
        win.title("Antigravity 历史用量与热力图")
        win.geometry("760x580")
        win.minsize(700, 520)
        win.configure(bg="#F8FAFC")
        self.win = win
        self.refresh()
        win.deiconify()
        win.attributes("-topmost", True)
        win.lift()
        win.focus_force()
        win.after(350, lambda: win.winfo_exists() and win.attributes("-topmost", False))

    def _metric_value(self, rec: Optional[DayUsageRecord]) -> float:
        if rec is None:
            return 0.0
        if self.mode == "calls":
            return float(rec.local_calls)
        if self.mode == "others":
            return float(rec.others_quota_pct)
        # "overall": prefer tracked quota %, fallback to scaled local calls so backfilled days light up
        if rec.total_quota_pct > 0:
            return float(rec.total_quota_pct)
        if rec.local_calls > 0:
            return round(rec.local_calls * 0.4, 2)
        return 0.0

    def _set_mode(self, new_mode: str) -> None:
        if self.mode == new_mode:
            return
        self.mode = new_mode
        self._render()

    def refresh(self) -> None:
        self.records = build_merged_daily_history(
            history_path=DAILY_HISTORY_FILE,
            brain_dir=DEFAULT_BRAIN_DIR,
        )
        self._render()

    def _format_day_detail(self, d: date, rec: Optional[DayUsageRecord]) -> str:
        d_str = d.strftime("%Y-%m-%d")
        wd = WEEKDAY_CN[d.weekday()]
        if rec is None or (rec.total_quota_pct == 0 and rec.local_calls == 0):
            return f"{d_str}（{wd}） · 当日暂无使用记录"
        quota_part = (
            f"额度消耗 {rec.total_quota_pct:.1f}%（我 {rec.my_quota_pct:.1f}% / 别人 {rec.others_quota_pct:.1f}%）"
            if rec.total_quota_pct > 0
            else "额度%：历史回填日（无当日快照）"
        )
        tok_part = f"{rec.local_tokens:,}" if rec.local_tokens > 0 else "0"
        return f"{d_str}（{wd}） · {quota_part} · 本机调用 {rec.local_calls} 次 · 日志 Token {tok_part}"

    def _render(self) -> None:
        win = self.win
        if win is None or not win.winfo_exists():
            return
        for child in win.winfo_children():
            child.destroy()

        today = datetime.now().astimezone().date()
        summary = compute_history_summary(self.records, today_date=today)

        # Header
        header = tk.Frame(win, bg="#0F172A", padx=18, pady=12)
        header.pack(fill="x")

        h_left = tk.Frame(header, bg="#0F172A")
        h_left.pack(side="left", fill="x", expand=True)
        tk.Label(
            h_left,
            text="历史用量与热力图（近 26 周）",
            font=("Microsoft YaHei UI", 13, "bold"),
            fg="#FFFFFF",
            bg="#0F172A",
        ).pack(anchor="w")
        tk.Label(
            h_left,
            text="结合每日额度降幅记录与本机只读日志生成 · 鼠标悬停任意格子查看当日详情",
            font=("Microsoft YaHei UI", 8),
            fg="#94A3B8",
            bg="#0F172A",
        ).pack(anchor="w", pady=(2, 0))

        # Mode switcher pills
        h_right = tk.Frame(header, bg="#0F172A")
        h_right.pack(side="right")
        mode_defs = [
            ("overall", "综合活跃"),
            ("calls", "本机调用"),
            ("others", "别人消耗"),
        ]
        self.mode_buttons = {}
        for m_key, m_label in mode_defs:
            active = self.mode == m_key
            btn = tk.Button(
                h_right,
                text=m_label,
                command=lambda k=m_key: self._set_mode(k),
                font=("Microsoft YaHei UI", 8, "bold" if active else "normal"),
                fg="#FFFFFF" if active else "#CBD5E1",
                bg="#2563EB" if active else "#1E293B",
                activeforeground="#FFFFFF",
                activebackground="#1D4ED8",
                relief="solid",
                bd=1,
                padx=10,
                pady=3,
                cursor="hand2",
            )
            btn.pack(side="left", padx=(6, 0))
            self.mode_buttons[m_key] = btn

        # Footer packed BEFORE body so buttons never clip
        footer = tk.Frame(win, bg="#E2E8F0", padx=16, pady=9)
        footer.pack(fill="x", side="bottom")
        tk.Button(
            footer,
            text="刷新历史数据",
            command=self.refresh,
            font=("Microsoft YaHei UI", 9, "bold"),
            fg="#FFFFFF",
            bg="#2563EB",
            activeforeground="#FFFFFF",
            activebackground="#1D4ED8",
            relief="solid",
            bd=1,
            padx=12,
            pady=4,
            cursor="hand2",
        ).pack(side="left")
        tk.Button(
            footer,
            text="关闭",
            command=win.destroy,
            font=("Microsoft YaHei UI", 9),
            fg="#0F172A",
            bg="#FFFFFF",
            activeforeground="#0F172A",
            activebackground="#F1F5F9",
            relief="solid",
            bd=1,
            padx=14,
            pady=4,
            cursor="hand2",
        ).pack(side="right")

        body = tk.Frame(win, bg="#F8FAFC", padx=16, pady=12)
        body.pack(fill="both", expand=True)

        # 4 Summary KPI Cards
        kpi_row = tk.Frame(body, bg="#F8FAFC")
        kpi_row.pack(fill="x", pady=(0, 10))
        today_rec: DayUsageRecord = summary["today"]
        peak_rec: Optional[DayUsageRecord] = summary["peak"]

        kpis = [
            (
                "今日消耗",
                f"{today_rec.total_quota_pct:.1f}%" if today_rec.total_quota_pct > 0 else f"{today_rec.local_calls} 次",
                f"我 {today_rec.my_quota_pct:.1f}% · 别人 {today_rec.others_quota_pct:.1f}% · {today_rec.local_calls}次",
                "#059669",
            ),
            (
                "近 7 天累计",
                f"{summary['last7_pct']:.1f}%" if summary["last7_pct"] > 0 else f"{summary['last7_calls']} 次",
                f"我 {summary['last7_my_pct']:.1f}% · 别人 {summary['last7_others_pct']:.1f}% · {summary['last7_calls']}次",
                "#2563EB",
            ),
            (
                "活跃连击 / 累计",
                f"{summary['streak']} 天连击",
                f"累计活跃 {summary['active_days_count']} 天",
                "#7C3AED",
            ),
            (
                "历史峰值日",
                peak_rec.date_str[5:] if peak_rec else "--",
                (
                    f"消耗 {peak_rec.total_quota_pct:.1f}% · {peak_rec.local_calls}次调用"
                    if peak_rec and peak_rec.total_quota_pct > 0
                    else (f"{peak_rec.local_calls} 次调用" if peak_rec else "暂无记录")
                ),
                "#D97706",
            ),
        ]

        for idx, (title, big, sub, color) in enumerate(kpis):
            card = tk.Frame(
                kpi_row,
                bg="#FFFFFF",
                highlightbackground="#E2E8F0",
                highlightthickness=1,
                padx=12,
                pady=8,
            )
            card.pack(side="left", fill="both", expand=True, padx=(0 if idx == 0 else 8, 0))
            tk.Label(
                card, text=title, font=("Microsoft YaHei UI", 8), fg="#64748B", bg="#FFFFFF"
            ).pack(anchor="w")
            tk.Label(
                card, text=big, font=("Microsoft YaHei UI", 15, "bold"), fg=color, bg="#FFFFFF"
            ).pack(anchor="w", pady=(2, 1))
            tk.Label(
                card, text=sub, font=("Microsoft YaHei UI", 8), fg="#475569", bg="#FFFFFF"
            ).pack(anchor="w")

        # GitHub-style Heatmap Card
        hm_card = tk.Frame(
            body,
            bg="#FFFFFF",
            highlightbackground="#E2E8F0",
            highlightthickness=1,
            padx=14,
            pady=10,
        )
        hm_card.pack(fill="x", pady=(0, 10))

        self._draw_heatmap(hm_card, today)

        # Hover detail bar inside heatmap card
        self.hover_label = tk.Label(
            hm_card,
            text=self._format_day_detail(today, today_rec),
            font=("Microsoft YaHei UI", 9),
            fg="#0F172A",
            bg="#F1F5F9",
            anchor="w",
            padx=10,
            pady=5,
        )
        self.hover_label.pack(fill="x", pady=(6, 0))

        # Recent Daily Breakdown Table
        tbl_card = tk.Frame(
            body,
            bg="#FFFFFF",
            highlightbackground="#E2E8F0",
            highlightthickness=1,
            padx=10,
            pady=8,
        )
        tbl_card.pack(fill="both", expand=True)

        tk.Label(
            tbl_card,
            text="近期每日用量明细",
            font=("Microsoft YaHei UI", 9, "bold"),
            fg="#0F172A",
            bg="#FFFFFF",
        ).pack(anchor="w", pady=(0, 6))

        cols = ("date", "wd", "my_pct", "others_pct", "calls", "tokens")
        tree = ttk.Treeview(tbl_card, columns=cols, show="headings", height=6)
        headers = [
            ("date", "日期", 105, "center"),
            ("wd", "星期", 65, "center"),
            ("my_pct", "我(本机)消耗", 110, "e"),
            ("others_pct", "别人/其他设备", 115, "e"),
            ("calls", "本机调用", 90, "e"),
            ("tokens", "日志 Token (参考)", 140, "e"),
        ]
        for cid, text, width, anchor in headers:
            tree.heading(cid, text=text)
            tree.column(cid, width=width, anchor=anchor)

        sb = ttk.Scrollbar(tbl_card, orient="vertical", command=tree.yview)
        tree.configure(yscrollcommand=sb.set)
        tree.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")

        active_sorted = sorted(
            [
                r
                for r in self.records.values()
                if r.total_quota_pct > 0 or r.local_calls > 0
            ],
            key=lambda r: r.date_str,
            reverse=True,
        )
        for r in active_sorted[:60]:
            try:
                wd = WEEKDAY_CN[datetime.strptime(r.date_str, "%Y-%m-%d").weekday()]
            except Exception:
                wd = "-"
            my_s = f"{r.my_quota_pct:.1f}%" if r.total_quota_pct > 0 else "--"
            oth_s = f"{r.others_quota_pct:.1f}%" if r.total_quota_pct > 0 else "--"
            tree.insert(
                "",
                "end",
                values=(
                    r.date_str,
                    wd,
                    my_s,
                    oth_s,
                    f"{r.local_calls} 次",
                    f"{r.local_tokens:,}",
                ),
            )

    def _draw_heatmap(self, parent: tk.Frame, today: date) -> None:
        weeks = 26
        cell = 17
        gap = 4
        step = cell + gap
        left_pad = 32
        top_pad = 22
        right_pad = 12
        bottom_pad = 24

        width = left_pad + weeks * step + right_pad
        height = top_pad + 7 * step + bottom_pad

        cv = tk.Canvas(
            parent, width=width, height=height, bg="#FFFFFF", highlightthickness=0
        )
        cv.pack(anchor="center")
        self.canvas = cv
        self.cell_meta = {}

        # Align grid so the rightmost column contains `today`, starting on Monday
        end_monday = today - timedelta(days=today.weekday())
        start_date = end_monday - timedelta(weeks=weeks - 1)

        # Compute max value across the 26-week window for scaling colors
        window_vals: List[float] = []
        for col in range(weeks):
            for row in range(7):
                d = start_date + timedelta(days=col * 7 + row)
                if d > today:
                    continue
                rec = self.records.get(d.strftime("%Y-%m-%d"))
                v = self._metric_value(rec)
                if v > 0:
                    window_vals.append(v)
        max_val = max(window_vals) if window_vals else 1.0
        palette = PALETTES.get(self.mode, PALETTES["overall"])

        # Weekday labels on the left (Mon, Wed, Fri, Sun)
        for row, label in ((0, "一"), (2, "三"), (4, "五"), (6, "日")):
            y = top_pad + row * step + cell // 2
            cv.create_text(
                left_pad - 10,
                y,
                text=label,
                fill="#64748B",
                font=("Microsoft YaHei UI", 8),
                anchor="e",
            )

        # Month labels on top
        last_month = None
        for col in range(weeks):
            col_date = start_date + timedelta(days=col * 7)
            if col_date.month != last_month:
                last_month = col_date.month
                x = left_pad + col * step
                cv.create_text(
                    x,
                    10,
                    text=f"{col_date.month}月",
                    fill="#64748B",
                    font=("Microsoft YaHei UI", 8),
                    anchor="w",
                )

        # Draw cells
        for col in range(weeks):
            for row in range(7):
                d = start_date + timedelta(days=col * 7 + row)
                if d > today:
                    continue
                rec = self.records.get(d.strftime("%Y-%m-%d"))
                val = self._metric_value(rec)
                lvl = level_for_value(val, max_val)
                fill = palette[lvl]
                outline = "#D0D7DE" if lvl == 0 else fill

                x1 = left_pad + col * step
                y1 = top_pad + row * step
                x2 = x1 + cell
                y2 = y1 + cell

                # Today gets a subtle accent ring
                if d == today:
                    outline = "#0F172A"

                rect_id = cv.create_rectangle(
                    x1,
                    y1,
                    x2,
                    y2,
                    fill=fill,
                    outline=outline,
                    width=1.5 if d == today else 1,
                )
                self.cell_meta[rect_id] = (d, rec)
                cv.tag_bind(
                    rect_id,
                    "<Enter>",
                    lambda _e, rid=rect_id: self._on_cell_hover(rid),
                )
                cv.tag_bind(
                    rect_id,
                    "<Button-1>",
                    lambda _e, rid=rect_id: self._on_cell_hover(rid),
                )

        # Legend at bottom right: 少 [][][][][] 多
        ly = top_pad + 7 * step + 12
        lx = width - right_pad
        cv.create_text(
            lx, ly, text="多", fill="#64748B", font=("Microsoft YaHei UI", 8), anchor="e"
        )
        lx -= 18
        for lvl in range(4, -1, -1):
            c = palette[lvl]
            cv.create_rectangle(
                lx - 11,
                ly - 5,
                lx,
                ly + 6,
                fill=c,
                outline="#D0D7DE" if lvl == 0 else c,
                width=1,
            )
            lx -= 15
        cv.create_text(
            lx - 2, ly, text="少", fill="#64748B", font=("Microsoft YaHei UI", 8), anchor="e"
        )

    def _on_cell_hover(self, rect_id: int) -> None:
        meta = self.cell_meta.get(rect_id)
        if not meta or self.hover_label is None:
            return
        d, rec = meta
        self.hover_label.configure(text=self._format_day_detail(d, rec))
