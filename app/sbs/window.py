"""主窗口：左侧导航 + 右侧页面栈 + 托盘。"""

from __future__ import annotations

from PySide6.QtCore import QTimer, Qt
from PySide6.QtGui import QAction, QColor, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMenu,
    QStackedWidget,
    QSystemTrayIcon,
    QVBoxLayout,
    QWidget,
)

from . import icons, paths, plugin_kinds, theme, utils
from .context import AppContext
from .pages_about import AboutPage
from .pages_cloudsave import CloudSavePage
from .pages_config import RulesPage, SettingsPage
from .pages_dns import DnsSplitPage
from .pages_hotspot import HotspotPage
from .pages_plugins import PluginsPage
from .pages_switcher import QuickSwitchPage
from .pages_monitor import OverviewPage, TrafficPage
from .widgets import NavButton

# 侧栏 = 顶部页面 + 「插件」分组（分组里一个插件分类一项）+ 底部页面
NAV_TOP = (
    ("overview", "总览", "◈"),
    ("traffic", "流量监视", "≋"),
)
PLUGIN_GROUP_TITLE = "插件"
NAV_BOTTOM = (
    ("settings", "代理设置", "⚙"),
    ("rules", "规则管理", "≡"),
    ("about", "关于", "◎"),
)
# 旧参数/旧书签里的页面名
PAGE_ALIASES = {
    "games": "plugin:game",
    "plugins": "plugin:game",
}


def _dot(color: str, size: int = 9) -> QPixmap:
    pix = QPixmap(size * 2, size * 2)
    pix.fill(Qt.transparent)
    painter = QPainter(pix)
    painter.setRenderHint(QPainter.Antialiasing)
    painter.setBrush(QColor(color))
    painter.setPen(Qt.NoPen)
    painter.drawEllipse(0, 0, size * 2, size * 2)
    painter.end()
    pix.setDevicePixelRatio(2)
    return pix


