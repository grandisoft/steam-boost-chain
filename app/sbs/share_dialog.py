"""分享码的两个弹窗：展示分享字符串 / 粘贴并导入。

交互参考 SteamPatchLibrary：只读文本框 + 「复制到剪贴板」；导入侧是粘贴框 +
「取消 / 导入」。窗口自带深色 QSS，不依赖主窗口样式继承。
"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QTextOption
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QTextEdit,
    QVBoxLayout,
)

SHARE_QSS = """
QDialog { background-color: #1b2838; }
QLabel#shareTitle { color: #ffffff; font-size: 17px; font-weight: 600; }
QLabel#shareHint { color: #c7d5e0; font-size: 12px; }
QLabel#shareStatus { color: #8f98a0; font-size: 11px; }
QTextEdit#shareText {
    background-color: #101822; border: 1px solid #2a3d50; border-radius: 3px;
    color: #9fb6c9; font-family: "Cascadia Mono", "Consolas", monospace;
    font-size: 11px; padding: 8px; selection-background-color: #1a9fff;
}
QPushButton#sharePrimary {
    background-color: qlineargradient(x1:0, y1:0, x2:0, y2:1,
        stop:0 #8bc53f, stop:1 #5c911c);
    color: #ffffff; font-size: 12px; font-weight: 600;
    border: none; border-radius: 3px; padding: 8px 22px;
}
QPushButton#sharePrimary:hover {
    background-color: qlineargradient(x1:0, y1:0, x2:0, y2:1,
        stop:0 #a4d95b, stop:1 #6ba323);
}
QPushButton#shareSecondary {
    background-color: #2a475e; color: #ffffff; border: 1px solid #3f6585;
    border-radius: 3px; padding: 8px 18px; font-size: 12px;
}
QPushButton#shareSecondary:hover { background-color: #3b6383; }
"""

SHARE_HINT = "可以把这段字符串用于分享；对方点插件页搜索框旁的「导入分享」粘贴即可。"
IMPORT_HINT = "把朋友分享的字符串粘贴到这里；同一游戏的域名会取并集，本机改过的名字、开关和备注不会变。"


def _text_box(parent: QDialog, read_only: bool) -> QTextEdit:
    box = QTextEdit(parent)
    box.setObjectName("shareText")
    box.setReadOnly(read_only)
    box.setWordWrapMode(QTextOption.WrapAnywhere)
    box.setMinimumHeight(150)
    return box


class ShareDialog(QDialog):
    """展示一份配置的分享字符串。"""

    def __init__(self, game_name: str, token: str, parent=None) -> None:
        super().__init__(parent)
        self.token = token
        self.setWindowTitle("分享配置")
        self.setWindowFlags(self.windowFlags() & ~Qt.WindowContextHelpButtonHint)
        self.setMinimumSize(520, 280)
        self.resize(580, 300)
        self.setStyleSheet(SHARE_QSS)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 18, 22, 16)
        layout.setSpacing(10)
        title = QLabel(f"📤  分享配置 · {game_name}", self)
        title.setObjectName("shareTitle")
        layout.addWidget(title)
        hint = QLabel(SHARE_HINT, self)
        hint.setObjectName("shareHint")
        layout.addWidget(hint)
        self.text_box = _text_box(self, read_only=True)
        self.text_box.setPlainText(token)
        layout.addWidget(self.text_box, 1)
        self.status = QLabel("", self)
        self.status.setObjectName("shareStatus")
        layout.addWidget(self.status)

        row = QHBoxLayout()
        row.setSpacing(10)
        row.addStretch(1)
        copy_btn = QPushButton("复制到剪贴板", self)
        copy_btn.setObjectName("sharePrimary")
        copy_btn.setCursor(Qt.PointingHandCursor)
        copy_btn.clicked.connect(self._copy)
        row.addWidget(copy_btn)
        close_btn = QPushButton("关闭", self)
        close_btn.setObjectName("shareSecondary")
        close_btn.clicked.connect(self.accept)
        row.addWidget(close_btn)
        layout.addLayout(row)
        copy_btn.setDefault(True)
        self.text_box.setFocus()
        self.text_box.selectAll()

    def _copy(self) -> None:
        QApplication.clipboard().setText(self.token)
        self.status.setText("已复制到剪贴板，发给朋友让他点「导入分享」粘贴。")


class ImportShareDialog(QDialog):
    """粘贴分享字符串；解码与写盘交给调用方。"""

    def __init__(self, parent=None, initial: str = "") -> None:
        super().__init__(parent)
        self.setWindowTitle("导入分享配置")
        self.setWindowFlags(self.windowFlags() & ~Qt.WindowContextHelpButtonHint)
        self.setMinimumSize(520, 280)
        self.resize(580, 300)
        self.setStyleSheet(SHARE_QSS)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 18, 22, 16)
        layout.setSpacing(10)
        title = QLabel("📥  导入分享配置", self)
        title.setObjectName("shareTitle")
        layout.addWidget(title)
        hint = QLabel(IMPORT_HINT, self)
        hint.setObjectName("shareHint")
        hint.setWordWrap(True)
        layout.addWidget(hint)
        self.text_box = _text_box(self, read_only=False)
        if initial:
            self.text_box.setPlainText(initial)
        layout.addWidget(self.text_box, 1)
        self.status = QLabel("", self)
        self.status.setObjectName("shareStatus")
        layout.addWidget(self.status)

        row = QHBoxLayout()
        row.setSpacing(10)
        row.addStretch(1)
        cancel_btn = QPushButton("取消", self)
        cancel_btn.setObjectName("shareSecondary")
        cancel_btn.clicked.connect(self.reject)
        row.addWidget(cancel_btn)
        import_btn = QPushButton("导入", self)
        import_btn.setObjectName("sharePrimary")
        import_btn.setCursor(Qt.PointingHandCursor)
        import_btn.clicked.connect(self._accept)
        row.addWidget(import_btn)
        layout.addLayout(row)
        import_btn.setDefault(True)
        self.text_box.setFocus()

    def text(self) -> str:
        return self.text_box.toPlainText()

    def set_status(self, message: str) -> None:
        self.status.setText(message)

    def _accept(self) -> None:
        if not self.text().strip():
            self.set_status("请先粘贴以 SBC1. 开头的分享字符串。")
            return
        self.accept()
