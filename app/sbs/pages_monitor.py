"""总览与流量监视页面。"""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import QAbstractTableModel, QModelIndex, Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QComboBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QTableView,
    QVBoxLayout,
    QWidget,
)

from . import theme, utils
from .context import AppContext
from .widgets import Card, StatTile, button, label


class OverviewPage(QWidget):
    def __init__(self, ctx: AppContext, on_quit, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.ctx = ctx
        self._on_quit = on_quit

        root = QVBoxLayout(self)
        root.setContentsMargins(26, 22, 26, 22)
        root.setSpacing(16)

        head = QVBoxLayout()
        head.setSpacing(3)
        head.addWidget(label("总览", "pageTitle"))
        head.addWidget(label("Steam 网页走中转，游戏下载保持直连", "pageSub"))
        root.addLayout(head)

        self.warn = QLabel()
        self.warn.setObjectName("warnBar")
        self.warn.setWordWrap(True)
        self.warn.hide()
        root.addWidget(self.warn)

        tiles = QHBoxLayout()
        tiles.setSpacing(12)
        self.tiles = {
            "core": StatTile("核心状态", "启动中…"),
            "proxy": StatTile("系统代理", "—"),
            "upstream": StatTile("上游代理", "—"),
            "uptime": StatTile("已运行", "0 分"),
        }
        for tile in self.tiles.values():
            tiles.addWidget(tile)
        root.addLayout(tiles)

        stats = QHBoxLayout()
        stats.setSpacing(12)
        self.stats = {
            "total": StatTile("累计请求", "0"),
            "proxied": StatTile("中转", "0"),
            "direct": StatTile("直连", "0"),
            "traffic": StatTile("累计流量", "0 B"),
        }
        for tile in self.stats.values():
            stats.addWidget(tile)
        root.addLayout(stats)

        actions = Card("快捷操作")
        row = QHBoxLayout()
        row.setSpacing(10)
        self.btn_start_steam = button("启动 Steam", "primary")
        self.btn_restart_steam = button("重启 Steam（应用代理）", "ghost")
        self.btn_refresh_web = button("刷新网页进程", "ghost")
        self.btn_quit = button("退出程序", "ghost")
        for btn in (self.btn_start_steam, self.btn_restart_steam, self.btn_refresh_web, self.btn_quit):
            row.addWidget(btn)
        row.addStretch(1)
        actions.add_layout(row)
        actions.add(label(
            "「重启 Steam」会彻底关闭再启动客户端；「刷新网页进程」只结束 steamwebhelper，"
            "登录状态与正在运行的游戏都不受影响，通常这样就能让新代理生效。", "muted", wrap=True))
        root.addWidget(actions)

        chain = Card("代理链路")
        grid = QGridLayout()
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(8)
        self.chain_labels: dict[str, QLabel] = {}
        for row_idx, (key, title) in enumerate((
            ("web", "网页 / 登录 / 商店"),
            ("download", "游戏下载 / 内容 CDN"),
            ("local", "本地代理监听"),
        )):
            grid.addWidget(label(title, "muted"), row_idx, 0)
            value = QLabel("—")
            value.setObjectName("mono")
            self.chain_labels[key] = value
            grid.addWidget(value, row_idx, 1)
        grid.setColumnStretch(1, 1)
        chain.add_layout(grid)
        root.addWidget(chain)
        root.addStretch(1)

        self.btn_start_steam.clicked.connect(self._start_steam)
        self.btn_restart_steam.clicked.connect(self._restart_steam)
        self.btn_refresh_web.clicked.connect(self._refresh_web)
        self.btn_quit.clicked.connect(self._on_quit)

        ctx.stateChanged.connect(self.refresh)
        ctx.eventsUpdated.connect(self._on_events)
        ctx.configUpdated.connect(lambda _cfg: self.refresh())

    # ------------------------------------------------------------------
    def _toast(self, message: str, error: bool = False) -> None:
        self.ctx.toast.emit(message, error)

    def _start_steam(self) -> None:
        try:
            path = self.ctx.start_steam()
        except Exception as exc:  # noqa: BLE001
            self._toast(f"启动 Steam 失败：{exc}", True)
            return
        self._toast(f"已启动 {path}")

    def _restart_steam(self) -> None:
        try:
            path, killed = self.ctx.restart_steam()
        except Exception as exc:  # noqa: BLE001
            self._toast(f"重启 Steam 失败：{exc}", True)
            return
        self._toast(f"已结束 {killed} 个进程并重新启动 Steam")
        self.refresh()

    def _refresh_web(self) -> None:
        killed = self.ctx.refresh_web()
        if killed:
            self._toast(f"已重启 {killed} 个网页进程，代理设置已重新下发")
        else:
            self._toast("已重新下发代理设置，未发现需要重启的网页进程")
        self.refresh()

    def _on_events(self, _payload: object) -> None:
        self._fill_stats()

    def _fill_stats(self) -> None:
        stats = self.ctx.stats or {}
        self.stats["total"].set_value(str(stats.get("total", 0)))
        self.stats["proxied"].set_value(str(stats.get("proxied", 0)), theme.ACCENT)
        self.stats["direct"].set_value(str(stats.get("direct", 0)))
        total_bytes = int(stats.get("bytesUp", 0)) + int(stats.get("bytesDown", 0))
        self.stats["traffic"].set_value(utils.fmt_bytes(total_bytes))

    def refresh(self) -> None:
        cfg = self.ctx.config or {}
        self.tiles["core"].set_value("运行中" if self.ctx.core_alive else "未运行",
                                     theme.GREEN if self.ctx.core_alive else theme.RED)
        if self.ctx.skip_system_proxy:
            self.tiles["proxy"].set_value("已跳过", theme.GOLD)
        elif self.ctx.proxy_configured:
            self.tiles["proxy"].set_value("已接管", theme.ACCENT)
        else:
            self.tiles["proxy"].set_value("未接管", theme.MUTED)
        upstream = str(cfg.get("upstream") or "")
        self.tiles["upstream"].set_value("直连" if not upstream else _short_upstream(upstream))
        self.tiles["uptime"].set_value(utils.fmt_duration(self.ctx.uptime_ms()))

        self.chain_labels["web"].setText(
            ("→ " + _short_upstream(upstream)) if upstream else "→ 直连（未配置上游代理）")
        self.chain_labels["download"].setText("→ 直连（规则命中 steam-cdn / game 下载域名）")
        self.chain_labels["local"].setText(self.ctx.listen)

        self._fill_stats()

        # Steam 已在运行时不自动接管：旧 steamwebhelper 仍握着旧代理
        if self.ctx.steam_pre_existing and self.ctx.steam_running():
            self.warn.setText(
                "检测到 Steam 已经在运行：旧的网页进程不会重新读取代理设置。"
                "点击「刷新网页进程」即可让新代理生效；如果界面仍然打不开，再用「重启 Steam」。")
            self.warn.show()
        else:
            self.warn.hide()


def _short_upstream(url: str) -> str:
    text = url.replace("socks5h://", "socks5://")
    return text if len(text) <= 30 else text[:29] + "…"


class EventsModel(QAbstractTableModel):
    COLUMNS = ("时间", "走向", "目标", "请求", "状态", "流量", "耗时", "规则")

    def __init__(self) -> None:
        super().__init__()
        self.rows: list[dict[str, Any]] = []

    def set_events(self, events: list[dict[str, Any]]) -> None:
        self.beginResetModel()
        self.rows = list(reversed(events))[:300]
        self.endResetModel()

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:  # noqa: N802
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent: QModelIndex = QModelIndex()) -> int:  # noqa: N802
        return 0 if parent.isValid() else len(self.COLUMNS)

    def headerData(self, section: int, orientation, role=Qt.DisplayRole):  # noqa: N802
        if role == Qt.DisplayRole and orientation == Qt.Horizontal:
            return self.COLUMNS[section]
        return None

    def data(self, index: QModelIndex, role: int = Qt.DisplayRole):
        if not index.isValid():
            return None
        row = self.rows[index.row()]
        col = index.column()
        if role == Qt.ForegroundRole:
            action = str(row.get("action", ""))
            if action == "proxy":
                return QColor(theme.ACCENT)
            if action == "block":
                return QColor(theme.RED)
            return QColor(theme.MUTED)
        if role != Qt.DisplayRole:
            return None
        if col == 0:
            return str(row.get("time", ""))[:8]
        if col == 1:
            return {"proxy": "PROXY", "direct": "DIRECT", "block": "BLOCK"}.get(
                str(row.get("action", "")), str(row.get("action", "")))
        if col == 2:
            host = str(row.get("host", ""))
            port = row.get("port") or 0
            return host if port in (0, 80, 443) else f"{host}:{port}"
        if col == 3:
            path = utils.clamp_text(str(row.get("path", "") or "/"), 70)
            return f'{row.get("method", "")} {path}'
        if col == 4:
            return str(row.get("status", ""))
        if col == 5:
            return utils.fmt_bytes(int(row.get("bytesDown", 0)) + int(row.get("bytesUp", 0)))
        if col == 6:
            return f'{row.get("durationMs", 0)}ms'
        if col == 7:
            return str(row.get("rule", ""))
        return None