class MainWindow(QMainWindow):
    def __init__(self, ctx: AppContext, start_hidden: bool = False) -> None:
        super().__init__()
        self.ctx = ctx
        self._quitting = False

        self.setWindowTitle(f"{paths.APP_NAME} {paths.version_text()}")
        self.setWindowIcon(icons.app_icon())
        self.resize(1280, 720)  # 16:9
        self.setMinimumSize(1080, 640)
        self.setStyleSheet(theme.QSS)

        root = QWidget()
        root.setObjectName("root")
        self.setCentralWidget(root)
        layout = QHBoxLayout(root)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        layout.addWidget(self._build_sidebar())

        self.stack = QStackedWidget()
        self.stack.setObjectName("pages")
        layout.addWidget(self.stack, 1)

        self.pages: dict[str, QWidget] = {}
        self._add_page("overview", OverviewPage(ctx, self.quit_app))
        self._add_page("traffic", TrafficPage(ctx))
        self._add_page("settings", SettingsPage(ctx))
        self._add_page("rules", RulesPage(ctx))
        self._add_page("about", AboutPage(ctx))
        self._plugin_nav_kinds: list[str] = []
        self._sync_plugin_nav()

        self._build_tray()

        # 轮询：只在窗口可见且停留在流量相关页面时拉取，托盘里不耗资源
        self.events_timer = QTimer(self)
        self.events_timer.setInterval(1000)
        self.events_timer.timeout.connect(self._poll_events)
        self.events_timer.start()

        self.state_timer = QTimer(self)
        self.state_timer.setInterval(2000)
        self.state_timer.timeout.connect(self.ctx.stateChanged.emit)
        self.state_timer.start()

        self.clock_timer = QTimer(self)
        self.clock_timer.setInterval(1000)
        self.clock_timer.timeout.connect(self._tick_clock)
        self.clock_timer.start()

        ctx.stateChanged.connect(self._refresh_status)
        ctx.toast.connect(self._show_toast)
        ctx.configUpdated.connect(self._refresh_status)
        ctx.configUpdated.connect(self._sync_plugin_nav)  # 重扫插件后补新入口

        self.switch("overview")
        self._refresh_status()
        if start_hidden:
            QTimer.singleShot(0, self.hide)

    # ------------------------------------------------------------------
    def _build_sidebar(self) -> QWidget:
        side = QWidget()
        side.setObjectName("sidebar")
        side.setFixedWidth(228)
        box = QVBoxLayout(side)
        box.setContentsMargins(16, 18, 14, 14)
        box.setSpacing(4)

        logo = QLabel()
        logo.setPixmap(icons.steam_wordmark(21, "#c6c4c1"))
        logo.setContentsMargins(0, 0, 0, 0)
        box.addWidget(logo)

        sub = QLabel("BOOST  CHAIN")
        sub.setObjectName("brandSub")
        sub.setContentsMargins(1, 2, 0, 0)
        box.addWidget(sub)
        box.addSpacing(20)

        self.nav_group = QButtonGroup(self)
        self.nav_group.setExclusive(True)
        self.nav_buttons: dict[str, NavButton] = {}

        for key, title, icon in NAV_TOP:
            box.addWidget(self._nav_button(key, title, icon))

        # 「插件」分组：标题 + 缩进的一级入口，一个插件分类一项。
        # 内容由 _sync_plugin_nav 填，扫描到新分类时原地重建。
        group_title = QLabel(PLUGIN_GROUP_TITLE)
        group_title.setObjectName("navGroup")
        box.addWidget(group_title)
        self.plugin_nav_box = QWidget()
        self.plugin_nav_layout = QVBoxLayout(self.plugin_nav_box)
        self.plugin_nav_layout.setContentsMargins(0, 0, 0, 0)
        self.plugin_nav_layout.setSpacing(2)
        box.addWidget(self.plugin_nav_box)

        for key, title, icon in NAV_BOTTOM:
            box.addWidget(self._nav_button(key, title, icon))

        box.addStretch(1)

        dot_row = QHBoxLayout()
        dot_row.setSpacing(7)
        self.dot = QLabel()
        self.dot.setPixmap(_dot(theme.GREEN))
        dot_row.addWidget(self.dot)
        self.core_text = QLabel("核心运行中")
        self.core_text.setObjectName("sideFoot")
        dot_row.addWidget(self.core_text)
        dot_row.addStretch(1)
        box.addLayout(dot_row)

        self.uptime_label = QLabel("—")
        self.uptime_label.setObjectName("sideFoot")
        self.uptime_label.setContentsMargins(16, 1, 0, 0)
        box.addWidget(self.uptime_label)

        version = QLabel(paths.version_text())
        version.setObjectName("sideVersion")
        version.setContentsMargins(16, 6, 0, 0)
        box.addWidget(version)
        return side

    def _nav_button(self, key: str, title: str, icon: str, sub: bool = False) -> NavButton:
        btn = NavButton(title, icon, sub=sub)
        btn.clicked.connect(lambda _=False, k=key: self.switch(k))
        self.nav_group.addButton(btn)
        self.nav_buttons[key] = btn
        return btn

    # ------------------------------------------------------------------
    # 插件分组
    # ------------------------------------------------------------------
    def _plugin_kinds(self) -> list[str]:
        """配置里出现过的插件分类，按登记顺序排，老插件默认算游戏加速。"""
        kinds: list[str] = []
        # 链式热点已下线：老配置里的 JSON 不能再在侧栏生成一个可点入口。
        for plugin in plugin_kinds.visible(self.ctx.config.get("games") or []):
            kind = plugin_kinds.kind_of(plugin)
            if kind not in kinds:
                kinds.append(kind)
        if plugin_kinds.GAME not in kinds:
            kinds.append(plugin_kinds.GAME)
        order = {k: index for index, k in enumerate(plugin_kinds.KINDS)}
        kinds.sort(key=lambda k: (order.get(k, len(order)), k))
        return kinds

    def _add_page(self, key: str, page: QWidget) -> None:
        self.pages[key] = page
        self.stack.addWidget(page)

    def _ensure_plugin_page(self, kind: str) -> None:
        key = "plugin:" + kind
        if key in self.pages:
            return
        # 一种插件一种页面：游戏加速是通用卡片页，分路解析和快速切换有自己的设置页
        if kind == plugin_kinds.DNS:
            page = DnsSplitPage(self.ctx)
        elif kind == plugin_kinds.SWITCHER:
            plugin = next((p for p in self.ctx.config.get("games") or []
                           if p.get("kind") == kind), {"id": "quick-switch", "kind": kind})
            page = QuickSwitchPage(self.ctx, plugin)
        elif kind == plugin_kinds.HOTSPOT:
            plugin = next((p for p in self.ctx.config.get("games") or []
                           if p.get("kind") == kind), {"id": "chain-hotspot", "kind": kind})
            page = HotspotPage(self.ctx, plugin)
        elif kind == plugin_kinds.CLOUDSYNC:
            plugin = next((p for p in self.ctx.config.get("games") or []
                           if p.get("kind") == kind), {"id": "ludonimbus", "kind": kind})
            page = CloudSavePage(self.ctx, plugin)
        else:
            page = PluginsPage(self.ctx, kind=kind)
        page.setObjectName("pluginPage")
        self._add_page(key, page)

    def _sync_plugin_nav(self, *_args: object) -> None:
        """按配置里出现的分类重建「插件」分组，一个分类一个入口。"""
        kinds = self._plugin_kinds()
        if kinds == self._plugin_nav_kinds:
            return
        self._plugin_nav_kinds = kinds

        while self.plugin_nav_layout.count():
            item = self.plugin_nav_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()
        for key, btn in list(self.nav_buttons.items()):
            if key.startswith("plugin:"):
                self.nav_group.removeButton(btn)
                del self.nav_buttons[key]

        current = self.stack.currentWidget()
        checked = False
        for kind in kinds:
            self._ensure_plugin_page(kind)
            key = "plugin:" + kind
            self.plugin_nav_layout.addWidget(
                self._nav_button(key, plugin_kinds.title(kind), plugin_kinds.icon(kind), sub=True))
            if self.pages.get(key) is current:
                self.nav_buttons[key].setChecked(True)
                checked = True
        # 正看着的插件分类被删掉了：退到第一个仍在的入口，别留在没有导航的页面上
        if isinstance(current, PluginsPage) and not checked:
            self.switch("plugin:" + kinds[0])

    def _build_tray(self) -> None:
        self.tray: QSystemTrayIcon | None = None
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return
        tray = QSystemTrayIcon(icons.app_icon(), self)
        tray.setToolTip(paths.APP_NAME)
        menu = QMenu()
        show_action = QAction("显示主窗口", self)
        show_action.triggered.connect(self.show_window)
        steam_action = QAction("启动 Steam", self)
        steam_action.triggered.connect(self._tray_start_steam)
        quit_action = QAction("退出", self)
        quit_action.triggered.connect(self.quit_app)
        menu.addAction(show_action)
        menu.addAction(steam_action)
        menu.addSeparator()
        menu.addAction(quit_action)
        tray.setContextMenu(menu)
        tray.activated.connect(self._on_tray_activated)
        tray.show()
        self.tray = tray

    # ------------------------------------------------------------------
    def switch(self, key: str) -> None:
        key = PAGE_ALIASES.get(key, key)
        if key not in self.pages:
            return
        self.stack.setCurrentWidget(self.pages[key])
        button = self.nav_buttons.get(key)
        if button is not None:
            button.setChecked(True)
        page = self.pages[key]
        if hasattr(page, "reload"):
            page.reload()  # type: ignore[attr-defined]
        if hasattr(page, "refresh"):
            page.refresh()  # type: ignore[attr-defined]
        if key in ("overview", "traffic") or key.startswith("plugin:"):
            self.ctx.refresh_events()

    def _poll_events(self) -> None:
        if not self.isVisible() or self.isMinimized():
            return
        current = self.stack.currentWidget()
        if current in (self.pages["overview"], self.pages["traffic"]) or isinstance(
                current, PluginsPage):
            self.ctx.refresh_events()

    def _tick_clock(self) -> None:
        self.uptime_label.setText("运行 " + utils.fmt_duration(self.ctx.uptime_ms()))
        if self.stack.currentWidget() is self.pages["about"]:
            self.pages["about"].refresh()
        if self.stack.currentWidget() is self.pages["overview"]:
            self.pages["overview"].refresh()

    def _refresh_status(self) -> None:
        alive = self.ctx.core_alive
        self.dot.setPixmap(_dot(theme.GREEN if alive else theme.RED))
        self.core_text.setText("核心运行中" if alive else "核心未运行")
        if self.tray is not None:
            self.tray.setToolTip(
                f"{paths.APP_NAME} {paths.version_text()}\n"
                + ("核心运行中" if alive else "核心未运行"))

    def _show_toast(self, message: str, error: bool) -> None:
        utils.log().info("提示: %s", message)
        if self.tray is not None and self.isVisible() is False:
            self.tray.showMessage(
                paths.APP_NAME, message,
                QSystemTrayIcon.Warning if error else QSystemTrayIcon.Information, 4000)
        status = self.statusBar()
        status.showMessage(message, 5000)

    def _tray_start_steam(self) -> None:
        try:
            self.ctx.start_steam()
        except Exception as exc:  # noqa: BLE001
            self._show_toast(f"启动 Steam 失败：{exc}", True)

    def _on_tray_activated(self, reason) -> None:
        if reason in (QSystemTrayIcon.DoubleClick, QSystemTrayIcon.Trigger):
            self.show_window()

    def show_window(self) -> None:
        self.showNormal()
        self.raise_()
        self.activateWindow()

    # ------------------------------------------------------------------
    def closeEvent(self, event) -> None:  # noqa: N802
        action = str(self.ctx.config.get("closeAction") or "exit")
        if action == "tray" and self.tray is not None and not self._quitting:
            event.ignore()
            self.hide()
            return
        event.accept()
        self.quit_app()

    def quit_app(self) -> None:
        if self._quitting:
            return
        self._quitting = True
        self.events_timer.stop()
        self.state_timer.stop()
        self.clock_timer.stop()
        self.hide()
        QApplication.processEvents()
        self.ctx.shutdown()
        if self.tray is not None:
            self.tray.hide()
        QApplication.quit()
