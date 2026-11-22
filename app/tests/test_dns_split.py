"""分路解析后端测试：名单解析、stamp 解析、配置生成、设置回写。

运行：

    .venv/Scripts/python.exe app/tests/test_dns_split.py -v

不启动 dnscrypt-proxy，也不联网：只验证"给定设置 → 生成什么文件"。
"""

from __future__ import annotations

import base64
import json
import os
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sbs import dns_split  # noqa: E402

SAMPLE_LIST = """[AutoProxy 0.2.9]
! 注释
||google.com
|https://www.youtube.com
||twitter.com/x/
@@||google.cn
/^https?:\\/\\/ads\\.example\\.com/
example.org^
.baidu.com
*star*.example.net
"""

STAMP_MD = """# public-resolvers

## alidns-doh

AliDNS DoH

sdns://AgAAAAAAAAAACTIyMy41LjUuNRokYWxpZG5zLWRvaC5jb20KL2Rucy1xdWVyeQ

## cloudflare

Cloudflare DoH

sdns://AgcAAAAAAAAABzEuMC4wLjEAEmRucy5jbG91ZGZsYXJlLmNvbQovZG5zLXF1ZXJ5
"""


class FakeCtx:
    listen = "127.0.0.1:18888"

    def __init__(self, settings: dict | None = None) -> None:
        self.saved: list[dict] = []
        self.config = {
            "games": [{
                "id": "dns-split",
                "kind": "dns",
                "name": "分路解析",
                "enabled": True,
                "features": [{"id": "doh", "name": "远端 DoH 经代理",
                              "action": "proxy", "enabled": False, "hosts": []}],
                "settings": settings or {},
            }]
        }

    def save_patch(self, patch: dict) -> None:
        self.saved.append(patch)


class GfwListTest(unittest.TestCase):
    def test_base64_abp_rules_become_domains(self) -> None:
        encoded = base64.b64encode(SAMPLE_LIST.encode()).decode()
        domains = dns_split.parse_gfwlist(encoded)
        self.assertIn("google.com", domains)
        self.assertIn("www.youtube.com", domains)
        self.assertIn("example.org", domains)
        self.assertIn("baidu.com", domains)
        # 例外域名与其子域不该出现，正则/花式规则直接被跳过
        self.assertNotIn("google.cn", domains)
        self.assertNotIn("twitter.com", domains)
        self.assertFalse([d for d in domains if "example" in d and "org" not in d])

    def test_plain_text_list_is_accepted(self) -> None:
        domains = dns_split.parse_gfwlist("[AutoProxy 0.2.9]\n||github.com\n")
        self.assertEqual(domains, ["github.com"])

    def test_exception_also_covers_subdomains(self) -> None:
        text = "[AutoProxy]\n||example.com\n@@||cdn.example.com\n||cdn.example.com\n"
        domains = dns_split.parse_gfwlist(text)
        self.assertEqual(domains, ["example.com"])

    def test_empty_list(self) -> None:
        self.assertEqual(dns_split.parse_gfwlist(""), [])
        self.assertEqual(dns_split.parse_gfwlist("[AutoProxy 0.2.9]\n! only comments\n"), [])


class StampTest(unittest.TestCase):
    def test_stamps_and_hosts(self) -> None:
        table = dns_split.parse_stamps(STAMP_MD)
        self.assertEqual(set(table), {"alidns-doh", "cloudflare"})
        self.assertIn("223.5.5.5", dns_split.stamp_hosts(table["alidns-doh"]))
        cloudflare = dns_split.stamp_hosts(table["cloudflare"])
        self.assertIn("1.0.0.1", cloudflare)
        self.assertIn("dns.cloudflare.com", cloudflare)


