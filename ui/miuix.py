"""Miuix / HyperOS 3 风格表单控件：自绘 radio / check / combo / spin 与图标。"""
from __future__ import annotations

import time
import weakref

from PySide6.QtCore import QEvent, QPoint, QPointF, QRect, QRectF, QSize, Qt
from PySide6.QtGui import (
    QColor, QFont, QFontMetrics, QPainter, QPainterPath, QPalette, QPen,
)
from PySide6.QtWidgets import (
    QAbstractItemView, QAbstractSpinBox, QApplication, QCheckBox, QComboBox,
    QDoubleSpinBox, QFrame, QListWidget, QListWidgetItem, QRadioButton,
    QSizePolicy, QSpinBox, QStyle, QStyledItemDelegate, QVBoxLayout, QWidget,
)

from .icons import paint_icon
from .theme import C

_ACCENT = C["accent"]
_TEXT = "#2A2F3A"
_MUTED = "#9AA0AB"
_LINE = "#C7CBD3"


def _text_left() -> int:
    return 28


class IconLabel(QWidget):
    """固定大小的 Miuix 线性图标。"""

    def __init__(self, name: str, size: int = 18, color: str = "#5F6673"):
        super().__init__()
        self.name = name
        self.icon_size = size
        self.color = color
        self.setFixedSize(size, size)
        self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)

    def sizeHint(self) -> QSize:  # noqa: N802
        return QSize(self.icon_size, self.icon_size)

    def paintEvent(self, _e):  # noqa: N802
        p = QPainter(self)
        paint_icon(p, self.name, QRectF(0.8, 0.8, self.width() - 1.6,
                                        self.height() - 1.6),
                   self.color, 1.55)
        p.end()


class MiuixRadioButton(QRadioButton):
    """HyperOS 单选：20px 圆环，选中变实心蓝并留白点。"""

    def sizeHint(self) -> QSize:  # noqa: N802
        fm = QFontMetrics(self.font())
        return QSize(_text_left() + fm.horizontalAdvance(self.text()) + 6,
                     max(26, fm.height() + 8))

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        return self.sizeHint()

    def hitButton(self, pos) -> bool:  # noqa: N802
        return self.rect().contains(pos)

    def paintEvent(self, _e):  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        h = self.height()
        cy = h / 2
        d = 18.0
        box = QRectF(2.0, cy - d / 2, d, d)
        enabled = self.isEnabled()
        if self.isChecked():
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(_ACCENT if enabled else "#CDD6E8"))
            p.drawEllipse(box)
            p.setBrush(QColor("#FFFFFF"))
            inner = QRectF(box.center().x() - 3.4, box.center().y() - 3.4, 6.8, 6.8)
            p.drawEllipse(inner)
        else:
            border = "#B9C4DA" if enabled else "#E2E5EB"
            if enabled and self.underMouse():
                border = "#9FBBF5"
            p.setPen(QPen(QColor(border), 1.6))
            p.setBrush(QColor("#FFFFFF"))
            p.drawEllipse(box.adjusted(0.8, 0.8, -0.8, -0.8))
        p.setPen(QColor(_TEXT if enabled else _MUTED))
        p.setFont(self.font())
        p.drawText(QRectF(_text_left(), 0, self.width() - _text_left(), h),
                   Qt.AlignVCenter | Qt.AlignLeft, self.text())
        p.end()


