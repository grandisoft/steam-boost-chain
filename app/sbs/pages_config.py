"""代理设置与规则管理页面。"""

from __future__ import annotations

import json
from typing import Any

from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from .context import AppContext
from .widgets import Card, button, label


class SettingsPage(QWidget):
    def __init__(self, ctx: AppContext, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.ctx = ctx

        root = QVBoxLayout(self)
        root.setContentsMargins(26, 22, 26, 22)
        root.setSpacing(14)

        head = QVBoxLayout()
        head.setSpacing(3)
        head.addWidget(label("代理设置", "pageTitle"))
        head.addWidget(label("修改后点「保存」立即生效，并写回 config.json", "pageSub"))
        root.addLayout(head)

        upstream = Card("上游代理")
        self.upstream_on = QCheckBox("启用上游代理")
        upstream.add(self.upstream_on)

        grid = QGridLayout()
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(10)
        self.proto = QComboBox()
        for item in ("http", "https", "socks5", "socks5h"):
            self.proto.addItem(item)
        self.proto.setFixedWidth(120)
        self.host = QLineEdit()
        self.host.setPlaceholderText("127.0.0.1 或域名")
        self.port = QSpinBox()
        self.port.setRange(0, 65535)
        self.port.setFixedWidth(110)
        grid.addWidget(label("协议", "muted"), 0, 0)
        grid.addWidget(self.proto, 0, 1)
        grid.addWidget(label("地址", "muted"), 0, 2)
        grid.addWidget(self.host, 0, 3)
        grid.addWidget(label("端口", "muted"), 0, 4)
        grid.addWidget(self.port, 0, 5)
        grid.setColumnStretch(3, 1)
        upstream.add_layout(grid)
        upstream.add(label("不勾选时全部直连；下载与内容 CDN 始终直连，不受此处影响。", "muted", wrap=True))
        self.upstream_box = upstream
        root.addWidget(upstream)

        behavior = Card("运行行为")
        grid2 = QGridLayout()
        grid2.setHorizontalSpacing(10)
        grid2.setVerticalSpacing(10)

        self.mode = QComboBox()
        for text, value in (("自动（有路径规则时解密）", "auto"), ("隧道（不解密）", "tunnel"), ("MITM（解密 HTTPS）", "mitm")):
            self.mode.addItem(text, value)
        self.default_action = QComboBox()
        for text, value in (("直连", "direct"), ("走代理", "proxy"), ("拦截", "block")):
            self.default_action.addItem(text, value)
        self.close_action = QComboBox()
        self.close_action.addItem("退出程序", "exit")
        self.close_action.addItem("最小化到托盘", "tray")
        self.tray = QCheckBox("常驻系统托盘")
        self.autostart = QCheckBox("开机自动启动")

        grid2.addWidget(label("监听模式", "muted"), 0, 0)
        grid2.addWidget(self.mode, 0, 1)
        grid2.addWidget(label("未知域名", "muted"), 0, 2)
        grid2.addWidget(self.default_action, 0, 3)
        grid2.addWidget(label("关闭窗口时", "muted"), 1, 0)
        grid2.addWidget(self.close_action, 1, 1)
        grid2.addWidget(self.tray, 1, 2, 1, 2)
        grid2.addWidget(self.autostart, 2, 0, 1, 2)
        grid2.setColumnStretch(1, 1)
        grid2.setColumnStretch(3, 1)
        behavior.add_layout(grid2)

        listen_row = QHBoxLayout()
        listen_row.addWidget(label("本地代理监听", "muted"))
        self.listen_label = QLabel("—")
        self.listen_label.setObjectName("mono")
        listen_row.addWidget(self.listen_label)
        listen_row.addStretch(1)
        behavior.add_layout(listen_row)
        root.addWidget(behavior)

        actions = QHBoxLayout()
        self.save_btn = button("保存设置", "primary")
        self.hint = label("", "hint")
        actions.addWidget(self.save_btn)
        actions.addWidget(self.hint, 1)
        root.addLayout(actions)
        root.addStretch(1)

        self.save_btn.clicked.connect(self._save)
        self.upstream_on.toggled.connect(self._sync_upstream_state)
        ctx.configUpdated.connect(lambda _cfg: self.reload())

    def _sync_upstream_state(self) -> None:
        enabled = self.upstream_on.isChecked()
        for widget in (self.proto, self.host, self.port):
            widget.setEnabled(enabled)

    def reload(self) -> None:
        cfg = self.ctx.config or {}
        upstream = str(cfg.get("upstream") or "")
        self.upstream_on.setChecked(bool(upstream))
        self.proto.setCurrentText(str(cfg.get("proxyProtocol") or "socks5"))
        self.host.setText(str(cfg.get("proxyHost") or ""))
        self.port.setValue(int(cfg.get("proxyPort") or 0))
        self._sync_upstream_state()
        self.mode.setCurrentIndex(max(0, self.mode.findData(str(cfg.get("mode") or "auto"))))
        self.default_action.setCurrentIndex(
            max(0, self.default_action.findData(str(cfg.get("defaultAction") or "direct"))))
        self.close_action.setCurrentIndex(
            max(0, self.close_action.findData(str(cfg.get("closeAction") or "exit"))))
        self.tray.setChecked(bool(cfg.get("minimizeToTray")))
        self.autostart.setChecked(self.ctx.autostart_enabled())
        self.listen_label.setText(self.ctx.listen)

    def _save(self) -> None:
        enabled = self.upstream_on.isChecked()
        patch: dict[str, Any] = {
            "mode": self.mode.currentData(),
            "defaultAction": self.default_action.currentData(),
            "closeAction": self.close_action.currentData(),
            "minimizeToTray": self.tray.isChecked(),
            "autostart": self.autostart.isChecked(),
        }
        if enabled:
            patch["proxyProtocol"] = self.proto.currentText()
            patch["proxyHost"] = self.host.text().strip()
            patch["proxyPort"] = int(self.port.value())
        else:
            patch["proxyProtocol"] = "socks5"
            patch["proxyHost"] = ""
            patch["proxyPort"] = 0
        self.ctx.save_patch(patch, autostart_toggle=self.autostart.isChecked())
        self.hint.setText("已提交保存…")
        self.ctx.toast.emit("设置已保存", False)


class RulesPage(QWidget):
    def __init__(self, ctx: AppContext, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.ctx = ctx

        root = QVBoxLayout(self)
        root.setContentsMargins(26, 22, 26, 22)
        root.setSpacing(14)

        head = QVBoxLayout()
        head.setSpacing(3)
        head.addWidget(label("规则管理", "pageTitle"))
        head.addWidget(label("直接编辑路由规则 JSON 与绕过列表，保存后热更新，无需重启核心", "pageSub"))
        root.addLayout(head)

        card = Card("路由规则（按顺序匹配，命中即停）")
        self.rules_edit = QPlainTextEdit()
        self.rules_edit.setPlaceholderText('[{"name": "my-site", "action": "proxy", "hosts": ["*.example.com"]}]')
        card.add(self.rules_edit)
        card.add(label('字段：name 规则名、action 走 proxy/direct/block、hosts 域名（支持 *.x.com）、'
                       'ports 端口、paths 路径前缀（需 MITM 模式）。', "muted", wrap=True))
        root.addWidget(card, 3)

        bypass = Card("绕过列表（写入系统代理的 ProxyOverride 与 NO_PROXY）")
        self.bypass_edit = QLineEdit()
        self.bypass_edit.setPlaceholderText("localhost,127.0.0.1,*.steamcontent.com")
        bypass.add(self.bypass_edit)
        root.addWidget(bypass)

        actions = QHBoxLayout()
        self.save_btn = button("保存规则", "primary")
        self.reload_btn = button("重新载入", "ghost")
        self.hint = label("", "hint")
        actions.addWidget(self.save_btn)
        actions.addWidget(self.reload_btn)
        actions.addWidget(self.hint, 1)
        root.addLayout(actions)

        self.save_btn.clicked.connect(self._save)
        self.reload_btn.clicked.connect(self.reload)
        ctx.configUpdated.connect(lambda _cfg: self.reload())

    def reload(self) -> None:
        cfg = self.ctx.config or {}
        rules = cfg.get("rules") or []
        self.rules_edit.setPlainText(json.dumps(rules, ensure_ascii=False, indent=2))
        self.bypass_edit.setText(", ".join(str(x) for x in (cfg.get("bypass") or [])))
        self.bypass_edit.setCursorPosition(0)

    def _save(self) -> None:
        text = self.rules_edit.toPlainText().strip() or "[]"
        try:
            rules = json.loads(text)
        except ValueError as exc:
            self.hint.setText(f"JSON 解析失败：{exc}")
            return
        if not isinstance(rules, list):
            self.hint.setText("规则必须是数组，例如 [{...}]")
            return
        bypass = [x.strip() for x in self.bypass_edit.text().replace("\n", ",").split(",") if x.strip()]
        self.hint.setText("已提交保存…")
        self.ctx.save_patch({"rules": rules, "bypass": bypass})
        self.ctx.toast.emit("规则已保存并热更新", False)
