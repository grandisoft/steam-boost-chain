"""应用上下文：核心进程、配置、系统代理与 Steam 操作的唯一入口。

页面只跟这里打交道，不直接碰 HTTP 或注册表，方便单点控制与排错。
"""

from __future__ import annotations

import os
import subprocess
import time
from pathlib import Path
from typing import Any

from PySide6.QtCore import QObject, Signal

from . import autostart, coreapi, ludonimbus, paths, steamops, sysproxy, utils
from .dns_split import DnsSplit


class AppContext(QObject):
    eventsUpdated = Signal(object)
    configUpdated = Signal(object)
    configFailed = Signal(str)
    toast = Signal(str, bool)
    stateChanged = Signal()

    def __init__(self, root: Path, skip_system_proxy: bool = False) -> None:
        super().__init__()
        self.root = root
        self.skip_system_proxy = skip_system_proxy
        self.started_at = time.monotonic()
        self.config: dict[str, Any] = {}
        self.stats: dict[str, Any] = {}
        self.events: list[dict[str, Any]] = []
        self.proxy_configured = False
        self.core_alive = False
        self.steam = steamops.SteamLauncher()
        self.steam_pre_existing = False
        self.dns = DnsSplit(self)

        self._pending_autostart: bool | None = None
        self._core = coreapi.CoreProcess(paths.core_path(), paths.config_path())
        self.client = coreapi.CoreClient("127.0.0.1:18889", self)
        self.client.updated.connect(self._on_api)
        self.client.failed.connect(self._on_api_error)

    # ---------------- 生命周期 ----------------
    def _read_config_file(self) -> dict[str, Any]:
        try:
            import json

            return dict(json.loads(paths.config_path().read_text(encoding="utf-8")))
        except (OSError, ValueError):
            return {}

    def boot(self) -> bool:
        core = paths.core_path()
        if not core.is_file():
            utils.log().error("找不到核心程序: %s", core)
            return False
        # 先按磁盘上的配置找到控制端口，再启动核心；首次运行时核心会写出默认配置
        control = str(self._read_config_file().get("controlListen") or "127.0.0.1:18889")
        self.client.control = control
        self._core.start()
        if not coreapi.wait_healthy(control):
            utils.log().error("核心未在超时时间内就绪")
            return False
        # 核心就绪后才能拿到配置（首次运行由核心写出默认 config.json）
        self.config = self._fetch_config(control)
        self.client.control = self.control_addr()
        self.core_alive = True

        if self.skip_system_proxy:
            utils.log().info("已跳过系统代理设置")
        else:
            self._apply_proxy()

        self.steam_pre_existing = steamops.is_running()
        self.stateChanged.emit()
        self._autostart_dns()
        self._autostart_cloudsave()
        return True

    def _autostart_dns(self) -> None:
        """分路解析插件勾了「随程序启动」就跟着起来，失败只记日志不弹框。"""
        try:
            if not self.dns.settings.get("autoStart"):
                return
            if self.dns.binary_path() is None or self.dns.running("main"):
                return
            self.dns.start()
        except Exception as exc:  # noqa: BLE001
            utils.log().warning("分路解析自启失败: %s", exc)
            self.toast.emit(f"分路解析未能自动启动：{exc}", True)

    def _autostart_cloudsave(self) -> None:
        """云存档+ 勾了「随程序启动」就把 Ludonimbus 拉起来。

        它有自己的托盘和生命周期，本程序退出时不去关它——那是用户的应用。
        """
        try:
            if ludonimbus.autostart(self.config):
                utils.log().info("已按设置启动 Ludonimbus")
        except Exception as exc:  # noqa: BLE001
            utils.log().warning("云存档自启失败: %s", exc)

    def shutdown(self) -> None:
        try:
            self.dns.stop()
            self.steam.stop()
        finally:
            if self.proxy_configured:
                try:
                    sysproxy.restore(self.root)
                    utils.log().info("系统代理已恢复")
                except Exception as exc:  # noqa: BLE001
                    utils.log().warning("恢复系统代理失败: %s", exc)
                self.proxy_configured = False
            self._core.stop()

    def uptime_ms(self) -> int:
        return int((time.monotonic() - self.started_at) * 1000)

    # ---------------- 配置 ----------------
    def _fetch_config(self, control: str) -> dict[str, Any]:
        try:
            data = coreapi._request(control, "GET", "/api/config")
            return dict(data.get("config") or {})
        except Exception as exc:  # noqa: BLE001
            utils.log().error("读取配置失败: %s", exc)
            return {}

    def control_addr(self) -> str:
        return str(self.config.get("controlListen") or "127.0.0.1:18889")

    @property
    def listen(self) -> str:
        return str(self.config.get("listen") or "127.0.0.1:18888")

    @property
    def bypass(self) -> list[str]:
        return [str(x) for x in (self.config.get("bypass") or [])]

    def refresh_config(self) -> None:
        self.client.get("config", "/api/config")

    def refresh_events(self) -> None:
        if self.core_alive:
            self.client.get("events", "/api/events")

    @property
    def plugins_dir(self) -> Path:
        """插件目录：优先用核心回报的路径（跟 config.json 同级）。"""
        raw = str(self.config.get("pluginsDir") or "")
        return Path(raw) if raw else self.root / "plugins"

    def open_plugins_dir(self) -> None:
        target = self.plugins_dir
        try:
            target.mkdir(parents=True, exist_ok=True)
            if os.name == "nt":
                os.startfile(str(target))  # type: ignore[attr-defined]
            else:
                subprocess.Popen(["xdg-open", str(target)])
        except OSError as exc:
            self.toast.emit(f"打开插件目录失败：{exc}", True)

    def rescan_plugins(self) -> None:
        self.client.post("rescan", "/api/plugins/rescan", {})

    def save_patch(self, patch: dict[str, Any], autostart_toggle: bool | None = None) -> None:
        self._pending_autostart = autostart_toggle
        self.client.put("config", "/api/config", patch)

    def _on_api(self, kind: str, payload: object) -> None:
        if kind == "config":
            data = dict(payload or {})
            cfg = data.get("config")
            if isinstance(cfg, dict):
                old_listen = self.listen
                old_bypass = self.bypass
                self.config = cfg
                self.dns.reload()
                if self._pending_autostart is not None:
                    try:
                        autostart.set_enabled(bool(self._pending_autostart))
                        self.config["autostart"] = bool(self._pending_autostart)
                    except OSError as exc:
                        self.toast.emit(f"配置已保存，但设置开机自启失败：{exc}", True)
                    self._pending_autostart = None
                if (self.listen != old_listen or self.bypass != old_bypass) and self.proxy_configured:
                    self._apply_proxy()
                self.configUpdated.emit(self.config)
                self.stateChanged.emit()
            else:
                self.configFailed.emit(str(data.get("error") or "保存失败"))
        elif kind == "events":
            data = dict(payload or {})
            self.events = list(data.get("events") or [])
            self.stats = dict(data.get("stats") or {})
            self.eventsUpdated.emit(data)
        elif kind == "rescan":
            data = dict(payload or {})
            if not data.get("ok"):
                self.toast.emit(f"重新扫描失败：{data.get('error') or '未知错误'}", True)
                return
            cfg = data.get("config")
            if isinstance(cfg, dict):
                self.config = cfg
                self.dns.reload()
                self.configUpdated.emit(self.config)
                self.stateChanged.emit()
            self.toast.emit(f"已重新扫描插件目录：{len(data.get('games') or [])} 个插件", False)

    def _on_api_error(self, kind: str, message: str) -> None:
        if kind == "events":
            self.core_alive = False
            self.stateChanged.emit()
            return
        utils.log().warning("接口失败 %s: %s", kind, message)
        self.configFailed.emit(message)

    # ---------------- 系统代理 ----------------
    def _apply_proxy(self) -> None:
        try:
            sysproxy.apply(self.root, self.listen, self.bypass)
            self.proxy_configured = True
            utils.log().info("系统代理已指向 %s", self.listen)
        except Exception as exc:  # noqa: BLE001
            utils.log().warning("设置系统代理失败: %s", exc)
            self.toast.emit(f"设置系统代理失败：{exc}", True)

    def set_system_proxy(self, enabled: bool) -> None:
        if enabled:
            self._apply_proxy()
        elif self.proxy_configured:
            sysproxy.restore(self.root)
            self.proxy_configured = False
        self.stateChanged.emit()

    def proxy_target(self) -> str:
        return sysproxy.current_server()

    # ---------------- Steam ----------------
    def steam_running(self) -> bool:
        return self.steam.alive() or steamops.is_running()

    def start_steam(self) -> str:
        path = self.steam.launch(self.listen, self.bypass)
        self.steam_pre_existing = False
        self.stateChanged.emit()
        return path

    def start_steam_with_args(self, args: list[str], path: str = "") -> str:
        """带启动参数打开 Steam（账号快速切换用），仍然带本机代理环境。"""
        started = self.steam.launch(self.listen, self.bypass, path, args)
        self.steam_pre_existing = False
        self.stateChanged.emit()
        return started

    def restart_steam(self) -> tuple[str, int]:
        path, killed = self.steam.restart(self.listen, self.bypass)
        self.steam_pre_existing = False
        self.stateChanged.emit()
        return path, killed

    def refresh_web(self) -> int:
        # 先确保注册表里的代理是最新的，再让 CEF 进程自己重启
        if not self.skip_system_proxy:
            self._apply_proxy()
        killed = steamops.kill_web_helpers()
        self.stateChanged.emit()
        return killed

    def stop_steam(self) -> int:
        killed = steamops.kill_steam()
        self.stateChanged.emit()
        return killed

    # ---------------- 其他 ----------------
    def autostart_enabled(self) -> bool:
        try:
            return autostart.is_enabled()
        except OSError:
            return False

    def version(self) -> str:
        return paths.APP_VERSION
