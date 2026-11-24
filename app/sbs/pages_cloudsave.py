"""「云存档+」插件页：内置 Ludonimbus 引擎的管理界面。

引擎随本程序发布（`cloudsave/bin/ludonimbus-bridge.exe`），这一页不跟它
抢界面，只做最常用的几件事：

- 总览：托管游戏、自动同步、待上传、冲突、云盘；
- 每款游戏：立即同步、版本历史/回滚、自动同步开关、Steam 接管；
- 添加：扫描本机（Steam 非 Steam 快捷方式、Epic/GOG/Xbox、模拟器）；
- 云盘：文件夹 / WebDAV / S3。

真正的同步在游戏启动、退出时由 `ludonimbus-run` 完成——它接管的是 Steam
快捷方式，所以「Steam 自动」那一列才是关键；这里的手动同步只是补一刀。
"""

from __future__ import annotations

import os
import subprocess
import webbrowser
from pathlib import Path
from typing import Any, Callable

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QScrollArea,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from . import ludonimbus, plugin_kinds, utils
from .context import AppContext
from .widgets import Card, Chip, StatTile, button, label

_TRIGGER_NAMES = {
    "autoExit": "退出后上传",
    "preLaunch": "启动前拉取",
    "passive": "后台",
    "syncNow": "手动同步",
    "manual": "手动保存",
    "restore": "回滚",
    "backup": "手动保存",
}

_SOURCE_NAMES = {
    "steam": "Steam",
    "epic": "Epic",
    "gog": "GOG",
    "xbox": "Xbox",
    "recomplauncher": "RecompLauncher",
    "emulator": "模拟器",
    "ludusavi": "Ludusavi",
    "folder": "文件夹",
}

_HEALTH_TEXT = {
    "ok": ("Steam 自动", "ok"),
    "disabled": ("已链接", "muted"),
    "notLinked": ("未接管", "muted"),
    "shortcutMissing": ("快捷方式丢了", "warn"),
    "changed": ("快捷方式被改", "warn"),
    "runnerMoved": ("包装器路径变了", "warn"),
    "noSteam": ("找不到 Steam", "muted"),
}


def _clear(layout) -> None:
    while layout.count():
        item = layout.takeAt(0)
        widget = item.widget()
        if widget is not None:
            widget.setParent(None)
            widget.deleteLater()
            continue
        child = item.layout()
        if child is not None:
            _clear(child)


def _polish(widget: QWidget) -> None:
    # 动态属性改了要重新套样式，否则 chip / 圆点颜色不会跟着走。
    style = widget.style()
    style.unpolish(widget)
    style.polish(widget)


