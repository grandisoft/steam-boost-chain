"""「快速切换」插件页：列出 Steam 已记住的账号，带头像切换登录。"""

from __future__ import annotations

import copy
from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from . import plugin_kinds, steam_switch, steamops
from .context import AppContext
from .widgets import Card, Chip, button, label


class QuickSwitchPage(QWidget):
    def __init__(self, ctx: AppContext, plugin: dict[str, Any],
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.ctx = ctx
        self.plugin = plugin
        self.pid = str(plugin.get("id") or "quick-switch")
        settings = plugin.get("settings") if isinstance(plugin.get("settings"), dict) else {}
        self._settings: dict[str, Any] = copy.deepcopy(settings or {})

        root = QVBoxLayout(self)
        root.setContentsMargins(26, 22, 26, 22)
        root.setSpacing(14)
        head = QVBoxLayout()
        head.setSpacing(3)
        head.addWidget(label("快速切换", "pageTitle"))
        head.addWidget(label(plugin_kinds.note(plugin_kinds.SWITCHER), "pageSub", wrap=True))
        root.addLayout(head)

        # 设置卡
        setting_card = Card("启动设置")
        path_row = QHBoxLayout()
        path_row.setSpacing(8)
        path_row.addWidget(label("steam.exe", "muted"))
        self.path_edit = QLineEdit(str(self._settings.get("steamPath") or ""))
        self.path_edit.setPlaceholderText("留空自动从注册表 / 常见路径检测")
        path_row.addWidget(self.path_edit, 1)
        browse = button("浏览…", "ghost")
        browse.clicked.connect(self._browse)
        path_row.addWidget(browse)
        setting_card.add_layout(path_row)

        arg_row = QHBoxLayout()
        arg_row.setSpacing(14)
        arg_row.addWidget(label("打开 Steam 时附加参数", "muted"))
        raw_args = self._settings.get("args") or {}
        if not isinstance(raw_args, dict):
            raw_args = {}
        self.arg_boxes: dict[str, QCheckBox] = {}
        for key, text in (
            ("dev", "开发者模式（-dev）"),
            ("websocket", "WebSocket（-websocket）"),
            ("multi", "多实例（-multi）"),
        ):
            box = QCheckBox(text)
            box.setChecked(bool(raw_args.get(key)))
            box.setCursor(Qt.PointingHandCursor)
            self.arg_boxes[key] = box
            arg_row.addWidget(box)
        arg_row.addStretch(1)
        setting_card.add_layout(arg_row)

        save_row = QHBoxLayout()
        save_row.setSpacing(10)
        save = button("保存设置", "primary")
        save.clicked.connect(self._save_settings)
        save_row.addWidget(save)
        self.setting_status = label("参数会在切换后启动 Steam 时自动加上。", "muted")
        save_row.addWidget(self.setting_status, 1)
        setting_card.add_layout(save_row)
        root.addWidget(setting_card)

        # 账号卡
        account_card = Card("已记住的账号")
        bar = QHBoxLayout()
        bar.setSpacing(9)
        refresh = button("刷新账号列表", "ghost")
        refresh.clicked.connect(self.reload)
        bar.addWidget(refresh)
        self.count_label = label("—", "muted")
        bar.addWidget(self.count_label, 1)
        account_card.add_layout(bar)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        self.accounts_box = QWidget()
        self.accounts_layout = QVBoxLayout(self.accounts_box)
        self.accounts_layout.setContentsMargins(0, 0, 0, 0)
        self.accounts_layout.setSpacing(8)
        scroll.setWidget(self.accounts_box)
        scroll.setMinimumHeight(220)
        account_card.add(scroll)
        root.addWidget(account_card, 1)

        self.reload()

    # ------------------------------------------------------------------
    def _browse(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "选择 steam.exe", "", "Steam 客户端 (steam.exe);;所有文件 (*.*)")
        if path:
            self.path_edit.setText(path)

    def _collect_settings(self) -> dict[str, Any]:
        data = dict(self._settings)
        data["steamPath"] = self.path_edit.text().strip()
        data["args"] = {key: box.isChecked() for key, box in self.arg_boxes.items()}
        return data

    def _save_settings(self) -> bool:
        self._settings = self._collect_settings()
        games = copy.deepcopy(self.ctx.config.get("games") or [])
        target = next((g for g in games if str(g.get("id")) == self.pid), None)
        if target is None:
            self.setting_status.setText("插件文件不在配置里，点「重新扫描」后再保存。")
            return False
        target["settings"] = self._settings
        self.ctx.save_patch({"games": games})
        self.plugin["settings"] = self._settings
        self.setting_status.setText("设置已写入插件文件。")
        return True

    def reload(self) -> None:
        while self.accounts_layout.count():
            item = self.accounts_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()
        path = self.path_edit.text().strip()
        try:
            found = steam_switch.accounts(path)
        except steam_switch.SwitchError as exc:
            self.count_label.setText(str(exc))
            return
        self.count_label.setText(
            f"找到 {len(found)} 个账号，点「切换」会重启 Steam 并自动登录。"
            if found else "没有找到已记住的账号：先在 Steam 里登录一次并勾选「记住密码」。")
        for account in found:
            self.accounts_layout.addWidget(self._account_row(account))

    def _account_row(self, account: steam_switch.SteamAccount) -> QWidget:
        row = QFrame()
        row.setObjectName("featRow")
        layout = QHBoxLayout(row)
        layout.setContentsMargins(10, 8, 10, 8)
        layout.setSpacing(10)
        avatar = QLabel()
        avatar.setPixmap(steam_switch.avatar_pixmap(
            self.path_edit.text().strip(), account, 40))
        avatar.setFixedSize(40, 40)
        avatar.setToolTip(f"SteamID64: {account.steamid}")
        layout.addWidget(avatar)

        names = QVBoxLayout()
        names.setSpacing(2)
        title = QLabel(account.label)
        title.setObjectName("featName")
        names.addWidget(title)
        sub = QHBoxLayout()
        sub.setSpacing(6)
        sub.addWidget(label(account.account, "muted"))
        if account.recent:
            sub.addWidget(Chip("当前"))
        if not account.remember:
            sub.addWidget(Chip("未记住密码"))
        sub.addStretch(1)
        names.addLayout(sub)
        layout.addLayout(names, 1)

        switch_btn = button("切换", "primary")
        switch_btn.clicked.connect(lambda _checked=False, a=account: self._switch(a))
        layout.addWidget(switch_btn)
        return row

    def _switch(self, account: steam_switch.SteamAccount) -> None:
        path = self.path_edit.text().strip() or steamops.detect_steam()
        if not path:
            QMessageBox.warning(self, "无法切换", "没有找到 steam.exe，请先在上面指定路径。")
            return
        try:
            # 先改登录标记，再关 Steam，最后带参数启动，避免被 Steam 退出时回写覆盖。
            steam_switch.prepare_account(path, account.steamid)
            self._save_settings()
            self.ctx.stop_steam()
            self.ctx.start_steam_with_args(steam_switch.launch_args(self._settings), path)
        except (steam_switch.SwitchError, RuntimeError, OSError) as exc:
            QMessageBox.warning(self, "切换失败", str(exc))
            return
        self.ctx.toast.emit(f"已切换到「{account.label}」，Steam 正在启动", False)
        self.reload()
