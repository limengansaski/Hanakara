"""Miuix 风格基础控件。"""
from __future__ import annotations

import math

from PySide6.QtCore import (
    QEasingCurve, QEvent, QRectF, QSize, Qt, QTimer, QVariantAnimation, Signal,
)
from PySide6.QtGui import QBrush, QColor, QFont, QFontMetrics, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QFrame, QLabel, QPlainTextEdit, QPushButton, QButtonGroup, QHBoxLayout,
    QSizePolicy, QVBoxLayout, QWidget,
)

from . import theme
from .icons import paint_icon
from .theme import C


def _blend_color(base: str | None, target: str, t: float) -> QColor | None:
    """在常态底色与悬停底色之间按动画进度 [0, 1] 线性插值。"""
    t = max(0.0, min(1.0, float(t)))
    c2 = QColor(target)
    if not base:
        if t <= 0.0:
            return None
        return QColor(c2.red(), c2.green(), c2.blue(), int(round(c2.alpha() * t)))
    c1 = QColor(base)
    if t <= 0.0:
        return c1
    if t >= 1.0:
        return c2
    return QColor(
        int(round(c1.red() + (c2.red() - c1.red()) * t)),
        int(round(c1.green() + (c2.green() - c1.green()) * t)),
        int(round(c1.blue() + (c2.blue() - c1.blue()) * t)),
        int(round(c1.alpha() + (c2.alpha() - c1.alpha()) * t)),
    )


class PillButton(QPushButton):
    """自绘圆角矩形按钮，带平滑悬停渐变动画。"""

    KINDS = {
        # bg, fg, border, hover, pressed, disabled_bg, disabled_fg
        "primary": ("#3482FF", "#FFFFFF", None, "#2A72E8", "#2364D2", "#E4E8F0", "#A7AFBE"),
        "secondary": ("#F2F3F5", "#2A2F3A", None, "#E9EBEF", "#E0E3E9", "#F5F6F9", "#B3B9C4"),
        "danger": ("#EF555B", "#FFFFFF", None, "#DC4349", "#C93A3F", "#F5D7D8", "#FFFFFF"),
        "ghost": (None, "#5F6673", None, "#F0F1F4", "#E6E8ED", None, "#B3B9C4"),
        "window": (None, "#5F6673", None, "#EDEFF3", "#E2E5EB", None, "#C2C7D0"),
        "close": (None, "#5F6673", None, "#FDE7E7", "#F9D6D6", None, "#C2C7D0"),
    }

    def __init__(self, text: str, kind: str = "primary",
                 radius: int | None = None, icon: str | None = None):
        super().__init__(text)
        self.kind = kind
        self._radius = radius
        self._icon = icon
        self._hover_t = 0.0
        self._hover_anim = QVariantAnimation(self)
        self._hover_anim.setDuration(120)
        self._hover_anim.setEasingCurve(QEasingCurve.OutCubic)
        self._hover_anim.valueChanged.connect(self._on_hover_anim)
        self.setCursor(Qt.PointingHandCursor)
        self.setFlat(True)
        self.setFocusPolicy(Qt.NoFocus)
        self.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Fixed)
        if kind in ("window", "close"):
            self.setFixedSize(28, 28)
        elif kind in ("primary", "secondary", "danger"):
            self.setMinimumHeight(36)
        else:
            self.setMinimumHeight(30)

    def set_kind(self, kind: str) -> None:
        k = kind.lower()
        if k in self.KINDS and k != self.kind:
            self.kind = k
            self.update()

    def _on_hover_anim(self, val) -> None:
        self._hover_t = float(val)
        self.update()

    def _animate_hover(self, target: float) -> None:
        if not self.isVisible():
            self._hover_t = float(target)
            self.update()
            return
        self._hover_anim.stop()
        self._hover_anim.setStartValue(float(self._hover_t))
        self._hover_anim.setEndValue(float(target))
        self._hover_anim.start()

    def enterEvent(self, event):  # noqa: N802
        self._animate_hover(1.0)
        super().enterEvent(event)

    def leaveEvent(self, event):  # noqa: N802
        self._animate_hover(0.0)
        super().leaveEvent(event)

    def sizeHint(self):  # noqa: N802
        if self.kind in ("window", "close"):
            return QSize(28, 28)
        fm = QFontMetrics(self.font())
        pad = 44 if self.kind in ("primary", "secondary", "danger") else 24
        width = fm.horizontalAdvance(self.text()) + pad
        if self._icon:
            width += 22
        return QSize(max(width, 56), self.minimumHeight() or 34)

    def paintEvent(self, _e):  # noqa: N802
        if self.width() <= 2 or self.height() <= 2:
            return
        bg, fg, border, hover, press, dis_bg, dis_fg = self.KINDS.get(
            self.kind, self.KINDS["primary"])
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)

        r = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        radius = self._radius if self._radius is not None else 15
        radius = max(1.0, min(float(radius), r.width() / 2 - 0.5, r.height() / 2 - 0.5))
        path = QPainterPath()
        path.addRoundedRect(r, radius, radius)

        enabled = self.isEnabled()
        if not enabled:
            fill = QColor(dis_bg) if dis_bg else None
            text_color = QColor(dis_fg)
        else:
            if self.isDown():
                fill = QColor(press)
            else:
                t = max(self._hover_t, 1.0 if self.underMouse() and self._hover_anim.state() != QVariantAnimation.Running else 0.0)
                fill = _blend_color(bg, hover, t)
            text_color = QColor(fg)

        if fill is not None:
            p.fillPath(path, QBrush(fill))
        if border and enabled:
            p.setPen(QPen(QColor(border), 1))
            p.drawPath(path)

        p.setPen(text_color)
        p.setFont(self.font())
        text = self.text()
        fm = QFontMetrics(self.font())
        tw = fm.horizontalAdvance(text)
        icon_w = 16.0 if self._icon else 0.0
        gap = 7.0 if (self._icon and text) else 0.0
        total = icon_w + gap + tw
        x = (self.width() - total) / 2.0
        if self._icon:
            paint_icon(p, self._icon,
                       QRectF(x, (self.height() - 16) / 2.0, 16, 16),
                       text_color.name() if text_color.alpha() else "#5F6673",
                       1.55)
        if text:
            tr = QRectF(x + icon_w + gap, 0, tw + 2, float(self.height()))
            p.drawText(tr, Qt.AlignVCenter | Qt.AlignLeft, text)
        p.end()


