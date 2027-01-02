from __future__ import annotations

import argparse
import queue
import sys
import threading
import tkinter as tk
from tkinter import messagebox, scrolledtext, ttk
from typing import Optional

from PIL import Image, ImageDraw, ImageFont
import pystray

from autostart import is_autostart_enabled, set_autostart
from config import AppConfig, MIN_INTERVAL_MINUTES, load_config, save_config
from history_view import HistoryHeatmapWindow
from notifier import AlertEngine, send_windows_notification
from quota_provider import QuotaSnapshot, fetch_quota
from usage_attribution import FamilyAttributionTracker

INSTALL_CMD = "irm https://antigravity.google/cli/install.ps1 | iex"


def remaining_color_rgba(remaining_percent: Optional[float]) -> tuple[int, int, int, int]:
    """
    按剩余额度着色：
    - >= 80%: 绿
    - >= 50%: 黄
    - >  10%: 红（20% 以上红，降至 10% 变黑）
    - <= 10%: 黑
    """
    if remaining_percent is None:
        return (107, 114, 128, 255)  # gray (unknown)
    if remaining_percent >= 80.0:
        return (16, 185, 129, 255)   # green
    if remaining_percent >= 50.0:
        return (245, 158, 11, 255)   # yellow / amber
    if remaining_percent > 10.0:
        return (239, 68, 68, 255)    # red
    return (17, 24, 39, 255)         # black


def remaining_color_hex(remaining_percent: Optional[float]) -> str:
    r, g, b, _ = remaining_color_rgba(remaining_percent)
    return f"#{r:02X}{g:02X}{b:02X}"


def create_tray_icon_image(
    weekly_remaining: Optional[float],
    five_hour_remaining: Optional[float],
    ok: bool,
) -> Image.Image:
    """
    绘制双半圆托盘图标：
    - 上半圆：Gemini 每周额度剩余状态
    - 下半圆：Gemini 5小时额度剩余状态
    """
    size = 64
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    box = (3, 3, size - 4, size - 4)
    top_color = remaining_color_rgba(weekly_remaining if ok else None)
    bot_color = remaining_color_rgba(five_hour_remaining if ok else None)

    # Top semicircle (180 -> 360 degrees in Pillow coordinates)
    draw.pieslice(box, start=180, end=360, fill=top_color)
    # Bottom semicircle (0 -> 180 degrees)
    draw.pieslice(box, start=0, end=180, fill=bot_color)

    # Crisp white outer border and center horizontal divider
    draw.ellipse(box, outline=(255, 255, 255, 240), width=3)
    mid_y = size // 2
    draw.line((4, mid_y, size - 5, mid_y), fill=(255, 255, 255, 245), width=4)

    return img


