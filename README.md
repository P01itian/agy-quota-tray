# Antigravity 额度监控（Windows 双半圆托盘工具）

基于官方 Antigravity CLI（`agy usage --json`）的本地 Windows 托盘常驻监控与桌面提醒工具，专注监控 **Gemini Models** 的每周额度与 5 小时额度。

## 功能特性

- **双半圆动态托盘图标**：
  - **上半圆**：Gemini 每周额度剩余状态
  - **下半圆**：Gemini 5 小时额度剩余状态
  - **按剩余额度自动变色**：`≥ 80%` 绿 · `≥ 50%` 黄 · `> 10%` 红 · `≤ 10%` 黑
- **自动过滤第三方分组**：忽略 `Claude and GPT models` 分组，不干扰 Gemini 监控颜色与提醒。
- **阈值防打扰通知**：默认在已用达到 `80%`、`90%`、`100%` 时发送 Windows 原生 Toast 通知，同一重置周期内不重复刷屏。
- **详情与设置界面**：启动即弹出状态窗口（支持双半圆大图预览、进度条、倒计时重置时间），右键托盘可随时打开面板、立即刷新或自定义阈值与轮询间隔（最小 5 分钟）。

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
- **开机自启**：在 PowerShell 运行 `.\setup_autostart.ps1`（取消自启加 `-Remove`）