class EditorFrame(QFrame):
    """圆角输入框容器：QPlainTextEdit 的 viewport 会盖住圆角，所以用外层 Frame 画背景。

    友好模式下左侧多一列时间；两列共用同一字体与滚动条，保证逐行对齐。
    """

    RADIUS = 14

    def __init__(self, placeholder: str = ""):
        super().__init__()
        self.setObjectName("EditorFrame")
        self.gutter = QPlainTextEdit(self)
        self.gutter.setObjectName("TimeGutter")
        self.gutter.setReadOnly(True)
        self.gutter.setFrameShape(QFrame.NoFrame)
        self.gutter.setFocusPolicy(Qt.NoFocus)
        self.gutter.setFixedWidth(64)
        self.gutter.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.gutter.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.gutter.setLineWrapMode(QPlainTextEdit.NoWrap)
        opt = self.gutter.document().defaultTextOption()
        opt.setAlignment(Qt.AlignRight)
        self.gutter.document().setDefaultTextOption(opt)
        self.gutter.setStyleSheet(
            "QPlainTextEdit { background: transparent; border: none; padding: 0;"
            " color: #A6ABB5; font-family: Consolas, 'Cascadia Mono', monospace;"
            " font-size: 12.5px; }")
        self.gutter.hide()

        self.editor = QPlainTextEdit(self)
        self.editor.setObjectName("InnerEditor")
        self.editor.setFrameShape(QFrame.NoFrame)
        self.editor.setPlaceholderText(placeholder)
        self.editor.setStyleSheet(
            "QPlainTextEdit { background: transparent; border: none; padding: 0; }")
        self.editor.viewport().setAutoFillBackground(False)
        self.editor.installEventFilter(self)
        self.setFocusProxy(self.editor)

        lay = QHBoxLayout(self)
        lay.setContentsMargins(12, 10, 12, 10)
        lay.setSpacing(8)
        lay.addWidget(self.gutter)
        lay.addWidget(self.editor, 1)

        mono = QFont(theme.pick_font(theme.MONO_STACK), 10)
        self.editor.setFont(mono)
        self.gutter.setFont(mono)
        self.gutter.setStyleSheet(
            "QPlainTextEdit { background: transparent; border: none;"
            " padding: 0; color: #A6ABB5; }")

        self.editor.verticalScrollBar().valueChanged.connect(
            self.gutter.verticalScrollBar().setValue)

    def show_gutter(self, lines: list[str]) -> None:
        fm = QFontMetrics(self.gutter.font())
        widest = max((fm.horizontalAdvance(line) for line in lines),
                     default=fm.horizontalAdvance("00:00.000"))
        margin = int(math.ceil(self.gutter.document().documentMargin() * 2))
        self.gutter.setFixedWidth(max(44, widest + margin + 6))
        self.gutter.setPlainText("\n".join(lines))
        self.gutter.show()
        self.editor.setLineWrapMode(QPlainTextEdit.NoWrap)

    def hide_gutter(self) -> None:
        self.gutter.hide()
        self.editor.setLineWrapMode(QPlainTextEdit.WidgetWidth)

    def eventFilter(self, obj, event):  # noqa: N802
        if obj is self.editor and event.type() in (QEvent.FocusIn, QEvent.FocusOut,
                                                   QEvent.Enter, QEvent.Leave):
            self.update()
        return super().eventFilter(obj, event)

    def paintEvent(self, _e):  # noqa: N802
        if self.width() <= 2 or self.height() <= 2:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        rad = max(1.0, min(self.RADIUS, r.width() / 2 - 0.5, r.height() / 2 - 0.5))
        path = QPainterPath()
        path.addRoundedRect(r, rad, rad)
        focused = self.editor.hasFocus()
        p.fillPath(path, QColor("#FFFFFF") if focused else QColor("#F5F6F8"))
        if self.gutter.isVisible():
            x = self.gutter.geometry().right() + 5
            p.setPen(QPen(QColor("#E6E9EF"), 1))
            p.drawLine(int(x), int(r.top() + 6), int(x), int(r.bottom() - 6))
        if focused:
            p.setPen(QPen(QColor("#D7E3FF"), 1.2))
            p.drawPath(path)
        elif self.underMouse():
            p.setPen(QPen(QColor("#E8EBF0"), 1))
            p.drawPath(path)
        p.end()