class _GameRow(QFrame):
    """托管游戏的一行。"""

    def __init__(self, page: "CloudSavePage", game: dict[str, Any]) -> None:
        super().__init__()
        self.page = page
        self.game = game
        self.setObjectName("featRow")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(12, 8, 12, 8)
        lay.setSpacing(9)

        self.name = QLabel(str(game.get("name") or game.get("key") or ""))
        self.name.setObjectName("featName")
        lay.addWidget(self.name, 1)

        self.steam_chip = Chip("")
        lay.addWidget(self.steam_chip)
        self.state_chip = Chip("")
        lay.addWidget(self.state_chip)
        self.when = label("", "muted")
        self.when.setMinimumWidth(84)
        self.when.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        lay.addWidget(self.when)

        self.sync_btn = button("同步", "ghost")
        self.sync_btn.setMaximumWidth(64)
        self.sync_btn.clicked.connect(self._sync)
        lay.addWidget(self.sync_btn)

        self.hist_btn = button("历史", "ghost")
        self.hist_btn.setMaximumWidth(64)
        self.hist_btn.clicked.connect(self._history)
        lay.addWidget(self.hist_btn)

        self.more_btn = button("更多", "linkButton")
        self.more_btn.setMaximumWidth(48)
        self.more_btn.clicked.connect(self._menu)
        lay.addWidget(self.more_btn)

        self.update(game)

    # ------------------------------------------------------------------
    def update(self, game: dict[str, Any]) -> None:
        self.game = game
        self.name.setText(str(game.get("name") or game.get("key") or ""))

        health = game.get("steamHealth") if isinstance(game.get("steamHealth"), dict) else {}
        state = str(health.get("state") or "")
        text, tone = _HEALTH_TEXT.get(state, ("未接管", "muted"))
        if state in ("shortcutMissing", "changed", "runnerMoved"):
            text = "需修复"
        self.steam_chip.setText(text)
        self.steam_chip.setProperty("state", tone)
        _polish(self.steam_chip)

        chip, tone = ludonimbus.chip_for(game)
        self.state_chip.setText(chip)
        self.state_chip.setProperty("state", tone)
        _polish(self.state_chip)

        self.when.setText(ludonimbus.last_sync_text(game.get("lastSyncAt")))
        self.sync_btn.setEnabled(not self.page.busy)

    # ------------------------------------------------------------------
    def _sync(self) -> None:
        self.page.run_action(
            f"正在同步「{self.game.get('name')}」…",
            lambda: ludonimbus.sync(self.page.ctx.root, str(self.game.get("key"))),
            done=f"「{self.game.get('name')}」已同步")

    def _history(self) -> None:
        dialog = _HistoryDialog(self.page, dict(self.game))
        dialog.exec()

    def _menu(self) -> None:
        game = self.game
        key = str(game.get("key") or "")
        menu = QMenu(self)

        auto = menu.addAction("自动同步")
        auto.setCheckable(True)
        auto.setChecked(bool(game.get("autoSync", True)))
        auto.triggered.connect(lambda checked: self._set_auto(checked))

        health = game.get("steamHealth") if isinstance(game.get("steamHealth"), dict) else {}
        state = str(health.get("state") or "")
        if state in ("shortcutMissing", "changed", "runnerMoved"):
            repair = menu.addAction("修复 Steam 快捷方式")
            repair.triggered.connect(self._repair)
        elif game.get("steam"):
            enabled = bool((game.get("steam") or {}).get("enabled"))
            act = menu.addAction("取消 Steam 接管" if enabled else "让 Steam 自动同步")
            act.triggered.connect(lambda: self._toggle_steam(not enabled))
        else:
            act = menu.addAction("怎么接进 Steam？")
            act.triggered.connect(self._steam_hint)

        menu.addSeparator()
        open_dir = menu.addAction("打开存档目录")
        open_dir.triggered.connect(lambda: self.page.open_saves(key))
        remove = menu.addAction("从列表移除")
        remove.triggered.connect(lambda: self._remove(key))
        menu.exec(self.more_btn.mapToGlobal(self.more_btn.rect().bottomLeft()))

    def _set_auto(self, checked: bool) -> None:
        key = str(self.game.get("key") or "")
        self.page.run_action(
            "正在修改…",
            lambda: ludonimbus.set_game(self.page.ctx.root, key, auto_sync=checked),
            done="已开启自动同步" if checked else "已改为手动同步")

    def _repair(self) -> None:
        key = str(self.game.get("key") or "")
        self.page.run_action(
            "正在修复快捷方式…",
            lambda: ludonimbus.steam_repair(self.page.ctx.root, key),
            done="Steam 快捷方式已修复")

    def _toggle_steam(self, enable: bool) -> None:
        key = str(self.game.get("key") or "")
        fn = ludonimbus.steam_enable if enable else ludonimbus.steam_disable
        self.page.run_action(
            "正在修改 Steam 快捷方式…",
            lambda: fn(self.page.ctx.root, key),
            done="已接管：从 Steam 启动会自动同步" if enable else "已恢复成直接启动游戏")

    def _steam_hint(self) -> None:
        QMessageBox.information(
            self, "接进 Steam",
            "这款游戏不是从 Steam 快捷方式添加的，所以没有可接管的入口。\n\n"
            "想让它跟着 Steam 一起自动同步：在 Steam 里「添加非 Steam 游戏」，"
            "再到本页用「扫描本机」把它加进来——扫描会把快捷方式和游戏对上。")

    def _remove(self, key: str) -> None:
        name = str(self.game.get("name") or key)
        if QMessageBox.question(
                self, "从列表移除",
                f"把「{name}」从托管列表里移除？\n\n"
                "云端的版本历史不会被删除；Steam 快捷方式如果被接管过，会先恢复。"
        ) != QMessageBox.Yes:
            return
        self.page.run_action(
            "正在移除…",
            lambda: ludonimbus.remove(self.page.ctx.root, key),
            done=f"已移除「{name}」")


