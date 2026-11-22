"""开机自启：Windows 写 HKCU Run，Linux 写 autostart desktop 文件。"""

from __future__ import annotations

import os
import sys
from pathlib import Path

RUN_NAME = "Steam Boost Chain"


def _exe_command() -> str:
    if getattr(sys, "frozen", False):
        exe = Path(sys.executable).resolve()
    else:
        exe = Path(sys.executable).resolve()
    return f'"{exe}" -autostart'


if os.name == "nt":
    import winreg

    RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"

    def is_enabled() -> bool:
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
                value, _ = winreg.QueryValueEx(key, RUN_NAME)
                return "steam-boost-chain" in str(value).lower()
        except OSError:
            return False

    def set_enabled(enabled: bool) -> None:
        if enabled:
            with winreg.CreateKeyEx(
                winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE
            ) as key:
                winreg.SetValueEx(key, RUN_NAME, 0, winreg.REG_SZ, _exe_command())
            return
        try:
            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE
            ) as key:
                winreg.DeleteValue(key, RUN_NAME)
        except OSError:
            pass

else:  # pragma: no cover - SteamOS 用 Go 启动器
    DESKTOP = Path.home() / ".config" / "autostart" / "steam-boost-chain.desktop"

    def is_enabled() -> bool:
        return DESKTOP.is_file()

    def set_enabled(enabled: bool) -> None:
        if not enabled:
            try:
                DESKTOP.unlink()
            except OSError:
                pass
            return
        DESKTOP.parent.mkdir(parents=True, exist_ok=True)
        DESKTOP.write_text(
            "[Desktop Entry]\n"
            "Type=Application\n"
            "Name=Steam Boost Chain\n"
            "Comment=Steam 网页走代理，下载保持直连\n"
            f"Exec={_exe_command()}\n"
            "X-GNOME-Autostart-enabled=true\n",
            encoding="utf-8",
        )
