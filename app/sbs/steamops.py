"""Steam 进程发现、启动、重启（Windows 用 Toolhelp32，Linux 用 /proc）。"""

from __future__ import annotations

import ctypes
import os
import subprocess
import sys
from pathlib import Path
from typing import Sequence

from . import sysproxy
from .utils import log

IS_WINDOWS = os.name == "nt"


def _steam_env(listen: str, bypass: list[str]) -> dict[str, str]:
    env = dict(os.environ)
    for key in list(env):
        if key.lower() in ("http_proxy", "https_proxy", "all_proxy", "no_proxy"):
            env.pop(key, None)
    env.update(sysproxy.proxy_env(listen, bypass))
    return env


if IS_WINDOWS:
    TH32CS_SNAPPROCESS = 0x00000002
    MAX_PATH = 260
    PROCESS_TERMINATE = 0x0001

    class PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [
            ("dwSize", ctypes.c_uint32),
            ("cntUsage", ctypes.c_uint32),
            ("th32ProcessID", ctypes.c_uint32),
            ("th32DefaultHeapID", ctypes.c_void_p),
            ("th32ModuleID", ctypes.c_uint32),
            ("cntThreads", ctypes.c_uint32),
            ("th32ParentProcessID", ctypes.c_uint32),
            ("pcPriClassBase", ctypes.c_long),
            ("dwFlags", ctypes.c_uint32),
            ("szExeFile", ctypes.c_wchar * MAX_PATH),
        ]

    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _kernel32.CreateToolhelp32Snapshot.restype = ctypes.c_void_p
    _kernel32.OpenProcess.restype = ctypes.c_void_p

    def _iter_processes():
        snapshot = _kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
        if not snapshot or snapshot == ctypes.c_void_p(-1).value:
            return
        try:
            entry = PROCESSENTRY32W()
            entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
            ok = _kernel32.Process32FirstW(
                ctypes.c_void_p(snapshot), ctypes.byref(entry)
            )
            while ok:
                yield int(entry.th32ProcessID), str(entry.szExeFile).lower()
                entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
                ok = _kernel32.Process32NextW(
                    ctypes.c_void_p(snapshot), ctypes.byref(entry)
                )
        finally:
            _kernel32.CloseHandle(ctypes.c_void_p(snapshot))

    def _terminate(pid: int) -> bool:
        handle = _kernel32.OpenProcess(PROCESS_TERMINATE, False, pid)
        if not handle:
            return False
        try:
            return bool(_kernel32.TerminateProcess(ctypes.c_void_p(handle), 1))
        finally:
            _kernel32.CloseHandle(ctypes.c_void_p(handle))

    def detect_steam() -> str:
        import winreg

        candidates: list[str] = []
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam") as key:
                candidates.append(str(winreg.QueryValueEx(key, "SteamExe")[0]).strip('"'))
        except OSError:
            pass
        for hive in (winreg.HKEY_LOCAL_MACHINE,):
            for sub in (r"SOFTWARE\WOW6432Node\Valve\Steam", r"SOFTWARE\Valve\Steam"):
                try:
                    with winreg.OpenKey(hive, sub) as key:
                        install = str(winreg.QueryValueEx(key, "InstallPath")[0])
                        candidates.append(os.path.join(install, "steam.exe"))
                except OSError:
                    continue
        candidates += [
            r"C:\Program Files (x86)\Steam\steam.exe",
            r"C:\Program Files\Steam\steam.exe",
        ]
        for item in candidates:
            if item and Path(item).is_file():
                return item
        return ""

else:  # pragma: no cover - SteamOS

    def _iter_processes():
        for pid_dir in Path("/proc").glob("[0-9]*"):
            try:
                name = (pid_dir / "comm").read_text(encoding="utf-8").strip().lower()
            except OSError:
                continue
            yield int(pid_dir.name), name

    def _terminate(pid: int) -> bool:
        try:
            os.kill(pid, 9)
            return True
        except OSError:
            return False

    def detect_steam() -> str:
        for item in ("/usr/bin/steam", "/usr/games/steam", str(Path.home() / ".steam/steam/steam.sh")):
            if Path(item).is_file():
                return item
        return ""


def steam_pids() -> list[int]:
    return [pid for pid, name in _iter_processes() if name in ("steam.exe", "steam")]


def webhelper_pids() -> list[int]:
    return [pid for pid, name in _iter_processes() if name == "steamwebhelper.exe"]


def is_running() -> bool:
    return bool(steam_pids())


def kill_steam() -> int:
    killed = sum(1 for pid in steam_pids() + webhelper_pids() if _terminate(pid))
    if killed:
        log().info("已结束 %d 个 Steam 进程", killed)
    return killed


def kill_web_helpers() -> int:
    pids = webhelper_pids()
    killed = sum(1 for pid in pids if _terminate(pid))
    if killed:
        log().info("已结束 %d 个 steamwebhelper", killed)
    return killed


class SteamLauncher:
    """负责启动 Steam 并记住自己启动的那个进程。"""

    def __init__(self) -> None:
        self._proc: subprocess.Popen | None = None
        self.path = ""

    def launch(self, listen: str, bypass: list[str], steam_path: str = "",
               args: Sequence[str] = ()) -> str:
        path = steam_path or self.path or detect_steam()
        if not path:
            raise RuntimeError("未在注册表或常见路径找到 steam.exe")
        kwargs = {}
        if IS_WINDOWS:
            kwargs["creationflags"] = 0x00000008  # DETACHED_PROCESS
        self._proc = subprocess.Popen(
            [path, *args], env=_steam_env(listen, bypass), close_fds=True, **kwargs
        )
        self.path = path
        log().info("已启动 Steam: %s (pid=%s)", path, self._proc.pid)
        return path

    def restart(self, listen: str, bypass: list[str]) -> tuple[str, int]:
        killed = kill_steam()
        if killed:
            import time

            time.sleep(0.8)
        return self.launch(listen, bypass), killed

    def stop(self) -> None:
        proc, self._proc = self._proc, None
        if proc and proc.poll() is None:
            try:
                proc.terminate()
            except OSError:
                pass

    def alive(self) -> bool:
        return bool(self._proc and self._proc.poll() is None)


def open_path(path: str) -> None:
    """用系统默认方式打开文件/目录（关于页里打开二维码所在目录用不到，留给调试）。"""
    if IS_WINDOWS:
        os.startfile(path)  # type: ignore[attr-defined]
    else:
        subprocess.Popen(["xdg-open", path])


if sys.platform.startswith("linux"):  # pragma: no cover
    log().debug("Steam 进程管理使用 /proc 实现")