def button(text: str, kind: str = "Primary", icon: str | None = None) -> PillButton:
    return PillButton(text, kind.lower(), icon=icon)


def hbox(*widgets, spacing: int = 8) -> QWidget:
    w = QWidget()
    lay = QHBoxLayout(w)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.setSpacing(spacing)
    for item in widgets:
        if isinstance(item, int):
            lay.addStretch(item)
        else:
            lay.addWidget(item)
    return w


class Chip(QLabel):
    def __init__(self, text: str = "", variant: str = "normal"):
        super().__init__(text)
        self.setObjectName("Chip")
        self.set_variant(variant)
        self.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Fixed)

    def set_variant(self, variant: str) -> None:
        self.setProperty("variant", "" if variant == "normal" else variant)
        self.style().unpolish(self)
        self.style().polish(self)


class Card(QFrame):
    """HyperOS 3 卡片：22px 圆角、极浅纸面渐变、1px 发丝边。"""

    RADIUS = 20

    def __init__(self, title: str | None = None, desc: str | None = None, parent=None):
        super().__init__(parent)
        self.setObjectName("Card")
        self.v = QVBoxLayout(self)
        self.v.setContentsMargins(20, 18, 20, 20)
        self.v.setSpacing(10)
        self.head = None
        if title:
            head = QHBoxLayout()
            head.setSpacing(10)
            t = QLabel(title)
            t.setObjectName("CardTitle")
            head.addWidget(t)
            head.addStretch(1)
            self.v.addLayout(head)
            self.head = head
        if desc:
            d = QLabel(desc)
            d.setObjectName("CardDesc")
            d.setWordWrap(True)
            self.v.addWidget(d)

    def paintEvent(self, _e):  # noqa: N802
        if self.width() <= 2 or self.height() <= 2:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        rad = max(1.0, min(self.RADIUS, r.width() / 2 - 0.5, r.height() / 2 - 0.5))
        path = QPainterPath()
        path.addRoundedRect(r, rad, rad)
        p.fillPath(path, QColor("#FFFFFF"))
        p.end()


