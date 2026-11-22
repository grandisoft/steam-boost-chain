"""路径、版本与运行时定位。

源码运行与 PyInstaller 打包运行共用同一套入口：打包后 exe 所在目录就是
"应用根目录"，配置、日志、核心程序都放在它旁边，保持便携版形态。
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

APP_NAME = "Steam Boost Chain"
# 主版本号保持 1.0.0：还在开发期，功能与插件模型随时会动，先用 alpha 序号区分
# 每一次出包（build.sh 每次构建前自动 +1，可用 SBC_ALPHA=<n> 指定重出同一版）。
APP_VERSION = "1.0.0"
APP_ALPHA = 25
APP_CHANNEL = "alpha"
APP_ID = "SteamBoostChain"

CORE_NAME = "steam-boost-chain-core"


def _frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def app_root() -> Path:
    """配置、日志、核心程序所在目录（可用 SBC_ROOT 覆盖，便于源码调试）。"""
    override = os.environ.get("SBC_ROOT")
    if override:
        return Path(override).expanduser().resolve()
    if _frozen():
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[2]


def resource_root() -> Path:
    """只读资源根目录：打包后在 _internal（onefile 则在临时解包目录）。

    源码运行时固定用代码所在目录，不受 SBC_ROOT 影响——SBC_ROOT 只该改变
    配置/日志/核心的位置，否则调试时图标、二维码这些资源会一起"消失"。
    """
    base = getattr(sys, "_MEIPASS", None)
    if base:
        return Path(base)
    if _frozen():
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[2]


def asset(*parts: str) -> Path:
    return resource_root().joinpath("assets", *parts)


def clean_update_backups() -> int:
    """删掉覆盖安装时留下的 `*.old`（旧文件被运行中的进程占用，只能改名）。

    每次更新都可能在程序目录里留一堆 `.old`：改名能成功，删除要等旧进程退出。
    启动时扫一遍，能删就删、删不掉跳过——这样用户目录不会越用越乱。
    """
    if not _frozen():
        return 0
    removed = 0
    base = Path(sys.executable).resolve().parent
    for folder, _dirs, files in os.walk(base):
        for name in files:
            if not name.endswith(".old"):
                continue
            try:
                os.unlink(os.path.join(folder, name))
                removed += 1
            except OSError:
                pass
    return removed


def config_path() -> Path:
    return app_root() / "config.json"


def core_path() -> Path:
    name = CORE_NAME + (".exe" if os.name == "nt" else "")
    return app_root() / name


def logs_dir() -> Path:
    return app_root() / "logs"


def version_full() -> str:
    """不带前缀的完整版本：1.0.0-alpha-3。"""
    return f"{APP_VERSION}-{APP_CHANNEL}-{APP_ALPHA}"


def version_text() -> str:
    return "v" + version_full()
