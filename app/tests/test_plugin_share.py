"""游戏加速插件分享码的回归测试：编解码、校验、并集合并。"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sbs import plugin_share  # noqa: E402

GAME = {
    "id": "wuwa-global",
    "kind": "game",
    "name": "鸣潮国际服",
    "note": "本机改过的备注",
    "enabled": False,
    "steamAppId": 3513350,
    "features": [
        {"id": "prelogin", "name": "登录前请求", "action": "proxy", "enabled": True,
         "hosts": ["*.wutheringwaves.com", "*.kurogames.com"]},
        {"id": "download", "name": "下载更新", "action": "direct", "enabled": False,
         "hosts": ["download.kurogames.net"]},
    ],
}


class ShareCodeTest(unittest.TestCase):
    def test_roundtrip(self) -> None:
        token = plugin_share.encode_game(GAME)
        self.assertTrue(token.startswith("SBC1."))
        decoded = plugin_share.decode_share(token)
        self.assertEqual(len(decoded), 1)
        self.assertEqual(decoded[0]["id"], GAME["id"])
        self.assertEqual(decoded[0]["steamAppId"], 3513350)
        self.assertEqual(
            [f["hosts"] for f in decoded[0]["features"]],
            [f["hosts"] for f in GAME["features"]])

    def test_tampered_token_is_rejected(self) -> None:
        token = plugin_share.encode_game(GAME)
        head, checksum, body = token.split(".")
        flipped = "Z" if body[10] != "Z" else "K"
        bad = f"{head}.{checksum}.{body[:10]}{flipped}{body[11:]}"
        with self.assertRaises(plugin_share.ShareError):
            plugin_share.decode_share(bad)

    def test_multiple_tokens_with_surrounding_text(self) -> None:
        one = plugin_share.encode_game(GAME)
        other = dict(GAME, id="hsr-global", name="崩铁国际服")
        two = plugin_share.encode_game(other)
        text = f"第一份：{one}\n第二份：{two}（完）"
        decoded = plugin_share.decode_share(text)
        self.assertEqual([p["id"] for p in decoded], ["wuwa-global", "hsr-global"])

    def test_empty_and_garbage_input(self) -> None:
        for text in ("", "不是分享码", "SBC1.deadbeef.abc"):
            with self.assertRaises(plugin_share.ShareError):
                plugin_share.decode_share(text)


class ImportTest(unittest.TestCase):
    def test_import_creates_then_merges_hosts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            first = plugin_share.import_shared(plugin_share.encode_game(GAME), root)
            self.assertEqual((first.created, first.merged), (1, 0))
            path = root / "wuwa-global.json"
            local = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(local["features"][0]["hosts"],
                             ["*.wutheringwaves.com", "*.kurogames.com"])

            # 本机之后改了备注与开关；分享方又多给了一个域名。
            local["note"] = "本机备注优先"
            local["enabled"] = False
            path.write_text(json.dumps(local, ensure_ascii=False), encoding="utf-8")
            shared = json.loads(json.dumps(GAME))
            shared["features"][0]["hosts"].append("*.aki-game.net")
            shared["note"] = "分享方的备注（不该覆盖本机）"
            result = plugin_share.import_shared(plugin_share.encode_game(shared), root)
            self.assertEqual((result.created, result.merged), (0, 1))
            self.assertEqual(result.hosts_added, 1)

            merged = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(merged["note"], "本机备注优先")
            self.assertFalse(merged["enabled"])
            self.assertEqual(merged["features"][0]["hosts"],
                             ["*.wutheringwaves.com", "*.kurogames.com", "*.aki-game.net"])

    def test_new_shared_proxy_feature_stays_off(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            plugin_share.import_shared(plugin_share.encode_game(GAME), root)
            shared = json.loads(json.dumps(GAME))
            shared["features"].append({
                "id": "ingame", "name": "游戏内联机", "action": "proxy",
                "enabled": True, "hosts": ["match.example.com"],
            })
            plugin_share.import_shared(plugin_share.encode_game(shared), root)
            stored = json.loads((root / "wuwa-global.json").read_text(encoding="utf-8"))
            ingame = next(f for f in stored["features"] if f["id"] == "ingame")
            self.assertFalse(ingame["enabled"])


if __name__ == "__main__":
    unittest.main()
