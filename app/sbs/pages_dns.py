"""分路解析页（插件 kind = dns）。

把 dnscrypt-proxy 的两个实例变成一个"按域名分流"的本地 DNS：
主实例只挂国内 DoH、远端实例只挂远端 DoH，主实例用 forwarding_rules 把
分路清单里的域名甩给远端实例；远端实例的 DoH 经本机核心走上游代理。

这个页面只做三件事：改设置、更新名单、启停服务。真正的配置生成在
`sbs/dns_split.py` 里。
"""

from __future__ import annotations

import os
import threading
import time
from pathlib import Path

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QFileDialog,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QScrollArea,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from . import dns_split, paths, utils
from .context import AppContext
from .widgets import Badge, Card, button, label


class DnsSplitPage(QWidget):
    # 下载线程 → 界面线程：进度与结果都靠这个信号回主线程
    binaryStatus = Signal(str)

    def __init__(self, ctx: AppContext, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.ctx = ctx
        self.dns = ctx.dns
        self._dirty = False
        self._busy = False
        self._downloading = False

        root = QVBoxLayout(self)
        root.setContentsMargins(26, 22, 26, 22)
        root.setSpacing(12)
        root.addWidget(label("分路解析", "pageTitle"))
        root.addWidget(label(
            "国内域名走国内 DoH；分路清单里的域名转给远端 DoH，可经上游代理。"
            "两个 dnscrypt-proxy 实例的配置由本页生成并托管。", "pageSub", wrap=True))

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        body = QWidget()
        box = QVBoxLayout(body)
        box.setContentsMargins(0, 0, 8, 0)
        box.setSpacing(12)

        box.addWidget(self._build_run_card())
        box.addWidget(self._build_resolver_card())
        box.addWidget(self._build_list_card())
        box.addWidget(self._build_advanced_card())
        box.addStretch(1)
        scroll.setWidget(body)
        root.addWidget(scroll, 1)
        self.binaryStatus.connect(self.binary_note.setText)

        self.timer = QTimer(self)
        self.timer.setInterval(2000)
        self.timer.timeout.connect(self._refresh_status)
        self.timer.start()

        ctx.configUpdated.connect(lambda _cfg: self._on_config()
                                  if not self._dirty else None)
        self.reload()

    # ------------------------------------------------------------------
    # 界面
    # ------------------------------------------------------------------
    def _build_run_card(self) -> Card:
        card = Card("运行状态")
        head = QHBoxLayout()
        head.setSpacing(9)
        self.enabled = QCheckBox("启用分路解析")
        self.enabled.setObjectName("pluginSwitch")
        self.enabled.setCursor(Qt.PointingHandCursor)
        head.addWidget(self.enabled)
        head.addWidget(Badge("dns-split"))
        self.state_label = label("未运行", "muted")
        head.addWidget(self.state_label)
        head.addStretch(1)
        self.start_btn = button("启动", "primary")
        self.start_btn.clicked.connect(self._start)
        self.stop_btn = button("停止")
        self.stop_btn.clicked.connect(self._stop)
        head.addWidget(self.start_btn)
        head.addWidget(self.stop_btn)
        card.add_layout(head)

        self.chain_label = label(
            "系统 DNS → 主实例（国内 DoH） → 命中分路清单 → 远端实例（远端 DoH）"
            " → 本机核心 → 上游代理", "hint", wrap=True)
        card.add(self.chain_label)
        self.detail_label = label("—", "muted", wrap=True)
        card.add(self.detail_label)

        self.auto_start = QCheckBox("随程序启动（退出程序会一并停掉，系统 DNS 会暂时失效）")
        self.auto_start.setCursor(Qt.PointingHandCursor)
        card.add(self.auto_start)

        row = QHBoxLayout()
        row.setSpacing(10)
        self.apply_btn = button("保存并应用", "primary")
        self.apply_btn.clicked.connect(self._apply)
        row.addWidget(self.apply_btn)
        self.dir_btn = button("打开工作目录")
        self.dir_btn.clicked.connect(self._open_dir)
        row.addWidget(self.dir_btn)
        self.hint = label("", "hint", wrap=True)
        row.addWidget(self.hint, 1)
        card.add_layout(row)
        return card

    def _build_resolver_card(self) -> Card:
        card = Card("解析器")
        grid = QGridLayout()
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(10)

        self.main_listen = QLineEdit()
        self.main_listen.setPlaceholderText("127.0.0.1:53")
        self.remote_listen = QLineEdit()
        self.remote_listen.setPlaceholderText("127.0.0.1:5354")

        self.domestic = QLineEdit()
        self.domestic.setPlaceholderText("alidns-doh,dnspod")
        self.remote = QLineEdit()
        self.remote.setPlaceholderText("cloudflare,google")

        grid.addWidget(label("主监听（系统 DNS 指向这里）", "muted"), 0, 0)
        grid.addWidget(self.main_listen, 0, 1)
        grid.addWidget(label("远端监听（只给主实例用）", "muted"), 0, 2)
        grid.addWidget(self.remote_listen, 0, 3)
        grid.addWidget(label("国内 DoH", "muted"), 1, 0)
        grid.addWidget(self.domestic, 1, 1)
        grid.addWidget(label("远端 DoH", "muted"), 1, 2)
        grid.addWidget(self.remote, 1, 3)
        grid.setColumnStretch(1, 1)
        grid.setColumnStretch(3, 1)
        card.add_layout(grid)
        card.add(label(
            "名字取自 dnscrypt-proxy 的 public-resolvers.md（如 " +
            "、".join(dns_split.DOMESTIC_PRESETS) + " / " +
            "、".join(dns_split.REMOTE_PRESETS) + "），多个用逗号分隔。",
            "muted", wrap=True))

        self.dns_over_proxy = QCheckBox("DNS over proxy：远端 DoH 经本机核心走上游代理")
        self.dns_over_proxy.setCursor(Qt.PointingHandCursor)
        card.add(self.dns_over_proxy)
        self.proxy_label = label("—", "muted", wrap=True)
        card.add(self.proxy_label)

        for widget in (self.main_listen, self.remote_listen, self.domestic, self.remote):
            widget.textChanged.connect(self._mark_dirty)
        self.dns_over_proxy.toggled.connect(self._mark_dirty)
        return card

    def _build_list_card(self) -> Card:
        card = Card("分路清单")
        head = QHBoxLayout()
        head.setSpacing(10)
        self.list_enabled = QCheckBox("启用名单分流")
        self.list_enabled.setCursor(Qt.PointingHandCursor)
        head.addWidget(self.list_enabled)
        self.list_stat = label("—", "muted")
        head.addWidget(self.list_stat)
        head.addStretch(1)
        self.update_btn = button("更新名单")
        self.update_btn.clicked.connect(self._update_list)
        head.addWidget(self.update_btn)
        self.open_list_btn = button("打开名单")
        self.open_list_btn.clicked.connect(self._open_list)
        head.addWidget(self.open_list_btn)
        card.add_layout(head)

        row = QHBoxLayout()
        row.setSpacing(10)
        row.addWidget(label("来源", "muted"))
        self.list_url = QLineEdit()
        self.list_url.setPlaceholderText(dns_split.GFWLIST_URL)
        row.addWidget(self.list_url, 1)
        card.add_layout(row)
        card.add(label(
            "名单是 gfwlist（base64 或纯文本都认）。命中的域名逐条写进 forwarding_rules，"
            "转给远端实例；下载失败时可以手动把 gfwlist.txt 放进工作目录。",
            "muted", wrap=True))
        self.list_enabled.toggled.connect(self._mark_dirty)
        self.list_url.textChanged.connect(self._mark_dirty)
        return card

    def _build_advanced_card(self) -> Card:
        card = Card("dnscrypt-proxy 与参数")
        row = QHBoxLayout()
        row.setSpacing(9)
        row.addWidget(label("程序", "muted"))
        self.binary = QLineEdit()
        self.binary.setPlaceholderText("留空则自动查找 dnscrypt-proxy.exe")
        row.addWidget(self.binary, 1)
        browse = button("选择…")
        browse.clicked.connect(self._browse_binary)
        row.addWidget(browse)
        self.install_btn = button("下载安装", "primary")
        self.install_btn.setToolTip(
            "从 GitHub 下载最新的 Windows 版 dnscrypt-proxy，装到插件目录并自动填好路径")
        self.install_btn.clicked.connect(self._install_binary)
        row.addWidget(self.install_btn)
        card.add_layout(row)

        self.binary_note = label("", "muted", wrap=True)
        card.add(self.binary_note)

        grid = QGridLayout()
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(10)
        self.timeout = QSpinBox()
        self.timeout.setRange(500, 30000)
        self.timeout.setSingleStep(500)
        self.timeout.setSuffix(" ms")
        self.timeout.setFixedWidth(130)
        self.cache = QSpinBox()
        self.cache.setRange(0, 65536)
        self.cache.setSingleStep(512)
        self.cache.setFixedWidth(130)
        grid.addWidget(label("查询超时", "muted"), 0, 0)
        grid.addWidget(self.timeout, 0, 1)
        grid.addWidget(label("缓存条数", "muted"), 0, 2)
        grid.addWidget(self.cache, 0, 3)
        grid.setColumnStretch(1, 1)
        grid.setColumnStretch(3, 1)
        card.add_layout(grid)

        self.check_btn = button("校验配置")
        self.check_btn.clicked.connect(self._check)
        card.add(self.check_btn)
        for widget in (self.binary,):
            widget.textChanged.connect(self._mark_dirty)
        self.timeout.valueChanged.connect(self._mark_dirty)
        self.cache.valueChanged.connect(self._mark_dirty)
        self.auto_start.toggled.connect(self._mark_dirty)
        return card

    # ------------------------------------------------------------------
    def _mark_dirty(self, *_args: object) -> None:
        self._dirty = True

    def _on_config(self) -> None:
        self.reload()

    def reload(self) -> None:
        """把插件设置填回界面（正在编辑时不覆盖）。"""
        self.dns.reload()
        s = self.dns.settings
        self._dirty = False
        self.enabled.setChecked(bool(s.get("enabled")))
        self.auto_start.setChecked(bool(s.get("autoStart")))
        self.main_listen.setText(str(s.get("mainListen") or ""))
        self.remote_listen.setText(str(s.get("remoteListen") or ""))
        self.domestic.setText(",".join(s.get("domestic") or []))
        self.remote.setText(",".join(s.get("remote") or []))
        self.dns_over_proxy.setChecked(bool(s.get("dnsOverProxy")))
        self.binary.setText(str(s.get("binary") or ""))
        self.timeout.setValue(int(s.get("timeout") or 3000))
        self.cache.setValue(int(s.get("cacheSize") or 4096))
        gfw = dict(s.get("gfwlist") or {})
        self.list_enabled.setChecked(bool(gfw.get("enabled", True)))
        self.list_url.setText(str(gfw.get("url") or dns_split.GFWLIST_URL))
        self._dirty = False
        self._refresh_status()

    def _collect(self) -> dict:
        def names(text: str) -> list[str]:
            return [x.strip() for x in text.replace("，", ",").split(",") if x.strip()]

        current = dict(self.dns.settings)
        current.update({
            "enabled": self.enabled.isChecked(),
            "autoStart": self.auto_start.isChecked(),
            "binary": self.binary.text().strip(),
            "mainListen": self.main_listen.text().strip() or "127.0.0.1:53",
            "remoteListen": self.remote_listen.text().strip() or "127.0.0.1:5354",
            "domestic": names(self.domestic.text()),
            "remote": names(self.remote.text()),
            "dnsOverProxy": self.dns_over_proxy.isChecked(),
            "timeout": self.timeout.value(),
            "cacheSize": self.cache.value(),
        })
        gfw = dict(current.get("gfwlist") or {})
        gfw.update({
            "enabled": self.list_enabled.isChecked(),
            "url": self.list_url.text().strip() or dns_split.GFWLIST_URL,
        })
        current["gfwlist"] = gfw
        return current

    # ------------------------------------------------------------------
    def _refresh_status(self) -> None:
        if not self.isVisible():
            return
        try:
            state = self.dns.state()
        except Exception as exc:  # noqa: BLE001
            self.detail_label.setText(f"状态读取失败：{exc}")
            return
        running = state["mainRunning"] and state["remoteRunning"]
        self.state_label.setText("运行中" if running else "未运行")
        self._tone(self.state_label, "okText" if running else "muted")
        self.start_btn.setEnabled(not running and not self._busy)
        self.stop_btn.setEnabled(running)
        self.apply_btn.setEnabled(not self._busy)
        self.update_btn.setEnabled(not self._busy)
        self.install_btn.setEnabled(not self._busy)
        self.proxy_label.setText(
            ("远端 DoH 会经本机核心 " + state["proxyTarget"] + " 转发；"
             "核心按插件规则把这些端点走上游代理，国内 DoH 完全不经代理。")
            if state["dnsOverProxy"] else
            "关闭时远端 DoH 直连（被墙时解析会失败）。")
        list_part = (f"名单 {state['listDomains']} 条"
                     + (f"，更新于 {state['listUpdated']}" if state["listUpdated"] else "")
                     ) if state["listEnabled"] else "名单分流已关闭"
        self.list_stat.setText(list_part + f" · 主 {state['mainListen']} · 远端 {state['remoteListen']}")
        if running:
            self.detail_label.setText(
                f"主实例 {state['mainListen']}，远端实例 {state['remoteListen']}，"
                f"国内 {'、'.join(state['domestic'])}，远端 {'、'.join(state['remote'])}。"
                f"把系统 DNS 指到 {state['mainListen']} 即可生效。")
        elif state["error"]:
            self.detail_label.setText(state["error"])
        else:
            self.detail_label.setText(
                f"程序：{state['binary'] or '未找到 dnscrypt-proxy.exe'}　工作目录：{state['workDir']}")
        if not self._downloading:
            self._update_binary_note(state)

    def _update_binary_note(self, state: dict) -> None:
        version = f" v{state['binaryVersion']}" if state.get("binaryVersion") else ""
        if state.get("binary"):
            source = {
                "installed": "插件目录内安装",
                "configured": "手动指定",
                "found": "自动找到",
            }.get(str(state.get("binarySource")), "已找到")
            self.binary_note.setText(
                f"当前使用 {state['binary']}{version}（{source}）。"
                f"点「下载安装」可换成插件托管的最新版，也可以「选择…」指定别的副本。")
        else:
            self.binary_note.setText(
                f"还没找到 dnscrypt-proxy.exe。点「下载安装」从 GitHub 取最新的 Windows 版，"
                f"装到 {state['installDir']} 并自动填好路径；已有程序也可以「选择…」指定。")

    @staticmethod
    def _tone(widget: QLabel, name: str) -> None:
        if widget.objectName() == name:
            return
        widget.setObjectName(name)
        widget.style().unpolish(widget)
        widget.style().polish(widget)

    # ------------------------------------------------------------------
    def _save_settings(self) -> dict:
        settings = self._collect()
        try:
            self.dns.save(settings)
        except dns_split.DnsSplitError as exc:
            self.hint.setText(str(exc))
            return settings
        self._dirty = False
        return settings

    def _apply(self) -> None:
        self._save_settings()
        self.hint.setText("")
        try:
            summary = self.dns.apply()
        except dns_split.DnsSplitError as exc:
            self.hint.setText(str(exc))
            self.ctx.toast.emit(f"分路解析：{exc}", True)
            return
        except Exception as exc:  # noqa: BLE001
            self.hint.setText(str(exc))
            self.ctx.toast.emit(f"分路解析保存失败：{exc}", True)
            return
        self.ctx.toast.emit(
            f"分路解析已保存：国内 {'、'.join(summary['domestic'])}，"
            f"远端 {'、'.join(summary['remote'])}，转发规则 {summary['forwarded']} 条", False)
        self._refresh_status()

    def _start(self) -> None:
        self.enabled.setChecked(True)
        self._dirty = True
        self._save_settings()
        self._busy = True
        self._refresh_status()
        try:
            self.dns.start()
            self.ctx.toast.emit("分路解析已启动，把系统 DNS 指到主实例地址即可生效", False)
        except dns_split.DnsSplitError as exc:
            self.hint.setText(str(exc))
            self.ctx.toast.emit(f"分路解析启动失败：{exc}", True)
        finally:
            self._busy = False
            self._refresh_status()

    def _stop(self) -> None:
        self.dns.stop()
        self.ctx.toast.emit("分路解析已停止", False)
        self._refresh_status()

    def _update_list(self) -> None:
        if self._busy:
            return
        url = self.list_url.text().strip()
        self._busy = True
        self.hint.setText("正在下载名单…")
        self._refresh_status()

        def work() -> None:
            try:
                count = self.dns.update_list(url)
                message = f"分路清单已更新：{count} 条域名"
                error = False
            except dns_split.DnsSplitError as exc:
                message = str(exc)
                error = True
            except Exception as exc:  # noqa: BLE001
                message = f"更新名单失败：{exc}"
                error = True
            self._busy = False
            self.ctx.toast.emit(message, error)
            if not error:
                try:
                    self.dns.apply()
                except Exception as exc:  # noqa: BLE001
                    utils.log().warning("应用分路解析配置失败: %s", exc)
            QTimer.singleShot(0, self._after_list_update)

        threading.Thread(target=work, daemon=True).start()

    def _after_list_update(self) -> None:
        self._dirty = False
        self.reload()

    # ------------------------------------------------------------------
    def _install_binary(self) -> None:
        """下载 dnscrypt-proxy 到插件目录，装完自动填路径。"""
        if self._busy:
            return
        self._busy = True
        self._downloading = True
        self._refresh_status()
        self.binaryStatus.emit("正在获取 dnscrypt-proxy 最新版本信息…")

        last = [0.0]

        def progress(done: int, total: int) -> None:
            now = time.time()
            if total and done != total and now - last[0] < 0.25:
                return
            last[0] = now
            mb = 1024 * 1024
            if total:
                self.binaryStatus.emit(
                    f"正在下载 {done / mb:.1f}/{total / mb:.1f} MB（{done * 100 // total}%）…")
            else:
                self.binaryStatus.emit(f"正在下载 {done / mb:.1f} MB…")

        def work() -> None:
            info: dict | None = None
            try:
                info = self.dns.install_binary(progress)
                message = f"dnscrypt-proxy {info['version']} 已安装，程序路径已自动填好"
                error = False
            except dns_split.DnsSplitError as exc:
                message, error = str(exc), True
            except Exception as exc:  # noqa: BLE001
                message, error = f"安装失败：{exc}", True
            self._busy = False
            self._downloading = False
            self.ctx.toast.emit(message, error)
            QTimer.singleShot(0, lambda: self._after_install(info, message, error))

        threading.Thread(target=work, daemon=True).start()

    def _after_install(self, info: dict | None, message: str, error: bool) -> None:
        if info:
            # 路径框跟着刷新，并顺手存回插件文件：这就是"自动指定路径"
            self.binary.setText(str(info["binary"]))
            self._dirty = True
            self._save_settings()
        self._refresh_status()
        if info:
            source = info.get("resolvers")
            extra = f"，解析器清单来自 {source}" if source and source != "压缩包内自带" else ""
            self.binary_note.setText(
                f"已安装 dnscrypt-proxy {info['version']}{extra}：{info['binary']}")
        else:
            self.binary_note.setText("安装未完成，详见下方提示")
            self.hint.setText(message)

    # ------------------------------------------------------------------
    def _open_dir(self) -> None:
        target = Path(self.dns.work_dir)
        try:
            target.mkdir(parents=True, exist_ok=True)
            if os.name == "nt":
                os.startfile(str(target))  # type: ignore[attr-defined]
            else:
                import subprocess

                subprocess.Popen(["xdg-open", str(target)])
        except OSError as exc:
            self.hint.setText(f"打开目录失败：{exc}")

    def _open_list(self) -> None:
        path = Path(self.dns.list_file)
        if not path.is_file():
            self.hint.setText("还没有下载名单，先点「更新名单」")
            return
        try:
            if os.name == "nt":
                os.startfile(str(path))  # type: ignore[attr-defined]
            else:
                import subprocess

                subprocess.Popen(["xdg-open", str(path)])
        except OSError as exc:
            self.hint.setText(f"打开名单失败：{exc}")

    def _browse_binary(self) -> None:
        start = self.binary.text().strip() or str(paths.app_root())
        chosen, _ = QFileDialog.getOpenFileName(
            self, "选择 dnscrypt-proxy.exe", start, "dnscrypt-proxy (dnscrypt-proxy.exe);;所有文件 (*)")
        if chosen:
            self.binary.setText(chosen)
            self._mark_dirty()

    def _check(self) -> None:
        self._save_settings()
        try:
            self.dns.write_configs()
            output = self.dns.check(self.dns.main_config)
            self.dns.check(self.dns.remote_config)
        except dns_split.DnsSplitError as exc:
            self.hint.setText(str(exc))
            self.ctx.toast.emit("配置校验未通过，详见下方提示", True)
            return
        except Exception as exc:  # noqa: BLE001
            self.hint.setText(str(exc))
            return
        tail = [x for x in output.strip().splitlines() if x][-1:] if output else []
        self.hint.setText("配置校验通过" + (f"（{tail[0].split('] ')[-1]}）" if tail else ""))
