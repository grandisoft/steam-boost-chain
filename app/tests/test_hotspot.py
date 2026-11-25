"""链式热点：插件登记、驱动检测、页面状态、接管动作。

运行：

    QT_QPA_PLATFORM=offscreen .venv/Scripts/python.exe app/tests/test_hotspot.py -v
"""

from __future__ import annotations

import copy
import os
import sys
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtWidgets import QApplication  # noqa: E402

from sbs import plugin_kinds, theme, windivert  # noqa: E402
from sbs.context import AppContext  # noqa: E402
from sbs.pages_hotspot import HotspotPage  # noqa: E402

_APP: QApplication | None = None

PLUGIN = {
    "id": "chain-hotspot",
    "kind": "hotspot",
    "name": "链式热点",
    "enabled": True,
    "features": [],
    "settings": {"mode": "split", "autoStart": False},
}


class FakeClient:
    """记录页面发出的请求，不让它真的走 HTTP。"""

    def __init__(self) -> None:
        self.posts: list[tuple[str, str, dict]] = []
        self.gets: list[str] = []

    def get(self, kind: str, path: str) -> None:
        self.gets.append(kind)

    def post(self, kind: str, path: str, payload: dict | None = None) -> None:
        self.posts.append((kind, path, dict(payload or {})))


class HotspotKindTest(unittest.TestCase):
    def test_kind_is_hidden(self) -> None:
        # 插件已下线：分类和 id 都进隐藏清单，老配置里的 JSON 也不能冒出来。
        self.assertIn(plugin_kinds.HOTSPOT, plugin_kinds.HIDDEN_KINDS)
        self.assertIn("chain-hotspot", plugin_kinds.HIDDEN_PLUGIN_IDS)
        self.assertTrue(plugin_kinds.is_hidden(PLUGIN))
        self.assertEqual(plugin_kinds.visible([PLUGIN]), [])
        # 文案与页面模块保留，方便日后恢复。
        self.assertEqual(plugin_kinds.title(plugin_kinds.HOTSPOT), "链式热点")
        self.assertTrue(plugin_kinds.note(plugin_kinds.HOTSPOT))

    def test_note_says_hotspot_is_system_owned(self) -> None:
        # 热点归系统管是这个插件的核心前提，文案不能再说"自己开热点"。
        note = plugin_kinds.note(plugin_kinds.HOTSPOT)
        self.assertIn("移动热点", note)
        self.assertNotIn("用无线网卡开", note)


class DivertDetectionTest(unittest.TestCase):
    def test_reports_missing_then_ready(self) -> None:
        root = Path(tempfile.mkdtemp(prefix="sbc-wd-"))
        self.assertFalse(windivert.is_ready(root))
        self.assertEqual(sorted(windivert.missing(root)), sorted(windivert.FILES))

        base = windivert.divert_dir(root)
        base.mkdir(parents=True, exist_ok=True)
        for name in windivert.FILES:
            (base / name).write_bytes(b"stub")
        self.assertTrue(windivert.is_ready(root))
        self.assertEqual(windivert.missing(root), [])

    def test_divert_dir_matches_core_layout(self) -> None:
        root = Path("H:/AI/SteamBooster")
        # 核心读的是 <root>/windivert/WinDivert.dll，两边必须一致。
        self.assertEqual(windivert.divert_dir(root).name, "windivert")


