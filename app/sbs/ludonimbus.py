"""云存档+：把 Ludonimbus 集成进来。

Ludonimbus（https://github.com/Shupian0510/Ludonimbus，MIT）是一个开源的
Steam 云存档替代品：给非 Steam 游戏、模拟器、民间移植版做存档同步——从
Steam 点「开始游戏」时先从你自己的云盘拉最新存档，退出后再传一份新版本，
每一版都留档。

它是独立的 Tauri 桌面应用，托盘常驻，自己不提供可被外部托管的服务，所以
这里做的是「集成」而不是「内嵌」：

- 探测安装（注册表 + 常见目录）、读取 `%APPDATA%\\Ludonimbus` 里的
  `config.json` / `state.json`，把托管了哪些游戏、最近同步时间、待上传、
  冲突都摆到本程序界面上；
- 一键从 GitHub 下最新安装包并静默安装（NSIS `/S`，装到当前用户，不要
  管理员权限）；
- 启动 / 退出它，打开数据目录、本地备份目录。

注意：它的存档同步靠 Steam 快捷方式里的 `ludonimbus-run` 包装器，所以
「让游戏真正用上同步」这一步必须在 Ludonimbus 里给游戏打开自动同步（或点
「添加到 Steam」），本程序不越俎代庖去改 Steam 快捷方式。
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable

# 插件 id 与核心保持同一份常量（internal/core/games.go: CloudSavePluginID）。
PLUGIN_ID = "ludonimbus"

REPO = "Shupian0510/Ludonimbus"
API_LATEST = f"https://api.github.com/repos/{REPO}/releases/latest"
RELEASE_PAGE = f"https://github.com/{REPO}/releases/latest"
HOMEPAGE = f"https://github.com/{REPO}"

PROCESS = "Ludonimbus.exe"
DATA_DIR_NAME = "Ludonimbus"

# 安装包：Ludonimbus_0.5.0_x64-setup.exe
_SETUP_RE = re.compile(r"^Ludonimbus_([\d.]+)_x64-setup\.exe$", re.I)
_SETUP_HREF_RE = re.compile(r"Ludonimbus_([\d.]+)_x64-setup\.exe", re.I)

CREATE_NO_WINDOW = 0x08000000


class LudonimbusError(RuntimeError):
    pass


# ---------------------------------------------------------------- 本地状态


@dataclass
class Install:
    """装在哪、什么版本。"""

    exe: Path
    version: str = ""

    @property
    def folder(self) -> Path:
        return self.exe.parent


@dataclass
class GameRow:
    """一个被托管的游戏（config.json + state.json 合并后的结果）。"""

    key: str
    name: str
    auto_sync: bool = True
    steam: bool = False
    last_sync: float = 0.0  # 时间戳；0 = 从没同步过
    pending: int = 0
    conflict: bool = False
    error: str = ""


@dataclass
class Status:
    installed: bool = False
    version: str = ""
    exe: str = ""
    running: bool = False
    supported: bool = os.name == "nt"
    data_dir: str = ""
    device: str = ""
    cloud_kind: str = "none"
    cloud_detail: str = ""
    games: list[GameRow] = field(default_factory=list)
    error: str = ""

    @property
    def cloud_ready(self) -> bool:
        # 装了没装是另一回事：这里只看「云盘连上了没有」。
        return self.cloud_kind not in ("", "none")

    @property
    def conflicts(self) -> int:
        return sum(1 for g in self.games if g.conflict)

    @property
    def pending(self) -> int:
        return sum(g.pending for g in self.games)

    @property
    def auto_sync(self) -> int:
        return sum(1 for g in self.games if g.auto_sync)

    @property
    def last_sync(self) -> float:
        return max((g.last_sync for g in self.games), default=0.0)


# ---------------------------------------------------------------- 路径


def data_dir() -> Path:
    """`%APPDATA%\\Ludonimbus`。它自己也认 LUDONIMBUS_HOME，这里跟着认。"""
    override = os.environ.get("LUDONIMBUS_HOME", "").strip()
    if override:
        return Path(override)
    appdata = os.environ.get("APPDATA", "").strip()
    base = Path(appdata) if appdata else Path.home() / "AppData" / "Roaming"
    return base / DATA_DIR_NAME


def config_file() -> Path:
    return data_dir() / "config.json"


def state_file() -> Path:
    return data_dir() / "state.json"


def backups_dir() -> Path:
    return data_dir() / "local-backups"


def cache_dir(root: Path) -> Path:
    """安装包缓存在程序目录下，重装/离线时不用再下一次。"""
    return root / "cloudsave"


# ---------------------------------------------------------------- 安装探测


def _candidate_exes(override: str = "") -> Iterable[Path]:
    if override.strip():
        p = Path(override.strip()).expanduser()
        yield p if p.suffix.lower() == ".exe" else p / PROCESS
        return
    env = os.environ
    roots = [
        env.get("LOCALAPPDATA", ""),
        env.get("PROGRAMFILES", ""),
        env.get("PROGRAMFILES(X86)", ""),
    ]
    for base in roots:
        if not base:
            continue
        # Tauri NSIS 的 currentUser 安装默认落在 %LOCALAPPDATA%\Ludonimbus，
        # 旧版本/手动安装可能在 Programs 下，都在这里兜一遍。
        yield Path(base) / DATA_DIR_NAME / PROCESS
        yield Path(base) / "Programs" / DATA_DIR_NAME / PROCESS


def _registry_hit() -> Install | None:
    """查卸载注册表：Tauri NSIS 会写 DisplayName / DisplayVersion / InstallLocation。"""
    if os.name != "nt":
        return None
    try:
        import winreg
    except ImportError:  # pragma: no cover - 非 Windows
        return None

    roots = [
        (winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_LOCAL_MACHINE, r"Software\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_LOCAL_MACHINE, r"Software\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"),
    ]
    for hive, path in roots:
        try:
            key = winreg.OpenKey(hive, path)
        except OSError:
            continue
        with key:
            index = 0
            while True:
                try:
                    name = winreg.EnumKey(key, index)
                except OSError:
                    break
                index += 1
                try:
                    sub = winreg.OpenKey(key, name)
                except OSError:
                    continue
                with sub:
                    values = _read_values(sub, winreg)
                display = str(values.get("DisplayName") or "")
                if "ludonimbus" not in display.lower():
                    continue
                location = str(values.get("InstallLocation") or "").strip().strip('"')
                exe = Path(location) / PROCESS if location else None
                if exe is None or not exe.is_file():
                    found = _find_exe_from_uninstall(values)
                    exe = found
                if exe is None or not exe.is_file():
                    continue
                return Install(exe=exe, version=str(values.get("DisplayVersion") or "").strip())
    return None


def _read_values(key: Any, winreg: Any) -> dict[str, Any]:
    out: dict[str, Any] = {}
    index = 0
    while True:
        try:
            name, value, _kind = winreg.EnumValue(key, index)
        except OSError:
            break
        index += 1
        out[name] = value
    return out


def _find_exe_from_uninstall(values: dict[str, Any]) -> Path | None:
    """没有 InstallLocation 时，从卸载命令行里倒推安装目录。"""
    raw = str(values.get("UninstallString") or "")
    match = re.search(r'"([^"]+)"', raw) or re.search(r"(\S+\.exe)", raw, re.I)
    if not match:
        return None
    uninstaller = Path(match.group(1))
    candidate = uninstaller.parent / PROCESS
    return candidate if candidate.is_file() else None


def detect(override: str = "") -> Install | None:
    """找到已安装的 Ludonimbus；`override` 是用户在插件设置里指定的路径。"""
    if override.strip():
        for path in _candidate_exes(override):
            if path.is_file():
                return Install(exe=path, version="")
        return None
    hit = _registry_hit()
    if hit is not None:
        return hit
    for path in _candidate_exes(""):
        if path.is_file():
            return Install(exe=path, version="")
    return None


def is_running() -> bool:
    if os.name != "nt":
        return False
    try:
        out = subprocess.run(
            ["tasklist", "/FI", f"IMAGENAME eq {PROCESS}", "/NH"],
            capture_output=True, text=True, timeout=8,
            creationflags=CREATE_NO_WINDOW,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return False
    return PROCESS.lower() in (out or "").lower()


# ---------------------------------------------------------------- 配置读取


def _read_json(path: Path) -> dict[str, Any]:
    try:
        raw = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return {}
    try:
        data = json.loads(raw)
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def read_config() -> dict[str, Any]:
    return _read_json(config_file())


def read_state() -> dict[str, Any]:
    return _read_json(state_file())


def _parse_time(value: Any) -> float:
    """Ludonimbus 存的是 RFC3339（带 Z 或偏移），换成时间戳给界面排序。"""
    if not isinstance(value, str) or not value.strip():
        return 0.0
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return 0.0
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.timestamp()


def cloud_label(cloud: Any) -> tuple[str, str]:
    """把 config.json 里的 cloud 翻译成（类型, 细节）。"""
    if not isinstance(cloud, dict):
        return "none", "未连接云盘"
    kind = str(cloud.get("kind") or "none")
    if kind == "localFolder":
        return kind, str(cloud.get("path") or "")
    if kind == "googleDrive":
        return kind, str(cloud.get("account") or cloud.get("folder") or "Google Drive")
    if kind == "webDav":
        return kind, str(cloud.get("url") or "")
    if kind == "s3":
        bucket = str(cloud.get("bucket") or "")
        endpoint = str(cloud.get("endpoint") or "")
        return kind, f"{bucket} @ {endpoint}".strip(" @")
    if kind == "baiduPan":
        return kind, str(cloud.get("account") or "百度网盘")
    if kind == "quark":
        return kind, str(cloud.get("folder") or "夸克网盘")
    return kind, ""


KIND_NAMES = {
    "none": "未连接",
    "localFolder": "文件夹",
    "googleDrive": "Google Drive",
    "webDav": "WebDAV",
    "s3": "S3 对象存储",
    "baiduPan": "百度网盘",
    "quark": "夸克网盘",
}


def cloud_name(kind: str) -> str:
    return KIND_NAMES.get(kind, kind or "未连接")


def _games(cfg: dict[str, Any], state: dict[str, Any]) -> list[GameRow]:
    states = state.get("games") if isinstance(state.get("games"), dict) else {}
    rows: list[GameRow] = []
    for entry in cfg.get("games") or []:
        if not isinstance(entry, dict):
            continue
        key = str(entry.get("key") or "")
        if not key:
            continue
        st = states.get(key) if isinstance(states, dict) else None
        st = st if isinstance(st, dict) else {}
        steam = entry.get("steam") if isinstance(entry.get("steam"), dict) else {}
        pending = st.get("pending") if isinstance(st.get("pending"), list) else []
        rows.append(GameRow(
            key=key,
            name=str(entry.get("name") or key),
            # 缺字段按开启处理：Ludonimbus 的 serde 默认就是 true。
            auto_sync=bool(entry.get("autoSync", True)),
            steam=bool(steam.get("enabled")),
            last_sync=_parse_time(st.get("lastSyncAt")),
            pending=len(pending),
            conflict=bool(st.get("conflict")),
            error=str(st.get("lastError") or ""),
        ))
    rows.sort(key=lambda g: (-g.last_sync, g.name.lower()))
    return rows


def probe(root: Path, override: str = "") -> Status:
    """一次本地快照：装没装、跑没跑、托管了什么。不碰网络。"""
    st = Status(data_dir=str(data_dir()))
    if os.name != "nt":
        st.error = "云存档+ 目前只在 Windows 上可用（Ludonimbus 本身也只支持 Windows）。"
        return st
    inst = detect(override)
    if inst is not None:
        st.installed = True
        st.exe = str(inst.exe)
        st.version = inst.version
        st.running = is_running()
    cfg = read_config()
    if cfg:
        st.device = str((cfg.get("device") or {}).get("name") or "")
        st.cloud_kind, st.cloud_detail = cloud_label(cfg.get("cloud"))
        st.games = _games(cfg, read_state())
    elif st.installed:
        # 装了但还没跑过：config.json 要等第一次启动才写出来。
        st.cloud_kind = "none"
    return st


# ---------------------------------------------------------------- 安装 / 启停


def _opener(proxy: str = ""):
    handlers: list[Any] = []
    if proxy:
        handlers.append(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
    else:
        # 显式空代理，别让环境变量里的代理插一脚
        handlers.append(urllib.request.ProxyHandler({}))
    opener = urllib.request.build_opener(*handlers)
    opener.addheaders = [
        ("User-Agent", "SteamBoostChain/1.0 (+cloudsave)"),
        ("Accept", "application/vnd.github+json"),
    ]
    return opener


def _try_urls(url: str, proxy: str, timeout: int) -> bytes:
    errors: list[str] = []
    for use_proxy in ([proxy] if proxy else []) + [""]:
        label = "经代理" if use_proxy else "直连"
        try:
            with _opener(use_proxy).open(url, timeout=timeout) as resp:
                return resp.read()
        except (urllib.error.URLError, OSError, ValueError) as exc:
            errors.append(f"{label}：{exc}")
    raise LudonimbusError("；".join(errors))


def fetch_latest(proxy: str = "") -> tuple[str, str, int]:
    """取最新发布：(版本号, 安装包地址, 字节数)。proxy 形如 http://127.0.0.1:18888。"""
    try:
        raw = _try_urls(API_LATEST, proxy, 20)
        data = json.loads(raw.decode("utf-8", "ignore"))
        version = str(data.get("tag_name") or "").lstrip("vV")
        for asset in data.get("assets") or []:
            name = str(asset.get("name") or "")
            if not _SETUP_RE.match(name):
                continue
            return version, str(asset.get("browser_download_url") or ""), int(asset.get("size") or 0)
    except (LudonimbusError, ValueError, OSError):
        pass
    # API 被限流时退回发布页 HTML（GitHub 的 releases/latest 会跳转）
    try:
        html = _try_urls(RELEASE_PAGE, proxy, 20).decode("utf-8", "ignore")
    except LudonimbusError as exc:
        raise LudonimbusError(
            f"拿不到 Ludonimbus 的最新版本：{exc}\n"
            f"可以直接从 {RELEASE_PAGE} 下载安装包后用「选择安装包」安装。") from exc
    match = _SETUP_HREF_RE.search(html or "")
    if not match:
        raise LudonimbusError(
            f"发布页里没找到安装包（可能被网络拦截了）。请从 {RELEASE_PAGE} 手动下载。")
    name = match.group(0)
    return match.group(1), f"https://github.com/{REPO}/releases/latest/download/{name}", 0