class MiuixCheckBox(QCheckBox):
    """HyperOS 勾选：18px 圆角方块，选中蓝底白勾。"""

    def sizeHint(self) -> QSize:  # noqa: N802
        fm = QFontMetrics(self.font())
        return QSize(_text_left() + fm.horizontalAdvance(self.text()) + 6,
                     max(26, fm.height() + 8))

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        return self.sizeHint()

    def paintEvent(self, _e):  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        h = self.height()
        d = 18.0
        box = QRectF(2.0, (h - d) / 2, d, d)
        enabled = self.isEnabled()
        if self.isChecked():
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(_ACCENT if enabled else "#CDD6E8"))
            p.drawRoundedRect(box, 5.5, 5.5)
            pen = QPen(QColor("#FFFFFF"), 2.0, Qt.SolidLine, Qt.RoundCap,
                       Qt.RoundJoin)
            p.setPen(pen)
            path = QPainterPath(QPointF(box.left() + 4.4, box.top() + 9.4))
            path.lineTo(box.left() + 7.8, box.top() + 12.7)
            path.lineTo(box.left() + 13.7, box.top() + 5.2)
            p.drawPath(path)
        else:
            border = "#B9C4DA" if enabled else "#E2E5EB"
            if enabled and self.underMouse():
                border = "#9FBBF5"
            p.setPen(QPen(QColor(border), 1.6))
            p.setBrush(QColor("#FFFFFF"))
            p.drawRoundedRect(box.adjusted(0.8, 0.8, -0.8, -0.8), 5.0, 5.0)
        p.setPen(QColor(_TEXT if enabled else _MUTED))
        p.setFont(self.font())
        p.drawText(QRectF(_text_left(), 0, self.width() - _text_left(), h),
                   Qt.AlignVCenter | Qt.AlignLeft, self.text())
        p.end()


_COMBO_QSS = """
QComboBox {
    background: #F5F6F8;
    border: 1px solid #F5F6F8;
    border-radius: 10px;
    padding: 4px 28px 4px 12px;
    min-height: 20px;
    color: #1E2430;
}
QComboBox:hover {
    background: #EFF1F6;
    border: 1px solid #E5E8F0;
}
QComboBox:focus {
    background: #FFFFFF;
    border: 1px solid #C7D9FF;
}
QComboBox:disabled {
    background: #F5F6F8;
    color: #A6ACB8;
}
QComboBox::drop-down {
    subcontrol-origin: border;
    subcontrol-position: top right;
    width: 26px;
    border: none;
    background: transparent;
}
QComboBox::down-arrow {
    image: none;
    width: 0px;
    height: 0px;
}
QComboBox QLineEdit {
    background: transparent;
    border: none;
    padding: 0px;
    color: #1E2430;
}
"""

_POPUP_CARD_QSS = """
QFrame#MiuixComboPopupCard {
    background-color: #FFFFFF;
    border: 1px solid #E8EBF2;
    border-radius: 16px;
}
QListWidget#MiuixComboPopupList {
    background: transparent;
    border: none;
    outline: 0;
}
QListWidget#MiuixComboPopupList::item {
    background: transparent;
    border: none;
}
QScrollBar:vertical {
    background: transparent;
    width: 6px;
    margin: 4px 1px 4px 1px;
}
QScrollBar::handle:vertical {
    background: #D5DAE3;
    border-radius: 3px;
    min-height: 24px;
}
QScrollBar::handle:vertical:hover {
    background: #BFC6D4;
}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {
    height: 0px;
}
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {
    background: transparent;
}
"""

_SPIN_QSS = """
QSpinBox, QDoubleSpinBox { padding-right: 24px; }
QSpinBox::up-button, QSpinBox::down-button,
QDoubleSpinBox::up-button, QDoubleSpinBox::down-button {
    width: 0px; height: 0px; border: none; background: transparent;
}
"""