class HotspotPageTest(unittest.TestCase):
    def setUp(self) -> None:
        global _APP
        if _APP is None:
            _APP = QApplication.instance() or QApplication([])
            _APP.setStyleSheet(theme.QSS)
        self.app = _APP
        self.root = Path(tempfile.mkdtemp(prefix="sbc-hotspot-"))
        os.environ["SBC_ROOT"] = str(self.root)
        self.plugin = copy.deepcopy(PLUGIN)
        self.ctx = AppContext(self.root)
        self.ctx.config = {"games": [copy.deepcopy(PLUGIN)], "pluginsDir": str(self.root / "plugins")}
        self.ctx.core_alive = False

    def _page(self, *, driver: bool = True) -> HotspotPage:
        # save_patch 是异步写核心的，测试里截下载荷即可判断有没有真的落盘。
        self.captured: dict = {}
        self.ctx.save_patch = lambda patch, autostart_toggle=None: self.captured.update(patch)
        page = HotspotPage(self.ctx, self.plugin)
        self.addCleanup(page.deleteLater)
        if driver:
            page._divert_ready = True
        return page

    def _online_page(self, *, driver: bool = True) -> HotspotPage:
        """核心在跑的页面：换掉 client，避免真的发请求。"""
        page = self._page(driver=driver)
        self.ctx.core_alive = True
        page.ctx.client = self.client = FakeClient()
        return page

    def test_page_builds_with_split_default(self) -> None:
        page = self._page()
        self.assertTrue(page.mode_split.isChecked())
        self.assertFalse(page.mode_global.isChecked())
        self.assertFalse(page.toggle_btn.isEnabled(), "核心未运行时应禁用接管按钮")
        self.assertIn("核心未运行", page.state_text.text())

    def test_switching_to_global_persists(self) -> None:
        page = self._page()
        page.mode_global.click()
        self.assertEqual(self.plugin["settings"]["mode"], "global")
        saved = self.captured["games"][0]["settings"]
        self.assertEqual(saved["mode"], "global")

    def test_switching_back_to_split_persists(self) -> None:
        self.plugin["settings"]["mode"] = "global"
        self.ctx.config["games"][0]["settings"] = {"mode": "global"}
        page = self._page()
        self.assertTrue(page.mode_global.isChecked())
        page.mode_split.click()
        self.assertEqual(self.plugin["settings"]["mode"], "split")
        self.assertEqual(self.captured["games"][0]["settings"]["mode"], "split")

    def test_auto_start_checkbox_persists(self) -> None:
        page = self._page()
        page.auto_cb.setChecked(True)
        self.assertTrue(self.plugin["settings"]["autoStart"])

    def test_apply_state_reflects_core(self) -> None:
        page = self._page()
        page._apply_state({
            "running": True, "mode": "global", "systemHotspot": True,
            "adapter": "Local Area Connection* 10", "gateway": "192.168.137.1",
            "clients": 2, "connections": 7, "bytesUp": 1024, "bytesDown": 2048,
        })
        self.assertEqual(page.toggle_btn.text(), "停止接管")
        self.assertEqual(page.tile_clients.value_label.text(), "2")
        self.assertEqual(page.tile_conns.value_label.text(), "7")
        self.assertIn("192.168.137.1", page.detail_label.text())
        self.assertEqual(page.system_chip.text(), "已开启")
        self.assertTrue(page.mode_global.isChecked())
        # 回填不能反过来改插件设置
        self.assertEqual(self.plugin["settings"]["mode"], "split")

    def test_system_hotspot_off_shows_open_settings_button(self) -> None:
        page = self._page()
        page._apply_state({"running": False, "systemHotspot": False, "supported": True})
        self.assertEqual(page.system_chip.text(), "未开启")
        self.assertIn("未开启", page.state_text.text())
        # 热点没开时主按钮变成导航：点一下直接去系统的移动热点页。
        self.assertEqual(page.toggle_btn.text(), "打开移动热点")
        self.assertTrue(page.toggle_btn.isEnabled())

    def test_system_hotspot_on_offers_attach(self) -> None:
        page = self._page()
        page._apply_state({"running": False, "systemHotspot": True, "supported": True})
        self.assertEqual(page.state_chip.text(), "待接管")
        self.assertEqual(page.toggle_btn.text(), "开始接管")

    def test_toggle_without_system_hotspot_opens_settings(self) -> None:
        page = self._online_page()
        page._apply_state({"running": False, "systemHotspot": False, "supported": True})
        opened: list[bool] = []
        page._open_system_settings = lambda: opened.append(True)
        page._toggle()
        self.assertEqual(opened, [True], "热点没开时点按钮应跳到系统设置")
        self.assertEqual(self.client.posts, [], "热点没开时不该发接管请求")

    def test_toggle_attach_posts_attach_action(self) -> None:
        page = self._online_page()
        page._apply_state({"running": False, "systemHotspot": True, "supported": True})
        page._toggle()
        self.assertEqual(len(self.client.posts), 1)
        kind, path, payload = self.client.posts[0]
        self.assertEqual(kind, "hotspot-cmd")
        self.assertEqual(path, "/api/hotspot")
        self.assertEqual(payload, {"action": "attach"})

    def test_toggle_while_running_posts_detach(self) -> None:
        page = self._online_page()
        page._apply_state({"running": True, "systemHotspot": True, "supported": True})
        page._toggle()
        self.assertEqual(self.client.posts[0][2], {"action": "detach"})

    def test_toggle_blocks_when_driver_missing(self) -> None:
        page = self._online_page(driver=False)
        page._apply_state({"running": False, "systemHotspot": True, "supported": True})
        page._toggle()
        self.assertEqual(self.client.posts, [], "驱动没装时不该发接管请求")

    def test_unsupported_platform_disables_button(self) -> None:
        page = self._page()
        page._apply_state({"running": False, "systemHotspot": False, "supported": False})
        self.assertEqual(page.toggle_btn.text(), "不可用")
        self.assertFalse(page.toggle_btn.isEnabled())

    def test_busy_state_disables_toggle(self) -> None:
        page = self._page()
        page._apply_state({"running": False, "busy": True, "phase": "attaching"})
        self.assertFalse(page.toggle_btn.isEnabled(), "接管过程中不该再点第二次")
        self.assertIn("正在接管", page.state_text.text())
        self.assertEqual(page.state_chip.text(), "处理中")

        page._apply_state({"running": True, "busy": True, "phase": "detaching"})
        self.assertIn("正在撤销", page.state_text.text())

        page._apply_state({"running": True, "busy": False, "systemHotspot": True})
        self.assertTrue(page.toggle_btn.isEnabled())
        self.assertEqual(page.toggle_btn.text(), "停止接管")

    def test_request_kinds_are_separate(self) -> None:
        # 共用一个 kind 时，正在飞的轮询会把点击「开始接管」挡掉。
        from sbs import pages_hotspot

        self.assertEqual(len(set(pages_hotspot._KINDS)), len(pages_hotspot._KINDS))
        self.assertIn("hotspot", pages_hotspot._KINDS)


if __name__ == "__main__":
    unittest.main()