class ConfigTest(unittest.TestCase):
    def setUp(self) -> None:
        self._root = tempfile.mkdtemp(prefix="sbc-dnstest-")
        self._old = os.environ.get("SBC_ROOT")
        os.environ["SBC_ROOT"] = self._root
        self.ctx = FakeCtx()
        self.dns = dns_split.DnsSplit(self.ctx)
        # 解析器清单放在工作目录，省得依赖本机的 dnscrypt 安装
        self.dns.work_dir.mkdir(parents=True, exist_ok=True)
        (self.dns.work_dir / "public-resolvers.md").write_text(STAMP_MD, encoding="utf-8")
        (self.dns.list_file).write_text(
            base64.b64encode(SAMPLE_LIST.encode()).decode(), encoding="utf-8")

    def tearDown(self) -> None:
        if self._old is None:
            os.environ.pop("SBC_ROOT", None)
        else:
            os.environ["SBC_ROOT"] = self._old

    def test_defaults_are_merged(self) -> None:
        s = self.dns.settings
        self.assertEqual(s["mainListen"], "127.0.0.1:53")
        self.assertEqual(s["remoteListen"], "127.0.0.1:5354")
        self.assertTrue(s["dnsOverProxy"])
        self.assertTrue(s["gfwlist"]["enabled"])

    def test_forward_rules_go_to_remote_instance(self) -> None:
        self.dns.write_configs()
        rules = self.dns.forward_rules.read_text(encoding="utf-8")
        self.assertIn("google.com 127.0.0.1:5354", rules)
        main = self.dns.main_config.read_text(encoding="utf-8")
        self.assertIn("forwarding_rules = 'forward-rules.txt'", main)
        self.assertIn("server_names = ['alidns-doh', 'dnspod']", main)
        # 国内实例绝不能带 http_proxy，否则国内解析也绕上游
        self.assertNotIn("http_proxy", main)

    def test_dns_over_proxy_points_at_core(self) -> None:
        self.dns.write_configs()
        remote = self.dns.remote_config.read_text(encoding="utf-8")
        self.assertIn("http_proxy = 'http://127.0.0.1:18888'", remote)
        self.assertIn("listen_addresses = ['127.0.0.1:5354']", remote)

        settings = self.dns.settings
        settings["dnsOverProxy"] = False
        self.dns._settings = settings
        self.dns.write_configs()
        self.assertNotIn("http_proxy", self.dns.remote_config.read_text(encoding="utf-8"))

    def test_disabled_list_drops_forwarding(self) -> None:
        settings = self.dns.settings
        settings["gfwlist"] = dict(settings["gfwlist"], enabled=False)
        self.dns._settings = settings
        self.dns.write_configs()
        main = self.dns.main_config.read_text(encoding="utf-8")
        self.assertNotIn("forwarding_rules", main)

    def test_save_writes_settings_and_proxy_feature(self) -> None:
        settings = self.dns.settings
        settings.update({"enabled": True, "remote": ["cloudflare"], "dnsOverProxy": True})
        self.dns.save(settings)
        self.assertTrue(self.ctx.saved, "save 必须通过核心写回插件")
        games = self.ctx.saved[-1]["games"]
        plugin = next(g for g in games if g["id"] == "dns-split")
        self.assertEqual(plugin["settings"]["remote"], ["cloudflare"])
        self.assertTrue(plugin["enabled"])
        feature = next(f for f in plugin["features"] if f["id"] == "doh")
        self.assertTrue(feature["enabled"])
        # DoH 端点的 IP 必须登记进规则：核心看到的是 CONNECT 1.0.0.1:443
        self.assertIn("1.0.0.1", feature["hosts"])
        self.assertIn("dns.cloudflare.com", feature["hosts"])

    def test_missing_resolver_is_reported(self) -> None:
        settings = self.dns.settings
        settings["remote"] = ["not-a-real-server"]
        self.dns._settings = settings
        with self.assertRaises(dns_split.DnsSplitError) as ctx:
            self.dns.write_configs()
        self.assertIn("not-a-real-server", str(ctx.exception))