class _MiuixPopupItemDelegate(QStyledItemDelegate):
    """HyperOS 3 下拉选项行：圆角悬停胶囊 + 当前项蓝底高亮与对勾。"""

    ITEM_HEIGHT = 36

    def __init__(self, popup: "_MiuixComboPopup"):
        super().__init__(popup)
        self._popup_ref = weakref.ref(popup)

    def sizeHint(self, option, index) -> QSize:  # noqa: N802
        return QSize(max(120, option.rect.width()), self.ITEM_HEIGHT)

    def paint(self, painter: QPainter, option, index) -> None:  # noqa: N802
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.setRenderHint(QPainter.TextAntialiasing, True)

        popup = self._popup_ref()
        is_current = popup is not None and index.row() == popup._current_row
        hovered = bool(option.state & QStyle.State_MouseOver)
        kbd_focus = bool(option.state & QStyle.State_Selected)
        enabled = bool(option.state & QStyle.State_Enabled)

        pill = QRectF(option.rect).adjusted(2.0, 2.0, -2.0, -2.0)
        bg_color = None
        if is_current and hovered:
            bg_color = QColor("#E4EEFF")
        elif is_current:
            bg_color = QColor("#EEF4FF")
        elif (hovered or kbd_focus) and enabled:
            bg_color = QColor("#F4F6FA")

        if bg_color is not None:
            painter.setPen(Qt.NoPen)
            painter.setBrush(bg_color)
            painter.drawRoundedRect(pill, 10.0, 10.0)

        text_rect = QRectF(pill.left() + 12.0, pill.top(),
                           max(10.0, pill.width() - 42.0), pill.height())
        font = QFont(option.font)
        font.setWeight(QFont.DemiBold if is_current else QFont.Normal)
        painter.setFont(font)

        if not enabled:
            text_color = QColor("#B4BAC6")
        elif is_current:
            text_color = QColor(_ACCENT)
        else:
            text_color = QColor("#1E2430")
        painter.setPen(text_color)

        raw_text = str(index.data(Qt.DisplayRole) or "")
        elided = QFontMetrics(font).elidedText(
            raw_text, Qt.ElideRight, int(text_rect.width())
        )
        painter.drawText(text_rect, Qt.AlignVCenter | Qt.AlignLeft, elided)

        if is_current:
            cx = pill.right() - 16.0
            cy = pill.center().y()
            check_pen = QPen(QColor(_ACCENT), 2.0, Qt.SolidLine,
                             Qt.RoundCap, Qt.RoundJoin)
            painter.setPen(check_pen)
            painter.setBrush(Qt.NoBrush)
            path = QPainterPath(QPointF(cx - 4.5, cy + 0.2))
            path.lineTo(cx - 1.2, cy + 3.5)
            path.lineTo(cx + 5.0, cy - 3.3)
            painter.drawPath(path)

        painter.restore()