class QuotaTrayApp:
    def __init__(self, demo_override: bool = False, show_on_start: bool = False) -> None:
        self.config: AppConfig = load_config()
        if demo_override:
            self.config.demo_mode = True
        self.show_on_start = show_on_start
        self.alert_engine = AlertEngine()
        self.attribution = FamilyAttributionTracker()
        self.snapshot: Optional[QuotaSnapshot] = None
        self.lock = threading.Lock()
        self.stop_event = threading.Event()
        self.refresh_event = threading.Event()
        self.ui_queue: "queue.Queue[str]" = queue.Queue()

        self.root: Optional[tk.Tk] = None
        self.status_win: Optional[tk.Toplevel] = None
        self.settings_win: Optional[tk.Toplevel] = None
        self.history_view: Optional[HistoryHeatmapWindow] = None
        self.icon: Optional[pystray.Icon] = None
        self._last_error_notified: str = ""

    def _warn_and_crit_thresholds(self) -> tuple[int, int]:
        th = sorted(self.config.thresholds)
        if not th:
            return 80, 90
        if len(th) == 1:
            return th[0], min(100, th[0] + 10)
        return th[0], th[1]

    def _extract_gemini_remaining(self, snap: QuotaSnapshot) -> tuple[Optional[float], Optional[float]]:
        """Returns (weekly_remaining_percent, five_hour_remaining_percent) for Gemini Models."""
        weekly_rem: Optional[float] = None
        five_h_rem: Optional[float] = None
        if not snap.ok or not snap.items:
            return None, None
        for item in snap.items:
            g_low = item.group.lower()
            if "claude" in g_low or "gpt" in g_low:
                continue
            w_low = item.window.lower()
            if "每周" in item.window or "week" in w_low:
                weekly_rem = item.remaining_percent
            elif "5小时" in item.window or "5h" in w_low or "5-hour" in w_low or "5 hour" in w_low:
                five_h_rem = item.remaining_percent
        return weekly_rem, five_h_rem

    def _build_tooltip(self, snap: QuotaSnapshot) -> str:
        if not snap.ok:
            if snap.error_code == "agy_not_found":
                return "Antigravity 额度提醒 - 未检测到 agy CLI（右键查看安装说明）"
            if snap.error_code == "auth_required":
                return "Antigravity 额度提醒 - 请先运行 agy 登录"
            return "Antigravity 额度提醒 - 获取失败（点击查看详情）"

        weekly_rem, five_h_rem = self._extract_gemini_remaining(snap)
        mode_tag = "[Demo] " if snap.source == "demo" else ""
        w_txt = f"{weekly_rem:.0f}%" if weekly_rem is not None else "--"
        h_txt = f"{five_h_rem:.0f}%" if five_h_rem is not None else "--"
        text = (
            f"{mode_tag}Gemini 上(周)剩 {w_txt} | 下(5h)剩 {h_txt}\n"
            f"更新: {snap.fetched_at}"
        )
        return text[:125]

    def _update_tray_visuals(self, snap: QuotaSnapshot) -> None:
        if self.icon is None:
            return
        weekly_rem, five_h_rem = self._extract_gemini_remaining(snap)
        self.icon.icon = create_tray_icon_image(weekly_rem, five_h_rem, snap.ok)
        self.icon.title = self._build_tooltip(snap)

    def _fallback_tray_notify(self, message: str, title: str) -> None:
        if self.icon is not None:
            self.icon.notify(message, title)

    def refresh_now(self, notify_alerts: bool = True) -> QuotaSnapshot:
        with self.lock:
            cfg = self.config
        snap = fetch_quota(
            configured_agy_path=cfg.agy_path,
            demo_mode=cfg.demo_mode,
        )
        with self.lock:
            self.snapshot = snap

        if snap.ok:
            self.attribution.update(snap)

        self._update_tray_visuals(snap)
        self.ui_queue.put("update_status_if_open")

        if notify_alerts:
            if snap.ok:
                self._last_error_notified = ""
                events = self.alert_engine.evaluate(snap, cfg.thresholds)
                for ev in events:
                    send_windows_notification(
                        ev.title, ev.message, self._fallback_tray_notify
                    )
            elif cfg.notify_on_error and snap.error != self._last_error_notified:
                self._last_error_notified = snap.error
                send_windows_notification(
                    "Antigravity 额度获取失败",
                    snap.error[:200],
                    self._fallback_tray_notify,
                )
        return snap

    def _polling_loop(self) -> None:
        # Initial fetch on startup
        self.refresh_now(notify_alerts=True)
        while not self.stop_event.is_set():
            interval_sec = max(MIN_INTERVAL_MINUTES, self.config.interval_minutes) * 60
            triggered = self.refresh_event.wait(timeout=interval_sec)
            if self.stop_event.is_set():
                break
            if triggered:
                self.refresh_event.clear()
            self.refresh_now(notify_alerts=True)

    # --- Tray Menu Callbacks (executed on pystray thread) ---
    def _on_menu_status(self, icon=None, item=None) -> None:
        self.ui_queue.put("show_status")

    def _on_menu_refresh(self, icon=None, item=None) -> None:
        self.refresh_event.set()

    def _on_menu_settings(self, icon=None, item=None) -> None:
        self.ui_queue.put("show_settings")

    def _on_menu_history(self, icon=None, item=None) -> None:
        self.ui_queue.put("show_history")

    def _on_menu_test_notify(self, icon=None, item=None) -> None:
        send_windows_notification(
            "Antigravity 额度提醒（测试）",
            "桌面通知正常工作！当额度达到设定阈值（如 80% / 90% / 100%）时将在此提醒。",
            self._fallback_tray_notify,
        )

    def _on_menu_quit(self, icon=None, item=None) -> None:
        self.stop_event.set()
        self.refresh_event.set()
        self.ui_queue.put("quit")

    # --- Tkinter UI (executed strictly on main thread) ---
    def _poll_ui_queue(self) -> None:
        try:
            while True:
                action = self.ui_queue.get_nowait()
                if action == "show_status":
                    self._open_status_window()
                elif action == "update_status_if_open":
                    if self.status_win is not None and self.status_win.winfo_exists():
                        self._render_status_window()
                elif action == "show_settings":
                    self._open_settings_window()
                elif action == "show_history":
                    self._open_history_window()
                elif action == "quit":
                    self._shutdown()
                    return
        except queue.Empty:
            pass

        if self.root is not None and not self.stop_event.is_set():
            self.root.after(150, self._poll_ui_queue)

    def _open_status_window(self) -> None:
        if self.status_win is not None and self.status_win.winfo_exists():
            self._render_status_window()
            self.status_win.deiconify()
            self.status_win.lift()
            self.status_win.focus_force()
            return

        win = tk.Toplevel(self.root)
        win.title("Antigravity 额度监控")
        win.geometry("600x560")
        win.minsize(540, 480)
        win.configure(bg="#F8FAFC")
        self.status_win = win
        self._render_status_window()
        win.deiconify()
        win.attributes("-topmost", True)
        win.lift()
        win.focus_force()
        win.after(400, lambda: win.winfo_exists() and win.attributes("-topmost", False))

    def _render_status_window(self) -> None:
        win = self.status_win
        if win is None or not win.winfo_exists():
            return
        for child in win.winfo_children():
            child.destroy()

        with self.lock:
            snap = self.snapshot
            cfg = self.config

        header = tk.Frame(win, bg="#0F172A", padx=16, pady=12)
        header.pack(fill="x")
        tk.Label(
            header,
            text="Antigravity 本地额度监控",
            font=("Microsoft YaHei UI", 13, "bold"),
            fg="#FFFFFF",
            bg="#0F172A",
        ).pack(anchor="w")

        sub_text = (
            f"阈值提醒: {', '.join(f'{t}%' for t in cfg.thresholds)}  |  "
            f"轮询间隔: {cfg.interval_minutes} 分钟"
        )
        if snap:
            sub_text += f"  |  上次刷新: {snap.fetched_at}"
        tk.Label(
            header,
            text=sub_text,
            font=("Microsoft YaHei UI", 9),
            fg="#CBD5E1",
            bg="#0F172A",
        ).pack(anchor="w", pady=(3, 0))

        # Pack footer BEFORE body so bottom buttons are never clipped or hidden
        footer = tk.Frame(win, bg="#E2E8F0", padx=14, pady=10)
        footer.pack(fill="x", side="bottom")

        def make_btn(parent, text, command, primary=False):
            return tk.Button(
                parent,
                text=text,
                command=command,
                font=("Microsoft YaHei UI", 9, "bold" if primary else "normal"),
                fg="#FFFFFF" if primary else "#0F172A",
                bg="#2563EB" if primary else "#FFFFFF",
                activeforeground="#FFFFFF" if primary else "#0F172A",
                activebackground="#1D4ED8" if primary else "#F1F5F9",
                relief="solid",
                bd=1,
                padx=12,
                pady=4,
                cursor="hand2",
            )

        make_btn(footer, "立即刷新", self._on_menu_refresh, primary=True).pack(side="left")
        make_btn(footer, "历史用量", self._open_history_window).pack(side="left", padx=(8, 0))
        make_btn(footer, "归属明细", self._open_attribution_dialog).pack(side="left", padx=(8, 0))
        make_btn(footer, "设置", self._open_settings_window).pack(side="left", padx=(8, 0))
        if snap and snap.raw_output:
            make_btn(
                footer,
                "原始输出",
                lambda: self._open_raw_output_dialog(snap.raw_output),
            ).pack(side="left", padx=(8, 0))
        make_btn(footer, "关闭", win.destroy).pack(side="right")

        body = tk.Frame(win, bg="#F8FAFC", padx=16, pady=12)
        body.pack(fill="both", expand=True)

        if snap is None:
            tk.Label(
                body,
                text="正在获取额度数据，请稍候...",
                font=("Microsoft YaHei UI", 10),
                bg="#F8FAFC",
                fg="#334155",
            ).pack(pady=30)
        elif not snap.ok:
            card = tk.Frame(
                body, bg="#FEF2F2", highlightbackground="#FECACA", highlightthickness=1, padx=14, pady=12
            )
            card.pack(fill="x", pady=8)
            tk.Label(
                card,
                text="暂未获取到额度数据",
                font=("Microsoft YaHei UI", 11, "bold"),
                fg="#B91C1C",
                bg="#FEF2F2",
            ).pack(anchor="w")
            tk.Label(
                card,
                text=snap.error,
                font=("Microsoft YaHei UI", 9),
                fg="#7F1D1D",
                bg="#FEF2F2",
                justify="left",
                wraplength=470,
            ).pack(anchor="w", pady=(6, 0))

            if snap.error_code == "agy_not_found":
                def copy_install() -> None:
                    win.clipboard_clear()
                    win.clipboard_append(INSTALL_CMD)
                    messagebox.showinfo("已复制", f"已复制安装命令到剪贴板：\n{INSTALL_CMD}", parent=win)

                ttk.Button(card, text="复制 agy CLI 安装命令", command=copy_install).pack(
                    anchor="w", pady=(10, 0)
                )
        else:
            weekly_rem, five_h_rem = self._extract_gemini_remaining(snap)

            # Dual-semicircle preview card
            preview_card = tk.Frame(
                body,
                bg="#FFFFFF",
                highlightbackground="#E2E8F0",
                highlightthickness=1,
                padx=14,
                pady=10,
            )
            preview_card.pack(fill="x", pady=(0, 8))

            circle_cv = tk.Canvas(
                preview_card, width=68, height=68, bg="#FFFFFF", highlightthickness=0
            )
            circle_cv.pack(side="left", padx=(0, 14))
            top_hex = remaining_color_hex(weekly_rem)
            bot_hex = remaining_color_hex(five_h_rem)
            # Tkinter Canvas angles: 0 is 3 o'clock, positive is counter-clockwise
            circle_cv.create_arc(4, 4, 64, 64, start=0, extent=180, fill=top_hex, outline="#FFFFFF", width=2)
            circle_cv.create_arc(4, 4, 64, 64, start=180, extent=180, fill=bot_hex, outline="#FFFFFF", width=2)
            circle_cv.create_line(4, 34, 64, 34, fill="#FFFFFF", width=3)

            legend_box = tk.Frame(preview_card, bg="#FFFFFF")
            legend_box.pack(side="left", fill="x", expand=True)
            tk.Label(
                legend_box,
                text=(
                    f"上半圆（每周剩余）：{f'{weekly_rem:.1f}%' if weekly_rem is not None else '--'}   "
                    f"下半圆（5小时剩余）：{f'{five_h_rem:.1f}%' if five_h_rem is not None else '--'}"
                ),
                font=("Microsoft YaHei UI", 10, "bold"),
                fg="#0F172A",
                bg="#FFFFFF",
            ).pack(anchor="w")
            tk.Label(
                legend_box,
                text="颜色规则（按剩余）：≥80% 绿  ·  ≥50% 黄  ·  >10% 红  ·  ≤10% 黑",
                font=("Microsoft YaHei UI", 8),
                fg="#64748B",
                bg="#FFFFFF",
            ).pack(anchor="w", pady=(4, 0))

            for item in snap.items:
                card = tk.Frame(
                    body,
                    bg="#FFFFFF",
                    highlightbackground="#E2E8F0",
                    highlightthickness=1,
                    padx=12,
                    pady=10,
                )
                card.pack(fill="x", pady=5)

                top_row = tk.Frame(card, bg="#FFFFFF")
                top_row.pack(fill="x")
                tk.Label(
                    top_row,
                    text=f"{item.group}（{item.window}）",
                    font=("Microsoft YaHei UI", 10, "bold"),
                    fg="#0F172A",
                    bg="#FFFFFF",
                ).pack(side="left")

                pct_color = remaining_color_hex(item.remaining_percent)
                tk.Label(
                    top_row,
                    text=f"剩余 {item.remaining_percent:.1f}% / 已用 {item.used_percent:.1f}%",
                    font=("Microsoft YaHei UI", 9, "bold"),
                    fg=pct_color,
                    bg="#FFFFFF",
                ).pack(side="right")

                # Custom canvas progress bar (shows remaining quota colored by rule)
                bar_canvas = tk.Canvas(
                    card, height=10, bg="#E2E8F0", highlightthickness=0
                )
                bar_canvas.pack(fill="x", pady=(6, 4))
                bar_canvas.update_idletasks()
                bar_width = max(bar_canvas.winfo_width(), 440)
                fill_w = int(bar_width * (item.remaining_percent / 100.0))
                bar_canvas.create_rectangle(0, 0, fill_w, 10, fill=pct_color, width=0)

                if item.reset_info:
                    tk.Label(
                        card,
                        text=f"预计重置：{item.reset_info}",
                        font=("Microsoft YaHei UI", 8),
                        fg="#64748B",
                        bg="#FFFFFF",
                    ).pack(anchor="w")

                # Family Sharing Pro attribution breakdown (me vs others)
                attr = self.attribution.get(item.bucket_key)
                if attr is not None and snap.source != "demo":
                    sep = tk.Frame(card, height=1, bg="#F1F5F9")
                    sep.pack(fill="x", pady=(6, 5))

                    parts = [
                        f"我(本机) {attr.my_used_percent:.1f}%",
                        f"别人/其他设备 {attr.others_used_percent:.1f}%",
                    ]
                    if attr.baseline_used_percent > 0:
                        parts.append(f"启动监控前已用 {attr.baseline_used_percent:.1f}%")
                    if attr.my_calls > 0:
                        parts.append(f"本机调用 {attr.my_calls} 次")

                    tk.Label(
                        card,
                        text="家庭共享归属（估算）：" + "  ·  ".join(parts),
                        font=("Microsoft YaHei UI", 8),
                        fg="#334155",
                        bg="#FFFFFF",
                    ).pack(anchor="w")

                    # Mini stacked bar for consumed portion (blue=me, orange=others, slate=baseline)
                    total_used = max(
                        0.01,
                        attr.my_used_percent
                        + attr.others_used_percent
                        + attr.baseline_used_percent,
                    )
                    if item.used_percent > 0:
                        sbar = tk.Canvas(
                            card, height=6, bg="#F1F5F9", highlightthickness=0
                        )
                        sbar.pack(fill="x", pady=(3, 0))
                        sbar.update_idletasks()
                        sw = max(sbar.winfo_width(), 440)
                        x = 0
                        w_me = int(sw * (attr.my_used_percent / total_used))
                        w_oth = int(sw * (attr.others_used_percent / total_used))
                        w_base = max(0, sw - w_me - w_oth) if attr.baseline_used_percent > 0 else 0
                        if w_me > 0:
                            sbar.create_rectangle(x, 0, x + w_me, 6, fill="#2563EB", width=0)
                            x += w_me
                        if w_oth > 0:
                            sbar.create_rectangle(x, 0, x + w_oth, 6, fill="#F97316", width=0)
                            x += w_oth
                        if w_base > 0:
                            sbar.create_rectangle(x, 0, x + w_base, 6, fill="#CBD5E1", width=0)

            if snap.source != "demo":
                tk.Label(
                    body,
                    text="注：蓝色=我(本机) · 橙色=别人/其他设备 · 灰色=启动监控前已用（下次重置后归零）。",
                    font=("Microsoft YaHei UI", 8),
                    fg="#64748B",
                    bg="#F8FAFC",
                ).pack(anchor="w", pady=(4, 0))

    def _open_history_window(self) -> None:
        if self.root is None:
            return
        if self.history_view is None:
            self.history_view = HistoryHeatmapWindow(self.root)
        self.history_view.open()

    def _open_raw_output_dialog(self, raw_text: str) -> None:
        dlg = tk.Toplevel(self.root)
        dlg.title("agy usage 原始输出")
        dlg.geometry("560x360")
        txt = scrolledtext.ScrolledText(dlg, font=("Consolas", 9), wrap="word")
        txt.pack(fill="both", expand=True, padx=10, pady=10)
        txt.insert("1.0", raw_text)
        txt.configure(state="disabled")

    def _open_attribution_dialog(self) -> None:
        dlg = tk.Toplevel(self.root)
        dlg.title("家庭共享 Pro 消耗归属明细（估算）")
        dlg.geometry("560x380")
        txt = scrolledtext.ScrolledText(dlg, font=("Microsoft YaHei UI", 9), wrap="word")
        txt.pack(fill="both", expand=True, padx=10, pady=10)

        lines = [
            "统计原理：每次刷新比对 `agy usage` 额度变化与本机 Antigravity 日志。",
            "• 刷新间隔内本机有 Gemini 调用 → 计入「我（本机）」",
            "• 刷新间隔内本机无 Gemini 调用 → 计入「别人 / 其他设备」",
            "• 监控启动前已消耗的存量额度 → 标记为「启动监控前已用」，下次重置后自动归零。",
            "=" * 56,
            "",
        ]
        all_attr = self.attribution.get_all()
        if not all_attr:
            lines.append("暂无归属记录，请先刷新一次实时额度。")
        else:
            for key, attr in all_attr.items():
                lines.append(f"【{key.replace('::', ' - ')}】（重置：{attr.reset_info or '未知'}）")
                lines.append(
                    f"  我(本机): {attr.my_used_percent:.1f}%（本机调用 {attr.my_calls} 次） | "
                    f"别人/其他设备: {attr.others_used_percent:.1f}% | "
                    f"启动监控前已用: {attr.baseline_used_percent:.1f}%"
                )
                if attr.events:
                    lines.append("  最近消耗记录：")
                    for ev in reversed(attr.events[-12:]):
                        who = "我(本机)" if ev.get("owner") == "me" else "别人/其他设备"
                        calls_s = f"（本机 {ev.get('local_calls', 0)} 次调用）" if ev.get("owner") == "me" else "（本机无调用）"
                        lines.append(f"    {ev.get('time')}  消耗 +{ev.get('delta_percent', 0):.1f}%  → {who}{calls_s}")
                else:
                    lines.append("  （本周期监控以来暂无新增额度消耗）")
                lines.append("")

        txt.insert("1.0", "\n".join(lines))
        txt.configure(state="disabled")

    def _open_settings_window(self) -> None:
        if self.settings_win is not None and self.settings_win.winfo_exists():
            self.settings_win.deiconify()
            self.settings_win.lift()
            self.settings_win.focus_force()
            return

        win = tk.Toplevel(self.root)
        win.title("额度提醒设置")
        win.geometry("460x375")
        win.resizable(False, False)
        self.settings_win = win

        with self.lock:
            cfg = self.config

        frame = tk.Frame(win, padx=18, pady=16)
        frame.pack(fill="both", expand=True)

        tk.Label(frame, text="提醒阈值（百分比，逗号分隔，如 80, 90, 100）：").pack(anchor="w")
        th_var = tk.StringVar(value=", ".join(str(t) for t in cfg.thresholds))
        ttk.Entry(frame, textvariable=th_var, width=42).pack(fill="x", pady=(4, 10))

        tk.Label(frame, text=f"后台刷新间隔（分钟，最小 {MIN_INTERVAL_MINUTES} 分钟）：").pack(anchor="w")
        interval_var = tk.StringVar(value=str(cfg.interval_minutes))
        ttk.Entry(frame, textvariable=interval_var, width=42).pack(fill="x", pady=(4, 10))

        tk.Label(frame, text="自定义 agy.exe 路径（留空则自动查找）：").pack(anchor="w")
        agy_var = tk.StringVar(value=cfg.agy_path)
        ttk.Entry(frame, textvariable=agy_var, width=42).pack(fill="x", pady=(4, 10))

        autostart_var = tk.BooleanVar(value=is_autostart_enabled())
        ttk.Checkbutton(
            frame, text="开机自启动（登录后自动静默运行在系统托盘）", variable=autostart_var
        ).pack(anchor="w", pady=(2, 4))

        demo_var = tk.BooleanVar(value=cfg.demo_mode)
        ttk.Checkbutton(
            frame, text="启用 Demo 模拟数据模式（用于测试界面与阈值通知）", variable=demo_var
        ).pack(anchor="w", pady=(2, 4))

        err_notify_var = tk.BooleanVar(value=cfg.notify_on_error)
        ttk.Checkbutton(
            frame, text="获取额度失败时弹出桌面提醒", variable=err_notify_var
        ).pack(anchor="w", pady=(0, 12))

        def on_reset_alerts() -> None:
            self.alert_engine.reset_state()
            messagebox.showinfo("已重置", "已清除历史提醒记录，下次刷新若超阈值将重新提醒。", parent=win)

        def on_save() -> None:
            try:
                parsed_th = [
                    int(x.strip().rstrip("%"))
                    for x in th_var.get().split(",")
                    if x.strip()
                ]
                parsed_th = sorted({t for t in parsed_th if 1 <= t <= 100})
                if not parsed_th:
                    raise ValueError("请至少填写一个 1~100 之间的阈值。")
                parsed_interval = int(interval_var.get().strip())
                if parsed_interval < MIN_INTERVAL_MINUTES:
                    raise ValueError(f"刷新间隔不能小于 {MIN_INTERVAL_MINUTES} 分钟。")
            except ValueError as exc:
                messagebox.showerror("参数无效", str(exc), parent=win)
                return

            new_cfg = AppConfig(
                thresholds=parsed_th,
                interval_minutes=parsed_interval,
                agy_path=agy_var.get().strip(),
                notify_on_error=err_notify_var.get(),
                demo_mode=demo_var.get(),
            ).normalized()
            save_config(new_cfg)
            try:
                set_autostart(autostart_var.get())
            except Exception as exc:
                messagebox.showwarning("开机自启设置失败", f"配置已保存，但更新开机自启失败：{exc}", parent=win)
            with self.lock:
                self.config = new_cfg
            self.refresh_event.set()
            win.destroy()

        btn_row = tk.Frame(frame)
        btn_row.pack(fill="x", pady=(8, 0))
        ttk.Button(btn_row, text="重置已提醒记录", command=on_reset_alerts).pack(side="left")
        ttk.Button(btn_row, text="取消", command=win.destroy).pack(side="right")
        ttk.Button(btn_row, text="保存并刷新", command=on_save).pack(side="right", padx=(0, 8))

    def _shutdown(self) -> None:
        if self.icon is not None:
            try:
                self.icon.stop()
            except Exception:
                pass
        if self.root is not None:
            try:
                self.root.quit()
                self.root.destroy()
            except Exception:
                pass

    def run(self) -> None:
        self.root = tk.Tk()
        self.root.withdraw()

        menu = pystray.Menu(
            pystray.MenuItem("查看详细额度", self._on_menu_status, default=True),
            pystray.MenuItem("历史用量与热力图", self._on_menu_history),
            pystray.MenuItem("立即刷新", self._on_menu_refresh),
            pystray.MenuItem("设置阈值与间隔...", self._on_menu_settings),
            pystray.MenuItem("测试桌面通知", self._on_menu_test_notify),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("退出", self._on_menu_quit),
        )
        initial_img = create_tray_icon_image(None, None, ok=False)
        self.icon = pystray.Icon(
            "agy-quota-tray",
            initial_img,
            "Antigravity 额度提醒 - 正在初始化...",
            menu,
        )
        self.icon.run_detached()

        worker = threading.Thread(target=self._polling_loop, daemon=True)
        worker.start()

        if self.show_on_start:
            self.ui_queue.put("show_status")

        self.root.after(150, self._poll_ui_queue)
        self.root.mainloop()


