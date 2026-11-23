"""WinDivert 驱动：下载、解压、检测。

链式热点的流量接管靠 WinDivert 做用户态 NAT。它是 MIT 协议，但驱动文件不能
打包进发行版（体积 + 签名链问题），所以在用户第一次点「开启热点」时按需下载，
和 dnscrypt-proxy 的处理方式一致。
"""

from __future__ import annotations

import io
import os
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

# 2.2.2 是最后一个 2.x 稳定版：Recv/Send 的签名比 3.x 少一个长度参数，
# 核心那边按这个版本的 ABI 写的，别随手升到 3.x。
WINDIVERT_VERSION = "2.2.2"
WINDIVERT_URL = (
    "https://github.com/basil00/WinDivert/releases/download/"
    f"v{WINDIVERT_VERSION}/WinDivert-{WINDIVERT_VERSION}-A.zip"
)
WINDIVERT_PAGE = "https://github.com/basil00/WinDivert/releases"
FILES = ("WinDivert.dll", "WinDivert64.sys")

# 解压时只取这两个（包里还有示例程序和 32 位驱动）。
_WANTED = {
    "WinDivert.dll": "x64/WinDivert.dll",
    "WinDivert64.sys": "x64/WinDivert64.sys",
}


class DivertError(RuntimeError):
    pass


def divert_dir(root: Path) -> Path:
    return root / "windivert"


def is_ready(root: Path) -> bool:
    base = divert_dir(root)
    return all((base / name).is_file() for name in FILES)


def missing(root: Path) -> list[str]:
    base = divert_dir(root)
    return [name for name in FILES if not (base / name).is_file()]


def ensure(root: Path, timeout: float = 90.0) -> Path:
    """确保驱动到位，缺就下载。返回驱动目录。"""
    base = divert_dir(root)
    if is_ready(root):
        return base
    base.mkdir(parents=True, exist_ok=True)
    try:
        raw = _download(WINDIVERT_URL, timeout)
    except (urllib.error.URLError, OSError, TimeoutError) as exc:
        raise DivertError(
            f"下载 WinDivert 失败：{exc}。可以手动从 {WINDIVERT_PAGE} 下载 "
            f"WinDivert-{WINDIVERT_VERSION}-A.zip，把 x64 目录里的 "
            f"WinDivert.dll 与 WinDivert64.sys 放进 {base}") from exc
    _extract(raw, base)
    if not is_ready(root):
        raise DivertError(f"压缩包里没找到驱动文件，请手动把 {', '.join(FILES)} 放进 {base}")
    return base


def _download(url: str, timeout: float) -> bytes:
    req = urllib.request.Request(url, headers={
        "User-Agent": "SteamBoostChain/1.0 (+windivert-fetch)",
        "Accept": "application/octet-stream",
    })
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def _extract(raw: bytes, target: Path) -> None:
    with zipfile.ZipFile(io.BytesIO(raw)) as zf:
        names = set(zf.namelist())
        for name, candidate in _WANTED.items():
            member = candidate if candidate in names else _find_suffix(names, name)
            if member is None:
                continue
            with zf.open(member) as src, open(target / name, "wb") as dst:
                dst.write(src.read())


def _find_suffix(names: set[str], filename: str) -> str | None:
    """压缩包内部目录结构偶尔会变，按文件名兜底找一次。"""
    for name in names:
        if os.path.basename(name).lower() == filename.lower():
            return name
    return None
