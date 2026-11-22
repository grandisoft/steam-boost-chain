"""Steam 账号快速切换的本地实现。

等效于「Steam账户快速切换 V1.3」的做法：从 ``config/loginusers.vdf`` 读取
已记住的账号，切换时把目标账号设为 MostRecent / RememberPassword，写注册表
AutoLoginUser，再结束 Steam 进程并按选项参数重启。不读取也不保存密码。

头像直接取 Steam 本地缓存 ``config/avatarcache/<SteamID64>.png|jpg``，
离线也能显示；没有缓存时按名字画一张占位头像。
"""

from __future__ import annotations

import os
import re
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QFont, QPainter, QPixmap

ARG_KEYS = ("dev", "websocket", "multi")
_ARG_FLAGS = {"dev": "-dev", "websocket": "-websocket", "multi": "-multi"}
_BLOCK_RE = re.compile(r'("(\d{17})"\s*\{)(.*?)(\n\s*\})', re.DOTALL)


@dataclass
class SteamAccount:
    steamid: str
    account: str
    persona: str
    recent: bool = False
    remember: bool = False

    @property
    def label(self) -> str:
        return self.persona or self.account


class SwitchError(Exception):
    """切换所需的文件 / 注册表不可用。"""


def steam_dir(exe_path: str = "") -> Path:
    """由 steam.exe 路径推出 Steam 安装目录；没给就用已知路径探测。"""
    if exe_path:
        path = Path(exe_path)
        if path.is_file():
            return path.parent
        if path.is_dir():
            return path
    from . import steamops

    detected = steamops.detect_steam()
    if detected:
        return Path(detected).parent
    for candidate in (r"C:\Program Files (x86)\Steam", r"C:\Program Files\Steam"):
        if (Path(candidate) / "steam.exe").is_file():
            return Path(candidate)
    raise SwitchError("没有找到 Steam 安装目录，请在插件设置里手动指定 steam.exe 路径。")


def launch_args(settings: dict[str, Any] | None) -> list[str]:
    """按三个开关生成 Steam 启动参数，顺序固定便于核对。"""
    raw = (settings or {}).get("args") or {}
    if not isinstance(raw, dict):
        raw = {}
    return [_ARG_FLAGS[key] for key in ARG_KEYS if raw.get(key)]


# ------------------------------------------------------------ VDF 读取

def _tokens(text: str) -> Iterator[str]:
    i, n = 0, len(text)
    while i < n:
        ch = text[i]
        if ch.isspace():
            i += 1
            continue
        if text.startswith("//", i):
            end = text.find("\n", i)
            i = n if end < 0 else end + 1
            continue
        if ch == '"':
            i += 1
            parts: list[str] = []
            while i < n:
                if text[i] == "\\" and i + 1 < n:
                    parts.append(text[i + 1])
                    i += 2
                    continue
                if text[i] == '"':
                    i += 1
                    break
                parts.append(text[i])
                i += 1
            yield "".join(parts)
            continue
        if ch in "{}":
            yield ch
            i += 1
            continue
        end = i
        while end < n and not text[end].isspace() and text[end] not in '{}"':
            end += 1
        yield text[i:end]
        i = end


def _parse(tokens: list[str], index: int) -> tuple[dict[str, Any], int]:
    obj: dict[str, Any] = {}
    while index < len(tokens):
        if tokens[index] == "}":
            return obj, index + 1
        key = tokens[index]
        index += 1
        if index >= len(tokens):
            break
        if tokens[index] == "{":
            value, index = _parse(tokens, index + 1)
            obj[key] = value
        elif tokens[index] == "}":
            return obj, index + 1
        else:
            obj[key] = tokens[index]
            index += 1
    return obj, index


def parse_loginusers(path: Path) -> list[SteamAccount]:
    """读取已记住登录的账号；越近登录的排越前。"""
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        raise SwitchError(f"读取 {path.name} 失败：{exc}") from exc
    root, _ = _parse(list(_tokens(text)), 0)
    users = root.get("users") or {}
    if not isinstance(users, dict):
        raise SwitchError("loginusers.vdf 里没有 users 节点。")
    out: list[SteamAccount] = []
    for steamid, raw in users.items():
        if not isinstance(raw, dict) or not steamid.isdigit():
            continue
        account = str(raw.get("AccountName") or "").strip()
        if not account:
            continue
        out.append(SteamAccount(
            steamid=steamid,
            account=account,
            persona=str(raw.get("PersonaName") or "").strip(),
            recent=str(raw.get("MostRecent") or "0") == "1",
            remember=str(raw.get("RememberPassword") or "0") == "1",
        ))
    out.sort(key=lambda a: (not a.recent, -int(a.steamid) if a.steamid.isdigit() else 0))
    return out


