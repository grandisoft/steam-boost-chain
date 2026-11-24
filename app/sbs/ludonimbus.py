"""云存档+：Ludonimbus 引擎的集成层。

Ludonimbus（https://github.com/Shupian0510/Ludonimbus，MIT）是开源的 Steam
云存档替代品：给非 Steam 游戏、模拟器、民间移植版做存档同步——从 Steam 点
「开始游戏」时先从自己的云盘拉最新存档，退出后再传一份，每一版都留档。

这里不是「装别人的应用再拉起来」，而是**源码级集成**：

- 引擎源码在 `third_party/ludonimbus/`（上游原样，一行没改），由
  `tools/ludonimbus-bridge/` 这个 crate 通过 path 依赖引用它的 `core`；
- 构建时编出 `cloudsave/bin/ludonimbus-bridge.exe`（JSON 命令接口）与
  `cloudsave/bin/ludonimbus-run.exe`（Steam 启动包装器），随本程序发布，
  用户不需要另外安装 Ludonimbus；
- 数据目录用 `LUDONIMBUS_HOME` 固定到 `<程序目录>/cloudsave/data`，
  和本程序的插件配置一起备份即可，不会散落到 `%APPDATA%`。

界面只通过 `run()` 调 bridge，bridge 往 stdout 打一行 JSON。
"""

from __future__ import annotations

import json
import os
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

# 插件 id 与核心保持同一份常量（internal/core/games.go: CloudSavePluginID）。
PLUGIN_ID = "ludonimbus"

BRIDGE_NAME = "ludonimbus-bridge.exe"
RUNNER_NAME = "ludonimbus-run.exe"
HOMEPAGE = "https://github.com/Shupian0510/Ludonimbus"

CREATE_NO_WINDOW = 0x08000000

# 不同命令的合理上限：状态是本地读文件，同步可能要传几十 MB。
TIMEOUT_FAST = 15
TIMEOUT_SCAN = 120
TIMEOUT_SYNC = 300


class EngineError(RuntimeError):
    """引擎返回失败，或者根本调不起来。"""


class EngineMissing(EngineError):
    """发布包里没有引擎二进制（例如在 Linux 上跑界面）。"""


# ---------------------------------------------------------------- 路径


def bin_dir(root: Path) -> Path:
    return Path(root) / "cloudsave" / "bin"


def data_dir(root: Path) -> Path:
    """引擎的数据目录：配置、状态、待上传、本地备份都在这里。"""
    return Path(root) / "cloudsave" / "data"


def bridge(root: Path) -> Path:
    return bin_dir(root) / BRIDGE_NAME


def runner(root: Path) -> Path:
    return bin_dir(root) / RUNNER_NAME


def available(root: Path) -> bool:
    return bridge(root).is_file()


def engine_env(root: Path) -> dict[str, str]:
    """引擎认这两个变量，用它把数据与包装器都钉在本程序目录下。"""
    env = dict(os.environ)
    env["LUDONIMBUS_HOME"] = str(data_dir(root))
    env["LUDONIMBUS_RUNNER"] = str(runner(root))
    return env


# ---------------------------------------------------------------- 调用


def run(root: Path, *args: str, timeout: int = TIMEOUT_FAST) -> Any:
    """调一次 bridge，返回 `data` 字段；失败抛 EngineError。"""
    exe = bridge(root)
    if not exe.is_file():
        raise EngineMissing(
            f"发布包里缺少云存档引擎：{exe}\n"
            "（源码在 third_party/ludonimbus，用 tools/update-ludonimbus.sh 同步后重新构建）")
    creation = CREATE_NO_WINDOW if os.name == "nt" else 0
    try:
        proc = subprocess.run(
            [str(exe), *args],
            capture_output=True,
            timeout=timeout,
            creationflags=creation,
            env=engine_env(root),
            cwd=str(root),
        )
    except subprocess.TimeoutExpired as exc:
        raise EngineError(f"引擎超过 {timeout} 秒没有响应（{args[0] if args else ''}）") from exc
    except OSError as exc:
        raise EngineError(f"启动引擎失败：{exc}") from exc

    text = (proc.stdout or b"").decode("utf-8", "replace")
    payload = _last_json(text)
    if payload is None:
        detail = (proc.stderr or b"").decode("utf-8", "replace").strip()
        raise EngineError(detail or f"引擎返回了无法解析的内容（退出码 {proc.returncode}）")
    if not payload.get("ok"):
        raise EngineError(str(payload.get("error") or "引擎返回失败").strip())
    return payload.get("data")