STEP_ICONS = {
    "edit": "import",
    "reading": "annotate",
    "autoalign": "waveform",
    "align": "timing",
    "sub": "template",
    "render": "render",
}


class StepIcon(QWidget):
    """侧栏步骤图标：Miuix 圆角方块 + 手绘细线图标。"""

    def __init__(self, name: str):
        super().__init__()
        self.name = name or "file"
        self._active = False
        self._status = "pending"
        self.setFixedSize(30, 30)

    def set_active(self, on: bool) -> None:
        self._active = bool(on)
        self.update()

    def set_status(self, status: str) -> None:
        self._status = status
        self.update()

    def paintEvent(self, _e):  # noqa: N802
        if self.width() <= 2:
            return
        if self._active:
            bg, fg = C["accent"], "#FFFFFF"
        elif self._status == "done":
            bg, fg = "#E9F7EF", "#2FAE63"
        elif self._status in ("stale", "draft"):
            bg, fg = "#FFF4E3", "#D98A18"
        elif self._status == "failed":
            bg, fg = "#FDECEC", "#D9534F"
        elif self._status == "running":
            bg, fg = C["accent_soft"], C["accent"]
        else:
            bg, fg = "#F1F3F7", "#8A93A3"
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        box = QRectF(0, 0, 30, 30)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(bg))
        p.drawRoundedRect(box, 9, 9)
        paint_icon(p, self.name, QRectF(6.5, 6.5, 17, 17), fg, 1.6)
        p.end()


class StepItem(QFrame):
    clicked = Signal(str)

    def __init__(self, key: str, num: str, title: str, desc: str):
        super().__init__()
        self.key = key
        self.setObjectName("StepItem")
        self.setCursor(Qt.PointingHandCursor)
        self.setFixedHeight(64)

        lay = QHBoxLayout(self)
        lay.setContentsMargins(12, 8, 12, 8)
        lay.setSpacing(10)

        self.icon = StepIcon(STEP_ICONS.get(key, "file"))
        self.icon.setToolTip(f"第 {num} 步")
        lay.addWidget(self.icon, 0, Qt.AlignVCenter)
        self._paint_num(False)

        col = QVBoxLayout()
        col.setSpacing(1)
        self.title = QLabel(title)
        self.title.setObjectName("StepTitle")
        self.desc = QLabel(desc)
        self.desc.setObjectName("StepDesc")
        col.addWidget(self.title)
        col.addWidget(self.desc)
        lay.addLayout(col, 1)

        self.dot = QLabel()
        self.dot.setFixedSize(8, 8)
        lay.addWidget(self.dot, 0, Qt.AlignTop)
        self.set_status("pending")

    def mousePressEvent(self, event):  # noqa: N802
        if event.button() == Qt.LeftButton:
            self.clicked.emit(self.key)
        super().mousePressEvent(event)

    def set_active(self, on: bool) -> None:
        self.setProperty("active", "true" if on else "false")
        self.style().unpolish(self)
        self.style().polish(self)
        self.icon.set_active(on)

    def _paint_num(self, _on: bool) -> None:
        # 编号保留在 tooltip 里；视觉上换成 Miuix 图标方块
        return

    def set_status(self, status: str) -> None:
        color = {
            "pending": "#C9CED8", "running": C["accent"], "done": C["ok"],
            "draft": C["warn"], "stale": C["warn"], "failed": C["bad"],
        }.get(status, "#C9CED8")
        self.dot.setStyleSheet(f"background:{color}; border-radius:4px;")
        self.icon.set_status(status)