def download(url: str, dest: Path, proxy: str = "",
             on_progress: Callable[[int, int], None] | None = None) -> Path:
    """下载安装包到 dest（先写 .part，校验长度后改名）。"""
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".part")
    errors: list[str] = []
    for use_proxy in ([proxy] if proxy else []) + [""]:
        label = "经代理" if use_proxy else "直连"
        try:
            with _opener(use_proxy).open(url, timeout=60) as resp:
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
            return dest
        except (urllib.error.URLError, OSError, ValueError) as exc:
            errors.append(f"{label}：{exc}")
            try:
                tmp.unlink()
            except OSError:
                pass
    raise LudonimbusError("下载安装包失败：" + "；".join(errors))


def install(setup: Path, timeout: float = 240.0) -> None:
    """静默安装（NSIS `/S`）。currentUser 模式，不需要管理员权限。"""
    if not setup.is_file():
        raise LudonimbusError(f"安装包不存在：{setup}")
    try:
        proc = subprocess.run(
            [str(setup), "/S"],
            capture_output=True, text=True, timeout=timeout,
            creationflags=CREATE_NO_WINDOW,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise LudonimbusError(f"运行安装包失败：{exc}") from exc
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()
        raise LudonimbusError(f"安装包返回 {proc.returncode}：{detail[:200]}")


def launch(exe: Path | str) -> None:
    path = Path(exe)
    if not path.is_file():
        raise LudonimbusError(f"找不到 Ludonimbus：{path}")
    # 它自己保证单实例：已在运行时这一下只是把窗口叫到前面。
    subprocess.Popen([str(path)], close_fds=True,
                     creationflags=CREATE_NO_WINDOW if os.name == "nt" else 0)


def quit_app(wait: float = 3.0) -> None:
    """先礼后兵：先请它自己退出，还赖着再强制结束。

    Ludonimbus 的窗口关掉只是收进托盘，所以「退出」必须真的结束进程。
    """
    if os.name != "nt" or not is_running():
        return
    subprocess.run(["taskkill", "/IM", PROCESS], capture_output=True,
                   creationflags=CREATE_NO_WINDOW)
    deadline = time.time() + wait
    while time.time() < deadline:
        if not is_running():
            return
        time.sleep(0.2)
    subprocess.run(["taskkill", "/F", "/IM", PROCESS], capture_output=True,
                   creationflags=CREATE_NO_WINDOW)


def open_path(path: Path | str) -> None:
    target = str(path)
    if not Path(target).exists():
        raise LudonimbusError(f"目录还不存在：{target}")
    if os.name == "nt":
        os.startfile(target)  # type: ignore[attr-defined]
    else:
        subprocess.Popen(["xdg-open", target])


def open_url(url: str) -> None:
    import webbrowser

    webbrowser.open(url)


# ---------------------------------------------------------------- 插件设置


def plugin_settings(config: dict[str, Any]) -> dict[str, Any]:
    for game in config.get("games") or []:
        if str(game.get("id")) == PLUGIN_ID:
            settings = game.get("settings")
            return dict(settings) if isinstance(settings, dict) else {}
    return {}


def autostart(config: dict[str, Any]) -> bool:
    """插件勾了「随程序启动」就把它拉起来（已经跑着就不管）。"""
    settings = plugin_settings(config)
    if not settings.get("autoStart"):
        return False
    if is_running():
        return False
    inst = detect(str(settings.get("installPath") or ""))
    if inst is None:
        return False
    launch(inst.exe)
    return True


def last_sync_text(ts: float, now: float | None = None) -> str:
    """时间戳 → 「3 分钟前」这种。0 表示从没同步过。"""
    if not ts:
        return "从未同步"
    now = time.time() if now is None else now
    delta = max(0.0, now - ts)
    if delta < 60:
        return "刚刚"
    if delta < 3600:
        return f"{int(delta // 60)} 分钟前"
    if delta < 86400:
        return f"{int(delta // 3600)} 小时前"
    if delta < 86400 * 30:
        return f"{int(delta // 86400)} 天前"
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d")
