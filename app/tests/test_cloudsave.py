"""云存档+：插件登记、Ludonimbus 配置解析、安装探测、页面渲染。

运行：

    QT_QPA_PLATFORM=offscreen .venv/Scripts/python.exe app/tests/test_cloudsave.py -v
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtWidgets import QApplication  # noqa: E402

from sbs import ludonimbus, plugin_kinds, theme  # noqa: E402
from sbs.context import AppContext  # noqa: E402
from sbs.pages_cloudsave import CloudSavePage  # noqa: E402

_APP: QApplication | None = None

PLUGIN = {
    "id": "ludonimbus",
    "kind": "cloudsave",
    "name": "云存档+",
    "enabled": True,
    "features": [],
    "settings": {"installPath": "", "autoStart": False},
}

# 一份贴近真实形状的 config.json（字段名照 serde rename_all = camelCase）。
CONFIG = {
    "version": 1,
    "device": {"id": "d-abc", "name": "客厅电脑"},
    "cloud": {"kind": "webDav", "url": "https://nas.local/dav", "username": "me", "folder": "Ludonimbus"},
    "steam": {"root": None, "account": None},
    "retention": {"keepRecent": 20, "keepDailyDays": 30},
    "networkTimeoutSecs": 8,
    "games": [
        {
            "key": "ship-of-harkinian",
            "name": "Ship of Harkinian",
            "adapter": "soh",
            "args": "",
            "saves": [],
            "exclude": [],
            "waitFor": [],
            "roots": {},
            "autoSync": True,
            "steam": {"account": "123", "appid": 4000, "enabled": True},
        },
        {
            "key": "ryujinx-totk",
            "name": "王国之泪",
            "args": "",
            "saves": [],
            "exclude": [],
            "waitFor": [],
            "roots": {},
            "autoSync": False,
            "steam": {},
        },
    ],
    "previousCloud": None,
    "language": "zh-CN",
    "onboarding": {},
}

NOW = time.time()
STATE = {
    "games": {
        "ship-of-harkinian": {
            "lastSyncedId": "s-1",
            "lastSyncAt": "2026-11-24T10:00:00Z",
            "pending": [],
        },
        "ryujinx-totk": {
            "lastSyncAt": None,
            "pending": [{"id": "p-1"}, {"id": "p-2"}],
            "conflict": {"cloudId": "s-9"},
            "lastError": "cloud unreachable",
        },
    }
}


class KindTest(unittest.TestCase):
    def test_kind_registered(self) -> None:
        self.assertIn(plugin_kinds.CLOUDSYNC, plugin_kinds.KINDS)
        self.assertEqual(plugin_kinds.title(plugin_kinds.CLOUDSYNC), "云存档+")
        self.assertTrue(plugin_kinds.note(plugin_kinds.CLOUDSYNC))


class ConfigParseTest(unittest.TestCase):
    def setUp(self) -> None:
        self.home = Path(tempfile.mkdtemp(prefix="sbc-ludo-"))
        (self.home / "config.json").write_text(
            json.dumps(CONFIG, ensure_ascii=False), encoding="utf-8")
        (self.home / "state.json").write_text(
            json.dumps(STATE, ensure_ascii=False), encoding="utf-8")
        self._env = mock.patch.dict(os.environ, {"LUDONIMBUS_HOME": str(self.home)})
        self._env.start()
        self.addCleanup(self._env.stop)

    def test_data_dir_follows_env(self) -> None:
        self.assertEqual(ludonimbus.data_dir(), self.home)
        self.assertEqual(ludonimbus.config_file(), self.home / "config.json")

    def test_games_merge_config_and_state(self) -> None:
        status = ludonimbus.probe(Path(tempfile.mkdtemp(prefix="sbc-root-")))
        self.assertEqual(len(status.games), 2)
        # 按最近同步时间倒序：同步过的排在前面
        first, second = status.games
        self.assertEqual(first.key, "ship-of-harkinian")
        self.assertTrue(first.auto_sync)
        self.assertTrue(first.steam)
        self.assertGreater(first.last_sync, 0)

        self.assertEqual(second.key, "ryujinx-totk")
        self.assertFalse(second.auto_sync)
        self.assertEqual(second.pending, 2)
        self.assertTrue(second.conflict)
        self.assertEqual(second.error, "cloud unreachable")

    def test_summary_counters(self) -> None:
        status = ludonimbus.probe(Path(tempfile.mkdtemp(prefix="sbc-root-")))
        self.assertEqual(status.auto_sync, 1)
        self.assertEqual(status.pending, 2)
        self.assertEqual(status.conflicts, 1)
        self.assertEqual(status.device, "客厅电脑")
        self.assertTrue(status.cloud_ready)

    def test_cloud_label(self) -> None:
        self.assertEqual(ludonimbus.cloud_label(CONFIG["cloud"])[1], "https://nas.local/dav")
        self.assertEqual(ludonimbus.cloud_label({"kind": "s3", "bucket": "b", "endpoint": "e"})[1], "b @ e")
        self.assertEqual(ludonimbus.cloud_label({"kind": "localFolder", "path": "D:\\save"})[1], "D:\\save")
        self.assertEqual(ludonimbus.cloud_label(None), ("none", "未连接云盘"))
        self.assertEqual(ludonimbus.cloud_name("localFolder"), "文件夹")

    def test_broken_files_do_not_raise(self) -> None:
        (self.home / "config.json").write_text("{not json", encoding="utf-8")
        status = ludonimbus.probe(Path(tempfile.mkdtemp(prefix="sbc-root-")))
        self.assertEqual(status.games, [])
        self.assertEqual(status.cloud_kind, "none")


class TimeTextTest(unittest.TestCase):
    def test_relative_text(self) -> None:
        now = time.time()
        self.assertEqual(ludonimbus.last_sync_text(0), "从未同步")
        self.assertEqual(ludonimbus.last_sync_text(now - 10, now), "刚刚")
        self.assertEqual(ludonimbus.last_sync_text(now - 600, now), "10 分钟前")
        self.assertEqual(ludonimbus.last_sync_text(now - 7200, now), "2 小时前")
        self.assertEqual(ludonimbus.last_sync_text(now - 86400 * 3, now), "3 天前")


class DetectTest(unittest.TestCase):
    def test_override_points_at_exe(self) -> None:
        root = Path(tempfile.mkdtemp(prefix="sbc-ludo-inst-"))
        exe = root / "Ludonimbus.exe"
        exe.write_bytes(b"stub")
        inst = ludonimbus.detect(str(exe))
        self.assertIsNotNone(inst)
        self.assertEqual(inst.exe, exe)
        # 也可以给目录
        self.assertEqual(ludonimbus.detect(str(root)).exe, exe)

    def test_override_missing_returns_none(self) -> None:
        self.assertIsNone(ludonimbus.detect(str(Path(tempfile.mkdtemp()) / "nope")))


class PageTest(unittest.TestCase):
    def setUp(self) -> None:
        global _APP
        if _APP is None:
            _APP = QApplication.instance() or QApplication([])
            _APP.setStyleSheet(theme.QSS)
        self.app = _APP
        self.root = Path(tempfile.mkdtemp(prefix="sbc-cloudsave-"))
        os.environ["SBC_ROOT"] = str(self.root)
        self.plugin = json.loads(json.dumps(PLUGIN))
        self.ctx = AppContext(self.root)
        self.ctx.config = {"games": [json.loads(json.dumps(PLUGIN))]}
        self.ctx.core_alive = False

    def _page(self, status: ludonimbus.Status | None = None) -> CloudSavePage:
        self.captured: dict = {}
        self.ctx.save_patch = lambda patch, autostart_toggle=None: self.captured.update(patch)
        # 页面构造时会刷新一次，这里把探测钉死，别去碰真实的 Ludonimbus。
        status = status or ludonimbus.Status(installed=False)
        with mock.patch.object(ludonimbus, "probe", return_value=status):
            page = CloudSavePage(self.ctx, self.plugin)
        page._timer.stop()
        # 构造时那次刷新是异步的，测试里直接灌一次，别跟线程抢时序。
        page._apply(status)
        self.addCleanup(page.deleteLater)
        return page

    def test_not_installed_state(self) -> None:
        page = self._page()
        self.assertEqual(page.main_btn.text(), "下载并安装")
        self.assertIn("未安装", page.state_chip.text())
        self.assertFalse(page.quit_btn.isEnabled())
        self.assertFalse(page.games_empty.isHidden())

    def test_running_state_shows_games(self) -> None:
        status = ludonimbus.Status(
            installed=True, version="0.5.0", exe="C:/x/Ludonimbus.exe", running=True,
            cloud_kind="webDav", cloud_detail="https://nas.local/dav", device="客厅电脑",
            games=[
                ludonimbus.GameRow(key="a", name="Ship of Harkinian", auto_sync=True,
                                   steam=True, last_sync=time.time() - 120),
                ludonimbus.GameRow(key="b", name="王国之泪", auto_sync=False, pending=2),
            ],
        )
        page = self._page(status)
        self.assertEqual(page.main_btn.text(), "打开 Ludonimbus")
        self.assertTrue(page.quit_btn.isEnabled())
        self.assertIn("运行中", page.state_chip.text())
        self.assertEqual(page.tile_games.value_label.text(), "2")
        self.assertEqual(page.tile_pending.value_label.text(), "2")
        self.assertEqual(page.cloud_chip.text(), "WebDAV")
        rows = [r for r in page._rows if not r[0].isHidden()]
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0][1].text(), "Ship of Harkinian")
        self.assertEqual(rows[0][2].text(), "已同步")
        self.assertEqual(rows[1][2].text(), "待上传 2")

    def test_auto_start_persists(self) -> None:
        page = self._page()
        page.auto_cb.setChecked(True)
        self.assertTrue(self.plugin["settings"]["autoStart"])
        self.assertTrue(self.captured["games"][0]["settings"]["autoStart"])

    def test_cloud_not_connected_hint(self) -> None:
        status = ludonimbus.Status(installed=True, version="0.5.0", cloud_kind="none")
        page = self._page(status)
        self.assertIn("还没有连接云盘", page.cloud_label.text())
        self.assertEqual(page.cloud_chip.text(), "未连接")


class AutostartTest(unittest.TestCase):
    def test_disabled_by_default(self) -> None:
        config = {"games": [json.loads(json.dumps(PLUGIN))]}
        self.assertFalse(ludonimbus.autostart(config))

    def test_missing_install_does_not_raise(self) -> None:
        plugin = json.loads(json.dumps(PLUGIN))
        plugin["settings"]["autoStart"] = True
        plugin["settings"]["installPath"] = str(Path(tempfile.mkdtemp()) / "none.exe")
        config = {"games": [plugin]}
        with mock.patch.object(ludonimbus, "is_running", return_value=False):
            self.assertFalse(ludonimbus.autostart(config))


if __name__ == "__main__":
    unittest.main()