class AssetPickTest(unittest.TestCase):
    ASSETS = [
        {"name": "dnscrypt-proxy-win32-2.1.20.zip",
         "browser_download_url": "https://x/win32.zip", "size": 1},
        {"name": "dnscrypt-proxy-win64-2.1.20.zip",
         "browser_download_url": "https://x/win64.zip", "size": 5062148},
        {"name": "dnscrypt-proxy-win64-2.1.20.zip.minisig",
         "browser_download_url": "https://x/win64.zip.minisig", "size": 326},
        {"name": "dnscrypt-proxy-x64-2.1.20.msi",
         "browser_download_url": "https://x/x64.msi", "size": 5356544},
    ]

    def test_win64_zip_is_picked(self) -> None:
        name, url, size = dns_split.pick_windows_asset(self.ASSETS)
        self.assertEqual(name, "dnscrypt-proxy-win64-2.1.20.zip")
        self.assertEqual(url, "https://x/win64.zip")
        self.assertEqual(size, 5062148)

    def test_no_windows_asset_is_reported(self) -> None:
        with self.assertRaises(dns_split.DnsSplitError):
            dns_split.pick_windows_asset([])

    def test_release_page_link_is_used_as_fallback(self) -> None:
        html = ('<a href="/DNSCrypt/dnscrypt-proxy/releases/download/2.1.20/'
                'dnscrypt-proxy-win64-2.1.20.zip">dnscrypt-proxy-win64-2.1.20.zip</a>')
        name, url, _size = dns_split.pick_asset_from_html(html)
        self.assertEqual(name, "dnscrypt-proxy-win64-2.1.20.zip")
        self.assertTrue(url.endswith("/dnscrypt-proxy-win64-2.1.20.zip"))


