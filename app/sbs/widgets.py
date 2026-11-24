"""通用控件：卡片、指标块、开关行、导航按钮。"""

from __future__ import annotations

from typing import Sequence

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QIcon, QImage, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from . import theme


class Card(QFrame):
    """带标题的内容卡片。"""

    def __init__(self, title: str = "", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("card")
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(16, 14, 16, 14)
        self._layout.setSpacing(10)
        self.title_label = QLabel(title)
        self.title_label.setObjectName("cardTitle")
        if title:
            self._layout.addWidget(self.title_label)

    def body(self) -> QVBoxLayout:
        return self._layout

    def add(self, widget: QWidget) -> QWidget:
        self._layout.addWidget(widget)
        return widget

    def add_layout(self, layout) -> None:
        self._layout.addLayout(layout)


class StatTile(QFrame):
    def __init__(self, label: str, value: str = "—", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("statTile")
        box = QVBoxLayout(self)
        box.setContentsMargins(14, 12, 14, 12)
        box.setSpacing(3)
        self.value_label = QLabel(value)
        self.value_label.setObjectName("statValue")
        self.caption = QLabel(label)
        self.caption.setObjectName("statLabel")
        box.addWidget(self.value_label)
        box.addWidget(self.caption)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)

    def set_value(self, text: str, color: str = "") -> None:
        self.value_label.setText(text)
        self.value_label.setStyleSheet(f"color:{color};" if color else "")


class Badge(QLabel):
    def __init__(self, text: str = "", parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        self.setObjectName("badge")
        self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)


def set_state(widget: QWidget, state: str) -> None:
    """给动态属性 state 赋值并重新求值样式表。

    Qt 只在 polish 时读一次属性选择器，直接 setProperty 不会重绘——必须先
    unpolish 再 polish，否则状态色永远停在初始值。
    """
    if widget.property("state") == state:
        return
    widget.setProperty("state", state)
    style = widget.style()
    if style is not None:
        style.unpolish(widget)
        style.polish(widget)


class Chip(QLabel):
    def __init__(self, text: str = "", parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        self.setObjectName("chip")
        self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)

    def setState(self, state: str) -> None:
        """state 取 ok / warn / bad / muted，空串恢复默认蓝。"""
        set_state(self, state)


class Divider(QFrame):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("divider")
        self.setFixedHeight(1)


class NavButton(QPushButton):
    def __init__(self, text: str, icon_char: str = "", sub: bool = False,
                 parent: QWidget | None = None) -> None:
        super().__init__(f"  {icon_char}   {text}" if icon_char else text, parent)
        # sub：分组里的二级入口，缩进一格、字号小一号
        self.setObjectName("navSub" if sub else "navButton")
        self.setCheckable(True)
        self.setCursor(Qt.PointingHandCursor)


class FeatRow(QFrame):
    """游戏加速里的一行功能：可选开关，或固定的直连锁定行。"""

    toggled = Signal()

    def __init__(self, name: str, hosts: int, locked: bool = False, checked: bool = False,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("featRow")
        self._locked = locked
        self.setProperty("locked", "true" if locked else "false")
        # 注意：动态属性名不能叫 enabled——QWidget 自带同名 bool 属性，
        # setProperty("enabled", "false") 会被当成 setEnabled(False)，
        # 整行连同勾选框一起变灰点不动。这里用 on 表示"加速已开启"。
        self.setProperty("on", "true" if checked and not locked else "false")
        box = QHBoxLayout(self)
        box.setContentsMargins(13, 10, 13, 10)
        box.setSpacing(10)

        self.check = QCheckBox(name)
        if locked:
            self.check.hide()
            label = QLabel(name)
            label.setObjectName("featNameMuted")
            box.addWidget(label, 1)
            box.addWidget(Chip("直连 · 始终生效"))
        else:
            self.check.setChecked(checked)
            self.check.setCursor(Qt.PointingHandCursor)
            self.check.toggled.connect(self._on_toggle)
            # width 用 Fixed：带 QSS 的 QCheckBox 只有「方框 + 文字」这段可点，
            # 拉伸后右侧会出现一片看着能点、实际没反应的空白。
            box.addWidget(self.check, 0)
            box.addStretch(1)
            self.setCursor(Qt.PointingHandCursor)

        self.hosts_label = QLabel(f"{hosts} 条域名规则 · 命中 0 次")
        self.hosts_label.setObjectName("muted")
        box.addWidget(self.hosts_label)

    def mouseReleaseEvent(self, event) -> None:
        """整行可点：点在文字、空白或「命中 N 次」上都切换开关。"""
        if event.button() == Qt.LeftButton and not self._locked:
            self.check.toggle()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def _on_toggle(self, on: bool) -> None:
        self.setProperty("on", "true" if on else "false")
        self.style().unpolish(self)
        self.style().polish(self)
        self.toggled.emit()

    def is_checked(self) -> bool:
        return self.check.isChecked()

    @property
    def locked(self) -> bool:
        """直连锁定行（下载更新）没有开关，插件停用也不影响它。"""
        return self._locked

    def set_hits(self, hits: int) -> None:
        text = self.hosts_label.text()
        head = text.split("· 命中")[0].strip()
        self.hosts_label.setText(f"{head} · 命中 {hits} 次")


def button(text: str, kind: str = "ghost", parent: QWidget | None = None) -> QPushButton:
    btn = QPushButton(text, parent)
    btn.setObjectName(kind)
    btn.setCursor(Qt.PointingHandCursor)
    return btn


def share_icon(size: int = 18, incoming: bool = False) -> QIcon:
    """纯白 📤 / 📥：上方开口的托盘 + 向上/向下的箭头。

    不用系统 emoji 字体——彩色位图不受 QSS color 控制，染白后会糊；矢量画
    出来的在 Windows / SteamOS 上都是同一枚白图标。
    """
    img = QImage(size, size, QImage.Format_ARGB32)
    img.fill(Qt.transparent)
    painter = QPainter(img)
    painter.setRenderHint(QPainter.Antialiasing, True)
    pen = QPen(QColor("#ffffff"))
    pen.setWidthF(max(1.3, size * 0.085))
    pen.setCapStyle(Qt.RoundCap)
    pen.setJoinStyle(Qt.RoundJoin)
    painter.setPen(pen)
    left, right = size * 0.18, size * 0.82
    mid, bottom, center = size * 0.52, size * 0.86, size / 2
    painter.drawLine(left, mid, left, bottom)
    painter.drawLine(left, bottom, right, bottom)
    painter.drawLine(right, bottom, right, mid)
    if incoming:
        tip = mid - size * 0.06
        painter.drawLine(center, size * 0.14, center, tip)
        painter.drawLine(center, tip, center - size * 0.16, tip - size * 0.16)
        painter.drawLine(center, tip, center + size * 0.16, tip - size * 0.16)
    else:
        top = size * 0.14
        painter.drawLine(center, top, center, mid + size * 0.06)
        painter.drawLine(center, top, center - size * 0.16, top + size * 0.16)
        painter.drawLine(center, top, center + size * 0.16, top + size * 0.16)
    painter.end()
    return QIcon(QPixmap.fromImage(img))


def robot_icon(size: int = 26, color: str = theme.ACCENT) -> QPixmap:
    """机器人图标：画成 Pixmap，直接挂在 AI 卡片标题前。"""
    scale = 2
    pix = QPixmap(size * scale, size * scale)
    pix.fill(Qt.transparent)
    painter = QPainter(pix)
    painter.setRenderHint(QPainter.Antialiasing, True)
    pen = QPen(QColor(color), 1.4 * scale)
    pen.setCapStyle(Qt.RoundCap)
    pen.setJoinStyle(Qt.RoundJoin)
    painter.setPen(pen)
    painter.setBrush(Qt.NoBrush)
    unit = size * scale / 16.0

    def pt(x: float, y: float) -> QPointF:
        return QPointF(x * unit, y * unit)

    # 天线
    painter.drawLine(pt(8, 3.2), pt(8, 1.6))
    painter.drawEllipse(pt(7.2, 0.8), 0.8 * unit, 0.8 * unit)
    # 头与两只耳朵
    painter.drawRoundedRect(
        QRectF(3.0 * unit, 3.4 * unit, 10.0 * unit, 8.0 * unit), 2.2 * unit, 2.2 * unit)
    painter.drawRoundedRect(
        QRectF(1.6 * unit, 6.0 * unit, 1.4 * unit, 3.0 * unit), 0.5 * unit, 0.5 * unit)
    painter.drawRoundedRect(
        QRectF(13.0 * unit, 6.0 * unit, 1.4 * unit, 3.0 * unit), 0.5 * unit, 0.5 * unit)
    # 眼睛（实心）与嘴
    painter.setBrush(QColor(color))
    painter.setPen(Qt.NoPen)
    painter.drawEllipse(pt(6.0, 7.0), 0.9 * unit, 0.9 * unit)
    painter.drawEllipse(pt(10.0, 7.0), 0.9 * unit, 0.9 * unit)
    painter.setPen(pen)
    painter.setBrush(Qt.NoBrush)
    painter.drawLine(pt(6.3, 9.7), pt(9.7, 9.7))
    # 脖子与底座
    painter.drawLine(pt(8, 11.4), pt(8, 13.0))
    painter.drawLine(pt(4.8, 13.6), pt(11.2, 13.6))
    painter.end()
    pix.setDevicePixelRatio(scale)
    return pix


def trash_icon(size: int = 18, color: str = theme.MUTED) -> QIcon:
    """画一个垃圾桶图标。

    不用 SVG / 图片资源：QtSvg 不是所有打包环境都带上，缺文件时按钮会变成空白。
    这里按 2 倍分辨率画，再交给 QIcon 缩放，缩到 18px 也不糊。
    """
    scale = 2
    pix = QPixmap(size * scale, size * scale)
    pix.fill(Qt.transparent)
    painter = QPainter(pix)
    painter.setRenderHint(QPainter.Antialiasing, True)
    pen = QPen(QColor(color), 1.4 * scale)
    pen.setCapStyle(Qt.RoundCap)
    pen.setJoinStyle(Qt.RoundJoin)
    painter.setPen(pen)
    painter.setBrush(Qt.NoBrush)

    unit = size * scale / 16.0

    def point(x: float, y: float) -> QPointF:
        return QPointF(x * unit, y * unit)

    painter.drawLine(point(2.6, 4.1), point(13.4, 4.1))       # 盖沿
    painter.drawLine(point(6.3, 2.3), point(9.7, 2.3))        # 提手
    # 桶身画成上宽下窄的梯形，比矩形更像垃圾桶；18px 下不画竖纹，否则会糊成一根
    body = QPainterPath(point(5.3, 5.9))
    body.lineTo(point(10.7, 5.9))
    body.lineTo(point(9.9, 14.0))
    body.lineTo(point(6.1, 14.0))
    body.closeSubpath()
    painter.drawPath(body)
    painter.end()
    pix.setDevicePixelRatio(scale)
    return QIcon(pix)


class TrashButton(QToolButton):
    """卡片右上角的删除按钮：默认灰，悬停变红。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("trashBtn")
        self.setCursor(Qt.PointingHandCursor)
        self.setAutoRaise(True)
        self.setFixedSize(28, 28)
        self.setIconSize(QSize(18, 18))
        self._idle = trash_icon(18, theme.MUTED)
        self._hover = trash_icon(18, theme.RED)
        self.setIcon(self._idle)

    def enterEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        self.setIcon(self._hover)
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        self.setIcon(self._idle)
        super().leaveEvent(event)


class CoverLabel(QLabel):
    """封面：默认按宽度铺满并居中裁切；full=True 时按比例显示完整图。"""

    def __init__(self, full: bool = False, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.full = full
        # heightForWidth 让布局先算出 16:9 高度再排版；在 resizeEvent 里改高度
        # 会让下面的名字行压在封面上。
        if full:
            policy = QSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
            policy.setHeightForWidth(True)
            self.setSizePolicy(policy)
        else:
            self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)

    def hasHeightForWidth(self) -> bool:  # noqa: N802 - Qt 命名
        return self.full

    def heightForWidth(self, width: int) -> int:  # noqa: N802 - Qt 命名
        height = max(90, round(width * 9 / 16))
        # 展开后卡片横跨两列，按 16:9 会把封面撑到 600px 高、把设置挤出屏幕；
        # 这种宽卡限制封面高度，整张图仍完整显示（两边留一点空白）。
        return min(height, 280) if width > 720 else height

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        pix = self.pixmap()
        if pix is None or pix.isNull():
            super().paintEvent(event)
            return
        size = self.size()
        if self.full:
            # 高度随宽度走 16:9，整张图完整显示、不裁切。
            scaled = pix.scaled(size, Qt.KeepAspectRatio, Qt.SmoothTransformation)
            x = (size.width() - scaled.width()) // 2
            y = (size.height() - scaled.height()) // 2
            source = scaled
        else:
            # 自己算放大倍数：Qt 的 KeepAspectRatioByExpanding 在极扁目标下
            # 只按高度缩放，宽度填不满。
            scale = max(size.width() / pix.width(), size.height() / pix.height())
            scaled = pix.scaled(
                max(size.width(), int(pix.width() * scale)),
                max(size.height(), int(pix.height() * scale)),
                Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
            x = (scaled.width() - size.width()) // 2
            y = (scaled.height() - size.height()) // 2
            source = scaled.copy(x, y, size.width(), size.height())
            x = y = 0
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        clip = QPainterPath()
        clip.addRoundedRect(0, 0, size.width(), size.height(), 8, 8)
        painter.setClipPath(clip)
        painter.drawPixmap(x, y, source)
        painter.end()


class ClickableHeader(QFrame):
    """卡片顶部可点击区域：点封面 / 名字都能展开或收起设置。"""

    clicked = Signal()

    def mousePressEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if event.button() == Qt.LeftButton:
            self.clicked.emit()
        super().mousePressEvent(event)


class ModeSwitch(QFrame):
    """二选一的开关式分段控件（Easy / Pro），比下拉框一眼可见。"""

    modeChanged = Signal(str)

    def __init__(self, options: Sequence[tuple[str, str]],
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("modeSwitch")
        self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        row = QHBoxLayout(self)
        row.setContentsMargins(2, 2, 2, 2)
        row.setSpacing(2)
        self._buttons: dict[str, QPushButton] = {}
        group = QButtonGroup(self)
        group.setExclusive(True)
        for value, text in options:
            btn = QPushButton(text)
            btn.setObjectName("switchSeg")
            btn.setCheckable(True)
            btn.setCursor(Qt.PointingHandCursor)
            btn.setFixedHeight(24)
            row.addWidget(btn)
            group.addButton(btn)
            self._buttons[value] = btn
            btn.clicked.connect(lambda _checked=False, v=value: self.modeChanged.emit(v))
        self._buttons[options[0][0]].setChecked(True)

    def mode(self) -> str:
        for value, btn in self._buttons.items():
            if btn.isChecked():
                return value
        return ""

    def set_mode(self, value: str) -> None:
        btn = self._buttons.get(value)
        if btn is not None and not btn.isChecked():
            btn.setChecked(True)
            # 程序切换（测试或恢复状态）也要通知面板，click 信号这时不会触发。
            self.modeChanged.emit(value)


class CollapseButton(QToolButton):
    """折叠按钮：展开时是 ▾，收起后变 ▸。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("collapseBtn")
        self.setCursor(Qt.PointingHandCursor)
        self.setAutoRaise(True)
        self.setToolButtonStyle(Qt.ToolButtonTextOnly)
        self.setCheckable(True)
        self.setChecked(True)
        self.setFixedSize(26, 26)
        self.setText("▾")
        self.setToolTip("收起 / 展开这个插件")
        self.toggled.connect(self.sync)

    def sync(self, expanded: bool) -> None:
        self.setText("▾" if expanded else "▸")
        self.setToolTip("收起这个插件" if expanded else "展开这个插件")



def label(text: str, kind: str = "muted", wrap: bool = False,
          parent: QWidget | None = None) -> QLabel:
    lbl = QLabel(text, parent)
    lbl.setObjectName(kind)
    lbl.setWordWrap(wrap)
    return lbl


class Row(QWidget):
    """水平排列的一组控件。"""

    def __init__(self, *widgets: QWidget, spacing: int = 10, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        box = QHBoxLayout(self)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(spacing)
        for widget in widgets:
            box.addWidget(widget)
        box.addStretch(1)