class _MiuixComboPopup(QFrame):
    """Miuix 无边框悬浮圆角下拉菜单卡片，带柔和阴影与自动宽度计算。"""

    SHADOW_L = 10
    SHADOW_T = 8
    SHADOW_R = 10
    SHADOW_B = 14
    CARD_PAD = 6
    MAX_VISIBLE = 8
    MAX_WIDTH = 480

    def __init__(self, combo: "MiuixComboBox"):
        super().__init__(
            combo,
            Qt.Popup | Qt.FramelessWindowHint | Qt.NoDropShadowWindowHint,
        )
        self._combo_ref = weakref.ref(combo)
        self._current_row = -1
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setStyleSheet(_POPUP_CARD_QSS)

        root = QVBoxLayout(self)
        root.setContentsMargins(
            self.SHADOW_L, self.SHADOW_T, self.SHADOW_R, self.SHADOW_B
        )
        root.setSpacing(0)

        self.card = QFrame(self)
        self.card.setObjectName("MiuixComboPopupCard")

        card_lay = QVBoxLayout(self.card)
        card_lay.setContentsMargins(
            self.CARD_PAD, self.CARD_PAD, self.CARD_PAD, self.CARD_PAD
        )
        card_lay.setSpacing(0)

        self.list_widget = QListWidget(self.card)
        self.list_widget.setObjectName("MiuixComboPopupList")
        self.list_widget.setFrameShape(QFrame.NoFrame)
        self.list_widget.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.list_widget.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.list_widget.setSelectionMode(QAbstractItemView.SingleSelection)
        self.list_widget.setMouseTracking(True)
        vp = self.list_widget.viewport()
        if vp is not None:
            vp.setMouseTracking(True)
            vp.setAttribute(Qt.WA_Hover, True)
        self._delegate = _MiuixPopupItemDelegate(self)
        self.list_widget.setItemDelegate(self._delegate)
        self.list_widget.itemClicked.connect(self._on_item_clicked)
        self.list_widget.installEventFilter(self)
        card_lay.addWidget(self.list_widget)
        root.addWidget(self.card)

    def eventFilter(self, obj, event):  # noqa: N802
        if obj is self.list_widget and event.type() == QEvent.KeyPress:
            key = event.key()
            if key == Qt.Key_Escape:
                self.hide()
                return True
            if key in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_Space):
                row = self.list_widget.currentRow()
                if row >= 0:
                    self._select_row(row)
                return True
        return super().eventFilter(obj, event)

    def _on_item_clicked(self, item: QListWidgetItem) -> None:
        if not (item.flags() & Qt.ItemIsEnabled):
            return
        row = self.list_widget.row(item)
        if row >= 0:
            self._select_row(row)

    def _select_row(self, row: int) -> None:
        combo = self._combo_ref()
        if combo is None:
            self.hide()
            return
        if not (0 <= row < combo.count()):
            self.hide()
            return
        item = self.list_widget.item(row)
        if item is not None and not (item.flags() & Qt.ItemIsEnabled):
            return
        combo.setCurrentIndex(row)
        combo.activated.emit(row)
        combo.textActivated.emit(combo.itemText(row))
        self.hide()

    def populate_and_show(self, combo: "MiuixComboBox") -> None:
        self.list_widget.clear()
        self.list_widget.setFont(combo.font())
        count = combo.count()
        model = combo.model()
        self._current_row = combo.currentIndex()

        bold_font = QFont(combo.font())
        bold_font.setWeight(QFont.DemiBold)
        fm = QFontMetrics(bold_font)
        lw_fm = self.list_widget.fontMetrics()
        app_fm = QFontMetrics(QApplication.font())
        max_text = 0

        for i in range(count):
            text = combo.itemText(i)
            w_t = max(
                fm.horizontalAdvance(text),
                lw_fm.horizontalAdvance(text),
                app_fm.horizontalAdvance(text),
            )
            max_text = max(max_text, w_t)
            lw_item = QListWidgetItem(text)
            if model is not None:
                flags = model.flags(model.index(i, 0))
                if not (flags & Qt.ItemIsEnabled):
                    lw_item.setFlags(lw_item.flags() & ~Qt.ItemIsEnabled)
            self.list_widget.addItem(lw_item)

        if 0 <= self._current_row < count:
            self.list_widget.setCurrentRow(self._current_row)
            self.list_widget.scrollToItem(
                self.list_widget.item(self._current_row),
                QAbstractItemView.PositionAtCenter,
            )

        max_vis = max(1, min(count, self.MAX_VISIBLE))
        scrollable = count > self.MAX_VISIBLE
        self.list_widget.setVerticalScrollBarPolicy(
            Qt.ScrollBarAsNeeded if scrollable else Qt.ScrollBarAlwaysOff
        )
        list_h = max_vis * _MiuixPopupItemDelegate.ITEM_HEIGHT
        card_h = list_h + self.CARD_PAD * 2 + 4
        padded_text = int(max_text * 1.15) + 16
        needed_w = (
            padded_text + 12 + 42 + self.CARD_PAD * 2
            + (14 if scrollable else 0)
        )
        card_w = max(combo.width(), min(self.MAX_WIDTH, needed_w))

        self.card.setFixedSize(card_w, card_h)
        self.setFixedSize(
            card_w + self.SHADOW_L + self.SHADOW_R,
            card_h + self.SHADOW_T + self.SHADOW_B,
        )

        anchor_bl = combo.mapToGlobal(QPoint(0, combo.height()))
        anchor_tl = combo.mapToGlobal(QPoint(0, 0))
        screen = combo.screen() or QApplication.primaryScreen()
        avail = screen.availableGeometry() if screen else QRect(0, 0, 1920, 1080)

        y = anchor_bl.y() + 4
        if (y + card_h > avail.bottom() - 6
                and anchor_tl.y() - 4 - card_h >= avail.top() + 6):
            y = anchor_tl.y() - 4 - card_h

        x = max(avail.left() + 6, min(anchor_bl.x(), avail.right() - card_w - 6))
        self.move(x - self.SHADOW_L, y - self.SHADOW_T)
        self.show()
        from . import anim
        anim.fade_in_window(self, duration_ms=120)
        self.list_widget.setFocus()

    def paintEvent(self, _event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        base = QRectF(self.card.geometry())
        # 多层柔和扩散阴影，避免 Qt.Popup 下 QGraphicsDropShadowEffect 离屏闪烁或异常
        for spread, dy, alpha in ((7.0, 5.0, 5), (5.0, 4.0, 8), (3.0, 3.0, 12), (1.5, 1.5, 16)):
            rect = base.adjusted(-spread, -spread + dy, spread, spread + dy)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(18, 28, 45, alpha))
            p.drawRoundedRect(rect, 16.0 + spread * 0.4, 16.0 + spread * 0.4)
        p.end()

    def hideEvent(self, event) -> None:  # noqa: N802
        combo = self._combo_ref()
        if combo is not None:
            combo._on_popup_closed()
        super().hideEvent(event)


