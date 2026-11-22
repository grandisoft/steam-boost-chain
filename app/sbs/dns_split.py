"""分路解析：把 dnscrypt-proxy 集成进来，按域名把查询分给两套解析器。

链路（两个 dnscrypt-proxy 实例，都由界面拉起来）：

    系统 DNS ──▶ 主实例 127.0.0.1:53      只挂国内 DoH（阿里 / 腾讯）
                  │
                  └─ forwarding_rules ──▶ 远端实例 127.0.0.1:5354   只挂远端 DoH
                                             │
                                             └─ http_proxy ──▶ 本机核心 127.0.0.1:18888
                                                                  └─ 规则：远端 DoH 走上游

主实例收到查询后先在分路清单里查一遍：命中就转给远端实例（它的 DoH 要翻墙），
其余照常用国内 DoH 解析。dnscrypt-proxy 本身不支持"按域名选 DoH 服务器"，但
forwarding_rules 支持把某个域名转给任意 DNS 服务器地址——所以远端实例自己就是
一个监听在 127.0.0.1:5354 的普通 DNS 服务器，正好可以当主实例的"上游"。

DNS over proxy 由远端实例的 `http_proxy` 实现：它只作用于 DoH，国内那一半完全
不经过代理。核心那边需要一条"远端 DoH 端点 → 代理"的规则，本模块会把它写进
插件自己的 features（hosts 由所选解析器的 stamp 里解析出来的域名/IP 拼成）。
"""

from __future__ import annotations

import base64
import binascii
import json
import os
import re
import shutil
import socket
import subprocess
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path, PurePosixPath
from typing import Any, Callable, Iterable

from . import paths, utils

DNS_ID = "dns-split"
FEATURE_ID = "doh"

# 界面上的预设。国内这几个都是国内大厂的 DoH，直连最快；
# 远端那三个是 GFW 名单默认要用的，走代理才稳。
DOMESTIC_PRESETS: tuple[str, ...] = ("alidns-doh", "dnspod")
REMOTE_PRESETS: tuple[str, ...] = (
    "cloudflare",
    "google",
    "quad9-doh-ip4-port443-nofilter-pri",
)

GFWLIST_URL = "https://raw.githubusercontent.com/gfwlist/gfwlist/master/gfwlist.txt"
GFWLIST_MIRROR = "https://gitlab.com/gfwlist/gfwlist/raw/master/gfwlist.txt"

# 自动下载 dnscrypt-proxy：先问 GitHub API 拿最新发布的 win64 压缩包，
# 拿不到（限速 / 被墙）就退回发布页 HTML 里找链接。
DNSCRYPT_API = "https://api.github.com/repos/DNSCrypt/dnscrypt-proxy/releases/latest"
DNSCRYPT_RELEASE_PAGE = "https://github.com/DNSCrypt/dnscrypt-proxy/releases/latest"
# 压缩包里只留这两个：程序本体 + 解析器清单（生成 [static] 要用清单里的 stamp）
ARCHIVE_FILES = ("dnscrypt-proxy.exe", "public-resolvers.md")
_ARCHIVE_NAME_RE = re.compile(r"^dnscrypt-proxy-win64-[\d.]+\.zip$", re.I)
_HREF_RE = re.compile(r"dnscrypt-proxy-win64-[\d.]+\.zip", re.I)

# 官方 win64 压缩包其实只装 exe，解析器清单得另外取。raw 域名在国内常年不通，
# 所以先走 GitHub contents API（同一个 api.github.com，实测能通），再退 raw / jsDelivr，
# 最后退本机已有的那份清单。
RESOLVERS_MD_API = (
    "https://api.github.com/repos/DNSCrypt/dnscrypt-resolvers/contents/v3/public-resolvers.md")
RESOLVERS_MD_URLS = (
    "https://raw.githubusercontent.com/DNSCrypt/dnscrypt-resolvers/master/v3/public-resolvers.md",
    "https://cdn.jsdelivr.net/gh/DNSCrypt/dnscrypt-resolvers@master/v3/public-resolvers.md",
)

DEFAULTS: dict[str, Any] = {
    "enabled": False,
    "autoStart": False,
    "binary": "",
    "mainListen": "127.0.0.1:53",
    "remoteListen": "127.0.0.1:5354",
    "domestic": list(DOMESTIC_PRESETS),
    "remote": ["cloudflare", "google"],
    "dnsOverProxy": True,
    "timeout": 3000,
    "cacheSize": 4096,
    "gfwlist": {
        "enabled": True,
        "url": GFWLIST_URL,
        "domains": 0,
        "updated": "",
    },
}

_DOMAIN_RE = re.compile(r"^(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,}$")
_IPV4_RE = re.compile(r"(?:\d{1,3}\.){3}\d{1,3}")
_HOST_RE = re.compile(r"[a-z0-9][a-z0-9.-]{2,}\.[a-z]{2,}")
_ABP_PREFIX_RE = re.compile(r"^(\|\||\||\.)+")
_ABP_SUFFIX_RE = re.compile(r"[\^/*|]+$")


