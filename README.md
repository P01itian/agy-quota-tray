# Antigravity 额度监控（Windows 双半圆托盘工具）

基于官方 Antigravity CLI（`agy usage --json`）的本地 Windows 托盘常驻监控与桌面提醒工具，专注监控 **Gemini Models** 的每周额度与 5 小时额度。

## 功能特性

- **双半圆动态托盘图标**：
  - **上半圆**：Gemini 每周额度剩余状态
  - **下半圆**：Gemini 5 小时额度剩余状态
  - **按剩余额度自动变色**：`≥ 80%` 绿 · `≥ 50%` 黄 · `> 10%` 红 · `≤ 10%` 黑
- **家庭共享 Pro 归属拆分（我 vs 别人/其他设备）**：
  - 每次刷新比对额度变化与本机 Antigravity 只读日志，将本机无调用时段的额度消耗归入「别人/其他设备」，本机活跃时段归入「我（本机）」，支持查看「归属明细」流水。
- **历史用量 & GitHub 风格贡献热力图**：
  - 内置近 26 周（半年）GitHub 风格热力图，支持「综合活跃（绿）」「本机调用（蓝）」「别人消耗（橙）」3 种视角切换、鼠标悬停查看当日详情与近期每日明细表，并自动只读回填本机历史活跃天数。
- **开机自启动与后台静默常驻**：
  - 支持在设置窗口一键开关 Windows 开机自启；关闭主窗口后自动在系统托盘后台定时轮询。
- **自动过滤第三方分组 & 阈值防打扰通知**：
  - 忽略 `Claude and GPT models` 分组；默认在已用达到 `80%`、`90%`、`100%` 时发送 Windows 原生 Toast 通知。

## 前置准备

1. 安装 Python 3.10+ 并安装依赖：
   ```powershell
   python -m venv .venv
   .\.venv\Scripts\pip.exe install -r requirements.txt
   ```
2. 安装并登录官方 Antigravity CLI（`agy`）：
   ```powershell
   irm https://antigravity.google/cli/install.ps1 | iex
   agy
   ```

## 快速启动

- **正式启动（弹出窗口 + 托盘常驻）**：双击 `start.bat`
- **模拟数据体验**：双击 `start_demo.bat`
- **开机自启**：在设置窗口勾选「开机自启动」，或在 PowerShell 运行 `.\setup_autostart.ps1`（取消自启加 `-Remove`）