class CloudSavePage(QWidget):
    status_ready = Signal(object)
    failed = Signal(str)
    task_done = Signal(str, bool)

    def __init__(self, ctx: AppContext, plugin: dict[str, Any],
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.ctx = ctx
        self.plugin = plugin
        self.busy = False       # 用户动作（同步/回滚/改设置）进行中
        self._loading = False   # 后台轮询读状态进行中
        self._status: dict[str, Any] = {}
        self._rows: list[_GameRow] = []
        self._row_keys: list[str] = []

        root = QVBoxLayout(self)
        root.setContentsMargins(26, 22, 26, 22)
        root.setSpacing(14)
        head = QVBoxLayout()
        head.setSpacing(3)
        head.addWidget(label(plugin_kinds.title(plugin_kinds.CLOUDSYNC), "pageTitle"))
        head.addWidget(label(plugin_kinds.note(plugin_kinds.CLOUDSYNC), "pageSub", wrap=True))
        root.addLayout(head)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        inner = QWidget()
        body = QVBoxLayout(inner)
        body.setContentsMargins(0, 0, 8, 0)
        body.setSpacing(14)
        scroll.setWidget(inner)
        root.addWidget(scroll, 1)

        body.addWidget(self._build_engine_card())
        body.addWidget(self._build_games_card())
        body.addWidget(self._build_about_card())
        body.addStretch(1)

        self.status_ready.connect(self._apply)
        self.failed.connect(self._on_failed)
        self.task_done.connect(self._on_task_done)

        self._timer = QTimer(self)
        self._timer.setInterval(8000)
        self._timer.timeout.connect(self.refresh)
        self._timer.start()
        self.refresh()

    # ---------------------------------------------------------------- 构建
    def _build_engine_card(self) -> Card:
        card = Card("引擎")
        row = QHBoxLayout()
        row.setSpacing(10)
        self.state_dot = QLabel("●")
        self.state_dot.setObjectName("stateDot")
        row.addWidget(self.state_dot)
        self.state_text = QLabel("正在读取…")
        self.state_text.setObjectName("featName")
        row.addWidget(self.state_text)
        self.cloud_chip = Chip("未知")
        row.addWidget(self.cloud_chip)
        row.addStretch(1)
        self.cloud_btn = button("更换云盘", "ghost")
        self.cloud_btn.clicked.connect(self._change_cloud)
        row.addWidget(self.cloud_btn)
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

    def _build_games_card(self) -> Card:
        card = Card("托管游戏")
        bar = QHBoxLayout()
        bar.setSpacing(9)
        bar.addWidget(label("启动前拉取、退出后上传；每版都留档。", "muted"), 1)
        scan_btn = button("扫描本机", "ghost")
        scan_btn.clicked.connect(self._scan)
        bar.addWidget(scan_btn)
        add_btn = button("手动添加", "ghost")
        add_btn.clicked.connect(self._add_manual)
        bar.addWidget(add_btn)
        card.add_layout(bar)

        self.rows_host = QWidget()
        self.rows_layout = QVBoxLayout(self.rows_host)
        self.rows_layout.setContentsMargins(0, 0, 0, 0)
        self.rows_layout.setSpacing(8)
        card.add(self.rows_host)

        self.games_empty = label(
            "还没有托管任何游戏。点上面的「扫描本机」——Steam 里的非 Steam 快捷方式、"
            "Epic / GOG / Xbox 装的游戏、模拟器里的存档都会被找出来。", "muted", wrap=True)
        card.add(self.games_empty)
        return card

    def _build_about_card(self) -> Card:
        card = Card("关于")
        card.add(label(
            "云存档+ 用的是 Ludonimbus 的同步引擎（MIT，源码随本程序发布，不另外安装）。"
            "它把非 Steam 游戏、模拟器、民间移植版的存档放进你自己的云盘：从 Steam 点"
            "「开始游戏」前拉最新一版，退出后上传一版，每一版都保留，随时能回滚。", "muted", wrap=True))

        foot = QHBoxLayout()
        foot.setSpacing(9)
        data_btn = button("打开数据目录", "ghost")
        data_btn.clicked.connect(self._open_data)
        foot.addWidget(data_btn)
        backup_btn = button("本地备份", "ghost")
        backup_btn.clicked.connect(self._open_backups)
        foot.addWidget(backup_btn)
        home_btn = button("项目主页", "ghost")
        home_btn.clicked.connect(self._open_home)
        foot.addWidget(home_btn)
        foot.addStretch(1)
        card.add_layout(foot)

        self.engine_label = label("", "hint", wrap=True)
        card.add(self.engine_label)
        return card

    # ---------------------------------------------------------------- 数据
    def refresh(self) -> None:
        # 轮询只在没有动作在跑时刷新，且自己不能被叠加。
        if self._loading or self.busy:
            return
        self._loading = True
        utils.submit(self._load)

    def _load(self) -> None:
        try:
            data = ludonimbus.status(self.ctx.root)
        except Exception as exc:  # noqa: BLE001 - 后台线程里的异常必须带回界面
            self._loading = False
            self.failed.emit(str(exc))
            return
        self._loading = False
        self.status_ready.emit(data)

    def _on_failed(self, message: str) -> None:
        self._loading = False
        self.busy = False
        self.state_dot.setProperty("state", "warn")
        _polish(self.state_dot)
        self.state_text.setText("引擎不可用")
        self.cloud_chip.setText("—")
        self.error_label.setText(message)
        self.error_label.show()

    def _apply(self, payload: object) -> None:
        data = dict(payload or {}) if isinstance(payload, dict) else {}
        self._status = data
        engine = data.get("engine") if isinstance(data.get("engine"), dict) else {}
        cloud = data.get("cloud") if isinstance(data.get("cloud"), dict) else {}
        games = [g for g in (data.get("games") or []) if isinstance(g, dict)]

        version = str(engine.get("version") or "")
        self.state_dot.setProperty("state", "on")
        _polish(self.state_dot)
        self.state_text.setText(f"同步引擎 v{version} 就绪" if version else "同步引擎就绪")

        kind = str(cloud.get("kind") or "none")
        self.cloud_chip.setText(ludonimbus.cloud_name(kind))
        self.cloud_chip.setProperty("state", "ok" if kind != "none" else "warn")
        _polish(self.cloud_chip)

        self.tile_games.value_label.setText(str(len(games)))
        self.tile_auto.value_label.setText(str(sum(1 for g in games if g.get("autoSync", True))))
        self.tile_pending.value_label.setText(str(sum(int(g.get("pending") or 0) for g in games)))
        self.tile_conflict.value_label.setText(str(sum(1 for g in games if g.get("conflict"))))

        detail_parts: list[str] = []
        device = str((data.get("device") or {}).get("name") or "")
        if device:
            detail_parts.append(f"设备 {device}")
        if kind == "none":
            detail_parts.append("还没有连接云盘：存档只会留在本机")
        else:
            where = ludonimbus.cloud_detail(cloud.get("config"))
            detail_parts.append(f"云端 {where}" if where else "云端已连接")
        data_dir = str(engine.get("dataDir") or "")
        if data_dir:
            detail_parts.append(data_dir)
        self.detail_label.setText(" · ".join(detail_parts))
        self.error_label.hide()

        self._render_games(games)
        if version:
            self.engine_label.setText(f"引擎 v{version} · 数据目录 {data_dir}")
        else:
            self.engine_label.setText(f"数据目录 {data_dir}")

    def _render_games(self, games: list[dict[str, Any]]) -> None:
        keys = [str(g.get("key") or "") for g in games]
        if keys != self._row_keys:
            _clear(self.rows_layout)
            self._rows = []
            for game in games:
                row = _GameRow(self, game)
                self.rows_layout.addWidget(row)
                self._rows.append(row)
            self._row_keys = keys
        else:
            for row, game in zip(self._rows, games):
                row.update(game)
        self.games_empty.setVisible(not games)

    # ---------------------------------------------------------------- 动作
    def run_action(self, busy_text: str, fn: Callable[[], Any], done: str) -> None:
        """后台跑一次引擎动作，完成后刷新并 toast。"""
        if self.busy:
            return
        self.busy = True
        self._set_rows_enabled(False)
        self.ctx.toast.emit(busy_text, False)

        def worker() -> None:
            try:
                fn()
            except Exception as exc:  # noqa: BLE001 - 统一回主线程提示
                utils.log().warning("云存档操作失败: %s", exc)
                self.busy = False
                self.task_done.emit(str(exc), True)
                return
            self.busy = False
            self.task_done.emit(done, False)

        utils.submit(worker)

    def _on_task_done(self, message: str, is_error: bool) -> None:
        self.ctx.toast.emit(message, is_error)
        self._set_rows_enabled(True)
        self.refresh()

    def _set_rows_enabled(self, enabled: bool) -> None:
        for row in self._rows:
            row.sync_btn.setEnabled(enabled)
            row.hist_btn.setEnabled(enabled)
            row.more_btn.setEnabled(enabled)

    # ---------------------------------------------------------------- 扫描 / 添加
    def _scan(self) -> None:
        dialog = _ScanDialog(self)
        dialog.exec()

    def _add_manual(self) -> None:
        dialog = _ManualDialog(self)
        dialog.exec()

    def _change_cloud(self) -> None:
        dialog = _CloudDialog(self)
        dialog.exec()

    # ---------------------------------------------------------------- 打开目录
    def open_saves(self, key: str) -> None:
        def worker() -> None:
            try:
                data = ludonimbus.scan(self.ctx.root, key)
            except Exception as exc:  # noqa: BLE001
                self.task_done.emit(str(exc), True)
                return
            roots = list((data.get("roots") or {}).values())
            target = roots[0] if roots else str(ludonimbus.data_dir(self.ctx.root))
            self._open_path(target)

        utils.submit(worker)

    def _open_data(self) -> None:
        self._open_folder(ludonimbus.data_dir(self.ctx.root))

    def _open_backups(self) -> None:
        self._open_folder(ludonimbus.data_dir(self.ctx.root) / "local-backups")

    def _open_folder(self, path) -> None:
        Path(path).mkdir(parents=True, exist_ok=True)
        self._open_path(path)

    def _open_path(self, path) -> None:
        target = str(path)
        try:
            if target.startswith(("http://", "https://")):
                webbrowser.open(target)
            elif os.name == "nt":
                os.startfile(target)  # type: ignore[attr-defined]
            else:
                subprocess.Popen(["xdg-open", target])
        except OSError as exc:
            self.ctx.toast.emit(f"打不开：{exc}", True)

    def _open_home(self) -> None:
        self._open_path(ludonimbus.HOMEPAGE)


# ==================================================================== 扫描


class _ScanDialog(QDialog):
    found = Signal(object)
    failed = Signal(str)
    added = Signal(str)

    def __init__(self, page: CloudSavePage) -> None:
        super().__init__(page)
        self.page = page
        self.setWindowTitle("扫描本机游戏")
        self.resize(840, 600)
        self._games: list[dict[str, Any]] = []

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 16)
        root.setSpacing(10)
        root.addWidget(label(
            "扫描 Steam 里的非 Steam 快捷方式、Epic / GOG / Xbox 装的游戏、"
            "RecompLauncher 与模拟器。存档位置能自动识别的会直接标出来。", "muted", wrap=True))

        bar = QHBoxLayout()
        bar.setSpacing(8)
        self.folder = QLineEdit()
        self.folder.setPlaceholderText("也可以指定一个文件夹来扫描（可选）")
        bar.addWidget(self.folder, 1)
        self.scan_btn = button("扫描", "primary")
        self.scan_btn.clicked.connect(self._scan)
        bar.addWidget(self.scan_btn)
        root.addLayout(bar)

        self.hint = label("准备扫描…", "hint", wrap=True)
        root.addWidget(self.hint)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        self_host = QWidget()
        self.rows_layout = QVBoxLayout(self_host)
        self.rows_layout.setContentsMargins(0, 0, 6, 0)
        self.rows_layout.setSpacing(7)
        scroll.setWidget(self_host)
        root.addWidget(scroll, 1)

        foot = QHBoxLayout()
        foot.addStretch(1)
        close_btn = button("关闭", "ghost")
        close_btn.clicked.connect(self.accept)
        foot.addWidget(close_btn)
        root.addLayout(foot)

        self.found.connect(self._render)
        self.failed.connect(self._on_failed)
        self.added.connect(self._on_added)
        QTimer.singleShot(0, self._scan)

    def _scan(self) -> None:
        self.scan_btn.setEnabled(False)
        self.hint.setText("正在扫描…（第一次可能要十几秒）")
        folder = self.folder.text().strip()
        utils.submit(self._scan_worker, folder)

    def _scan_worker(self, folder: str) -> None:
        try:
            games = ludonimbus.discover(self.page.ctx.root, folder)
        except Exception as exc:  # noqa: BLE001
            self.failed.emit(str(exc))
            return
        self.found.emit(games)

    def _on_failed(self, message: str) -> None:
        self.scan_btn.setEnabled(True)
        self.hint.setText(f"扫描失败：{message}")

    def _render(self, payload: object) -> None:
        games = [g for g in (payload or []) if isinstance(g, dict)]
        self._games = games
        self.scan_btn.setEnabled(True)
        _clear(self.rows_layout)
        if not games:
            self.hint.setText("没找到可添加的游戏。可以指定一个文件夹再扫一次。")
            return
        self.hint.setText(f"找到 {len(games)} 个。已经添加过的会标出来。")
        for game in games:
            self.rows_layout.addWidget(_FoundRow(self, game))
        self.rows_layout.addStretch(1)

    def _on_added(self, name: str) -> None:
        self.page.ctx.toast.emit(f"已添加「{name}」", False)
        self.page.refresh()
        self._scan()