class Segmented(QFrame):
    """HyperOS 3 通用分段/页签选择器：自绘胶囊轨道 + 滑动白色选中药丸。"""

    SIZE_HEIGHTS = {"sm": 32, "md": 36}

    changed = Signal(str)
    indexChanged = Signal(int)

    def __init__(self, options: list[str], current: str, *, size: str = "md"):
        super().__init__()
        self.setObjectName("SegBox")
        self.setAttribute(Qt.WA_StyledBackground, False)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(3, 3, 3, 3)
        lay.setSpacing(2)
        self.group = QButtonGroup(self)
        self.group.setExclusive(True)
        self._hovered_btn: QPushButton | None = None
        self._last_hovered_btn: QPushButton | None = None
        self._hover_alpha = 0.0
        self._hover_anim = QVariantAnimation(self)
        self._hover_anim.setDuration(120)
        self._hover_anim.setEasingCurve(QEasingCurve.OutCubic)
        self._hover_anim.valueChanged.connect(self._on_hover_anim)
        self._pill_rect: QRectF | None = None
        self._pill_anim = QVariantAnimation(self)
        self._pill_anim.setDuration(140)
        self._pill_anim.setEasingCurve(QEasingCurve.OutCubic)
        self._pill_anim.valueChanged.connect(self._on_pill_anim)
        self.group.buttonToggled.connect(self._on_button_toggled)
        self.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Fixed)
        self._height = self.SIZE_HEIGHTS.get(size, 36)
        self.set_items(options, current)
        self.setFixedHeight(self._height)

    # ------------------------------------------------------------ API
    def _apply_button_style(self, b: QPushButton, h: int) -> None:
        compact = h <= 32
        pad = 12 if compact else 16
        size = 12 if compact else 12.5
        margin = 2 if compact else 3
        b.setStyleSheet(
            f"QPushButton#Segment {{ background: transparent; border: none;"
            f" padding: 0px {pad}px; font-size: {size}px; color: #6E7480; }}"
            "QPushButton#Segment:hover { color: #2A2F3A; }"
            "QPushButton#Segment:disabled { color: #B3B9C4; }"
            "QPushButton#Segment:checked { color: #1E2430; font-weight: 600; }")
        b.setFixedHeight(max(16, h - margin * 2))

    def set_items(self, options: list[str], current: str | None = None,
                  tooltips: list[str] | None = None) -> None:
        """动态重建分段选项，保持 Miuix 胶囊轨道与白色滑块风格一致。"""
        self._pill_anim.stop()
        self._hover_anim.stop()
        self._hovered_btn = None
        self._last_hovered_btn = None
        self._hover_alpha = 0.0
        self._last_checked_rect = None
        lay = self.layout()
        for old in list(self.group.buttons()):
            self.group.removeButton(old)
            if lay is not None:
                lay.removeWidget(old)
            old.hide()
            old.setParent(None)
            old.deleteLater()
        items = list(options)
        target = current if current in items else (items[0] if items else "")
        h = getattr(self, "_height", 38)
        for idx, opt in enumerate(items):
            b = QPushButton(opt)
            b.setObjectName("Segment")
            b.setCheckable(True)
            b.setCursor(Qt.PointingHandCursor)
            b.setChecked(opt == target)
            if tooltips and idx < len(tooltips) and tooltips[idx]:
                b.setToolTip(tooltips[idx])
            self._apply_button_style(b, h)
            b.installEventFilter(self)
            self.group.addButton(b, idx)
            if lay is not None:
                lay.addWidget(b)
            b.clicked.connect(lambda _=False, o=opt, i=idx: self._emit_selected(i, o))
        self.updateGeometry()
        self._snap_pill()

    def _emit_selected(self, idx: int, text: str) -> None:
        self.changed.emit(text)
        self.indexChanged.emit(idx)

    def set_size(self, size: str) -> None:
        self.setFixedHeight(self.SIZE_HEIGHTS.get(size, 36))

    def button(self, text: str) -> QPushButton | None:
        for b in self.group.buttons():
            if b.text() == text:
                return b
        return None

    def count(self) -> int:
        return len(self.group.buttons())

    def current(self) -> str:
        b = self.group.checkedButton()
        return b.text() if b is not None else ""

    def current_index(self) -> int:
        cid = self.group.checkedId()
        return cid if cid >= 0 else 0

    def set_current_index(self, index: int, *, emit: bool = False) -> bool:
        btn = self.group.button(int(index))
        if btn is None:
            return False
        btn.setChecked(True)
        self._snap_pill()
        if emit:
            self._emit_selected(int(index), btn.text())
        return True

    def currentIndex(self) -> int:  # noqa: N802
        return self.current_index()

    def setCurrentIndex(self, index: int) -> None:  # noqa: N802
        self.set_current_index(index, emit=False)

    def tabText(self, index: int) -> str:  # noqa: N802
        btn = self.group.button(int(index))
        return btn.text() if btn is not None else ""

    def set_current(self, text: str, emit: bool = False) -> bool:
        for b in self.group.buttons():
            if b.text() == text:
                b.setChecked(True)
                self._snap_pill()
                if emit:
                    idx = self.group.id(b)
                    self._emit_selected(idx, text)
                return True
        return False

    def setFixedHeight(self, h: int) -> None:  # noqa: N802
        self._height = int(h)
        super().setFixedHeight(h)
        compact = h <= 32
        margin = 2 if compact else 3
        lay = self.layout()
        if lay is not None:
            lay.setContentsMargins(margin, margin, margin, margin)
        for b in self.group.buttons():
            self._apply_button_style(b, h)
        self._snap_pill()

    # ------------------------------------------------------------ 内部
    def _snap_pill(self) -> None:
        self._pill_anim.stop()
        self._pill_rect = None
        self.update()

    def _on_pill_anim(self, value) -> None:
        if isinstance(value, QRectF):
            self._pill_rect = value
        self.update()

    def _on_button_toggled(self, btn, checked: bool) -> None:
        if not checked:
            return
        target = QRectF(btn.geometry())
        start = self._pill_rect
        if start is None:
            prev = getattr(self, "_last_checked_rect", None)
            start = prev
        self._last_checked_rect = target
        if (not self.isVisible() or start is None or start.isEmpty()
                or target.isEmpty() or start == target):
            self._snap_pill()
            return
        self._pill_anim.stop()
        self._pill_anim.setStartValue(QRectF(start))
        self._pill_anim.setEndValue(target)
        self._pill_anim.start()

    def _on_hover_anim(self, value) -> None:
        self._hover_alpha = float(value)
        self.update()

    def eventFilter(self, obj, event):  # noqa: N802
        t = event.type()
        if t == QEvent.Enter and isinstance(obj, QPushButton):
            self._hovered_btn = obj
            self._last_hovered_btn = obj
            if self.isVisible():
                self._hover_anim.stop()
                self._hover_anim.setStartValue(float(self._hover_alpha))
                self._hover_anim.setEndValue(1.0)
                self._hover_anim.start()
            else:
                self._hover_alpha = 1.0
                self.update()
        elif t == QEvent.Leave and obj is self._hovered_btn:
            self._hovered_btn = None
            if self.isVisible():
                self._hover_anim.stop()
                self._hover_anim.setStartValue(float(self._hover_alpha))
                self._hover_anim.setEndValue(0.0)
                self._hover_anim.start()
            else:
                self._hover_alpha = 0.0
                self.update()
        return super().eventFilter(obj, event)

    def resizeEvent(self, event):  # noqa: N802
        super().resizeEvent(event)
        self._snap_pill()

    def showEvent(self, event):  # noqa: N802
        super().showEvent(event)
        self._snap_pill()
        b = self.group.checkedButton()
        if b is not None:
            self._last_checked_rect = QRectF(b.geometry())

    def paintEvent(self, _e):  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        track = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        tr = min(15.0, track.height() / 2.0)
        p.setPen(QPen(QColor("#DFE3EC"), 0.8))
        p.setBrush(QColor("#ECEFF4"))
        p.drawRoundedRect(track, tr, tr)

        checked = self.group.checkedButton()
        hb = self._hovered_btn or (self._last_hovered_btn if self._hover_alpha > 0.01 else None)
        if hb is not None and hb is not checked and hb.isEnabled():
            r = QRectF(hb.geometry())
            if not r.isEmpty():
                hr = min(13.0, r.height() / 2.0)
                alpha = int(round(165 * max(0.0, min(1.0, self._hover_alpha))))
                if alpha > 0:
                    p.setPen(Qt.NoPen)
                    p.setBrush(QColor(255, 255, 255, alpha))
                    p.drawRoundedRect(r, hr, hr)

        if checked is not None:
            if (self._pill_anim.state() == QVariantAnimation.Running
                    and self._pill_rect is not None):
                rect = QRectF(self._pill_rect)
            else:
                rect = QRectF(checked.geometry())
            if not rect.isEmpty():
                rad = min(13.0, rect.height() / 2.0)
                p.setPen(Qt.NoPen)
                p.setBrush(QColor(18, 28, 45, 18))
                p.drawRoundedRect(rect.translated(0, 1.0), rad, rad)
                p.setPen(QPen(QColor("#E4E8F0"), 0.8))
                p.setBrush(QColor("#FFFFFF"))
                p.drawRoundedRect(rect, rad, rad)
        p.end()


