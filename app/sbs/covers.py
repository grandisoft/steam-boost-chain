"""游戏封面：优先用用户放的图，没有就按名字画一张占位封面。

封面只是卡片上的视觉标识，不参与任何路由判断。放一张 16:9 图片到
``<程序目录>/covers/<插件 id>.jpg``（也支持 png/webp）即可覆盖内置占位图；
内置鸣潮封面来自 Steam 商店的 library_hero 图，随程序一起打包。
"""

from __future__ import annotations

import hashlib
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QFont, QLinearGradient, QPainter, QPainterPath, QPixmap

from . import paths

_CACHE: dict[tuple[str, int, int], QPixmap] = {}
_SUFFIXES = (".jpg", ".jpeg", ".png", ".webp")


def _source(pid: str) -> Path | None:
    safe = "".join(c for c in (pid or "").lower() if c.isalnum() or c in "-_")
    if not safe:
        return None
    bases = (paths.app_root() / "covers", paths.resource_root() / "assets" / "covers")
    for base in bases:
        for suffix in _SUFFIXES:
            path = base / f"{safe}{suffix}"
            if path.is_file():
                return path
    return None


def _placeholder(pid: str, name: str, width: int, height: int) -> QPixmap:
    """按 id 取一组稳定的渐变色，再写上游戏名的首字，免得每张卡都一个样。"""
    pix = QPixmap(width, height)
    pix.fill(Qt.transparent)
    digest = hashlib.sha1((pid or name or "game").encode("utf-8")).digest()
    hue = (digest[0] * 360) // 256
    first = QColor.fromHsv(hue, 130, 105)
    second = QColor.fromHsv((hue + 40) % 360, 150, 62)

    painter = QPainter(pix)
    painter.setRenderHint(QPainter.Antialiasing, True)
    clip = QPainterPath()
    clip.addRoundedRect(0, 0, width, height, 6, 6)
    painter.setClipPath(clip)
    gradient = QLinearGradient(0, 0, width, height)
    gradient.setColorAt(0, second)
    gradient.setColorAt(1, first)
    painter.fillRect(0, 0, width, height, gradient)
    # 一点斜纹，占位图不至于像纯色块。
    painter.setPen(QColor(255, 255, 255, 18))
    for offset in range(-height, width + height, 22):
        painter.drawLine(offset, height, offset + height, 0)
    text = (name or pid or "?").strip()[:1].upper()
    font = QFont("Microsoft YaHei UI")
    font.setPixelSize(int(height * 0.5))
    font.setBold(True)
    painter.setFont(font)
    painter.setPen(QColor(255, 255, 255, 220))
    painter.drawText(0, 0, width, height, Qt.AlignCenter, text)
    painter.setPen(QColor(255, 255, 255, 150))
    small = QFont("Microsoft YaHei UI")
    small.setPixelSize(max(9, height // 9))
    painter.setFont(small)
    painter.drawText(6, height - 4, width - 12, 16, Qt.AlignLeft | Qt.AlignBottom, name[:22])
    painter.end()
    return pix


def cover_pixmap(pid: str, name: str, width: int = 180, height: int = 102) -> QPixmap:
    """取一张缩放到 16:9 的封面；结果按 (id, 尺寸) 缓存。"""
    key = (pid or name, width, height)
    cached = _CACHE.get(key)
    if cached is not None:
        return cached
    path = _source(pid)
    pix = QPixmap(str(path)) if path is not None else QPixmap()
    if pix.isNull():
        pix = _placeholder(pid, name, width, height)
    else:
        pix = pix.scaled(width, height, Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation)
        # 居中裁掉多出来的边，保证卡片里的封面尺寸一致。
        if pix.width() > width or pix.height() > height:
            left = (pix.width() - width) // 2
            top = (pix.height() - height) // 2
            pix = pix.copy(left, top, width, height)
    _CACHE[key] = pix
    return pix


def clear_cache() -> None:
    _CACHE.clear()
