"""⑤ 应用模板：实时预览 + 模板库/生成 + 分轨字幕表 + 演唱者批量标注。

交互约定：
  - 上方表格左上角是工程轨道标签，如主词/对唱/和声…；右上角切换行模式 / 演唱者标注模式；
  - 行模式：单击行跳预览，双击回编辑时轴；左键按住 250ms 进入多选，拖动连续划选；
  - 演唱者标注模式：拖动即划选，Ctrl 点选 / Shift 连选，不触发视频跳转；
  - 勾选任意行后弹出当前工程演唱者快捷标签栏，点一下批量改 actor 并立即保存。
"""
from __future__ import annotations

import re
import shutil
from pathlib import Path

from PySide6.QtCore import (
    QEasingCurve, QEvent, QPoint, QPropertyAnimation, QRectF, QSize, Qt,
    QThread, QTimer, Signal,
)
from PySide6.QtGui import QBrush, QColor, QKeySequence, QPainter, QPainterPath, QPen, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QButtonGroup, QCheckBox, QComboBox,
    QFileDialog, QFrame, QHBoxLayout, QHeaderView, QLabel,
    QLineEdit, QListWidget, QListWidgetItem, QMenu,
    QProgressBar, QPushButton, QRadioButton, QScrollArea, QSizePolicy,
    QSlider, QSpinBox, QStackedWidget, QStyledItemDelegate, QTableWidget,
    QTableWidgetItem, QVBoxLayout, QWidget,
)

from core import (
    alignment, assfile, colors, pipeline, projects, settings, singers, template,
    template_library,
)
from core.assfile import format_time
from . import dialogs
from .miuix import (
    MiuixCheckBox, MiuixComboBox, MiuixRadioButton, MiuixSpinBox,
)
from .render_player import RenderPlayer
from .ruby_view import RubyLyricsView
from .singer_manager import SingerManagerDialog
from .singer_order import SingerOrderDialog
from .style_manager import StyleManagerDialog
from .template_manager import TemplateManagerDialog
from .theme import C
from .widgets import Card, Segmented, button

CHECK_ROLE = int(Qt.UserRole) + 101
MODE_ROWS = "rows"
MODE_SINGERS = "singers"


class TemplateJob(QThread):
    progressed = Signal(int, str)
    logged = Signal(str)
    done = Signal(dict)
    failed = Signal(str)

    def __init__(self, project: dict, workdir: Path, params: dict, parent=None):
        super().__init__(parent)
        self.project = project
        self.workdir = workdir
        self.params = params
        self._cancel = False

    def cancel(self) -> None:
        self._cancel = True

    def run(self) -> None:
        try:
            result = template.apply_project(
                self.project, self.workdir, self.params,
                progress=lambda pct, msg: self.progressed.emit(pct, msg),
                log=self.logged.emit,
                cancelled=lambda: self._cancel)
            self.done.emit(result)
        except template.Cancelled:
            self.failed.emit("已取消")
        except Exception as exc:  # noqa: BLE001
            self.failed.emit(str(exc))


