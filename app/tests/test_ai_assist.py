"""AI 接口（游戏加速插件生成）的回归测试。

运行：

    .venv/Scripts/python.exe app/tests/test_ai_assist.py -v

不连真实大模型：用一个本地 HTTP 服务冒充 OpenAI 兼容接口，验证请求长什么样、
返回的 JSON 怎么被清洗成插件文件、以及同名插件不会被悄悄覆盖。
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

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sbs import ai_assist  # noqa: E402

PLUGIN_JSON = {
    "id": "demo-global",
    "name": "演示国际服",
    "note": "启动器与补丁",
    "features": [
        {"id": "prelogin", "hosts": [
            "HTTPS://Login.Example.com/oauth",
            "*.example.com",
            "*.example.com",
            "cdn.example.com",
            "not a host",
        ]},
        {"id": "download", "hosts": ["cdn.example.com", "patch.example.com:8443"]},
        {"id": "account", "hosts": ["account.example.net"]},
    ],
}


class FakeCtx:
    """只提供 AIPlanner 用到的两个属性。"""

    def __init__(self, plugins_dir: Path) -> None:
        self.listen = "127.0.0.1:18888"
        self.plugins_dir = plugins_dir


class _Server:
    """本地假接口：记录请求，按 status/payload 回应。"""

    def __init__(self, payload: dict | list, status: int = 200) -> None:
        self.payload = payload
        self.status = status
        self.requests: list[dict] = []
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def _reply(self) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length) if length else b""
                try:
                    body = json.loads(raw or b"{}")
                except ValueError:
                    body = {}
                owner.requests.append({
                    "method": self.command,
                    "path": self.path,
                    "auth": self.headers.get("Authorization"),
                    "body": body,
                })
                data = json.dumps(owner.payload, ensure_ascii=False).encode("utf-8")
                self.send_response(owner.status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            do_POST = _reply
            do_GET = _reply

            def log_message(self, *_args) -> None:  # 测试输出保持干净
                pass

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    @property
    def base(self) -> str:
        host, port = self.httpd.server_address[:2]
        return f"http://{host}:{port}/v1"

    def close(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()


def _methods(*ids: str) -> list[ai_assist.Method]:
    return [ai_assist.METHOD_BY_ID[i] for i in ids]


class SettingsTest(unittest.TestCase):
    def test_roundtrip_and_defaults(self) -> None:
        root = Path(tempfile.mkdtemp(prefix="sbc-ai-"))
        self.assertEqual(ai_assist.load_settings(root)["netMode"], "auto")
        saved = ai_assist.save_settings(root, {
            "baseUrl": "https://api.deepseek.com/v1/chat/completions/",
            "apiKey": " sk-test ",
            "model": "deepseek-chat",
            "timeout": 9999,
        })
        # 地址去掉多余的 /chat/completions 与结尾斜杠；超时被夹到上限
        self.assertEqual(saved["baseUrl"], "https://api.deepseek.com/v1")
        self.assertEqual(saved["apiKey"], "sk-test")
        self.assertEqual(saved["timeout"], 600)
        again = ai_assist.load_settings(root)
        self.assertEqual(again["model"], "deepseek-chat")
        self.assertEqual(again["netMode"], "auto")

    def test_bad_mode_falls_back(self) -> None:
        root = Path(tempfile.mkdtemp(prefix="sbc-ai-"))
        ai_assist.settings_path(root).write_text(
            json.dumps({"netMode": "teleport", "timeout": "x"}), encoding="utf-8")
        settings = ai_assist.load_settings(root)
        self.assertEqual(settings["netMode"], "auto")
        self.assertEqual(settings["timeout"], 90)


class SlugTest(unittest.TestCase):
    def test_latin_name(self) -> None:
        self.assertEqual(ai_assist.slugify("Genshin Impact / Global"), "genshin-impact-global")

    def test_chinese_name_gets_stable_hash(self) -> None:
        first = ai_assist.slugify("原神国际服")
        self.assertTrue(first.startswith("ai-"))
        self.assertEqual(first, ai_assist.slugify("原神国际服"))
        self.assertNotEqual(first, ai_assist.slugify("妮姬日服"))

    def test_empty(self) -> None:
        self.assertEqual(ai_assist.slugify("", fallback=""), "ai-plugin")


class ParseTest(unittest.TestCase):
    def test_strips_code_fence(self) -> None:
        text = "```json\n{\"id\": \"x\", \"features\": []}\n```"
        self.assertEqual(ai_assist.parse_json_reply(text)["id"], "x")

    def test_finds_json_inside_prose(self) -> None:
        text = "这是配置：\n{ \"id\": \"y\" }\n希望有帮助"
        self.assertEqual(ai_assist.parse_json_reply(text)["id"], "y")

    def test_empty_reply(self) -> None:
        with self.assertRaises(ai_assist.AIError):
            ai_assist.parse_json_reply("   ")


class NormalizeTest(unittest.TestCase):
    def test_cleans_and_filters(self) -> None:
        plugin, notes = ai_assist.normalize_plugin(
            PLUGIN_JSON, "演示国际服", _methods("prelogin", "download"), "test-model")
        self.assertEqual(plugin["id"], "demo-global")
        self.assertEqual(plugin["kind"], "game")
        self.assertTrue(plugin["enabled"])
        self.assertEqual([f["id"] for f in plugin["features"]], ["prelogin", "download"])

        prelogin, download = plugin["features"]
        # 协议与路径被剥掉、重复项去掉、非法项丢弃、mac/端口被剥掉
        self.assertEqual(prelogin["hosts"], ["login.example.com", "*.example.com"])
        self.assertEqual(download["hosts"], ["cdn.example.com", "patch.example.com"])
        self.assertEqual(download["action"], "direct")
        self.assertFalse(download["enabled"])  # 直连功能不看开关，与内置插件一致

        # account 没勾选、cdn 与下载重复，都要在 notes 里说清楚
        joined = "\n".join(notes)
        self.assertIn("未勾选", joined)
        self.assertIn("重复", joined)
        self.assertIn("无效域名", joined)

    def test_no_usable_hosts_raises(self) -> None:
        raw = {"features": [{"id": "prelogin", "hosts": ["https://", ""]}]}
        with self.assertRaises(ai_assist.AIError):
            ai_assist.normalize_plugin(raw, "空游戏", _methods("prelogin"))

    def test_name_falls_back_to_user_input(self) -> None:
        raw = {"features": [{"id": "prelogin", "hosts": ["a.example.com"]}]}
        plugin, _ = ai_assist.normalize_plugin(raw, "某游戏 国际服", _methods("prelogin"))
        self.assertEqual(plugin["name"], "某游戏 国际服")
        self.assertTrue(plugin["id"].startswith("ai-"))
        self.assertIn("AI 生成", plugin["note"])


class SteamAppIdTest(unittest.TestCase):
    """Steam AppID：上架 Steam 的游戏才写，可疑值宁可不写。"""

    def test_accepts_int_digits_and_store_url(self) -> None:
        self.assertEqual(ai_assist.steam_app_id(3513350), 3513350)
        self.assertEqual(ai_assist.steam_app_id("3513350"), 3513350)
        self.assertEqual(
            ai_assist.steam_app_id("https://store.steampowered.com/app/3513350/"), 3513350)
        self.assertEqual(ai_assist.steam_app_id("steam://rungameid/3513350"), 3513350)

    def test_rejects_junk(self) -> None:
        for value in (None, "", 0, -1, True, "鸣潮", "abc", 99_999_999):
            self.assertEqual(ai_assist.steam_app_id(value), 0, value)

    def test_generated_plugin_carries_appid(self) -> None:
        raw = json.loads(json.dumps(PLUGIN_JSON))
        raw["steamAppId"] = "3513350"
        plugin, notes = ai_assist.normalize_plugin(
            raw, "鸣潮国际服", _methods("prelogin", "download"))
        self.assertEqual(plugin["steamAppId"], 3513350)
        self.assertIn("Steam AppID 3513350", "\n".join(notes))
        self.assertIn("Steam AppID 3513350", "\n".join(ai_assist.describe(plugin)))

    def test_plugin_without_appid_has_no_field(self) -> None:
        plugin, _notes = ai_assist.normalize_plugin(
            PLUGIN_JSON, "崩铁国际服", _methods("prelogin"))
        self.assertNotIn("steamAppId", plugin)

    def test_unusable_appid_is_dropped(self) -> None:
        raw = json.loads(json.dumps(PLUGIN_JSON))
        raw["steamAppId"] = "unknown"
        plugin, _notes = ai_assist.normalize_plugin(raw, "某游戏", _methods("prelogin"))
        self.assertNotIn("steamAppId", plugin)

    def test_prompt_asks_for_appid_only_when_certain(self) -> None:
        joined = "\n".join(m["content"] for m in ai_assist.build_messages(
            "鸣潮国际服", _methods("prelogin")))
        self.assertIn("steamAppId", joined)
        self.assertIn("不确定就不要写", joined)


class MethodTest(unittest.TestCase):
    def test_download_proxy_sits_before_direct(self) -> None:
        ids = [m.id for m in ai_assist.METHODS]
        self.assertIn("download-proxy", ids)
        self.assertEqual(ids.index("download-proxy") + 1, ids.index("download"))
        proxy = ai_assist.METHOD_BY_ID["download-proxy"]
        self.assertEqual(proxy.action, "proxy")
        self.assertIn("代理", proxy.name)
        self.assertFalse(proxy.checked)  # 默认仍走直连
        self.assertTrue(ai_assist.METHOD_BY_ID["download"].checked)

    def test_only_one_download_survives(self) -> None:
        both = ai_assist.resolve_methods(["prelogin", "download", "download-proxy"])
        self.assertEqual([m.id for m in both], ["prelogin", "download-proxy"])
        only_direct = ai_assist.resolve_methods(["download"])
        self.assertEqual([m.id for m in only_direct], ["download"])
        self.assertEqual(ai_assist.resolve_methods([]), [])

    def test_download_through_proxy_is_enabled_feature(self) -> None:
        raw = {"id": "proxy-dl", "features": [
            {"id": "download-proxy", "hosts": ["cdn.example.com"]},
            {"id": "download", "hosts": ["other.example.com"]},
        ]}
        plugin, notes = ai_assist.normalize_plugin(
            raw, "代理下载", ai_assist.resolve_methods(["download", "download-proxy"]))
        self.assertEqual([f["id"] for f in plugin["features"]], ["download-proxy"])
        feature = plugin["features"][0]
        self.assertEqual(feature["action"], "proxy")
        self.assertTrue(feature["enabled"])
        self.assertIn("未勾选", "\n".join(notes))

    def test_prompt_states_download_exclusion(self) -> None:
        messages = ai_assist.build_messages(
            "测试游戏", ai_assist.resolve_methods(["download-proxy"]))
        joined = "\n".join(m["content"] for m in messages)
        self.assertIn("download-proxy", joined)
        self.assertIn("互斥", joined)
        self.assertNotIn("- download（", joined)


class AIPluginMarkTest(unittest.TestCase):
    def test_generated_plugin_carries_ai_mark(self) -> None:
        raw = {"features": [{"id": "prelogin", "hosts": ["a.example.com"]}]}
        plugin, _ = ai_assist.normalize_plugin(
            raw, "标记国际服", _methods("prelogin"), "deepseek-chat")
        self.assertTrue(ai_assist.is_ai_plugin(plugin))
        self.assertEqual(plugin["settings"]["ai"]["model"], "deepseek-chat")
        self.assertEqual(plugin["settings"]["ai"]["methods"], ["prelogin"])

    def test_builtin_plugin_is_not_ai(self) -> None:
        builtin = {"id": "hsr-global", "name": "崩坏星穹铁道国际服", "catalog": 5,
                   "note": "HoYoverse 国际服（HoYoPlay 启动器）", "features": []}
        self.assertFalse(ai_assist.is_ai_plugin(builtin))
        self.assertFalse(ai_assist.is_ai_plugin(None))
        self.assertFalse(ai_assist.is_ai_plugin({}))

    def test_legacy_note_tag_still_recognised(self) -> None:
        legacy = {"note": "AI 生成（deepseek-chat）：登录前请求、下载更新（直连）"}
        self.assertTrue(ai_assist.is_ai_plugin(legacy))


class PromptTest(unittest.TestCase):
    def test_mentions_game_and_selected_methods_only(self) -> None:
        messages = ai_assist.build_messages(
            "测试游戏", _methods("prelogin", "download"), "Test Studio")
        joined = "\n".join(m["content"] for m in messages)
        self.assertIn("测试游戏", joined)
        self.assertIn("Test Studio", joined)
        self.assertIn("prelogin", joined)
        self.assertIn("download", joined)
        self.assertNotIn("ingame", joined)
        self.assertIn("只输出 JSON", joined)


class EasyModeTest(unittest.TestCase):
    """Easy 模式：本机出骨架 + 提示语，不需要配置任何 API。"""

    def test_default_methods_are_the_prechecked_ones(self) -> None:
        self.assertEqual(
            [m.id for m in ai_assist.default_methods()],
            ["prelogin", "auth", "version", "download"])

    def test_template_has_empty_hosts_and_stable_id(self) -> None:
        methods = ai_assist.default_methods()
        first = ai_assist.build_template("原神国际服", methods, "HoYoverse")
        second = ai_assist.build_template("原神国际服", methods, "HoYoverse")
        self.assertEqual(first["id"], second["id"])
        self.assertEqual(first["kind"], "game")
        self.assertEqual([f["id"] for f in first["features"]],
                         ["prelogin", "auth", "version", "download"])
        self.assertTrue(all(f["hosts"] == [] for f in first["features"]))
        self.assertTrue(first["features"][-1]["action"] == "direct")
        self.assertIn("HoYoverse", first["note"])

    def test_prompt_carries_rules_and_template(self) -> None:
        methods = ai_assist.default_methods()
        template = ai_assist.build_template("鸣潮国际服", methods)
        prompt = ai_assist.build_easy_prompt("鸣潮国际服", methods, "", template)
        self.assertIn("鸣潮国际服", prompt)
        self.assertIn("严格 JSON", prompt)
        self.assertIn("只输出补全后的完整 JSON", prompt)
        self.assertIn('"steamAppId"', prompt)
        self.assertIn(json.dumps(template, ensure_ascii=False, indent=2), prompt)
        self.assertIn('"id": "prelogin"', prompt)

    def test_unfilled_template_import_is_rejected(self) -> None:
        template = ai_assist.build_template("原神国际服", ai_assist.default_methods())
        with self.assertRaises(ai_assist.AIError):
            ai_assist.normalize_plugin(template, "原神国际服", ai_assist.default_methods())


class NetModeTest(unittest.TestCase):
    def _planner(self, mode: str) -> ai_assist.AIPlanner:
        root = Path(tempfile.mkdtemp(prefix="sbc-ai-"))
        planner = ai_assist.AIPlanner(FakeCtx(root), root=root)
        planner.save({"baseUrl": "https://api.deepseek.com/v1", "netMode": mode})
        return planner

    def test_auto_prefers_direct_for_domestic_api(self) -> None:
        planner = self._planner("auto")
        self.assertEqual(planner._attempts("https://api.deepseek.com/v1/chat/completions"),
                         [False, True])
        self.assertEqual(planner._attempts("http://127.0.0.1:11434/v1/chat/completions"),
                         [False, True])

    def test_auto_prefers_proxy_for_overseas_api(self) -> None:
        planner = self._planner("auto")
        self.assertEqual(planner._attempts("https://api.openai.com/v1/chat/completions"),
                         [True, False])

    def test_explicit_modes(self) -> None:
        self.assertEqual(
            self._planner("direct")._attempts("https://api.openai.com/v1"), [False])
        self.assertEqual(
            self._planner("proxy")._attempts("https://api.deepseek.com/v1"), [True])


class GenerateTest(unittest.TestCase):
    def _planner(self, server: _Server) -> tuple[ai_assist.AIPlanner, Path]:
        root = Path(tempfile.mkdtemp(prefix="sbc-ai-"))
        plugins = root / "plugins"
        planner = ai_assist.AIPlanner(FakeCtx(plugins), root=root)
        planner.save({
            "baseUrl": server.base,
            "apiKey": "sk-test",
            "model": "fake-model",
            "netMode": "direct",
            "timeout": 20,
        })
        return planner, plugins

    def test_generate_sends_openai_request_and_returns_plugin(self) -> None:
        content = json.dumps(PLUGIN_JSON, ensure_ascii=False)
        server = _Server({"choices": [{"message": {"content": content}}]})
        try:
            planner, plugins = self._planner(server)
            result = planner.generate("演示国际服", ["prelogin", "download"], "Demo Studio")
        finally:
            server.close()

        request = server.requests[-1]
        self.assertEqual(request["path"], "/v1/chat/completions")
        self.assertEqual(request["auth"], "Bearer sk-test")
        self.assertEqual(request["body"]["model"], "fake-model")
        self.assertFalse(request["body"]["stream"])
        self.assertIn("演示国际服", request["body"]["messages"][-1]["content"])

        self.assertEqual(result["plugin"]["id"], "demo-global")
        self.assertEqual(Path(result["path"]), plugins / "demo-global.json")
        self.assertTrue(any("共" in line for line in result["summary"]))

    def test_write_then_refuse_overwrite(self) -> None:
        server = _Server({"choices": [{"message": {"content": json.dumps(PLUGIN_JSON)}}]})
        try:
            planner, plugins = self._planner(server)
            result = planner.generate("演示国际服", ["prelogin", "download"])
        finally:
            server.close()

        path = planner.write(result["plugin"])
        self.assertTrue(path.is_file())
        stored = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(stored["id"], "demo-global")
        self.assertNotIn("catalog", stored)  # 自定义插件不写内置清单版本

        with self.assertRaises(ai_assist.PluginExists):
            planner.write(result["plugin"])
        planner.write({**result["plugin"], "note": "覆盖后的说明"}, overwrite=True)
        self.assertEqual(
            json.loads(path.read_text(encoding="utf-8"))["note"], "覆盖后的说明")

    def test_probe_lists_models(self) -> None:
        server = _Server({"data": [{"id": "gpt-4o-mini"}, {"id": "gpt-4o"}]})
        try:
            planner, _plugins = self._planner(server)
            names = planner.probe()
        finally:
            server.close()
        self.assertEqual(names, ["gpt-4o-mini", "gpt-4o"])
        self.assertEqual(server.requests[-1]["path"], "/v1/models")

    def test_http_error_is_translated(self) -> None:
        server = _Server({"error": {"message": "invalid api key"}}, status=401)
        try:
            planner, _plugins = self._planner(server)
            with self.assertRaises(ai_assist.AIError) as ctx:
                planner.generate("演示国际服", ["prelogin"])
        finally:
            server.close()
        message = str(ctx.exception)
        self.assertIn("401", message)
        self.assertIn("invalid api key", message)

    def test_empty_content_is_reported(self) -> None:
        server = _Server({"choices": [{"message": {"content": ""}}]})
        try:
            planner, _plugins = self._planner(server)
            with self.assertRaises(ai_assist.AIError):
                planner.generate("演示国际服", ["prelogin"])
        finally:
            server.close()


if __name__ == "__main__":
    unittest.main()
