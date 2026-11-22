"""系统代理接管（Windows）与降级实现。

接管方式与 Go 版启动器一致：备份 HKCU Internet Settings 的三个值，写入本地
代理，再广播 InternetSetOptionRef + WM_SETTINGCHANGE，让 steamwebhelper
（CEF）无需重启就读到新配置；退出时按备份原样还原。
"""

from __future__ import annotations

import ctypes
import json
import os
import sys
from pathlib import Path

from .utils import log

IS_WINDOWS = os.name == "nt"

IE_KEY = r"Software\Microsoft\Windows\CurrentVersion\Internet Settings"
BACKUP_NAME = "proxy-backup-windows.json"

HWND_BROADCAST = 0xFFFF
WM_SETTINGCHANGE = 0x001A
SMTO_ABORTIFHUNG = 0x0002


def _backup_path(root: Path) -> Path:
    return root / BACKUP_NAME


if IS_WINDOWS:
    import winreg  # noqa: F401  (仅 Windows 存在)

    def _read(name: str):
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, IE_KEY) as key:
                value, _ = winreg.QueryValueEx(key, name)
                return value
        except OSError:
            return None

    def _write(name: str, value, kind: int) -> None:
        with winreg.CreateKeyEx(
            winreg.HKEY_CURRENT_USER, IE_KEY, 0, winreg.KEY_SET_VALUE
        ) as key:
            winreg.SetValueEx(key, name, 0, kind, value)

    def _delete(name: str) -> None:
        try:
            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER, IE_KEY, 0, winreg.KEY_SET_VALUE
            ) as key:
                winreg.DeleteValue(key, name)
        except OSError:
            pass

    def refresh() -> None:
        try:
            wininet = ctypes.WinDLL("wininet.dll")
            wininet.InternetSetOptionW(0, 39, 0, 0)  # SETTINGS_CHANGED
            wininet.InternetSetOptionW(0, 37, 0, 0)  # REFRESH
            user32 = ctypes.WinDLL("user32.dll")
            result = ctypes.c_size_t()
            user32.SendMessageTimeoutW(
                HWND_BROADCAST,
                WM_SETTINGCHANGE,
                0,
                ctypes.c_wchar_p("Internet Settings"),
                SMTO_ABORTIFHUNG,
                2000,
                ctypes.byref(result),
            )
        except OSError as exc:  # pragma: no cover - 只在异常环境触发
            log().warning("刷新系统代理失败: %s", exc)

    def current_server() -> str:
        enabled = _read("ProxyEnable")
        server = _read("ProxyServer") or ""
        try:
            on = int(enabled or 0) != 0
        except (TypeError, ValueError):
            on = False
        return server if on and server else ""

    def apply(root: Path, listen: str, bypass: list[str]) -> None:
        backup = {
            "enable": _read("ProxyEnable"),
            "server": _read("ProxyServer"),
            "override": _read("ProxyOverride"),
        }
        try:
            _backup_path(root).write_text(
                json.dumps(backup, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
            )
        except OSError as exc:
            log().warning("写入代理备份失败: %s", exc)

        override = "<local>"
        for item in bypass:
            item = (item or "").strip()
            if item:
                override += ";" + item
        _write("ProxyEnable", 1, winreg.REG_DWORD)
        _write("ProxyServer", listen, winreg.REG_SZ)
        _write("ProxyOverride", override, winreg.REG_SZ)
        refresh()

    def restore(root: Path) -> None:
        path = _backup_path(root)
        if not path.exists():
            return
        try:
            backup = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        for name, kind in (
            ("ProxyEnable", winreg.REG_DWORD),
            ("ProxyServer", winreg.REG_SZ),
            ("ProxyOverride", winreg.REG_SZ),
        ):
            key = {"ProxyEnable": "enable", "ProxyServer": "server", "ProxyOverride": "override"}[name]
            value = backup.get(key)
            if value is None:
                _delete(name)
            else:
                _write(name, value, kind)
        refresh()
        try:
            path.unlink()
        except OSError:
            pass

else:  # pragma: no cover - SteamOS 走 Go 启动器，这里只保证代码可跑

    def refresh() -> None:
        return None

    def current_server() -> str:
        return os.environ.get("http_proxy", "")

    def apply(root: Path, listen: str, bypass: list[str]) -> None:
        log().info("当前平台不做系统级代理接管，仅对启动的 Steam 生效")

    def restore(root: Path) -> None:
        return None


def proxy_env(listen: str, bypass: list[str]) -> dict[str, str]:
    """给 Steam 子进程的环境变量：显式代理 + 完整 NO_PROXY（下载直连）。"""
    proxy = "http://" + listen
    no_proxy = ",".join(x for x in bypass if x)
    return {
        "HTTP_PROXY": proxy,
        "http_proxy": proxy,
        "HTTPS_PROXY": proxy,
        "https_proxy": proxy,
        "ALL_PROXY": proxy,
        "all_proxy": proxy,
        "NO_PROXY": no_proxy,
        "no_proxy": no_proxy,
    }

    # 注：Windows 不区分大小写，重复键无副作用；Linux 下两者都覆盖。


if sys.platform.startswith("win"):
    log().debug("系统代理模块使用 Windows 注册表实现")