class TrafficPage(QWidget):
    def __init__(self, ctx: AppContext, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.ctx = ctx
        self._filter = "all"

        root = QVBoxLayout(self)
        root.setContentsMargins(26, 22, 26, 22)
        root.setSpacing(14)

        head = QHBoxLayout()
        titles = QVBoxLayout()
        titles.setSpacing(3)
        titles.addWidget(label("流量监视", "pageTitle"))
        titles.addWidget(label("实时显示经过本地代理的请求，最多保留最近 300 条", "pageSub"))
        head.addLayout(titles)
        head.addStretch(1)
        self.filter_box = QComboBox()
        self.filter_box.addItem("全部走向", "all")
        self.filter_box.addItem("仅 PROXY", "proxy")
        self.filter_box.addItem("仅 DIRECT", "direct")
        self.filter_box.addItem("仅 BLOCK", "block")
        self.filter_box.setFixedWidth(130)
        self.filter_box.currentIndexChanged.connect(self._on_filter)
        head.addWidget(self.filter_box)
        root.addLayout(head)

        stats = QHBoxLayout()
        stats.setSpacing(12)
        self.stats = {
            "total": StatTile("累计请求", "0"),
            "proxied": StatTile("中转", "0"),
            "direct": StatTile("直连", "0"),
            "blocked": StatTile("已拦截", "0"),
        }
        for tile in self.stats.values():
            stats.addWidget(tile)
        root.addLayout(stats)

        frame = QFrame()
        frame.setObjectName("card")
        frame_layout = QVBoxLayout(frame)
        frame_layout.setContentsMargins(1, 1, 1, 1)
        self.model = EventsModel()
        self.table = QTableView()
        self.table.setModel(self.model)
        self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().setVisible(False)
        self.table.setShowGrid(False)
        self.table.setSelectionBehavior(QTableView.SelectRows)
        self.table.setEditTriggers(QTableView.NoEditTriggers)
        self.table.horizontalHeader().setStretchLastSection(True)
        header = self.table.horizontalHeader()
        widths = (72, 70, 210, 300, 62, 78, 64)
        for i, width in enumerate(widths):
            header.resizeSection(i, width)
        frame_layout.addWidget(self.table)
        root.addWidget(frame, 1)

        ctx.eventsUpdated.connect(self._on_events)

    def _on_filter(self, _index: int) -> None:
        self._filter = self.filter_box.currentData() or "all"
        self._render()

    def _on_events(self, payload: object) -> None:
        data = dict(payload or {})
        stats = dict(data.get("stats") or {})
        self.stats["total"].set_value(str(stats.get("total", 0)))
        self.stats["proxied"].set_value(str(stats.get("proxied", 0)), theme.ACCENT)
        self.stats["direct"].set_value(str(stats.get("direct", 0)))
        self.stats["blocked"].set_value(str(stats.get("blocked", 0)), theme.RED)
        self._render()

    def _render(self) -> None:
        events = self.ctx.events
        if self._filter != "all":
            events = [e for e in events if str(e.get("action")) == self._filter]
        self.model.set_events(events)
        self.table.scrollToTop()
