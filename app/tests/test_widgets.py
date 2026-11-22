"""控件级回归测试：FeatRow 的开关必须点得动。

用标准库 unittest，不额外依赖 pytest：

    QT_QPA_PLATFORM=offscreen .venv/Scripts/python.exe app/tests/test_widgets.py -v
"""

from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtCore import QPoint, Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from sbs import theme  # noqa: E402
from sbs.widgets import FeatRow  # noqa: E402

_APP: QApplication | None = None


def setUpModule() -> None:
    global _APP
    _APP = QApplication.instance() or QApplication([])
    _APP.setStyleSheet(theme.QSS)


class FeatRowTest(unittest.TestCase):
    def test_unchecked_row_stays_interactive(self) -> None:
        """回归：动态属性曾用 enabled，把整行 setEnabled(False) 了，勾选框点不动。"""
        row = FeatRow("登录前全部请求", 9, checked=False)
        self.assertTrue(row.isEnabled(), "未勾选的行不能是禁用状态")
        self.assertTrue(row.check.isEnabled())
        self.assertEqual(row.property("on"), "false")

    def test_click_toggles_and_updates_style_property(self) -> None:
        row = FeatRow("登录前全部请求", 9, checked=False)
        row.show()
        QTest.mouseClick(row.check, Qt.LeftButton, pos=QPoint(30, row.check.height() // 2))
        self.assertTrue(row.is_checked())
        self.assertEqual(row.property("on"), "true")

        QTest.mouseClick(row.check, Qt.LeftButton, pos=QPoint(30, row.check.height() // 2))
        self.assertFalse(row.is_checked())
        self.assertEqual(row.property("on"), "false")

    def test_clicking_row_background_toggles(self) -> None:
        row = FeatRow("登录前全部请求", 9, checked=False)
        row.resize(520, 40)
        row.show()
        QTest.mouseClick(row, Qt.LeftButton, pos=QPoint(360, row.height() // 2))
        self.assertTrue(row.is_checked())

    def test_locked_row_ignores_clicks(self) -> None:
        row = FeatRow("下载更新", 7, locked=True)
        row.resize(520, 40)
        row.show()
        QTest.mouseClick(row, Qt.LeftButton, pos=QPoint(120, row.height() // 2))
        self.assertFalse(row.is_checked())
        self.assertEqual(row.property("on"), "false")


if __name__ == "__main__":
    unittest.main()