class _FoundRow(QFrame):
    def __init__(self, dialog: _ScanDialog, game: dict[str, Any]) -> None:
        super().__init__()
        self.dialog = dialog
        self.game = game
        self.setObjectName("featRow")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(11, 8, 11, 8)
        lay.setSpacing(9)

        box = QVBoxLayout()
        box.setSpacing(2)
        name = QLabel(str(game.get("name") or "未命名"))
        name.setObjectName("featName")
        box.addWidget(name)
        bits = [_SOURCE_NAMES.get(str(game.get("source") or ""), str(game.get("source") or ""))]
        adapter = str(game.get("adapterName") or "")
        if adapter:
            bits.append(adapter)
        if int(game.get("saveFiles") or 0) > 0:
            bits.append(f"{game['saveFiles']} 个存档 {utils.fmt_bytes(game.get('saveBytes') or 0)}")
        elif int(game.get("saveFiles") or 0) == 0 and not adapter:
            bits.append("存档位置待指定")
        box.addWidget(label(" · ".join(bits), "hint"))
        lay.addLayout(box, 1)

        if game.get("addedKey"):
            chip = Chip("已添加")
            chip.setProperty("state", "ok")
            lay.addWidget(chip)
            return

        add_btn = button("添加", "ghost")
        add_btn.setMaximumWidth(64)
        add_btn.clicked.connect(self._add)
        lay.addWidget(add_btn)

    def _add(self) -> None:
        found_id = str(self.game.get("id") or "")
        saves = [str(s) for s in (self.game.get("saves") or [])]
        name = str(self.game.get("name") or "")

        def worker() -> None:
            try:
                ludonimbus.add_found(self.dialog.page.ctx.root, found_id,
                                      name=name, saves=saves)
            except Exception as exc:  # noqa: BLE001
                self.dialog.failed.emit(f"添加「{name}」失败：{exc}")
                return
            self.dialog.added.emit(name)

        utils.submit(worker)


