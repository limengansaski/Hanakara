"""统一 Miuix 无边框弹窗基类与消息/确认/输入弹窗工具。"""
from __future__ import annotations

import sys
from pathlib import Path

from PySide6.QtCore import QEvent, QObject, Qt
from PySide6.QtWidgets import (
    QDialog, QFrame, QHBoxLayout, QLabel, QLineEdit, QPushButton, QSizeGrip,
    QVBoxLayout, QWidget,
)

from . import anim, theme
from .theme import C
from .widgets import button


def _resource_dir() -> Path:
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))
    for candidate in (base / "resources",
                      Path(__file__).resolve().parent.parent / "resources"):
        if (candidate / "chevron_down.png").is_file():
            return candidate
    return Path(__file__).resolve().parent.parent / "resources"


def dialog_qss() -> str:
    res = _resource_dir().as_posix()
    return f"""
QFrame#Root {{
    background: #F2F3F7;
    border: 1px solid #E5E8F0;
    border-radius: 20px;
}}
QFrame#DialogCard {{
    background: #FFFFFF;
    border: 1px solid #E8EBF2;
    border-radius: 20px;
}}
QLabel#MiuixDlgTitle {{
    font-size: 16px;
    font-weight: 700;
    color: #14161A;
}}
QLabel#MiuixDlgSub {{
    font-size: 11.5px;
    color: #8A8F99;
}}
QGroupBox {{
    background: #FFFFFF;
    border: 1px solid #EAEDF3;
    border-radius: 14px;
    margin-top: 10px;
    padding: 12px 10px 10px 10px;
    font-weight: 600;
    color: #2A2F3A;
}}
QGroupBox::title {{
    subcontrol-origin: margin;
    subcontrol-position: top left;
    left: 12px;
    padding: 0 6px;
    color: #4A5160;
    background: #FFFFFF;
}}
QListWidget {{
    background: #FFFFFF;
    border: 1px solid #EAEDF3;
    border-radius: 14px;
    padding: 4px;
    outline: none;
}}
QListWidget::item {{
    padding: 4px 10px;
    border-radius: 9px;
    color: #1E2430;
}}
QListWidget::item:hover:!selected {{
    background: #F3F6FC;
}}
QListWidget::item:selected {{
    background: #EAF1FF;
    color: #1D5FD1;
    font-weight: 600;
}}
QTableWidget {{
    background: #FFFFFF;
    border: 1px solid #EAEDF3;
    border-radius: 14px;
    outline: none;
    gridline-color: #EEF0F5;
}}
QHeaderView::section {{
    background: #F7F8FA;
    border: none;
    border-bottom: 1px solid #ECEEF3;
    color: #7E8594;
    font-size: 11.5px;
    font-weight: 600;
    padding: 6px 8px;
}}
QComboBox, QSpinBox, QDoubleSpinBox {{
    background: #F5F6F8;
    border: 1px solid #F5F6F8;
    border-radius: 10px;
    padding: 4px 24px 4px 10px;
    min-height: 20px;
    color: #1E2430;
}}
QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus {{
    border: 1px solid #D7E3FF;
    background: #FFFFFF;
}}
QSpinBox::up-button, QDoubleSpinBox::up-button {{
    subcontrol-origin: border;
    subcontrol-position: top right;
    width: 20px;
    height: 50%;
    border: none;
    background: transparent;
}}
QSpinBox::down-button, QDoubleSpinBox::down-button {{
    subcontrol-origin: border;
    subcontrol-position: bottom right;
    width: 20px;
    height: 50%;
    border: none;
    background: transparent;
}}
QSpinBox::up-arrow, QDoubleSpinBox::up-arrow {{
    image: url("{res}/chevron_up.png");
    width: 8px;
    height: 5px;
}}
QSpinBox::down-arrow, QDoubleSpinBox::down-arrow {{
    image: url("{res}/chevron_down.png");
    width: 8px;
    height: 5px;
}}
QToolButton {{
    background: #FFFFFF;
    border: 1px solid #E3E6EC;
    border-radius: 9px;
    color: #4A5160;
    font-size: 11px;
}}
QToolButton:hover {{
    background: #F3F6FC;
    border-color: #C7D7F5;
    color: #1D5FD1;
}}
QToolButton:disabled {{
    color: #C0C5CE;
    background: #F5F6F8;
}}
QPushButton#Danger {{
    background: #EF555B;
    color: #FFFFFF;
    border: none;
    border-radius: 18px;
    padding: 8px 20px;
    font-size: 13px;
    font-weight: 600;
}}
QPushButton#Danger:hover {{
    background: #DC4349;
}}
QPushButton#Danger:pressed {{
    background: #C93A3F;
}}
"""


