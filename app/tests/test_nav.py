"""侧栏「插件」分组与版本号的回归测试。

运行：

    QT_QPA_PLATFORM=offscreen .venv/Scripts/python.exe app/tests/test_nav.py -v

只构造界面，不启动核心：`AppContext` 允许在 boot 之前直接把 config 填进去，
页面读的就是这份字典。
"""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtWidgets import QApplication, QLabel  # noqa: E402

from sbs import paths, theme  # noqa: E402
from sbs.context import AppContext  # noqa: E402
from sbs.pages_dns import DnsSplitPage  # noqa: E402
from sbs.widgets import NavButton  # noqa: E402
from sbs.window import PLUGIN_GROUP_TITLE, MainWindow  # noqa: E402

_APP: QApplication | None = None

GAME = {
    "id": "wuwa-global",
    "kind": "game",
    "name": "鸣潮国际服",
    "enabled": True,
    "features": [
        {"id": "prelogin", "name": "登录成功之前", "action": "proxy", "enabled": True,
         "hosts": ["*.aki-game.net"]},
        {"id": "download", "name": "下载更新与版本检测", "action": "direct", "enabled": True,
         "hosts": ["*.aki-game2.net"]},
    ],
}
OTHER = {
    "id": "demo-tool",
    "kind": "tool",
    "name": "演示插件",
    "enabled": False,
    "features": [{"id": "web", "name": "网页", "action": "proxy", "enabled": True,
                  "hosts": ["example.com"]}],
}
DNS = {
    "id": "dns-split",
    "kind": "dns",
    "name": "分路解析",
    "enabled": False,
    "features": [{"id": "doh", "name": "远端 DoH 经代理", "action": "proxy",
                  "enabled": False, "hosts": []}],
    "settings": {},
}
HIDDEN_HOTSPOT = {
    "id": "chain-hotspot",
    "kind": "hotspot",
    "name": "链式热点",
    "enabled": True,
    "features": [],
    "settings": {"mode": "split", "autoStart": False},
}


def setUpModule() -> None:
    global _APP
    _APP = QApplication.instance() or QApplication([])
    _APP.setStyleSheet(theme.QSS)


def _config(games: list[dict]) -> dict:
    return {
        "listen": "127.0.0.1:27777",
        "controlListen": "127.0.0.1:27778",
        "guiListen": "127.0.0.1:27779",
        "upstream": "socks5://127.0.0.1:61080",
        "rules": [],
        "games": games,
        "gamesVersion": 4,
        "logDir": "logs",
        "pluginsDir": "plugins",
        "mode": "auto",
        "defaultAction": "direct",
        "retention": 1000,
        "closeAction": "exit",
        "autostart": False,
    }


class PluginGroupTest(unittest.TestCase):
    def _window(self, games: list[dict]) -> MainWindow:
        ctx = AppContext(Path(tempfile.mkdtemp(prefix="sbc-nav-")))
        ctx.config = _config(games)
        return MainWindow(ctx)

    def test_game_accelerator_is_an_item_inside_plugin_group(self) -> None:
        win = self._window([GAME])
        try:
            # 分组标题在侧栏里，分组容器里只有一个二级入口：游戏加速
            self.assertIn(PLUGIN_GROUP_TITLE,
                          [lbl.text() for lbl in win.centralWidget().findChildren(QLabel)])
            items = win.plugin_nav_box.findChildren(NavButton)
            self.assertEqual(len(items), 1)
            self.assertIn("游戏加速", items[0].text())
            self.assertEqual(items[0].objectName(), "navSub")
            self.assertIs(win.nav_buttons["plugin:game"], items[0])
        finally:
            win.deleteLater()

    def test_switch_opens_game_page_and_marks_nav(self) -> None:
        win = self._window([GAME])
        try:
            win.switch("games")  # 旧名字也认
            self.assertIs(win.stack.currentWidget(), win.pages["plugin:game"])
            self.assertTrue(win.nav_buttons["plugin:game"].isChecked())
            self.assertEqual(win.pages["plugin:game"].kind, "game")
        finally:
            win.deleteLater()

    def test_each_kind_gets_its_own_entry_and_page(self) -> None:
        win = self._window([GAME, OTHER])
        try:
            self.assertIn("plugin:tool", win.nav_buttons)
            game_page = win.pages["plugin:game"]
            tool_page = win.pages["plugin:tool"]
            self.assertEqual([p["id"] for p in game_page._plugins()], ["wuwa-global"])
            self.assertEqual([p["id"] for p in tool_page._plugins()], ["demo-tool"])
        finally:
            win.deleteLater()

    def test_hidden_hotspot_gets_no_sidebar_entry(self) -> None:
        # 链式热点已下线：即便老配置里还带着它，也不能出现分类入口或卡片。
        win = self._window([GAME, HIDDEN_HOTSPOT])
        try:
            self.assertNotIn("plugin:hotspot", win.nav_buttons)
            self.assertNotIn("plugin:hotspot", win.pages)
            items = win.plugin_nav_box.findChildren(NavButton)
            self.assertEqual(len(items), 1)
            self.assertIn("游戏加速", items[0].text())
            self.assertEqual(
                [p["id"] for p in win.pages["plugin:game"]._plugins()],
                ["wuwa-global"])
        finally:
            win.deleteLater()

    def test_dns_kind_opens_the_split_resolution_page(self) -> None:
        win = self._window([GAME, DNS])
        try:
            page = win.pages["plugin:dns"]
            self.assertIsInstance(page, DnsSplitPage)
            self.assertIn("分路解析", win.nav_buttons["plugin:dns"].text())
            # 分组顺序：游戏加速在前，分路解析在后
            items = [b.text() for b in win.plugin_nav_box.findChildren(NavButton)]
            self.assertIn("游戏加速", items[0])
            self.assertIn("分路解析", items[1])
        finally:
            win.deleteLater()


class VersionTest(unittest.TestCase):
    def test_version_keeps_1_0_0_with_channel_build(self) -> None:
        self.assertEqual(paths.APP_VERSION, "1.0.0")
        # 通道区分开发期出包：alpha 打样、beta 公测；序号由 build.sh 每次 +1，
        # 源码里存的是"上一次用过的值"，所以允许为 0（尚未出过该通道的包）。
        self.assertIn(paths.APP_CHANNEL, ("alpha", "beta"))
        self.assertGreaterEqual(paths.APP_ALPHA, 0)
        self.assertEqual(
            paths.version_full(), f"1.0.0-{paths.APP_CHANNEL}-{paths.APP_ALPHA}")
        self.assertEqual(
            paths.version_text(), f"v1.0.0-{paths.APP_CHANNEL}-{paths.APP_ALPHA}")


if __name__ == "__main__":
    unittest.main()
