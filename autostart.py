from __future__ import annotations

import os
import sys
from pathlib import Path

from config import APP_DIR

RUN_REG_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_VALUE_NAME = "AntigravityQuotaTray"


def _build_launch_command() -> str:
    venv_pythonw = APP_DIR / ".venv" / "Scripts" / "pythonw.exe"
    if venv_pythonw.is_file():
        exe = str(venv_pythonw)
    else:
        exe = sys.executable
    script = str(APP_DIR / "tray_app.py")
    return f'"{exe}" "{script}"'


def _legacy_shortcut_path() -> Path:
    appdata = os.environ.get("APPDATA", "")
    return (
        Path(appdata)
        / "Microsoft"
        / "Windows"
        / "Start Menu"
        / "Programs"
        / "Startup"
        / "Antigravity Quota Reminder.lnk"
    )


def is_autostart_enabled() -> bool:
    if os.name != "nt":
        return False
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_REG_PATH, 0, winreg.KEY_READ) as key:
            val, _ = winreg.QueryValueEx(key, RUN_VALUE_NAME)
            if val:
                return True
    except FileNotFoundError:
        pass
    except Exception:
        pass
    return _legacy_shortcut_path().is_file()


def set_autostart(enabled: bool) -> bool:
    if os.name != "nt":
        return False
    import winreg

    # Clean up legacy startup shortcut to prevent double-launching on boot
    legacy = _legacy_shortcut_path()
    if legacy.is_file():
        try:
            legacy.unlink()
        except OSError:
            pass

    with winreg.OpenKey(
        winreg.HKEY_CURRENT_USER,
        RUN_REG_PATH,
        0,
        winreg.KEY_SET_VALUE | winreg.KEY_READ,
    ) as key:
        if enabled:
            winreg.SetValueEx(
                key, RUN_VALUE_NAME, 0, winreg.REG_SZ, _build_launch_command()
            )
            return True
        else:
            try:
                winreg.DeleteValue(key, RUN_VALUE_NAME)
            except FileNotFoundError:
                pass
            return True
