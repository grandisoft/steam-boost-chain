"""云存档+：引擎封装、JSON 契约、页面渲染。

运行：

    QT_QPA_PLATFORM=offscreen .venv/Scripts/python.exe app/tests/test_cloudsave.py -v
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from sbs import ludonimbus, plugin_kinds, theme  # noqa: E402
from sbs.context import AppContext  # noqa: E402
from sbs.pages_cloudsave import CloudSavePage  # noqa: E402

_APP: QApplication | None = None


def _wait_until(predicate, timeout: float = 3.0) -> bool:
    """线程池第一次调度可能要几百毫秒，固定 sleep 不可靠。"""
    import time

    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        QTest.qWait(40)
    return False

PLUGIN = {
    "id": "ludonimbus",
    "kind": "cloudsave",
    "name": "云存档+",
    "enabled": True,
    "features": [],
    "settings": {},
}

NOW = datetime.now(timezone.utc)
LAST = (NOW - timedelta(minutes=3)).isoformat().replace("+00:00", "Z")

FAKE_STATUS = {
    "engine": {
        "version": "0.5.0",
        "dataDir": "D:/SBC/cloudsave/data",
        "runner": "D:/SBC/cloudsave/bin/ludonimbus-run.exe",
    },
    "device": {"id": "d-1", "name": "MYPC"},
    "cloud": {
        "kind": "webDav",
        "name": "WebDAV",
        "config": {"kind": "webDav", "url": "https://dav.example.com/me"},
    },
    "steam": {"root": "C:/Steam", "account": "123"},
    "games": [
        {
            "key": "hollow-knight",
            "name": "Hollow Knight",
            "autoSync": True,
            "lastSyncAt": LAST,
            "pending": 0,
            "conflict": None,
            "error": "",
            "steamHealth": {"state": "ok"},
            "steam": {"account": "123", "appid": 42, "enabled": True},
        },
        {
            "key": "celeste",
            "name": "Celeste",
            "autoSync": False,
            "lastSyncAt": None,
            "pending": 2,
            "conflict": {"cloudDevice": "Laptop"},
            "error": "",
            "steamHealth": {"state": "notLinked"},
            "steam": None,
        },
    ],
}


class EngineLayoutTest(unittest.TestCase):
    def test_paths_live_under_program_dir(self) -> None:
        root = Path("D:/SBC")
        self.assertEqual(ludonimbus.bin_dir(root), root / "cloudsave" / "bin")
        self.assertEqual(ludonimbus.data_dir(root), root / "cloudsave" / "data")
        self.assertEqual(ludonimbus.bridge(root).name, "ludonimbus-bridge.exe")
        self.assertEqual(ludonimbus.runner(root).name, "ludonimbus-run.exe")

    def test_env_pins_home_and_runner(self) -> None:
        root = Path(tempfile.mkdtemp(prefix="sbc-cs-"))
        env = ludonimbus.engine_env(root)
        self.assertEqual(Path(env["LUDONIMBUS_HOME"]), ludonimbus.data_dir(root))
        self.assertEqual(Path(env["LUDONIMBUS_RUNNER"]), ludonimbus.runner(root))

    def test_missing_engine_raises_specific_error(self) -> None:
        root = Path(tempfile.mkdtemp(prefix="sbc-cs-"))
        self.assertFalse(ludonimbus.available(root))
        with self.assertRaises(ludonimbus.EngineMissing):
            ludonimbus.status(root)


def _fake_bridge(root: Path) -> None:
    """在临时目录里放一个空的 bridge，让调用能走到 subprocess。"""
    path = ludonimbus.bridge(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"stub")


class RunBridgeTest(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp(prefix="sbc-cs-"))
        _fake_bridge(self.root)

    def _completed(self, payload: dict, code: int = 0) -> subprocess.CompletedProcess:
        return subprocess.CompletedProcess(
            args=[], returncode=code,
            stdout=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            stderr=b"")

    def test_returns_data_on_success(self) -> None:
        payload = {"ok": True, "data": {"version": "0.5.0"}}
        with mock.patch.object(subprocess, "run", return_value=self._completed(payload)) as run:
            data = ludonimbus.status(self.root)
        self.assertEqual(data["version"], "0.5.0")
        cmd = run.call_args.args[0]
        self.assertTrue(cmd[0].endswith("ludonimbus-bridge.exe"))
        self.assertEqual(cmd[1], "status")
        self.assertEqual(run.call_args.kwargs["env"]["LUDONIMBUS_HOME"],
                         str(ludonimbus.data_dir(self.root)))

    def test_engine_error_surfaces_message(self) -> None:
        payload = {"ok": False, "error": "没有找到 Steam"}
        with mock.patch.object(subprocess, "run", return_value=self._completed(payload, 1)):
            with self.assertRaises(ludonimbus.EngineError) as ctx:
                ludonimbus.status(self.root)
        self.assertIn("没有找到 Steam", str(ctx.exception))

    def test_garbage_output_is_reported(self) -> None:
        bad = subprocess.CompletedProcess(args=[], returncode=0, stdout=b"boom", stderr=b"")
        with mock.patch.object(subprocess, "run", return_value=bad):
            with self.assertRaises(ludonimbus.EngineError):
                ludonimbus.status(self.root)

    def test_timeout_is_reported(self) -> None:
        with mock.patch.object(subprocess, "run",
                               side_effect=subprocess.TimeoutExpired(cmd="x", timeout=1)):
            with self.assertRaises(ludonimbus.EngineError) as ctx:
                ludonimbus.sync(self.root, "hollow-knight")
        self.assertIn("没有响应", str(ctx.exception))

    def test_webdav_arguments(self) -> None:
        payload = {"ok": True, "data": {"kind": "webDav"}}
        with mock.patch.object(subprocess, "run", return_value=self._completed(payload)) as run:
            ludonimbus.cloud_set_webdav(self.root, "https://dav", "me", "pw", "Saves")
        cmd = run.call_args.args[0]
        self.assertEqual(cmd[1:4], ["cloud", "webdav", "https://dav"])
        self.assertIn("--user", cmd)
        self.assertIn("me", cmd)
        self.assertIn("--password", cmd)
        self.assertIn("pw", cmd)
        self.assertIn("Saves", cmd)

    def test_sync_local_flag(self) -> None:
        payload = {"ok": True, "data": {"kind": "uploaded"}}
        with mock.patch.object(subprocess, "run", return_value=self._completed(payload)) as run:
            ludonimbus.sync(self.root, "celeste", "local")
        self.assertIn("--local", run.call_args.args[0])

    def test_discover_passes_folder(self) -> None:
        payload = {"ok": True, "data": {"games": [{"id": "steam:1:2", "name": "X"}]}}
        with mock.patch.object(subprocess, "run", return_value=self._completed(payload)) as run:
            games = ludonimbus.discover(self.root, folder="D:/Games")
        self.assertEqual(len(games), 1)
        cmd = run.call_args.args[0]
        self.assertIn("--folder", cmd)
        self.assertIn("D:/Games", cmd)


class PresentTest(unittest.TestCase):
    def test_chip_for_states(self) -> None:
        self.assertEqual(ludonimbus.chip_for({"conflict": {"cloudDevice": "x"}})[0], "有冲突")
        self.assertEqual(ludonimbus.chip_for({"error": "boom"})[0], "出错")
        self.assertEqual(ludonimbus.chip_for({"pending": 3})[0], "待上传 3")
        self.assertEqual(ludonimbus.chip_for({"autoSync": False})[0], "手动")
        self.assertEqual(ludonimbus.chip_for({"lastSyncAt": LAST})[0], "已同步")
        self.assertEqual(ludonimbus.chip_for({})[0], "未同步")

    def test_last_sync_text(self) -> None:
        self.assertEqual(ludonimbus.last_sync_text(""), "从未同步")
        self.assertEqual(ludonimbus.last_sync_text(LAST), "3 分钟前")

    def test_cloud_detail_per_kind(self) -> None:
        self.assertEqual(
            ludonimbus.cloud_detail({"kind": "localFolder", "path": "D:/Cloud"}), "D:/Cloud")
        self.assertEqual(
            ludonimbus.cloud_detail({"kind": "webDav", "url": "https://dav"}), "https://dav")
        self.assertEqual(
            ludonimbus.cloud_detail({"kind": "s3", "bucket": "b", "endpoint": "e"}), "b @ e")
        self.assertEqual(ludonimbus.cloud_detail({"kind": "none"}), "")


class PageTest(unittest.TestCase):
    def setUp(self) -> None:
        global _APP
        if _APP is None:
            _APP = QApplication.instance() or QApplication([])
            _APP.setStyleSheet(theme.QSS)
        self.app = _APP
        self.root = Path(tempfile.mkdtemp(prefix="sbc-cs-page-"))
        os.environ["SBC_ROOT"] = str(self.root)
        self.ctx = AppContext(self.root)
        self.ctx.config = {"games": [dict(PLUGIN)], "pluginsDir": str(self.root / "plugins")}
        self.ctx.core_alive = False

    def _page(self, status: dict | None = None) -> CloudSavePage:
        fake = status if status is not None else FAKE_STATUS
        with mock.patch.object(ludonimbus, "status", return_value=fake):
            page = CloudSavePage(self.ctx, dict(PLUGIN))
            _wait_until(lambda: bool(page._status))
        page._timer.stop()
        self.addCleanup(page.deleteLater)
        return page

    def test_engine_ready_renders_summary(self) -> None:
        page = self._page()
        self.assertIn("v0.5.0", page.state_text.text())
        self.assertEqual(page.cloud_chip.text(), "WebDAV")
        self.assertEqual(page.tile_games.value_label.text(), "2")
        self.assertEqual(page.tile_auto.value_label.text(), "1")
        self.assertEqual(page.tile_pending.value_label.text(), "2")
        self.assertEqual(page.tile_conflict.value_label.text(), "1")
        self.assertEqual(len(page._rows), 2)
        self.assertIn("设备 MYPC", page.detail_label.text())

    def test_rows_show_steam_and_state(self) -> None:
        page = self._page()
        first, second = page._rows
        self.assertEqual(first.steam_chip.text(), "Steam 自动")
        self.assertEqual(first.state_chip.text(), "已同步")
        self.assertEqual(second.steam_chip.text(), "未接管")
        # 冲突优先于待上传
        self.assertEqual(second.state_chip.text(), "有冲突")

    def test_empty_library_hint(self) -> None:
        status = dict(FAKE_STATUS)
        status["games"] = []
        page = self._page(status)
        self.assertEqual(len(page._rows), 0)
        self.assertFalse(page.games_empty.isHidden())

    def test_engine_failure_shows_message(self) -> None:
        with mock.patch.object(ludonimbus, "status",
                               side_effect=ludonimbus.EngineMissing("缺少引擎")):
            page = CloudSavePage(self.ctx, dict(PLUGIN))
            _wait_until(lambda: page.state_text.text() == "引擎不可用")
        page._timer.stop()
        self.addCleanup(page.deleteLater)
        self.assertEqual(page.state_text.text(), "引擎不可用")
        self.assertIn("缺少引擎", page.error_label.text())


class KindTest(unittest.TestCase):
    def test_kind_registered(self) -> None:
        self.assertIn(plugin_kinds.CLOUDSYNC, plugin_kinds.KINDS)
        self.assertEqual(plugin_kinds.title(plugin_kinds.CLOUDSYNC), "云存档+")


if __name__ == "__main__":
    unittest.main()
