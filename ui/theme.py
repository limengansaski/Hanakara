"""Miuix 风格设计系统：色板、字体、QSS。"""
from __future__ import annotations

import sys
from pathlib import Path

from PySide6.QtCore import QEvent, QObject, Qt
from PySide6.QtGui import QColor, QFont, QFontDatabase, QPalette
from PySide6.QtWidgets import QApplication, QGraphicsDropShadowEffect, QMenu

C = {
    "bg": "#F7F7F9",
    "card": "#FFFFFF",
    "card_alt": "#F5F6F8",
    "line": "#ECEDF1",
    "text": "#1A1C1F",
    "sub": "#8A8F99",
    "faint": "#A6ABB5",
    "accent": "#3482FF",
    "accent_dark": "#2A72E8",
    "accent_soft": "#EAF1FF",
    "ok": "#22B573",
    "ok_soft": "#E7F7EF",
    "warn": "#E9A13B",
    "warn_soft": "#FDF3E4",
    "bad": "#EF555B",
    "bad_soft": "#FDECEC",
    "purple": "#8C6CF0",
    "purple_soft": "#F0ECFE",
}

FONT_STACK = ["Microsoft YaHei UI", "Microsoft YaHei", "Segoe UI", "MiSans"]
MONO_STACK = ["Cascadia Mono", "Consolas", "JetBrains Mono", "Courier New"]


def pick_font(candidates: list[str]) -> str:
    families = set(QFontDatabase.families())
    for name in candidates:
        if name in families:
            return name
    return candidates[-1]


def _resource_path(name: str) -> Path:
    """定位随程序分发的资源文件（兼容 PyInstaller 的 _MEIPASS）。"""
    roots: list[Path] = []
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        roots.append(Path(meipass) / "resources")
    roots.append(Path(__file__).resolve().parent.parent / "resources")
    for root in roots:
        path = root / name
        if path.is_file():
            return path
    return roots[-1] / name


def _force_light_color_scheme(app: QApplication) -> None:
    """Qt 6.8+：固定浅色 colorScheme，避免 windows11 样式跟随系统深色模式。"""
    hints = app.styleHints()
    setter = getattr(hints, "setColorScheme", None)
    scheme = getattr(getattr(Qt, "ColorScheme", None), "Light", None)
    if setter is not None and scheme is not None:
        try:
            setter(scheme)
        except Exception:  # noqa: BLE001 - 旧平台不支持时保持全局浅色调色板兜底
            pass


def prepare_menu(menu: QMenu) -> None:
    """给 QMenu 设置透明圆角窗口属性与强制浅色调色板。

    QMenu 的 QSS 圆角只有配合透明窗口才不会在 Windows 上露出黑色四角；
    同时关闭原生阴影，避免不同系统主题下阴影和圆角叠加产生残影。
    """
    if not isinstance(menu, QMenu):
        return
    if not menu.testAttribute(Qt.WA_TranslucentBackground):
        menu.setAttribute(Qt.WA_TranslucentBackground, True)
    flags = menu.windowFlags()
    wanted = flags | Qt.FramelessWindowHint | Qt.NoDropShadowWindowHint
    if wanted != flags and not menu.isVisible():
        menu.setWindowFlags(wanted)
    app = QApplication.instance()
    if app is not None:
        menu.setPalette(app.palette())


class _MenuPolishFilter(QObject):
    """拦截所有 QMenu（含 QLineEdit/QTextEdit 自带右键菜单）的首次显示前准备。"""

    def eventFilter(self, watched, event):  # noqa: N802
        if isinstance(watched, QMenu):
            if event.type() == QEvent.Polish:
                prepare_menu(watched)
            elif (event.type() == QEvent.Show
                  and not watched.testAttribute(Qt.WA_TranslucentBackground)):
                prepare_menu(watched)
        return super().eventFilter(watched, event)


def _install_menu_filter(app: QApplication) -> None:
    if getattr(app, "_kara_menu_polish_filter", None) is None:
        filt = _MenuPolishFilter(app)
        app.installEventFilter(filt)
        app._kara_menu_polish_filter = filt  # noqa: SLF001 - 保活，防止 Python GC
    for widget in app.allWidgets():
        if isinstance(widget, QMenu):
            prepare_menu(widget)