def _last_json(text: str) -> dict[str, Any] | None:
    """bridge 只打一行 JSON，但日志可能混进来：取最后一个能解析的对象。"""
    for line in reversed([ln.strip() for ln in text.splitlines() if ln.strip()]):
        if not line.startswith("{"):
            continue
        try:
            data = json.loads(line)
        except ValueError:
            continue
        if isinstance(data, dict) and "ok" in data:
            return data
    try:
        data = json.loads(text)
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


# ---------------------------------------------------------------- 状态


def status(root: Path) -> dict[str, Any]:
    return _dict(run(root, "status"))


def doctor(root: Path) -> dict[str, Any]:
    return _dict(run(root, "doctor"))


def discover(root: Path, folder: str = "", ludusavi: bool = False) -> list[dict[str, Any]]:
    args = ["discover"]
    if folder.strip():
        args += ["--folder", folder.strip()]
    if ludusavi:
        args.append("--ludusavi")
    data = _dict(run(root, *args, timeout=TIMEOUT_SCAN))
    games = data.get("games")
    return [g for g in games if isinstance(g, dict)] if isinstance(games, list) else []


def detail(root: Path, key: str, no_cloud: bool = False) -> dict[str, Any]:
    args = ["detail", key]
    if no_cloud:
        args.append("--no-cloud")
    return _dict(run(root, *args, timeout=TIMEOUT_SCAN))


def scan(root: Path, key: str) -> dict[str, Any]:
    return _dict(run(root, "scan", key, timeout=TIMEOUT_SCAN))


def snapshots(root: Path, key: str) -> dict[str, Any]:
    return _dict(run(root, "snapshots", key, timeout=TIMEOUT_SCAN))


def sync(root: Path, key: str, resolution: str = "auto") -> dict[str, Any]:
    args = ["sync", key]
    if resolution == "local":
        args.append("--local")
    elif resolution == "cloud":
        args.append("--cloud")
    return _dict(run(root, *args, timeout=TIMEOUT_SYNC))


def backup(root: Path, key: str, message: str = "") -> dict[str, Any]:
    args = ["backup", key]
    if message.strip():
        args += ["--message", message.strip()]
    return _dict(run(root, *args, timeout=TIMEOUT_SYNC))


def restore(root: Path, key: str, snapshot_id: str) -> dict[str, Any]:
    return _dict(run(root, "restore", key, snapshot_id, timeout=TIMEOUT_SYNC))


def add_found(root: Path, found_id: str, name: str = "",
              saves: Iterable[str] = ()) -> dict[str, Any]:
    args = ["add-found", found_id]
    if name.strip():
        args += ["--name", name.strip()]
    for pattern in saves:
        args += ["--save", pattern]
    return _dict(run(root, *args, timeout=TIMEOUT_SCAN))


def add_custom(root: Path, name: str, exe: str = "",
               saves: Iterable[str] = ()) -> dict[str, Any]:
    args = ["add-custom", name]
    if exe.strip():
        args += ["--exe", exe.strip()]
    for pattern in saves:
        args += ["--save", pattern]
    return _dict(run(root, *args, timeout=TIMEOUT_SCAN))


def remove(root: Path, key: str) -> dict[str, Any]:
    return _dict(run(root, "remove", key))


def set_game(root: Path, key: str, auto_sync: bool | None = None,
             exe: str = "", name: str = "") -> dict[str, Any]:
    args = ["set", key]
    if auto_sync is not None:
        args += ["--auto-sync", "true" if auto_sync else "false"]
    if exe.strip():
        args += ["--exe", exe.strip()]
    if name.strip():
        args += ["--name", name.strip()]
    return _dict(run(root, *args))


# ---------------------------------------------------------------- Steam


def steam_health(root: Path) -> list[dict[str, Any]]:
    data = run(root, "steam", "health")
    return [g for g in data if isinstance(g, dict)] if isinstance(data, list) else []


def steam_accounts(root: Path) -> dict[str, Any]:
    return _dict(run(root, "steam", "accounts"))


def steam_shortcuts(root: Path, account: str = "") -> dict[str, Any]:
    args = ["steam", "shortcuts"]
    if account.strip():
        args += ["--account", account.strip()]
    return _dict(run(root, *args, timeout=TIMEOUT_SCAN))


