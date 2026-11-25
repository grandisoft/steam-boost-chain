"""插件页：`plugins/` 目录里的每个 JSON 文件就是一个加速插件。

一款游戏 = 一个插件。加新游戏不用改代码：把 `<id>.json` 丢进插件目录，点
「重新扫描」就会出现在这里。插件文件的字段与内置插件一致（id / name / note /
enabled / features），内置的两份可直接复制当模板。

侧栏「插件」分组里，一个插件分类（kind）一个入口，本页只显示该分类的插件；
分类的中文名与说明集中在 `plugin_kinds.py`。
"""

from __future__ import annotations

import copy
import json
import threading
from pathlib import Path
from typing import Any

from PySide6.QtCore import QPoint, QSize, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QIntValidator
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QScrollArea,
    QSizePolicy,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from . import ai_assist, covers, plugin_kinds, plugin_share
from .context import AppContext
from .share_dialog import ImportShareDialog, ShareDialog
from .widgets import (
    Badge,
    Card,
    Chip,
    ClickableHeader,
    CollapseButton,
    CoverLabel,
    Divider,
    FeatRow,
    ModeSwitch,
    TrashButton,
    button,
    label,
    robot_icon,
    share_icon,
)


class PluginCard(Card):
    """一个插件：总开关 + 每个功能的开关 + 可编辑的域名清单。"""

    expandedChanged = Signal(object, bool)
    # 设置区自身的高度变了（展开/收起域名清单）；页面据此重新定位滚动位置，
    # 否则变矮的面板会停在原来的滚动偏移上，顶栏被裁到视口外。
    bodyChanged = Signal()

    def __init__(self, ctx: AppContext, game: dict[str, Any], parent: QWidget | None = None) -> None:
        super().__init__("", parent)
        self.ctx = ctx
        self.game = game
        self.rows: dict[str, FeatRow] = {}
        self.editors: dict[str, QPlainTextEdit] = {}

        # 收起态就是一张游戏卡：封面 + 名字 + 标签，点一下才展开设置。
        self.appid = ai_assist.steam_app_id(game.get("steamAppId"))
        name = str(game.get("name") or "")
        self.detail_name = name  # 展开后下方那一行面板的标题
        pid = str(game.get("id") or "")

        self.header = ClickableHeader()
        self.header.setObjectName("gameCardHeader")
        # 竖向矩形卡：上面整条封面，下面名字 / 标签 / 操作按钮。
        head = QVBoxLayout(self.header)
        head.setContentsMargins(0, 0, 0, 0)
        head.setSpacing(7)
        self.cover = CoverLabel(full=True)
        self.cover.setObjectName("gameCover")
        self.cover.setPixmap(covers.cover_pixmap(pid, name, 320, 180))
        self.cover.setToolTip(
            f"封面：把 16:9 图片放到 covers/{pid}.jpg 就能替换这张占位图")
        head.addWidget(self.cover)

        name_row = QHBoxLayout()
        name_row.setSpacing(7)
        name_row.addWidget(label(name, "gameName"), 1)

        # 分享按钮：只有游戏加速插件有（分路解析那种插件不需要跟人交换域名）。
        self.share_btn: QToolButton | None = None
        if plugin_kinds.kind_of(game) == plugin_kinds.GAME:
            self.share_btn = QToolButton()
            self.share_btn.setObjectName("shareBtn")
            self.share_btn.setIcon(share_icon(18))
            self.share_btn.setIconSize(QSize(18, 18))
            self.share_btn.setCursor(Qt.PointingHandCursor)
            self.share_btn.setToolTip("📤 分享这个游戏的配置（生成一行分享字符串）")
            self.share_btn.clicked.connect(self._share)
            name_row.addWidget(self.share_btn)

        self.collapse_btn = CollapseButton()
        self.collapse_btn.setChecked(False)  # 默认收起，列表一眼能扫完
        self.collapse_btn.setToolTip("在卡片下方展开 / 收起设置")
        name_row.addWidget(self.collapse_btn)
        # 垃圾桶只给 AI 生成的插件：内置插件删了也会被内置清单重新播种，只会让人困惑。
        self.trash: TrashButton | None = None
        if ai_assist.is_ai_plugin(game):
            self.trash = TrashButton()
            self.trash.setToolTip("删除这个 AI 生成的插件（从插件目录移除 JSON 文件）")
            self.trash.clicked.connect(self._delete)
            name_row.addWidget(self.trash)
        head.addLayout(name_row)

        badges = QHBoxLayout()
        badges.setSpacing(6)
        badges.addWidget(Chip("已启用" if game.get("enabled", True) else "已停用"))
        badges.addWidget(Badge(pid))
        badges.addWidget(Chip(plugin_kinds.title(plugin_kinds.kind_of(game))))
        if self.appid:
            self.steam_chip = Chip(f"Steam {self.appid}")
            self.steam_chip.setToolTip(
                f"Steam AppID {self.appid} · 展开卡片可以改，或直接用 Steam 启动")
            badges.addWidget(self.steam_chip)
        else:
            self.steam_chip = None
        source = str(game.get("source") or "")
        if source:
            badges.addWidget(Chip(f"插件 · {source}"))
        badges.addStretch(1)
        head.addLayout(badges)
        self.hint_label = label("点击封面或游戏名展开设置", "muted")
        head.addWidget(self.hint_label)
        self.header.clicked.connect(self._toggle_header)
        self.add(self.header)

        self.body_box = QWidget()
        body = QVBoxLayout(self.body_box)
        body.setContentsMargins(0, 10, 0, 0)
        body.setSpacing(10)
        self.switch = QCheckBox("启用这个插件")
        self.switch.setObjectName("pluginSwitch")
        self.switch.setChecked(bool(game.get("enabled", True)))
        self.switch.setCursor(Qt.PointingHandCursor)
        body.addWidget(self.switch)

        note = str(game.get("note") or "")
        if note:
            body.addWidget(label(note, "muted", wrap=True))

        # Steam 那一行：上架 Steam 的游戏才填 AppID，填了才有"用 Steam 启动"。
        # 只影响展示与启动方式，不参与路由——代理规则还是看下面的域名清单。
        steam_row = QHBoxLayout()
        steam_row.setSpacing(8)
        steam_row.addWidget(label("Steam AppID", "muted"))
        self.steam_edit = QLineEdit()
        self.steam_edit.setPlaceholderText("不上架 Steam 就留空")
        self.steam_edit.setFixedWidth(120)
        self.steam_edit.setValidator(QIntValidator(1, 9_999_999, self))
        if self.appid:
            self.steam_edit.setText(str(self.appid))
        steam_row.addWidget(self.steam_edit)
        self.steam_launch = button("在 Steam 中启动")
        self.steam_launch.setToolTip("调用 steam://rungameid/<AppID>；没装 Steam 会提示打不开")
        self.steam_launch.clicked.connect(self._launch_steam)
        steam_row.addWidget(self.steam_launch)
        self.steam_store = button("商店页")
        self.steam_store.setToolTip("打开 Steam 商店页，核对 AppID 是不是这款游戏")
        self.steam_store.clicked.connect(self._open_store)
        steam_row.addWidget(self.steam_store)
        steam_row.addWidget(label("留空 = 没有 Steam 版", "muted"))
        steam_row.addStretch(1)
        body.addLayout(steam_row)
        self.steam_edit.textChanged.connect(self._sync_steam)
        self._sync_steam(self.steam_edit.text())

        for feature in game.get("features") or []:
            fid = str(feature.get("id", ""))
            locked = str(feature.get("action", "proxy")) == "direct"
            row = FeatRow(
                str(feature.get("name", "")),
                len(feature.get("hosts") or []),
                locked=locked,
                checked=bool(feature.get("enabled")),
            )
            self.rows[fid] = row
            body.addWidget(row)

        self.toggle = button("", "ghost")
        self.toggle.setCheckable(True)
        total = sum(len(f.get("hosts") or []) for f in game.get("features") or [])
        self.toggle.setText(f"域名列表（{total}）")
        body.addWidget(self.toggle)

        self.host_box = QWidget()
        host_layout = QVBoxLayout(self.host_box)
        host_layout.setContentsMargins(0, 6, 0, 0)
        host_layout.setSpacing(6)
        for feature in game.get("features") or []:
            fid = str(feature.get("id", ""))
            host_layout.addWidget(label(
                f"{feature.get('name', '')} 域名（每行一个，支持 *.example.com）", "muted"))
            editor = QPlainTextEdit()
            editor.setPlainText("\n".join(str(h) for h in feature.get("hosts") or []))
            editor.setFixedHeight(96)
            self.editors[fid] = editor
            host_layout.addWidget(editor)
        self.host_box.hide()
        body.addWidget(self.host_box)
        self.toggle.toggled.connect(self.host_box.setVisible)
        self.toggle.toggled.connect(lambda _on: self.bodyChanged.emit())

        footer = QHBoxLayout()
        footer.setSpacing(10)
        self.save_btn = button("保存", "primary")
        self.save_btn.clicked.connect(self._save)
        footer.addWidget(self.save_btn)
        footer.addWidget(label("开关与域名改动都需保存（写回插件文件）", "muted"))
        footer.addStretch(1)
        body.addLayout(footer)

        # 设置区不放在卡片里：展开时由页面把它挂到卡片下方单独一行，卡片本身不动。
        self.detail_widget = self.body_box
        self.body_box.hide()
        self.collapse_btn.toggled.connect(self._toggle_body)

        self.switch.toggled.connect(self._sync_rows)
        self._sync_rows(self.switch.isChecked())

        ctx.eventsUpdated.connect(self._update_hits)

    def _toggle_header(self) -> None:
        """点封面 / 标题就切换设置区，和右上角箭头是同一个动作。"""
        self.collapse_btn.toggle()

    def _toggle_body(self, expanded: bool) -> None:
        # 卡片本身只改状态，设置区由页面放到下方单独一行（见 PluginsPage._on_card_expanded）。
        self.expandedChanged.emit(self, expanded)

    def set_expanded_look(self, on: bool) -> None:
        """展开时描边高亮，并提示设置区在下方。"""
        if self.property("expanded") != on:
            self.setProperty("expanded", on)
            self.style().unpolish(self)
            self.style().polish(self)
        self.hint_label.setText("设置已在下方展开" if on else "点击封面或游戏名展开设置")

    def _share(self) -> None:
        try:
            token = plugin_share.encode_game(self.game)
        except plugin_share.ShareError as exc:
            QMessageBox.warning(self, "分享失败", str(exc))
            return
        ShareDialog(str(self.game.get("name") or ""), token, self).exec()

    # ------------------------------------------------------------------
    def _sync_rows(self, on: bool) -> None:
        """插件关掉时，下面的功能开关跟着变灰，避免"勾了却没生效"。"""
        for row in self.rows.values():
            if row.locked:
                continue
            row.setEnabled(on)

    # ------------------------------------------------------------------
    def search_text(self) -> str:
        """搜索用的文本：名字、id、说明、Steam AppID、功能名与全部域名。"""
        parts = [str(self.game.get("name") or ""), str(self.game.get("id") or ""),
                 str(self.game.get("note") or "")]
        if self.appid:
            parts.append(f"steam {self.appid}")
        for feature in self.game.get("features") or []:
            parts.append(str(feature.get("name") or ""))
            parts.extend(str(h) for h in feature.get("hosts") or [])
        return "\n".join(parts).lower()

    def matches(self, query: str) -> bool:
        text = (query or "").strip().lower()
        return not text or text in self.search_text()

    def plugin_file(self) -> Path:
        """插件文件位置：优先用核心回填的 source 文件名，老数据退回 <id>.json。"""
        name = str(self.game.get("source") or "").strip()
        base = Path(self.ctx.plugins_dir)
        if name and "/" not in name and "\\" not in name:
            return base / name
        return base / f"{self.game.get('id')}.json"

    def _confirm_delete(self, path: Path) -> bool:
        name = str(self.game.get("name") or self.game.get("id") or "")
        box = QMessageBox(self)
        box.setWindowTitle("删除插件")
        box.setText(f"删除插件「{name}」？")
        box.setInformativeText(
            f"文件 {path.name} 会从插件目录移除，里面的开关与域名一起删掉。\n"
            "删除后无法撤销，需要重新生成或重新放回文件。")
        delete_btn = box.addButton("删除", QMessageBox.DestructiveRole)
        cancel_btn = box.addButton("取消", QMessageBox.RejectRole)
        box.setDefaultButton(cancel_btn)
        box.exec()
        return box.clickedButton() is delete_btn

    def _delete(self) -> None:
        path = self.plugin_file()
        if not path.exists():
            self.ctx.toast.emit(f"{path.name} 已经不在插件目录里了，正在刷新", True)
            self.ctx.rescan_plugins()
            return
        if not self._confirm_delete(path):
            return
        try:
            path.unlink()
        except OSError as exc:
            QMessageBox.warning(
                self, "删除失败",
                f"删不掉 {path.name}：{exc}\n文件可能被占用或没有权限。")
            return
        name = str(self.game.get("name") or self.game.get("id") or "")
        self.ctx.toast.emit(f"已删除插件「{name}」", False)
        # 文件没了，让核心重扫：列表里的卡片随之消失，config.json 也一起更新。
        self.ctx.rescan_plugins()

    def _sync_steam(self, text: str) -> None:
        """没填 AppID 时禁用启动 / 商店按钮：这两件事没有 AppID 做不了。"""
        has = ai_assist.steam_app_id(text) > 0
        self.steam_launch.setEnabled(has)
        self.steam_store.setEnabled(has)

    def _launch_steam(self) -> None:
        appid = ai_assist.steam_app_id(self.steam_edit.text())
        if not appid:
            self.ctx.toast.emit("先填 Steam AppID（或先在下面保存一次）", True)
            return
        if not QDesktopServices.openUrl(QUrl(f"steam://rungameid/{appid}")):
            self.ctx.toast.emit(
                "打不开 Steam：系统里没有注册 steam:// 协议，先确认 Steam 客户端已安装", True)

    def _open_store(self) -> None:
        appid = ai_assist.steam_app_id(self.steam_edit.text())
        if not appid:
            self.ctx.toast.emit("先填 Steam AppID", True)
            return
        QDesktopServices.openUrl(QUrl(f"https://store.steampowered.com/app/{appid}/"))

    def _save(self) -> None:
        gid = str(self.game.get("id", ""))
        games = copy.deepcopy(self.ctx.config.get("games") or [])
        target = next((g for g in games if str(g.get("id")) == gid), None)
        if target is None:
            return
        target["enabled"] = self.switch.isChecked()
        # Steam AppID：填了才写，清空就从文件里删掉（没有 Steam 版就不留字段）。
        appid = ai_assist.steam_app_id(self.steam_edit.text())
        if appid:
            target["steamAppId"] = appid
        else:
            target.pop("steamAppId", None)
        for feature in target.get("features") or []:
            fid = str(feature.get("id", ""))
            row = self.rows.get(fid)
            if row is not None and str(feature.get("action", "proxy")) != "direct":
                feature["enabled"] = row.is_checked()
            editor = self.editors.get(fid)
            if editor is not None:
                hosts = [x.strip() for x in editor.toPlainText().replace("\r", "").split("\n") if x.strip()]
                feature["hosts"] = hosts
        self.ctx.save_patch({"games": games})
        active = self.switch.isChecked() and any(
            f.get("enabled") and str(f.get("action", "proxy")) != "direct"
            for f in target.get("features") or [])
        self.ctx.toast.emit(
            f"插件已保存：{target.get('name')}" + ("" if active else "（未启用任何代理规则）"),
            False,
        )

    def _update_hits(self, _payload: object) -> None:
        gid = str(self.game.get("id", ""))
        counts: dict[str, int] = {}
        for event in self.ctx.events:
            rule = str(event.get("rule") or "")
            if rule.startswith(f"game:{gid}:"):
                key = rule.rsplit(":", 1)[-1]
                counts[key] = counts.get(key, 0) + 1
        for fid, row in self.rows.items():
            row.set_hits(counts.get(fid, 0))