def apply_theme(app: QApplication) -> None:
    family = pick_font(FONT_STACK)
    f = QFont(family, 10)
    f.setHintingPreference(QFont.PreferDefaultHinting)
    f.setStyleStrategy(QFont.PreferAntialias)
    app.setFont(f)
    _force_light_color_scheme(app)
    # 工作台是固定浅色 UI，不能跟系统深色模式走。Windows 深色模式下
    # QScrollArea viewport / QStackedWidget 会用 palette 的深色底，
    # 卡片之间的留白就会变成 #1E1E1E 黑条。这里强制一套浅色 palette。
    palette = QPalette()
    colors = {
        QPalette.Window: "#F2F3F7",
        QPalette.WindowText: "#14161A",
        QPalette.Base: "#FFFFFF",
        QPalette.AlternateBase: "#F7F8FA",
        QPalette.Text: "#14161A",
        QPalette.Button: "#FFFFFF",
        QPalette.ButtonText: "#14161A",
        QPalette.BrightText: "#FFFFFF",
        QPalette.Highlight: "#3482FF",
        QPalette.HighlightedText: "#FFFFFF",
        QPalette.ToolTipBase: "#FFFFFF",
        QPalette.ToolTipText: "#14161A",
        QPalette.PlaceholderText: "#A6ABB5",
        QPalette.Light: "#FFFFFF",
        QPalette.Midlight: "#F7F8FA",
        QPalette.Mid: "#D5DAE3",
        QPalette.Dark: "#A6ABB5",
        QPalette.Shadow: "#808080",
    }
    for role, color in colors.items():
        palette.setColor(role, QColor(color))
    for role in (QPalette.Window, QPalette.Base, QPalette.Button,
                 QPalette.AlternateBase):
        palette.setColor(QPalette.Disabled, role, QColor("#F5F6F8"))
    for role in (QPalette.WindowText, QPalette.Text, QPalette.ButtonText):
        palette.setColor(QPalette.Disabled, role, QColor("#A6ABB5"))
    app.setPalette(palette)
    _install_menu_filter(app)
    qss = (QSS.replace("__FONT__", family)
              .replace("__MONO__", pick_font(MONO_STACK))
              .replace("__MENU_CHECK__", _resource_path("menu_check.png").as_posix())
              .replace("__MENU_ARROW__", _resource_path("menu_arrow_right.png").as_posix()))
    app.setStyleSheet(qss)


def shadow(widget, blur: int = 30, dy: int = 10, alpha: int = 20) -> None:
    """HyperOS 3 风格：更大更散、更低对比的阴影。"""
    eff = QGraphicsDropShadowEffect(widget)
    eff.setBlurRadius(blur)
    eff.setOffset(0, dy)
    eff.setColor(QColor(24, 32, 48, alpha))
    widget.setGraphicsEffect(eff)