# ==================================================================== 手动添加


class _ManualDialog(QDialog):
    def __init__(self, page: CloudSavePage) -> None:
        super().__init__(page)
        self.page = page
        self.setWindowTitle("手动添加游戏")
        self.resize(560, 320)

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 16)
        root.setSpacing(10)
        root.addWidget(label(
            "给一个游戏指定程序与存档位置。存档位置可以写通配符，例如 "
            "{userprofile}/Saved Games/MyGame/**，参考 README 里的写法。",
            "muted", wrap=True))

        root.addWidget(label("游戏名字", "hint"))
        self.name = QLineEdit()
        self.name.setPlaceholderText("例如：Hollow Knight")
        root.addWidget(self.name)

        root.addWidget(label("游戏程序（可选）", "hint"))
        self.exe = QLineEdit()
        self.exe.setPlaceholderText(r"D:\Games\HollowKnight\hollow_knight.exe")
        root.addWidget(self.exe)

        root.addWidget(label("存档位置（每行一个通配符，可选）", "hint"))
        self.saves = QLineEdit()
        self.saves.setPlaceholderText("{userprofile}/AppData/LocalLow/Team Cherry/Hollow Knight/**")
        root.addWidget(self.saves)
        root.addStretch(1)

        self.hint = label("", "hint", wrap=True)
        root.addWidget(self.hint)

        foot = QHBoxLayout()
        foot.addStretch(1)
        cancel = button("取消", "ghost")
        cancel.clicked.connect(self.reject)
        foot.addWidget(cancel)
        self.ok = button("添加", "primary")
        self.ok.clicked.connect(self._submit)
        foot.addWidget(self.ok)
        root.addLayout(foot)

    def _submit(self) -> None:
        name = self.name.text().strip()
        if not name:
            self.hint.setText("先填游戏名字。")
            return
        exe = self.exe.text().strip()
        saves = [ln.strip() for ln in self.saves.text().splitlines() if ln.strip()]
        if not exe and not saves:
            self.hint.setText("程序路径和存档位置至少填一个，否则引擎找不到存档。")
            return
        self.ok.setEnabled(False)

        def worker() -> None:
            try:
                ludonimbus.add_custom(self.page.ctx.root, name, exe=exe, saves=saves)
            except Exception as exc:  # noqa: BLE001
                self.hint.setText(f"添加失败：{exc}")
                self.ok.setEnabled(True)
                return
            self.page.ctx.toast.emit(f"已添加「{name}」", False)
            self.page.refresh()
            self.accept()

        utils.submit(worker)