class MiuixComboBox(QComboBox):
    """HyperOS 3 下拉框：Miuix 细线 chevron + 悬浮圆角卡片菜单。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._popup: _MiuixComboPopup | None = None
        self._popup_open = False
        self._popup_closed_at = 0.0
        self.setStyleSheet(_COMBO_QSS)
        view = self.view()
        if view is not None:
            view.setAutoFillBackground(True)
            pal = view.palette()
            pal.setColor(QPalette.Base, QColor("#FFFFFF"))
            pal.setColor(QPalette.Window, QColor("#FFFFFF"))
            pal.setColor(QPalette.Text, QColor("#1E2430"))
            view.setPalette(pal)

    def sizeHint(self) -> QSize:  # noqa: N802
        base = super().sizeHint()
        fm = self.fontMetrics()
        max_w = max((fm.horizontalAdvance(self.itemText(i)) for i in range(self.count())), default=0)
        return QSize(max(base.width() + 16, max_w + 50), base.height())

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        base = super().minimumSizeHint()
        return QSize(base.width() + 14, base.height())

    def _set_popup_state(self, opened: bool) -> None:
        self._popup_open = opened
        self.update()

    def _on_popup_closed(self) -> None:
        if self._popup_open:
            self._popup_closed_at = time.monotonic()
            self._set_popup_state(False)

    def showPopup(self) -> None:  # noqa: N802
        if self.count() == 0 or not self.isEnabled():
            return
        if self._popup is None:
            self._popup = _MiuixComboPopup(self)
        self._set_popup_state(True)
        self._popup.populate_and_show(self)

    def hidePopup(self) -> None:  # noqa: N802
        if self._popup is not None and self._popup.isVisible():
            self._popup.hide()
        self._on_popup_closed()

    def wheelEvent(self, event) -> None:  # noqa: N802
        event.ignore()

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.LeftButton:
            if time.monotonic() - self._popup_closed_at < 0.18:
                event.accept()
                return
            if not self.isEditable() or event.position().x() >= self.width() - 28:
                self.showPopup()
                event.accept()
                return
        super().mousePressEvent(event)

    def paintEvent(self, e):  # noqa: N802
        super().paintEvent(e)
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        if self._popup_open and self.isEnabled():
            p.setPen(QPen(QColor("#C7D9FF"), 1.2))
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(QRectF(self.rect()).adjusted(0.6, 0.6, -0.6, -0.6), 10.0, 10.0)
        if not self.isEnabled():
            color = "#C7CBD3"
        elif self._popup_open:
            color = _ACCENT
        else:
            color = "#8A909C"
        p.setPen(QPen(QColor(color), 1.7, Qt.SolidLine, Qt.RoundCap,
                      Qt.RoundJoin))
        cx = self.width() - 14.0
        cy = self.height() / 2.0
        if self._popup_open:
            path = QPainterPath(QPointF(cx - 4.0, cy + 2.0))
            path.lineTo(cx, cy - 2.4)
            path.lineTo(cx + 4.0, cy + 2.0)
        else:
            path = QPainterPath(QPointF(cx - 4.0, cy - 2.0))
            path.lineTo(cx, cy + 2.4)
            path.lineTo(cx + 4.0, cy - 2.0)
        p.drawPath(path)
        p.end()


class _MiuixSpinMixin:
    """自绘右侧 ^ / v 双箭头的共同行为（QSpinBox 与 QDoubleSpinBox 共用）。

    原生按钮全部隐藏，命中区域与绘制区域一一对应；滚轮永远不改值。
    由于 ignore() 后事件仍会冒泡到父 QScrollArea，滚轮仍能滚动外层表单。
    """

    def _setup_miuix_spin(self) -> None:
        self.setButtonSymbols(QAbstractSpinBox.NoButtons)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.StrongFocus)
        self._hover = 0  # -1 up, 1 down
        self.setStyleSheet(_SPIN_QSS)

    def wheelEvent(self, event) -> None:  # noqa: N802
        event.ignore()

    def _zone(self, pos) -> int:
        if pos.x() < self.width() - 22:
            return 0
        return -1 if pos.y() < self.height() / 2 else 1

    def paintEvent(self, e):  # noqa: N802
        super().paintEvent(e)
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        enabled = self.isEnabled()
        if enabled and self._hover:
            cy = self.height() / 2 + (self._hover * self.height() / 4)
            box = QRectF(self.width() - 21, cy - self.height() / 4 + 1,
                         19, self.height() / 2 - 2)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor("#EEF3FF"))
            p.drawRoundedRect(box, 6, 6)
        color = "#7C8492" if enabled else "#C7CBD3"
        p.setPen(QPen(QColor(color), 1.6, Qt.SolidLine, Qt.RoundCap,
                      Qt.RoundJoin))
        cx = self.width() - 11.5
        cy = self.height() / 2.0
        up = QPainterPath(QPointF(cx - 3.6, cy - 3.0))
        up.lineTo(cx, cy - 6.6)
        up.lineTo(cx + 3.6, cy - 3.0)
        p.drawPath(up)
        down = QPainterPath(QPointF(cx - 3.6, cy + 3.0))
        down.lineTo(cx, cy + 6.6)
        down.lineTo(cx + 3.6, cy + 3.0)
        p.drawPath(down)
        p.end()

    def mousePressEvent(self, event):  # noqa: N802
        if event.button() == Qt.LeftButton:
            zone = self._zone(event.position().toPoint())
            if zone:
                if zone < 0:
                    self.stepUp()
                else:
                    self.stepDown()
                event.accept()
                return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):  # noqa: N802
        zone = self._zone(event.position().toPoint())
        if zone != self._hover:
            self._hover = zone
            self.update()
        super().mouseMoveEvent(event)

    def leaveEvent(self, event):  # noqa: N802
        self._hover = 0
        self.update()
        super().leaveEvent(event)


class MiuixSpinBox(_MiuixSpinMixin, QSpinBox):
    """去掉系统上下小按钮，右侧自绘两条 chevron；点击可加减。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._setup_miuix_spin()


class MiuixDoubleSpinBox(_MiuixSpinMixin, QDoubleSpinBox):
    """QDoubleSpinBox 的 Miuix 版本：与 MiuixSpinBox 完全相同的箭头/热区/滚轮策略。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._setup_miuix_spin()