QSS = """
* { outline: none; }

QWidget {
    color: #14161A;
    font-family: "__FONT__";
    font-size: 13px;
}

#Root {
    background: #F2F3F7;
    border: 1px solid #E6E8EE;
    border-radius: 22px;
}
#Root[max="true"] { border: none; border-radius: 0; }

#TitleBar { background: transparent; }
#AppName { font-size: 13.5px; font-weight: 600; }
#AppVer { color: #9AA0AB; font-size: 11px; }

QPushButton#WinBtn {
    background: transparent; border: none; border-radius: 14px;
    color: #5F6673; font-size: 13px;
}
QPushButton#WinBtn:hover { background: #E9ECF2; }
QPushButton#CloseBtn {
    background: transparent; border: none; border-radius: 14px;
    color: #5F6673; font-size: 13px;
}
QPushButton#CloseBtn:hover { background: #FDE7E7; color: #D23B3B; }

/* ---------------- 侧栏 ---------------- */
#Sidebar { background: transparent; }
#StepItem { background: transparent; border-radius: 16px; border: 1px solid transparent; }
#StepItem:hover { background: rgba(255, 255, 255, 160); }
#StepItem[active="true"] { background: #FFFFFF; border: 1px solid #EDEFF4; }
#StepNum { color: #AEB4BF; font-size: 15px; font-weight: 600; }
#StepItem[active="true"] #StepNum { color: #3482FF; }
#StepTitle { font-size: 13.5px; font-weight: 600; color: #2A2F3A; }
#StepDesc { color: #7E8594; font-size: 11.5px; }

#SidebarFoot { color: #8A909C; font-size: 11.5px; }

/* ---------------- 卡片 ---------------- */
#Card { background: #FFFFFF; border: none; border-radius: 20px; }
#CardTitle { font-size: 14.5px; font-weight: 600; }
#CardDesc { color: #8A8F99; font-size: 12px; }

QLabel#H1 { font-size: 21px; font-weight: 600; letter-spacing: 0.2px; }
QLabel#H2 { font-size: 15.5px; font-weight: 600; }
QLabel#Desc { color: #8A8F99; font-size: 12.5px; line-height: 1.5; }
QLabel#FieldLabel { color: #6E7480; font-size: 12px; }

/* ---------------- 控件 ---------------- */
QPushButton#Primary {
    background: #3482FF; color: #FFFFFF; border: none; border-radius: 15px;
    padding: 8px 20px; font-size: 13px; font-weight: 600;
}
QPushButton#Primary:hover { background: #2A72E8; }
QPushButton#Primary:pressed { background: #2364D2; }
QPushButton#Primary:disabled { background: #E2E7F0; color: #A7AFBE; }

QPushButton#Secondary {
    background: #FFFFFF; color: #2A2F3A; border: 1px solid #E3E6EC;
    border-radius: 15px; padding: 8px 16px; font-size: 13px;
}
QPushButton#Secondary:hover { background: #F7F8FB; }
QPushButton#Secondary:pressed { background: #EFF1F6; }

QPushButton#Ghost {
    background: transparent; border: none; color: #5F6673;
    padding: 6px 10px; border-radius: 12px; font-size: 12.5px;
}
QPushButton#Ghost:hover { background: #ECEEF3; }

QPushButton#Segment {
    background: transparent; border: none;
    padding: 0px 14px; color: #6E7480; font-size: 12.5px;
}
QPushButton#Segment:hover { color: #2A2F3A; }
QPushButton#Segment:checked {
    background: transparent; color: #1E2430; font-weight: 600;
}
#SegBox { background: transparent; border: none; }

QLabel#Chip {
    background: #F1F3F7; color: #5F6673; border-radius: 15px;
    padding: 3px 10px; font-size: 11.5px;
}
QLabel#Chip[variant="ok"] { background: #E7F7EF; color: #128A5B; }
QLabel#Chip[variant="bad"] { background: #FDECEC; color: #C93A3F; }
QLabel#Chip[variant="warn"] { background: #FDF3E4; color: #B4761B; }
QLabel#Chip[variant="strong"] { background: #EAF1FF; color: #2A6BDB; }
QLabel#Chip[variant="purple"] { background: #F0ECFE; color: #6B4FD8; }

QPlainTextEdit[class="Editor"] {
    background: #F5F6F8; border: 1px solid #F5F6F8; border-radius: 14px;
    padding: 12px; selection-background-color: #CFE0FF;
    font-family: "__MONO__"; font-size: 12.5px;
}
QPlainTextEdit[class="Editor"]:focus { border: 1px solid #D7E3FF; background: #FFFFFF; }

#TabTrack {
    background: #EEF0F5;
    border: 1px solid #E5E8F0;
    border-radius: 15px;
}

QPlainTextEdit#Mono {
    background: #FBFCFE; border: 1px solid #E6E9F0; border-radius: 12px;
    padding: 10px; color: #4A5160;
    font-family: "__MONO__"; font-size: 12px;
}
QPlainTextEdit#Log {
    background: #FBFCFE; border: 1px solid #E6E9F0; border-radius: 14px;
    padding: 10px; color: #5A6170;
    font-family: "__MONO__"; font-size: 12px;
}

QProgressBar {
    background: #EDF0F5; border: none; border-radius: 5px;
    height: 10px; text-align: center; color: transparent;
}
QProgressBar::chunk { background: #3482FF; border-radius: 5px; }

QScrollArea, QScrollArea > QWidget > QWidget { background: transparent; border: none; }
QStackedWidget { background: transparent; }
QScrollArea { background: transparent; }
QTabBar { background: transparent; }
QTabBar::tab {
    background: transparent; color: #6E7480;
    padding: 4px 13px; margin-right: 3px;
    border: 1px solid transparent; border-radius: 13px;
    font-size: 12.5px;
}
QTabBar::tab:hover { background: rgba(255, 255, 255, 140); color: #2A2F3A; }
QTabBar::tab:selected {
    background: #FFFFFF; color: #1E2430;
    border: 1px solid #E4E8F0; font-weight: 600;
}
QTabBar::close-button { margin-left: 4px; }
QScrollBar:vertical { background: transparent; width: 8px; margin: 2px; }
QScrollBar::handle:vertical { background: #D5DAE3; border-radius: 4px; min-height: 28px; }
QScrollBar::handle:vertical:hover { background: #C3C9D4; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: transparent; }

QScrollBar:horizontal { background: transparent; height: 8px; margin: 2px; }
QScrollBar::handle:horizontal { background: #D5DAE3; border-radius: 4px; min-width: 28px; }
QScrollBar::handle:horizontal:hover { background: #C3C9D4; }
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal { width: 0; }
QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal { background: transparent; }

QToolTip {
    background: #2A2F3A; color: #FFFFFF; border: none;
    padding: 6px 8px; border-radius: 8px; font-size: 11.5px;
}

/* ---------------- 弹出菜单（含输入框自带右键菜单） ---------------- */
QMenu {
    background-color: #FFFFFF;
    color: #1E2430;
    border: 1px solid #E2E6EE;
    border-radius: 10px;
    padding: 6px;
    margin: 0px;
    font-family: "__FONT__";
    font-size: 12.5px;
}
QMenu::item {
    background-color: transparent;
    color: #1E2430;
    padding: 7px 28px 7px 12px;
    margin: 1px 0px;
    border: 1px solid transparent;
    border-radius: 6px;
    min-height: 18px;
}
QMenu::item:selected {
    background-color: #EEF4FF;
    color: #2A6BDB;
}
QMenu::item:pressed {
    background-color: #E2ECFF;
    color: #1F5FCB;
}
QMenu::item:disabled {
    background-color: transparent;
    color: #A6ABB5;
}
QMenu::item:disabled:selected {
    background-color: transparent;
    color: #A6ABB5;
}
QMenu::separator {
    height: 1px;
    background-color: #EAEDF3;
    margin: 5px 8px;
}
QMenu::indicator {
    width: 14px;
    height: 14px;
    margin-left: 6px;
    margin-right: 2px;
}
QMenu::indicator:unchecked {
    background-color: #FFFFFF;
    border: 1px solid #D5DAE3;
    border-radius: 4px;
}
QMenu::indicator:unchecked:hover {
    border-color: #B9C6DF;
}
QMenu::indicator:unchecked:disabled {
    background-color: #F5F6F8;
    border-color: #E2E6EE;
}
QMenu::indicator:checked {
    background-color: #3482FF;
    border: 1px solid #3482FF;
    border-radius: 4px;
    image: url("__MENU_CHECK__");
}
QMenu::indicator:checked:disabled {
    background-color: #D5DAE3;
    border-color: #D5DAE3;
}
QMenu::right-arrow {
    width: 12px;
    height: 12px;
    margin-right: 8px;
    image: url("__MENU_ARROW__");
}
QMenu::right-arrow:disabled {
    image: none;
}

/* ---------------- 首页 / 项目卡 ---------------- */
#HomeTitle { font-size: 24px; font-weight: 700; letter-spacing: 0.3px; }
#HomeSub { color: #8A909C; font-size: 12px; }
#ProjectCard { background: transparent; border: none; border-radius: 20px; }
#ProjectTitle { font-size: 14px; font-weight: 600; color: #1E2430; }
#ProjectMeta { color: #8A909C; font-size: 11.5px; }
#Cover { background: #EEF2F8; border-radius: 12px; }

QLineEdit {
    background: #F5F6F8; border: 1px solid #F5F6F8; border-radius: 12px;
    padding: 8px 12px; font-size: 13px; color: #1E2430;
}
QLineEdit:focus { border: 1px solid #D7E3FF; background: #FFFFFF; }

QComboBox, QSpinBox, QDoubleSpinBox {
    background: #F5F6F8; border: 1px solid #F5F6F8; border-radius: 10px;
    padding: 5px 8px; font-size: 12.5px; color: #1E2430; min-height: 18px;
    min-width: 74px;
}
QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus {
    border: 1px solid #D7E3FF; background: #FFFFFF;
}
/* 原生数值框：明确指定右上/右下位置。Qt 的 QSS 对 spin 按钮的 height:50%
   解析有误（会算出越界的负起点的下按钮热区），不要设置百分比高度，
   让样式按控件实际高度自动均分上下两半。 */
QSpinBox, QDoubleSpinBox { padding-right: 22px; }
QSpinBox::up-button, QDoubleSpinBox::up-button {
    subcontrol-origin: border;
    subcontrol-position: top right;
    width: 20px;
    border: none;
    background: transparent;
}
QSpinBox::down-button, QDoubleSpinBox::down-button {
    subcontrol-origin: border;
    subcontrol-position: bottom right;
    width: 20px;
    border: none;
    background: transparent;
}
QSpinBox::up-button:hover, QSpinBox::down-button:hover,
QDoubleSpinBox::up-button:hover, QDoubleSpinBox::down-button:hover {
    background: #EAEFF8;
}
QComboBox::drop-down { border: none; width: 22px; }
QComboBox QAbstractItemView {
    background: #FFFFFF; border: 1px solid #E6E9F0; border-radius: 10px;
    selection-background-color: #EAF1FF; selection-color: #1E2430; padding: 4px;
}
QCheckBox { color: #2A2F3A; font-size: 12.5px; spacing: 8px; }

#DialogCard { background: #FFFFFF; border: 1px solid #E9EBF1; border-radius: 20px; }
#DialogTitle { font-size: 17px; font-weight: 700; }
#DialogHint { color: #8A909C; font-size: 11.5px; }
#PathEdit { color: #5F6673; font-size: 12px; }
"""
