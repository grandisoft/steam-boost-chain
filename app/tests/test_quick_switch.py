"""快速切换插件的解析 / 参数 / 页面回归测试。"""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtWidgets import QApplication  # noqa: E402

from sbs import steam_switch, theme  # noqa: E402
from sbs.context import AppContext  # noqa: E402
from sbs.pages_switcher import QuickSwitchPage  # noqa: E402

VDF = '''"users"
{
    "76561198000000001"
    {
        "AccountName"        "alice"
        "PersonaName"        "爱丽丝"
        "RememberPassword"    "1"
        "MostRecent"          "0"
    }
    "76561198000000002"
    {
        "AccountName"        "bob"
        "PersonaName"        "Bob"
        "RememberPassword"    "1"
        "MostRecent"          "1"
    }
}
'''

PLUGIN = {
    "id": "quick-switch", "kind": "switcher", "name": "快速切换", "enabled": True,
    "settings": {"steamPath": "", "args": {"dev": False, "websocket": True, "multi": False}},
    "features": [],
}


def setUpModule() -> None:
    app = QApplication.instance() or QApplication([])
    app.setStyleSheet(theme.QSS)


class SteamSwitchTest(unittest.TestCase):
    def test_parse_and_sort_by_recent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "loginusers.vdf"
            path.write_text(VDF, encoding="utf-8")
            items = steam_switch.parse_loginusers(path)
            self.assertEqual([a.account for a in items], ["bob", "alice"])
            self.assertEqual(items[0].label, "Bob")
            self.assertEqual(items[1].steamid, "76561198000000001")
            self.assertTrue(items[0].recent)

    def test_launch_args_order(self) -> None:
        self.assertEqual(
            steam_switch.launch_args({"args": {"dev": True, "websocket": True, "multi": True}}),
            ["-dev", "-websocket", "-multi"])
        self.assertEqual(
            steam_switch.launch_args({"args": {"dev": True, "multi": True}}),
            ["-dev", "-multi"])
        self.assertEqual(steam_switch.launch_args({}), [])

    def test_set_value_updates_existing_key(self) -> None:
        block = '\n "AccountName" "alice"\n "MostRecent" "0"\n'
        changed = steam_switch._set_value(block, "MostRecent", "1")
        self.assertIn('"MostRecent" "1"', changed)
        added = steam_switch._set_value(block, "RememberPassword", "1")
        self.assertIn('"RememberPassword"\t\t"1"', added)

    def test_avatar_fallback_is_not_null(self) -> None:
        account = steam_switch.SteamAccount("76561198000000001", "alice", "爱丽丝")
        pix = steam_switch.avatar_pixmap("", account, 40)
        self.assertFalse(pix.isNull())
        self.assertEqual((pix.width(), pix.height()), (40, 40))


class QuickSwitchPageTest(unittest.TestCase):
    def test_page_lists_accounts_with_avatars_and_flags(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "config").mkdir()
            (root / "config" / "loginusers.vdf").write_text(VDF, encoding="utf-8")
            ctx = AppContext(root)
            ctx.config = {"games": [PLUGIN], "pluginsDir": str(root)}
            page = QuickSwitchPage(ctx, dict(PLUGIN))
            page.path_edit.setText(str(root))
            page.reload()
            self.assertEqual(page.accounts_layout.count(), 2)
            self.assertIn("2 个账号", page.count_label.text())
            self.assertEqual(page.path_edit.text(), str(root))
            self.assertFalse(page.arg_boxes["dev"].isChecked())
            self.assertTrue(page.arg_boxes["websocket"].isChecked())
            self.assertEqual(
                steam_switch.launch_args(page._collect_settings()), ["-websocket"])


if __name__ == "__main__":
    unittest.main()