class IssueRow(QFrame):
    def __init__(self, line: int, level: str, code: str, msg: str):
        super().__init__()
        self.setStyleSheet("background:#FAFBFD; border-radius:10px;")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(10, 7, 10, 7)
        lay.setSpacing(10)

        bar = QFrame()
        bar.setFixedWidth(3)
        color = {"error": C["bad"], "warn": C["warn"], "info": C["accent"]}.get(level, C["accent"])
        bar.setStyleSheet(f"background:{color}; border-radius:2px;")
        lay.addWidget(bar)

        ln = QLabel(f"L{line}")
        ln.setStyleSheet("color:#9AA0AB; font-size:11.5px;")
        ln.setFixedWidth(40)
        lay.addWidget(ln)

        code_l = QLabel(code)
        code_l.setStyleSheet("color:#9AA0AB; font-size:11.5px;")
        code_l.setFixedWidth(80)
        lay.addWidget(code_l)

        m = QLabel(msg)
        m.setStyleSheet("color:#4A5160; font-size:12px;")
        m.setWordWrap(True)
        lay.addWidget(m, 1)


class Toast(QWidget):
    """HyperOS 3 的「焦点通知」式胶囊提示，浮在标题栏下方。"""

    def __init__(self, parent):
        super().__init__(parent)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(18, 9, 18, 9)
        self.label = QLabel("")
        self.label.setStyleSheet("color:#2A2F3A; font-size:12.5px;")
        lay.addWidget(self.label)
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self.hide)
        self.hide()

    def show_text(self, text: str, ms: int = 2200) -> None:
        self.label.setText(text)
        self.adjustSize()
        self.reposition()
        self.show()
        self.raise_()
        self._timer.start(ms)

    def reposition(self) -> None:
        parent = self.parentWidget()
        if parent is None:
            return
        self.move(max(16, (parent.width() - self.width()) // 2), 6)

    def paintEvent(self, _e):  # noqa: N802
        if self.width() <= 2 or self.height() <= 2:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        rad = max(1.0, min(17.0, r.width() / 2 - 0.5, r.height() / 2 - 0.5))
        path = QPainterPath()
        path.addRoundedRect(r, rad, rad)
        p.fillPath(path, QColor(255, 255, 255, 248))
        p.setPen(QPen(QColor("#E4E8EF"), 1))
        p.drawPath(path)
        p.end()