# ==================================================================== 版本历史


class _HistoryDialog(QDialog):
    loaded = Signal(object)
    failed = Signal(str)

    def __init__(self, page: CloudSavePage, game: dict[str, Any]) -> None:
        super().__init__(page)
        self.page = page
        self.game = game
        self.key = str(game.get("key") or "")
        self.setWindowTitle(f"版本历史 · {game.get('name') or self.key}")
        self.resize(820, 560)

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 16)
        root.setSpacing(10)
        root.addWidget(label(
            "每一次上传、手动保存、回滚都会留一版。回滚前会先把当前存档存一份，"
            "所以点了也不会丢东西。", "muted", wrap=True))

        self.hint = label("正在读取云端版本…", "hint", wrap=True)
        root.addWidget(self.hint)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        host = QWidget()
        self.rows_layout = QVBoxLayout(host)
        self.rows_layout.setContentsMargins(0, 0, 6, 0)
        self.rows_layout.setSpacing(7)
        scroll.setWidget(host)
        root.addWidget(scroll, 1)

        foot = QHBoxLayout()
        self.backup_btn = button("现在存一版", "ghost")
        self.backup_btn.clicked.connect(self._backup)
        foot.addWidget(self.backup_btn)
        foot.addStretch(1)
        close = button("关闭", "ghost")
        close.clicked.connect(self.accept)
        foot.addWidget(close)
        root.addLayout(foot)

        self.loaded.connect(self._render)
        self.failed.connect(self._on_failed)
        QTimer.singleShot(0, self._load)

    def _load(self) -> None:
        self.hint.setText("正在读取云端版本…")
        utils.submit(self._load_worker)

    def _load_worker(self) -> None:
        try:
            data = ludonimbus.snapshots(self.page.ctx.root, self.key)
        except Exception as exc:  # noqa: BLE001
            self.failed.emit(str(exc))
            return
        self.loaded.emit(data)

    def _on_failed(self, message: str) -> None:
        self.hint.setText(f"读不到版本历史：{message}")

    def _render(self, payload: object) -> None:
        data = dict(payload or {}) if isinstance(payload, dict) else {}
        items = [s for s in (data.get("snapshots") or []) if isinstance(s, dict)]
        head = str(data.get("head") or "")
        self.hint.setText(f"共 {len(items)} 版" if items else "云端还没有任何版本。")
        _clear(self.rows_layout)
        for snap in reversed(items):
            self.rows_layout.addWidget(_SnapRow(self, snap, str(snap.get("id") or "") == head))
        self.rows_layout.addStretch(1)

    def _backup(self) -> None:
        self.backup_btn.setEnabled(False)

        def worker() -> None:
            try:
                ludonimbus.backup(self.page.ctx.root, self.key)
            except Exception as exc:  # noqa: BLE001
                self.failed.emit(str(exc))
                self.backup_btn.setEnabled(True)
                return
            self.page.ctx.toast.emit("已保存一版", False)
            self._load()

        utils.submit(worker)


