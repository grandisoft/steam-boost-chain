"""「链式热点」插件页（已下线，仅保留代码，界面不再提供入口）：认领系统热点、接管流量、选模式、装驱动。

插件已从侧栏与插件列表隐藏（见 plugin_kinds.HIDDEN_KINDS），本模块只作归档，
日后修复后可以恢复。热点本身不在这里开关——那是 Windows「设置 → 网络和
Internet → 移动热点」的事。页面只负责告诉用户现在是什么状况，以及把接管
挂上去或摘下来。
"""

from __future__ import annotations

import copy
import os
import subprocess
from typing import Any

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QRadioButton,
    QVBoxLayout,
    QWidget,
)

from . import plugin_kinds, utils, windivert
from .context import AppContext
from .widgets import Card, Chip, StatTile, button, label, set_state

# 轮询、接管动作、改模式用不同的请求键：客户端按 kind 去重，三条共用一个键时，
# 正在飞的轮询会把点击「开始接管」挡掉，表现就是按了没反应。
_KINDS = ("hotspot", "hotspot-cmd", "hotspot-mode")

# 系统热点的设置页。插件不去调 WinRT 开关它，只把人送到这里。
_MOBILE_HOTSPOT_URI = "ms-settings:network-mobilehotspot"


class HotspotPage(QWidget):
    def __init__(self, ctx: AppContext, plugin: dict[str, Any],
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.ctx = ctx
        self.plugin = plugin
        self.pid = str(plugin.get("id") or "chain-hotspot")
        raw = plugin.get("settings") if isinstance(plugin.get("settings"), dict) else {}
        self._settings: dict[str, Any] = copy.deepcopy(dict(raw or {}))
        self._state: dict[str, Any] = {}
        self._system_on = False
        self._supported = os.name == "nt"
        self._divert_ready = windivert.is_ready(ctx.root)
        self._downloading = False

        root = QVBoxLayout(self)
        root.setContentsMargins(26, 22, 26, 22)
        root.setSpacing(14)
        head = QVBoxLayout()
        head.setSpacing(3)
        head.addWidget(label(plugin_kinds.title(plugin_kinds.HOTSPOT), "pageTitle"))
        head.addWidget(label(plugin_kinds.note(plugin_kinds.HOTSPOT), "pageSub", wrap=True))
        root.addLayout(head)

        root.addWidget(self._build_status_card())
        root.addWidget(self._build_mode_card())
        root.addWidget(self._build_driver_card())
        root.addStretch(1)

        self.ctx.client.updated.connect(self._on_api)
        self.ctx.client.failed.connect(self._on_api_failed)
        self._timer = QTimer(self)
        self._timer.setInterval(4000)
        self._timer.timeout.connect(self.refresh)
        self._timer.start()
        self.refresh()

    # ------------------------------------------------------------------
    def _build_status_card(self) -> Card:
        card = Card("运行状态")

        hotspot_row = QHBoxLayout()
        hotspot_row.setSpacing(9)
        hotspot_row.addWidget(label("系统热点", "muted"))
        self.system_chip = Chip("检测中")
        hotspot_row.addWidget(self.system_chip)
        hotspot_row.addWidget(label(
            "名称、密码和开关都在系统「移动热点」里；插件只接管已经开着的热点。",
            "muted", wrap=True), 1)
        self.settings_btn = button("打开移动热点设置", "ghost")
        self.settings_btn.clicked.connect(self._open_system_settings)
        hotspot_row.addWidget(self.settings_btn)
        card.add_layout(hotspot_row)

        row = QHBoxLayout()
        row.setSpacing(10)
        self.state_dot = QLabel("●")
        self.state_dot.setObjectName("stateDot")
        row.addWidget(self.state_dot)
        self.state_text = QLabel("正在读取…")
        self.state_text.setObjectName("featName")
        row.addWidget(self.state_text)
        self.state_chip = Chip("未接管")
        row.addWidget(self.state_chip)
        row.addStretch(1)
        self.toggle_btn = button("开始接管", "primary")
        self.toggle_btn.setMinimumWidth(108)
        self.toggle_btn.clicked.connect(self._toggle)
        row.addWidget(self.toggle_btn)
        card.add_layout(row)

        tiles = QHBoxLayout()
        tiles.setSpacing(10)
        self.tile_clients = StatTile("接入设备", "0")
        self.tile_conns = StatTile("转发连接", "0")
        self.tile_down = StatTile("下行流量", "0 B")
        self.tile_up = StatTile("上行流量", "0 B")
        for tile in (self.tile_clients, self.tile_conns, self.tile_down, self.tile_up):
            tiles.addWidget(tile, 1)
        card.add_layout(tiles)

        self.detail_label = label("", "muted", wrap=True)
        card.add(self.detail_label)
        self.error_label = label("", "muted", wrap=True)
        self.error_label.hide()
        card.add(self.error_label)
        return card

    def _build_mode_card(self) -> Card:
        card = Card("热点模式")
        self.mode_split = QRadioButton("分路热点")
        self.mode_split.setCursor(Qt.PointingHandCursor)
        self.mode_global = QRadioButton("全局热点")
        self.mode_global.setCursor(Qt.PointingHandCursor)
        mode = str(self._settings.get("mode") or "split")
        (self.mode_global if mode == "global" else self.mode_split).setChecked(True)
        # 两个单选框放在各自的 QFrame 里，Qt 不会自动互斥，必须显式分组。
        # 用 buttonClicked 而不是 toggled：互斥时 toggled 会成对触发，容易读到中间态。
        self._mode_group = QButtonGroup(self)
        self._mode_group.addButton(self.mode_split)
        self._mode_group.addButton(self.mode_global)
        self._mode_group.buttonClicked.connect(lambda _btn: self._on_mode_changed())

        split_row = self._mode_row(
            self.mode_split, "所有流量先经过本程序，再按规则决定走上游还是直连",
            "和 Steam 加速用的是同一套规则：登录、商店走代理，下载与 CDN 保持直连。")
        global_row = self._mode_row(
            self.mode_global, "所有流量直接发到上游代理，不做任何判断",
            "适合上游本身就是「全局」节点的情况；下载也会走代理，流量会明显变大。")
        card.add(split_row)
        card.add(global_row)

        self.auto_cb = QCheckBox("核心启动时若系统热点已开启，自动接管")
        self.auto_cb.setCursor(Qt.PointingHandCursor)
        self.auto_cb.setChecked(bool(self._settings.get("autoStart")))
        self.auto_cb.toggled.connect(lambda _on: self._save_settings())
        card.add(self.auto_cb)
        return card

    def _mode_row(self, radio: QRadioButton, title: str, desc: str) -> QWidget:
        box = QFrame()
        box.setObjectName("featRow")
        layout = QVBoxLayout(box)
        layout.setContentsMargins(10, 8, 10, 8)
        layout.setSpacing(2)
        top = QHBoxLayout()
        top.setSpacing(8)
        top.addWidget(radio)
        name = QLabel(title)
        name.setObjectName("featName")
        top.addWidget(name)
        top.addStretch(1)
        layout.addLayout(top)
        hint = label(desc, "muted", wrap=True)
        hint.setContentsMargins(22, 0, 0, 0)
        layout.addWidget(hint)
        return box

    def _build_driver_card(self) -> Card:
        card = Card("流量接管驱动")
        row = QHBoxLayout()
        row.setSpacing(9)
        row.addWidget(label("WinDivert 2.2", "muted"))
        self.driver_chip = Chip("检测中")
        row.addWidget(self.driver_chip)
        self.driver_hint = label("", "muted", wrap=True)
        row.addWidget(self.driver_hint, 1)
        self.driver_btn = button("下载驱动", "ghost")
        self.driver_btn.clicked.connect(self._install_driver)
        row.addWidget(self.driver_btn)
        card.add_layout(row)

        card.add(label(
            "热点客户端不读系统代理，只能在 IP 层把连接接到本程序，这一步要 WinDivert；"
            "驱动要管理员权限，装一次就行。",
            "muted", wrap=True))
        self._sync_driver()
        return card

    # ------------------------------------------------------------------
    def _sync_driver(self) -> None:
        self._divert_ready = windivert.is_ready(self.ctx.root)
        if os.name != "nt":
            self.driver_chip.setText("当前平台不可用")
            self.driver_chip.setState("muted")
            self.driver_hint.setText("链式热点只在 Windows 上提供。")
            self.driver_btn.hide()
            return
        if self._downloading:
            self.driver_chip.setText("下载中…")
            self.driver_chip.setState("warn")
            self.driver_hint.setText("正在从 GitHub 拉取驱动，完成后自动生效。")
            self.driver_btn.setEnabled(False)
            return
        if self._divert_ready:
            self.driver_chip.setText("已就绪")
            self.driver_chip.setState("ok")
            self.driver_hint.setText(f"驱动目录：{windivert.divert_dir(self.ctx.root)}")
            self.driver_btn.hide()
        else:
            self.driver_chip.setText("未安装")
            self.driver_chip.setState("warn")
            self.driver_hint.setText("缺少 " + "、".join(windivert.missing(self.ctx.root)))
            self.driver_btn.show()
            self.driver_btn.setEnabled(True)

    def refresh(self) -> None:
        if not getattr(self.ctx, "core_alive", False):
            self.state_text.setText("核心未运行")
            self.state_chip.setText("离线")
            self.state_chip.setState("muted")
            set_state(self.state_dot, "")
            self.toggle_btn.setEnabled(False)
            self.detail_label.setText("先让核心跑起来（主界面右上角的开关），接管才由它托管。")
            return
        self.toggle_btn.setEnabled(not bool(self._state.get("busy")))
        self.ctx.client.get("hotspot", "/api/hotspot")

    # ------------------------------------------------------------------
    def _on_api(self, kind: str, payload: object) -> None:
        if kind not in _KINDS:
            return
        data = dict(payload or {})
        st = data.get("state") if isinstance(data.get("state"), dict) else {}
        self._state = dict(st or {})
        divert = data.get("divert") if isinstance(data.get("divert"), dict) else {}
        if divert:
            self._divert_ready = bool(divert.get("present"))
            self._sync_driver()
        self._apply_state(self._state)

    def _on_api_failed(self, kind: str, message: str) -> None:
        if kind not in _KINDS:
            return
        self.state_text.setText("操作失败" if kind != "hotspot" else "读取状态失败")
        self.error_label.setText(message)
        self.error_label.show()
        # 请求失败时必须把按钮放回来，否则用户只能重启界面。
        self.toggle_btn.setEnabled(True)

    def _apply_state(self, st: dict[str, Any]) -> None:
        # 记一份最新快照：_toggle 判断"现在是接管还是撤销"时读它，不依赖控件文字。
        self._state = dict(st)
        supported = bool(st.get("supported", self._supported))
        running = bool(st.get("running"))
        busy = bool(st.get("busy"))
        system_on = bool(st.get("systemHotspot"))
        mode = str(st.get("mode") or "split")
        phase = str(st.get("phase") or "")
        self._supported = supported
        self._system_on = system_on

        if not supported:
            text, chip, tone = "当前平台不支持链式热点", "不可用", "muted"
        elif busy:
            text = "正在撤销接管…" if phase == "detaching" else "正在接管热点流量…"
            chip, tone = "处理中", "warn"
        elif running and system_on:
            text, chip, tone = "正在接管热点流量", "接管中", "ok"
        elif running:
            # 用户刚在系统设置里关了热点，watchSystem 正在收摊。
            text, chip, tone = "系统热点已关闭，正在停止接管", "收摊中", "warn"
        elif system_on:
            text, chip, tone = "系统热点已开启，尚未接管", "待接管", "muted"
        else:
            text, chip, tone = "系统「移动热点」未开启", "热点未开", "warn"

        self.state_text.setText(text)
        self.state_chip.setText(chip)
        self.state_chip.setState(tone)
        set_state(self.state_dot, "on" if running and system_on else ("warn" if tone == "warn" else ""))

        if system_on:
            self.system_chip.setText("已开启")
            self.system_chip.setState("ok")
            self.settings_btn.setText("打开系统设置")
        else:
            self.system_chip.setText("未开启")
            self.system_chip.setState("warn")
            self.settings_btn.setText("打开移动热点设置")

        # 主按钮三态：撤销 → 接管 → 去开热点。系统热点没开时把它变成导航按钮，
        # 比禁用更直接——用户点一下就到了那个开关页面。
        if not supported:
            self.toggle_btn.setText("不可用")
            self.toggle_btn.setEnabled(False)
        elif busy:
            self.toggle_btn.setText("停止接管" if running else "开始接管")
            self.toggle_btn.setEnabled(False)
        elif running:
            self.toggle_btn.setText("停止接管")
            self.toggle_btn.setEnabled(True)
        elif system_on:
            self.toggle_btn.setText("开始接管")
            self.toggle_btn.setEnabled(True)
        else:
            self.toggle_btn.setText("打开移动热点")
            self.toggle_btn.setEnabled(True)

        self.tile_clients.value_label.setText(str(st.get("clients") or 0))
        self.tile_conns.value_label.setText(str(st.get("connections") or 0))
        self.tile_down.value_label.setText(utils.fmt_bytes(st.get("bytesDown") or 0))
        self.tile_up.value_label.setText(utils.fmt_bytes(st.get("bytesUp") or 0))

        parts = []
        if st.get("adapter"):
            parts.append(f"网卡 {st['adapter']}")
        if st.get("gateway"):
            parts.append(f"网关 {st['gateway']}")
        parts.append("模式：" + ("全局（全部走上游）" if mode == "global" else "分路（按规则）"))
        # running 只说明驱动打开了；抓包/改写计数才能判断流量有没有真被接住。
        stats = st.get("stats") or {}
        if stats.get("captured") or stats.get("rewritten"):
            parts.append(
                f"抓包 {stats.get('captured', 0)} / 入站 {stats.get('capturedIn', 0)}"
                f" / SYN {stats.get('syn', 0)} / 改写 {stats.get('rewritten', 0)}"
            )
            if stats.get("sendFailed"):
                parts.append(f"注入失败 {stats['sendFailed']}")
        self.detail_label.setText(" · ".join(parts))

        note = str(st.get("note") or "")
        error = str(st.get("error") or "")
        # 失败原因和操作指引都要留着：只显示 error 的话，用户看不到"要以管理员
        # 身份重启"这一条，只知道失败却不知道怎么解。
        message = "；".join(x for x in (error, note) if x)
        if message:
            self.error_label.setText(message)
            self.error_label.show()
        else:
            self.error_label.hide()

        target = self.mode_global if mode == "global" else self.mode_split
        if not target.isChecked():
            # 核心回报的模式与界面不一致时回填，且不能再触发一次保存。
            target.blockSignals(True)
            target.setChecked(True)
            target.blockSignals(False)

    # ------------------------------------------------------------------
    def _current_mode(self) -> str:
        return "global" if self.mode_global.isChecked() else "split"

    def _on_mode_changed(self) -> None:
        self._save_settings()
        if not getattr(self.ctx, "core_alive", False):
            return
        # 运行中改模式即时生效：核心每条新连接都会重新读一次设置。
        self.ctx.client.post("hotspot-mode", "/api/hotspot", {"mode": self._current_mode()})

    def _save_settings(self) -> None:
        # 整份重建，只留核心认识的键：老版本的 adapter / ssid / password 已经没有
        # 意义了（热点名密码归系统管），留着只会让人以为还能改。
        self._settings = {
            "mode": self._current_mode(),
            "autoStart": self.auto_cb.isChecked(),
        }
        games = copy.deepcopy(self.ctx.config.get("games") or [])
        target = next((g for g in games if str(g.get("id")) == self.pid), None)
        if target is None:
            return
        target["settings"] = self._settings
        self.ctx.save_patch({"games": games})
        self.plugin["settings"] = self._settings

    def _toggle(self) -> None:
        running = bool(self._state.get("running"))
        if running:
            self.toggle_btn.setEnabled(False)
            self.state_text.setText("正在撤销接管…")
            self.ctx.client.post("hotspot-cmd", "/api/hotspot", {"action": "detach"})
            return
        if not self._system_on:
            self._open_system_settings()
            self.ctx.toast.emit("先在系统设置里打开「移动热点」，再回来点「开始接管」", False)
            return
        if not self._divert_ready:
            self.ctx.toast.emit("先点「下载驱动」安装 WinDivert，否则接管挂不上", True)
            return
        if os.name == "nt":
            # 驱动要管理员权限；不是管理员时给一句明确提示，别让用户对着
            # 一句 "WinDivertOpen 失败" 猜。
            try:
                import ctypes
                if not ctypes.windll.shell32.IsUserAnAdmin():
                    self.error_label.setText(
                        "当前不是管理员：接管流量需要管理员权限，建议以管理员身份重新启动程序。")
                    self.error_label.show()
            except (AttributeError, OSError):
                pass
        self.toggle_btn.setEnabled(False)
        self.state_text.setText("正在接管热点流量…")
        self.ctx.client.post("hotspot-cmd", "/api/hotspot", {"action": "attach"})

    def _install_driver(self) -> None:
        if self._downloading:
            return
        self._downloading = True
        self._sync_driver()
        utils.submit(self._download_worker)

    def _download_worker(self) -> None:
        try:
            windivert.ensure(self.ctx.root)
        except windivert.DivertError as exc:
            self._downloading = False
            self._sync_driver()
            self.ctx.toast.emit(str(exc), True)
            return
        except Exception as exc:  # noqa: BLE001 - 下载异常统一反馈
            self._downloading = False
            self._sync_driver()
            self.ctx.toast.emit(f"下载驱动失败：{exc}", True)
            return
        self._downloading = False
        self._sync_driver()
        self.ctx.toast.emit("WinDivert 已就绪", False)

    def _open_system_settings(self) -> None:
        try:
            if os.name == "nt":
                os.startfile(_MOBILE_HOTSPOT_URI)  # type: ignore[attr-defined]
            else:
                subprocess.Popen(["xdg-open", _MOBILE_HOTSPOT_URI])
        except OSError as exc:
            self.ctx.toast.emit(f"打开系统设置失败：{exc}", True)