class DnsSplitError(RuntimeError):
    """配置/启动失败，消息直接给界面看。"""


def _merge(base: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
    out = dict(base)
    for key, value in (patch or {}).items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _merge(out[key], value)
        else:
            out[key] = value
    return out


def _hostport(addr: str, fallback_port: int = 53) -> tuple[str, int]:
    addr = (addr or "").strip()
    if not addr:
        return "127.0.0.1", fallback_port
    if addr.count(":") == 1:
        host, _, port = addr.partition(":")
        try:
            return host or "127.0.0.1", int(port)
        except ValueError:
            return host or "127.0.0.1", fallback_port
    return addr, fallback_port


def parse_gfwlist(text: str) -> list[str]:
    """把 gfwlist（base64 或纯文本）解析成域名后缀清单。

    gfwlist 是 Adblock Plus 语法：`||example.com` 表示域名及其子域，`@@` 是例外，
    `/regex/` 和带 `*` 的花式规则一律跳过——它们没法变成 DNS 转发规则，硬转反而
    会误伤。返回的清单已排序去重，且已排除例外及其子域。
    """
    raw = (text or "").strip()
    if not raw:
        return []
    if not raw.startswith("[AutoProxy"):
        compact = re.sub(r"\s+", "", raw)
        try:
            decoded = base64.b64decode(compact + "=" * (-len(compact) % 4)).decode(
                "utf-8", "ignore")
            if "[AutoProxy" in decoded or "||" in decoded:
                raw = decoded
        except (ValueError, binascii.Error):
            pass

    domains: set[str] = set()
    exceptions: set[str] = set()
    for line in raw.replace("\r", "").split("\n"):
        line = line.strip()
        if not line or line.startswith(("!", "[", "#")):
            continue
        target = exceptions if line.startswith("@@") else domains
        if line.startswith("@@"):
            line = line[2:]
        # 正则规则、路径规则（含 /）都不是域名，跳过
        if "/" in line and not line.startswith(("|http://", "|https://")):
            continue
        line = re.sub(r"^\|https?://", "", line)
        line = _ABP_PREFIX_RE.sub("", line)
        line = line.split("^")[0].split("*")[0]
        line = _ABP_SUFFIX_RE.sub("", line).strip().lower()
        line = line.lstrip(".")
        if not line or ":" in line or "*" in line:
            continue
        if _DOMAIN_RE.match(line):
            target.add(line)

    def covered(domain: str) -> bool:
        return any(domain == exc or domain.endswith("." + exc) for exc in exceptions)

    return sorted(d for d in domains if not covered(d))


def parse_stamps(markdown: str) -> dict[str, str]:
    """从 public-resolvers.md 里取出 名称 → sdns:// stamp。"""
    stamps: dict[str, str] = {}
    name = ""
    for line in (markdown or "").replace("\r", "").split("\n"):
        if line.startswith("## "):
            name = line[3:].strip()
            continue
        if name and line.startswith("sdns://") and name not in stamps:
            stamps[name] = line.strip()
    return stamps


def stamp_hosts(stamp: str) -> list[str]:
    """从 stamp 里挖出连接目标（域名 / IP），给核心的代理规则用。

    DoH 的 stamp 是一段 protobuf：里面既有服务器地址（多数是 IP），也有
    TLS 用的主机名。核心按 CONNECT 的目标匹配规则，两种都要登记。
    """
    body = (stamp or "").strip()
    if body.startswith("sdns://"):
        body = body[len("sdns://"):]
    try:
        raw = base64.urlsafe_b64decode(body + "=" * (-len(body) % 4))
    except (ValueError, binascii.Error):
        return []
    text = raw.decode("latin-1", "ignore").lower()
    hosts: list[str] = []
    for match in _IPV4_RE.finditer(text):
        host = match.group(0)
        if host not in hosts and not host.startswith(("0.", "127.")):
            hosts.append(host)
    for match in _HOST_RE.finditer(text):
        host = match.group(0).strip(".")
        if host in hosts or _IPV4_RE.fullmatch(host):
            continue
        if _DOMAIN_RE.match(host):
            hosts.append(host)
    return hosts


def pick_windows_asset(assets: Iterable[dict]) -> tuple[str, str, int]:
    """从 GitHub API 的 assets 里挑出 Windows 64 位压缩包：名字、下载地址、大小。"""
    fallback: tuple[str, str, int] | None = None
    for asset in assets or []:
        name = str(asset.get("name") or "")
        url = str(asset.get("browser_download_url") or "")
        if not url:
            continue
        size = int(asset.get("size") or 0)
        if _ARCHIVE_NAME_RE.match(name):
            return name, url, size
        if name.lower().endswith(".zip") and re.search(r"win(?:64|_64)", name, re.I):
            fallback = fallback or (name, url, size)
    if fallback:
        return fallback
    raise DnsSplitError("最新发布里没有 Windows 版压缩包")


def pick_asset_from_html(html: str) -> tuple[str, str, int]:
    """API 不可用时，从发布页 HTML 里挖出 win64 压缩包的下载链接。"""
    match = _HREF_RE.search(html or "")
    if not match:
        raise DnsSplitError(
            "GitHub 发布页里没找到 Windows 版压缩包（可能被网络拦截了）。\n"
            "可以手动下载 dnscrypt-proxy 后，「选择…」指定程序路径。")
    name = match.group(0)
    return name, f"https://github.com/DNSCrypt/dnscrypt-proxy/releases/latest/download/{name}", 0


class DnsSplit:
    """分路解析插件的后端：配置生成、名单维护、进程启停。"""

    def __init__(self, ctx: Any) -> None:
        self.ctx = ctx
        self._procs: dict[str, subprocess.Popen] = {}
        self._last_error = ""
        self._settings: dict[str, Any] | None = None
        self._domains_cache: list[str] | None = None
        self._started_at = 0.0
        # (路径, mtime) → 版本号，避免每两秒的状态刷新都去 exec 一次程序
        self._version_cache: tuple[tuple[str, float], str] | None = None

    # ---------------- 配置 ----------------
    def plugin(self) -> dict[str, Any]:
        for game in self.ctx.config.get("games") or []:
            if str(game.get("id")) == DNS_ID:
                return dict(game)
        return {}

    def reload(self) -> None:
        self._settings = None
        self._domains_cache = None

    @property
    def settings(self) -> dict[str, Any]:
        if self._settings is None:
            stored = self.plugin().get("settings")
            if isinstance(stored, str):
                try:
                    stored = json.loads(stored)
                except ValueError:
                    stored = {}
            self._settings = _merge(DEFAULTS, stored if isinstance(stored, dict) else {})
        return self._settings

    def save(self, settings: dict[str, Any]) -> None:
        """把设置写回插件文件（经核心保存 games，核心会原样保留 settings）。"""
        merged = _merge(DEFAULTS, settings)
        games = json.loads(json.dumps(self.ctx.config.get("games") or []))
        target = None
        for game in games:
            if str(game.get("id")) == DNS_ID:
                target = game
                break
        if target is None:
            raise DnsSplitError("插件目录里没有 dns-split.json，先点「重新扫描」")
        target["settings"] = merged
        target["enabled"] = bool(merged.get("enabled"))
        feature = None
        for item in target.get("features") or []:
            if str(item.get("id")) == FEATURE_ID:
                feature = item
                break
        if feature is None:
            feature = {"id": FEATURE_ID, "name": "远端 DoH 经代理", "action": "proxy"}
            target.setdefault("features", []).append(feature)
        feature["enabled"] = bool(
            merged.get("enabled") and merged.get("dnsOverProxy")
            and self.endpoint_hosts(merged.get("remote") or []))
        feature["hosts"] = self.endpoint_hosts(merged.get("remote") or [])
        self._settings = merged
        self.ctx.save_patch({"games": games})

    # ---------------- 路径 ----------------
    @property
    def work_dir(self) -> Path:
        return paths.app_root() / "dns-split"

    @property
    def main_config(self) -> Path:
        return self.work_dir / "main.toml"

    @property
    def remote_config(self) -> Path:
        return self.work_dir / "remote.toml"

    @property
    def forward_rules(self) -> Path:
        return self.work_dir / "forward-rules.txt"

    @property
    def list_file(self) -> Path:
        return self.work_dir / "gfwlist.txt"

    def resolvers_md(self) -> Path | None:
        """解析器清单：优先用 dnscrypt-proxy 自带的那份，其次工作目录。"""
        candidates = []
        binary = self.binary_path()
        if binary is not None:
            candidates.append(binary.parent / "public-resolvers.md")
        candidates.append(self.work_dir / "public-resolvers.md")
        for path in candidates:
            if path.is_file():
                return path
        return None

    def binary_path(self) -> Path | None:
        configured = str(self.settings.get("binary") or "").strip()
        candidates: list[Path] = []
        if configured:
            candidates.append(Path(configured).expanduser())
        # 插件自己下载安装的那份（点「下载安装」就落在这里）
        candidates.append(self.installed_binary_path)
        candidates.append(paths.app_root() / "dnscrypt-proxy" / "dnscrypt-proxy.exe")
        # 常见的绿色版放置位置（本机就是这种布局），其它机器上不存在也无妨
        candidates.append(Path.home() / "OneDrive" / "应用" / "dnscrypt-proxy" / "dnscrypt-proxy.exe")
        candidates.append(Path.home() / "OneDrive" / "Apps" / "dnscrypt-proxy" / "dnscrypt-proxy.exe")
        found = None
        for path in candidates:
            if path.is_file():
                found = path
                break
        if found is None:
            import shutil

            which = shutil.which("dnscrypt-proxy")
            if which:
                found = Path(which)
        return found

    # ---------------- 下载安装 ----------------
    @property
    def install_dir(self) -> Path:
        """插件自己托管的 dnscrypt-proxy 目录：<程序目录>/dns-split/dnscrypt-proxy。"""
        return self.work_dir / "dnscrypt-proxy"

    @property
    def installed_binary_path(self) -> Path:
        name = "dnscrypt-proxy.exe" if os.name == "nt" else "dnscrypt-proxy"
        return self.install_dir / name

    def binary_source(self) -> str:
        """程序从哪来：installed（插件装的）/ configured（用户指定）/ found（自动找到）。"""
        configured = str(self.settings.get("binary") or "").strip()
        found = self.binary_path()
        if found is None:
            return ""
        try:
            if found.resolve() == self.installed_binary_path.resolve():
                return "installed"
        except OSError:
            pass
        if configured and Path(configured).expanduser() == found:
            return "configured"
        return "found"

    def _opener(self, use_proxy: bool):
        handlers: list[Any] = []
        if use_proxy:
            proxy = f"http://{self.ctx.listen}"
            handlers.append(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
        else:
            # 明确空代理，别让环境变量里的代理插一脚
            handlers.append(urllib.request.ProxyHandler({}))
        opener = urllib.request.build_opener(*handlers)
        opener.addheaders = [
            ("User-Agent", "steam-boost-chain"),
            ("Accept", "application/vnd.github+json"),
        ]
        return opener

    def _fetch_text(self, url: str, timeout: int = 20) -> str | None:
        """先经本机核心（多半是唯一能出去的路），失败再直连。"""
        for use_proxy in (True, False):
            try:
                with self._opener(use_proxy).open(url, timeout=timeout) as resp:
                    return resp.read().decode("utf-8", "ignore")
            except (urllib.error.URLError, OSError, ValueError) as exc:
                utils.log().warning("请求 %s（%s）失败: %s",
                                    url, "代理" if use_proxy else "直连", exc)
        return None

    def _download(self, url: str, dest: Path,
                  on_progress: Callable[[int, int], None] | None = None) -> None:
        """下载到 dest（先写 .part），返回后文件一定完整。"""
        errors: list[str] = []
        tmp = dest.with_name(dest.name + ".part")
        for use_proxy in (True, False):
            label = "经代理" if use_proxy else "直连"
            try:
                with self._opener(use_proxy).open(url, timeout=30) as resp:
                    total = int(resp.headers.get("Content-Length") or 0)
                    done = 0
                    with open(tmp, "wb") as fh:
                        while True:
                            chunk = resp.read(262144)
                            if not chunk:
                                break
                            fh.write(chunk)
                            done += len(chunk)
                            if on_progress is not None:
                                on_progress(done, total)
                if total and tmp.stat().st_size != total:
                    raise OSError(f"只收到 {tmp.stat().st_size}/{total} 字节")
                os.replace(tmp, dest)
                return
            except (urllib.error.URLError, OSError, ValueError) as exc:
                errors.append(f"{label}：{exc}")
                utils.log().warning("下载 %s（%s）失败: %s", url, label, exc)
                try:
                    tmp.unlink()
                except OSError:
                    pass
        raise DnsSplitError(
            "下载 dnscrypt-proxy 失败：" + "；".join(errors) +
            "\n可以先打开上游代理，或手动下载压缩包后用「选择…」指定程序。")

    def _local_resolvers(self) -> list[Path]:
        """本机已有的 public-resolvers.md（上一次安装、用户自己的绿色版）。"""
        candidates = [self.work_dir / "public-resolvers.md"]
        candidates.append(self.installed_binary_path.parent / "public-resolvers.md")
        candidates.append(Path.home() / "OneDrive" / "应用" / "dnscrypt-proxy" / "public-resolvers.md")
        candidates.append(Path.home() / "OneDrive" / "Apps" / "dnscrypt-proxy" / "public-resolvers.md")
        seen: list[Path] = []
        for path in candidates:
            if path.is_file() and path not in seen:
                seen.append(path)
        return seen

    def fetch_resolvers_md(self, dest: Path) -> str:
        """把解析器清单写到 dest，返回来源说明。"""
        text = self._fetch_text(RESOLVERS_MD_API)
        if text:
            try:
                payload = json.loads(text)
                markdown = base64.b64decode(payload.get("content") or "").decode("utf-8", "ignore")
            except (ValueError, binascii.Error, AttributeError):
                markdown = ""
            if markdown.count("\n## ") > 10:
                dest.write_text(markdown, encoding="utf-8")
                return "GitHub API"
        for url in RESOLVERS_MD_URLS:
            markdown = self._fetch_text(url, timeout=25) or ""
            if markdown.count("\n## ") > 10:
                dest.write_text(markdown, encoding="utf-8")
                return url.split("/")[2]
        for path in self._local_resolvers():
            try:
                if path.resolve() == dest.resolve():
                    continue
                markdown = path.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            if markdown.count("\n## ") > 10:
                dest.write_text(markdown, encoding="utf-8")
                return str(path)
        raise DnsSplitError(
            "取不到 public-resolvers.md（GitHub API、raw、jsDelivr 都不通）。\n"
            "可以手动下载它，放到 " + str(dest.parent) + " 后再试。")

    def latest_release_asset(self) -> tuple[str, str, int]:
        """最新发布的 win64 压缩包：(文件名, 下载地址, 字节数)。"""
        if os.name != "nt":
            raise DnsSplitError("自动下载目前只支持 Windows 版")
        text = self._fetch_text(DNSCRYPT_API)
        if text:
            try:
                data = json.loads(text)
            except ValueError:
                data = None
            if isinstance(data, dict):
                try:
                    return pick_windows_asset(data.get("assets") or [])
                except DnsSplitError as exc:
                    utils.log().warning("GitHub API 里没有可用资产: %s", exc)
        page = self._fetch_text(DNSCRYPT_RELEASE_PAGE)
        if page is None:
            raise DnsSplitError(
                "连不上 GitHub（API 与发布页都打不开）。\n"
                "先确认上游代理可用，或手动下载 dnscrypt-proxy 后用「选择…」指定。")
        return pick_asset_from_html(page)

    def probe_version(self, binary: Path) -> str:
        """跑 `-version` 确认文件真能用，返回版本号（如 2.1.20）。"""
        creation = 0x08000000 if os.name == "nt" else 0
        try:
            done = subprocess.run(
                [str(binary), "-version"], capture_output=True, text=True, timeout=20,
                creationflags=creation,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise DnsSplitError(f"无法运行 {binary.name}：{exc}") from exc
        output = ((done.stdout or "") + (done.stderr or "")).strip()
        if done.returncode != 0:
            tail = output.splitlines()[-1] if output else f"退出码 {done.returncode}"
            raise DnsSplitError(f"{binary.name} 运行失败：{tail}")
        return output.splitlines()[0].strip() if output else ""

    def binary_version(self) -> str:
        binary = self.binary_path()
        if binary is None:
            return ""
        try:
            key = (str(binary), binary.stat().st_mtime)
        except OSError:
            return ""
        if self._version_cache is not None and self._version_cache[0] == key:
            return self._version_cache[1]
        try:
            version = self.probe_version(binary)
        except DnsSplitError:
            version = ""
        self._version_cache = (key, version)
        return version

    def install_binary(self, on_progress: Callable[[int, int], None] | None = None) -> dict[str, Any]:
        """下载最新的 Windows 版 dnscrypt-proxy，装进插件目录并自动指定路径。

        只落地两个文件：`dnscrypt-proxy.exe` 与同目录的 `public-resolvers.md`
        （生成 [static] 段要用清单里的 stamp）。装完立刻用它写回设置里的
        `binary`，所以界面上的路径框、后续启动都自动指向这份。
        """
        name, url, size = self.latest_release_asset()
        work = self.work_dir
        work.mkdir(parents=True, exist_ok=True)
        archive = work / name
        utils.log().info("开始下载 dnscrypt-proxy：%s", url)
        self._download(url, archive, on_progress)

        target = self.install_dir
        target.mkdir(parents=True, exist_ok=True)
        extracted: list[str] = []
        try:
            with zipfile.ZipFile(archive) as zf:
                for info in zf.infolist():
                    if info.is_dir():
                        continue
                    base = PurePosixPath(info.filename.replace("\\", "/")).name
                    if base.lower() not in ARCHIVE_FILES:
                        continue
                    with zf.open(info) as src, open(target / base, "wb") as dst:
                        shutil.copyfileobj(src, dst)
                    extracted.append(base)
        except (zipfile.BadZipFile, OSError) as exc:
            raise DnsSplitError(f"解压 {name} 失败：{exc}") from exc
        finally:
            try:
                archive.unlink()
            except OSError:
                pass

        exe = self.installed_binary_path
        if "dnscrypt-proxy.exe" not in [x.lower() for x in extracted] or not exe.is_file():
            raise DnsSplitError(f"{name} 里没有 dnscrypt-proxy.exe，发布结构可能变了")

        version = self.probe_version(exe)
        settings = dict(self.settings)
        settings["binary"] = str(exe)
        self.save(settings)
        try:
            key = (str(exe), exe.stat().st_mtime)
            self._version_cache = (key, version)
        except OSError:
            self._version_cache = None

        # 官方包只装 exe，清单要单独取；取不到就先报错——程序与路径已经就位，
        # 重试一次即可，不用重新下载。
        resolvers = "压缩包内自带"
        resolvers_path = target / "public-resolvers.md"
        if not resolvers_path.is_file():
            try:
                resolvers = self.fetch_resolvers_md(resolvers_path)
            except DnsSplitError as exc:
                raise DnsSplitError(
                    f"dnscrypt-proxy {version} 已装到 {target}，路径也填好了，"
                    f"但解析器清单下载失败：\n{exc}") from exc

        utils.log().info("dnscrypt-proxy %s 已安装到 %s（清单来源：%s）",
                         version, target, resolvers)
        self._last_error = ""
        return {
            "binary": str(exe),
            "version": version,
            "archive": name,
            "size": size,
            "dir": str(target),
            "resolvers": resolvers,
        }

    # ---------------- 解析器 / 规则 ----------------
    def stamps(self, names: Iterable[str] | None = None) -> dict[str, str]:
        path = self.resolvers_md()
        if path is None:
            raise DnsSplitError(
                "找不到 public-resolvers.md：它通常和 dnscrypt-proxy.exe 在同一个目录。"
                "点插件页的「下载安装」会自动装好程序与清单，或用「选择…」指定已有程序。")
        try:
            markdown = path.read_text(encoding="utf-8", errors="ignore")
        except OSError as exc:
            raise DnsSplitError(f"读取 {path.name} 失败：{exc}") from exc
        table = parse_stamps(markdown)
        wanted = list(names or [])
        if not wanted:
            return table
        missing = [n for n in wanted if n not in table]
        if missing:
            raise DnsSplitError(
                "解析器清单里没有：" + "、".join(missing) + "（清单可能过期，换一个名字或更新清单）")
        return {name: table[name] for name in wanted}

    def endpoint_hosts(self, names: Iterable[str]) -> list[str]:
        """所选远端解析器的连接目标（域名 + IP），写进插件的代理规则。"""
        try:
            table = self.stamps(names)
        except DnsSplitError:
            return []
        hosts: list[str] = []
        for stamp in table.values():
            for host in stamp_hosts(stamp):
                if host not in hosts:
                    hosts.append(host)
        return hosts

    # ---------------- 生成配置 ----------------
    def _static_block(self, stamps: dict[str, str]) -> str:
        lines = ["[static]"]
        for name, stamp in stamps.items():
            lines.append(f"[static.'{name}']")
            lines.append(f"stamp = '{stamp}'")
            lines.append("")
        return "\n".join(lines)

    def _base_toml(self, listen: str, stamps: dict[str, str], timeout: int,
                   cache_size: int, extra: list[str]) -> str:
        names = ", ".join(f"'{name}'" for name in stamps)
        lines = [
            "# 由 Steam Boost Chain「分路解析」插件生成，手改会在下次保存时被覆盖。",
            f"listen_addresses = ['{listen}']",
            f"server_names = [{names}]",
            "max_clients = 250",
            "",
            "ipv4_servers = true",
            "ipv6_servers = false",
            "dnscrypt_servers = false",
            "doh_servers = true",
            "odoh_servers = false",
            "require_dnssec = false",
            "require_nolog = false",
            "require_nofilter = false",
            "",
            f"timeout = {int(timeout)}",
            "keepalive = 30",
            "force_tcp = false",
            "http3 = false",
            "",
            "cache = true",
            f"cache_size = {int(cache_size)}",
            "cache_min_ttl = 2400",
            "cache_max_ttl = 86400",
            "cache_neg_min_ttl = 60",
            "cache_neg_max_ttl = 600",
            "",
            "# 自己的域名解析绝不回问自己（系统 DNS 很可能就指着本进程）",
            "ignore_system_dns = true",
            "bootstrap_resolvers = ['223.5.5.5:53', '119.29.29.29:53']",
            "netprobe_timeout = 60",
        ]
        lines.extend(extra)
        return "\n".join(lines) + "\n\n" + self._static_block(stamps)

    def write_configs(self) -> dict[str, Any]:
        """生成 main.toml / remote.toml / forward-rules.txt，返回摘要。"""
        s = self.settings
        work = self.work_dir
        work.mkdir(parents=True, exist_ok=True)

        domestic = [n for n in (s.get("domestic") or []) if n]
        remote = [n for n in (s.get("remote") or []) if n]
        if not domestic:
            raise DnsSplitError("至少要选一个国内解析器")
        if not remote:
            raise DnsSplitError("至少要选一个远端解析器（分路清单要靠它解析）")
        domestic_stamps = self.stamps(domestic)
        remote_stamps = self.stamps(remote)

        timeout = int(s.get("timeout") or 3000)
        cache_size = int(s.get("cacheSize") or 4096)

        gfw = dict(s.get("gfwlist") or {})
        forward_lines: list[str] = []
        if gfw.get("enabled"):
            forward_lines = self._forward_lines()
        if forward_lines:
            self.forward_rules.write_text("\n".join(forward_lines) + "\n", encoding="utf-8")

        main_extra = [
            f"forwarding_rules = '{self.forward_rules.name}'",
        ] if forward_lines else []
        self.main_config.write_text(
            self._base_toml(str(s.get("mainListen") or "127.0.0.1:53"), domestic_stamps,
                            timeout, cache_size, main_extra),
            encoding="utf-8")

        remote_extra: list[str] = []
        if s.get("dnsOverProxy"):
            remote_extra.append(
                f"http_proxy = 'http://{self.ctx.listen}'  # 只作用于 DoH；核心按域名规则决定走代理还是直连")
        self.remote_config.write_text(
            self._base_toml(str(s.get("remoteListen") or "127.0.0.1:5354"), remote_stamps,
                            timeout, cache_size, remote_extra),
            encoding="utf-8")
        return {
            "domestic": domestic,
            "remote": remote,
            "forwarded": len(forward_lines),
            "endpoints": self.endpoint_hosts(remote),
        }

    def _forward_lines(self) -> list[str]:
        """分路清单 → dnscrypt forwarding_rules（转发到远端实例）。"""
        domains = self.domains()
        if not domains:
            return []
        _, port = _hostport(str(self.settings.get("remoteListen") or "127.0.0.1:5354"),
                            fallback_port=5354)
        target = f"127.0.0.1:{port}"
        updated = str((self.settings.get("gfwlist") or {}).get("updated") or "-")
        lines = [
            f"# 分路清单：{len(domains)} 条，更新于 {updated}",
            f"# 命中的域名转给远端实例（{target}），其余留在主实例用国内 DoH 解析。",
        ]
        lines.extend(f"{domain} {target}" for domain in domains)
        return lines

    def domains(self) -> list[str]:
        cached = self._domains_cache
        if cached is not None:
            return cached
        try:
            text = self.list_file.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            self._domains_cache = []
            return []
        domains = parse_gfwlist(text)
        self._domains_cache = domains
        return domains

    # ---------------- 名单更新 ----------------
    def update_list(self, url: str = "", use_proxy: bool = True) -> int:
        """下载并解析分路清单，返回域名条数。"""
        url = (url or str((self.settings.get("gfwlist") or {}).get("url") or GFWLIST_URL)).strip()
        if not url:
            url = GFWLIST_URL
        text = self._fetch(url, use_proxy=True) or self._fetch(url, use_proxy=False)
        if text is None and url == GFWLIST_URL:
            text = (self._fetch(GFWLIST_MIRROR, use_proxy=True)
                    or self._fetch(GFWLIST_MIRROR, use_proxy=False))
        if text is None:
            raise DnsSplitError(
                f"下载失败：{url}\n可以先把 gfwlist.txt 放到 {self.work_dir}，再点「更新名单」。")
        domains = parse_gfwlist(text)
        if not domains:
            raise DnsSplitError("下载到的名单里没有解析出域名，文件格式可能变了")
        self.work_dir.mkdir(parents=True, exist_ok=True)
        self.list_file.write_text(text, encoding="utf-8")
        self._domains_cache = domains
        settings = dict(self.settings)
        gfw = dict(settings.get("gfwlist") or {})
        gfw.update({
            "url": url,
            "domains": len(domains),
            "updated": time.strftime("%Y-%m-%d %H:%M"),
        })
        settings["gfwlist"] = gfw
        self.save(settings)
        return len(domains)

    def _fetch(self, url: str, use_proxy: bool) -> str | None:
        handlers: list[Any] = []
        if use_proxy:
            proxy = f"http://{self.ctx.listen}"
            handlers.append(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
        opener = urllib.request.build_opener(*handlers)
        opener.addheaders = [("User-Agent", "steam-boost-chain")]
        try:
            with opener.open(url, timeout=15) as resp:
                return resp.read().decode("utf-8", "ignore")
        except (urllib.error.URLError, OSError, ValueError) as exc:
            utils.log().warning("下载名单失败 %s: %s", url, exc)
        return None

    # ---------------- 进程 ----------------
    def running(self, which: str) -> bool:
        proc = self._procs.get(which)
        return proc is not None and proc.poll() is None

    def _spawn(self, which: str, config: Path) -> None:
        binary = self.binary_path()
        if binary is None:
            raise DnsSplitError(
                "找不到 dnscrypt-proxy.exe：点插件页的「下载安装」自动获取，"
                "或用「选择…」指定已有程序")
        log_path = self.work_dir / f"{which}.log"
        log_file = open(log_path, "ab")
        creation = 0
        if os.name == "nt":
            creation = 0x08000000  # CREATE_NO_WINDOW
        try:
            proc = subprocess.Popen(
                [str(binary), "-config", str(config)],
                cwd=str(self.work_dir),
                stdout=log_file,
                stderr=subprocess.STDOUT,
                creationflags=creation,
            )
        except OSError as exc:
            log_file.close()
            raise DnsSplitError(f"启动 dnscrypt-proxy 失败：{exc}") from exc
        finally:
            # 子进程已经继承了这个句柄，父进程这边关掉不会影响它写日志
            try:
                log_file.close()
            except OSError:
                pass
        self._procs[which] = proc

    def stop(self) -> None:
        for which, proc in list(self._procs.items()):
            if proc.poll() is None:
                try:
                    proc.terminate()
                    proc.wait(timeout=5)
                except (OSError, subprocess.TimeoutExpired):
                    try:
                        proc.kill()
                    except OSError:
                        pass
            self._procs.pop(which, None)
        self._started_at = 0.0

    def port_busy(self, addr: str) -> bool:
        host, port = _hostport(addr, fallback_port=53)
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.settimeout(0.35)
        try:
            return sock.connect_ex((host, port)) == 0
        finally:
            sock.close()

    def check(self, config: Path) -> str:
        """用 dnscrypt 自己的 -check 校验配置，返回输出（空表示通过）。"""
        binary = self.binary_path()
        if binary is None:
            raise DnsSplitError("找不到 dnscrypt-proxy.exe")
        creation = 0x08000000 if os.name == "nt" else 0
        try:
            done = subprocess.run(
                [str(binary), "-check", "-config", str(config)],
                cwd=str(self.work_dir), capture_output=True, text=True, timeout=25,
                creationflags=creation,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise DnsSplitError(f"校验失败：{exc}") from exc
        output = (done.stdout or "") + (done.stderr or "")
        if done.returncode != 0:
            tail = "\n".join(output.strip().splitlines()[-4:])
            raise DnsSplitError(f"配置校验未通过：\n{tail}")
        return output

    def start(self) -> None:
        """按当前设置生成配置并拉起两个实例。"""
        self.write_configs()
        # 起来之前先把「远端 DoH 端点 → 代理」的规则同步进核心，
        # 否则 DoH 会照着默认走向直连，被墙时解析直接失败。
        try:
            self.save(self.settings)
        except DnsSplitError as exc:
            utils.log().warning("同步分路解析规则失败: %s", exc)
        self.stop()
        self._last_error = ""
        main_addr = str(self.settings.get("mainListen") or "127.0.0.1:53")
        remote_addr = str(self.settings.get("remoteListen") or "127.0.0.1:5354")
        # 端口被别的程序（多半是之前手动装的 dnscrypt 服务）占着时，起来就会失败
        if self.port_busy(main_addr):
            raise DnsSplitError(
                f"{main_addr} 已被占用。如果之前把 dnscrypt-proxy 装成了系统服务，"
                "先运行该目录下的 service-uninstall.bat 停掉它，再回到这里启动。")
        if self.port_busy(remote_addr):
            raise DnsSplitError(f"{remote_addr} 已被占用，换一个远端监听端口。")
        try:
            self._spawn("remote", self.remote_config)
            time.sleep(0.6)
            if not self.running("remote"):
                raise DnsSplitError("远端实例没能启动，详见 dns-split/remote.log")
            self._spawn("main", self.main_config)
            time.sleep(0.6)
            if not self.running("main"):
                raise DnsSplitError("主实例没能启动，详见 dns-split/main.log")
        except DnsSplitError:
            self.stop()
            raise
        self._started_at = time.time()
        utils.log().info("分路解析已启动：主 %s，远端 %s", main_addr, remote_addr)

    def apply(self) -> dict[str, Any]:
        """保存设置 → 生成配置 → 校验 → （原来在跑就）重启。"""
        was_running = self.running("main") or self.running("remote")
        summary = self.write_configs()
        self.check(self.main_config)
        self.check(self.remote_config)
        if self.settings.get("enabled") and was_running:
            self.start()
        elif not self.settings.get("enabled"):
            self.stop()
        return summary

    # ---------------- 状态 ----------------
    def state(self) -> dict[str, Any]:
        s = self.settings
        gfw = dict(s.get("gfwlist") or {})
        binary = self.binary_path()
        return {
            "enabled": bool(s.get("enabled")),
            "binary": str(binary or ""),
            "binaryVersion": self.binary_version() if binary else "",
            "binarySource": self.binary_source(),
            "installDir": str(self.install_dir),
            "installedBinary": str(self.installed_binary_path)
            if self.installed_binary_path.is_file() else "",
            "mainListen": str(s.get("mainListen") or ""),
            "remoteListen": str(s.get("remoteListen") or ""),
            "mainRunning": self.running("main"),
            "remoteRunning": self.running("remote"),
            "domestic": list(s.get("domestic") or []),
            "remote": list(s.get("remote") or []),
            "dnsOverProxy": bool(s.get("dnsOverProxy")),
            "proxyTarget": f"http://{self.ctx.listen}",
            "listDomains": len(self.domains()),
            "listUpdated": str(gfw.get("updated") or ""),
            "listEnabled": bool(gfw.get("enabled", True)),
            "listUrl": str(gfw.get("url") or ""),
            "listFile": str(self.list_file),
            "workDir": str(self.work_dir),
            "mainConfig": str(self.main_config),
            "error": self._last_error,
            "uptime": int(time.time() - self._started_at) if self._started_at else 0,
        }