# ---------------------------------------------------------------- 自绘控件
class _CheckDelegate(QStyledItemDelegate):
    """第一列：原生行背景 + 自绘 13px 勾选框 + 选中左侧蓝条。"""

    def sizeHint(self, option, index) -> QSize:  # noqa: N802
        return QSize(34, 24)

    def paint(self, painter, option, index) -> None:
        super().paint(painter, option, index)
        checked = bool(index.data(CHECK_ROLE))
        rect = option.rect
        if rect.width() <= 1 or rect.height() <= 1:
            return
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing)
        if checked:
            painter.fillRect(
                QRectF(rect.left() + 1.0, rect.top() + 3.0,
                       2.0, max(1.0, rect.height() - 6.0)),
                QColor("#3482FF"))
        size = 13.0
        cx = rect.left() + rect.width() / 2.0
        cy = rect.top() + rect.height() / 2.0
        box = QRectF(cx - size / 2.0 + 0.5, cy - size / 2.0 + 0.5, size, size)
        path = QPainterPath()
        path.addRoundedRect(box, 3.0, 3.0)
        if checked:
            painter.fillPath(path, QColor("#3482FF"))
            painter.setPen(QPen(QColor("#FFFFFF"), 1.7,
                                Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            check = QPainterPath()
            check.moveTo(box.left() + 3.2, box.top() + 6.7)
            check.lineTo(box.left() + 5.5, box.top() + 9.0)
            check.lineTo(box.left() + 9.8, box.top() + 3.9)
            painter.drawPath(check)
        else:
            painter.setBrush(QColor("#FFFFFF"))
            painter.setPen(QPen(QColor("#C5CBD6"), 1.0))
            painter.drawPath(path)
        painter.restore()


class _CheckHeader(QHeaderView):
    """表头第一列的全选 / 反选框，支持半选态。"""

    def __init__(self, orientation, parent=None):
        super().__init__(orientation, parent)
        self._state = 0  # 0 未选 1 全选 2 半选
        self.setSectionsClickable(True)
        self.setHighlightSections(False)
        self.setFixedHeight(26)

    def set_check_state(self, state: int) -> None:
        state = max(0, min(2, int(state)))
        if state != self._state:
            self._state = state
            self.update()

    def paintSection(self, painter, rect, logicalIndex):  # noqa: N802
        super().paintSection(painter, rect, logicalIndex)
        if logicalIndex != 0 or rect.width() <= 1:
            return
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing)
        size = 13.0
        box = QRectF(rect.center().x() - size / 2.0 + 0.5,
                     rect.center().y() - size / 2.0 + 0.5, size, size)
        path = QPainterPath()
        path.addRoundedRect(box, 3.0, 3.0)
        if self._state:
            painter.fillPath(path, QColor("#3482FF"))
            painter.setPen(QPen(QColor("#FFFFFF"), 1.6,
                                Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            if self._state == 1:
                check = QPainterPath()
                check.moveTo(box.left() + 3.2, box.top() + 6.8)
                check.lineTo(box.left() + 5.5, box.top() + 9.1)
                check.lineTo(box.left() + 9.8, box.top() + 3.9)
                painter.drawPath(check)
            else:
                painter.drawLine(QPoint(int(box.left() + 3.2),
                                        int(box.center().y())),
                                 QPoint(int(box.right() - 3.2),
                                        int(box.center().y())))
        else:
            painter.setBrush(QColor("#FFFFFF"))
            painter.setPen(QPen(QColor("#C5CBD6"), 1.0))
            painter.drawPath(path)
        painter.restore()


class _LinesTable(QTableWidget):
    """把鼠标事件转给 TemplatePage，保留 Qt 的双击信号。"""

    def __init__(self, page, parent=None):
        super().__init__(0, 6, parent)
        self.page = page

    def mousePressEvent(self, event):  # noqa: N802
        self.page._table_press(event)
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):  # noqa: N802
        self.page._table_move(event)
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):  # noqa: N802
        self.page._table_release(event)
        super().mouseReleaseEvent(event)

    def contextMenuEvent(self, event):  # noqa: N802
        self.page._table_context_menu(event.pos(), event.globalPos())


class _ElidedLabel(QLabel):
    """底部状态文字：永远不撑宽布局，超长时中间省略，完整内容放进 tooltip。"""

    def __init__(self, text: str = "", parent=None):
        super().__init__("", parent)
        self._full_text = ""
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.setMinimumWidth(0)
        self.setText(text)

    def setText(self, text: str) -> None:  # noqa: N802
        self._full_text = str(text or "")
        self.setToolTip(self._full_text)
        self._apply_elide()

    def full_text(self) -> str:
        return self._full_text

    def resizeEvent(self, event):  # noqa: N802
        super().resizeEvent(event)
        self._apply_elide()

    def _apply_elide(self) -> None:
        width = max(0, self.width() - 2)
        if width <= 0:
            super().setText(self._full_text)
            return
        elided = self.fontMetrics().elidedText(
            self._full_text, Qt.ElideMiddle, width)
        super().setText(elided)



class TemplatePage(QWidget):
    nextRequested = Signal()
    notified = Signal(str)
    finished = Signal(dict)
    templateChanged = Signal(str)
    editLineRequested = Signal(int, int)  # align page index, line index
    dataChanged = Signal()

    PAGE_QSS = """
    QRadioButton {
        color: #2A2F3A; font-size: 12px; spacing: 5px;
    }
    QRadioButton::indicator {
        width: 13px; height: 13px; border-radius: 6px;
        border: 1px solid #B8BFCC; background: #FFFFFF;
    }
    QRadioButton::indicator:checked {
        border: 1px solid #3482FF; background: #3482FF;
    }
    QComboBox#TemplateCombo {
        padding: 2px 28px 2px 10px;
        min-width: 160px; max-width: 230px;
        min-height: 18px;
        font-size: 12px;
    }
    QFrame#SingerBar {
        background: #F8FAFE; border: 1px solid #E6EBF3; border-radius: 7px;
    }
    QFrame#SingerBar[multi="true"] {
        background: #F2F7FF; border-color: #B9D2FF;
    }
    QPushButton#SingerTag {
        background: #FFFFFF; border: 1px solid #D9E0EA; border-radius: 10px;
        padding: 1px 8px 1px 5px; color: #374151; font-size: 11.5px;
        min-height: 20px; max-height: 22px;
    }
    QPushButton#SingerTag:hover { border-color: #9FBFFF; background: #F5F8FF; }
    QPushButton#SingerTag:pressed { background: #EAF1FF; }
    QPushButton#SingerAction {
        background: transparent; border: 1px solid #DCE2EC; border-radius: 6px;
        padding: 1px 7px; color: #5F6673; font-size: 11px;
        min-height: 20px; max-height: 22px;
    }
    QPushButton#SingerAction:hover { background: #F0F4FA; color: #2A2F3A; }
    QPushButton#SingerAction:disabled { color: #B3B9C4; border-color: #E8EBF0; }
    QLabel#SingerCount { color: #2A6BDB; font-size: 12px; font-weight: 600; }
    QLabel#SingerHint { color: #5F6673; font-size: 12px; }
    QPushButton#ModeImportBtn {
        background: #3482FF; color: #FFFFFF; border: none; border-radius: 7px;
        padding: 1px 12px; font-size: 12px; font-weight: 600;
    }
    QPushButton#ModeImportBtn:hover { background: #2A72E8; }
    QPushButton#ModeImportBtn:pressed { background: #2364D2; }
    QSlider#RubyFontSlider { background: transparent; }
    QSlider#RubyFontSlider::groove:horizontal {
        height: 3px; background: #E4E8F0; border-radius: 1px;
    }
    QSlider#RubyFontSlider::sub-page:horizontal {
        background: #3482FF; border-radius: 1px;
    }
    QSlider#RubyFontSlider::handle:horizontal {
        width: 11px; height: 11px; margin: -4px 0;
        border-radius: 5px; background: #FFFFFF;
        border: 1px solid #3482FF;
    }
    QSlider#RubyFontSlider::handle:horizontal:hover {
        background: #F2F7FF;
    }
    QLabel#RubyFontValue { color: #5F6673; font-size: 12px; }
    QFrame#TranslationPanel { background: #FBFCFE; border: none; }
    QLabel#TransTitle {
        color: #14161A; font-size: 13.5px; font-weight: 600;
    }
    QPushButton#TransToggle {
        background: #FFFFFF; border: 1px solid #D1D5DB; border-radius: 6px;
        color: #374151; font-size: 12px; padding: 1px 8px;
    }
    QPushButton#TransToggle:hover { background: #F3F4F6; }
    QPushButton#TransToggle:checked {
        background: #EAF1FF; border-color: #B9D2FF;
        color: #2A6BDB; font-weight: 600;
    }
    QSpinBox#TransSpeed {
        background: #FFFFFF; border: 1px solid #D1D5DB; border-radius: 4px;
        padding: 1px 20px 1px 6px; color: #1F2937; font-size: 12px;
        min-height: 20px; max-height: 23px;
    }
    QCheckBox#TransAuto {
        spacing: 6px; color: #374151; font-size: 12px;
    }
    QCheckBox#TransAuto::indicator { width: 13px; height: 13px; }
    QPushButton#TransApply {
        background: #3482FF; color: #FFFFFF; border: none; border-radius: 6px;
        font-size: 12px; font-weight: 600; padding: 1px 8px;
    }
    QPushButton#TransApply:hover { background: #2A72E8; }
    QPushButton#TransApply:pressed { background: #2364D2; }
    QPushButton#TransApply:disabled { background: #E2E7F0; color: #A7AFBE; }
    QPushButton#TransCancel {
        background: #FFFFFF; color: #374151; border: 1px solid #D1D5DB;
        border-radius: 6px; font-size: 12px; padding: 1px 8px;
    }
    QPushButton#TransCancel:hover { background: #F3F4F6; }
    QPushButton#TransCancel:disabled { color: #B3B9C4; background: #F5F6F9; }
    QLabel#TransStatus { color: #5F6673; font-size: 12px; }
    """

    def __init__(self):
        super().__init__()
        self.project: dict | None = None
        self.tool: dict = {}
        self.template_path: Path = template_library.builtin_path()
        self.job: TemplateJob | None = None
        self.result: dict | None = None
        self._running = False
        self._log_lines: list[str] = []
        self._tracks: list[dict] = []
        self._current_track = 0
        self._line_rows: list[dict] = []
        self._checked: set[int] = set()
        self._current_row: int | None = None
        self._mode = MODE_ROWS
        self._extras_raw: dict = {}
        self._ruby_source = "original"
        self._anchor_row: int | None = None
        self._syncing = False
        self._transient_template: Path | None = None
        self._template_entries: list[dict] = []
        self._template_syncing = False
        self._template_custom = False
        self._pressing = False
        self._press_row = -1
        self._press_col = -1
        self._press_pos = QPoint()
        self._press_used = False
        self._press_moved = False
        self._long_press_used = False
        self._paint_active = False
        self._paint_value = True
        self._last_paint_row = -1
        self._skip_double = False
        self._track_buttons: list[QPushButton] = []
        self._singer_records: list[dict] = []
        self._singer_colors: dict[str, QColor] = {}
        self._singer_shortcuts: dict[str, str] = {}
        self._shortcut_to_singer: dict[str, str] = {}
        self._binding_singer: str | None = None
        self._pressed_keys: set[str] = set()
        self._pressed_order: list[str] = []
        self._pending_combo: list[str] = []
        self._shortcut_project_id: str | None = None
        self._key_settle = QTimer(self)
        self._key_settle.setSingleShot(True)
        self._key_settle.setInterval(110)
        self._key_settle.timeout.connect(self._settle_shortcut_combo)
        self._scroll_anim: QPropertyAnimation | None = None
        self._auto_scroll_paused = False
        self._auto_scroll_hold = False
        self._followed_line = -1
        self._auto_scroll_resume = QTimer(self)
        self._auto_scroll_resume.setSingleShot(True)
        self._auto_scroll_resume.setInterval(2500)
        self._auto_scroll_resume.timeout.connect(self._resume_auto_scroll)
        self._ruby_font_px = 18
        self._font_save_timer = QTimer(self)
        self._font_save_timer.setSingleShot(True)
        self._font_save_timer.setInterval(300)
        self._font_save_timer.timeout.connect(self._save_ruby_font_setting)
        self._long_press = QTimer(self)
        self._long_press.setSingleShot(True)
        self._long_press.setInterval(250)
        self._long_press.timeout.connect(self._on_long_press)
        self._video_expanded = False
        self._video_overlay: QWidget | None = None
        self._video_overlay_host: QWidget | None = None
        self._build()
        self.setStyleSheet(self.PAGE_QSS)
        self._load_ruby_font_setting()
        app = QApplication.instance()
        if app is not None:
            app.installEventFilter(self)
        self.refresh_toolchain()
        self._sync_template_controls()
        self._refresh_singer_list()
        self._update_row_info()
        self._load_translation_settings()

    # ------------------------------------------------------------------ UI
    def _build(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(10)

        top = QHBoxLayout()
        top.setSpacing(10)
        top.addWidget(self._build_preview_card(), 63)
        right = QVBoxLayout()
        right.setSpacing(10)
        right.addWidget(self._build_template_card(), 0)
        self.translation_panel = self._build_translation_panel()
        right.addWidget(self.translation_panel, 1)
        top.addLayout(right, 37)
        root.addLayout(top, 3)
        lower = QHBoxLayout()
        lower.setSpacing(10)
        lower.addWidget(self._build_lines_card(), 1)
        root.addLayout(lower, 2)

        bottom = QHBoxLayout()
        bottom.setSpacing(8)
        self.status_hint = _ElidedLabel("还没有产物：点「应用模板」。")
        self.status_hint.setStyleSheet(f"color:{C['sub']}; font-size:11.5px;")
        bottom.addWidget(self.status_hint, 1)
        self.btn_export = button("导出最终ASS", "Secondary")
        self.btn_export.setFixedHeight(32)
        self.btn_export.clicked.connect(self._export_final_ass)
        bottom.addWidget(self.btn_export)
        self.btn_next = button("下一步：压制导出", "Primary")
        self.btn_next.setFixedHeight(32)
        self.btn_next.setEnabled(False)
        bottom.addWidget(self.btn_next)
        root.addLayout(bottom)
        self.btn_next.clicked.connect(self.nextRequested.emit)
        self.btn_export.setEnabled(False)

    def _build_preview_card(self) -> Card:
        card = Card()
        card.v.setContentsMargins(10, 10, 10, 10)
        self.preview_card = card
        self.player = RenderPlayer()
        self.player.notified.connect(self.notified.emit)
        self.player.positionChanged.connect(self._on_player_position)
        self.player.doubleClicked.connect(self._toggle_video_expanded)
        card.v.addWidget(self.player, 1)
        return card

    def _toggle_video_expanded(self) -> None:
        self._set_video_expanded(not self._video_expanded)

    def _set_video_expanded(self, expanded: bool) -> None:
        expanded = bool(expanded)
        if expanded == self._video_expanded:
            return
        if expanded:
            host = self.window() or self
            overlay = QWidget(host)
            overlay.setObjectName("VideoExpandOverlay")
            overlay.setStyleSheet(
                "QWidget#VideoExpandOverlay { background:#0E1014; }")
            lay = QVBoxLayout(overlay)
            lay.setContentsMargins(14, 14, 14, 14)
            lay.setSpacing(0)
            self.preview_card.v.removeWidget(self.player)
            lay.addWidget(self.player, 1)
            overlay.setGeometry(host.rect())
            overlay.show()
            overlay.raise_()
            overlay.setFocus()
            esc = QShortcut(QKeySequence(Qt.Key_Escape), overlay)
            esc.setContext(Qt.WidgetWithChildrenShortcut)
            esc.activated.connect(lambda: self._set_video_expanded(False))
            self._video_overlay = overlay
            self._video_overlay_host = host
            self._video_expanded = True
        else:
            overlay = self._video_overlay
            self._video_expanded = False
            self._video_overlay = None
            self._video_overlay_host = None
            if overlay is not None and overlay.layout() is not None:
                overlay.layout().removeWidget(self.player)
            self.preview_card.v.addWidget(self.player, 1)
            self.player.show()
            if overlay is not None:
                overlay.hide()
                overlay.deleteLater()

    def _build_template_card(self) -> Card:
        card = Card()
        card.v.setContentsMargins(14, 12, 14, 12)
        card.v.setSpacing(8)

        row = QHBoxLayout()
        row.setSpacing(8)
        self.btn_styles = button("样式管理器", "Secondary")
        self.btn_singers = button("歌手管理器", "Secondary")
        self.btn_template_style = button("模板参数", "Secondary")
        self.btn_template_style.setToolTip(
            "可视化编辑 1080p 基准的模板参数（1c/2c/3c/4c、描边、模糊、投影等）并实时预览")
        for btn in (self.btn_styles, self.btn_singers, self.btn_template_style):
            btn.setFixedHeight(30)
            row.addWidget(btn)
        row.addStretch(1)
        self.btn_cancel = button("取消", "Ghost")
        self.btn_cancel.setFixedHeight(28)
        self.btn_cancel.hide()
        self.btn_cancel.clicked.connect(self._cancel)
        row.addWidget(self.btn_cancel)
        self.btn_run = button("应用模板", "Primary")
        self.btn_run.setFixedHeight(30)
        self.btn_run.clicked.connect(self._run)
        row.addWidget(self.btn_run)
        card.v.addLayout(row)

        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setTextVisible(False)
        self.progress.setFixedHeight(3)
        self.progress.setValue(0)
        self.progress.setStyleSheet(
            "QProgressBar { background:#EEF0F5; border:none; border-radius:1px; }"
            "QProgressBar::chunk { background:#3482FF; border-radius:1px; }")
        self.progress.hide()
        card.v.addWidget(self.progress)

        # 保留隐藏状态标签供内部状态更新调用
        self.status_msg = QLabel("aegisub-cli 就绪")
        self.mode_status = QLabel("")

        self.btn_styles.clicked.connect(self._open_style_manager)
        self.btn_singers.clicked.connect(self._open_singer_manager)
        self.btn_template_style.clicked.connect(self._open_template_style_editor)
        return card

    def _build_lines_card(self) -> Card:
        card = Card()
        card.v.setContentsMargins(12, 9, 12, 10)
        card.v.setSpacing(7)

        head = QHBoxLayout()
        head.setSpacing(8)
        self.track_bar = Segmented(["主词"], "主词")
        self.track_bar.setFixedHeight(30)
        self.track_bar.changed.connect(self._on_track_selected)
        head.addWidget(self.track_bar)
        # 演唱者标注模式下的「原词 / 翻译」视图切换。
        head.addSpacing(8)
        self.lang_bar = Segmented(["原词", "翻译"], "原词")
        self.lang_bar.setFixedHeight(28)
        self.btn_original, self.btn_translation = self.lang_bar.group.buttons()
        self.btn_original.setToolTip("显示原词逐字轴，带振假名，可按音节标注")
        self.btn_translation.setToolTip("显示当前轨对应的翻译原文，可逐字标注歌手")
        self.lang_bar.changed.connect(
            lambda lbl: self._set_ruby_source("translation" if lbl == "翻译" else "original"))
        self.lang_bar.hide()
        head.addWidget(self.lang_bar)
        head.addStretch(1)
        self.font_box = QWidget()
        self.font_box.setFixedHeight(30)
        font_lay = QHBoxLayout(self.font_box)
        font_lay.setContentsMargins(0, 0, 0, 0)
        font_lay.setSpacing(6)
        font_title = QLabel("字号")
        font_title.setStyleSheet("color:#5F6673; font-size:12px;")
        font_lay.addWidget(font_title)
        self.font_slider = QSlider(Qt.Horizontal)
        self.font_slider.setObjectName("RubyFontSlider")
        self.font_slider.setRange(12, 28)
        self.font_slider.setSingleStep(1)
        self.font_slider.setPageStep(2)
        self.font_slider.setFixedWidth(104)
        self.font_slider.setFixedHeight(18)
        self.font_slider.setToolTip(
            "调节预渲染歌词正文字号，字体跟随样式管理器的对应样式")
        self.font_value = QLabel("18px")
        self.font_value.setObjectName("RubyFontValue")
        self.font_value.setFixedWidth(38)
        self.font_value.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.font_slider.valueChanged.connect(self._on_ruby_font_changed)
        font_lay.addWidget(self.font_slider)
        font_lay.addWidget(self.font_value)
        self.font_box.hide()
        head.addWidget(self.font_box)
        head.addSpacing(8)
        self.align_bar = Segmented(["居左", "居中", "居右"], "居左")
        self.align_bar.setFixedHeight(30)
        self.align_bar.changed.connect(self._on_ruby_align_changed)
        self.align_bar.hide()
        head.addWidget(self.align_bar)
        head.addSpacing(10)
        self.mode_bar = Segmented(["行模式", "歌手标注模式"], "行模式")
        self.mode_bar.setFixedHeight(32)
        self.mode_group = self.mode_bar.group
        self.mode_rows, self.mode_singers = self.mode_bar.group.buttons()
        self.mode_bar.changed.connect(
            lambda lbl: self._set_mode(MODE_SINGERS if lbl == "歌手标注模式" else MODE_ROWS))
        head.addWidget(self.mode_bar)
        card.v.addLayout(head)

        self.lines_table = _LinesTable(self)
        table = self.lines_table
        table.setColumnCount(6)
        header = _CheckHeader(Qt.Horizontal, table)
        table.setHorizontalHeader(header)
        table.setHorizontalHeaderLabels(
            ["", "#", "开始", "结束", "歌手", "文本"])
        table.verticalHeader().setVisible(False)
        table.setAlternatingRowColors(True)
        table.setShowGrid(False)
        table.setFrameShape(QFrame.NoFrame)
        table.setEditTriggers(QTableWidget.NoEditTriggers)
        table.setSelectionBehavior(QTableWidget.SelectRows)
        table.setSelectionMode(QAbstractItemView.NoSelection)
        table.setFocusPolicy(Qt.NoFocus)
        table.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        table.verticalHeader().setDefaultSectionSize(24)
        table.horizontalHeader().setHighlightSections(False)
        table.horizontalHeader().setSectionsClickable(True)
        table.horizontalHeader().sectionClicked.connect(
            self._on_header_section_clicked)
        table.setMouseTracking(True)
        table.viewport().setMouseTracking(True)
        table.setTextElideMode(Qt.ElideRight)
        table.setItemDelegateForColumn(0, _CheckDelegate(table))
        table.setStyleSheet(
            "QTableWidget { background:transparent; border:none;"
            " alternate-background-color:#F7F8FA; font-size:11.5px; }"
            "QHeaderView::section { background:transparent; border:none;"
            " border-bottom:1px solid #EDEFF3; color:#8A909B;"
            " font-size:10.5px; padding:3px 5px; }"
            "QTableWidget::item { padding:1px 5px; border:none; }"
            "QTableWidget::item:selected { background:#EAF2FF; color:#1E2430; }")
        for col in range(6):
            item = table.horizontalHeaderItem(col)
            if item is not None:
                item.setTextAlignment(Qt.AlignCenter if col < 5
                                      else (Qt.AlignLeft | Qt.AlignVCenter))
        for col in range(5):
            header.setSectionResizeMode(col, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(5, QHeaderView.Stretch)
        header.setMinimumSectionSize(32)
        table.setMinimumHeight(150)
        table.setToolTip(
            "行模式：单击跳转预览 · 双击回「编辑时轴」 · 左键按住 0.25 秒进入多选并拖动划选")
        table.cellDoubleClicked.connect(self._on_line_double_clicked)

        self.ruby_view = RubyLyricsView(self)
        self.ruby_view.selectionChanged.connect(self._on_ruby_selection_changed)
        self.ruby_view.currentLineChanged.connect(self._on_ruby_current_line)
        self.ruby_view.interactionChanged.connect(self._on_ruby_interaction)
        self.ruby_scroll = QScrollArea()
        self.ruby_scroll.setMinimumHeight(0)
        self.ruby_scroll.setWidgetResizable(True)
        self.ruby_scroll.setFrameShape(QFrame.NoFrame)
        self.ruby_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.ruby_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.ruby_scroll.setStyleSheet(
            "QScrollArea { background:transparent; border:none; }"
            "QScrollBar:vertical { background:transparent; width:8px; margin:2px; }"
            "QScrollBar::handle:vertical { background:#D5DAE3; border-radius:4px; min-height:28px; }"
            "QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height:0; }")
        self.ruby_scroll.setWidget(self.ruby_view)
        scrollbar = self.ruby_scroll.verticalScrollBar()
        scrollbar.sliderPressed.connect(self._on_manual_scroll)
        scrollbar.sliderReleased.connect(self._on_manual_scroll)
        scrollbar.actionTriggered.connect(lambda _a: self._pause_auto_scroll())

        self.body_stack = QStackedWidget()
        self.body_stack.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Ignored)
        self.body_stack.setMinimumHeight(150)
        self.body_stack.addWidget(table)
        self.body_stack.addWidget(self.ruby_scroll)
        self.body_stack.setCurrentIndex(0)
        card.v.addWidget(self.body_stack, 1)
        return card

    def _build_translation_panel(self) -> Card:
        panel = Card()
        panel.v.setContentsMargins(14, 12, 14, 12)
        panel.v.setSpacing(8)

        head = QHBoxLayout()
        head.setSpacing(8)
        head.addStretch(1)
        self.tool_seg = Segmented(["翻译", "特效", "歌手"], "翻译")
        head.addWidget(self.tool_seg)
        panel.v.addLayout(head)

        self.tool_stack = QStackedWidget()
        self.tool_stack.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Ignored)
        panel.v.addWidget(self.tool_stack, 1)

        # Page 0: 翻译
        trans_page = QWidget()
        tlay = QVBoxLayout(trans_page)
        tlay.setContentsMargins(0, 2, 0, 0)
        tlay.setSpacing(8)

        self.translation_toggle = QPushButton("启用翻译")
        self.translation_toggle.setObjectName("TransToggle")
        self.translation_toggle.setCheckable(True)
        self.translation_toggle.setCursor(Qt.PointingHandCursor)
        self.translation_toggle.setFixedHeight(26)
        self.translation_toggle.toggled.connect(self._on_translation_toggled)
        tlay.addWidget(self.translation_toggle)

        speed_row = QHBoxLayout()
        speed_row.setSpacing(6)
        speed_label = QLabel("渐变速度")
        speed_label.setStyleSheet("color:#4A5160; font-size:12px;")
        speed_row.addWidget(speed_label)
        speed_row.addStretch(1)
        self.translation_speed = MiuixSpinBox()
        self.translation_speed.setObjectName("TransSpeed")
        self.translation_speed.setRange(1, 10)
        self.translation_speed.setSingleStep(1)
        self.translation_speed.setValue(3)
        self.translation_speed.setFixedSize(62, 24)
        self.translation_speed.setToolTip(
            "每个翻译字追加的 \\k 时长；数值越大渐变越慢，单位 10ms")
        self.translation_speed.valueChanged.connect(
            self._on_translation_speed_changed)
        speed_row.addWidget(self.translation_speed)
        tlay.addLayout(speed_row)

        self.translation_auto = MiuixCheckBox("每次应用模板时都自动导入翻译")
        self.translation_auto.setObjectName("TransAuto")
        self.translation_auto.setChecked(True)
        self.translation_auto.toggled.connect(self._on_translation_auto_changed)
        tlay.addWidget(self.translation_auto)
        tlay.addStretch(1)

        buttons = QHBoxLayout()
        buttons.setSpacing(6)
        self.btn_translation_apply = QPushButton("应用翻译")
        self.btn_translation_apply.setObjectName("TransApply")
        self.btn_translation_apply.setCursor(Qt.PointingHandCursor)
        self.btn_translation_apply.setFixedHeight(27)
        self.btn_translation_apply.clicked.connect(self._apply_translations)
        self.btn_translation_cancel = QPushButton("取消翻译")
        self.btn_translation_cancel.setObjectName("TransCancel")
        self.btn_translation_cancel.setCursor(Qt.PointingHandCursor)
        self.btn_translation_cancel.setFixedHeight(27)
        self.btn_translation_cancel.clicked.connect(self._cancel_translations)
        buttons.addWidget(self.btn_translation_cancel, 1)
        buttons.addWidget(self.btn_translation_apply, 1)
        tlay.addLayout(buttons)

        self.translation_status = QLabel("当前工程未导入翻译")
        self.translation_status.setObjectName("TransStatus")
        self.translation_status.setWordWrap(True)
        self.translation_status.setMinimumHeight(26)
        self.translation_status.setAlignment(Qt.AlignLeft | Qt.AlignTop)
        tlay.addWidget(self.translation_status)
        self.tool_stack.addWidget(trans_page)

        # Page 1: 特效（入场渐变 + 演唱者显示卡）
        fx_page = self._build_row_mode_page()
        self.chk_sweep = MiuixCheckBox("入场渐变")
        self.chk_sweep.setChecked(True)
        self.chk_sweep.setToolTip("开启或关闭模板的逐字入场扫光渐变特效；关闭后自动裁剪相关 Lua 函数与模板行")
        fx_page.layout().insertWidget(0, self.chk_sweep)
        self.tool_stack.addWidget(fx_page)

        # Page 2: 演唱者（快捷键绑定与音节标注）
        self.tool_stack.addWidget(self._build_singer_mode_page())

        self.tool_seg.changed.connect(
            lambda v: self.tool_stack.setCurrentIndex(
                0 if v == "翻译" else (1 if v == "特效" else 2)
            )
        )
        return panel

    # ------------------------------------------------------------------ 模式卡
    def _build_mode_card(self) -> Card:
        card = Card()
        card.setMinimumHeight(210)
        card.v.setContentsMargins(14, 12, 14, 12)
        card.v.setSpacing(8)

        top = QHBoxLayout()
        top.setSpacing(8)
        top.addStretch(1)
        self.mode_status = QLabel("")
        self.mode_status.setObjectName("ModeStatus")
        self.mode_status.setStyleSheet("color:#5F6673; font-size:12px;")
        self.mode_status.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.mode_status.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        top.addWidget(self.mode_status, 1)
        card.v.addLayout(top)

        self.mode_stack = QStackedWidget()
        self.mode_stack.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Ignored)
        self.mode_stack.addWidget(self._build_row_mode_page())
        self.mode_stack.addWidget(self._build_singer_mode_page())
        card.v.addWidget(self.mode_stack, 1)
        return card

    def _build_row_mode_page(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)

        sc_top = QHBoxLayout()
        sc_top.setSpacing(8)
        self.chk_singer_card = MiuixCheckBox("启用歌手演唱追踪")
        self.chk_singer_card.toggled.connect(self._on_extras_changed)
        sc_top.addWidget(self.chk_singer_card)
        sc_top.addStretch(1)
        self.btn_fill_singer_card = button("编辑歌手显示", "Secondary")
        self.btn_fill_singer_card.setFixedHeight(28)
        self.btn_fill_singer_card.clicked.connect(self._open_singer_card_editor)
        sc_top.addWidget(self.btn_fill_singer_card)
        lay.addLayout(sc_top)

        self._singer_card_items: list[dict] = []
        self.sc_note = QLabel("点击「编辑歌手显示」可填充、改名或合并多位歌手")
        self.sc_note.setWordWrap(True)
        self.sc_note.setStyleSheet("color:#6E7480; font-size:12px;")
        lay.addWidget(self.sc_note)
        lay.addStretch(1)
        return page

    def _build_singer_mode_page(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 2, 0, 0)
        lay.setSpacing(6)
        hint = QLabel("点击说话人后按任意单键，绑定临时快捷键；"
                      "勾选整行或划选音节后按键即标注。")
        hint.setWordWrap(True)
        hint.setStyleSheet("color:#4A5160; font-size:12px;")
        lay.addWidget(hint)
        self.singer_stack = QStackedWidget()
        self.singer_stack.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Ignored)
        self.singer_list = QListWidget()
        self.singer_list.setMinimumHeight(0)
        self.singer_list.setObjectName("ModeSingerList")
        self.singer_list.setFrameShape(QFrame.NoFrame)
        self.singer_list.setVerticalScrollMode(
            QAbstractItemView.ScrollPerPixel)
        self.singer_list.setSelectionMode(QAbstractItemView.SingleSelection)
        self.singer_list.setStyleSheet(
            "QListWidget#ModeSingerList { background:transparent; border:none;"
            " outline:none; font-size:12px; }"
            "QListWidget#ModeSingerList::item { height:27px; border-radius:6px;"
            " padding:2px 4px; color:#1F2937; }"
            "QListWidget#ModeSingerList::item:hover { background:#F3F5F9; }"
            "QListWidget#ModeSingerList::item:selected { background:#EAF1FF;"
            " color:#1E2430; }")
        self.singer_list.itemClicked.connect(self._on_singer_item_clicked)
        self.singer_stack.addWidget(self.singer_list)
        self.singer_empty = QWidget()
        empty_lay = QVBoxLayout(self.singer_empty)
        empty_lay.setContentsMargins(6, 14, 6, 14)
        empty_lay.setSpacing(7)
        empty_lay.addStretch(1)
        empty_text = QLabel("当前工程还没有导入说话人")
        empty_text.setStyleSheet("color:#6E7480; font-size:12px;")
        empty_text.setAlignment(Qt.AlignCenter)
        empty_lay.addWidget(empty_text)
        self.btn_import_singers = QPushButton("去导入说话人")
        self.btn_import_singers.setObjectName("ModeImportBtn")
        self.btn_import_singers.setCursor(Qt.PointingHandCursor)
        self.btn_import_singers.setFixedHeight(26)
        self.btn_import_singers.clicked.connect(self._open_singer_manager)
        empty_lay.addWidget(self.btn_import_singers, 0, Qt.AlignHCenter)
        empty_lay.addStretch(1)
        self.singer_stack.addWidget(self.singer_empty)
        lay.addWidget(self.singer_stack, 1)
        note = QLabel("临时快捷键仅本次会话有效，不写入全局库。")
        note.setStyleSheet("color:#6E7480; font-size:11.5px;")
        lay.addWidget(note)
        return page

    # ------------------------------------------------------------------ 模板库
    def _current_template_entry(self) -> dict | None:
        try:
            wanted = self.template_path.resolve()
        except OSError:
            return None
        for entry in template_library.items():
            try:
                if Path(entry["path"]).resolve() == wanted:
                    return entry
            except OSError:
                continue
        return None

    def _custom_entries(self) -> list[dict]:
        entries = list(template_library.items())
        current = self._current_template_entry()
        if current is None and self.template_path.is_file():
            try:
                is_builtin = self.template_path.resolve() == \
                    template_library.builtin_path().resolve()
            except OSError:
                is_builtin = False
            if not is_builtin:
                transient = self._transient_template or self.template_path
                if transient.is_file():
                    display = ("工程内样式，覆盖默认模板"
                               if transient.name == "project_template.ass"
                               else transient.name)
                    entries.insert(0, {
                        "id": "__current__", "name": display,
                        "path": str(transient), "transient": True,
                        "default": False})
        return entries

    def _sync_template_controls(self, select_path: Path | None = None) -> None:
        """固定使用解耦后的内置模板。"""
        default = template_library.default_template()
        self.template_path = Path(default.get("path") or template_library.builtin_path())
        self._template_custom = False
        self._refresh_run_state()

    def _same_path(self, left, right) -> bool:
        try:
            return Path(left).resolve() == Path(right).resolve()
        except OSError:
            return False

    def _current_template_display(self) -> str:
        return template_library.BUILTIN_NAME

    def _refresh_path_label(self) -> None:
        pass

    def _on_template_mode_toggled(self, checked: bool) -> None:
        if self._template_syncing or not checked:
            return
        if self.radio_default.isChecked():
            self._template_custom = False
            default = template_library.default_template()
            self._adopt_template(Path(default["path"]), emit=True)
            self._sync_template_controls()
        else:
            self._template_custom = True
            self.template_combo.show()
            self._sync_template_controls()
            if self._template_entries:
                self._adopt_template(
                    Path(self._template_entries[0]["path"]), emit=True)
            self._refresh_run_state()

    def _on_template_combo_changed(self, index: int) -> None:
        if self._template_syncing or index < 0:
            return
        if index >= len(self._template_entries):
            return
        entry = self._template_entries[index]
        self._adopt_template(Path(entry["path"]), emit=True)

    def _adopt_template(self, path: Path, emit: bool = False) -> None:
        path = Path(path)
        changed = True
        try:
            changed = path.resolve() != self.template_path.resolve()
        except OSError:
            pass
        self.template_path = path
        if path not in (self._transient_template,):
            current = self._current_template_entry()
            if current is None and path.is_file():
                try:
                    if path.resolve() != template_library.builtin_path().resolve():
                        self._transient_template = path
                except OSError:
                    pass
        self._refresh_path_label()
        if emit and changed:
            self.templateChanged.emit(str(path))
        self._refresh_run_state()

    def _open_template_manager(self) -> None:
        dlg = TemplateManagerDialog(self)
        dlg.exec()
        if not dlg.changed:
            return
        default = template_library.default_template()
        if not self._template_custom:
            self._adopt_template(Path(default["path"]), emit=True)
        self._sync_template_controls()
        self.status_msg.setText("模板库已更新")
        self.status_msg.setStyleSheet("color:#8A909C; font-size:11px;")

    # ------------------------------------------------------------------ 工具链
    def refresh_toolchain(self) -> None:
        self.tool = template.toolchain_info()
        ok = bool(self.tool.get("ok"))
        if ok:
            self.status_msg.setText("aegisub-cli 就绪")
            self.status_msg.setStyleSheet("color:#8A909C; font-size:11px;")
        else:
            reason = self.tool.get("reason") or "aegisub-cli 不可用"
            self.status_msg.setText(reason)
            self.status_msg.setStyleSheet("color:#C93A3F; font-size:11px;")
            self.status_msg.setToolTip(
                ver if (ver := self.tool.get("cli")) else reason)
        self._refresh_path_label()
        self._refresh_run_state()

    # ------------------------------------------------------------------ 数据
    def set_project(self, project: dict | None) -> None:
        new_id = str((project or {}).get("id") or "")
        if new_id != self._shortcut_project_id:
            self._shortcut_project_id = new_id
            self._singer_shortcuts.clear()
            self._shortcut_to_singer.clear()
            self._binding_singer = None
            self._pressed_keys.clear()
            self._pressed_order.clear()
            self._pending_combo.clear()
            self._key_settle.stop()
        self.project = project
        self.result = None
        self._transient_template = None
        saved = ((project or {}).get("template") or {}).get("path")
        if saved and Path(saved).is_file():
            self.template_path = Path(saved)
        else:
            self.template_path = template_library.builtin_path()
        default_path = Path(template_library.default_template()["path"])
        # 内置模板或库默认模板都算「使用默认模板」；其余路径才进入自定义。
        self._template_custom = (
            not self._same_path(self.template_path, default_path)
            and not self._same_path(self.template_path,
                                    template_library.builtin_path()))
        if project:
            self.player.set_project(project)
        self._reload_tracks()
        self._sync_template_controls()
        self._refresh_singer_list()
        meta = ((project or {}).get("artifacts") or {}).get("sub") or {}
        self._restore_params(settings.load_template_defaults())
        if meta:
            self._show_result(meta)
        else:
            self._clear_result()
        self._refresh_run_state()
        self.btn_export.setEnabled(bool(project))
        self._update_row_info()
        self._load_translation_settings()
        self._load_extras_settings()
        if self._mode == MODE_SINGERS:
            QTimer.singleShot(0, self._sync_ruby_position)

    def _extras_config(self) -> dict:
        cfg = dict(self._extras_raw)
        spec = ", ".join(
            f"{it['actor']}={it['display']}" if it.get("display") and it["display"] != it["actor"] else str(it.get("actor") or "")
            for it in self._singer_card_items if isinstance(it, dict) and it.get("actor")
        )
        cfg["singer_card"] = {
            "enabled": bool(self.chk_singer_card.isChecked()),
            "items": list(self._singer_card_items),
            "spec": spec,
        }
        return cfg

    def _load_extras_settings(self) -> None:
        raw = ((self.project or {}).get("template_extras") or {}) if self.project else {}
        self._extras_raw = dict(raw) if isinstance(raw, dict) else {}
        sc = self._extras_raw.get("singer_card") or {}
        self.chk_singer_card.blockSignals(True)
        try:
            self.chk_singer_card.setChecked(bool(sc.get("enabled", False)))
            items = sc.get("items")
            if isinstance(items, list) and items:
                self._singer_card_items = [
                    {"actor": str(it.get("actor") or "").strip(),
                     "display": str(it.get("display") or it.get("actor") or "").strip()}
                    for it in items if isinstance(it, dict) and str(it.get("actor") or "").strip()
                ]
            elif sc.get("spec"):
                self._singer_card_items = template.parse_singer_card_spec(
                    str(sc.get("spec") or ""), self.project)
            else:
                self._singer_card_items = []
        finally:
            self.chk_singer_card.blockSignals(False)
        self._sync_singer_card_availability()

    def _singer_card_count(self) -> int:
        if self._singer_card_items:
            return len(self._singer_card_items)
        return len(template.collect_project_singer_card_items(self.project))

    def _sync_singer_card_availability(self) -> None:
        count = self._singer_card_count()
        eligible = count >= 2
        self.chk_singer_card.setEnabled(eligible)
        if not eligible and self.chk_singer_card.isChecked():
            self.chk_singer_card.blockSignals(True)
            self.chk_singer_card.setChecked(False)
            self.chk_singer_card.blockSignals(False)
            if self.project:
                self.project["template_extras"] = self._extras_config()
        if eligible:
            merged = sum(1 for it in self._singer_card_items if ";" in str(it.get("actor") or ""))
            extra = f"（含 {merged} 组合并）" if merged else ""
            self.sc_note.setText(f"已配置 {count} 项{extra} · 停止时间取字幕最晚结束时间")
        else:
            self.sc_note.setText(f"歌手演唱追踪需至少 2 位歌手才可启用，当前 {count} 位")

    def _on_extras_changed(self, *_args) -> None:
        if not self.project:
            return
        self.project["template_extras"] = self._extras_config()
        try:
            projects.save(self.project)
        except OSError:
            pass
        self.dataChanged.emit()

    def _open_singer_card_editor(self) -> None:
        from .singer_card_editor import SingerCardEditorDialog  # noqa: PLC0415

        dlg = SingerCardEditorDialog(self.project, self._singer_card_items, parent=self)
        if not dlg.exec():
            return
        self._singer_card_items = dlg.result_items()
        self._sync_singer_card_availability()
        self._on_extras_changed()
        if self._singer_card_items:
            self.notified.emit(f"已保存 {len(self._singer_card_items)} 项歌手显示配置")

    def _restore_params(self, params: dict) -> None:
        if "sweep" in params:
            self.chk_sweep.setChecked(bool(params.get("sweep", True)))

    def _params(self) -> dict:
        defaults = settings.load_template_defaults()
        return {
            "advance": int(defaults.get("advance", 3000)),
            "extend": int(defaults.get("extend", 1000)),
            "sep": int(defaults.get("sep", 4000)),
            "countdown": bool(defaults.get("countdown", True)),
            "countdown_text": str(defaults.get("countdown_text") or "●●●"),
            "play_res": list(defaults.get("play_res") or [1920, 1080]),
            "singer_color": bool(defaults.get("singer_color", True)),
            "sweep": bool(self.chk_sweep.isChecked()),
            "template": str(self.template_path),
            "translation": self._translation_config(),
            "extras": self._extras_config(),
            "furigana_offset": int(defaults.get("furigana_offset", 18)),
            "template_style": defaults.get("template_style") or {},
        }

    def on_settings_updated(self) -> None:
        defaults = settings.load_template_defaults()
        self._restore_params(defaults)
        if hasattr(self, "ruby_view"):
            self.ruby_view.set_furigana_offset(
                int(defaults.get("furigana_offset", 18)))
        self._refresh_ruby_model()
        if self.project:
            self.status_hint.setText("全局设置已更新：重新应用模板后生效")

    def set_status(self, status: str | None) -> None:
        if status == "running" and not self._running:
            self._set_running(True)

    def _tracks_from_project(self) -> list[dict]:
        project = self.project
        if not project:
            return []
        pages = (alignment.build(project) or {}).get("pages") or []
        tracks = []
        for page_index, page in enumerate(pages):
            tracks.append({
                "name": str(page.get("name") or f"页{page_index + 1}"),
                "page": page_index,
                "lines": page.get("lines") or [],
            })
        if tracks:
            return tracks
        for page_index, page in enumerate(
                ((project.get("lyrics") or {}).get("pages") or [])):
            tracks.append({
                "name": str(page.get("name") or
                            ("主词" if page_index == 0 else f"页{page_index + 1}")),
                "page": page_index, "lines": [],
            })
        return tracks or [{"name": "主词", "page": 0, "lines": []}]

    def _reload_tracks(self) -> None:
        self._long_press.stop()
        self._pressing = False
        self._paint_active = False
        self._checked.clear()
        self._anchor_row = None
        self._current_row = None
        self._tracks = self._tracks_from_project()
        self._current_track = max(0, min(self._current_track,
                                         len(self._tracks) - 1))
        self._rebuild_track_tabs()
        self._populate_table()
        self._refresh_singer_list()
        self._update_row_info()

    def _rebuild_track_tabs(self) -> None:
        names = [t.get("name") or f"轨 {i + 1}" for i, t in enumerate(self._tracks)]
        if not names:
            self.track_bar.set_items(["无轨道"], "无轨道")
            self.track_bar.setEnabled(False)
            self._track_buttons = []
            return
        self.track_bar.setEnabled(True)
        active = (names[self._current_track]
                  if 0 <= self._current_track < len(names) else names[0])
        self.track_bar.set_items(names, active)
        self._track_buttons = list(self.track_bar.group.buttons())

    def _on_track_selected(self, name: str) -> None:
        names = [t.get("name") or f"轨 {i + 1}" for i, t in enumerate(self._tracks)]
        for idx, nm in enumerate(names):
            if nm == name:
                self._switch_track(idx)
                return

    def _switch_track(self, index: int) -> None:
        if not (0 <= index < len(self._tracks)):
            return
        self._current_track = index
        name = self._tracks[index].get("name") or f"轨 {index + 1}"
        self.track_bar.set_current(name)
        self._checked.clear()
        self._anchor_row = None
        self._current_row = None
        self._populate_table()
        self._refresh_singer_list()
        self._update_row_info()

    def _populate_table(self) -> None:
        table = self.lines_table
        table.setUpdatesEnabled(False)
        table.clearContents()
        table.setRowCount(0)
        self._checked.clear()
        self._anchor_row = None
        self._line_rows = []
        rows: list[dict] = []
        track = self._tracks[self._current_track] if self._tracks else None
        page_index = int(track.get("page", 0)) if track is not None else 0
        trans_map = template.translation_map(self.project) if self.project else {}
        if track is not None:
            for line_index, line in enumerate(track.get("lines") or []):
                units = line.get("units") or []
                plain = line.get("plain") or ""
                if not plain and units:
                    plain = "".join(str(u.get("base") or "")
                                    for u in units
                                    if u.get("base") not in (None, "#"))
                rows.append({
                    "page": page_index,
                    "line": line_index,
                    "line_ref": line,
                    "start": int(line.get("start", 0)),
                    "end": int(line.get("end", 0)),
                    "actor": str(line.get("actor") or line.get("singer") or ""),
                    "text": str(plain or ""),
                    "translation": str(trans_map.get(
                        (page_index, line_index)) or ""),
                })
        table.setRowCount(len(rows))
        for row, rec in enumerate(rows):
            check_item = QTableWidgetItem()
            check_item.setData(CHECK_ROLE, False)
            check_item.setFlags(Qt.ItemIsEnabled)
            table.setItem(row, 0, check_item)
            values = (str(row + 1), format_time(rec["start"]),
                      format_time(rec["end"]), rec["actor"] or "—", rec["text"])
            for offset, value in enumerate(values):
                col = offset + 1
                cell = QTableWidgetItem(str(value))
                if col < 5:
                    cell.setTextAlignment(Qt.AlignCenter)
                elif col == 5:
                    cell.setToolTip(rec["text"])
                table.setItem(row, col, cell)
            if not rec["actor"]:
                actor_item = table.item(row, 4)
                if actor_item is not None:
                    actor_item.setForeground(QBrush(QColor("#A6ABB5")))
        table.setUpdatesEnabled(True)
        table.resizeColumnsToContents()
        if table.columnWidth(0) < 32:
            table.setColumnWidth(0, 32)
        self._line_rows = rows
        self._refresh_ruby_model()
        self._sync_selection_ui()

    def _refresh_row(self, row: int) -> None:
        if not (0 <= row < len(self._line_rows)):
            return
        rec = self._line_rows[row]
        checked = row in self._checked
        check_item = self.lines_table.item(row, 0)
        if check_item is not None:
            check_item.setData(CHECK_ROLE, checked)
        if checked:
            brush = QBrush(QColor("#EAF2FF"))
        elif row == self._current_row:
            brush = QBrush(QColor("#F5F8FF"))
        else:
            brush = QBrush()
        for col in range(0, 6):
            item = self.lines_table.item(row, col)
            if item is not None:
                item.setBackground(brush)
        actor_item = self.lines_table.item(row, 4)
        if actor_item is not None:
            actor = rec.get("actor") or ""
            actor_item.setText(actor or "—")
            actor_item.setForeground(QBrush(
                QColor("#1E2430") if actor else QColor("#A6ABB5")))
            actor_item.setToolTip(actor)
        self.lines_table.viewport().update()

    def _set_current_row(self, row: int | None) -> None:
        old = self._current_row
        self._current_row = row
        if old is not None and old != row:
            self._refresh_row(old)
        if row is not None:
            self._refresh_row(row)
        self._update_row_info()

    def _sync_selection_ui(self) -> None:
        total = len(self._line_rows)
        selected = len(self._checked)
        state = 0
        if total and selected == total:
            state = 1
        elif selected:
            state = 2
        self.lines_table.horizontalHeader().set_check_state(state)
        self._update_row_info()
        if self._mode == MODE_ROWS:
            if self._long_press_used:
                self._set_mode_status(f"多选 · 已选 {selected} 行")
            elif selected:
                self._set_mode_status(f"已选 {selected} 行")
            else:
                self._set_mode_status("")

    def _update_row_info(self) -> None:
        if not hasattr(self, "info_line"):
            return
        row = self._current_row
        if row is not None and not (0 <= row < len(self._line_rows)):
            row = None
        if row is None and self._checked:
            row = min(self._checked)
        if row is None or not (0 <= row < len(self._line_rows)):
            self.info_line.setText("—")
            self.info_start.setText("—")
            self.info_end.setText("—")
            self.info_actor.setText("—")
            self.info_text.setText("点击或勾选一行查看歌词")
            return
        rec = self._line_rows[row]
        track = self._tracks[self._current_track]["name"] \
            if self._tracks else ""
        translation_view = (self._mode == MODE_SINGERS
                            and self._ruby_source == "translation")
        label = f"{row + 1:02d}  ·  {track}"
        if translation_view:
            label += "  ·  翻译"
        self.info_line.setText(label)
        self.info_start.setText(format_time(rec["start"]))
        self.info_end.setText(format_time(rec["end"]))
        actor = str(rec.get("actor") or "").strip()
        if translation_view:
            overrides: list[str] = []
            for value in (rec.get("line_ref") or {}).get(
                    "translation_actors") or []:
                for name in str(value or "").split(";"):
                    name = name.strip()
                    if name and name != actor and name not in overrides:
                        overrides.append(name)
            if overrides:
                prefix = f"{actor} · " if actor else ""
                actor = prefix + "局部：" + "、".join(overrides[:3])
        elif not actor:
            local: list[str] = []
            for unit in (rec.get("line_ref") or {}).get("units") or []:
                for name in str(unit.get("actor") or "").split(";"):
                    name = name.strip()
                    if name and name not in local:
                        local.append(name)
            if local:
                actor = "局部：" + "、".join(local[:3])
        self.info_actor.setText(actor or "未标注")
        self.info_actor.setToolTip(actor)
        if translation_view:
            self.info_text.setText(rec.get("translation") or "无翻译")
        else:
            self.info_text.setText(rec.get("text") or "—")

    def _set_mode_status(self, text: str) -> None:
        self.mode_status.setText(text)
        self.mode_status.setToolTip(text)

    # ------------------------------------------------------------------ 选择
    def _set_row_checked(self, row: int, checked: bool) -> None:
        if not (0 <= row < len(self._line_rows)):
            return
        if checked:
            self._checked.add(row)
        else:
            self._checked.discard(row)
        self._refresh_row(row)

    def _toggle_row(self, row: int) -> None:
        if 0 <= row < len(self._line_rows):
            self._set_row_checked(row, row not in self._checked)

    def _set_selection(self, rows) -> None:
        wanted = {r for r in rows if 0 <= r < len(self._line_rows)}
        changed = wanted.symmetric_difference(self._checked)
        self._checked = wanted
        for row in changed:
            self._refresh_row(row)

    def _replace_selection(self, row: int) -> None:
        self._set_selection({row})
        self._sync_selection_ui()

    def _select_range(self, start: int, end: int, additive: bool = True) -> None:
        lo, hi = sorted((start, end))
        wanted = set(range(max(0, lo), min(len(self._line_rows) - 1, hi) + 1))
        if additive:
            wanted |= self._checked
        self._set_selection(wanted)
        self._sync_selection_ui()

    def _clear_selection(self) -> None:
        self._set_selection(set())
        self._anchor_row = None
        self._sync_selection_ui()

    def _on_header_section_clicked(self, column: int) -> None:
        if column != 0:
            return
        total = len(self._line_rows)
        if not total:
            return
        if len(self._checked) == total:
            self._set_selection(set())
        else:
            self._set_selection(range(total))
        self._sync_selection_ui()

    # ------------------------------------------------------------------ 鼠标
    def _row_at(self, pos: QPoint) -> int:
        index = self.lines_table.indexAt(pos)
        return index.row() if index.isValid() else -1

    def _table_press(self, event) -> None:
        if event.button() != Qt.LeftButton:
            return
        self._long_press.stop()
        pos = event.position().toPoint()
        index = self.lines_table.indexAt(pos)
        row = index.row() if index.isValid() else -1
        col = index.column() if index.isValid() else -1
        self._pressing = row >= 0
        self._press_row, self._press_col = row, col
        self._press_pos = pos
        self._press_used = False
        self._press_moved = False
        self._long_press_used = False
        self._skip_double = False
        self._paint_active = False
        self._last_paint_row = row
        if row < 0:
            return
        self._set_current_row(row)
        previous_anchor = self._anchor_row
        self._anchor_row = row
        if col == 0:
            self._toggle_row(row)
            self._sync_selection_ui()
            self._press_used = True
            self._paint_active = True
            self._paint_value = row in self._checked
            return
        self._long_press.start()

    def _table_move(self, event) -> None:
        if not self._pressing:
            return
        pos = event.position().toPoint()
        if (pos - self._press_pos).manhattanLength() > 6:
            self._press_moved = True
            if self._long_press.isActive():
                self._long_press.stop()
        if self._paint_active:
            self._auto_scroll(pos)
            row = self._row_at(pos)
            if row >= 0:
                self._paint_rows_to(row)

    def _auto_scroll(self, pos: QPoint) -> None:
        table = self.lines_table
        bar = table.verticalScrollBar()
        viewport = table.viewport()
        if pos.y() < 18:
            bar.setValue(bar.value() - max(6, bar.singleStep()))
        elif pos.y() > viewport.height() - 18:
            bar.setValue(bar.value() + max(6, bar.singleStep()))

    def _paint_rows_to(self, row: int) -> None:
        if not self._paint_active:
            return
        start = self._last_paint_row if self._last_paint_row >= 0 else row
        if start < 0:
            start = row
        step = 1 if row >= start else -1
        for current in range(start, row + step, step):
            if 0 <= current < len(self._line_rows):
                self._set_row_checked(current, self._paint_value)
        self._last_paint_row = row
        self._sync_selection_ui()

    def _on_long_press(self) -> None:
        if not self._pressing or self._press_moved:
            return
        if self._press_row < 0 or self._press_col == 0:
            return
        if self._mode != MODE_ROWS:
            return
        self._long_press_used = True
        self._paint_active = True
        self._paint_value = True
        self._last_paint_row = self._press_row
        self._set_row_checked(self._press_row, True)
        self._anchor_row = self._press_row
        self.lines_table.viewport().setCursor(Qt.CrossCursor)
        self._sync_selection_ui()
        self._set_mode_status(f"多选 · 已选 {len(self._checked)} 行，拖动连续勾选")

    def _table_release(self, event) -> None:
        if event.button() != Qt.LeftButton:
            return
        self._long_press.stop()
        self.lines_table.viewport().setCursor(Qt.ArrowCursor)
        if not self._pressing:
            return
        row = self._press_row
        moved = self._press_moved
        used = self._press_used or self._long_press_used or self._paint_active
        if not moved and not used and row >= 0 and self._press_col != 0:
            if 0 <= row < len(self._line_rows):
                rec = self._line_rows[row]
                self._set_current_row(row)
                self.player.seek_preview(int(rec["start"]))
        self._pressing = False
        self._paint_active = False
        self._last_paint_row = -1
        self._update_row_info()

    def _on_line_double_clicked(self, row: int, column: int) -> None:
        if self._mode != MODE_ROWS or column == 0 or self._skip_double:
            return
        if self._long_press_used or not (0 <= row < len(self._line_rows)):
            return
        self._set_current_row(row)
        rec = self._line_rows[row]
        self.editLineRequested.emit(int(rec["page"]), int(rec["line"]))

    def _set_mode(self, mode: str) -> None:
        if mode not in (MODE_ROWS, MODE_SINGERS):
            return
        self._mode = mode
        self.mode_bar.set_current("歌手标注模式" if mode == MODE_SINGERS else "行模式")
        self.body_stack.setCurrentIndex(1 if mode == MODE_SINGERS else 0)
        self.lines_table.viewport().setCursor(Qt.ArrowCursor)
        if mode == MODE_SINGERS:
            self.font_box.show()
            self.align_bar.show()
            self.lang_bar.show()
            self._sync_ruby_source_ui()
            self._auto_scroll_paused = False
            self._auto_scroll_hold = False
            self._auto_scroll_resume.stop()
            self._clear_selection()
            self._refresh_ruby_model()
            self.tool_seg.set_current("歌手", emit=True)
            self._refresh_singer_list()
            QTimer.singleShot(0, self._sync_ruby_position)
            if not self._singer_records:
                self._set_mode_status("先导入说话人")
            else:
                self._set_mode_status("点击说话人绑定临时快捷键")
        else:
            self.font_box.hide()
            self.align_bar.hide()
            self.lang_bar.hide()
            self._auto_scroll_resume.stop()
            self._auto_scroll_paused = False
            self._auto_scroll_hold = False
            self._stop_ruby_scroll()
            self.ruby_view.clear_selection()
            self._sync_selection_ui()

    # ------------------------------------------------------------------ 演唱者
    def _refresh_singer_list(self) -> None:
        self._singer_records = (
            singers.project_singers(self.project) if self.project else [])
        self._singer_colors = {}
        for rec in self._singer_records:
            name = str(rec.get("name") or "").strip()
            if name:
                self._singer_colors[name] = colors.ass_to_qcolor(
                    rec.get("primary") or "&H00FFFFFF&")
        self._prune_shortcuts()
        self.singer_list.blockSignals(True)
        self.singer_list.clear()
        for rec in self._singer_records:
            name = str(rec.get("name") or "").strip()
            if not name:
                continue
            item = QListWidgetItem()
            item.setData(Qt.UserRole, name)
            item.setSizeHint(QSize(0, 27))
            self.singer_list.addItem(item)
            self.singer_list.setItemWidget(
                item, self._make_singer_item(name))
        self.singer_list.blockSignals(False)
        self.singer_stack.setCurrentIndex(0 if self._singer_records else 1)
        if self._binding_singer:
            for row in range(self.singer_list.count()):
                if self.singer_list.item(row).data(Qt.UserRole) == \
                        self._binding_singer:
                    self.singer_list.setCurrentRow(row)
                    break

    def _make_singer_item(self, name: str) -> QWidget:
        widget = QWidget()
        widget.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        lay = QHBoxLayout(widget)
        lay.setContentsMargins(5, 2, 6, 2)
        lay.setSpacing(6)
        dot = QLabel()
        dot.setFixedSize(10, 10)
        color = self._singer_colors.get(name, QColor("#C7CCD6"))
        dot.setStyleSheet(
            f"background:{color.name()}; border-radius:5px;")
        lay.addWidget(dot)
        label = QLabel(name)
        label.setStyleSheet("color:#1F2937; font-size:11.5px;")
        lay.addWidget(label)
        lay.addStretch(1)
        badge = QLabel()
        if self._binding_singer == name:
            badge.setText("请按键…")
            badge.setStyleSheet(
                "background:#FFF2D9; color:#B4761B; border-radius:7px;"
                " padding:1px 6px; font-size:10px; font-weight:600;")
        else:
            key = self._singer_shortcuts.get(name)
            badge.setText(key or "—")
            if key:
                badge.setStyleSheet(
                    "background:#EAF1FF; color:#2A6BDB; border-radius:7px;"
                    " padding:1px 6px; font-size:10px; font-weight:600;")
            else:
                badge.setStyleSheet(
                    "color:#B3B9C4; font-size:10px; padding:1px 4px;")
        badge.setMinimumWidth(28)
        badge.setAlignment(Qt.AlignCenter)
        lay.addWidget(badge)
        return widget

    def _prune_shortcuts(self) -> None:
        names = {str(rec.get("name") or "").strip()
                 for rec in self._singer_records}
        for name in list(self._singer_shortcuts):
            if name not in names:
                key = self._singer_shortcuts.pop(name)
                self._shortcut_to_singer.pop(key, None)
        self._pressed_keys = {
            key for key in self._pressed_keys if key in self._shortcut_to_singer}
        if self._binding_singer and self._binding_singer not in names:
            self._binding_singer = None

    def _on_singer_item_clicked(self, item: QListWidgetItem) -> None:
        name = str(item.data(Qt.UserRole) or "")
        if not name:
            return
        self._arm_shortcut(name)

    def _arm_shortcut(self, name: str) -> None:
        self._binding_singer = name
        self._pressed_keys.clear()
        self._pressed_order.clear()
        self._pending_combo.clear()
        self._key_settle.stop()
        self._refresh_singer_list()
        self._set_mode_status(f"请为「{name}」按键…，Esc 取消")

    def _shortcut_key_label(self, event) -> str:
        key = event.key()
        if key in (Qt.Key_Shift, Qt.Key_Control, Qt.Key_Alt, Qt.Key_Meta,
                   Qt.Key_unknown, Qt.Key_Escape):
            return ""
        if Qt.Key_F1 <= key <= Qt.Key_F12:
            return f"F{key - Qt.Key_F1 + 1}"
        text = event.text()
        if len(text) == 1 and text.isprintable() and not text.isspace():
            return text.upper() if text.isalpha() else text
        if Qt.Key_A <= key <= Qt.Key_Z:
            return chr(key).upper()
        if Qt.Key_0 <= key <= Qt.Key_9:
            return chr(key)
        return ""

    def _bind_shortcut(self, label: str) -> None:
        name = self._binding_singer
        if not name or not label:
            return
        prev_key = self._singer_shortcuts.get(name)
        if prev_key and prev_key != label:
            self._shortcut_to_singer.pop(prev_key, None)
        old = self._shortcut_to_singer.get(label)
        conflict = ""
        if old and old != name:
            self._singer_shortcuts.pop(old, None)
            conflict = f"；「{label}」原属于 {old}，已改绑"
        self._singer_shortcuts[name] = label
        self._shortcut_to_singer[label] = name
        self._binding_singer = None
        self._pressed_keys.clear()
        self._pressed_order.clear()
        self._pending_combo.clear()
        self._refresh_singer_list()
        self._set_mode_status(f"已绑定 {label} → {name}{conflict}")
        if conflict:
            self.notified.emit(f"快捷键 {label} 已从 {old} 改绑给 {name}")

    def _settle_shortcut_combo(self) -> None:
        labels = list(self._pending_combo)
        self._pending_combo.clear()
        self._pressed_order.clear()
        names: list[str] = []
        for label in labels:
            name = self._shortcut_to_singer.get(label)
            if name and name not in names:
                names.append(name)
        if not names:
            return
        self._apply_names_to_targets(names)

    def _key_was_pressed(self, event) -> bool:
        label = self._shortcut_key_label(event)
        if not label:
            return False
        return label in self._shortcut_to_singer or label in self._pressed_keys

    def _handle_shortcut_key(self, event) -> bool:
        if not self.isVisible() or self._mode != MODE_SINGERS:
            return False
        if QApplication.activeModalWidget() is not None:
            return False
        if QApplication.activePopupWidget() is not None:
            return False
        focus = QApplication.focusWidget()
        if isinstance(focus, (QLineEdit, QSpinBox, QComboBox)):
            return False
        if self._binding_singer:
            if event.key() == Qt.Key_Escape:
                self._binding_singer = None
                self._refresh_singer_list()
                self._set_mode_status("已取消快捷键绑定")
                return True
            if event.isAutoRepeat():
                return True
            label = self._shortcut_key_label(event)
            if not label:
                return False
            self._bind_shortcut(label)
            return True
        label = self._shortcut_key_label(event)
        if not label or label not in self._shortcut_to_singer:
            return False
        if event.isAutoRepeat():
            return True
        if label not in self._pressed_keys:
            self._pressed_keys.add(label)
            if label not in self._pressed_order:
                self._pressed_order.append(label)
            if label not in self._pending_combo:
                self._pending_combo.append(label)
            self._key_settle.start()
        return True

    def _handle_shortcut_release(self, event) -> bool:
        if not self.isVisible() or self._mode != MODE_SINGERS:
            return False
        if event.isAutoRepeat():
            return False
        label = self._shortcut_key_label(event)
        if not label or label not in self._pressed_keys:
            return False
        self._pressed_keys.discard(label)
        if not self._pressed_keys and self._key_settle.isActive():
            self._key_settle.stop()
            self._settle_shortcut_combo()
        return True

    def eventFilter(self, obj, event):  # noqa: N802
        if event.type() == QEvent.Resize and self._video_expanded \
                and obj is self._video_overlay_host \
                and self._video_overlay is not None:
            self._video_overlay.setGeometry(obj.rect())
        if event.type() == QEvent.KeyPress:
            if self._video_expanded and event.key() == Qt.Key_Escape:
                self._set_video_expanded(False)
                return True
            if self._handle_shortcut_key(event):
                return True
        elif event.type() == QEvent.KeyRelease:
            if self._handle_shortcut_release(event):
                return True
        elif event.type() == QEvent.Wheel and self._mode == MODE_SINGERS \
                and hasattr(self, "ruby_scroll"):
            target = obj if isinstance(obj, QWidget) else None
            if (obj is self.ruby_scroll or obj is self.ruby_scroll.viewport()
                    or obj is self.ruby_view
                    or (target is not None
                        and self.ruby_scroll.isAncestorOf(target))):
                self._pause_auto_scroll()
        return super().eventFilter(obj, event)

    def _translation_available(self) -> bool:
        return bool(self.project and template.translation_line_count(self.project))

    def _translation_units_for(self, line: dict, text: str) -> list[dict]:
        """翻译行 → RubyLyricsView 的逐字单元。

        翻译没有逐音时轴，按整行时长平均分配到每个字；actor 沿用行级
        演唱者，ASS 翻译模板也是按行取演唱者色。
        """
        start = int(line.get("start", 0) or 0)
        end = int(line.get("end", start) or start)
        duration_cs = max(1, (end - start) // 10)
        line_actor = str(line.get("actor") or line.get("singer") or "")
        per_char = [str(value or "").strip()
                    for value in (line.get("translation_actors") or [])]
        text = str(text or "")
        if not text:
            return [{"base": "无翻译", "furi": "", "dur": duration_cs,
                     "actor": line_actor}]
        chars = list(text)
        duration_cs = max(duration_cs, len(chars))
        each, extra = divmod(duration_cs, len(chars))
        units: list[dict] = []
        for index, char in enumerate(chars):
            actor = (per_char[index]
                     if index < len(per_char) and per_char[index]
                     else line_actor)
            units.append({"base": char, "furi": "",
                          "dur": each + (1 if index < extra else 0),
                          "actor": actor})
        return units

    def _sync_ruby_source_ui(self) -> None:
        has_translation = self._translation_available()
        if not has_translation and self._ruby_source == "translation":
            self._ruby_source = "original"
        self.lang_bar.set_current(
            "翻译" if self._ruby_source == "translation" else "原词")
        self.btn_translation.setEnabled(has_translation)
        self.btn_translation.setToolTip(
            "显示当前轨对应的翻译原文，可逐字标注歌手"
            if has_translation else "当前工程没有翻译原文")
        if hasattr(self, "ruby_view"):
            self.ruby_view.set_show_furigana(
                self._ruby_source == "original")

    def _set_ruby_source(self, source: str) -> None:
        if source not in ("original", "translation"):
            return
        if source == "translation" and not self._translation_available():
            source = "original"
        changed = source != self._ruby_source
        self._ruby_source = source
        if changed and hasattr(self, "ruby_view"):
            self.ruby_view.clear_selection()
            self._clear_selection()
        self._sync_ruby_source_ui()
        self._refresh_ruby_model()
        self._update_row_info()
        if self._mode == MODE_SINGERS:
            self._set_mode_status(
                "翻译视图 · 可按字标注歌手" if source == "translation"
                else "原词视图 · 可按音节标注歌手")
            QTimer.singleShot(0, self._sync_ruby_position)

    @staticmethod
    def _style_flag(style, key: str) -> bool:
        value = str((style.values if style is not None else {}).get(key, "0"))
        try:
            return float(value) != 0.0
        except ValueError:
            return value.strip().lower() in ("true", "yes")

    def _ruby_style_names(self) -> tuple[str, str]:
        track_name = ""
        page_index = max(0, self._current_track)
        if self._tracks and 0 <= self._current_track < len(self._tracks):
            track_name = str(self._tracks[self._current_track].get("name") or "")
            page_index = int(self._tracks[self._current_track].get("page", page_index))
        gname = template.page_bound_style_group(self.project, track_name, page_index)
        binding = settings.resolve_style_group(gname, page_index) or settings.resolve_style_group("主词", 0) or {}
        styles = list(binding.get("styles") or ["K1"])
        trans = list(binding.get("trans_styles") or [])
        translation = self._ruby_source == "translation"
        if translation:
            base = next((t for t in trans if str(t or "").strip()), "")
            if not base:
                base = settings.derive_translation_style(styles[0]) or "K1翻译"
        else:
            base = styles[0]
        return base, base + "-furigana"

    def _ruby_style_map(self) -> dict[str, assfile.Style]:
        styles: dict[str, assfile.Style] = {}
        if self.project:
            for style in template.project_styles(self.project):
                styles[style.name] = style
        if styles:
            return styles
        try:
            doc = assfile.load(self.template_path)
        except Exception:  # noqa: BLE001
            return {}
        return {style.name: style for style in doc.styles}

    def _apply_ruby_style_font(self) -> None:
        if not hasattr(self, "ruby_view") or not self.project:
            return
        base_name, furi_name = self._ruby_style_names()
        styles = self._ruby_style_map()
        style = styles.get(base_name)
        furi_style = styles.get(furi_name)
        if style is None and self._ruby_source == "translation":
            style = styles.get("K1翻译")
            furi_style = styles.get("K1翻译-furigana")
        if style is None:
            style = styles.get("K1")
            furi_style = styles.get("K1-furigana")
        base_font = str((style.values if style is not None else {}).get(
            "Fontname") or "")
        furi_font = str((furi_style.values if furi_style is not None else {}).get(
            "Fontname") or base_font)
        self.ruby_view.set_style_fonts(
            base_font, furi_font,
            self._style_flag(style, "Bold"),
            self._style_flag(style, "Italic"),
            self._style_flag(style, "Underline"),
            self._style_flag(style, "StrikeOut"))

    def _refresh_ruby_model(self) -> None:
        if not hasattr(self, "ruby_view"):
            return
        self._apply_ruby_style_font()
        records = singers.project_singers(self.project) if self.project else []
        colors_map: dict[str, QColor] = {}
        for rec in records:
            name = str(rec.get("name") or "").strip()
            if name:
                colors_map[name] = colors.ass_to_qcolor(
                    rec.get("primary") or "&H00FFFFFF&")
        theme = (self.project or {}).get("theme") or {}
        default_color = colors.ass_to_qcolor(
            theme.get("primary") or "&H6D41DD&")
        translation = self._ruby_source == "translation"
        self.ruby_view.set_literal_units(translation)
        self.ruby_view.set_show_furigana(not translation)
        rows: list[dict] = []
        for line_index, rec in enumerate(self._line_rows):
            line = rec.get("line_ref") or {}
            units = (self._translation_units_for(
                line, str(rec.get("translation") or ""))
                if translation else (line.get("units") or []))
            rows.append({"line_index": line_index, "line_ref": line,
                         "units": units})
        self.ruby_view.set_model(rows, colors_map, default_color)
        position = (self.player.current_position()
                    if hasattr(self, "player") else 0)
        self.ruby_view.set_position(position)

    def _on_ruby_selection_changed(self) -> None:
        if self._mode != MODE_SINGERS or not hasattr(self, "ruby_view"):
            return
        if self._binding_singer:
            return
        rows, units = self.ruby_view.selected_counts()
        if units:
            noun = "字" if self._ruby_source == "translation" else "音节"
            self._set_mode_status(f"已选 {units} 个{noun} · 按键标注")
        elif rows:
            self._set_mode_status(f"已选 {rows} 行 · 按键标注")
        else:
            what = "翻译" if self._ruby_source == "translation" else "音节"
            self._set_mode_status(f"勾选整行或长按拖动划选{what}")

    # ------------------------------------------------------------ 播放同步
    def _on_player_position(self, ms: int) -> None:
        if self._mode != MODE_SINGERS or not hasattr(self, "ruby_view"):
            return
        if not self.isVisible():
            return
        self.ruby_view.set_position(ms)

    def _on_ruby_current_line(self, row: int) -> None:
        if self._mode != MODE_SINGERS or row < 0:
            return
        if self._auto_scroll_paused or self._auto_scroll_hold:
            return
        self._followed_line = row
        self._scroll_ruby_to_line(row)

    def _on_ruby_interaction(self, busy: bool) -> None:
        self._auto_scroll_hold = bool(busy)
        if busy:
            self._stop_ruby_scroll()

    def _on_manual_scroll(self) -> None:
        self._pause_auto_scroll()

    def _pause_auto_scroll(self, ms: int = 2500) -> None:
        if self._mode != MODE_SINGERS:
            return
        self._auto_scroll_paused = True
        self._auto_scroll_resume.start(ms)
        self._stop_ruby_scroll()

    def _resume_auto_scroll(self) -> None:
        self._auto_scroll_paused = False
        self._followed_line = -1
        # 不主动跳回当前行；等视频切入下一行时再平滑跟随，避免打断手动阅读。

    def _stop_ruby_scroll(self) -> None:
        anim = self._scroll_anim
        self._scroll_anim = None
        if anim is not None:
            anim.stop()
            anim.deleteLater()

    def _clear_ruby_scroll_anim(self) -> None:
        anim = self._scroll_anim
        self._scroll_anim = None
        if anim is not None:
            anim.deleteLater()

    def _scroll_ruby_to_line(self, row: int) -> None:
        if (not hasattr(self, "ruby_scroll") or row < 0
                or self._mode != MODE_SINGERS or not self.isVisible()):
            return
        rect = self.ruby_view.line_rect(row)
        if rect is None:
            return
        bar = self.ruby_scroll.verticalScrollBar()
        viewport_h = max(80, self.ruby_scroll.viewport().height())
        target = int(rect.center().y() - viewport_h * 0.36)
        target = max(0, min(bar.maximum(), target))
        if abs(target - bar.value()) < 3:
            return
        self._stop_ruby_scroll()
        anim = QPropertyAnimation(bar, b"value", self)
        anim.setDuration(240)
        anim.setEasingCurve(QEasingCurve.OutCubic)
        anim.setStartValue(bar.value())
        anim.setEndValue(target)
        anim.finished.connect(self._clear_ruby_scroll_anim)
        self._scroll_anim = anim
        anim.start()

    def _sync_ruby_position(self, scroll: bool = True) -> None:
        if not hasattr(self, "ruby_view"):
            return
        self.ruby_view.set_position(self.player.current_position()
                                    if hasattr(self, "player") else 0)
        if not scroll:
            return
        row = self.ruby_view.current_line_index()
        if (row >= 0 and self._mode == MODE_SINGERS
                and not self._auto_scroll_paused
                and not self._auto_scroll_hold):
            self._followed_line = row
            QTimer.singleShot(0, lambda r=row: self._scroll_ruby_to_line(r))

    def _on_ruby_align_changed(self, label: str) -> None:
        mode = {"居左": "left", "居中": "center", "居右": "right"}.get(label, "left")
        self.ruby_view.set_alignment(mode)

    # ------------------------------------------------------------ 字号
    def _load_ruby_font_setting(self) -> None:
        try:
            value = int(settings.load().get("ruby_font_px", 18))
        except (TypeError, ValueError):
            value = 18
        value = max(12, min(28, value))
        self._ruby_font_px = value
        self.font_slider.blockSignals(True)
        self.font_slider.setValue(value)
        self.font_slider.blockSignals(False)
        self.font_value.setText(f"{value}px")
        self.ruby_view.set_font_size(value)

    def _on_ruby_font_changed(self, value: int) -> None:
        self._ruby_font_px = max(12, min(28, int(value)))
        self.font_value.setText(f"{self._ruby_font_px}px")
        self.ruby_view.set_font_size(self._ruby_font_px)
        self._font_save_timer.start()

    def _save_ruby_font_setting(self) -> None:
        try:
            data = settings.load()
            data["ruby_font_px"] = int(self._ruby_font_px)
            settings.save(data)
        except OSError:
            pass

    # ------------------------------------------------------------ 翻译设置
    def _translation_config(self) -> dict:
        return {
            "enabled": bool(self.translation_toggle.isChecked()),
            "speed": int(self.translation_speed.value()),
            "auto": bool(self.translation_auto.isChecked()),
        }

    def _load_translation_settings(self) -> None:
        cfg = ((self.project or {}).get("translation") or {})
        count = template.translation_line_count(self.project) \
            if self.project else 0
        enabled = bool(cfg.get("enabled", count > 0))
        auto = bool(cfg.get("auto", True))
        try:
            speed = int(cfg.get("speed", 3))
        except (TypeError, ValueError):
            speed = 3
        speed = max(1, min(10, speed))
        for widget in (self.translation_toggle, self.translation_speed,
                       self.translation_auto):
            widget.blockSignals(True)
        self.translation_toggle.setChecked(enabled)
        self.translation_speed.setValue(speed)
        self.translation_auto.setChecked(auto)
        for widget in (self.translation_toggle, self.translation_speed,
                       self.translation_auto):
            widget.blockSignals(False)
        self._sync_translation_controls()
        self._refresh_translation_status()
        self._sync_ruby_source_ui()
        if self._mode == MODE_SINGERS:
            self._refresh_ruby_model()

    def _sync_translation_controls(self) -> None:
        enabled = bool(self.project) and self.translation_toggle.isChecked()
        self.translation_speed.setEnabled(enabled)
        self.translation_auto.setEnabled(enabled)
        self.btn_translation_apply.setEnabled(enabled)
        self.btn_translation_cancel.setEnabled(bool(self.project))

    def _save_translation_project(self, applied: bool | None = None) -> None:
        if not self.project:
            return
        cfg = self.project.setdefault("translation", {})
        cfg.update(self._translation_config())
        if applied is not None:
            cfg["applied"] = bool(applied)
        try:
            projects.save(self.project)
        except OSError:
            pass

    def _refresh_translation_status(self) -> None:
        if not self.project:
            self.translation_status.setText("打开工程后可用")
            return
        count = template.translation_line_count(self.project)
        cfg = self.project.get("translation") or {}
        enabled = self.translation_toggle.isChecked()
        applied = bool(cfg.get("applied", False))
        if count <= 0:
            self.translation_status.setText("当前工程未导入翻译")
        elif not enabled:
            suffix = "，main.ass 仍含翻译" if applied else ""
            self.translation_status.setText(
                f"翻译已关闭 · 原文 {count} 行{suffix}")
        elif applied:
            self.translation_status.setText(f"翻译已加载：{count} 行")
        else:
            self.translation_status.setText(f"翻译原文：{count} 行 · 未应用")
        self.translation_status.setToolTip(
            self.translation_status.text()
            + "\n翻译原文会保留在「导入歌词」页，取消应用不会删除它")
        if hasattr(self, "btn_translation"):
            self._sync_ruby_source_ui()

    def _on_translation_toggled(self, _checked: bool) -> None:
        self._sync_translation_controls()
        self._save_translation_project()
        self._refresh_translation_status()

    def _on_translation_speed_changed(self, _value: int) -> None:
        self._save_translation_project()
        if self.project and (self.project.get("translation") or {}).get("applied"):
            self.translation_status.setText(
                f"渐变速度已改为 {self.translation_speed.value()}"
                f"，每字 k{self.translation_speed.value()}，"
                "点击「应用翻译」生效")

    def _on_translation_auto_changed(self, _checked: bool) -> None:
        self._save_translation_project()

    def _apply_translations(self) -> None:
        if not self.project:
            self.notified.emit("先打开工程")
            return
        if not self.translation_toggle.isChecked():
            self.notified.emit("先启用翻译")
            self.translation_status.setText("翻译已关闭，请先点「启用翻译」")
            return
        count = template.translation_line_count(self.project)
        if count <= 0:
            self.translation_status.setText("当前工程未导入翻译")
            self.notified.emit("当前工程没有翻译内容，请先在「导入歌词」页填写翻译")
            return
        main_path = projects.workdir(self.project) / "main.ass"
        if not main_path.is_file():
            self.translation_status.setText("还没有 main.ass，请先应用模板")
            self.notified.emit("还没有 main.ass：请先点击「应用模板」")
            return
        try:
            self.translation_status.setText("正在按模板渲染翻译…")
            self.status_msg.setText("正在渲染翻译轨…")
            self.status_msg.setStyleSheet("color:#2A6BDB; font-size:11px;")
            QApplication.processEvents()
            QApplication.setOverrideCursor(Qt.WaitCursor)
            try:
                meta = template.inject_translations(
                    self.project, projects.workdir(self.project), self._params(),
                    log=lambda line: self._log_lines.append(line))
            finally:
                QApplication.restoreOverrideCursor()
        except template.TemplateError as exc:
            self.notified.emit(str(exc))
            self.translation_status.setText(str(exc))
            return
        except Exception as exc:  # noqa: BLE001
            self.notified.emit(f"应用翻译失败：{exc}")
            self.translation_status.setText(f"应用翻译失败：{exc}")
            return
        self._save_translation_project(applied=bool(meta.get("applied")))
        if self.result is not None:
            self.result["translation"] = meta
        self.player.reload()
        if not meta.get("applied"):
            self.translation_status.setText("没有可应用的翻译行")
            self.notified.emit("没有可应用的翻译行，请检查翻译是否按行对应原词")
            return
        self.translation_status.setText(
            f"翻译已加载：{meta.get('rows', 0)} 行 · "
            f"k{meta.get('k_cs', 3)}")
        self.status_hint.setText(
            f"翻译已应用：{meta.get('rows', 0)} 行 · 每字 k{meta.get('k_cs', 3)}")
        self.status_msg.setText("翻译已应用到 main.ass")
        self.status_msg.setStyleSheet("color:#2A6BDB; font-size:11px;")
        self.notified.emit(
            f"翻译已应用：{meta.get('rows', 0)} 行，预览已刷新")
        self.dataChanged.emit()

    def _cancel_translations(self) -> None:
        if not self.project:
            self.notified.emit("先打开工程")
            return
        main_path = projects.workdir(self.project) / "main.ass"
        if not main_path.is_file():
            self.translation_status.setText("还没有 main.ass")
            self.notified.emit("还没有 main.ass，无需取消翻译")
            return
        removed = template.remove_translations(projects.workdir(self.project))
        self._save_translation_project(applied=False)
        if self.result is not None:
            self.result["translation"] = {
                "applied": False, "rows": 0, "removed": removed,
                "styles": [], "fallback_styles": []}
        self.player.reload()
        self.translation_status.setText("已取消翻译 · 翻译原文保留")
        self.status_hint.setText("已取消翻译：从 main.ass 移除翻译轨，原文保留")
        self.status_msg.setText("已取消翻译")
        self.status_msg.setStyleSheet("color:#8A909C; font-size:11px;")
        self.notified.emit("已取消翻译，预览已刷新；翻译原文仍保留")
        self.dataChanged.emit()

    def _ruby_targets(self) -> tuple[str | None, object]:
        if not hasattr(self, "ruby_view"):
            return None, None
        units = self.ruby_view.selected_unit_pairs()
        if units:
            return "units", units
        rows = self.ruby_view.checked_rows()
        if rows:
            return "lines", rows
        return None, None

    def _target_actor_names(self, source: str) -> list[str]:
        names: list[str] = []
        def add(value: str) -> None:
            for part in str(value or "").split(";"):
                part = part.strip()
                if part and part not in names:
                    names.append(part)
        if source == "ruby":
            if self._ruby_source == "translation":
                pairs = self.ruby_view.selected_unit_pairs()
                if pairs:
                    for row_idx, unit_idx in sorted(pairs):
                        if not (0 <= row_idx < len(self._line_rows)):
                            continue
                        rec = self._line_rows[row_idx]
                        line = rec.get("line_ref") or {}
                        units = self._translation_units_for(
                            line, str(rec.get("translation") or ""))
                        if 0 <= unit_idx < len(units):
                            add(units[unit_idx].get("actor") or
                                line.get("actor") or line.get("singer") or "")
                    return names
                for row_idx in sorted(self.ruby_view.checked_rows()):
                    if 0 <= row_idx < len(self._line_rows):
                        line = self._line_rows[row_idx].get("line_ref") or {}
                        add(line.get("actor") or line.get("singer") or "")
                return names
            units = self.ruby_view.selected_unit_pairs()
            if units:
                for row_idx, unit_idx in sorted(units):
                    rec = self._line_rows[row_idx]
                    line = rec.get("line_ref") or {}
                    line_units = line.get("units") or []
                    if not (0 <= unit_idx < len(line_units)):
                        continue
                    add(line_units[unit_idx].get("actor") or
                        line.get("actor") or line.get("singer") or "")
                return names
            for row_idx in sorted(self.ruby_view.checked_rows()):
                if 0 <= row_idx < len(self._line_rows):
                    line = self._line_rows[row_idx].get("line_ref") or {}
                    add(line.get("actor") or line.get("singer") or "")
            return names
        rows = sorted(self._checked)
        if not rows and self._current_row is not None:
            rows = [self._current_row]
        for row_idx in rows:
            if 0 <= row_idx < len(self._line_rows):
                line = self._line_rows[row_idx].get("line_ref") or {}
                add(line.get("actor") or line.get("singer") or "")
        return names

    def _apply_names_to_targets(self, names: list[str],
                                source: str = "ruby") -> None:
        if not self.project:
            return
        clean: list[str] = []
        for name in names:
            name = str(name or "").strip()
            if name and name not in clean:
                clean.append(name)
        actor = ";".join(clean)
        source = source or ("ruby" if self._mode == MODE_SINGERS else "table")
        count = 0
        if source == "ruby" and self._ruby_source == "translation":
            kind, targets = self._ruby_targets()
            if kind == "units":
                by_line: dict[int, set[int]] = {}
                for row_idx, unit_idx in targets:  # type: ignore[union-attr]
                    if 0 <= row_idx < len(self._line_rows):
                        by_line.setdefault(int(row_idx), set()).add(int(unit_idx))
                for row_idx, selected in sorted(by_line.items()):
                    rec = self._line_rows[row_idx]
                    line = rec.get("line_ref") or {}
                    line_actor = str(line.get("actor") or
                                     line.get("singer") or "").strip()
                    chars = list(str(rec.get("translation") or ""))
                    if not chars:
                        if actor:
                            line["actor"] = actor
                            line.pop("singer", None)
                        else:
                            line.pop("actor", None)
                            line.pop("singer", None)
                        rec["actor"] = actor
                        self._refresh_row(row_idx)
                        count += 1
                        continue
                    if selected >= set(range(len(chars))):
                        # 整行全部翻译字：回到行级 actor，删除逐字覆盖。
                        line.pop("translation_actors", None)
                        if actor:
                            line["actor"] = actor
                            line.pop("singer", None)
                        else:
                            line.pop("actor", None)
                            line.pop("singer", None)
                        rec["actor"] = actor
                        self._refresh_row(row_idx)
                        count += len(selected)
                        continue
                    stored = [str(value or "")
                              for value in (line.get("translation_actors") or [])]
                    stored += [""] * (len(chars) - len(stored))
                    stored = stored[:len(chars)]
                    for unit_idx in sorted(selected):
                        if not (0 <= unit_idx < len(stored)):
                            continue
                        stored[unit_idx] = actor if actor != line_actor else ""
                        count += 1
                    if any(stored):
                        line["translation_actors"] = stored
                    else:
                        line.pop("translation_actors", None)
            elif kind == "lines":
                row_indices = {int(row) for row in targets}  # type: ignore[union-attr]
                for row_idx in sorted(row_indices):
                    if not (0 <= row_idx < len(self._line_rows)):
                        continue
                    rec = self._line_rows[row_idx]
                    line = rec.get("line_ref") or {}
                    line.pop("translation_actors", None)
                    for unit in line.get("units") or []:
                        unit.pop("actor", None)
                    if actor:
                        line["actor"] = actor
                        line.pop("singer", None)
                    else:
                        line.pop("actor", None)
                        line.pop("singer", None)
                    rec["actor"] = actor
                    self._refresh_row(row_idx)
                    count += 1
            if count:
                self._refresh_ruby_model()
        elif source == "ruby":
            kind, targets = self._ruby_targets()
            if kind == "units":
                pairs = sorted(targets)  # type: ignore[arg-type]
                by_line: dict[int, set[int]] = {}
                for row_idx, unit_idx in pairs:
                    if 0 <= row_idx < len(self._line_rows):
                        by_line.setdefault(row_idx, set()).add(unit_idx)
                for row_idx, unit_set in by_line.items():
                    if not (0 <= row_idx < len(self._line_rows)):
                        continue
                    line = self._line_rows[row_idx].get("line_ref") or {}
                    units = line.get("units") or []
                    visible = self.ruby_view.line_block_units(row_idx)
                    if visible and unit_set == visible:
                        # 拖选到整行全部音节：按整行 actor 写入，清掉局部标记。
                        for unit in units:
                            unit.pop("actor", None)
                        if actor:
                            line["actor"] = actor
                            line.pop("singer", None)
                        else:
                            line.pop("actor", None)
                            line.pop("singer", None)
                        rec = self._line_rows[row_idx]
                        rec["actor"] = actor
                        self._refresh_row(row_idx)
                        count += len(unit_set)
                        continue
                    line_actor = str(line.get("actor") or
                                     line.get("singer") or "").strip()
                    for unit_idx in sorted(unit_set):
                        if not (0 <= unit_idx < len(units)):
                            continue
                        if actor and actor != line_actor:
                            units[unit_idx]["actor"] = actor
                        else:
                            units[unit_idx].pop("actor", None)
                        count += 1
                self.ruby_view.refresh_annotations()
            elif kind == "lines":
                rows = sorted(targets)  # type: ignore[arg-type]
                for row_idx in rows:
                    line = self._line_rows[row_idx].get("line_ref") or {}
                    for unit in line.get("units") or []:
                        unit.pop("actor", None)
                    if actor:
                        line["actor"] = actor
                        line.pop("singer", None)
                    else:
                        line.pop("actor", None)
                        line.pop("singer", None)
                    rec = self._line_rows[row_idx]
                    rec["actor"] = actor
                    self._refresh_row(row_idx)
                    count += 1
                self.ruby_view.refresh_annotations()
        else:
            rows = sorted(self._checked)
            if not rows and self._current_row is not None:
                rows = [self._current_row]
            for row_idx in rows:
                if not (0 <= row_idx < len(self._line_rows)):
                    continue
                line = self._line_rows[row_idx].get("line_ref") or {}
                for unit in line.get("units") or []:
                    unit.pop("actor", None)
                if actor:
                    line["actor"] = actor
                    line.pop("singer", None)
                else:
                    line.pop("actor", None)
                    line.pop("singer", None)
                rec = self._line_rows[row_idx]
                rec["actor"] = actor
                self._refresh_row(row_idx)
                count += 1
            if self._mode == MODE_SINGERS:
                self.ruby_view.refresh_annotations()
        if not count:
            self._set_mode_status(
                "先勾选整行或划选翻译字" if self._ruby_source == "translation"
                else "先勾选整行或划选音节")
            return
        self._normalize_actor_lines()
        pipeline.mark_stale(self.project, "align")
        try:
            projects.save(self.project)
        except OSError as exc:
            self.notified.emit(f"保存歌手标注失败：{exc}")
            return
        label = f"「{actor}」" if actor else "清空"
        self.status_hint.setText(
            f"已标注 {count} 个目标为{label}；重新应用模板后生效")
        self.status_msg.setText(f"已保存 {count} 处歌手标注")
        self.status_msg.setStyleSheet("color:#2A6BDB; font-size:11px;")
        self.notified.emit(f"已标注 {count} 处：{actor or '清空'}")
        self.dataChanged.emit()
        self._sync_selection_ui()
        if self._mode == MODE_SINGERS:
            self._on_ruby_selection_changed()

    def _normalize_actor_lines(self) -> None:
        """单人行写回行级 actor；多人行清空行级 actor、逐音保留。"""
        if not self.project:
            return
        default = singers.default_actor(self.project)
        for row_idx, rec in enumerate(self._line_rows):
            line = rec.get("line_ref") or {}
            singers.normalize_line_actors(line, default)
            rec["actor"] = str(line.get("actor") or line.get("singer") or "")
            self._refresh_row(row_idx)
        if self._mode == MODE_SINGERS:
            self._refresh_ruby_model()

    def _show_annotation_menu(self, global_pos, source: str) -> None:
        if not self.project:
            return
        names = self._target_actor_names(source)
        if source == "ruby":
            kind, _targets = self._ruby_targets()
            if kind is None:
                return
        elif not self._checked and self._current_row is None:
            return
        menu = QMenu(self)
        act_change = menu.addAction("更改歌手…")
        act_clear = menu.addAction("清除标注")
        chosen = menu.exec(global_pos)
        if chosen is act_change:
            records = singers.project_singers(self.project)
            dlg = SingerOrderDialog(records, names, self)
            if dlg.exec() and dlg.result_names is not None:
                self._apply_names_to_targets(dlg.result_names, source=source)
        elif chosen is act_clear:
            self._apply_names_to_targets([], source=source)

    def _table_context_menu(self, pos: QPoint, global_pos) -> None:
        index = self.lines_table.indexAt(pos)
        if not index.isValid():
            return
        row = index.row()
        if row not in self._checked:
            self._set_current_row(row)
            self._set_selection({row})
            self._sync_selection_ui()
        self._show_annotation_menu(global_pos, source="table")

    # ------------------------------------------------------------------ 生成
    def _refresh_run_state(self) -> None:
        can_run = bool(self.project) and bool(self.tool.get("ok")) \
            and not self._running
        if can_run:
            can_run = bool((self.project.get("artifacts") or {}).get("align"))
        if can_run and not self.template_path.is_file():
            can_run = False
        self.btn_run.setEnabled(can_run)
        self.btn_next.setEnabled(bool(self.result) and not self._running)
        self.btn_export.setEnabled(bool(self.project))

    def _show_result(self, meta: dict) -> None:
        self.result = meta
        text = (f"已生成：{meta.get('lines', 0)} 行 → "
                f"{meta.get('events', 0)} 条事件 · {meta.get('elapsed_s', '—')}s")
        fonts = meta.get("missing_fonts") or []
        if fonts:
            text += "；可能缺字体：" + "、".join(fonts)
        if meta.get("project_styles"):
            text += f"；工程样式已覆盖 {len(meta['project_styles'])} 个"
        self.status_hint.setText(text)
        self.status_msg.setText(
            f"完成 · {meta.get('events', 0)} 事件 · {meta.get('elapsed_s', '—')}s")
        self.status_msg.setStyleSheet("color:#5F6673; font-size:11px;")
        self.btn_next.setEnabled(True)
        self.btn_export.setEnabled(True)
        self._refresh_run_state()

    def _clear_result(self) -> None:
        self.result = None
        self.status_hint.setText("还没有产物：点「应用模板」。")
        self.btn_next.setEnabled(False)
        self._refresh_run_state()
        self.btn_export.setEnabled(bool(self.project))
        if self.tool.get("ok"):
            self.status_msg.setText("aegisub-cli 就绪")
            self.status_msg.setStyleSheet("color:#8A909C; font-size:11px;")

    def _run(self) -> None:
        if not self.project or self._running:
            return
        if not self.tool.get("ok"):
            self.notified.emit(self.tool.get("reason") or "aegisub-cli 不可用")
            return
        if not ((self.project.get("artifacts") or {}).get("align")):
            self.notified.emit("先完成 ④ 编辑时轴")
            return
        if not self.template_path.is_file():
            self.notified.emit("模板文件不存在，请重新选择模板")
            return
        unbound_pages = template.unbound_nonempty_pages(self.project)
        if unbound_pages:
            joined = "、".join(unbound_pages)
            dialogs.show_warning(
                self,
                "未绑定样式组",
                f"以下歌词页内容非空但尚未在「样式管理器」中绑定样式组：\n{joined}\n\n请先打开「样式管理器」为其绑定样式组后再应用模板。",
            )
            self.notified.emit(f"请先在样式管理器中为「{joined}」绑定样式组")
            return
        self._log_lines = []
        self.player.stop_preview()
        self.player.canvas.set_hint("正在生成 main.ass，完成后这里可以直接播放…")
        self.status_hint.setText("正在生成…")
        self._set_running(True)
        self.progress.setValue(0)
        self.status_msg.setText("准备…")
        self.status_msg.setStyleSheet("color:#2A6BDB; font-size:12px;")
        params = self._params()
        self.project["template_extras"] = params["extras"]
        pid = (self.project or {}).get("id")
        job = TemplateJob(self.project, projects.workdir(self.project),
                          params, self)
        self.job = job
        job.progressed.connect(lambda pct, msg, j=job, p=pid: self._on_progress(pct, msg, j, p))
        job.logged.connect(lambda line, j=job, p=pid: self._on_log(line, j, p))
        job.done.connect(lambda payload, j=job, p=pid: self._on_done(payload, j, p))
        job.failed.connect(lambda err, j=job, p=pid: self._on_failed(err, j, p))
        job.finished.connect(lambda j=job: self._clear_job(j))
        job.start()

    def _cancel(self) -> None:
        if self.job is not None and self.job.isRunning():
            self.job.cancel()
            self.status_msg.setText("取消中…")
            self.btn_cancel.setEnabled(False)

    def _clear_job(self, job=None) -> None:
        if job is not None and job is not self.job:
            job.deleteLater()
            return
        if self.job is not None:
            self.job.deleteLater()
            self.job = None

    def _set_running(self, running: bool) -> None:
        self._running = running
        self.progress.setVisible(running)
        self.btn_run.setEnabled(not running)
        self.btn_cancel.setVisible(running)
        self.btn_cancel.setEnabled(running)
        if not running:
            self._refresh_run_state()

    def _on_progress(self, pct: int, msg: str, job=None, pid=None) -> None:
        if job is not None and (job is not self.job or pid != (self.project or {}).get("id")):
            return
        self.progress.setValue(max(0, min(100, pct)))
        self.status_msg.setText(f"{msg} {pct}%")
        self.status_msg.setStyleSheet("color:#2A6BDB; font-size:11px;")
        self.status_hint.setText(f"正在生成：{msg}…")

    def _on_log(self, line: str, job=None, pid=None) -> None:
        if job is not None and (job is not self.job or pid != (self.project or {}).get("id")):
            return
        self._log_lines.append(line)
        del self._log_lines[:-200]

    def _on_done(self, payload: dict, job=None, pid=None) -> None:
        if job is not None and (job is not self.job or pid != (self.project or {}).get("id")):
            return
        meta = payload.get("meta") or {}
        self._set_running(False)
        self.progress.setValue(100)
        self._show_result(meta)
        trans = meta.get("translation") or {}
        self._save_translation_project(applied=bool(trans.get("applied")))
        self._refresh_translation_status()
        if trans.get("applied"):
            self.translation_status.setText(
                f"翻译已加载：{trans.get('rows', 0)} 行 · "
                f"k{trans.get('k_cs', 3)}")
        self.finished.emit(payload)
        # 让工程记住实际使用的模板；「默认模板」可能随模板库更新而变化。
        self.templateChanged.emit(str(self.template_path))
        self.notified.emit(
            f"模板已应用：{meta.get('events', 0)} 条事件 · {meta.get('elapsed_s', '—')}s")
        self.player.reload()

    def _on_failed(self, err: str, job=None, pid=None) -> None:
        if job is not None and (job is not self.job or pid != (self.project or {}).get("id")):
            return
        self._set_running(False)
        if err == "已取消":
            self.status_msg.setText("已取消")
            self.status_hint.setText("已取消")
            self.progress.setValue(0)
        else:
            self.status_msg.setText(f"失败：{err[:42]}")
            self.status_msg.setStyleSheet("color:#C93A3F; font-size:11px;")
            self.status_hint.setText(f"生成失败：{err}")
            self.notified.emit(f"模板生成失败：{err}")

    # ------------------------------------------------------------------ 导出
    def _safe_filename(self, text: str) -> str:
        clean = re.sub(r'[\\/:*?"<>|\r\n\t]+', "_", str(text or "")).strip(" .")
        return clean or "karaoke"

    def _export_final_ass(self) -> None:
        if not self.project:
            self.notified.emit("先打开工程")
            return
        main_path = projects.workdir(self.project) / "main.ass"
        if not main_path.is_file():
            dialogs.show_info(
                self, "导出最终ASS",
                "还没有生成 main.ass。\n请先点击「应用模板」。")
            return
        title = (self.project.get("meta") or {}).get("title") or "karaoke"
        default = f"{self._safe_filename(title)}.ass"
        start = str(projects.workdir(self.project) / default)
        target, _ = QFileDialog.getSaveFileName(
            self, "导出最终ASS", start, "ASS 字幕 (*.ass);;所有文件 (*)")
        if not target:
            return
        try:
            if Path(target).resolve() == main_path.resolve():
                self.notified.emit("导出位置就是工程内的 main.ass")
                return
            shutil.copyfile(main_path, Path(target))
        except OSError as exc:
            dialogs.show_warning(self, "导出最终ASS", f"导出失败：{exc}")
            return
        self.status_hint.setText(f"已导出：{Path(target).name}")
        self.status_hint.setToolTip(f"已导出最终 ASS：{target}")
        self.notified.emit(f"已导出最终 ASS：{Path(target).name}")

    # ------------------------------------------------------------------ 管理器
    def _open_template_style_editor(self) -> None:
        from .template_style_dialog import TemplateStyleDialog
        initial = settings.load_template_style()
        dlg = TemplateStyleDialog(initial, self)
        if dlg.exec():
            settings.save_template_style(dlg.result_params())
            self.on_settings_updated()
            self.status_hint.setText("模板观感参数已保存：重新应用模板后生效")
            self.notified.emit("模板观感参数已保存")

    def _open_style_manager(self) -> None:
        if not self.project:
            self.notified.emit("先打开工程")
            return
        dlg = StyleManagerDialog(self.template_path, self.project, self)
        accepted = dlg.exec()
        count = len(template.project_styles(self.project))
        if getattr(dlg, "bindings_changed", False):
            self.on_settings_updated()
        if accepted or count:
            # 样式写入工程数据，模板路径保持不变；应用模板时由 core 覆盖同名样式。
            self._refresh_path_label()
            self._refresh_ruby_model()
            self.status_hint.setText(
                f"样式已保存到当前工程：{count} 个样式，重新应用模板后生效")
            self.notified.emit("样式已保存到工程")

    def _open_singer_manager(self) -> None:
        if not self.project:
            self.notified.emit("先打开工程")
            return
        dlg = SingerManagerDialog(self.project, self)
        accepted = dlg.exec()
        self._refresh_singer_list()
        self._refresh_ruby_model()
        self._sync_singer_card_availability()
        if accepted and dlg.applied:
            singer = (self.project.get("theme") or {}).get("singer") or ""
            self.status_hint.setText(
                f"已应用歌手配色：{singer}；重新应用模板后生效")
            self.notified.emit(f"已应用歌手配色：{singer}")

    # ------------------------------------------------------------------ 播放
    def stop_preview(self) -> None:
        """离开 ⑤：立即取消未完成的帧/流，预览代理继续在后台生成。"""
        self.player.stop_preview()

    def hideEvent(self, event):  # noqa: N802
        if self._video_expanded:
            self._set_video_expanded(False)
        if self._font_save_timer.isActive():
            self._font_save_timer.stop()
            self._save_ruby_font_setting()
        self._stop_ruby_scroll()
        self._auto_scroll_resume.stop()
        self._auto_scroll_hold = False
        self.stop_preview()
        super().hideEvent(event)

    def shutdown(self) -> None:
        """回工作区 / 关窗口：停掉模板任务与播放器预览。"""
        job = self.job
        self.job = None
        if job is not None:
            for sig in ("progressed", "logged", "done", "failed", "finished"):
                s = getattr(job, sig, None)
                if s is not None:
                    try:
                        s.disconnect()
                    except (RuntimeError, TypeError):
                        pass
            if job.isRunning():
                job.cancel()
                job.wait(4000)
            if not job.isRunning():
                job.deleteLater()
        self._running = False
        self.shutdown_preview()

    def shutdown_preview(self) -> None:
        """回工作区 / 关窗口：播放和后台代理都停掉。"""
        self.player.shutdown()
