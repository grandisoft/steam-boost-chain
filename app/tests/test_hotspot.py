"""链式热点：插件登记、驱动检测、页面与模式保存。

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
    "settings": {"mode": "split", "adapter": "", "autoStart": False},
}


class HotspotKindTest(unittest.TestCase):
    def test_kind_is_registered(self) -> None:
        self.assertIn(plugin_kinds.HOTSPOT, plugin_kinds.KINDS)
        self.assertEqual(plugin_kinds.title(plugin_kinds.HOTSPOT), "链式热点")
        self.assertTrue(plugin_kinds.note(plugin_kinds.HOTSPOT))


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

    def _page(self) -> HotspotPage:
        # save_patch 是异步写核心的，测试里截下载荷即可判断有没有真的落盘。
        self.captured: dict = {}
        self.ctx.save_patch = lambda patch, autostart_toggle=None: self.captured.update(patch)
        page = HotspotPage(self.ctx, self.plugin)
        self.addCleanup(page.deleteLater)
        return page

    def test_page_builds_with_split_default(self) -> None:
        page = self._page()
        self.assertTrue(page.mode_split.isChecked())
        self.assertFalse(page.mode_global.isChecked())
        self.assertFalse(page.toggle_btn.isEnabled(), "核心未运行时应禁用开启按钮")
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
            "running": True, "mode": "global", "ssid": "ChainHotspot",
            "gateway": "192.168.137.1", "clients": 2, "connections": 7,
            "bytesUp": 1024, "bytesDown": 2048,
        })
        self.assertEqual(page.toggle_btn.text(), "关闭热点")
        self.assertEqual(page.tile_clients.value_label.text(), "2")
        self.assertEqual(page.tile_conns.value_label.text(), "7")
        self.assertIn("192.168.137.1", page.detail_label.text())
        self.assertTrue(page.mode_global.isChecked())
        # 回填不能反过来改插件设置
        self.assertEqual(self.plugin["settings"]["mode"], "split")


    def test_busy_state_disables_toggle(self) -> None:
        page = self._page()
        page._apply_state({"running": False, "busy": True, "phase": "starting"})
        self.assertFalse(page.toggle_btn.isEnabled(), "开关过程中不该再点第二次")
        self.assertIn("正在开启", page.state_text.text())
        self.assertEqual(page.state_chip.text(), "处理中")

        page._apply_state({"running": True, "busy": False})
        self.assertTrue(page.toggle_btn.isEnabled())
        self.assertEqual(page.toggle_btn.text(), "关闭热点")

    def test_request_kinds_are_separate(self) -> None:
        # 共用一个 kind 时，正在飞的轮询会把点击「开启热点」挡掉。
        from sbs import pages_hotspot

        self.assertEqual(len(set(pages_hotspot._KINDS)), len(pages_hotspot._KINDS))
        self.assertIn("hotspot", pages_hotspot._KINDS)


if __name__ == "__main__":
    unittest.main()
