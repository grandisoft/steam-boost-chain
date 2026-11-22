"""AI 生成插件卡片的界面测试：入口、刷新、写入插件文件。

运行：

    QT_QPA_PLATFORM=offscreen .venv/Scripts/python.exe app/tests/test_ai_ui.py -v

不联网：生成的"模型返回"直接以信号载荷喂给卡片，验证落盘与重新扫描。
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtCore import QEventLoop, QPoint, QTimer  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from sbs import ai_assist, theme  # noqa: E402
from sbs.context import AppContext  # noqa: E402
from sbs.pages_plugins import AIPluginCard, PluginsPage  # noqa: E402

_APP: QApplication | None = None

GAME = {
    "id": "wuwa-global",
    "kind": "game",
    "name": "鸣潮国际服",
    "enabled": True,
    "features": [{"id": "prelogin", "name": "登录前全部请求", "action": "proxy",
                  "enabled": True, "hosts": ["*.aki-game.net"]}],
}
DNS = {
    "id": "dns-split",
    "kind": "dns",
    "name": "分路解析",
    "enabled": False,
    "features": [{"id": "doh", "name": "远端 DoH 经代理", "action": "proxy",
                  "enabled": False, "hosts": []}],
}


class _Api:
    """最小的 OpenAI 兼容假接口：只回一份固定插件 JSON。"""

    def __init__(self) -> None:
        content = json.dumps({
            "id": "e2e-global",
            "name": "端到端国际服",
            "note": "测试用",
            "features": [
                {"id": "prelogin", "hosts": ["login.e2e.example.com", "*.e2e.example.com"]},
                {"id": "download", "hosts": ["cdn.e2e.example.com"]},
            ],
        }, ensure_ascii=False)
        payload = {"choices": [{"message": {"content": content}}]}

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802
                length = int(self.headers.get("Content-Length") or 0)
                self.rfile.read(length)
                data = json.dumps(payload).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *_args) -> None:
                pass

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    @property
    def base(self) -> str:
        host, port = self.httpd.server_address[:2]
        return f"http://{host}:{port}/v1"

    def close(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()


def setUpModule() -> None:
    global _APP
    _APP = QApplication.instance() or QApplication([])
    _APP.setStyleSheet(theme.QSS)


class AIUiTest(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp(prefix="sbc-ai-ui-"))
        self._old_root = os.environ.get("SBC_ROOT")
        # ai.json 落在 app_root()，测试期间把它指到临时目录
        os.environ["SBC_ROOT"] = str(self.root)
        self.ctx = AppContext(self.root)
        self.ctx.config = {
            "listen": "127.0.0.1:18888",
            "upstream": "socks5://127.0.0.1:61080",
            "games": [GAME, DNS],
            "pluginsDir": str(self.root / "plugins"),
        }

    def tearDown(self) -> None:
        if self._old_root is None:
            os.environ.pop("SBC_ROOT", None)
        else:
            os.environ["SBC_ROOT"] = self._old_root

    def _page(self, kind: str) -> PluginsPage:
        return PluginsPage(self.ctx, kind=kind)

    def test_only_game_page_has_ai_card(self) -> None:
        game = self._page("game")
        self.assertIsInstance(game.ai_card, AIPluginCard)
        self.assertIsNone(self._page("dns").ai_card)

    def test_card_shows_saved_settings(self) -> None:
        ai_assist.save_settings(self.root, {
            "baseUrl": "https://api.deepseek.com/v1",
            "apiKey": "sk-demo",
            "model": "deepseek-chat",
            "netMode": "direct",
        })
        card = self._page("game").ai_card
        assert card is not None
        self.assertEqual(card.base_edit.text(), "https://api.deepseek.com/v1")
        self.assertEqual(card.model_edit.text(), "deepseek-chat")
        self.assertEqual(card.net_combo.currentData(), "direct")
        self.assertEqual(len(card.method_boxes), len(ai_assist.METHODS))
        self.assertTrue(card.method_boxes["prelogin"].isChecked())
        self.assertFalse(card.method_boxes["ingame"].isChecked())

    def test_download_methods_are_exclusive(self) -> None:
        card = self._page("game").ai_card
        assert card is not None
        proxy = card.method_boxes["download-proxy"]
        direct = card.method_boxes["download"]
        self.assertFalse(proxy.isChecked())
        self.assertTrue(direct.isChecked())

        proxy.setChecked(True)
        self.assertTrue(proxy.isChecked())
        self.assertFalse(direct.isChecked())

        direct.setChecked(True)
        self.assertTrue(direct.isChecked())
        self.assertFalse(proxy.isChecked())

    def test_preset_fills_address_and_model(self) -> None:
        card = AIPluginCard(self.ctx)
        index = next(i for i, (name, _b, _m) in enumerate(ai_assist.PRESETS)
                     if name == "DeepSeek")
        card.preset_combo.setCurrentIndex(index)
        self.assertEqual(card.base_edit.text(), "https://api.deepseek.com/v1")
        self.assertEqual(card.model_edit.text(), "deepseek-chat")

    def test_refresh_rereads_settings_and_rescans(self) -> None:
        page = self._page("game")
        card = page.ai_card
        assert card is not None
        rescans: list[int] = []
        self.ctx.rescan_plugins = lambda: rescans.append(1)  # type: ignore[method-assign]

        ai_assist.save_settings(self.root, {
            "baseUrl": "https://api.moonshot.cn/v1", "model": "moonshot-v1-8k"})
        card.refresh()
        self.assertEqual(card.base_edit.text(), "https://api.moonshot.cn/v1")
        self.assertEqual(card.model_edit.text(), "moonshot-v1-8k")
        self.assertEqual(rescans, [1])
        self.assertIn("已重新读取", card.status.text())

    def test_generated_plugin_is_written_and_rescanned(self) -> None:
        page = self._page("game")
        card = page.ai_card
        assert card is not None
        rescans: list[int] = []
        self.ctx.rescan_plugins = lambda: rescans.append(1)  # type: ignore[method-assign]

        plugin = {
            "id": "demo-global",
            "kind": "game",
            "name": "演示国际服",
            "note": "AI 生成的测试插件",
            "enabled": True,
            "features": [
                {"id": "prelogin", "name": "登录前请求", "action": "proxy",
                 "enabled": True, "hosts": ["login.example.com", "*.example.com"]},
                {"id": "download", "name": "下载更新（直连）", "action": "direct",
                 "enabled": False, "hosts": ["cdn.example.com"]},
            ],
        }
        target = card.ai.plugin_path(plugin)
        card._on_generated({"ok": True, "result": {
            "plugin": plugin,
            "path": str(target),
            "summary": ai_assist.describe(plugin),
            "notes": ["忽略了一个未勾选的加速方式"],
        }})

        self.assertTrue(target.is_file())
        written = target.parent / "demo-global.json"
        self.assertTrue(written.is_file())
        self.assertEqual(rescans, [1])
        self.assertIn("已写入", card.status.text())
        self.assertFalse(card.result.isHidden())
        self.assertIn("login.example.com", card.result.toPlainText())

    def test_generated_error_keeps_page_usable(self) -> None:
        card = self._page("game").ai_card
        assert card is not None
        card._on_generated({"ok": False, "error": "API Key 无效或未授权（HTTP 401）"})
        self.assertIn("401", card.status.text())
        self.assertTrue(card.generate_btn.isEnabled())

    def test_result_not_written_when_overwrite_cancelled(self) -> None:
        page = self._page("game")
        card = page.ai_card
        assert card is not None
        plugin = {
            "id": "exists-global", "kind": "game", "name": "已有插件",
            "enabled": True,
            "features": [{"id": "prelogin", "name": "登录前请求", "action": "proxy",
                          "enabled": True, "hosts": ["a.example.com"]}],
        }
        target = card.ai.plugin_path(plugin)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text('{"id":"exists-global","keep":true}', encoding="utf-8")
        # 覆盖确认框在测试里没法点：直接替换成"取消"
        card._confirm_overwrite = lambda _path: False  # type: ignore[method-assign]
        card._on_generated({"ok": True, "result": {
            "plugin": plugin, "path": str(target), "summary": [], "notes": []}})
        self.assertEqual(target.read_text(encoding="utf-8"),
                         '{"id":"exists-global","keep":true}')
        self.assertIn("已取消", card.status.text())

    def test_generate_end_to_end_with_local_api(self) -> None:
        """走完整链路：点生成 → 后台线程请求 → 信号回界面 → 写文件 → 重新扫描。"""
        server = _Api()
        try:
            card = self._page("game").ai_card
            assert card is not None
            rescans: list[int] = []
            self.ctx.rescan_plugins = lambda: rescans.append(1)  # type: ignore[method-assign]
            ai_assist.save_settings(self.root, {
                "baseUrl": server.base, "apiKey": "sk-test",
                "model": "fake-model", "netMode": "direct", "timeout": 20,
            })
            card.refresh()
            rescans.clear()  # refresh 本身也会重扫一次，这里只关心生成后的那次
            card.game_edit.setText("端到端国际服")
            card.vendor_edit.setText("Test Studio")

            seen: list[dict] = []
            loop = QEventLoop()

            def done(payload: object) -> None:
                seen.append(dict(payload or {}))
                loop.quit()

            card.generated.connect(done)
            QTimer.singleShot(8000, loop.quit)
            card._generate()
            loop.exec()
            card.generated.disconnect(done)
        finally:
            server.close()

        self.assertTrue(seen, "生成没有回调（线程或信号有问题）")
        self.assertTrue(seen[-1].get("ok"), seen[-1].get("error"))
        target = self.root / "plugins" / "e2e-global.json"
        self.assertTrue(target.is_file())
        stored = json.loads(target.read_text(encoding="utf-8"))
        self.assertEqual(stored["id"], "e2e-global")
        self.assertEqual([f["id"] for f in stored["features"]], ["prelogin", "download"])
        self.assertIn("已写入", card.status.text())
        self.assertEqual(rescans, [1])

    # ------------------------------------------------------------------
    # 删除（垃圾桶）与折叠、搜索
    # ------------------------------------------------------------------
    def _page_with(self, games: list[dict]) -> PluginsPage:
        self.ctx.config["games"] = games
        page = PluginsPage(self.ctx, kind="game")
        page.reload()
        return page

    def _ai_plugin(self, pid: str = "ai-made", name: str = "AI 游戏") -> dict:
        return {
            "id": pid,
            "kind": "game",
            "name": name,
            "note": f"AI 生成（fake-model）：登录前请求",
            "enabled": True,
            "source": f"{pid}.json",
            "settings": {"ai": {"model": "fake-model"}},
            "features": [{"id": "prelogin", "name": "登录前请求", "action": "proxy",
                          "enabled": True, "hosts": ["login.ai.example.com"]}],
        }

    def test_trash_only_on_ai_plugins(self) -> None:
        page = self._page_with([GAME, self._ai_plugin()])
        cards = {card.game["id"]: card for card in page.cards}
        self.assertIsNone(cards["wuwa-global"].trash)
        self.assertIsNotNone(cards["ai-made"].trash)

    def test_delete_removes_file_and_rescans(self) -> None:
        plugin = self._ai_plugin()
        page = self._page_with([plugin])
        card = page.cards[0]
        path = self.root / "plugins" / "ai-made.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(plugin, ensure_ascii=False), encoding="utf-8")
        rescans: list[int] = []
        self.ctx.rescan_plugins = lambda: rescans.append(1)  # type: ignore[method-assign]
        card._confirm_delete = lambda _p: True  # type: ignore[method-assign]

        card._delete()
        self.assertFalse(path.exists())
        self.assertEqual(rescans, [1])

    def test_delete_keeps_file_when_cancelled(self) -> None:
        plugin = self._ai_plugin()
        page = self._page_with([plugin])
        card = page.cards[0]
        path = self.root / "plugins" / "ai-made.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(plugin, ensure_ascii=False), encoding="utf-8")
        rescans: list[int] = []
        self.ctx.rescan_plugins = lambda: rescans.append(1)  # type: ignore[method-assign]
        card._confirm_delete = lambda _p: False  # type: ignore[method-assign]

        card._delete()
        self.assertTrue(path.exists())
        self.assertEqual(rescans, [])

    def test_collapse_shows_detail_row_below_card(self) -> None:
        page = self._page_with([GAME])
        card = page.cards[0]
        # 游戏卡默认收起，点封面/标题才展开；展开后卡片不动，设置区在下方另起一行。
        self.assertFalse(page.detail.isVisibleTo(page))
        self.assertFalse(card.body_box.isVisibleTo(page))
        card.header.clicked.emit()
        self.assertTrue(page.detail.isVisibleTo(page))
        self.assertTrue(card.body_box.isVisibleTo(page))
        layout = page.inner_layout
        spot = layout.getItemPosition(layout.indexOf(card))
        self.assertEqual(spot[3], 1)  # 卡片本身还是单列宽度
        dspot = layout.getItemPosition(layout.indexOf(page.detail))
        self.assertEqual(dspot[0], spot[0] + 1)  # 面板就在这张卡所在行的下一行
        self.assertEqual(dspot[3], 2)  # 面板铺满两列
        card.collapse_btn.setChecked(False)
        self.assertFalse(page.detail.isVisibleTo(page))
        self.assertFalse(card.body_box.isVisibleTo(page))

    def test_game_card_has_cover_and_is_collapsed(self) -> None:
        page = self._page_with([dict(GAME, steamAppId=3513350)])
        card = page.cards[0]
        self.assertEqual(card.game["name"], "鸣潮国际服")
        self.assertFalse(card.cover.pixmap().isNull())
        self.assertEqual(card.cover.pixmap().width(), 320)
        self.assertEqual(card.collapse_btn.objectName(), "collapseBtn")
        self.assertEqual(card.collapse_btn.text(), "▸")
        self.assertIsNotNone(card.steam_chip)

    def test_plugin_cards_use_two_columns(self) -> None:
        more = dict(GAME, id="another-global", name="另一款游戏")
        page = self._page_with([GAME, more, self._ai_plugin("third-global", "第三款游戏")])
        layout = page.inner_layout
        spots = [layout.getItemPosition(layout.indexOf(card)) for card in page.cards]
        self.assertEqual([spot[1] for spot in spots], [0, 1, 0])
        self.assertEqual([spot[0] for spot in spots], [1, 1, 2])
        if page.ai_card is not None:
            ai_spot = layout.getItemPosition(layout.indexOf(page.ai_card))
            self.assertEqual(ai_spot[3], 2)  # AI 卡片横跨两列

    def test_expanded_card_keeps_place_and_detail_spans_row(self) -> None:
        more = dict(GAME, id="another-global", name="另一款游戏")
        page = self._page_with([GAME, more, self._ai_plugin("third-global", "第三款游戏")])
        self.assertTrue(page.cards[0].cover.full)  # 完整封面，不裁切
        layout = page.inner_layout
        before = [layout.getItemPosition(layout.indexOf(c)) for c in page.cards]

        page.cards[1].collapse_btn.setChecked(True)
        after = [layout.getItemPosition(layout.indexOf(c)) for c in page.cards]
        # 展开的卡自己不变：同列、同宽（不再跨列、不再变大）。
        self.assertEqual((after[1][0], after[1][1], after[1][3]),
                         (before[1][0], before[1][1], 1))
        # 同一行的邻居也不动，只有下面的行整体往下让出面板的位置。
        self.assertEqual((after[0][0], after[0][1]), (before[0][0], before[0][1]))
        self.assertEqual(after[2][0], before[2][0] + 1)
        # 设置区插在第二张卡所在行的下面，铺满两列。
        dspot = layout.getItemPosition(layout.indexOf(page.detail))
        self.assertEqual(dspot[0], after[1][0] + 1)
        self.assertEqual(dspot[3], 2)
        self.assertFalse(page.cards[0].collapse_btn.isChecked())
        self.assertFalse(page.cards[2].collapse_btn.isChecked())
        self.assertIn("另一款游戏", page.detail_title.text())  # 面板标明属于哪张卡

        page.detail_close.click()  # 面板右上角的「收起」也能关
        self.assertFalse(page.cards[1].collapse_btn.isChecked())
        self.assertFalse(page.detail.isVisibleTo(page))
        self.assertLess(layout.indexOf(page.detail), 0)  # 收起后面板整块撤离网格

    def test_share_buttons_on_game_cards_and_page_toolbar(self) -> None:
        from sbs import plugin_share  # 局部导入：这里只验证分享入口
        from sbs.share_dialog import ShareDialog

        page = self._page_with([GAME])
        card = page.cards[0]
        self.assertIsNotNone(card.share_btn)
        self.assertEqual(card.share_btn.objectName(), "shareBtn")
        self.assertEqual(page.import_share_btn.objectName(), "importShareBtn")

        self.ctx.config["games"] = [GAME, DNS]
        dns = PluginsPage(self.ctx, kind="dns")
        dns.reload()
        self.assertTrue(dns.cards)
        self.assertTrue(all(c.share_btn is None for c in dns.cards))

        token = plugin_share.encode_game(GAME)
        dialog = ShareDialog("鸣潮国际服", token)
        self.assertEqual(dialog.text_box.toPlainText(), token)
        self.assertTrue(dialog.text_box.isReadOnly())

    def test_builtin_covers_exist(self) -> None:
        from sbs import covers  # 局部导入：只在这个测试里用到封面模块
        covers.clear_cache()
        for pid, name in (("wuwa-global", "鸣潮国际服"),
                          ("hsr-global", "崩坏星穹铁道国际服")):
            pix = covers.cover_pixmap(pid, name, 180, 102)
            self.assertFalse(pix.isNull(), pid)
            self.assertEqual((pix.width(), pix.height()), (180, 102))

    def test_ai_card_has_robot_icon_icon_collapse_and_name(self) -> None:
        page = self._page("game")
        card = page.ai_card
        assert card is not None
        self.assertEqual(card.title.text(), "AI生成插件")
        self.assertEqual(card.collapse_btn.objectName(), "collapseBtn")
        self.assertEqual(card.collapse_btn.text(), "▸")  # 默认收起，和游戏卡一致
        self.assertFalse(card.collapse_btn.isChecked())
        card.header.clicked.emit()
        self.assertTrue(card.collapse_btn.isChecked())
        # 面板同样在卡片下方单独一行，而不是塞回卡片里。
        self.assertTrue(page.detail.isVisibleTo(page))
        self.assertTrue(card.body.isVisibleTo(page))
        self.assertEqual(card.collapse_btn.text(), "▾")

    def test_search_filters_cards(self) -> None:
        page = self._page_with([GAME, self._ai_plugin()])
        self.assertEqual(len(page.cards), 2)
        page.search.setText("aki-game")
        self.assertEqual([c.isVisibleTo(page) for c in page.cards], [True, False])
        page.search.setText("AI 游戏")
        self.assertEqual([c.isVisibleTo(page) for c in page.cards], [False, True])
        page.search.setText("")
        self.assertEqual([c.isVisibleTo(page) for c in page.cards], [True, True])

    # ------------------------------------------------------------------
    # Steam AppID（上架 Steam 的游戏才有）
    # ------------------------------------------------------------------
    HSR = {
        "id": "hsr-global",
        "kind": "game",
        "name": "崩坏星穹铁道国际服",
        "enabled": True,
        "features": [{"id": "version", "name": "版本检测", "action": "proxy",
                      "enabled": True, "hosts": ["sg-hyp-api.hoyoverse.com"]}],
    }

    def test_steam_row_only_when_appid_present(self) -> None:
        page = self._page_with([dict(GAME, steamAppId=3513350), self.HSR])
        cards = {card.game["id"]: card for card in page.cards}
        wuwa, hsr = cards["wuwa-global"], cards["hsr-global"]
        self.assertEqual(wuwa.appid, 3513350)
        self.assertIsNotNone(wuwa.steam_chip)
        self.assertIn("3513350", wuwa.steam_chip.text())
        self.assertEqual(wuwa.steam_edit.text(), "3513350")
        self.assertTrue(wuwa.steam_launch.isEnabled())
        # 崩铁只有 HoYoPlay 版：没有 AppID，也就没有启动按钮。
        self.assertEqual(hsr.appid, 0)
        self.assertIsNone(hsr.steam_chip)
        self.assertEqual(hsr.steam_edit.text(), "")
        self.assertFalse(hsr.steam_launch.isEnabled())
        self.assertFalse(hsr.steam_store.isEnabled())

    def test_steam_appid_saved_and_removed(self) -> None:
        page = self._page_with([dict(GAME, steamAppId=3513350)])
        card = page.cards[0]
        saved: list[dict] = []
        self.ctx.save_patch = lambda patch: saved.append(json.loads(json.dumps(patch)))  # type: ignore[method-assign]

        card.steam_edit.setText("3513350")
        card._save()
        self.assertEqual(saved[-1]["games"][0]["steamAppId"], 3513350)

        card.steam_edit.setText("")
        card._save()
        self.assertNotIn("steamAppId", saved[-1]["games"][0])

    def test_steam_buttons_follow_input(self) -> None:
        page = self._page_with([dict(GAME)])
        card = page.cards[0]
        self.assertFalse(card.steam_launch.isEnabled())
        card.steam_edit.setText("3513350")
        self.assertTrue(card.steam_launch.isEnabled())
        self.assertTrue(card.steam_store.isEnabled())

    def test_search_matches_steam_appid(self) -> None:
        page = self._page_with([dict(GAME, steamAppId=3513350), self.HSR])
        page.search.setText("3513350")
        self.assertEqual([c.isVisibleTo(page) for c in page.cards], [True, False])



    # ------------------------------------------------------------------
    # 来回切模式：面板高度变了，滚动位置得跟着走
    # ------------------------------------------------------------------
    def test_mode_switch_keeps_panel_header_in_view(self) -> None:
        """Easy 面板比视口高，展开时会滚动；切到矮的 Pro 面板后必须重新定位。

        否则原来的偏移会把面板顶栏和第一行设置裁到视口上方，卡片也被卷走，
        看起来像面板被截断了一截。
        """
        page = self._page("game")
        page.resize(900, 430)  # 视口比 Easy 面板矮，必然需要滚动
        page.show()
        self.addCleanup(page.close)
        QTest.qWait(50)

        card = page.ai_card
        assert card is not None
        card.easy_game_edit.setText("原神国际服")
        card.collapse_btn.setChecked(True)
        QTest.qWait(80)

        card.mode_switch.set_mode("pro")
        QTest.qWait(120)

        bar = page.scroll.verticalScrollBar()
        top = bar.value()
        panel_top = page.detail.mapTo(page.inner, QPoint(0, 0)).y()
        self.assertGreaterEqual(panel_top, top, "切到 Pro 后面板顶栏被裁到视口外")
        card_top = card.mapTo(page.inner, QPoint(0, 0)).y()
        self.assertLessEqual(card_top, top + 1, "卡片没有被贴到视口顶部")
        self.assertGreater(card_top + card.height(), top, "卡片（模式开关）被卷出视口")

        # 再切回 Easy：面板变高，同样不能把顶栏留在视口上方。
        card.mode_switch.set_mode("easy")
        QTest.qWait(120)
        top = bar.value()
        self.assertGreaterEqual(
            page.detail.mapTo(page.inner, QPoint(0, 0)).y(), top,
            "切回 Easy 后面板顶栏被裁到视口外")

    def test_mode_switch_replaces_stale_status(self) -> None:
        """状态行是两种模式共用的：Pro 里不该还写着"粘回 JSON 框"。"""
        card = self._page("game").ai_card
        assert card is not None
        card.easy_game_edit.setText("原神国际服")
        self.assertIn("JSON", card.status.text())

        card.mode_switch.set_mode("pro")
        self.assertNotIn("JSON", card.status.text())
        self.assertIn("生成并写入插件", card.status.text())

        card.mode_switch.set_mode("easy")
        self.assertIn("JSON", card.status.text())

    # ------------------------------------------------------------------
    # Easy 模式：本机模板 + 提示语 + 粘贴导入
    # ------------------------------------------------------------------
    def test_easy_is_default_and_hides_pro_panel(self) -> None:
        page = self._page("game")
        card = page.ai_card
        assert card is not None
        self.assertEqual(card.mode_switch.mode(), "easy")
        self.assertFalse(card.collapse_btn.isChecked())
        card.collapse_btn.setChecked(True)  # 先展开，再判断两个面板的可见性
        self.assertTrue(card.easy_box.isVisibleTo(page))
        self.assertFalse(card.pro_box.isVisibleTo(page))
        # 输出框只读（灰底），导入框可编辑（蓝框），两者不能混淆。
        self.assertEqual(card.prompt_edit.objectName(), "aiOutputBox")
        self.assertEqual(card.template_edit.objectName(), "aiImportBox")
        self.assertTrue(card.prompt_edit.isReadOnly())
        self.assertFalse(card.template_edit.isReadOnly())
        card.mode_switch.set_mode("pro")
        self.assertFalse(card.easy_box.isVisibleTo(page))
        self.assertTrue(card.pro_box.isVisibleTo(page))

    def test_easy_generates_template_and_prompt_without_api(self) -> None:
        card = self._page("game").ai_card
        assert card is not None
        card.easy_game_edit.setText("原神国际服")
        template = json.loads(card.template_edit.toPlainText())
        self.assertEqual([f["id"] for f in template["features"]],
                         ["prelogin", "auth", "version", "download"])
        self.assertTrue(all(f["hosts"] == [] for f in template["features"]))
        self.assertIn("原神国际服", card.prompt_edit.toPlainText())
        self.assertIn("严格 JSON", card.prompt_edit.toPlainText())
        self.assertIn("已生成", card.status.text())

    def test_easy_keeps_pasted_json_when_name_changes(self) -> None:
        card = self._page("game").ai_card
        assert card is not None
        card.easy_game_edit.setText("游戏甲")
        card.template_edit.setPlainText('{"pasted": true}')
        card.easy_game_edit.setText("游戏乙")
        self.assertIn("pasted", card.template_edit.toPlainText())
        self.assertIn("游戏乙", card.prompt_edit.toPlainText())
        card.regenerate_btn.click()
        self.assertNotIn("pasted", card.template_edit.toPlainText())

    def test_easy_copy_prompt(self) -> None:
        card = self._page("game").ai_card
        assert card is not None
        card.easy_game_edit.setText("某游戏")
        card._copy_prompt()
        self.assertEqual(QApplication.clipboard().text(), card.prompt_edit.toPlainText())
        self.assertIn("已复制", card.status.text())

    def test_easy_import_writes_plugin_and_rescans(self) -> None:
        card = self._page("game").ai_card
        assert card is not None
        rescans: list[int] = []
        self.ctx.rescan_plugins = lambda: rescans.append(1)  # type: ignore[method-assign]
        card.easy_game_edit.setText("原神国际服")
        reply = json.dumps({
            "id": "easy-genshin", "name": "原神国际服",
            "features": [
                {"id": "prelogin", "hosts": ["login.example.com"]},
                {"id": "download", "hosts": ["cdn.example.com"]},
            ],
        }, ensure_ascii=False)
        # 在线 AI 常套 ```json 代码块，导入要能直接吃下去。
        card.template_edit.setPlainText("```json\n" + reply + "\n```")
        card._import_template()

        target = self.root / "plugins" / "easy-genshin.json"
        self.assertTrue(target.is_file())
        stored = json.loads(target.read_text(encoding="utf-8"))
        self.assertEqual([f["id"] for f in stored["features"]], ["prelogin", "download"])
        self.assertTrue(ai_assist.is_ai_plugin(stored))
        self.assertEqual(rescans, [1])
        self.assertIn("已写入", card.status.text())


if __name__ == "__main__":
    unittest.main()