def make_button(text: str, kind: str = "Secondary") -> QPushButton:
    if kind == "Danger":
        b = QPushButton(text)
        b.setObjectName("Danger")
        b.setCursor(Qt.PointingHandCursor)
        b.setMinimumHeight(36)
        return b
    return button(text, kind)


class _HeaderDragFilter(QObject):
    """只绑定在对话框顶部标题栏上，避免劫持子控件自身拖拽交互。"""

    def __init__(self, dialog: "MiuixDialog"):
        super().__init__(dialog)
        self._dialog = dialog
        self._drag = None

    def eventFilter(self, obj, event):  # noqa: N802
        t = event.type()
        if t == QEvent.MouseButtonPress and event.button() == Qt.LeftButton:
            child = obj.childAt(event.position().toPoint()) if hasattr(obj, "childAt") else None
            if isinstance(child, QPushButton):
                return False
            self._drag = event.globalPosition().toPoint() - self._dialog.frameGeometry().topLeft()
            return False
        if t == QEvent.MouseMove and self._drag is not None and (event.buttons() & Qt.LeftButton):
            self._dialog.move(event.globalPosition().toPoint() - self._drag)
            return True
        if t == QEvent.MouseButtonRelease:
            self._drag = None
        return False


class MiuixDialog(QDialog):
    """统一 Miuix 无边框圆角对话框基类。"""

    def __init__(self, parent=None, title: str = "", subtitle: str = "",
                 surface: str = "root", resizable: bool = False):
        super().__init__(parent)
        self.setWindowFlags(Qt.Dialog | Qt.FramelessWindowHint)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setModal(True)
        if title:
            self.setWindowTitle(title)
        self._centered_once = False
        self._fade_in_done = False
        self._closing_anim = False

        outer = QVBoxLayout(self)
        outer.setContentsMargins(14, 14, 14, 14)

        self.frame = QFrame()
        self.frame.setObjectName("DialogCard" if surface == "card" else "Root")
        self.frame.setStyleSheet(dialog_qss())
        theme.shadow(self.frame, blur=28, dy=8, alpha=26)
        outer.addWidget(self.frame)

        shell = QVBoxLayout(self.frame)
        shell.setContentsMargins(18, 14, 18, 14)
        shell.setSpacing(12)

        self.header_widget = QWidget()
        head = QHBoxLayout(self.header_widget)
        head.setContentsMargins(2, 0, 0, 0)
        head.setSpacing(8)
        title_col = QVBoxLayout()
        title_col.setSpacing(2)
        self.title_label = QLabel(title)
        self.title_label.setObjectName("MiuixDlgTitle")
        self.subtitle_label = QLabel(subtitle)
        self.subtitle_label.setObjectName("MiuixDlgSub")
        self.subtitle_label.setWordWrap(True)
        self.subtitle_label.setVisible(bool(subtitle))
        title_col.addWidget(self.title_label)
        title_col.addWidget(self.subtitle_label)
        head.addLayout(title_col, 1)

        self.btn_close_x = button("✕", "close")
        self.btn_close_x.setFixedSize(28, 28)
        self.btn_close_x.clicked.connect(self.reject)
        head.addWidget(self.btn_close_x, 0, Qt.AlignTop)
        shell.addWidget(self.header_widget)

        self._drag_filter = _HeaderDragFilter(self)
        self.header_widget.installEventFilter(self._drag_filter)

        self.body = QVBoxLayout()
        self.body.setContentsMargins(0, 0, 0, 0)
        self.body.setSpacing(10)
        shell.addLayout(self.body, 1)

        if resizable:
            grip_row = QHBoxLayout()
            grip_row.setContentsMargins(0, 0, 0, 0)
            grip_row.addStretch(1)
            grip = QSizeGrip(self.frame)
            grip.setFixedSize(14, 14)
            grip_row.addWidget(grip, 0, Qt.AlignRight | Qt.AlignBottom)
            shell.addLayout(grip_row)

    def set_header(self, title: str, subtitle: str | None = None) -> None:
        self.setWindowTitle(title)
        self.title_label.setText(title)
        if subtitle is not None:
            self.subtitle_label.setText(subtitle)
            self.subtitle_label.setVisible(bool(subtitle))

    def showEvent(self, event):  # noqa: N802
        super().showEvent(event)
        if not self._centered_once:
            self._centered_once = True
            parent = self.parentWidget()
            if parent is not None and parent.window() is not None:
                geo = parent.window().frameGeometry()
                self.move(geo.center().x() - self.width() // 2,
                          geo.center().y() - self.height() // 2)
        if not self._fade_in_done:
            self._fade_in_done = True
            anim.fade_in_window(self, duration_ms=170, slide_dy=8)

    def _finish_done(self, result: int) -> None:
        self._closing_anim = False
        QDialog.done(self, result)

    def done(self, result: int) -> None:  # noqa: N802
        if anim.is_enabled() and self.isVisible() and not self._closing_anim:
            self._closing_anim = True
            self.setResult(result)
            anim.fade_out_window(
                self, lambda: self._finish_done(result), duration_ms=110)
            return
        super().done(result)


class _MessagePopup(MiuixDialog):
    def __init__(self, parent, title: str, text: str,
                 choices: list[tuple[str, str, str]],
                 accent_badge: str = ""):
        super().__init__(parent, title=title, surface="card", resizable=False)
        self.resize(420, 190)
        self.chosen: str | None = None

        row = QHBoxLayout()
        row.setSpacing(12)
        if accent_badge:
            badge = QLabel(accent_badge)
            badge.setFixedSize(32, 32)
            badge.setAlignment(Qt.AlignCenter)
            bg = C["warn_soft"] if accent_badge == "!" else C["accent_soft"]
            fg = C["warn"] if accent_badge == "!" else C["accent"]
            badge.setStyleSheet(
                f"background:{bg}; color:{fg}; border-radius:16px;"
                " font-weight:700; font-size:15px;")
            row.addWidget(badge, 0, Qt.AlignTop)

        msg = QLabel(text)
        msg.setWordWrap(True)
        msg.setStyleSheet("color:#2A2F3A; font-size:13px; line-height:1.45;")
        row.addWidget(msg, 1)
        self.body.addLayout(row)
        self.body.addStretch(1)

        foot = QHBoxLayout()
        foot.setSpacing(8)
        foot.addStretch(1)
        for key, label, kind in choices:
            btn = make_button(label, kind)
            if kind in ("Primary", "Danger"):
                btn.setDefault(True)
            btn.clicked.connect(lambda _=False, k=key: self._pick(k))
            foot.addWidget(btn)
        self.body.addLayout(foot)
        self.adjustSize()
        self.resize(max(400, min(520, self.width())), max(180, self.height()))

    def _pick(self, key: str) -> None:
        self.chosen = key
        self.accept()


class _TextInputPopup(MiuixDialog):
    def __init__(self, parent, title: str, hint: str = "",
                 initial: str = "", placeholder: str = ""):
        super().__init__(parent, title=title, subtitle=hint,
                         surface="card", resizable=False)
        self.resize(410, 210)
        self.text_value = ""

        self.edit = QLineEdit(initial)
        if placeholder:
            self.edit.setPlaceholderText(placeholder)
        self.edit.selectAll()
        self.body.addWidget(self.edit)

        foot = QHBoxLayout()
        foot.setSpacing(8)
        foot.addStretch(1)
        btn_cancel = button("取消", "Secondary")
        btn_ok = button("确定", "Primary")
        btn_ok.setDefault(True)
        btn_cancel.clicked.connect(self.reject)
        btn_ok.clicked.connect(self._confirm)
        self.edit.returnPressed.connect(self._confirm)
        foot.addWidget(btn_cancel)
        foot.addWidget(btn_ok)
        self.body.addLayout(foot)

    def _confirm(self) -> None:
        val = self.edit.text().strip()
        if not val:
            self.edit.setFocus()
            return
        self.text_value = val
        self.accept()


def show_info(parent, title: str, text: str) -> None:
    _MessagePopup(parent, title, text, [("ok", "知道了", "Primary")], "i").exec()


def show_warning(parent, title: str, text: str) -> None:
    _MessagePopup(parent, title, text, [("ok", "知道了", "Primary")], "!").exec()


def ask_confirm(parent, title: str, text: str,
                ok_text: str = "确定", cancel_text: str = "取消",
                danger: bool = False) -> bool:
    pop = _MessagePopup(
        parent, title, text,
        [("cancel", cancel_text, "Secondary"),
         ("ok", ok_text, "Danger" if danger else "Primary")],
        "!",
    )
    return pop.exec() == QDialog.Accepted and pop.chosen == "ok"


def ask_choice(parent, title: str, text: str,
               choices: list[tuple[str, str, str]]) -> str | None:
    pop = _MessagePopup(parent, title, text, choices, "?")
    if pop.exec() == QDialog.Accepted:
        return pop.chosen
    return None


def ask_text(parent, title: str, hint: str = "",
             initial: str = "", placeholder: str = "") -> tuple[str, bool]:
    pop = _TextInputPopup(parent, title, hint=hint,
                          initial=initial, placeholder=placeholder)
    if pop.exec() == QDialog.Accepted:
        return pop.text_value, True
    return "", False