class InstallTest(unittest.TestCase):
    """下载安装：用本地做的压缩包顶替网络，验证"装进插件目录 + 自动指定路径"。"""

    def setUp(self) -> None:
        self._root = tempfile.mkdtemp(prefix="sbc-dnsinstall-")
        self._old = os.environ.get("SBC_ROOT")
        os.environ["SBC_ROOT"] = self._root
        self.ctx = FakeCtx()
        self.dns = dns_split.DnsSplit(self.ctx)

        # 造一个和官方发布结构一样的压缩包：win64/ 下面两个文件 + 一堆无关文件
        archive = Path(self._root) / "dnscrypt-proxy-win64-2.1.20.zip"
        with zipfile.ZipFile(archive, "w") as zf:
            zf.writestr("win64/dnscrypt-proxy.exe", b"MZ fake binary")
            zf.writestr("win64/public-resolvers.md", STAMP_MD)
            zf.writestr("win64/example-dnscrypt-proxy.toml", "listen_addresses = []")
            zf.writestr("win64/service-install.bat", "echo hi")
        self.archive = archive
        self.downloaded: list[str] = []

        def fake_download(url: str, dest: Path, on_progress=None) -> None:
            self.downloaded.append(url)
            if on_progress is not None:
                on_progress(5, 5)
            dest.write_bytes(archive.read_bytes())

        self.dns.latest_release_asset = lambda: (  # type: ignore[method-assign]
            archive.name, "https://example.invalid/" + archive.name, archive.stat().st_size)
        self.dns._download = fake_download  # type: ignore[method-assign]
        self.dns.probe_version = lambda binary: "2.1.20"  # type: ignore[method-assign]

    def tearDown(self) -> None:
        if self._old is None:
            os.environ.pop("SBC_ROOT", None)
        else:
            os.environ["SBC_ROOT"] = self._old

    def test_install_lands_in_plugin_dir_and_sets_path(self) -> None:
        info = self.dns.install_binary()
        target = Path(self._root) / "dns-split" / "dnscrypt-proxy"
        exe = target / "dnscrypt-proxy.exe"

        self.assertEqual(Path(info["binary"]), exe)
        self.assertEqual(info["version"], "2.1.20")
        self.assertTrue(exe.is_file())
        # 解析器清单必须一起装，否则生成 [static] 时找不到 stamp
        self.assertTrue((target / "public-resolvers.md").is_file())
        # 多余文件不落地，压缩包也不留
        self.assertEqual(sorted(p.name for p in target.iterdir()),
                         ["dnscrypt-proxy.exe", "public-resolvers.md"])
        self.assertFalse((Path(self._root) / "dns-split" / self.archive.name).exists())

        # 自动指定路径：设置写回插件文件，且立刻被 binary_path 认作当前程序
        saved = next(g for g in self.ctx.saved[-1]["games"] if g["id"] == "dns-split")
        self.assertEqual(saved["settings"]["binary"], str(exe))
        self.assertEqual(self.dns.binary_path(), exe)
        self.assertEqual(self.dns.binary_source(), "installed")
        self.assertEqual(self.dns.state()["installDir"], str(target))

    def test_progress_callback_reports_bytes(self) -> None:
        seen: list[tuple[int, int]] = []
        self.dns.install_binary(lambda done, total: seen.append((done, total)))
        self.assertEqual(seen, [(5, 5)])

    def test_installed_copy_wins_over_unconfigured_search(self) -> None:
        self.dns.install_binary()
        # 清掉设置里的路径，依然能从插件目录里找到
        settings = dict(self.dns.settings)
        settings["binary"] = ""
        self.dns._settings = settings
        self.assertEqual(self.dns.binary_path(), self.dns.installed_binary_path)

    def _exe_only_archive(self) -> Path:
        """官方 win64 包的真实结构：只有 exe，没有 public-resolvers.md。"""
        archive = Path(self._root) / "dnscrypt-proxy-win64-2.1.21.zip"
        with zipfile.ZipFile(archive, "w") as zf:
            zf.writestr("win64/dnscrypt-proxy.exe", b"MZ fake binary")
        return archive

    def test_resolvers_md_is_fetched_when_archive_has_none(self) -> None:
        archive = self._exe_only_archive()
        self.dns.latest_release_asset = lambda: (  # type: ignore[method-assign]
            archive.name, "https://example.invalid/" + archive.name, archive.stat().st_size)
        self.dns._download = lambda url, dest, on_progress=None: dest.write_bytes(  # type: ignore[method-assign]
            archive.read_bytes())
        self.dns.fetch_resolvers_md = lambda dest: (  # type: ignore[method-assign]
            dest.write_text(STAMP_MD, encoding="utf-8"), "GitHub API")[1]

        info = self.dns.install_binary()
        self.assertEqual(info["resolvers"], "GitHub API")
        self.assertTrue((self.dns.install_dir / "public-resolvers.md").is_file())
        # 清单到位后，stamp 才能解析出来
        self.assertIn("cloudflare", self.dns.stamps(["cloudflare"]))

    def test_resolver_failure_keeps_program_and_path(self) -> None:
        archive = self._exe_only_archive()
        self.dns.latest_release_asset = lambda: (  # type: ignore[method-assign]
            archive.name, "https://example.invalid/" + archive.name, archive.stat().st_size)
        self.dns._download = lambda url, dest, on_progress=None: dest.write_bytes(  # type: ignore[method-assign]
            archive.read_bytes())

        def boom(dest: Path) -> str:
            raise dns_split.DnsSplitError("清单链路全挂")

        self.dns.fetch_resolvers_md = boom  # type: ignore[method-assign]
        with self.assertRaises(dns_split.DnsSplitError) as ctx:
            self.dns.install_binary()
        self.assertIn("路径也填好了", str(ctx.exception))
        # 程序装好了、路径也存下了，重试不用重新下载
        self.assertTrue(self.dns.installed_binary_path.is_file())
        saved = next(g for g in self.ctx.saved[-1]["games"] if g["id"] == "dns-split")
        self.assertEqual(saved["settings"]["binary"], str(self.dns.installed_binary_path))


if __name__ == "__main__":
    unittest.main()
