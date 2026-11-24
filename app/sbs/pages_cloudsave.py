"""「云存档+」插件页：装 Ludonimbus、看它托管了什么、开/关它。

Ludonimbus 是独立的桌面应用，这一页不复制它的界面，只把最常用的几件事
摆出来：装没装、跑没跑、云端连没连、哪些游戏在同步、最近一次同步是什么时候。
"""

from __future__ import annotations

import copy
import os
from typing import Any

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QVBoxLayout,
    QWidget,
)

from . import ludonimbus, plugin_kinds, utils
from .context import AppContext
from .widgets import Card, Chip, StatTile, button, label

# 游戏列表最多摆这么多行，再多就去 Ludonimbus 里看。
_MAX_ROWS = 8


class CloudSavePage(QWidget):
    probed = Signal(object)
    progress = Signal(int, int)

    def __init__(self, ctx: AppContext, plugin: dict[str, Any],
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.ctx = ctx
        self.plugin = plugin
        self.pid = str(plugin.get("id") or ludonimbus.PLUGIN_ID)
        raw = plugin.get("settings") if isinstance(plugin.get("settings"), dict) else {}
        self._settings: dict[str, Any] = copy.deepcopy(dict(raw or {}))
        self._status = ludonimbus.Status()
        self._busy = ""  # "" | "install" | "launch" | "quit"
        self._probe_running = False

        root = QVBoxLayout(self)
        root.setContentsMargins(26, 22, 26, 22)
        root.setSpacing(14)
        head = QVBoxLayout()
        head.setSpacing(3)
        head.addWidget(label(plugin_kinds.title(plugin_kinds.CLOUDSYNC), "pageTitle"))
        head.addWidget(label(plugin_kinds.note(plugin_kinds.CLOUDSYNC), "pageSub", wrap=True))
        root.addLayout(head)

        root.addWidget(self._build_status_card())
        root.addWidget(self._build_cloud_card())
        root.addWidget(self._build_games_card())
        root.addWidget(self._build_about_card())
        root.addStretch(1)

        self.probed.connect(self._apply)
        self.progress.connect(self._on_progress)
        self._timer = QTimer(self)
        self._timer.setInterval(4000)
        self._timer.timeout.connect(self.refresh)
        self._timer.start()
        self.refresh()

    # ------------------------------------------------------------------
    def _build_status_card(self) -> Card:
        card = Card("运行状态")
        row = QHBoxLayout()
        row.setSpacing(10)
        self.state_dot = QLabel("●")
        self.state_dot.setObjectName("stateDot")
        row.addWidget(self.state_dot)
        self.state_text = QLabel("正在读取…")
        self.state_text.setObjectName("featName")
        row.addWidget(self.state_text)
        self.state_chip = Chip("检测中")
        row.addWidget(self.state_chip)
        row.addStretch(1)
        self.quit_btn = button("退出", "ghost")
        self.quit_btn.clicked.connect(self._quit)
        row.addWidget(self.quit_btn)
        self.main_btn = button("安装", "primary")
        self.main_btn.clicked.connect(self._primary)
        row.addWidget(self.main_btn)
        card.add_layout(row)

        tiles = QHBoxLayout()
        tiles.setSpacing(10)
        self.tile_games = StatTile("托管游戏", "0")
        self.tile_auto = StatTile("自动同步", "0")
        self.tile_pending = StatTile("待上传", "0")
        self.tile_conflict = StatTile("待处理冲突", "0")
        for tile in (self.tile_games, self.tile_auto, self.tile_pending, self.tile_conflict):
            tiles.addWidget(tile, 1)
        card.add_layout(tiles)

        self.detail_label = label("", "muted", wrap=True)
        card.add(self.detail_label)
        self.error_label = label("", "muted", wrap=True)
        self.error_label.hide()
        card.add(self.error_label)
        return card

    def _build_cloud_card(self) -> Card:
        card = Card("云盘")
        row = QHBoxLayout()
        row.setSpacing(9)
        self.cloud_chip = Chip("未知")
        row.addWidget(self.cloud_chip)
        self.cloud_label = label("", "muted", wrap=True)
        row.addWidget(self.cloud_label, 1)
        self.cloud_btn = button("在 Ludonimbus 里更换", "ghost")
        self.cloud_btn.clicked.connect(self._open_app)
        row.addWidget(self.cloud_btn)
        card.add_layout(row)
        return card

    def _build_games_card(self) -> Card:
        card = Card("托管游戏")
        self._rows: list[tuple[QFrame, QLabel, Chip, QLabel]] = []
        for _ in range(_MAX_ROWS):
            frame = QFrame()
            frame.setObjectName("featRow")
            lay = QHBoxLayout(frame)
            lay.setContentsMargins(10, 7, 10, 7)
            lay.setSpacing(8)
            name = QLabel("")
            name.setObjectName("featName")
            lay.addWidget(name)
            lay.addStretch(1)
            chip = Chip("")
            lay.addWidget(chip)
            when = label("", "muted")
            lay.addWidget(when)
            frame.hide()
            card.add(frame)
            self._rows.append((frame, name, chip, when))
        self.games_empty = label("还没有托管任何游戏。打开 Ludonimbus，用「添加游戏 → 扫描本机」把非 Steam 游戏和模拟器加进去。",
                                 "muted", wrap=True)
        card.add(self.games_empty)
        return card

    def _build_about_card(self) -> Card:
        card = Card("关于")
        card.add(label(
            "Ludonimbus 是开源的 Steam 云存档替代品：给非 Steam 游戏、模拟器、民间移植版做"
            "存档同步——从 Steam 点「开始游戏」时先拉最新存档，退出后再传一份，每个版本都留档，"
            "存档放在你自己的云盘（Google Drive / WebDAV / S3 / 文件夹）。", "muted", wrap=True))
        self.auto_cb = QCheckBox("启动本程序时一并拉起 Ludonimbus（托盘常驻；退出本程序不会关掉它）")
        self.auto_cb.setCursor(Qt.PointingHandCursor)
        self.auto_cb.setChecked(bool(self._settings.get("autoStart")))
        self.auto_cb.toggled.connect(lambda _on: self._save_settings())
        card.add(self.auto_cb)

        foot = QHBoxLayout()
        foot.setSpacing(9)
        data_btn = button("打开数据目录", "ghost")
        data_btn.clicked.connect(lambda: self._open_path(ludonimbus.data_dir()))
        foot.addWidget(data_btn)
        backup_btn = button("本地备份", "ghost")
        backup_btn.clicked.connect(lambda: self._open_path(ludonimbus.backups_dir()))
        foot.addWidget(backup_btn)
        home_btn = button("项目主页", "ghost")
        home_btn.clicked.connect(lambda: ludonimbus.open_url(ludonimbus.HOMEPAGE))
        foot.addWidget(home_btn)
        foot.addStretch(1)
        card.add_layout(foot)
        card.add(label(
            "安装包还没代码签名，Windows 可能会拦一下；从本页安装不会触发，手动下载的包在"
            "「更多信息 → 仍要运行」里放行即可。", "muted", wrap=True))
        return card

    # ------------------------------------------------------------------
    def refresh(self) -> None:
        if self._probe_running:
            return
        self._probe_running = True
        override = str(self._settings.get("installPath") or "")
        utils.submit(self._probe_worker, override)

    def _probe_worker(self, override: str) -> None:
        try:
            status = ludonimbus.probe(self.ctx.root, override)
        except Exception as exc:  # noqa: BLE001 - 线程里的异常不捞就直接消失了
            utils.log().warning("读取 Ludonimbus 状态失败: %s", exc)
            status = ludonimbus.Status(error=f"读取 Ludonimbus 状态失败：{exc}")
        finally:
            self._probe_running = False
        self.probed.emit(status)

    def _apply(self, payload: object) -> None:
        status = payload if isinstance(payload, ludonimbus.Status) else None
        if status is None:
            return
        self._status = status
        running = status.running

        if not status.supported:
            self.state_dot.setProperty("state", "off")
            self.state_text.setText("当前平台不可用")
            self.state_chip.setText("仅 Windows")
            self.main_btn.setEnabled(False)
            self.quit_btn.setEnabled(False)
            self.cloud_btn.setEnabled(False)
            self.error_label.setText(status.error)
            self.error_label.show()
            self._repolish()
            return

        if not status.installed:
            state_text = "未安装 Ludonimbus"
            chip = "未安装"
            self.state_dot.setProperty("state", "off")
        elif running:
            state_text = f"Ludonimbus 运行中 · v{status.version or '未知'}"
            chip = "运行中"
            self.state_dot.setProperty("state", "on")
        else:
            state_text = f"已安装 · v{status.version or '未知'} · 未运行"
            chip = "已安装"
            self.state_dot.setProperty("state", "off")
        self.state_text.setText(state_text)
        self.state_chip.setText(chip)
        self._repolish()

        self.tile_games.value_label.setText(str(len(status.games)))
        self.tile_auto.value_label.setText(str(status.auto_sync))
        self.tile_pending.value_label.setText(str(status.pending))
        self.tile_conflict.value_label.setText(str(status.conflicts))

        parts: list[str] = []
        if status.device:
            parts.append(f"设备 {status.device}")
        if status.games:
            parts.append(f"最近同步 {ludonimbus.last_sync_text(status.last_sync)}")
        self.detail_label.setText(" · ".join(parts) or "装好后在 Ludonimbus 里连接云盘、添加游戏。")

        self.cloud_chip.setText(ludonimbus.cloud_name(status.cloud_kind))
        if status.cloud_kind in ("", "none"):
            self.cloud_label.setText("还没有连接云盘——存档只会留在本机。打开 Ludonimbus 连接一个。")
        else:
            self.cloud_label.setText(status.cloud_detail or "已连接")

        self._render_games(status)

        if status.error:
            self.error_label.setText(status.error)
            self.error_label.show()
        else:
            self.error_label.hide()

        busy = bool(self._busy)
        self.main_btn.setEnabled(not busy)
        self.quit_btn.setEnabled(running and not busy)
        self.cloud_btn.setEnabled(status.installed and not busy)
        if busy == "install":
            self.main_btn.setText("安装中…")
        elif status.installed:
            self.main_btn.setText("打开 Ludonimbus")
        else:
            self.main_btn.setText("下载并安装")

    def _render_games(self, status: ludonimbus.Status) -> None:
        for index, (frame, name, chip, when) in enumerate(self._rows):
            if index >= len(status.games):
                frame.hide()
                continue
            game = status.games[index]
            frame.show()
            name.setText(game.name)
            when.setText(ludonimbus.last_sync_text(game.last_sync))
            if game.conflict:
                chip.setText("冲突")
            elif game.error:
                chip.setText("出错")
            elif game.pending:
                chip.setText(f"待上传 {game.pending}")
            elif not game.auto_sync:
                chip.setText("手动")
            elif game.last_sync:
                chip.setText("已同步")
            else:
                chip.setText("未同步")
        self.games_empty.setVisible(not status.games)

    def _repolish(self) -> None:
        # 动态属性变了要重新套样式，否则圆点颜色不会跟着走。
        style = self.state_dot.style()
        style.unpolish(self.state_dot)
        style.polish(self.state_dot)

    # ------------------------------------------------------------------
    def _primary(self) -> None:
        if self._busy:
            return
        if self._status.installed:
            self._open_app()
            return
        self._start_install()

    def _open_app(self) -> None:
        if not self._status.installed:
            self.ctx.toast.emit("先安装 Ludonimbus", True)
            return
        try:
            ludonimbus.launch(self._status.exe)
        except ludonimbus.LudonimbusError as exc:
            self.ctx.toast.emit(str(exc), True)
            return
        self.ctx.toast.emit("已启动 Ludonimbus（托盘常驻）", False)
        QTimer.singleShot(1200, self.refresh)

    def _quit(self) -> None:
        if self._busy:
            return
        self._busy = "quit"
        self.main_btn.setEnabled(False)
        utils.submit(self._quit_worker)

    def _quit_worker(self) -> None:
        try:
            ludonimbus.quit_app()
        except Exception as exc:  # noqa: BLE001 - 结束进程失败也要把界面放回来
            utils.log().warning("退出 Ludonimbus 失败: %s", exc)
            self.probed.emit(ludonimbus.probe(self.ctx.root, self._override()))
            self._busy = ""
            self.ctx.toast.emit(f"退出 Ludonimbus 失败：{exc}", True)
            return
        self._busy = ""
        self.probed.emit(ludonimbus.probe(self.ctx.root, self._override()))

    def _start_install(self) -> None:
        self._busy = "install"
        self.main_btn.setEnabled(False)
        self.main_btn.setText("准备中…")
        self.error_label.hide()
        utils.submit(self._install_worker)

    def _override(self) -> str:
        return str(self._settings.get("installPath") or "")

    def _install_worker(self) -> None:
        proxy = ""
        if getattr(self.ctx, "core_alive", False):
            proxy = f"http://{self.ctx.listen}"
        try:
            version, url, size = ludonimbus.fetch_latest(proxy)
            if not url:
                raise ludonimbus.LudonimbusError("发布里没有 Windows 安装包")
            dest = ludonimbus.cache_dir(self.ctx.root) / f"Ludonimbus_{version}_x64-setup.exe"
            if not dest.is_file() or (size and dest.stat().st_size != size):
                ludonimbus.download(url, dest, proxy,
                                    lambda done, total: self.progress.emit(done, total))
            self.progress.emit(-1, -1)  # 下载完，切到「安装中」
            ludonimbus.install(dest)
        except ludonimbus.LudonimbusError as exc:
            self._busy = ""
            self.probed.emit(ludonimbus.probe(self.ctx.root, self._override()))
            self.ctx.toast.emit(str(exc), True)
            return
        except Exception as exc:  # noqa: BLE001 - 安装链路任何异常都要回到可用状态
            utils.log().exception("安装 Ludonimbus 失败: %s", exc)
            self._busy = ""
            self.probed.emit(ludonimbus.probe(self.ctx.root, self._override()))
            self.ctx.toast.emit(f"安装失败：{exc}", True)
            return
        self._busy = ""
        status = ludonimbus.probe(self.ctx.root, self._override())
        self.probed.emit(status)
        if status.installed:
            self.ctx.toast.emit(f"Ludonimbus v{status.version or '?'} 已安装", False)
        else:
            self.ctx.toast.emit("安装包跑完了，但没找到 Ludonimbus：如果装到了别的目录，"
                                "在插件设置里填一下 installPath", True)

    def _on_progress(self, done: int, total: int) -> None:
        if done < 0:
            self.main_btn.setText("安装中…")
            return
        if total:
            self.main_btn.setText(f"下载 {done * 100 // total}%")
        else:
            self.main_btn.setText(f"下载 {utils.fmt_bytes(done)}")

    # ------------------------------------------------------------------
    def _save_settings(self) -> None:
        self._settings["autoStart"] = self.auto_cb.isChecked()
        games = copy.deepcopy(self.ctx.config.get("games") or [])
        target = next((g for g in games if str(g.get("id")) == self.pid), None)
        if target is None:
            return
        target["settings"] = self._settings
        self.ctx.save_patch({"games": games})
        self.plugin["settings"] = self._settings

    def _open_path(self, path) -> None:
        try:
            ludonimbus.open_path(path)
        except ludonimbus.LudonimbusError as exc:
            self.ctx.toast.emit(str(exc), True)
        except OSError as exc:
            self.ctx.toast.emit(f"打不开目录：{exc}", True)