class AIPluginCard(Card):
    """AI 生成插件：配置接口 → 填游戏名、勾加速方式 → 写出 plugins/<id>.json。


    网络请求全在后台线程，结果用信号回到界面线程；「刷新」重新读取 ai.json
    并让核心重扫插件目录，外部手改过的配置也能立刻反映到列表里。
    """

    probed = Signal(object)
    generated = Signal(object)
    expandedChanged = Signal(object, bool)
    # Easy / Pro 两个面板高度差很大，切换后要通知页面重新定位滚动位置。
    bodyChanged = Signal()

    def __init__(self, ctx: AppContext, parent: QWidget | None = None) -> None:
        super().__init__("", parent)
        self.ctx = ctx
        self.ai = ai_assist.AIPlanner(ctx)
        self._busy = False

        # 和游戏卡片一样：整条标题可点，默认收起，只留图标 + 名称 + 模式。
        self.header = ClickableHeader()
        self.header.setObjectName("gameCardHeader")
        head = QHBoxLayout(self.header)
        head.setContentsMargins(0, 0, 0, 0)
        head.setSpacing(9)
        robot = QLabel()
        robot.setObjectName("aiRobotIcon")
        robot.setPixmap(robot_icon(26))
        robot.setFixedSize(26, 26)
        head.addWidget(robot)
        self.title = label("AI生成插件", "cardTitle")
        self.detail_name = "AI生成插件"  # 展开后下方那一行面板的标题
        head.addWidget(self.title)
        head.addWidget(Chip("实验功能"))
        self.mode_switch = ModeSwitch((("easy", "Easy"), ("pro", "Pro")))
        self.mode_switch.setToolTip(
            "Easy：本机生成提示语 + 模板；Pro：直接调用配置好的 AI 接口")
        self.mode_switch.modeChanged.connect(self._switch_mode)
        head.addWidget(self.mode_switch)
        self.mode_note = label("", "muted")
        head.addWidget(self.mode_note)
        head.addStretch(1)
        self.refresh_btn = button("刷新")
        self.refresh_btn.setToolTip(
            "重新读取 ai.json 与插件目录：手改过配置或插件文件后点这里，不用重启程序")
        self.refresh_btn.clicked.connect(self.refresh)
        head.addWidget(self.refresh_btn)
        self.collapse_btn = CollapseButton()
        self.collapse_btn.setChecked(False)  # 与游戏卡片一致：默认收起
        self.collapse_btn.setToolTip("展开 / 收起 AI 设置面板")
        self.collapse_btn.toggled.connect(self._toggle_body)
        head.addWidget(self.collapse_btn)
        self.header.clicked.connect(self._toggle_header)
        self.add(self.header)

        self.body = QWidget()
        box = QVBoxLayout(self.body)
        box.setContentsMargins(0, 2, 0, 0)
        box.setSpacing(9)

        # 三种设置 / 生成方式分两个面板：Pro 调 API，Easy 只在本机拼模板与提示语。
        self.pro_box = QWidget()
        pro = QVBoxLayout(self.pro_box)
        pro.setContentsMargins(0, 0, 0, 0)
        pro.setSpacing(9)

        grid = QGridLayout()
        grid.setHorizontalSpacing(9)
        grid.setVerticalSpacing(8)

        self.preset_combo = QComboBox()
        for name, base, _model in ai_assist.PRESETS:
            self.preset_combo.addItem(name, base)
        self.preset_combo.setMinimumWidth(150)
        self.preset_combo.currentIndexChanged.connect(self._apply_preset)

        self.model_edit = QLineEdit()
        self.model_edit.setPlaceholderText("gpt-4o-mini")
        self.base_edit = QLineEdit()
        self.base_edit.setPlaceholderText("https://api.openai.com/v1")
        grid.addWidget(label("服务商", "muted"), 0, 0)
        grid.addWidget(self.preset_combo, 0, 1)
        grid.addWidget(label("模型", "muted"), 0, 2)
        grid.addWidget(self.model_edit, 0, 3)
        grid.addWidget(label("接口地址", "muted"), 0, 4)
        grid.addWidget(self.base_edit, 0, 5)
        grid.setColumnStretch(3, 1)
        grid.setColumnStretch(5, 2)

        self.key_edit = QLineEdit()
        self.key_edit.setEchoMode(QLineEdit.Password)
        self.key_edit.setPlaceholderText("sk-…（本地 Ollama 可留空）")
        self.show_key = QCheckBox("显示")
        self.show_key.setCursor(Qt.PointingHandCursor)
        self.show_key.toggled.connect(
            lambda on: self.key_edit.setEchoMode(
                QLineEdit.Normal if on else QLineEdit.Password))
        self.net_combo = QComboBox()
        for value, text in ai_assist.NET_MODES:
            self.net_combo.addItem(text, value)
        self.net_combo.setMinimumWidth(190)
        grid.addWidget(label("API Key", "muted"), 1, 0)
        key_row = QHBoxLayout()
        key_row.setSpacing(6)
        key_row.addWidget(self.key_edit, 1)
        key_row.addWidget(self.show_key)
        grid.addLayout(key_row, 1, 1, 1, 3)
        grid.addWidget(label("网络", "muted"), 1, 4)
        net_row = QHBoxLayout()
        net_row.setSpacing(6)
        net_row.addWidget(self.net_combo, 1)
        self.probe_btn = button("测试连接")
        self.probe_btn.setToolTip("GET /models：只验证地址与 Key，不消耗生成额度")
        self.probe_btn.clicked.connect(self._probe)
        net_row.addWidget(self.probe_btn)
        self.save_btn = button("保存接口")
        self.save_btn.clicked.connect(self._save_settings)
        net_row.addWidget(self.save_btn)
        grid.addLayout(net_row, 1, 5)
        pro.addLayout(grid)

        pro.addWidget(label(
            "支持任何 OpenAI 兼容接口。密钥以明文保存在程序目录的 ai.json（仅本机），"
            "换机器时不要连文件一起拷贝。", "muted", wrap=True))

        grid2 = QGridLayout()
        grid2.setHorizontalSpacing(9)
        grid2.setVerticalSpacing(8)
        self.game_edit = QLineEdit()
        self.game_edit.setPlaceholderText("例如：原神国际服 / 妮姬 日服")
        self.vendor_edit = QLineEdit()
        self.vendor_edit.setPlaceholderText("例如：HoYoverse / 可选，填了更准")
        grid2.addWidget(label("游戏名", "muted"), 0, 0)
        grid2.addWidget(self.game_edit, 0, 1)
        grid2.addWidget(label("厂商 / 服务器", "muted"), 0, 2)
        grid2.addWidget(self.vendor_edit, 0, 3)
        grid2.setColumnStretch(1, 2)
        grid2.setColumnStretch(3, 1)
        pro.addLayout(grid2)

        methods = QHBoxLayout()
        methods.setSpacing(14)
        methods.addWidget(label("加速方式", "muted"))
        self.method_boxes: dict[str, QCheckBox] = {}
        for method in ai_assist.METHODS:
            box_ = QCheckBox(method.name)
            box_.setChecked(method.checked)
            box_.setCursor(Qt.PointingHandCursor)
            box_.setToolTip(method.hint)
            self.method_boxes[method.id] = box_
            methods.addWidget(box_)
        # 互斥项（下载代理 / 下载直连）勾一个就取消同组其它项，避免同时进插件。
        for group in ai_assist.MUTEX_GROUPS:
            peers = [self.method_boxes[mid] for mid in group if mid in self.method_boxes]
            for box_ in peers:
                rest = [other for other in peers if other is not box_]
                box_.toggled.connect(
                    lambda checked, others=rest: self._clear_peers(checked, others))
        methods.addStretch(1)
        pro.addLayout(methods)

        action = QHBoxLayout()
        action.setSpacing(10)
        self.generate_btn = button("生成并写入插件", "primary")
        self.generate_btn.clicked.connect(self._generate)
        action.addWidget(self.generate_btn)
        action.addStretch(1)
        pro.addLayout(action)
        box.addWidget(self.pro_box)

        # -------------------------------------------------- Easy 模式
        self.easy_box = QWidget()
        easy = QVBoxLayout(self.easy_box)
        easy.setContentsMargins(0, 0, 0, 0)
        easy.setSpacing(8)
        easy.addWidget(label(
            "不用 API Key：填游戏名就按默认加速方式生成一份插件骨架和一段提示语。"
            "把提示语复制到任意在线 AI，再把它的 JSON 回复粘回「插件 JSON」框，点导入即可。",
            "muted", wrap=True))

        easy_grid = QGridLayout()
        easy_grid.setHorizontalSpacing(9)
        easy_grid.setVerticalSpacing(8)
        self.easy_game_edit = QLineEdit()
        self.easy_game_edit.setPlaceholderText("例如：原神国际服 / 妮姬 日服")
        self.easy_vendor_edit = QLineEdit()
        self.easy_vendor_edit.setPlaceholderText("例如：HoYoverse / 可选，填了更准")
        easy_grid.addWidget(label("游戏名", "muted"), 0, 0)
        easy_grid.addWidget(self.easy_game_edit, 0, 1)
        easy_grid.addWidget(label("厂商 / 服务器", "muted"), 0, 2)
        easy_grid.addWidget(self.easy_vendor_edit, 0, 3)
        easy_grid.setColumnStretch(1, 2)
        easy_grid.setColumnStretch(3, 1)
        easy.addLayout(easy_grid)

        self.easy_methods = label("", "muted", wrap=True)
        easy.addWidget(self.easy_methods)

        easy_bar = QHBoxLayout()
        easy_bar.setSpacing(9)
        self.regenerate_btn = button("重新生成模板")
        self.regenerate_btn.clicked.connect(self._easy_regenerate)
        easy_bar.addWidget(self.regenerate_btn)
        self.copy_prompt_btn = button("复制提示语")
        self.copy_prompt_btn.setToolTip("复制整段提示语，粘贴到在线 AI 的对话框")
        self.copy_prompt_btn.clicked.connect(self._copy_prompt)
        easy_bar.addWidget(self.copy_prompt_btn)
        easy_bar.addStretch(1)
        easy.addLayout(easy_bar)

        out_title = label("① 输出 · 提示语（灰底只读，复制给在线 AI）", "muted")
        out_title.setObjectName("aiOutputTitle")
        easy.addWidget(out_title)
        self.prompt_edit = QPlainTextEdit()
        self.prompt_edit.setObjectName("aiOutputBox")
        self.prompt_edit.setReadOnly(True)
        self.prompt_edit.setFixedHeight(150)
        easy.addWidget(self.prompt_edit)

        easy.addWidget(Divider())

        in_title = label("② 导入 · 插件 JSON（蓝框可编辑，粘贴在线 AI 的回复）", "muted")
        in_title.setObjectName("aiImportTitle")
        easy.addWidget(in_title)
        self.template_edit = QPlainTextEdit()
        self.template_edit.setObjectName("aiImportBox")
        self.template_edit.setPlaceholderText(
            "把在线 AI 返回的完整 JSON 粘贴到这里，再点「导入并写入插件」")
        self.template_edit.setFixedHeight(180)
        self.template_edit.setPlainText("{}")
        easy.addWidget(self.template_edit)

        # 导入动作紧贴导入框下方，免得在长提示语里找按钮。
        import_row = QHBoxLayout()
        import_row.setSpacing(9)
        self.import_btn = button("导入并写入插件", "primary")
        self.import_btn.clicked.connect(self._import_template)
        import_row.addWidget(self.import_btn)
        import_row.addWidget(label("导入后写回插件目录并自动重新扫描", "muted"))
        import_row.addStretch(1)
        easy.addLayout(import_row)
        box.addWidget(self.easy_box)

        # 状态、结果在两个模式之间共用。
        self.status = label(
            "填游戏名即可生成模板；Pro 模式需要配置 API 才能直接生成。",
            "hint", wrap=True)
        box.addWidget(self.status)

        self.result = QPlainTextEdit()
        self.result.setReadOnly(True)
        self.result.setFixedHeight(132)
        self.result.hide()
        box.addWidget(self.result)
        self.path_label = label("", "muted", wrap=True)
        box.addWidget(self.path_label)

        # 与游戏卡一致：设置面板由页面放到卡片下方单独一行。
        self.detail_widget = self.body
        self.body.hide()

        self.probed.connect(self._on_probed)
        self.generated.connect(self._on_generated)
        self._fill(self.ai.settings)

        # Easy：改名字自动重出模板 / 提示语；用户一旦动过 JSON 框就别覆盖他的粘贴。
        self._mode = "easy"          # 当前模式：easy / pro
        self._status_mode = "easy"   # 状态行那句话属于哪个模式
        self._easy_pasted = False
        self._easy_template = ""
        self._easy_game = ""
        self.easy_game_edit.textChanged.connect(self._easy_on_input)
        self.easy_vendor_edit.textChanged.connect(self._easy_on_input)
        self.template_edit.textChanged.connect(self._easy_mark_pasted)
        self._switch_mode("easy")

    # ------------------------------------------------------------------
    # 设置
    # ------------------------------------------------------------------
    def _apply_preset(self, index: int) -> None:
        if index < 0:
            return
        _name, base, model = ai_assist.PRESETS[index]
        if not base:  # 自定义：保留用户已经填好的内容
            return
        self.base_edit.setText(base)
        self.model_edit.setText(model)

    def _collect(self) -> dict[str, Any]:
        return {
            "baseUrl": self.base_edit.text().strip(),
            "apiKey": self.key_edit.text().strip(),
            "model": self.model_edit.text().strip(),
            "netMode": self.net_combo.currentData(),
            "timeout": int(self.ai.settings.get("timeout") or 90),
        }

    @staticmethod
    def _clear_peers(checked: bool, others: list[QCheckBox]) -> None:
        """互斥的加速方式：勾上一个就把同组其它项取消（取消时不做任何事）。"""
        if not checked:
            return
        for other in others:
            if other.isChecked():
                other.setChecked(False)

    def _fill(self, settings: dict[str, Any]) -> None:
        self.base_edit.setText(str(settings.get("baseUrl") or ""))
        self.key_edit.setText(str(settings.get("apiKey") or ""))
        self.model_edit.setText(str(settings.get("model") or ""))
        index = self.net_combo.findData(str(settings.get("netMode") or "auto"))
        self.net_combo.setCurrentIndex(index if index >= 0 else 0)
        base = ai_assist.normalize_base_url(str(settings.get("baseUrl") or ""))
        preset = len(ai_assist.PRESETS) - 1
        for i, (_name, url, _model) in enumerate(ai_assist.PRESETS):
            if url and ai_assist.normalize_base_url(url) == base:
                preset = i
                break
        self.preset_combo.blockSignals(True)
        self.preset_combo.setCurrentIndex(preset)
        self.preset_combo.blockSignals(False)

    # ------------------------------------------------------------------
    # Easy 模式：本机拼模板 + 提示语，粘贴导入
    # ------------------------------------------------------------------
    def _switch_mode(self, mode: str) -> None:
        easy = mode == "easy"
        self._mode = mode
        self.easy_box.setVisible(easy)
        self.pro_box.setVisible(not easy)
        self.mode_note.setText(
            "不用接口，复制提示语给在线 AI" if easy else "直接调用配置好的 OpenAI 兼容接口")
        if easy:
            # Easy 每次切回来都按当前游戏名重刷，状态行随之更新。
            self._easy_refresh()
        elif self._status_mode != "pro":
            # 从 Easy 切过来时状态行还写着"复制提示语 / 粘回 JSON 框"，
            # 但 Pro 面板里没有这两个框，换一句对得上的。
            self._set_status(
                "配好接口后填游戏名、勾加速方式，点「生成并写入插件」直接写进插件目录。")
        self.bodyChanged.emit()

    def _easy_on_input(self, _text: str = "") -> None:
        # 名字改了也保留用户粘贴的 JSON：提示语会更新，模板要手动「重新生成」才覆盖。
        self._easy_refresh()

    def _easy_regenerate(self) -> None:
        self._easy_pasted = False
        self._easy_refresh()

    def _easy_mark_pasted(self, _text: str = "") -> None:
        if self.template_edit.toPlainText() != self._easy_template:
            self._easy_pasted = True

    def _set_template(self, text: str) -> None:
        self.template_edit.blockSignals(True)
        self.template_edit.setPlainText(text)
        self.template_edit.blockSignals(False)

    def _easy_refresh(self) -> None:
        game = self.easy_game_edit.text().strip()
        methods = ai_assist.default_methods()
        self.easy_methods.setText(
            "默认加速方式：" + " / ".join(m.name for m in methods))
        if not game:
            self._easy_template = ""
            self.prompt_edit.setPlainText("")
            self._set_template("")
            self._easy_pasted = False
            self._set_status("填游戏名后会自动生成模板与提示语。")
            return
        vendor = self.easy_vendor_edit.text().strip()
        template = ai_assist.build_template(game, methods, vendor)
        prompt = ai_assist.build_easy_prompt(game, methods, vendor, template)
        text = json.dumps(template, ensure_ascii=False, indent=2)
        self._easy_game = game
        self._easy_template = text
        self.prompt_edit.setPlainText(prompt)
        if self._easy_pasted:
            self._set_status(
                "提示语已更新；JSON 框保留着你粘贴的内容，点「重新生成模板」可覆盖。")
        else:
            self._set_template(text)
            self._set_status(
                f"已生成「{game}」的模板与提示语：复制提示语给在线 AI，"
                "把回复粘回 JSON 框后点「导入并写入插件」。")

    def _copy_prompt(self) -> None:
        text = self.prompt_edit.toPlainText().strip()
        if not text:
            self._set_status("先填游戏名，提示语会自动生成", True)
            return
        QApplication.clipboard().setText(text)
        self._set_status(f"提示语已复制（{len(text)} 字），粘贴到在线 AI 对话框即可。")

    def _import_template(self) -> None:
        game = self.easy_game_edit.text().strip()
        if not game:
            self._set_status("先填游戏名，才知道要导入哪款游戏", True)
            return
        raw_text = self.template_edit.toPlainText().strip()
        if not raw_text:
            self._set_status("把在线 AI 的 JSON 回复粘贴到「插件 JSON」框再导入", True)
            return
        try:
            raw = ai_assist.parse_json_reply(raw_text)
            plugin, notes = ai_assist.normalize_plugin(
                raw, game, ai_assist.default_methods(), model="在线 AI（Easy）")
            result = {
                "plugin": plugin,
                "path": str(self.ai.plugin_path(plugin)),
                "summary": ai_assist.describe(plugin),
                "notes": notes,
            }
        except ai_assist.AIError as exc:
            self._set_status(str(exc), True)
            self.ctx.toast.emit(f"模板导入失败：{exc}", True)
            return
        # 复用 Pro 的落盘 / 覆盖确认 / 重新扫描流程。
        self.generated.emit({"ok": True, "result": result})

    def refresh(self) -> None:
        """重新读取 ai.json 与插件目录；外部改动后不用重启。"""
        self.ai.reload()
        self._fill(self.ai.settings)
        self._set_status("已重新读取 ai.json，正在刷新插件目录…")
        self.ctx.rescan_plugins()

    def _save_settings(self) -> None:
        try:
            self.ai.save(self._collect())
        except OSError as exc:
            self._set_status(f"保存接口设置失败：{exc}")
            return
        self._set_status("接口设置已保存到 ai.json")

    # ------------------------------------------------------------------
    # 生成
    # ------------------------------------------------------------------
    def _set_status(self, text: str, error: bool = False) -> None:
        self.status.setText(text)
        self._status_mode = getattr(self, "_mode", "")
        name = "badText" if error else "hint"
        if self.status.objectName() != name:
            self.status.setObjectName(name)
            self.status.style().unpolish(self.status)
            self.status.style().polish(self.status)

    def _start_busy(self, text: str) -> None:
        self._busy = True
        for widget in (self.generate_btn, self.probe_btn, self.save_btn, self.refresh_btn):
            widget.setEnabled(False)
        self._set_status(text)

    def _end_busy(self) -> None:
        self._busy = False
        for widget in (self.generate_btn, self.probe_btn, self.save_btn, self.refresh_btn):
            widget.setEnabled(True)

    def _probe(self) -> None:
        if self._busy:
            return
        settings = self._collect()
        if not settings["baseUrl"]:
            self._set_status("先填接口地址，例如 https://api.openai.com/v1", True)
            return
        try:
            self.ai.save(settings)
        except OSError as exc:
            self._set_status(f"保存接口设置失败：{exc}", True)
            return
        self._start_busy("正在连接接口…")

        def work() -> None:
            try:
                self.probed.emit({"ok": True, "models": self.ai.probe()})
            except ai_assist.AIError as exc:
                self.probed.emit({"ok": False, "error": str(exc)})
            except Exception as exc:  # noqa: BLE001
                self.probed.emit({"ok": False, "error": f"连接失败：{exc}"})

        threading.Thread(target=work, daemon=True).start()

    def _on_probed(self, payload: object) -> None:
        self._end_busy()
        data = dict(payload or {})
        if not data.get("ok"):
            self._set_status(str(data.get("error") or "连接失败"), True)
            return
        models = [str(m) for m in data.get("models") or []]
        if models:
            shown = "、".join(models[:8]) + ("…" if len(models) > 8 else "")
            self._set_status(f"连接成功，可用模型 {len(models)} 个：{shown}")
        else:
            self._set_status("连接成功（该接口没有返回模型列表，可直接生成）")

    def _generate(self) -> None:
        if self._busy:
            return
        game = self.game_edit.text().strip()
        if not game:
            self._set_status("先填游戏名，建议带上服务器：如「原神国际服」「妮姬 日服」", True)
            return
        method_ids = [mid for mid, box in self.method_boxes.items() if box.isChecked()]
        if not method_ids:
            self._set_status("至少勾选一种加速方式", True)
            return
        settings = self._collect()
        if not settings["baseUrl"]:
            self._set_status("先填接口地址，例如 https://api.openai.com/v1", True)
            return
        if not settings["model"]:
            self._set_status("先填模型名，例如 gpt-4o-mini / deepseek-chat", True)
            return
        try:
            self.ai.save(settings)
        except OSError as exc:
            self._set_status(f"保存接口设置失败：{exc}", True)
            return

        vendor = self.vendor_edit.text().strip()
        self._start_busy(
            f"正在请求 {settings['model']} 生成「{game}」的配置，最长等待 "
            f"{settings['timeout']} 秒…")

        def work() -> None:
            try:
                self.generated.emit({"ok": True, "result": self.ai.generate(
                    game, method_ids, vendor)})
            except ai_assist.AIError as exc:
                self.generated.emit({"ok": False, "error": str(exc)})
            except Exception as exc:  # noqa: BLE001
                self.generated.emit({"ok": False, "error": f"生成失败：{exc}"})

        threading.Thread(target=work, daemon=True).start()

    def _on_generated(self, payload: object) -> None:
        self._end_busy()
        data = dict(payload or {})
        if not data.get("ok"):
            message = str(data.get("error") or "生成失败")
            self._set_status(message, True)
            self.ctx.toast.emit(f"AI 生成失败：{message}", True)
            return

        result = dict(data.get("result") or {})
        plugin = dict(result.get("plugin") or {})
        target = Path(str(result.get("path") or ""))
        if target.exists() and not self._confirm_overwrite(target):
            self._set_status(f"已取消，原文件 {target.name} 未改动")
            self._show_result(result, target, written=False)
            return
        overwrite = target.exists()
        try:
            written = self.ai.write(plugin, overwrite=overwrite)
        except ai_assist.AIError as exc:
            self._set_status(str(exc), True)
            self.ctx.toast.emit(f"AI 生成的插件未能写入：{exc}", True)
            return

        self._show_result(result, written, written=True)
        hosts = sum(len(f.get("hosts") or []) for f in plugin.get("features") or [])
        self._set_status(
            f"已写入 {written.name}：{len(plugin.get('features') or [])} 项加速方式、"
            f"{hosts} 个域名，正在重新扫描插件目录。")
        self.ctx.toast.emit(f"已生成插件「{plugin.get('name')}」，共 {hosts} 个域名", False)
        # 核心重新扫描 → configUpdated → 本页 reload()，新插件卡片会出现在下面
        self.ctx.rescan_plugins()

    def _confirm_overwrite(self, path: Path) -> bool:
        builtin = False
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            builtin = isinstance(data, dict) and "catalog" in data
        except (OSError, ValueError):
            builtin = False
        box = QMessageBox(self)
        box.setWindowTitle("插件已存在")
        box.setText(f"{path.name} 已经存在，要覆盖它吗？\n\n{path}")
        box.setInformativeText(
            "这是内置插件：覆盖后内置清单的升级机制还会把自带的域名合并回来，"
            "建议换一个游戏名或 id。" if builtin else
            "覆盖会丢掉这个文件里手动改过的域名和开关。")
        overwrite_btn = box.addButton("覆盖", QMessageBox.AcceptRole)
        box.addButton("取消", QMessageBox.RejectRole)
        box.exec()
        return box.clickedButton() is overwrite_btn

    def _show_result(self, result: dict[str, Any], path: Path, written: bool) -> None:
        plugin = dict(result.get("plugin") or {})
        lines = [f"插件：{plugin.get('name')}（{plugin.get('id')}）"]
        lines.extend(f"  · {line}" for line in result.get("summary") or [])
        notes = list(result.get("notes") or [])
        if notes:
            lines.append("调整：")
            lines.extend(f"  · {note}" for note in notes)
        lines.append(("已写入：" if written else "未写入：") + str(path))
        self.result.setPlainText(
            "\n".join(lines) + "\n\n" + json.dumps(plugin, ensure_ascii=False, indent=2))
        self.result.show()
        self.path_label.setText(
            f"生成后可在插件列表里调开关与域名；手改过 {path.name} 后点「刷新」即可重新加载。")

    def _toggle_header(self) -> None:
        """点机器人图标 / 标题就切换设置面板，和游戏卡片一个逻辑。"""
        self.collapse_btn.toggle()

    def _toggle_body(self, expanded: bool) -> None:
        # CollapseButton 是 checked=展开（▾），图标由它自己的 sync 维护。
        # 面板本体由页面放到卡片下方，这里只广播状态。
        self.expandedChanged.emit(self, expanded)

    def set_expanded_look(self, on: bool) -> None:
        if self.property("expanded") != on:
            self.setProperty("expanded", on)
            self.style().unpolish(self)
            self.style().polish(self)