def run_check_once(demo_mode: bool = False) -> int:
    cfg = load_config()
    if demo_mode:
        cfg.demo_mode = True
    snap = fetch_quota(configured_agy_path=cfg.agy_path, demo_mode=cfg.demo_mode)
    if not snap.ok:
        print(f"[ERROR] ({snap.error_code}) {snap.error}")
        return 1

    print(f"Fetched at: {snap.fetched_at} (source: {snap.source})")
    for item in snap.items:
        reset_s = f" | reset: {item.reset_info}" if item.reset_info else ""
        print(
            f" - {item.group} [{item.window}]: used {item.used_percent:.1f}% "
            f"(remaining {item.remaining_percent:.1f}%){reset_s}"
        )

    engine = AlertEngine()
    events = engine.evaluate(snap, cfg.thresholds)
    for ev in events:
        print(f"[ALERT >= {ev.threshold}%] {ev.title}: {ev.message}")
        send_windows_notification(ev.title, ev.message)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Antigravity 本地额度监控与 Windows 系统托盘提醒工具"
    )
    parser.add_argument(
        "--demo",
        action="store_true",
        help="使用模拟额度数据启动（便于测试托盘界面与桌面通知）",
    )
    parser.add_argument(
        "--check-once",
        action="store_true",
        help="单次检查额度并在超阈值时发送桌面通知后退出",
    )
    parser.add_argument(
        "--show",
        action="store_true",
        help="启动时立即弹出额度监控窗口",
    )
    args = parser.parse_args()

    if args.check_once:
        return run_check_once(demo_mode=args.demo)

    app = QuotaTrayApp(demo_override=args.demo, show_on_start=args.show)
    app.run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