class _SnapRow(QFrame):
    def __init__(self, dialog: _HistoryDialog, snap: dict[str, Any], head: bool) -> None:
        super().__init__()
        self.dialog = dialog
        self.snap = snap
        self.setObjectName("featRow")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(11, 7, 11, 7)
        lay.setSpacing(9)

        created = str(snap.get("createdAt") or "")
        when = ludonimbus.last_sync_text(created) if created else "—"
        device = str(snap.get("deviceName") or "")
        size = utils.fmt_bytes(snap.get("totalSize") or 0)
        trigger = _TRIGGER_NAMES.get(str(snap.get("trigger") or ""), str(snap.get("trigger") or ""))

        box = QVBoxLayout()
        box.setSpacing(2)
        title = QLabel(f"{when} · {device or '未知设备'}")
        title.setObjectName("featName")
        box.addWidget(title)
        bits = [trigger, size, f"{snap.get('fileCount') or 0} 个文件"]
        comment = str(snap.get("comment") or "").strip()
        if comment:
            bits.append(comment)
        box.addWidget(label(" · ".join(bits), "hint"))
        lay.addLayout(box, 1)

        if head:
            chip = Chip("最新")
            chip.setProperty("state", "ok")
            lay.addWidget(chip)
        if snap.get("locked"):
            lay.addWidget(Chip("已锁定"))

        restore = button("回滚到这版", "ghost")
        restore.setMaximumWidth(96)
        restore.clicked.connect(self._restore)
        lay.addWidget(restore)

    def _restore(self) -> None:
        snap_id = str(self.snap.get("id") or "")
        if QMessageBox.question(
                self, "回滚",
                "把这版存档恢复到本机？当前存档会先存一份，之后还能再切回来。"
        ) != QMessageBox.Yes:
            return
        dialog = self.dialog
        dialog.hint.setText("正在回滚…")

        def worker() -> None:
            try:
                ludonimbus.restore(dialog.page.ctx.root, dialog.key, snap_id)
            except Exception as exc:  # noqa: BLE001
                dialog.failed.emit(f"回滚失败：{exc}")
                return
            dialog.page.ctx.toast.emit("已回滚到选中的版本", False)
            dialog._load()

        utils.submit(worker)


# ==================================================================== 云盘


