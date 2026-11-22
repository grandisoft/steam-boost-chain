"""关于页面：版本信息、同作者推荐、赞助入口。"""

from __future__ import annotations

import platform

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices, QPixmap
from PySide6.QtWidgets import (
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QVBoxLayout,
    QWidget,
)

from . import icons, paths, utils
from .context import AppContext
from .widgets import Card, button, label

GITLAB_URL = "https://gitlab.com/wknet1988/steampatchlibrary"
PAYPAL_URL = "https://paypal.me/wknet1988"


def _open(url: str) -> None:
    QDesktopServices.openUrl(QUrl(url))


class AboutPage(QWidget):
    def __init__(self, ctx: AppContext, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.ctx = ctx

        root = QVBoxLayout(self)
        root.setContentsMargins(26, 22, 26, 22)
        root.setSpacing(14)

        hero = QHBoxLayout()
        hero.setSpacing(16)
        icon = QLabel()
        icon.setFixedSize(72, 72)
        icon.setPixmap(icons.app_pixmap(72))
        hero.addWidget(icon, 0, Qt.AlignTop)

        texts = QVBoxLayout()
        texts.setSpacing(4)
        texts.addWidget(label(paths.APP_NAME, "heroName"))
        texts.addWidget(label(f"版本 {paths.version_text()} · 让 Steam 网页走代理，游戏下载走直连", "pageSub"))
        texts.addWidget(label(
            "本程序与 Valve 无关，不含任何 Steam 客户端文件，仅在本机转发网络请求。", "muted", wrap=True))
        hero.addLayout(texts, 1)
        root.addLayout(hero)

        info = Card("运行信息")
        grid = QGridLayout()
        grid.setHorizontalSpacing(18)
        grid.setVerticalSpacing(8)
        self.values: dict[str, QLabel] = {}
        rows = (
            ("version", "版本"),
            ("platform", "运行平台"),
            ("listen", "本地代理监听"),
            ("uptime", "已运行"),
        )
        for index, (key, title) in enumerate(rows):
            grid.addWidget(label(title, "muted"), index // 2, (index % 2) * 2)
            value = QLabel("—")
            value.setObjectName("mono")
            self.values[key] = value
            grid.addWidget(value, index // 2, (index % 2) * 2 + 1)
        grid.setColumnStretch(1, 1)
        grid.setColumnStretch(3, 1)
        info.add_layout(grid)
        root.addWidget(info)

        recommend = Card("顺手推荐 · SteamPatchLibrary")
        row = QHBoxLayout()
        row.setSpacing(9)
        row.addWidget(label("SteamPatchLibrary", "cardTitle"))
        chip = QLabel("同作者")
        chip.setObjectName("chip")
        row.addWidget(chip)
        row.addStretch(1)
        open_btn = button("打开 GitLab", "ghost")
        open_btn.clicked.connect(lambda: _open(GITLAB_URL))
        row.addWidget(open_btn)
        recommend.add_layout(row)
        recommend.add(label(
            "Steam 游戏补丁下载与安装管理器：按 AppID 匹配清单、校验哈希、批量安装，"
            "与加速器互补——一个管网络，一个管补丁文件。", "muted", wrap=True))
        recommend.add(label(GITLAB_URL, "hint"))
        root.addWidget(recommend)

        sponsor = Card("赞助支持")
        sponsor.add(label("如果这个工具帮到了你，可以请作者喝杯咖啡。完全自愿，不影响任何功能。", "muted", wrap=True))
        qr_row = QHBoxLayout()
        qr_row.setSpacing(24)
        for name, caption in (("alipay.png", "支付宝"), ("wechat.png", "微信")):
            qr_row.addLayout(self._qr_block(name, caption))
        qr_row.addStretch(1)
        paypal = button("PayPal", "ghost")
        paypal.clicked.connect(lambda: _open(PAYPAL_URL))
        paypal_box = QVBoxLayout()
        paypal_box.addWidget(label("海外用户", "muted"))
        paypal_box.addWidget(paypal)
        paypal_box.addStretch(1)
        qr_row.addLayout(paypal_box)
        sponsor.add_layout(qr_row)
        root.addWidget(sponsor)
        root.addStretch(1)

        ctx.stateChanged.connect(self.refresh)

    def _qr_block(self, filename: str, caption: str) -> QVBoxLayout:
        box = QVBoxLayout()
        box.setSpacing(6)
        image = QLabel()
        image.setFixedSize(147, 147)
        path = paths.asset("sponsor", filename)
        pix = QPixmap(str(path)) if path.is_file() else QPixmap()
        if not pix.isNull():
            image.setStyleSheet("background:#ffffff;border-radius:9px;padding:9px;")
            image.setPixmap(pix.scaled(129, 129, Qt.KeepAspectRatio, Qt.FastTransformation))
        image.setAlignment(Qt.AlignCenter)
        box.addWidget(image)
        cap = QLabel(caption)
        cap.setObjectName("qrCaption")
        cap.setAlignment(Qt.AlignCenter)
        box.addWidget(cap)
        return box

    def refresh(self) -> None:
        self.values["version"].setText(paths.version_text())
        self.values["platform"].setText(
            f"{platform.system()} {platform.release()} · {platform.machine()}")
        self.values["listen"].setText(self.ctx.listen)
        self.values["uptime"].setText(utils.fmt_duration(self.ctx.uptime_ms()))