def accounts(steam_path: str = "") -> list[SteamAccount]:
    return parse_loginusers(steam_dir(steam_path) / "config" / "loginusers.vdf")


# ------------------------------------------------------------ 切换

def _set_value(block: str, key: str, value: str) -> str:
    pattern = re.compile(r'("' + re.escape(key) + r'"\s+")[^"]*(")')
    if pattern.search(block):
        return pattern.sub(lambda m: m.group(1) + value + m.group(2), block, count=1)
    # 老文件缺字段时补一行，插在块结束前。
    return block.rstrip() + f'\n\t\t"{key}"\t\t"{value}"\n\t'


def prepare_account(steam_path: str, steamid: str) -> str:
    """改 loginusers.vdf + 注册表自动登录项；返回选中的账号名。

    只动 MostRecent / RememberPassword 与 AutoLoginUser，不保存任何密码。
    原文件先备份为 ``loginusers.vdf.bak``，方便回退。
    """
    base = steam_dir(steam_path)
    path = base / "config" / "loginusers.vdf"
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
        shutil.copy2(path, path.with_suffix(".vdf.bak"))
    except OSError as exc:
        raise SwitchError(f"读取 / 备份 loginusers.vdf 失败：{exc}") from exc

    found: list[str] = []

    def replace(match: re.Match[str]) -> str:
        sid = match.group(2)
        block = match.group(3)
        is_target = sid == steamid
        block = _set_value(block, "MostRecent", "1" if is_target else "0")
        if is_target:
            block = _set_value(block, "RememberPassword", "1")
            pattern = re.compile(r'"AccountName"\s+"([^"]+)"')
            hit = pattern.search(block)
            if hit:
                found.append(hit.group(1))
        return match.group(1) + block + match.group(4)

    updated = _BLOCK_RE.sub(replace, text)
    if not found:
        raise SwitchError("在 loginusers.vdf 里找不到这个账号，先点「刷新」再试。")
    tmp = path.with_name("loginusers.vdf.tmp")
    tmp.write_text(updated, encoding="utf-8")
    tmp.replace(path)

    if os.name == "nt":
        try:
            import winreg

            with winreg.CreateKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam") as key:
                winreg.SetValueEx(key, "AutoLoginUser", 0, winreg.REG_SZ, found[0])
                winreg.SetValueEx(key, "RememberPassword", 0, winreg.REG_DWORD, 1)
        except OSError as exc:
            raise SwitchError(f"写自动登录注册表项失败：{exc}") from exc
    return found[0]


# ------------------------------------------------------------ 头像

def avatar_pixmap(steam_path: str, account: SteamAccount, size: int = 40) -> QPixmap:
    base = steam_dir(steam_path) if steam_path else None
    if base is not None:
        for suffix in (".png", ".jpg"):
            path = base / "config" / "avatarcache" / f"{account.steamid}{suffix}"
            if path.is_file():
                pix = QPixmap(str(path))
                if not pix.isNull():
                    return pix.scaled(size, size, Qt.KeepAspectRatioByExpanding,
                                      Qt.SmoothTransformation)
    pix = QPixmap(size, size)
    pix.fill(Qt.transparent)
    painter = QPainter(pix)
    painter.setRenderHint(QPainter.Antialiasing, True)
    hue = int(account.steamid[-3:]) % 360 if account.steamid.isdigit() else 200
    painter.setBrush(QColor.fromHsv(hue, 120, 100))
    painter.setPen(Qt.NoPen)
    painter.drawEllipse(0, 0, size, size)
    font = QFont("Microsoft YaHei UI")
    font.setPixelSize(max(11, size // 2))
    font.setBold(True)
    painter.setFont(font)
    painter.setPen(QColor("#ffffff"))
    painter.drawText(0, 0, size, size, Qt.AlignCenter, (account.label or "?")[:1].upper())
    painter.end()
    return pix