class PluginsPage(QWidget):
    def __init__(self, ctx: AppContext, kind: str = plugin_kinds.GAME,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.ctx = ctx
        self.kind = kind
        self._signature = ""
        self.cards: list[PluginCard] = []

        root = QVBoxLayout(self)
        root.setContentsMargins(26, 22, 26, 22)
        root.setSpacing(12)

        head = QVBoxLayout()
        head.setSpacing(3)
        head.addWidget(label(plugin_kinds.title(kind), "pageTitle"))
        head.addWidget(label(plugin_kinds.note(kind), "pageSub", wrap=True))
        root.addLayout(head)

        bar = QHBoxLayout()
        bar.setSpacing(9)
        self.open_btn = button("打开插件目录", "ghost")
        self.open_btn.clicked.connect(ctx.open_plugins_dir)
        self.rescan_btn = button("重新扫描", "ghost")
        self.rescan_btn.clicked.connect(ctx.rescan_plugins)
        bar.addWidget(self.open_btn)
        bar.addWidget(self.rescan_btn)
        self.dir_label = label("", "muted")
        bar.addWidget(self.dir_label)
        bar.addStretch(1)
        # 搜索框只过滤当前分类的卡片，不影响配置；输入即筛，清空恢复全部。
        self.search = QLineEdit()
        self.search.setPlaceholderText("搜索插件：名字 / id / 域名")
        self.search.setClearButtonEnabled(True)
        self.search.setFixedWidth(240)
        self.search.textChanged.connect(self._apply_filter)
        bar.addWidget(self.search)

        self.import_share_btn = QToolButton()
        self.import_share_btn.setObjectName("importShareBtn")
        self.import_share_btn.setIcon(share_icon(18, incoming=True))
        self.import_share_btn.setIconSize(QSize(18, 18))
        self.import_share_btn.setCursor(Qt.PointingHandCursor)
        self.import_share_btn.setToolTip("📥 导入分享配置（粘贴朋友发来的分享字符串）")
        self.import_share_btn.clicked.connect(self._import_share)
        bar.addWidget(self.import_share_btn)
        root.addLayout(bar)

        self._hint_base = "—"
        self.hint = label("—", "hint", wrap=True)
        root.addWidget(self.hint)

        self.scroll = QScrollArea()
        scroll = self.scroll
        scroll.setWidgetResizable(True)
        self.inner = QWidget()
        # 右栏双列：AI 生成插件卡片横跨两列，下面的插件卡按行两两排列。
        self.inner_layout = QGridLayout(self.inner)
        self.inner_layout.setContentsMargins(0, 0, 8, 0)
        self.inner_layout.setHorizontalSpacing(12)
        self.inner_layout.setVerticalSpacing(12)
        self.inner_layout.setColumnStretch(0, 1)
        self.inner_layout.setColumnStretch(1, 1)
        self.ai_card: AIPluginCard | None = None
        if kind == plugin_kinds.GAME:
            self.ai_card = AIPluginCard(ctx)
            self.ai_card.expandedChanged.connect(self._on_card_expanded)
            self.ai_card.bodyChanged.connect(
                lambda card=self.ai_card: self._on_card_body_changed(card))
        # 展开的设置面板单独占一行，放在对应卡片所在行的下方；卡片本身不改变大小。
        self._expanded_card: QWidget | None = None
        self.detail = QFrame(self.inner)
        self.detail.setObjectName("cardDetail")
        self.detail_layout = QVBoxLayout(self.detail)
        self.detail_layout.setContentsMargins(16, 12, 16, 14)
        self.detail_layout.setSpacing(8)
        # 面板顶栏：说明这块属于上面哪张卡，并提供「收起」。
        detail_head = QHBoxLayout()
        detail_head.setSpacing(10)
        self.detail_title = label("", "cardTitle")
        detail_head.addWidget(self.detail_title)
        detail_head.addWidget(label("在下方修改，改完记得保存", "muted"))
        detail_head.addStretch(1)
        self.detail_close = button("收起", "linkButton")
        self.detail_close.setCursor(Qt.PointingHandCursor)
        self.detail_close.clicked.connect(self._collapse_expanded)
        detail_head.addWidget(self.detail_close)
        self.detail_layout.addLayout(detail_head)
        self.detail.hide()
        # 末行空撑：不然 QGridLayout 会把多出来的高度平均分给每张卡片行。
        self.grid_spacer = QWidget(self.inner)
        self.grid_spacer.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Expanding)
        scroll.setWidget(self.inner)
        root.addWidget(scroll, 1)

        ctx.configUpdated.connect(lambda _cfg: self.reload())

    # ------------------------------------------------------------------
    def _import_share(self) -> None:
        dialog = ImportShareDialog(self)
        if dialog.exec() != QDialog.Accepted:
            return
        try:
            result = plugin_share.import_shared(dialog.text(), self.ctx.plugins_dir)
        except plugin_share.ShareError as exc:
            QMessageBox.warning(self, "导入失败", str(exc))
            return
        msg = (
            f"已导入 {len(result.plugins)} 份分享配置：新建 {result.created}、"
            f"合并 {result.merged}，新增域名 {result.hosts_added} 条。"
        )
        self.ctx.toast.emit(msg, False)
        # 文件已落盘，让核心重扫；列表会自动刷新出新卡片/新域名。
        self.ctx.rescan_plugins()

    def _plugins(self) -> list[dict[str, Any]]:
        # 隐藏插件（链式热点）不进列表：老配置里留着 JSON 也看不见。
        plugins = [p for p in plugin_kinds.visible(self.ctx.config.get("games") or [])
                   if plugin_kinds.kind_of(p) == self.kind]
        return list(plugins)

    def reload(self) -> None:
        plugins = self._plugins()
        signature = json.dumps(plugins, ensure_ascii=False, sort_keys=True)
        if signature == self._signature:
            self.dir_label.setText(str(self.ctx.plugins_dir))
            return
        self._signature = signature

        for card in self.cards:
            self._unbind_detail(card)
            card.setParent(None)
            card.deleteLater()
        self.cards.clear()
        # AI 卡片不重建，展开状态还在；把它的面板重新挂回下方那一行。
        self._expanded_card = self.ai_card \
            if self.ai_card is not None and self.ai_card.collapse_btn.isChecked() else None

        self.dir_label.setText(str(self.ctx.plugins_dir))
        if not plugins:
            extra = "也可以直接用上面的「AI 生成插件」按游戏名生成一份。" \
                if self.ai_card is not None else ""
            self._hint_base = (
                f"插件目录里还没有「{plugin_kinds.title(self.kind)}」类插件。"
                f"把一个 kind 为 {self.kind} 的 <id>.json 放进上面的目录，再点「重新扫描」。{extra}")
            self._apply_filter()
            return

        upstream = str(self.ctx.config.get("upstream") or "")
        enabled = sum(1 for p in plugins if p.get("enabled"))
        self._hint_base = (
            f"{len(plugins)} 个插件（启用 {enabled}）· 当前上游代理："
            f"{upstream or '未配置，请求会回退为直连'}")

        for plugin in plugins:
            card = PluginCard(self.ctx, plugin)
            card.expandedChanged.connect(self._on_card_expanded)
            card.bodyChanged.connect(
                lambda c=card: self._on_card_body_changed(c))
            self.cards.append(card)
        self._apply_filter()

    def _cards_all(self) -> list[QWidget]:
        """AI 卡片 + 所有插件卡，展开互斥与高亮都用它。"""
        cards: list[QWidget] = [self.ai_card] if self.ai_card is not None else []
        return cards + list(self.cards)

    def _unbind_detail(self, card: QWidget) -> None:
        """把设置面板从下方那一行摘下来，塞回卡片里藏好。"""
        widget = getattr(card, "detail_widget", None)
        if widget is None:
            return
        if self.detail_layout.indexOf(widget) >= 0:
            self.detail_layout.removeWidget(widget)
        widget.hide()
        widget.setParent(card)

    def _collapse_expanded(self) -> None:
        if self._expanded_card is not None:
            self._expanded_card.collapse_btn.setChecked(False)

    def _on_card_expanded(self, card: QWidget, expanded: bool) -> None:
        """手风琴：一次只展开一张卡；设置区显示在卡片下方单独一行。"""
        if expanded:
            for other in self._cards_all():
                if other is not card and other.collapse_btn.isChecked():
                    other.collapse_btn.setChecked(False)
            self._expanded_card = card
            self.detail_layout.addWidget(card.detail_widget)
            self.detail_title.setText(f"{card.detail_name} · 设置")
            card.detail_widget.show()
        else:
            if self._expanded_card is card:
                self._expanded_card = None
            self._unbind_detail(card)
        self._sync_expanded_look()
        self._relayout()
        if expanded:
            # 面板可能在视口下沿之外；等布局算完再滚一下，别让人以为没反应。
            QTimer.singleShot(0, lambda: self._scroll_panel_into_view(card))

    def _on_card_body_changed(self, card: QWidget) -> None:
        """卡片设置区的高度变了（Easy / Pro 互换、展开域名清单）。

        面板一变矮，原来的滚动偏移就会把面板顶栏连同第一行设置裁到视口上方，
        看起来像面板被截断、卡片也找不到了。这里等网格按新高度重排后，再按
        「卡片 / 面板顶栏」重新定位一次。
        """
        if card is not self._expanded_card:
            return
        # 先激活网格：detail 的高度由它算出，早一步调整滚动条会拿到旧几何。
        self.inner_layout.activate()
        self.detail.adjustSize()
        QTimer.singleShot(0, lambda: self._scroll_panel_into_view(card))

    def _scroll_panel_into_view(self, card: QWidget) -> None:
        """把展开的卡片 / 面板顶栏挪进视野。

        以前直接用 ensureWidgetVisible：面板比视口高时它会优先露出底部，顶栏反而
        被卷到视口上方，切到矮的 Pro 面板后就像被裁掉一截。这里自己定锚点——
        矮卡片（AI 生成插件）连卡片一起露出，Easy / Pro 开关才点得到；高卡片
        （游戏封面）优先露出面板顶栏，否则下面的设置全在视口外。
        """
        if self.detail.isHidden():
            return
        bar = self.scroll.verticalScrollBar()
        view_h = self.scroll.viewport().height()
        card_top = card.mapTo(self.inner, QPoint(0, 0)).y()
        panel_top = self.detail.mapTo(self.inner, QPoint(0, 0)).y()
        first = card_top if card.height() <= max(160, view_h // 3) else panel_top
        top = bar.value()
        if top + 10 <= first <= top + view_h - 80:
            return  # 第一眼位置已经在视野里，别乱跳
        bar.setValue(max(0, min(first - 10, bar.maximum())))

    def _sync_expanded_look(self) -> None:
        for card in self._cards_all():
            card.set_expanded_look(card is self._expanded_card)

    def _relayout(self) -> None:
        """按可见性与展开状态重排网格：卡片位置不变，设置区另起一行铺满宽度。"""
        layout = self.inner_layout
        while layout.count():
            layout.takeAt(0)
        for row in range(layout.rowCount()):
            layout.setRowStretch(row, 0)

        expanded = self._expanded_card
        # 只有被搜索过滤掉的插件卡才算"收起"；AI 卡片不受过滤影响，
        # 且它在没有任何可见插件时也可能是隐藏状态，不能一并抹掉。
        if expanded is not None and expanded in self.cards and expanded.isHidden():
            expanded = None
        # 面板可能因重建卡片被摘掉，这里按需重新挂回去。
        if expanded is not None:
            if self.detail_layout.indexOf(expanded.detail_widget) < 0:
                self.detail_layout.addWidget(expanded.detail_widget)
            expanded.detail_widget.show()

        row = 0
        if self.ai_card is not None:
            layout.addWidget(self.ai_card, 0, 0, 1, 2, Qt.AlignTop)
            row = 1
            if expanded is self.ai_card:
                layout.addWidget(self.detail, row, 0, 1, 2)
                row += 1

        visible = [card for card in self.cards if not card.isHidden()]
        for start in range(0, len(visible), 2):
            pair = visible[start:start + 2]
            for slot, card in enumerate(pair):
                layout.addWidget(card, row, slot, 1, 1, Qt.AlignTop)
            row += 1
            if any(card is expanded for card in pair):
                layout.addWidget(self.detail, row, 0, 1, 2)
                row += 1

        self.detail.setVisible(expanded is not None)
        layout.addWidget(self.grid_spacer, row, 0, 1, 2)
        layout.setRowStretch(row, 1)

    # ------------------------------------------------------------------
    def _apply_filter(self, _text: str = "") -> None:
        """按搜索框过滤卡片：命中名字、id、说明、功能名或任意域名都算。"""
        query = self.search.text().strip()
        shown = 0
        for card in self.cards:
            hit = card.matches(query)
            card.setVisible(hit)
            shown += 1 if hit else 0
        if self._expanded_card is not None and self._expanded_card in self.cards \
                and self._expanded_card.isHidden():
            # 展开的卡被搜掉了：顺手收起，避免下方留一块没有归属的设置面板。
            self._expanded_card.collapse_btn.setChecked(False)
        if query and self.cards:
            self.hint.setText(f"{self._hint_base} · 匹配「{query}」{shown}/{len(self.cards)} 个")
        else:
            self.hint.setText(self._hint_base)
        self._relayout()