def steam_enable(root: Path, key: str) -> dict[str, Any]:
    return _dict(run(root, "steam", "enable", key, timeout=TIMEOUT_SCAN))


def steam_disable(root: Path, key: str) -> dict[str, Any]:
    return _dict(run(root, "steam", "disable", key))


def steam_repair(root: Path, key: str) -> dict[str, Any]:
    return _dict(run(root, "steam", "repair", key))


# ---------------------------------------------------------------- 云盘


def cloud_info(root: Path) -> dict[str, Any]:
    return _dict(run(root, "cloud", "info", timeout=TIMEOUT_SCAN))


def cloud_set_folder(root: Path, path: str) -> dict[str, Any]:
    return _dict(run(root, "cloud", "folder", path, timeout=TIMEOUT_SCAN))


def cloud_set_webdav(root: Path, url: str, user: str, password: str,
                     folder: str = "Ludonimbus") -> dict[str, Any]:
    args = ["cloud", "webdav", url, "--user", user, "--password", password]
    if folder.strip():
        args += ["--folder", folder.strip()]
    return _dict(run(root, *args, timeout=TIMEOUT_SCAN))


def cloud_set_s3(root: Path, endpoint: str, bucket: str, access_key: str,
                 secret_key: str, region: str = "", prefix: str = "Ludonimbus",
                 path_style: bool = False) -> dict[str, Any]:
    args = ["cloud", "s3", endpoint, "--bucket", bucket,
            "--access-key", access_key, "--secret-key", secret_key]
    if region.strip():
        args += ["--region", region.strip()]
    if prefix.strip():
        args += ["--prefix", prefix.strip()]
    if path_style:
        args.append("--path-style")
    return _dict(run(root, *args, timeout=TIMEOUT_SCAN))


def cloud_disconnect(root: Path) -> dict[str, Any]:
    return _dict(run(root, "cloud", "disconnect"))


# ---------------------------------------------------------------- 展示辅助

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


def cloud_detail(config: Any) -> str:
    """`cloud.config` 里的地址/账户，给界面显示一行。"""
    if not isinstance(config, dict):
        return ""
    kind = str(config.get("kind") or "none")
    if kind == "localFolder":
        return str(config.get("path") or "")
    if kind == "webDav":
        return str(config.get("url") or "")
    if kind == "s3":
        bucket = str(config.get("bucket") or "")
        endpoint = str(config.get("endpoint") or "")
        return f"{bucket} @ {endpoint}".strip(" @")
    if kind == "googleDrive":
        return str(config.get("account") or config.get("folder") or "")
    if kind == "baiduPan":
        return str(config.get("account") or "百度网盘")
    if kind == "quark":
        return str(config.get("folder") or "夸克网盘")
    return ""


def chip_for(game: dict[str, Any]) -> tuple[str, str]:
    """一行游戏的状态：(文案, 语义)。语义给页面选颜色。"""
    if game.get("conflict"):
        return "有冲突", "warn"
    if str(game.get("error") or "").strip():
        return "出错", "bad"
    pending = int(game.get("pending") or 0)
    if pending > 0:
        return f"待上传 {pending}", "warn"
    if not game.get("autoSync", True):
        return "手动", "muted"
    if game.get("lastSyncAt"):
        return "已同步", "ok"
    return "未同步", "muted"


def parse_time(value: Any) -> float:
    """引擎给的是 RFC3339，换成时间戳给「3 分钟前」用。"""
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


def last_sync_text(value: Any, now: float | None = None) -> str:
    """ISO 时间或时间戳 → 「3 分钟前」。0 表示从没同步过。"""
    ts = parse_time(value) if isinstance(value, str) else float(value or 0)
    if not ts:
        return "从未同步"
    now = datetime.now().timestamp() if now is None else now
    delta = max(0.0, now - ts)
    if delta < 60:
        return "刚刚"
    if delta < 3600:
        return f"{int(delta // 60)} 分钟前"
    if delta < 86400:
        return f"{int(delta // 3600)} 小时前"
    if delta < 86400 * 30:
        return f"{int(delta // 86400)} 天前"
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M")


def _dict(value: Any) -> dict[str, Any]:
    return dict(value) if isinstance(value, dict) else {}