class _CloudDialog(QDialog):
    def __init__(self, page: CloudSavePage) -> None:
        super().__init__(page)
        self.page = page
        self.setWindowTitle("更换云盘")
        self.resize(580, 460)

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 16)
        root.setSpacing(10)
        root.addWidget(label(
            "存档放在你自己的云盘里。文件夹最简单（NAS、U 盘、OneDrive 同步目录都算云端）；"
            "WebDAV 与 S3 适合已经有对象存储或 Nextcloud 的情况。",
            "muted", wrap=True))

        self.kind = QComboBox()
        self.kind.addItem("文件夹", "folder")
        self.kind.addItem("WebDAV", "webdav")
        self.kind.addItem("S3 对象存储", "s3")
        self.kind.currentIndexChanged.connect(lambda _i: self.stack.setCurrentIndex(self.kind.currentIndex()))
        root.addWidget(self.kind)

        self.stack = QStackedWidget()
        self.stack.addWidget(self._folder_form())
        self.stack.addWidget(self._webdav_form())
        self.stack.addWidget(self._s3_form())
        root.addWidget(self.stack, 1)

        self.hint = label("", "hint", wrap=True)
        root.addWidget(self.hint)

        foot = QHBoxLayout()
        self.disconnect_btn = button("断开云盘", "linkButton")
        self.disconnect_btn.clicked.connect(self._disconnect)
        foot.addWidget(self.disconnect_btn)
        foot.addStretch(1)
        cancel = button("取消", "ghost")
        cancel.clicked.connect(self.reject)
        foot.addWidget(cancel)
        self.ok = button("连接", "primary")
        self.ok.clicked.connect(self._submit)
        foot.addWidget(self.ok)
        root.addLayout(foot)

    def _folder_form(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 8, 0, 0)
        lay.setSpacing(8)
        lay.addWidget(label("文件夹路径", "hint"))
        self.folder_path = QLineEdit()
        self.folder_path.setPlaceholderText(r"\\NAS\saves 或 D:\CloudSaves")
        lay.addWidget(self.folder_path)
        lay.addWidget(label(
            "引擎会在里面按游戏建子目录。文件夹本身最好已经在被别的工具同步"
            "（OneDrive / 坚果云 / Syncthing），这样才算真正「在云端」。", "hint", wrap=True))
        lay.addStretch(1)
        return page

    def _webdav_form(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 8, 0, 0)
        lay.setSpacing(8)
        lay.addWidget(label("服务地址", "hint"))
        self.webdav_url = QLineEdit()
        self.webdav_url.setPlaceholderText("https://dav.example.com/remote.php/dav/files/me")
        lay.addWidget(self.webdav_url)
        lay.addWidget(label("用户名", "hint"))
        self.webdav_user = QLineEdit()
        lay.addWidget(self.webdav_user)
        lay.addWidget(label("密码（存在 Windows 凭据管理器里）", "hint"))
        self.webdav_pass = QLineEdit()
        self.webdav_pass.setEchoMode(QLineEdit.Password)
        lay.addWidget(self.webdav_pass)
        lay.addWidget(label("云端文件夹", "hint"))
        self.webdav_folder = QLineEdit("Ludonimbus")
        lay.addWidget(self.webdav_folder)
        lay.addStretch(1)
        return page

    def _s3_form(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 8, 0, 0)
        lay.setSpacing(6)
        lay.addWidget(label("Endpoint", "hint"))
        self.s3_endpoint = QLineEdit()
        self.s3_endpoint.setPlaceholderText("https://s3.us-east-1.amazonaws.com")
        lay.addWidget(self.s3_endpoint)
        lay.addWidget(label("Bucket", "hint"))
        self.s3_bucket = QLineEdit()
        lay.addWidget(self.s3_bucket)
        lay.addWidget(label("Access Key", "hint"))
        self.s3_key = QLineEdit()
        lay.addWidget(self.s3_key)
        lay.addWidget(label("Secret Key", "hint"))
        self.s3_secret = QLineEdit()
        self.s3_secret.setEchoMode(QLineEdit.Password)
        lay.addWidget(self.s3_secret)
        lay.addWidget(label("Region（可选） / 前缀", "hint"))
        row = QHBoxLayout()
        self.s3_region = QLineEdit()
        self.s3_region.setPlaceholderText("us-east-1")
        row.addWidget(self.s3_region)
        self.s3_prefix = QLineEdit("Ludonimbus")
        row.addWidget(self.s3_prefix)
        lay.addLayout(row)
        self.s3_path_style = QCheckBox("路径风格寻址（MinIO 等自建存储通常要勾）")
        lay.addWidget(self.s3_path_style)
        lay.addStretch(1)
        return page

    def _submit(self) -> None:
        kind = str(self.kind.currentData())
        self.ok.setEnabled(False)
        self.hint.setText("正在连接并测试…")

        def worker() -> None:
            try:
                if kind == "folder":
                    path = self.folder_path.text().strip()
                    if not path:
                        raise ValueError("先填文件夹路径")
                    ludonimbus.cloud_set_folder(self.page.ctx.root, path)
                elif kind == "webdav":
                    url = self.webdav_url.text().strip()
                    if not url:
                        raise ValueError("先填 WebDAV 地址")
                    ludonimbus.cloud_set_webdav(
                        self.page.ctx.root, url,
                        self.webdav_user.text().strip(),
                        self.webdav_pass.text(),
                        self.webdav_folder.text().strip() or "Ludonimbus")
                else:
                    endpoint = self.s3_endpoint.text().strip()
                    bucket = self.s3_bucket.text().strip()
                    key = self.s3_key.text().strip()
                    if not (endpoint and bucket and key):
                        raise ValueError("Endpoint、Bucket、Access Key 都要填")
                    ludonimbus.cloud_set_s3(
                        self.page.ctx.root, endpoint, bucket, key,
                        self.s3_secret.text(),
                        region=self.s3_region.text().strip(),
                        prefix=self.s3_prefix.text().strip() or "Ludonimbus",
                        path_style=self.s3_path_style.isChecked())
            except Exception as exc:  # noqa: BLE001
                self.hint.setText(f"连接失败：{exc}")
                self.ok.setEnabled(True)
                return
            self.page.ctx.toast.emit("云盘已连接", False)
            self.page.refresh()
            self.accept()

        utils.submit(worker)

    def _disconnect(self) -> None:
        if QMessageBox.question(
                self, "断开云盘",
                "断开后本机不再同步，但云端已有的存档不会被删除。") != QMessageBox.Yes:
            return
        self.ok.setEnabled(False)

        def worker() -> None:
            try:
                ludonimbus.cloud_disconnect(self.page.ctx.root)
            except Exception as exc:  # noqa: BLE001
                self.hint.setText(f"断开失败：{exc}")
                self.ok.setEnabled(True)
                return
            self.page.ctx.toast.emit("已断开云盘", False)
            self.page.refresh()
            self.accept()

        utils.submit(worker)
