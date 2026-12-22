"""④ 编辑时轴：Aegisub 风格波形/频谱、逐音 \\k 校对、常驻 PCM 播放。"""
from __future__ import annotations

import copy
import math
import time
from pathlib import Path

from PySide6.QtCore import QEvent, QIODevice, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QKeySequence, QShortcut, QTextOption
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QDialog, QFrame, QHBoxLayout,
    QHeaderView, QLabel, QLineEdit, QMenu, QPlainTextEdit, QScrollArea,
    QSizePolicy, QSlider, QStackedWidget, QTableWidget, QTableWidgetItem,
    QTextEdit, QVBoxLayout, QWidget,
)

from core import alignment, assfile, audio, settings, styles as style_lib, template
from core.assfile import format_time, parse_time

from .shift_times_dialog import (
    ShiftTimesDialog, apply_shift_times, target_line_indices,
)

from . import dialogs
from .lyric_table import LyricLinesTable
from .split_line_dialog import SplitLineKaraokeDialog
from .theme import C
from .timing_audio import (
    AudioLoadJob, HAS_MEDIA, PcmFeedDevice, QAudio, QAudioFormat,
    QAudioOutput, QAudioSink, QMediaDevices, QMediaPlayer, _AudioBridge,
)
from .timing_waveform import RealWaveform
from .timing_widgets import (
    KaraokeHighlighter, KaraokeSplitBar, RealPreview, SliderGlyph,
    SplitActionButton, ToolIconButton,
)
from .widgets import Card, Segmented, button


def vzoom_to_gain(value: int) -> float:
    """Aegisub 风格指数垂直缩放：0 -> 0.03125×，50 -> 1.0×，100 -> 32.0×。"""
    v = max(0.0, min(100.0, float(value)))
    return 2.0 ** ((v - 50.0) / 10.0)


def _hzoom_bounds(duration_ms: int, media_ms: int) -> tuple[float, float]:
    min_span = 200.0
    if media_ms > 0:
        max_span = float(max(min_span + 100.0, min(int(media_ms), 120000)))
    else:
        max_span = float(max(30000, int(duration_ms) * 12))
    return min_span, max_span


def hzoom_span(value: int, duration_ms: int, media_ms: int) -> float:
    """指数水平缩放：0 -> 30s~120s 全局概览，50 -> ~5s 常规行视角，100 -> 200ms 精细音节。"""
    v = max(0.0, min(100.0, float(value)))
    min_span, max_span = _hzoom_bounds(duration_ms, media_ms)
    return max_span * ((min_span / max_span) ** (v / 100.0))


def span_to_hzoom(span: float, duration_ms: int, media_ms: int) -> int:
    min_span, max_span = _hzoom_bounds(duration_ms, media_ms)
    clamped = max(min_span, min(max_span, float(span)))
    ratio = math.log(clamped / max_span) / math.log(min_span / max_span)
    return max(0, min(100, int(round(ratio * 100.0))))


_TEMPLATE_STYLE_CACHE: dict[tuple[str, int, int], dict[str, dict]] = {}


def _load_template_styles_cached(path: Path) -> dict[str, dict]:
    try:
        st = path.stat()
        key = (str(path.resolve()), int(st.st_mtime_ns), int(st.st_size))
    except OSError:
        return {}
    cached = _TEMPLATE_STYLE_CACHE.get(key)
    if cached is not None:
        return cached
    try:
        doc = assfile.load(path)
        mapping = {
            str(s.name or "").strip(): dict(s.values)
            for s in doc.styles if str(s.name or "").strip()
        }
        _TEMPLATE_STYLE_CACHE[key] = mapping
        return mapping
    except Exception:  # noqa: BLE001
        return {}


def tokens_from_units(units: list[dict]) -> list[tuple[str, str]]:
    tokens: list[tuple[str, str]] = []
    for unit in units:
        base = unit.get("base", "")
        furi = unit.get("furi", "")
        if base == "#":
            if tokens:
                tokens[-1] = (tokens[-1][0], tokens[-1][1] + furi)
            continue
        if not base:
            continue
        tokens.append((base, furi))
    return tokens


class TimingPage(QWidget):
    autosaveRequested = Signal(dict)
    groupsChanged = Signal()
    notified = Signal(str)
    nextRequested = Signal()
    returnToAutoRequested = Signal()

    def __init__(self):
        super().__init__()
        self.project: dict | None = None
        self.artifact: dict | None = None
        self.page_index = 0
        self.line_index = 0
        self.media: Path | None = None
        self._audio_key: tuple | None = None
        self._audio_token = 0
        self._audio_job: AudioLoadJob | None = None
        self._audio_jobs: list[AudioLoadJob] = []
        self._audio_pending_key: tuple | None = None
        self._audio_media_key: tuple | None = None
        self._pending_refresh: tuple[int, int, int | None, bool] | None = None
        self._table_page = -1
        # 按页隔离的撤销/重做栈：{page_index: [(line_index, page_copy), ...]}
        self._undo: dict[int, list[tuple[int, dict]]] = {}
        self._redo: dict[int, list[tuple[int, dict]]] = {}
        self._play_end = 0
        self._play_kind: str | None = None
        self._play_req_start = 0
        self._play_req_end = 0
        self._play_follow_start = 0
        self._loop_enabled = False
        self._syncing = False
        self.tapping = False
        self.tap_bounds: list[int] = []
        self.tap_units: list[dict] = []
        self.tap_needed = 0
        self._wave_hover = False
        self._playing = False
        self._boundary_guard = False
        self._boundary_snapshot: dict | None = None
        self._draft_start: int | None = None
        self._draft_end: int | None = None
        self.draft_units: list[dict] = []
        self.committed_units: list[dict] = []
        self.selected_unit = -1
        self._anchor_ms = 0
        self._anchor_t = 0.0

        self.player = None
        self.audio_out = None
        self._pcm_sink = None
        self._pcm_feed = None
        self._pcm_stream_ready = False
        self._pcm_stream_rate = 0
        self._pcm_playing = False
        self._last_req_start = 0
        self._last_req_end = 0
        self._pcm_start_ms = 0
        self._pcm_end_ms = 0
        self._pcm_real_end_ms = 0
        self._pcm_base_us = 0
        self._pcm_output_started = False
        self._from_auto = False
        self._sliders_linked = False
        self._manual_anchor_times: dict[str, int] = {}
        self._event_filter_installed = False

        if HAS_MEDIA and QApplication.platformName() != "offscreen":
            try:
                self.player = QMediaPlayer(self)
                self.audio_out = QAudioOutput(self)
                self.player.setAudioOutput(self.audio_out)
                self.player.positionChanged.connect(self._on_player_position)
            except Exception:  # noqa: BLE001
                self.player = None
                self.audio_out = None

        self._pos_timer = QTimer(self)
        self._pos_timer.setInterval(16)
        self._pos_timer.timeout.connect(self._on_position)

        self._refresh_timer = QTimer(self)
        self._refresh_timer.setSingleShot(True)
        self._refresh_timer.setInterval(16)
        self._refresh_timer.timeout.connect(self._apply_pending_refresh)

        self._audio_bridge = _AudioBridge(self)
        self._audio_bridge.done.connect(self._on_audio_loaded)
        self._audio_bridge.failed.connect(self._on_audio_failed)

        self._build_ui()
        self._wire()
        self._loading_prefs = False
        self._prefs_save_timer = QTimer(self)
        self._prefs_save_timer.setSingleShot(True)
        self._prefs_save_timer.setInterval(250)
        self._prefs_save_timer.timeout.connect(self._save_timing_prefs)
        self._load_timing_prefs()
        app = QApplication.instance()
        if app is not None:
            app.installEventFilter(self)
            self._event_filter_installed = True

    # ------------------------------------------------------------------ UI
    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(4, 0, 4, 0)
        root.setSpacing(10)

        tabs_row = QHBoxLayout()
        tabs_row.setSpacing(8)
        self.tabs_row = tabs_row
        self.page_tabs: Segmented | None = None
        self.status_label = QLabel("未开始")
        self.status_label.setStyleSheet(f"color:{C['sub']}; font-size:11px;")
        self.btn_back_auto = button("返回自动打轴", "Primary")
        self.btn_back_auto.setFixedHeight(34)
        self.btn_back_auto.hide()
        self.btn_back_auto.clicked.connect(self._on_return_auto)
        tabs_row.addWidget(self.btn_back_auto)
        self.btn_apply_verbatim = button("套用逐字轴", "Secondary")
        self.btn_apply_verbatim.setFixedHeight(30)
        self.btn_apply_verbatim.setToolTip("用 ① 导入的逐字歌词时间重建当前页音节时轴")
        self.btn_apply_verbatim.hide()
        self.btn_apply_verbatim.clicked.connect(self._apply_verbatim_to_current_page)
        tabs_row.addWidget(self.btn_apply_verbatim)
        tabs_row.addStretch(1)
        self.mode_seg = Segmented(["行模式", "Karaoke"], "Karaoke")
        tabs_row.addWidget(self.status_label)
        tabs_row.addWidget(self.mode_seg)
        root.addLayout(tabs_row)

        # ---------------- 波形
        wave_card = Card()
        wave_card.v.setContentsMargins(16, 8, 16, 8)
        wave_card.v.setSpacing(6)
        wave_row = QHBoxLayout()
        wave_row.setSpacing(6)
        self.wave = RealWaveform()
        wave_row.addWidget(self.wave, 1)

        slider_col = QVBoxLayout()
        slider_col.setSpacing(3)
        slider_row = QHBoxLayout()
        slider_row.setSpacing(2)
        qss = (
            "QSlider { background: transparent; }"
            "QSlider::groove:vertical { width: 3px; background: #DDE2EA;"
            " border-radius: 1px; }"
            "QSlider::sub-page:vertical, QSlider::add-page:vertical"
            " { background: transparent; }"
            "QSlider::handle:vertical { width: 20px; height: 5px;"
            " margin: 0 -9px; background: #3482FF; border-radius: 2px; }"
            "QSlider::handle:vertical:hover { background: #2F6FE0; }")

        def vslider(value: int, tip: str) -> QSlider:
            sl = QSlider(Qt.Vertical)
            sl.setFixedWidth(22)
            sl.setRange(0, 100)
            sl.setValue(value)
            sl.setToolTip(tip)
            sl.setStyleSheet(qss)
            return sl

        self.hzoom = vslider(45, "水平缩放：0.2s – 120s 指数视野")
        self.vzoom = vslider(50, "垂直缩放：0.03× – 32×，当前 1.00×")
        self.volume = vslider(80, "音量")
        glyph_row = QHBoxLayout()
        glyph_row.setSpacing(2)
        for kind in ("hzoom", "vzoom", "volume"):
            glyph_row.addWidget(SliderGlyph(kind))
        slider_col.addLayout(glyph_row)
        for sl in (self.hzoom, self.vzoom, self.volume):
            slider_row.addWidget(sl)
        slider_col.addLayout(slider_row)
        link_row = QHBoxLayout()
        link_row.setSpacing(2)
        link_row.addSpacing(24)
        self.link_button = ToolIconButton("link", "绑定垂直缩放与音量")
        self.link_button.setCheckable(True)
        self.link_button.setFixedSize(48, 22)
        link_row.addWidget(self.link_button)
        link_row.addStretch(1)
        slider_col.addLayout(link_row)
        wave_row.addLayout(slider_col)
        wave_card.v.addLayout(wave_row, 1)

        # 工具栏
        bar = QHBoxLayout()
        bar.setSpacing(4)

        def sep() -> QFrame:
            line = QFrame()
            line.setFixedSize(1, 18)
            line.setStyleSheet("background:#C4CCD8; border:none;")
            return line

        self.btn_scroll_left = ToolIconButton("scroll_left", "波形左移（A）")
        self.btn_scroll_right = ToolIconButton("scroll_right", "波形右移（F）")
        self.btn_play = ToolIconButton("play", "播放/停止所选并复位到起点（空格）；S 从起点播放所选；R 播放整行")
        self.btn_stop = ToolIconButton("stop", "停止并复位到起点")
        bar.addWidget(self.btn_scroll_left)
        bar.addWidget(self.btn_scroll_right)
        bar.addWidget(sep())
        bar.addWidget(self.btn_play)
        bar.addWidget(self.btn_stop)
        self.btn_loop = ToolIconButton("loop", "循环播放当前范围（Ctrl+L）")
        self.btn_loop.setCheckable(True)
        self.btn_loop.toggled.connect(self._toggle_loop)
        bar.addWidget(self.btn_loop)
        for kind, tip in (("q", "播放所选部分之前 500ms（Q）"),
                          ("w", "播放所选部分之后 500ms（W）"),
                          ("e", "播放所选部分开头 500ms（E）"),
                          ("d", "播放所选部分末尾 500ms（D）")):
            btn = ToolIconButton(kind, tip, badge=kind.upper())
            setattr(self, f"btn_{kind}", btn)
            bar.addWidget(btn)
        self.btn_to_end = ToolIconButton("to_end", "播放所选起始到音频结束（T）", badge="T")
        bar.addWidget(self.btn_to_end)
        bar.addWidget(sep())
        self.btn_commit = ToolIconButton("commit", "提交当前行，含切分草稿（Ctrl+Enter）")
        self.btn_auto = ToolIconButton("auto", "时间编辑自动提交；切分草稿用工具条 ✓ 提交")
        self.btn_auto.setCheckable(True)
        self.btn_auto_next = ToolIconButton("next", "提交后自动转到下一行")
        self.btn_auto_next.setCheckable(True)
        self.btn_auto_scroll = ToolIconButton("scroll", "自动滚动到所选行")
        self.btn_auto_scroll.setCheckable(True)
        self.btn_auto_scroll.setChecked(True)
        self.btn_tap = ToolIconButton("tap", "逐音打点：Ctrl+空格 开始/记录，Esc 取消")
        self.btn_undo = ToolIconButton("undo", "撤销（Ctrl+Z）")
        self.btn_redo = ToolIconButton("redo", "重做（Ctrl+Y）")
        for w in (self.btn_commit, self.btn_auto, self.btn_auto_next,
                  self.btn_auto_scroll, self.btn_tap, self.btn_undo,
                  self.btn_redo):
            bar.addWidget(w)
        bar.addWidget(sep())
        self.spec_seg = Segmented(["波形", "频谱"], "波形")
        self.spec_seg.setFixedHeight(30)
        self.spec_seg.setToolTip("波形 / STFT 频谱图")
        self.spec_seg.changed.connect(self._on_spectrum_changed)
        bar.addWidget(self.spec_seg)
        bar.addStretch(1)
        bar.addWidget(QLabel("开始"))
        self.start_edit = QLineEdit("0:00:00.00")
        self.end_edit = QLineEdit("0:00:00.00")
        for edit in (self.start_edit, self.end_edit):
            edit.setFixedSize(96, 26)
            edit.setAlignment(Qt.AlignCenter)
            edit.setStyleSheet(
                "QLineEdit { background:#F5F6F8; border:none; border-radius:8px;"
                " font-family:Consolas; font-size:11px; color:#1E2430; }")
        bar.addWidget(self.start_edit)
        arrow = QLabel("→")
        arrow.setStyleSheet("color:#8A94A6; font-size:13px;")
        bar.addWidget(arrow)
        bar.addWidget(self.end_edit)
        self.duration_label = QLabel("时长 0.00s")
        self.duration_label.setStyleSheet(
            "font-family:Consolas; font-size:11.5px; color:#2A2F3A;")
        bar.addSpacing(6)
        bar.addWidget(self.duration_label)
        wave_card.v.addLayout(bar)

        # 第二行固定 47px：Karaoke 切分条与行模式平移时轴工具行切换时无垂直跳变
        self.split_container = QWidget()
        self.split_container.setFixedHeight(47)
        split_lay = QHBoxLayout(self.split_container)
        split_lay.setContentsMargins(0, 0, 0, 0)
        split_lay.setSpacing(6)
        self.split_cancel = SplitActionButton("cancel", "撤销本次切分/合并，回到已提交状态")
        self.split_bar = KaraokeSplitBar([])
        self.split_scroll = QScrollArea()
        self.split_scroll.setWidgetResizable(True)
        self.split_scroll.setFrameShape(QFrame.NoFrame)
        self.split_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.split_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.split_scroll.setFixedHeight(47)
        self.split_scroll.setStyleSheet(
            "QScrollArea { background: transparent; }"
            "QScrollBar:horizontal { height:5px; background:transparent; margin:0; }"
            "QScrollBar::handle:horizontal { background:#B9C8DE;"
            " min-width:28px; border-radius:2px; }"
            "QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal"
            " { width:0; }"
            "QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal"
            " { background:transparent; }")
        sch = self.split_scroll.horizontalScrollBar()
        sch.setStyleSheet(
            "QScrollBar { height:5px; background:transparent; margin:0; }"
            "QScrollBar::handle:horizontal { background:#B9C8DE;"
            " min-width:28px; border-radius:2px; }"
            "QScrollBar::handle:horizontal:hover { background:#8FA8CC; }"
            "QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal"
            " { width:0; }"
            "QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal"
            " { background:transparent; }")
        self.split_scroll.setWidget(self.split_bar)
        split_lay.addWidget(self.split_cancel, 0, Qt.AlignTop)
        split_lay.addWidget(self.split_scroll, 1)

        self.line_tools_container = QWidget()
        self.line_tools_container.setFixedHeight(47)
        lt_lay = QHBoxLayout(self.line_tools_container)
        lt_lay.setContentsMargins(0, 6, 0, 6)
        lt_lay.setSpacing(10)
        self.btn_shift_times = button("平移时轴", "Secondary")
        self.btn_shift_times.setFixedHeight(32)
        self.btn_shift_times.setToolTip("批量延后或提前行开始/结束时间（Ctrl+I）")
        lt_lay.addWidget(self.btn_shift_times)
        self.btn_move_group = button("转移到分组", "Secondary")
        self.btn_move_group.setFixedHeight(32)
        self.btn_move_group.setToolTip("将勾选（或选中）的行转移到其他歌词分组或新建分组")
        lt_lay.addWidget(self.btn_move_group)
        lt_hint = QLabel("左键选起点 · 右键选终点 · 拖拽红/蓝边界可调时间，拖至边缘自动滚动 · Ctrl+I 平移时轴")
        lt_hint.setStyleSheet("color:#6E7480; font-size:12px;")
        lt_lay.addWidget(lt_hint)
        lt_lay.addStretch(1)

        self.sub_bar_stack = QStackedWidget()
        self.sub_bar_stack.setFixedHeight(47)
        self.sub_bar_stack.addWidget(self.split_container)
        self.sub_bar_stack.addWidget(self.line_tools_container)
        wave_card.v.addWidget(self.sub_bar_stack)
        root.addWidget(wave_card, 5)

        # ---------------- 行列表 + 当前行 + 预览
        lower = QHBoxLayout()
        lower.setSpacing(8)
        list_card = Card()
        list_card.v.setContentsMargins(16, 10, 16, 12)
        self.table = LyricLinesTable(show_actor=False, parent=self)
        self.table.setToolTip(
            "单击切行 · 双击滚动波形到该行时间 · 点击第 1 列或长按拖动可多选（用于平移时轴 / 转移分组）")
        list_card.v.addWidget(self.table)
        lower.addWidget(list_card, 6)

        right_widget = QWidget()
        right_widget.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        right_col = QVBoxLayout(right_widget)
        right_col.setContentsMargins(0, 0, 0, 0)
        right_col.setSpacing(8)
        line_card = Card()
        line_card.v.setContentsMargins(10, 10, 10, 10)
        self.line_edit = QPlainTextEdit("")
        self.line_edit.setLineWrapMode(QPlainTextEdit.WidgetWidth)
        self.line_edit.setWordWrapMode(QTextOption.WrapAtWordBoundaryOrAnywhere)
        self.line_edit.setMinimumHeight(96)
        self.line_edit.document().setDocumentMargin(5)
        self.highlighter = KaraokeHighlighter(self.line_edit.document())
        self.line_edit.setStyleSheet(
            "QPlainTextEdit { background:#FFFFFF; border:1px solid #E6E9EF;"
            " border-radius:10px; padding:8px 10px; font-size:13px;"
            " line-height:150%; color:#1E2430; }")
        line_card.v.addWidget(self.line_edit)
        right_col.addWidget(line_card, 1)

        preview_card = Card()
        preview_card.setFixedHeight(174)
        preview_card.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        preview_card.v.setContentsMargins(10, 10, 10, 10)
        preview_card.v.setSpacing(0)
        self.preview = RealPreview()
        self.preview.setMinimumHeight(0)
        self.preview.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        preview_card.v.addWidget(self.preview, 1)
        right_col.addWidget(preview_card, 0)
        lower.addWidget(right_widget, 4)
        root.addLayout(lower, 5)

        bottom = QHBoxLayout()
        bottom.setSpacing(8)
        self.status_hint = QLabel("")
        self.status_hint.setStyleSheet(f"color:{C['sub']}; font-size:11px;")
        bottom.addWidget(self.status_hint)
        bottom.addStretch(1)
        self.btn_next = button("下一步：应用模板", "Primary")
        bottom.addWidget(self.btn_next)
        root.addLayout(bottom)

    # ------------------------------------------------------------------ 接线
    def _wire(self) -> None:
        self.mode_seg.changed.connect(self._on_mode_changed)
        self.table.currentRowChanged.connect(self._on_table_current_row)
        self.table.rowDoubleClicked.connect(self._on_table_double_clicked)
        self.btn_play.clicked.connect(self._toggle_play)
        self.btn_stop.clicked.connect(self._stop)
        self.btn_scroll_left.clicked.connect(lambda: self._pan_view(-1))
        self.btn_scroll_right.clicked.connect(lambda: self._pan_view(1))
        self.wave.hoverChanged.connect(self._on_wave_hover)
        self.wave.viewChanged.connect(self._on_wave_view_changed)
        self.wave.lineStartPicked.connect(self._on_line_start_picked)
        self.wave.lineEndPicked.connect(self._on_line_end_picked)
        self.wave.unitSelected.connect(self._on_unit_selected)
        self.wave.unitPlayRequested.connect(self._play_unit)
        self.wave.unitPlaySlowRequested.connect(self._play_unit_slow)
        self.wave.dividerDraft.connect(self._on_divider_draft)
        self.wave.dividerFinished.connect(self._on_divider_finished)
        self.wave.lineBoundaryDragStarted.connect(self._on_line_boundary_started)
        self.wave.lineBoundaryDragged.connect(self._on_line_boundary_dragged)
        self.wave.lineBoundaryCommitted.connect(self._on_line_boundary_committed)
        self.btn_to_end.clicked.connect(self._play_to_end)
        self.btn_commit.clicked.connect(lambda: self._commit(manual=True))
        self.btn_tap.clicked.connect(self._tap_action)
        self.btn_undo.clicked.connect(self._undo_line)
        self.btn_redo.clicked.connect(self._redo_line)
        self.btn_shift_times.clicked.connect(self._open_shift_times)
        self.btn_move_group.clicked.connect(self._on_move_group_button)
        self.table.rowContextMenuRequested.connect(self._table_context_menu)
        self.btn_q.clicked.connect(self._play_q)
        self.btn_w.clicked.connect(self._play_w)
        self.btn_e.clicked.connect(self._play_e)
        self.btn_d.clicked.connect(self._play_d)
        self.start_edit.editingFinished.connect(self._on_time_edited)
        self.end_edit.editingFinished.connect(self._on_time_edited)
        self.hzoom.valueChanged.connect(self._on_hzoom)
        self.vzoom.valueChanged.connect(self._on_vzoom)
        self.volume.valueChanged.connect(self._on_volume)
        self.link_button.toggled.connect(self._link_sliders)
        for b in (self.btn_auto, self.btn_auto_next, self.btn_auto_scroll):
            b.toggled.connect(lambda _=False: self._save_timing_prefs())
        self.split_bar.edited.connect(self._on_split_edited)
        self.split_cancel.clicked.connect(self._cancel_draft)
        self.wave.clicked.connect(self._on_wave_click)
        self.btn_next.clicked.connect(self._on_next)
        self.line_edit.textChanged.connect(self._on_line_text)
        self._line_timer = QTimer(self)
        self._line_timer.setSingleShot(True)
        self._line_timer.setInterval(500)
        self._line_timer.timeout.connect(self._commit_full_text)

        for key, fn in (("Ctrl+Space", self._tap_action),
                        ("Ctrl+P", self._toggle_play),
                        ("Ctrl+L", self._toggle_loop),
                        ("Ctrl+I", self._open_shift_times),
                        ("Ctrl+Enter", lambda: self._commit(manual=True)),
                        ("Ctrl+Z", self._undo_line),
                        ("Ctrl+Y", self._redo_line),
                        ("Ctrl+Delete", self._delete_selected_lines_shortcut)):
            sc = QShortcut(QKeySequence(key), self)
            sc.setContext(Qt.WidgetWithChildrenShortcut)
            sc.activated.connect(lambda f=fn: self._run_if_visible(f))

    def _run_if_visible(self, fn) -> None:
        if self.isVisible() and self.isEnabled():
            fn()

    # ------------------------------------------------------------------ 生命周期
    def showEvent(self, event):  # noqa: N802
        super().showEvent(event)
        if self._pending_refresh is not None:
            QTimer.singleShot(0, self._apply_pending_refresh)

    def hideEvent(self, event):  # noqa: N802
        self.stop_playback()
        super().hideEvent(event)

    def stop_playback(self) -> None:
        """离开 ④ 页面时立刻停播并结算尚未落盘的文本修改。"""
        self._flush_pending_text_edit()
        self._stop()

    def shutdown(self, final: bool = False) -> None:
        """回工作区或关窗口时释放音频流与可选的事件过滤器。"""
        if self._prefs_save_timer.isActive():
            self._prefs_save_timer.stop()
            self._save_timing_prefs()
        self._audio_token += 1
        self._audio_pending_key = None
        self._audio_media_key = None
        self.stop_playback()
        self._shutdown_pcm_stream()
        if final and self._event_filter_installed:
            app = QApplication.instance()
            if app is not None:
                try:
                    app.removeEventFilter(self)
                except Exception:  # noqa: BLE001
                    pass
            self._event_filter_installed = False

    # ------------------------------------------------------------------ 数据
    def set_project(self, project: dict | None, reload: bool = False) -> None:
        if not project:
            return
        if not reload and self.project is project and self.artifact is not None:
            return
        self._line_timer.stop()
        self._stop()
        self.project = project
        artifact = alignment.build(project)
        same = self.artifact is not None and artifact == self.artifact
        self.artifact = artifact
        self.page_index = 0
        self.line_index = 0
        self._undo.clear()
        self._redo.clear()
        self._setup_audio(project)
        self._rebuild_tabs()
        self._sync_preview_font()
        if not same:
            self.table.clear_rows()
            self._table_page = -1
        self._pending_refresh = (0, 0, None, same)
        self._refresh_timer.start()
        self.set_status(project.get("stages", {}).get("align", {}).get("status", "pending"))

    def _apply_pending_refresh(self) -> None:
        pending = self._pending_refresh
        if pending is None or not self.isVisible():
            return
        self._pending_refresh = None
        page_index, line_index, unit_index, reuse = pending
        pages = (self.artifact or {}).get("pages") or []
        if not pages:
            return
        page_index = max(0, min(int(page_index), len(pages) - 1))
        self.page_index = page_index
        self._sync_verbatim_button(page_index)
        self._sync_preview_font()
        if self.page_tabs is not None:
            name = pages[page_index].get("name") or f"页{page_index + 1}"
            for btn in self.page_tabs.group.buttons():
                btn.setChecked(btn.text() == name)
        lines = pages[page_index].get("lines") or []
        if not (reuse and self._table_page == page_index
                and self.table.rowCount() == len(lines)):
            self._fill_table()
        if lines:
            line_index = max(0, min(int(line_index), len(lines) - 1))
            self._select_table_row(line_index)
            self._select_line(line_index)
            self.table.set_current_row(line_index, scroll=True, emit=False)
        if unit_index is not None:
            self._reveal_unit(int(unit_index))
        self._update_wave_view()

    def set_saved(self, stamp: str) -> None:
        self.saved_stamp = stamp

    def set_status(self, status: str | None) -> None:
        text = {"done": "已完成", "running": "进行中", "stale": "上游已变",
                "draft": "自动对齐草稿 · 待校对", "failed": "失败",
                "pending": "未开始"}.get(status or "", "未开始")
        self.status_label.setText(text)

    def current_page(self) -> dict | None:
        if not self.artifact:
            return None
        pages = self.artifact.get("pages") or []
        if not pages:
            return None
        self.page_index = max(0, min(self.page_index, len(pages) - 1))
        return pages[self.page_index]

    def current_line(self) -> dict | None:
        page = self.current_page()
        if not page or not page.get("lines"):
            return None
        self.line_index = max(0, min(self.line_index, len(page["lines"]) - 1))
        return page["lines"][self.line_index]

    def _setup_audio(self, project: dict) -> None:
        self._stop_pcm()
        self.media = audio.project_media(project)
        if self.player is not None:
            self.player.stop()
        if self.audio_out is not None:
            self.audio_out.setVolume(self.volume.value() / 100.0)
        media_key = None
        if self.media is not None:
            try:
                stat = self.media.stat()
                media_key = (str(self.media), int(stat.st_size), int(stat.st_mtime))
            except OSError:
                media_key = None

        if (media_key is not None and media_key == self._audio_key
                and self.wave.pcm is not None):
            self._audio_token += 1
            self._audio_pending_key = None
            self._audio_media_key = None
            self.wave.set_loading("")
            cached = audio.load_cache(project)
            self.wave.set_peaks(cached if cached else {})
            self._set_player_source()
            if self._pcm_available():
                self._ensure_pcm_stream()
            return

        self._audio_key = None
        if self.media is None or media_key is None:
            self._audio_token += 1
            self._audio_pending_key = None
            self._audio_media_key = None
            self.wave.set_loading("")
            self.wave.set_peaks({})
            self.wave.set_pcm(None, 48000)
            self._shutdown_pcm_stream()
            self.status_hint.setText("未找到工程音频/视频")
            if self.player is not None:
                self.player.setSource(QUrl())
            return

        if (self._audio_job is not None
                and self._audio_pending_key == media_key):
            self.wave.set_loading("正在加载波形…")
        else:
            self._audio_token += 1
            self._audio_media_key = media_key
            self._audio_pending_key = media_key
            self.wave.set_peaks({})
            self.wave.set_pcm(None, 48000)
            self.wave.set_loading("正在加载波形…")
            self._shutdown_pcm_stream()
            self.status_hint.setText("波形加载中…")
            self._start_audio_job(project, self._audio_token)
        self._set_player_source()

    def _set_player_source(self) -> None:
        if self.player is not None and self.media is not None:
            self.player.setSource(QUrl.fromLocalFile(str(self.media)))

    def _start_audio_job(self, project: dict, token: int) -> None:
        media = self.media
        if media is None:
            return
        job = AudioLoadJob(token, str(project.get("id") or ""), media,
                           self._audio_bridge)
        self._audio_job = job
        self._audio_jobs.append(job)
        job.start()

    def _retire_audio_job(self, token: int) -> None:
        self._audio_jobs = [j for j in self._audio_jobs if j.token != token]
        if self._audio_job is not None and self._audio_job.token == token:
            self._audio_job = None

    def _on_audio_loaded(self, token: int, pcm, rate: int, pyramid) -> None:
        self._retire_audio_job(token)
        if token != self._audio_token:
            return
        self._audio_key = self._audio_media_key
        self._audio_pending_key = None
        self._audio_media_key = None
        self.wave.set_loading("")
        self.wave.set_pcm(pcm, int(rate or 48000), pyramid=pyramid)
        if (self._pcm_stream_ready
                and self._pcm_stream_rate != int(rate or 48000)):
            self._shutdown_pcm_stream()
        if self._pcm_available():
            self._ensure_pcm_stream()
        self.status_hint.setText(
            f"波形 {len(pcm) / max(1, int(rate or 48000)):.1f}s")
        self._update_wave_view()
        self.wave.update()

    def _on_audio_failed(self, token: int, err: str) -> None:
        self._retire_audio_job(token)
        if token != self._audio_token:
            return
        self._audio_pending_key = None
        self._audio_media_key = None
        self.wave.set_loading("")
        self.wave.set_peaks({})
        self.status_hint.setText("波形加载失败")
        self.notified.emit(f"PCM 解码失败：{err}")

    # ------------------------------------------------------------------ 页面/行
    def _rebuild_tabs(self) -> None:
        if self.page_tabs is not None:
            self.tabs_row.removeWidget(self.page_tabs)
            self.page_tabs.hide()
            self.page_tabs.setParent(None)
            self.page_tabs.deleteLater()
            self.page_tabs = None
        pages = (self.artifact or {}).get("pages") or []
        names = [p.get("name") or f"页{i + 1}" for i, p in enumerate(pages)] or ["主词"]
        self.page_tabs = Segmented(names, names[0])
        self.page_tabs.changed.connect(self._on_page_changed)
        self.tabs_row.insertWidget(0, self.page_tabs)

    def _on_page_changed(self, name: str) -> None:
        self._flush_pending_text_edit()
        self._stop(reset_ui=False)
        pages = (self.artifact or {}).get("pages") or []
        for i, page in enumerate(pages):
            if (page.get("name") or f"页{i + 1}") == name:
                self.page_index = i
                break
        self._pending_refresh = None
        self._refresh_timer.stop()
        self._load_page(self.page_index)
        if not ((pages[self.page_index].get("lines") if 0 <= self.page_index < len(pages) else None) or []):
            self._sync_idle_playhead(0)

    def _resolve_preview_font(self, page_name: str, page_index: int) -> tuple[str, bool, bool]:
        """按当前轨道页绑定的样式组别读取 Fontname / Bold / Italic。"""
        gname = template.page_bound_style_group(self.project, page_name, page_index)
        rule = settings.resolve_style_group(gname, page_index) or settings.resolve_style_group("主词", 0) or {}
        style_name = str((rule.get("styles") or ["K1"])[0] or "K1").strip()
        vals: dict | None = None

        tpl_raw = ((self.project or {}).get("template") or {}).get("path")
        tpl_path = Path(tpl_raw) if tpl_raw else template.builtin_template()
        if not tpl_path.is_file():
            tpl_path = template.builtin_template()
        if tpl_path.is_file():
            vals = _load_template_styles_cached(tpl_path).get(style_name)

        if vals is None:
            try:
                for item in style_lib.load():
                    if str(item.get("Name") or "").strip() == style_name:
                        vals = item
                        break
            except Exception:  # noqa: BLE001
                vals = None

        if not vals:
            return ("Microsoft YaHei UI", False, False)
        font_name = str(vals.get("Fontname") or "Microsoft YaHei UI").strip() or "Microsoft YaHei UI"
        bold = str(vals.get("Bold") or "0").strip() not in ("", "0", "false", "False")
        italic = str(vals.get("Italic") or "0").strip() not in ("", "0", "false", "False")
        return (font_name, bold, italic)

    def _sync_preview_font(self) -> None:
        page = self.current_page()
        page_name = str(page.get("name") or "") if page else ""
        font_name, bold, italic = self._resolve_preview_font(page_name, self.page_index)
        self.preview.set_font_name(font_name, bold=bold, italic=italic)

    def on_settings_updated(self) -> None:
        self._sync_preview_font()
        self.preview.set_furigana_offset(
            int(settings.load_template_defaults().get("furigana_offset", 18)))

    def _sync_verbatim_button(self, index: int) -> None:
        if hasattr(self, "btn_apply_verbatim"):
            raw_pages = ((self.project or {}).get("lyrics") or {}).get("pages") or []
            has_v = (0 <= index < len(raw_pages)
                     and bool(raw_pages[index].get("verbatim")))
            self.btn_apply_verbatim.setVisible(has_v)

    def _apply_verbatim_to_current_page(self) -> None:
        if not self.project:
            return
        self._flush_pending_text_edit()
        self._snapshot()
        art = alignment.build_page_from_verbatim(self.project, self.page_index)
        if not art:
            self.notified.emit("当前页没有可用的逐字歌词时轴")
            return
        self.artifact = art
        self._load_page(self.page_index)
        self._emit_autosave()
        self.notified.emit("已套用逐字歌词时轴")

    def _load_page(self, index: int) -> None:
        self.page_index = index
        self._sync_verbatim_button(index)
        self._sync_preview_font()
        self._fill_table()
        if self.table.rowCount():
            self._select_table_row(0)
            self._select_line(0)

    def reveal_line(self, page_index: int, line_index: int,
                    unit_index: int | None = None) -> None:
        pages = (self.artifact or {}).get("pages") or []
        if not pages:
            return
        page_index = max(0, min(int(page_index), len(pages) - 1))
        if self.page_tabs is not None:
            name = pages[page_index].get("name") or f"页{page_index + 1}"
            for btn in self.page_tabs.group.buttons():
                btn.setChecked(btn.text() == name)
        if unit_index is not None and self.mode_seg is not None:
            for btn in self.mode_seg.group.buttons():
                if btn.text() == "Karaoke":
                    btn.setChecked(True)
                    break
            if hasattr(self, "sub_bar_stack"):
                self.sub_bar_stack.setCurrentIndex(0)
            self.wave.karaoke_mode = True
            self.wave.mode = "karaoke"
        lines = pages[page_index].get("lines") or []
        if self._pending_refresh is not None:
            self._pending_refresh = (page_index, int(line_index), unit_index,
                                     self._pending_refresh[3])
            return
        if self.page_index != page_index or self.table.rowCount() != len(lines):
            self._load_page(page_index)
        if lines:
            line_index = max(0, min(int(line_index), len(lines) - 1))
            self._select_table_row(line_index)
            self._select_line(line_index)
            self.table.set_current_row(line_index, scroll=True, emit=False)
        if unit_index is not None:
            self._reveal_unit(int(unit_index))
        self._update_wave_view()

    def show_line_mode(self, page_index: int, line_index: int) -> None:
        for btn in self.mode_seg.group.buttons():
            if btn.text() == "行模式":
                btn.setChecked(True)
                break
        self._on_mode_changed("行模式")
        self._from_auto = True
        self._manual_anchor_times = {}
        self.btn_back_auto.show()
        self.reveal_line(page_index, line_index)

    def show_return_to_auto(self, visible: bool) -> None:
        self.btn_back_auto.setVisible(bool(visible))
        if not visible:
            self._from_auto = False

    def manual_anchor_times(self) -> dict[str, int]:
        out = dict(self._manual_anchor_times)
        page = self.current_page()
        if self._from_auto and page:
            for i, line in enumerate(page.get("lines") or []):
                try:
                    start = int(line.get("start", 0) or 0)
                    end = int(line.get("end", 0) or 0)
                except (TypeError, ValueError):
                    continue
                if end > start and (start, end) != (0, 5000):
                    out.setdefault(f"{self.page_index}:{i}", start)
        return out

    def _manual_edits_pending(self) -> bool:
        """从 ③ 进入行模式后，是否真的动过时轴（不是“只来看一眼”）。"""
        if any(self._undo.values()):
            return True
        line = self.current_line()
        if not line:
            return False
        try:
            start = parse_time(self.start_edit.text())
            end = parse_time(self.end_edit.text())
        except ValueError:
            return True
        if end <= start:
            end = start + 100
        try:
            saved = (int(line.get("start", 0)), int(line.get("end", 0)))
        except (TypeError, ValueError):
            saved = (0, 0)
        if (start, end) != saved:
            return True
        return bool(self.draft_units and self.draft_units != (line.get("units") or []))

    def _on_return_auto(self) -> None:
        self._flush_pending_text_edit()
        if self._manual_edits_pending():
            self._commit(manual=True)
        self.btn_back_auto.hide()
        self.returnToAutoRequested.emit()

    def _reveal_unit(self, unit_index: int) -> None:
        intervals = self.wave._unit_intervals()
        if not (0 <= unit_index < len(intervals)):
            return
        if self._playing or self.tapping or self._pcm_playing:
            self._stop(reset_ui=False)
        start, end = intervals[unit_index]
        self.selected_unit = unit_index
        self.wave.selected_unit = unit_index
        self._sync_idle_playhead(start)
        self.status_hint.setText(
            f"第 {self.line_index + 1} 行 · 第 {unit_index + 1} 音 "
            f"{format_time(start)} – {format_time(end)}")
        self._update_wave_view()
        self.wave.update()

    def _fill_table(self) -> None:
        page = self.current_page()
        lines = page.get("lines") if page else []
        rows = [
            {
                "start": line["start"],
                "end": line["end"],
                "text": line.get("plain", ""),
            }
            for line in (lines or [])
        ]
        self._syncing = True
        try:
            self.table.set_rows(rows, format_time=format_time)
        finally:
            self._syncing = False
            self._table_page = self.page_index

    def _checked_table_rows(self) -> list[int]:
        return self.table.checked_rows()

    def _target_group_line_indices(self) -> list[int]:
        checked = self.table.checked_rows()
        if checked:
            return checked
        page = self.current_page()
        lines = page.get("lines") if page else []
        if 0 <= self.line_index < len(lines):
            return [self.line_index]
        return []

    def _on_move_group_button(self) -> None:
        pos = self.btn_move_group.mapToGlobal(self.btn_move_group.rect().bottomLeft())
        self._open_move_group_menu(pos)

    def _table_context_menu(self, row: int, global_pos) -> None:
        if row >= 0 and not self.table.checked_rows():
            self._select_table_row(row)
            self._select_line(row)
        indices = self._target_group_line_indices()
        if not indices or not self.project or not self.artifact:
            self.notified.emit("请先勾选或选中要操作的歌词行")
            return
        pages = self.artifact.get("pages") or []
        cur_page = pages[self.page_index] if 0 <= self.page_index < len(pages) else {}
        cur_name = str(cur_page.get("name") or "")
        lines = cur_page.get("lines") or []
        n_sel = len(indices)

        menu = QMenu(self)
        sub_move = menu.addMenu(f"转移到分组（{n_sel} 行）")
        targets: list[tuple[object, str]] = []
        for idx, page in enumerate(pages):
            name = str(page.get("name") or f"页{idx + 1}")
            if idx == self.page_index or name == cur_name:
                continue
            targets.append((sub_move.addAction(f"转移到「{name}」"), name))
        if targets:
            sub_move.addSeparator()
        act_new = sub_move.addAction("＋ 新建分组…")

        menu.addSeparator()
        act_ins_before = menu.addAction("前插一行")
        act_ins_after = menu.addAction("后插一行")
        act_dup = menu.addAction("重复行")

        can_split = (
            n_sel == 1
            and 0 <= indices[0] < len(lines)
            and len(alignment.k_unit_groups(lines[indices[0]].get("units") or [])) >= 2
        )
        act_split = menu.addAction("按 K 音节分割行…")
        act_split.setEnabled(can_split)

        act_merge = menu.addAction("合并行（卡拉OK）")
        act_merge.setEnabled(n_sel >= 2)

        sub_cont = menu.addMenu("使时轴连续")
        sub_cont.setEnabled(n_sel >= 2)
        act_cont_end = sub_cont.addAction("更改结束时间")
        act_cont_start = sub_cont.addAction("更改开始时间")

        menu.addSeparator()
        act_del = menu.addAction(f"删除行（{n_sel} 行）\tCtrl+Delete")

        chosen = menu.exec(global_pos)
        if chosen is None:
            return
        if chosen is act_new:
            name, ok = dialogs.ask_text(
                self, "新建分组", "请输入新分组名称（如：对唱 / 和声）：", "")
            target_name = str(name or "").strip() if ok else ""
            if target_name:
                self._move_lines_to_group(indices, target_name)
        elif chosen is act_ins_before:
            self._insert_line_rel(indices[0], after=False)
        elif chosen is act_ins_after:
            self._insert_line_rel(indices[-1], after=True)
        elif chosen is act_dup:
            self._duplicate_selected_lines(indices)
        elif chosen is act_split:
            self._split_selected_line_karaoke(indices[0])
        elif chosen is act_merge:
            self._merge_selected_lines_karaoke(indices)
        elif chosen is act_cont_end:
            self._make_selected_continuous(indices, mode="end")
        elif chosen is act_cont_start:
            self._make_selected_continuous(indices, mode="start")
        elif chosen is act_del:
            self._delete_selected_lines(indices)
        else:
            target_name = next((n for act, n in targets if act is chosen), "")
            if target_name:
                self._move_lines_to_group(indices, target_name)

    def _delete_selected_lines_shortcut(self) -> None:
        focus = QApplication.focusWidget()
        if isinstance(focus, (QLineEdit, QTextEdit, QPlainTextEdit)):
            return
        indices = self._target_group_line_indices()
        if indices:
            self._delete_selected_lines(indices)

    def _after_line_struct_change(self, *, focus_row: int | None = None,
                                  message: str = "") -> None:
        self.artifact = self.project["artifacts"]["align"]
        pages = self.artifact.get("pages") or []
        self.page_index = min(self.page_index, max(0, len(pages) - 1))
        self._undo.clear()
        self._redo.clear()
        self._rebuild_tabs()
        self._load_page(self.page_index)
        if focus_row is not None and 0 <= self.page_index < len(pages):
            lines = pages[self.page_index].get("lines") or []
            if lines:
                row = max(0, min(len(lines) - 1, int(focus_row)))
                self._select_table_row(row)
                self._select_line(row)
        self._update_wave_view()
        self.groupsChanged.emit()
        if message:
            self.notified.emit(message)

    def _insert_line_rel(self, ref_idx: int, *, after: bool) -> None:
        if not self.project or not self.artifact:
            return
        self.project.setdefault("artifacts", {})["align"] = self.artifact
        res = alignment.insert_line(
            self.project, self.page_index, ref_idx, after=after)
        ins_idx = int(res.get("inserted_idx", -1))
        if ins_idx < 0:
            return
        label = "下方" if after else "上方"
        self._after_line_struct_change(focus_row=ins_idx, message=f"已在{label}插入新行")

    def _duplicate_selected_lines(self, indices: list[int]) -> None:
        if not self.project or not self.artifact or not indices:
            return
        self.project.setdefault("artifacts", {})["align"] = self.artifact
        res = alignment.duplicate_lines(self.project, self.page_index, indices)
        cnt = int(res.get("duplicated", 0))
        if cnt <= 0:
            return
        inserted = res.get("inserted_indices") or []
        focus = inserted[0] if inserted else None
        self._after_line_struct_change(focus_row=focus, message=f"已重复 {cnt} 行")

    def _delete_selected_lines(self, indices: list[int]) -> None:
        if not self.project or not self.artifact or not indices:
            return
        self.project.setdefault("artifacts", {})["align"] = self.artifact
        res = alignment.delete_lines(self.project, self.page_index, indices)
        cnt = int(res.get("deleted", 0))
        if cnt <= 0:
            return
        removed = res.get("removed_empty_group")
        msg = f"已删除 {cnt} 行"
        if removed:
            msg += f"（空分组「{removed}」已自动清理）"
        self._after_line_struct_change(focus_row=max(0, indices[0] - 1), message=msg)

    def _merge_selected_lines_karaoke(self, indices: list[int]) -> None:
        if not self.project or not self.artifact or len(indices) < 2:
            return
        self.project.setdefault("artifacts", {})["align"] = self.artifact
        res = alignment.merge_lines_karaoke(self.project, self.page_index, indices)
        cnt = int(res.get("merged", 0))
        if cnt < 2:
            return
        target_idx = int(res.get("target_idx", indices[0]))
        self._after_line_struct_change(
            focus_row=target_idx, message=f"已按卡拉OK合并 {cnt} 行")

    def _make_selected_continuous(self, indices: list[int], *, mode: str) -> None:
        if not self.project or not self.artifact or len(indices) < 2:
            return
        self.project.setdefault("artifacts", {})["align"] = self.artifact
        res = alignment.make_times_continuous(
            self.project, self.page_index, indices, mode=mode)
        adj = int(res.get("adjusted", 0))
        if adj <= 0:
            self.notified.emit("所选行时轴已连续，无需调整")
            return
        label = "结束时间" if mode == "end" else "开始时间"
        self._after_line_struct_change(
            focus_row=indices[0], message=f"已连续调整 {adj} 处{label}")

    def _split_selected_line_karaoke(self, line_idx: int) -> None:
        if not self.project or not self.artifact:
            return
        pages = self.artifact.get("pages") or []
        if not (0 <= self.page_index < len(pages)):
            return
        lines = pages[self.page_index].get("lines") or []
        if not (0 <= line_idx < len(lines)):
            return
        line = lines[line_idx]
        cur_name = str(pages[self.page_index].get("name") or "")
        lpages = ((self.project.get("lyrics") or {}).get("pages") or [])
        lp_idx = alignment._match_page_by_name(lpages, cur_name, self.page_index)
        base_trans = ""
        if lp_idx is not None:
            pairs = alignment.extract_effective_lines(
                lpages[lp_idx].get("original") or "",
                lpages[lp_idx].get("translation") or "",
            )
            if line_idx < len(pairs):
                base_trans = pairs[line_idx][1]
        playhead = int(self._anchor_ms) if self._playing else -1
        dlg = SplitLineKaraokeDialog(
            line,
            translation=base_trans,
            selected_unit=int(self.selected_unit) if line_idx == self.line_index else -1,
            playhead_ms=playhead,
            parent=self,
        )
        if not dlg.exec():
            return
        cuts = dlg.result_cuts()
        if not cuts:
            return
        self.project.setdefault("artifacts", {})["align"] = self.artifact
        res = alignment.split_line_by_k_units(
            self.project,
            self.page_index,
            line_idx,
            cuts,
            translations=dlg.result_translations(),
            trim_boundary_blanks=dlg.trim_boundary_blanks(),
        )
        created = int(res.get("created", 0))
        if created < 2:
            return
        self._after_line_struct_change(
            focus_row=line_idx, message=f"已按 K 音节分割为 {created} 行")

    def _open_move_group_menu(self, global_pos) -> None:
        indices = self._target_group_line_indices()
        if not indices or not self.project or not self.artifact:
            self.notified.emit("请先勾选或选中要转移的歌词行")
            return
        pages = self.artifact.get("pages") or []
        cur_name = str(pages[self.page_index].get("name") or "") if 0 <= self.page_index < len(pages) else ""
        menu = QMenu(self)
        targets: list[tuple[object, str]] = []
        for idx, page in enumerate(pages):
            name = str(page.get("name") or f"页{idx + 1}")
            if idx == self.page_index or name == cur_name:
                continue
            targets.append((menu.addAction(f"转移到「{name}」（{len(indices)} 行）"), name))
        if targets:
            menu.addSeparator()
        act_new = menu.addAction("＋ 新建分组…")
        chosen = menu.exec(global_pos)
        if chosen is None:
            return
        if chosen is act_new:
            name, ok = dialogs.ask_text(
                self, "新建分组", "请输入新分组名称（如：对唱 / 和声）：", "")
            target_name = str(name or "").strip() if ok else ""
            if not target_name:
                return
        else:
            target_name = next((n for act, n in targets if act is chosen), "")
            if not target_name:
                return
        self._move_lines_to_group(indices, target_name)

    def _move_lines_to_group(self, indices: list[int], target_name: str) -> None:
        if not self.project:
            return
        self.project.setdefault("artifacts", {})["align"] = self.artifact
        result = alignment.move_lines_to_group(
            self.project, self.page_index, indices, target_name,
            create_if_missing=True)
        if not result.get("moved"):
            return
        self.artifact = self.project["artifacts"]["align"]
        self.page_index = min(
            self.page_index, max(0, len(self.artifact.get("pages") or []) - 1))
        self._undo.clear()
        self._redo.clear()
        self._rebuild_tabs()
        self._load_page(self.page_index)
        self._update_wave_view()
        self.groupsChanged.emit()
        removed = result.get("removed_empty_group")
        msg = f"已将 {result['moved']} 行转移到「{result['target_name']}」"
        if removed:
            msg += f"（空分组「{removed}」已自动清理）"
        self.notified.emit(msg)

    def _select_table_row(self, index: int) -> None:
        self._syncing = True
        try:
            self.table.set_current_row(index, emit=False)
        finally:
            self._syncing = False

    def _selected_row_indices(self) -> list[int]:
        checked = self.table.checked_rows()
        if checked:
            return checked
        if 0 <= self.line_index < self.table.rowCount():
            return [self.line_index]
        return [0]

    def _on_table_current_row(self, row: int) -> None:
        if self._syncing:
            return
        if 0 <= row < self.table.rowCount():
            self._select_line(row)

    def _on_table_double_clicked(self, row: int, _col: int = 0) -> None:
        page = self.current_page()
        lines = (page or {}).get("lines") or []
        if not (0 <= row < len(lines)):
            return
        if row != self.line_index:
            self._select_line(row)
        self._update_wave_view()

    def _auto_commit_enabled(self) -> bool:
        return bool(hasattr(self, "btn_auto") and self.btn_auto.isChecked())

    def _effective_times(self, line: dict | None = None) -> tuple[int, int]:
        cur = line if line is not None else self.current_line()
        if not cur:
            return 0, 0
        s = (self._draft_start if self._draft_start is not None
             else int(cur.get("start", 0) or 0))
        e = (self._draft_end if self._draft_end is not None
             else int(cur.get("end", 0) or 0))
        return int(s), int(e)

    def _refresh_preview(self) -> None:
        line = self.current_line()
        if not line:
            return
        eff_start, _ = self._effective_times(line)
        units = self.draft_units if self.draft_units else line.get("units", [])
        self.preview.set_line(units, eff_start, int(self.wave.playhead))

    def _select_line(self, index: int) -> None:
        # 切换行前先把未触发防抖的旧行文本框内容提交，避免串改新行。
        self._flush_pending_text_edit()
        if self.tapping or self._playing or self._pcm_playing:
            self._stop(reset_ui=False)
        self._draft_start = None
        self._draft_end = None
        self.table.set_draft_range(None)
        page = self.current_page()
        if not page or not page.get("lines"):
            return
        prev_index = self.line_index
        target = max(0, min(index, len(page["lines"]) - 1))
        if self._from_auto and target == prev_index + 1:
            self._chain_untimed_line(page, target)
        self.line_index = target
        line = page["lines"][self.line_index]
        prev_line = (page["lines"][self.line_index - 1]
                     if self.line_index > 0 else None)
        next_line = (page["lines"][self.line_index + 1]
                     if self.line_index + 1 < len(page["lines"]) else None)
        other_ranges = [
            (int(other.get("start", 0)), int(other.get("end", 0)))
            for pos, other in enumerate(page["lines"]) if pos != self.line_index
        ]
        self.wave.set_line_context(prev_line, next_line, other_ranges)
        self._syncing = True
        self.start_edit.setText(format_time(line["start"]))
        self.end_edit.setText(format_time(line["end"]))
        self.duration_label.setText(
            f"时长 {(line['end'] - line['start']) / 1000:.2f}s")
        self._syncing = False
        self._refresh_k_text(reset_cursor=True)
        self._sync_row(self.line_index)
        self.committed_units = copy.deepcopy(line.get("units", []))
        self.draft_units = copy.deepcopy(self.committed_units)
        self.selected_unit = -1
        self.wave.selected_unit = -1
        checked = self.mode_seg.group.checkedButton() if self.mode_seg else None
        self.wave.mode = ("karaoke" if (checked is not None and checked.text() == "Karaoke")
                          else "line")
        self._sync_split_bar(self.draft_units, update_committed=True)
        self._sync_idle_playhead(int(line["start"]))
        self._refresh_preview()
        if self.btn_auto_scroll.isChecked() and not self._boundary_guard:
            self._update_wave_view()
        else:
            self.wave.set_timing(self.wave.view_start, self.wave.view_end,
                                 line["start"], line["end"],
                                 self.draft_units, self.wave.playhead)
        self.status_hint.setText(
            f"第 {self.line_index + 1} 行 / 共 {len(page['lines'])} 行 · "
            f"{len(line.get('units', []))} 音")

    def _sync_split_bar(self, units: list[dict], update_committed: bool = False) -> None:
        self.split_bar.segments = [alignment.unit_segment(u) for u in units]
        if update_committed:
            self.split_bar.committed = list(self.split_bar.segments)
        self.split_bar.set_durations([max(0, int(u.get("dur", 0))) for u in units])
        self.split_bar.updateGeometry()
        self.split_bar.update()

    # ------------------------------------------------------------ 手动打轴衔接
    @staticmethod
    def _line_is_untimed(line: dict) -> bool:
        try:
            start = int(line.get("start", 0))
            end = int(line.get("end", 0))
        except (TypeError, ValueError):
            return True
        return end <= start or (start == 0 and end == 5000)

    def _manual_timed(self, index: int) -> bool:
        page = self.current_page()
        lines = (page or {}).get("lines") or []
        if not (0 <= index < len(lines)):
            return False
        key = f"{self.page_index}:{index}"
        if key in self._manual_anchor_times:
            return True
        if key in ((self.project or {}).get("manual_anchors") or {}):
            return True
        return not self._line_is_untimed(lines[index])

    def _chain_untimed_line(self, page: dict, index: int) -> bool:
        if not self._from_auto or index <= 0:
            return False
        lines = page.get("lines") or []
        if not (0 <= index < len(lines)):
            return False
        if self._manual_timed(index) or not self._manual_timed(index - 1):
            return False
        start = int(lines[index - 1].get("end", 0) or 0)
        if start <= 0:
            return False
        end = start + 2000
        total = int(self.wave.duration_ms or 0)
        if total > 0:
            end = min(end, total)
            if end <= start + 100:
                return False
        line = lines[index]
        units = line.get("units") or []
        if not units:
            from core import timing as _timing  # noqa: PLC0415
            units = _timing.line_to_units(line.get("text") or "")
        if not units:
            return False
        alignment.apply_durations(units, start, end)
        line["units"] = units
        self._draft_start = None
        self._draft_end = None
        line["start"], line["end"] = start, end
        alignment.refresh_plain(line)
        return True

    def _update_wave_view(self, start_override: int | None = None,
                          end_override: int | None = None) -> None:
        if self._boundary_guard:
            return
        line = self.current_line()
        if not line:
            return
        eff_start, eff_end = self._effective_times(line)
        start = int(eff_start if start_override is None else start_override)
        end = int(eff_end if end_override is None else end_override)
        duration = max(200, end - start)
        media_ms = int(self.wave.duration_ms or self.wave.pcm_duration_ms or 0)
        view_span = hzoom_span(self.hzoom.value(), duration, media_ms)
        self.hzoom.setToolTip(f"水平缩放：当前视野 {view_span / 1000.0:.2f}s")
        center = (start + end) / 2.0
        view_start = int(center - view_span / 2)
        view_end = int(center + view_span / 2)
        if view_start < 0:
            view_end -= view_start
            view_start = 0
        if self.wave.duration_ms > 0 and view_end > self.wave.duration_ms:
            shift = view_end - self.wave.duration_ms
            view_start = max(0, view_start - shift)
            view_end = self.wave.duration_ms
        self.wave.gain = vzoom_to_gain(self.vzoom.value())
        units = self.draft_units or line.get("units", [])
        self.wave.set_timing(view_start, view_end, start, end,
                             units, self.wave.playhead)

    def _maybe_auto_scroll_line(self, start: int | None = None,
                                end: int | None = None) -> None:
        """行模式下若开启「自动滚动到所选行」，拖拽/改界结束后视口居中对齐当前行。"""
        if (self.wave.mode != "line"
                or not hasattr(self, "btn_auto_scroll")
                or not self.btn_auto_scroll.isChecked()
                or self._boundary_guard):
            return
        self._update_wave_view(start, end)

    def _open_shift_times(self) -> None:
        page = self.current_page()
        if not page or not page.get("lines"):
            self.notified.emit("当前页没有可平移的字幕行")
            return
        self._flush_pending_text_edit()
        selected = self._selected_row_indices()
        dlg = ShiftTimesDialog(
            self,
            track_name=str(page.get("name") or "主词"),
            selected_rows=selected,
            fps=23.976,
        )
        if dlg.exec() != QDialog.Accepted:
            return
        params = dlg.result_params()
        if params:
            self._apply_shift_times_params(params, selected)

    def _apply_shift_times_params(self, params: dict,
                                  selected_rows: list[int] | None = None) -> int:
        page = self.current_page()
        if not page or not page.get("lines"):
            return 0
        lines = page["lines"]
        rows = selected_rows if selected_rows is not None else self._selected_row_indices()
        indices = target_line_indices(len(lines), rows, params.get("affect", "selected"))
        delta_ms = int(params.get("delta_ms", 0) or 0)
        if not indices or delta_ms == 0:
            self.status_hint.setText("未修改任何行时间：偏移量为 0 或无目标行")
            return 0
        self._snapshot()
        self._draft_start = None
        self._draft_end = None
        changed = apply_shift_times(lines, indices, delta_ms,
                                    params.get("times", "both"))
        self._fill_table()
        target_row = max(0, min(self.line_index, len(lines) - 1))
        self._select_table_row(target_row)
        self._select_line(target_row)
        self._emit_autosave()
        self.status_hint.setText(f"已平移 {changed} 行，{delta_ms:+d}ms")
        self.notified.emit(f"已平移 {changed} 行")
        return changed

    def _on_hzoom(self, value: int) -> None:
        self._schedule_save_timing_prefs()
        if self._boundary_guard:
            return
        line = self.current_line()
        if not line:
            self._update_wave_view()
            return
        start, end = self._effective_times(line)
        duration = max(200, end - start)
        media_ms = int(self.wave.duration_ms or self.wave.pcm_duration_ms or 0)
        view_span = hzoom_span(value, duration, media_ms)
        self.hzoom.setToolTip(f"水平缩放：当前视野 {view_span / 1000.0:.2f}s")
        anchor = None
        if self.wave.mode == "karaoke" and self.selected_unit >= 0:
            intervals = self.wave._unit_intervals()
            if 0 <= self.selected_unit < len(intervals):
                s_ms, e_ms = intervals[self.selected_unit]
                anchor = (s_ms + e_ms) / 2.0
        if anchor is None:
            anchor = (self.wave.view_start + self.wave.view_end) / 2.0
        view_start = int(anchor - view_span / 2)
        view_end = int(anchor + view_span / 2)
        if view_start < 0:
            view_end -= view_start
            view_start = 0
        if self.wave.duration_ms > 0 and view_end > self.wave.duration_ms:
            shift = view_end - self.wave.duration_ms
            view_start = max(0, view_start - shift)
            view_end = self.wave.duration_ms
        # 水平缩放绝不修改垂直振幅增益。
        self.wave.gain = vzoom_to_gain(self.vzoom.value())
        units = self.draft_units or line.get("units", [])
        self.wave.set_timing(view_start, view_end, start, end,
                             units, self.wave.playhead)

    def _on_wave_view_changed(self, view_start: int, view_end: int) -> None:
        """滚轮缩放时反向同步 hzoom 滑杆，避免滑杆与画布比例脱节。"""
        line = self.current_line()
        if not line:
            return
        eff_s, eff_e = self._effective_times(line)
        duration = max(200, eff_e - eff_s)
        media_ms = int(self.wave.duration_ms or self.wave.pcm_duration_ms or 0)
        val = span_to_hzoom(float(view_end - view_start), duration, media_ms)
        self.hzoom.blockSignals(True)
        self.hzoom.setValue(val)
        self.hzoom.blockSignals(False)
        self.hzoom.setToolTip(
            f"水平缩放：当前视野 {max(0.2, (view_end - view_start) / 1000.0):.2f}s")
        self._schedule_save_timing_prefs()

    # ------------------------------------------------------------------ 编辑
    def _current_times(self) -> tuple[int, int] | None:
        try:
            start = parse_time(self.start_edit.text())
            end = parse_time(self.end_edit.text())
        except ValueError:
            self.notified.emit("时间格式应为 0:00:00.00")
            return None
        if end <= start:
            end = start + 100
        return start, end

    def _on_time_edited(self) -> None:
        if self._syncing:
            return
        if self.btn_auto.isChecked():
            self._commit()

    def _snapshot(self, page_index: int | None = None,
                  line_index: int | None = None) -> None:
        idx = self.page_index if page_index is None else int(page_index)
        pages = (self.artifact or {}).get("pages") or []
        if not (0 <= idx < len(pages)):
            return
        page = pages[idx]
        lidx = self.line_index if line_index is None else int(line_index)
        stack = self._undo.setdefault(idx, [])
        stack.append((lidx, copy.deepcopy(page)))
        if len(stack) > 60:
            stack.pop(0)
        self._redo[idx] = []

    def _undo_line(self) -> None:
        stack = self._undo.get(self.page_index)
        if not stack:
            return
        page = self.current_page()
        if not page:
            return
        self._redo.setdefault(self.page_index, []).append(
            (self.line_index, copy.deepcopy(page)))
        saved_line, restored = stack.pop()
        page.clear()
        page.update(restored)
        self._after_page_restore(saved_line)

    def _redo_line(self) -> None:
        stack = self._redo.get(self.page_index)
        if not stack:
            return
        page = self.current_page()
        if not page:
            return
        self._undo.setdefault(self.page_index, []).append(
            (self.line_index, copy.deepcopy(page)))
        saved_line, restored = stack.pop()
        page.clear()
        page.update(restored)
        self._after_page_restore(saved_line)

    def _after_page_restore(self, target_line: int | None = None) -> None:
        self._line_timer.stop()
        self._fill_table()
        lines = (self.current_page() or {}).get("lines") or []
        if lines:
            row = max(0, min(self.line_index if target_line is None else target_line,
                             len(lines) - 1))
            self._select_table_row(row)
            self._select_line(row)
        self._emit_autosave()

    def _commit(self, manual: bool = False, silent: bool = False) -> None:
        self._flush_pending_text_edit()
        line = self.current_line()
        times = self._current_times()
        if not line or not times:
            return
        self._snapshot()
        start, end = times
        self._draft_start = None
        self._draft_end = None
        line["start"], line["end"] = start, end
        if self._from_auto:
            self._manual_anchor_times[f"{self.page_index}:{self.line_index}"] = int(start)
        units = copy.deepcopy(self.draft_units or line.get("units", []))
        total_cs = max(0, round((end - start) / 10.0))
        if units:
            alignment.scale_durations(units, total_cs)
            line["end"] = start + sum(max(0, int(u.get("dur", 0))) for u in units) * 10
        line["units"] = units
        alignment.refresh_plain(line)
        self.draft_units = copy.deepcopy(units)
        self.committed_units = copy.deepcopy(units)
        self._sync_split_bar(units, update_committed=True)
        self._syncing = True
        self.end_edit.setText(format_time(line["end"]))
        self.duration_label.setText(
            f"时长 {(line['end'] - line['start']) / 1000:.2f}s")
        self._syncing = False
        self._sync_row(self.line_index)
        self._refresh_preview()
        self.wave.set_timing(self.wave.view_start, self.wave.view_end,
                             line["start"], line["end"], units,
                             self.wave.playhead)
        self._emit_autosave()
        self._refresh_k_text()
        k_text = "/".join(str(int(u.get("dur", 0))) for u in units)
        self.status_hint.setText(
            "已静默提交" if silent else f"已提交 · k={k_text}")
        if not silent:
            self.notified.emit(f"第 {self.line_index + 1} 行已提交")
        if self._playing:
            self._follow_line_playback()
        else:
            self._sync_idle_playhead()
        if manual and self.btn_auto_next.isChecked():
            self._move_line(1)

    def _flush_pending_text_edit(self) -> None:
        if self._line_timer.isActive():
            self._line_timer.stop()
            self._commit_full_text()

    def _commit_full_text(self) -> None:
        if self._syncing:
            return
        line = self.current_line()
        if not line:
            return
        text = self.line_edit.toPlainText().strip()
        if not text:
            return
        times = self._current_times() or (int(line["start"]), int(line["end"]))
        old_units = line.get("units") or []
        units = alignment.parse_karaoke_text(text)
        if units:
            # 若编辑 k 文本时未手写 \-actor，尽量保留原音节的演唱者标注。
            if len(units) == len(old_units):
                for new_u, old_u in zip(units, old_units):
                    if not new_u.get("actor") and old_u.get("actor"):
                        new_u["actor"] = old_u["actor"]
            total_cs = sum(max(0, int(u.get("dur", 0))) for u in units)
            start = times[0]
            end = start + max(10, total_cs) * 10
            if (units == old_units and int(line.get("start", 0)) == start
                    and int(line.get("end", 0)) == end and line.get("text") == text):
                return
            self._snapshot()
            line["units"] = units
            self._draft_start = None
            self._draft_end = None
            line["start"], line["end"] = start, end
            line["text"] = text
            alignment.refresh_plain(line)
        else:
            from core import timing  # noqa: PLC0415
            units = timing.line_to_units(text)
            if not units:
                return
            self._snapshot()
            line["units"] = units
            self._draft_start = None
            self._draft_end = None
            line["start"], line["end"] = times
            alignment.apply_durations(units, *times)
            line["text"] = text
            alignment.refresh_plain(line)
        self._syncing = True
        self.start_edit.setText(format_time(line["start"]))
        self.end_edit.setText(format_time(line["end"]))
        self.duration_label.setText(
            f"时长 {(line['end'] - line['start']) / 1000:.2f}s")
        self._syncing = False
        self.draft_units = copy.deepcopy(line["units"])
        self.committed_units = copy.deepcopy(line["units"])
        self._sync_split_bar(line["units"], update_committed=True)
        self._refresh_preview()
        self._sync_row(self.line_index)
        self.wave.set_timing(self.wave.view_start, self.wave.view_end,
                             line["start"], line["end"], self.draft_units,
                             self.wave.playhead)
        self._emit_autosave()
        if self._playing:
            self._follow_line_playback()
        else:
            self._sync_idle_playhead()

    def _refresh_k_text(self, units: list[dict] | None = None,
                        reset_cursor: bool = False) -> None:
        line = self.current_line()
        if not line:
            return
        if units is not None:
            text = alignment.units_to_karaoke_text(units)
        else:
            text = alignment.line_to_karaoke_text(line)
        pos = 0 if reset_cursor else self.line_edit.textCursor().position()
        self._syncing = True
        self.line_edit.setUpdatesEnabled(False)
        try:
            self.line_edit.setLineWrapMode(QPlainTextEdit.WidgetWidth)
            self.line_edit.clear()
            self.line_edit.document().clear()
            self.line_edit.setPlainText(text)
            new_cursor = self.line_edit.textCursor()
            new_cursor.setPosition(min(pos, len(text)))
            self.line_edit.setTextCursor(new_cursor)
            self.highlighter.rehighlight()
            bar = self.line_edit.verticalScrollBar()
            if reset_cursor:
                bar.setValue(0)
        finally:
            self.line_edit.setUpdatesEnabled(True)
            self._syncing = False

    def _sync_row(self, row: int) -> None:
        page = self.current_page()
        if not page or row >= self.table.rowCount():
            return
        line = page["lines"][row]
        self._syncing = True
        try:
            self.table.update_row(
                row,
                start=line["start"],
                end=line["end"],
                text=line.get("plain", ""),
                format_time=format_time,
            )
        finally:
            self._syncing = False

    def _on_line_text(self) -> None:
        if not self._syncing:
            self._line_timer.start()

    def _cancel_draft(self) -> None:
        if self.wave.cancel_drag():
            self._apply_cancelled_drag()
            return
        if self.tapping:
            self._stop()
            return
        line = self.current_line()
        if not line:
            return
        self._draft_start = None
        self._draft_end = None
        units = copy.deepcopy(self.committed_units or line.get("units", []))
        orig_s = int(line.get("start", 0) or 0)
        orig_e = int(line.get("end", 0) or 0)
        self._apply_edited_timing(
            orig_s, orig_e, units, commit=False,
            update_committed_bar=True, hint="已取消草稿修改",
        )
        self._draft_start = None
        self._draft_end = None
        self.table.set_draft_range(None)
        if not self._playing:
            self._sync_idle_playhead(orig_s)

    def _apply_cancelled_drag(self) -> None:
        snap = self._boundary_snapshot
        self._boundary_guard = False
        self._boundary_snapshot = None
        if snap:
            line = self.current_line()
            if line:
                units = copy.deepcopy(snap["units"])
                snap_s = int(snap["start"])
                snap_e = int(snap["end"])
                if (snap_s == int(line.get("start", 0) or 0)
                        and snap_e == int(line.get("end", 0) or 0)
                        and units == (line.get("units") or [])):
                    self._apply_edited_timing(
                        snap_s, snap_e, units, commit=False,
                        update_committed_bar=True, hint="已取消边界拖拽",
                    )
                    self._draft_start = None
                    self._draft_end = None
                else:
                    self._apply_edited_timing(
                        snap_s, snap_e, units, commit=False,
                        update_committed_bar=False, hint="已取消边界拖拽",
                    )
                if not self._playing:
                    self._sync_idle_playhead()
            self.status_hint.setText("已取消边界拖拽")
            return
        self.draft_units = copy.deepcopy(self.wave.units)
        self._sync_split_bar(self.draft_units, update_committed=False)
        self._refresh_k_text(self.draft_units)
        self._refresh_preview()
        self.status_hint.setText("已取消分界线拖拽")

    def _on_mode_changed(self, label: str) -> None:
        if self._playing or self.tapping or self._pcm_playing:
            self._stop(reset_ui=False)
        karaoke = label == "Karaoke"
        self.wave.karaoke_mode = karaoke
        self.wave.mode = "karaoke" if karaoke else "line"
        self.wave.selected_unit = -1
        self.selected_unit = -1
        self.sub_bar_stack.setCurrentIndex(0 if karaoke else 1)
        self._sync_idle_playhead()
        self.wave.update()

    # ------------------------------------------------------------------ 播放
    def _set_playing(self, playing: bool) -> None:
        self._playing = bool(playing)
        if hasattr(self, "btn_play"):
            self.btn_play.setKind("pause" if self._playing else "play")

    def _playhead(self) -> int:
        return int(self.wave.playhead)

    def _pcm_available(self) -> bool:
        return (HAS_MEDIA and QAudioSink is not None
                and QApplication.platformName() != "offscreen"
                and self.wave.pcm is not None
                and len(self.wave.pcm) > 8)

    def _ensure_pcm_stream(self) -> bool:
        if not self._pcm_available():
            return False
        rate = int(self.wave.pcm_rate or 48000)
        if self._pcm_stream_ready and self._pcm_sink is not None:
            if self._pcm_stream_rate != rate:
                self._shutdown_pcm_stream()
            else:
                try:
                    if self._pcm_sink.state() == QAudio.State.StoppedState:
                        self._pcm_sink.start(self._pcm_feed)
                except Exception:  # noqa: BLE001
                    return False
                return True
        try:
            fmt = QAudioFormat()
            fmt.setSampleRate(rate)
            fmt.setChannelCount(2)
            fmt.setSampleFormat(QAudioFormat.Int16)
            device = QMediaDevices.defaultAudioOutput()
            if device.isNull() or not device.isFormatSupported(fmt):
                return False
            feed = PcmFeedDevice(rate, self)
            if not feed.open(QIODevice.ReadOnly):
                return False
            sink = QAudioSink(device, fmt, self)
            sink.setBufferSize(16384)
            sink.setVolume(self.volume.value() / 100.0)
            sink.start(feed)
            self._pcm_sink = sink
            self._pcm_feed = feed
            self._pcm_stream_ready = True
            self._pcm_stream_rate = rate
            return True
        except Exception:  # noqa: BLE001
            self._pcm_sink = None
            self._pcm_feed = None
            self._pcm_stream_ready = False
            return False

    def _shutdown_pcm_stream(self) -> None:
        if self._pcm_sink is not None:
            try:
                self._pcm_sink.stop()
            except Exception:  # noqa: BLE001
                pass
            self._pcm_sink.deleteLater()
            self._pcm_sink = None
        if self._pcm_feed is not None:
            try:
                self._pcm_feed.close()
            except Exception:  # noqa: BLE001
                pass
            self._pcm_feed.deleteLater()
            self._pcm_feed = None
        self._pcm_stream_ready = False
        self._pcm_stream_rate = 0
        self._pcm_playing = False

    def _reset_pcm_sink(self) -> None:
        """静音并清空硬件缓冲，待设置好新区间再重新挂流。"""
        if self._pcm_feed is not None:
            self._pcm_feed.clear()
        if self._pcm_sink is not None:
            try:
                self._pcm_sink.reset()
            except Exception:  # noqa: BLE001
                pass

    def _resume_pcm_sink(self) -> None:
        if self._pcm_sink is not None and self._pcm_feed is not None and self._pcm_feed.isOpen():
            try:
                self._pcm_sink.start(self._pcm_feed)
            except Exception:  # noqa: BLE001
                pass

    def _start_pcm(self, pos: int, end: int | None) -> bool:
        if not self._ensure_pcm_stream():
            return False
        try:
            rate = int(self.wave.pcm_rate or 48000)
            total = int(self.wave.pcm_duration_ms or self.wave.duration_ms or 0)
            pos = max(0, int(pos))
            real_end = int(end) if end is not None else total
            if real_end <= pos:
                real_end = pos + 20
            start_frame = int(pos * rate / 1000.0)
            end_frame = int(real_end * rate / 1000.0)
            # 先静音并清硬件缓冲 → 原子写入新区间 → 再 start 供流，彻底避免旧位置杂音。
            self._reset_pcm_sink()
            self._pcm_feed.set_pcm(self.wave.pcm)
            self._pcm_feed.play_range(start_frame, end_frame, fade_ms=4.0)
            self._resume_pcm_sink()
            self._pcm_start_ms = int(pos)
            self._pcm_end_ms = int(real_end)
            self._pcm_real_end_ms = int(real_end)
            self._pcm_base_us = int(self._pcm_sink.processedUSecs())
            self._pcm_output_started = False
            self._pcm_playing = True
            return True
        except Exception:  # noqa: BLE001
            self._pcm_playing = False
            return False

    def _seek_pcm_playback(self, pos: int, end: int) -> bool:
        if not self._pcm_playing or self._pcm_sink is None or self._pcm_feed is None:
            return False
        try:
            rate = int(self.wave.pcm_rate or 48000)
            pos = max(0, int(pos))
            end = max(pos + 20, int(end))
            self._reset_pcm_sink()
            self._pcm_feed.set_pcm(self.wave.pcm)
            self._pcm_feed.set_end(int(end * rate / 1000.0))
            self._pcm_feed.seek(int(pos * rate / 1000.0), fade_ms=4.0)
            self._resume_pcm_sink()
            self._pcm_start_ms = pos
            self._pcm_end_ms = end
            self._pcm_real_end_ms = end
            self._pcm_base_us = int(self._pcm_sink.processedUSecs())
            self._pcm_output_started = False
            self._anchor_ms = pos
            self._anchor_t = time.monotonic()
            return True
        except Exception:  # noqa: BLE001
            return False

    def _reset_playhead_pos(self) -> int:
        """返回当前模式或选区对应的起点毫秒时间。"""
        if (self.wave.mode == "karaoke"
                and 0 <= self.selected_unit < len(self.draft_units)):
            intervals = self.wave._unit_intervals()
            if 0 <= self.selected_unit < len(intervals):
                return max(0, int(intervals[self.selected_unit][0]))
        line = self.current_line()
        if line:
            try:
                return max(0, int(self._effective_times(line)[0]))
            except (TypeError, ValueError):
                pass
        times = self._current_times()
        if times:
            return max(0, int(times[0]))
        return 0

    def _sync_idle_playhead(self, pos: int | None = None) -> int:
        """非播放态下将播放头、锚点与预览统一复位到起点并隐藏红线。"""
        target = self._reset_playhead_pos() if pos is None else max(0, int(pos))
        self._anchor_ms = target
        self._anchor_t = time.monotonic()
        self.wave.show_playhead = False
        self.wave.set_playhead(target)
        try:
            self.preview.set_position(target)
        except Exception:  # noqa: BLE001
            pass
        return target

    def _finish_pcm_natural(self) -> None:
        if self._pcm_feed is not None:
            self._pcm_feed.clear()
        self._pcm_output_started = False
        self._pcm_playing = False

    def _stop_pcm(self, flush: bool = False) -> None:
        was_playing = bool(self._pcm_playing)
        if flush and was_playing and self._pcm_sink is not None and self._pcm_feed is not None:
            self._reset_pcm_sink()
            self._resume_pcm_sink()
        elif self._pcm_feed is not None:
            self._pcm_feed.clear()
        self._pcm_output_started = False
        self._pcm_playing = False

    def _pcm_now(self) -> int:
        if (self._pcm_sink is None or not self._pcm_playing
                or self._pcm_feed is None):
            return int(self._anchor_ms)
        try:
            if not self._pcm_output_started:
                if self._pcm_feed.consumed() <= 0:
                    return int(self._pcm_start_ms)
                self._pcm_output_started = True
                self._pcm_base_us = int(self._pcm_sink.processedUSecs())
            elapsed = (int(self._pcm_sink.processedUSecs())
                       - self._pcm_base_us) / 1000.0
            pos = self._pcm_start_ms + elapsed
        except Exception:  # noqa: BLE001
            return int(self._anchor_ms)
        return int(min(self._pcm_real_end_ms,
                       max(self._pcm_start_ms, pos)))

    def _start_playback_range(self, pos: int, end: int | None,
                              kind: str | None = None) -> None:
        pos = max(0, int(pos))
        total = int(self.wave.duration_ms or self.wave.pcm_duration_ms or 0)
        if end is None:
            end_val = total if total > pos else pos + 1000
        else:
            end_val = max(0, int(end))
        if total > 0:
            pos = min(pos, total)
            end_val = min(end_val, total)
        if end_val <= pos:
            end_val = pos + 20
        if self.media is None and not self._pcm_available():
            self.notified.emit("没有可播放的音频/视频")
            return
        if kind is not None:
            self._play_kind = kind
        elif self._play_kind is None:
            self._play_kind = "line"
        self._stop_pcm()
        self._last_req_start = int(pos)
        self._last_req_end = int(end_val)
        self._play_req_start = int(pos)
        self._play_req_end = int(end_val)
        self._play_follow_start = int(pos)
        if self._play_kind == "line":
            line = self.current_line()
            if line:
                try:
                    self._play_follow_start = int(line.get("start", 0) or 0)
                except (TypeError, ValueError):
                    pass
        self._play_end = end_val
        self._anchor_ms = pos
        self._anchor_t = time.monotonic()
        self._set_playing(True)
        self.wave.show_playhead = True
        self.wave.set_playhead(pos)
        self.preview.set_position(pos)
        self.table.set_playhead_ms(pos)
        started = self._start_pcm(pos, end_val)
        if started:
            if self.player is not None:
                self.player.stop()
            self._play_end = self._pcm_real_end_ms
        elif self.player is not None and self.media is not None:
            self.player.setPosition(pos)
            self.player.play()
        self._pos_timer.start()

    def _play_selection(self) -> None:
        sel = self._play_range()
        if not sel:
            return
        start_sel, end_sel = sel
        if end_sel <= start_sel:
            return
        unit_mode = (self.wave.mode == "karaoke"
                     and 0 <= self.selected_unit < len(self.draft_units))
        self._start_playback_range(start_sel, end_sel,
                                   kind="unit" if unit_mode else "line")

    def _play_line(self) -> None:
        line = self.current_line()
        if not line:
            return
        try:
            start = int(line.get("start", 0) or 0)
            end = int(line.get("end", 0) or 0)
        except (TypeError, ValueError):
            return
        if end <= start:
            return
        self._start_playback_range(start, end, kind="line")

    def _play_unit(self, index: int) -> None:
        intervals = self.wave._unit_intervals()
        if 0 <= index < len(intervals):
            start, end = intervals[index]
            self.selected_unit = index
            self.wave.selected_unit = index
            self._start_playback_range(start, end, kind="unit")

    def _play_unit_slow(self, index: int) -> None:
        intervals = self.wave._unit_intervals()
        if not 0 <= index < len(intervals):
            return
        start, end = intervals[index]
        if end - start <= 30:
            start = max(0, start - 30)
            end = end + 30
        self.selected_unit = index
        self.wave.selected_unit = index
        if end - start <= 60:
            self.status_hint.setText("短音语境试听：前后各扩 30ms")
        self._start_playback_range(start, end, kind="unit")

    def _play_range(self) -> tuple[int, int] | None:
        if (self.wave.mode == "karaoke"
                and 0 <= self.selected_unit < len(self.draft_units)):
            intervals = self.wave._unit_intervals()
            if 0 <= self.selected_unit < len(intervals):
                return intervals[self.selected_unit]
        return self._current_times()

    def _play_q(self) -> None:
        rng = self._play_range()
        if not rng or rng[0] <= 0:
            return
        self._start_playback_range(max(0, rng[0] - 500), rng[0], kind="fixed")

    def _play_w(self) -> None:
        rng = self._play_range()
        if not rng:
            return
        total = int(self.wave.duration_ms or self.wave.pcm_duration_ms or 0)
        end = rng[1] + 500
        if total > 0:
            if rng[1] >= total:
                return
            end = min(end, total)
        self._start_playback_range(rng[1], max(rng[1] + 20, end), kind="fixed")

    def _play_e(self) -> None:
        rng = self._play_range()
        if rng and rng[1] > rng[0]:
            self._start_playback_range(
                rng[0], min(rng[1], rng[0] + 500), kind="fixed")

    def _play_d(self) -> None:
        rng = self._play_range()
        if rng and rng[1] > rng[0]:
            self._start_playback_range(max(rng[0], rng[1] - 500), rng[1],
                                       kind="fixed")

    def _play_to_end(self) -> None:
        rng = self._play_range()
        if not rng:
            return
        total = int(self.wave.duration_ms or self.wave.pcm_duration_ms or rng[1])
        self._start_playback_range(max(0, rng[0]), max(rng[1], total),
                                   kind="to_end")

    def _toggle_play(self) -> None:
        if self._playing:
            self._stop()
            return
        self._play_selection()

    def _restore_aborted_tap_ui(self) -> None:
        line = self.current_line()
        self._draft_start = None
        self._draft_end = None
        if line:
            units = copy.deepcopy(self.committed_units or line.get("units", []))
            orig_s = int(line.get("start", 0) or 0)
            orig_e = int(line.get("end", 0) or 0)
            self._apply_edited_timing(
                orig_s, orig_e, units, commit=False,
                update_committed_bar=True, hint="已取消逐音打点",
            )
            self._draft_start = None
            self._draft_end = None

    def _stop(self, reset_ui: bool = True) -> None:
        was_tapping = self.tapping
        self.tapping = False
        self.tap_bounds = []
        self._set_playing(False)
        self._pos_timer.stop()
        self.table.set_playhead_ms(None)
        self._stop_pcm(flush=True)
        if self.player is not None:
            self.player.stop()
        if was_tapping and reset_ui:
            self._restore_aborted_tap_ui()
        if reset_ui:
            self._sync_idle_playhead()

    def _on_player_position(self, pos: int) -> None:
        if self._playing and not self._pcm_playing:
            self._anchor_ms = int(pos)
            self._anchor_t = time.monotonic()

    def _follow_line_playback(self) -> None:
        if not self._playing or self._play_kind != "line":
            return
        line = self.current_line()
        if not line:
            return
        start, end = self._effective_times(line)
        total = int(self.wave.duration_ms or self.wave.pcm_duration_ms or 0)
        if total > 0:
            start = max(0, min(start, max(0, total - 100)))
            end = min(end, total)
        if end <= start:
            end = start + 100
        changed_start = start != int(self._play_follow_start or 0)
        changed_end = end != int(self._play_req_end or 0)
        if changed_start and self._boundary_guard:
            changed_start = False
        if not (changed_start or changed_end):
            return
        if changed_start:
            self._play_follow_start = start
            self._play_req_start = start
            self._last_req_start = start
        self._play_req_end = end
        self._last_req_end = end
        self._play_end = end
        rate = int(self.wave.pcm_rate or 48000)
        if self._pcm_playing:
            if changed_start:
                self._seek_pcm_playback(start, end)
                self.wave.set_playhead(start)
                self.preview.set_position(start)
                self.table.set_playhead_ms(start)
                self.status_hint.setText("已从新的起点重播")
                return
            if self._pcm_feed is not None:
                self._pcm_feed.set_end(int(end * rate / 1000.0))
            self._pcm_end_ms = end
            self._pcm_real_end_ms = end
            if self._now_playhead() >= end:
                self._handle_playback_end(flush_pcm=True)
        elif self.player is not None:
            if changed_start:
                self.player.setPosition(start)
                self._anchor_ms = start
                self._anchor_t = time.monotonic()
                self.wave.set_playhead(start)
                self.preview.set_position(start)
                self.table.set_playhead_ms(start)
            if self._now_playhead() >= end:
                self._handle_playback_end()

    def _handle_playback_end(self, flush_pcm: bool = False) -> None:
        if self._loop_enabled and int(self._play_end) > int(self._play_req_start):
            self._restart_playback_loop()
            return
        if flush_pcm:
            self._stop_pcm(flush=True)
        else:
            self._finish_pcm_natural()
        if self.player is not None:
            self.player.stop()
        was_tapping = self.tapping
        self.tapping = False
        self.tap_bounds = []
        self._set_playing(False)
        self._pos_timer.stop()
        self.table.set_playhead_ms(None)
        if was_tapping:
            self._restore_aborted_tap_ui()
        self._sync_idle_playhead()

    def _restart_playback_loop(self) -> None:
        start = int(self._play_req_start or self._last_req_start or 0)
        end = int(self._play_req_end or self._play_end or 0)
        if end <= start:
            return
        if self._pcm_playing:
            self._seek_pcm_playback(start, end)
        elif self.player is not None:
            self.player.setPosition(start)
            self.player.play()
        self._anchor_ms = start
        self._anchor_t = time.monotonic()
        self.wave.show_playhead = True
        self.wave.set_playhead(start)
        self.preview.set_position(start)
        self.table.set_playhead_ms(start)

    def _toggle_loop(self, on: bool | None = None) -> None:
        if on is None:
            on = not self._loop_enabled
        self._loop_enabled = bool(on)
        if hasattr(self, "btn_loop"):
            self.btn_loop.setChecked(self._loop_enabled)
        self.status_hint.setText("循环播放：开" if self._loop_enabled
                                 else "循环播放：关")
        self._save_timing_prefs()

    def _on_position(self) -> None:
        if not self._playing:
            self._pos_timer.stop()
            return
        self._follow_line_playback()
        if not self._playing:
            return
        pos = self._now_playhead()
        if self._play_end and pos >= self._play_end:
            self._handle_playback_end()
            return
        self.wave.set_playhead(pos)
        self.preview.set_position(pos)
        self.table.set_playhead_ms(pos)

    def _now_playhead(self) -> int:
        if self._playing and self._pcm_playing:
            return self._pcm_now()
        if self._playing:
            return int(self._anchor_ms + (time.monotonic() - self._anchor_t) * 1000)
        return int(self._anchor_ms)

    def _on_wave_click(self, ms: int) -> None:
        if self.tapping:
            self._record_tap(ms)
            return
        ms = int(ms)
        if self.wave.mode == "karaoke":
            if self.wave._unit_at(ms) >= 0:
                return
            if self._playing or self._pcm_playing:
                self._stop(reset_ui=False)
            self.selected_unit = -1
            self.wave.selected_unit = -1
            self._sync_idle_playhead()
            self.wave.update()
            return
        if self._playing:
            end = int(self._play_end or self.wave.duration_ms
                      or self.wave.pcm_duration_ms or ms + 1000)
            self._start_playback_range(ms, max(ms + 20, end))
            return
        self._anchor_ms = ms
        self._anchor_t = time.monotonic()
        self.wave.show_playhead = True
        self.wave.set_playhead(ms)
        self.preview.set_position(ms)

    def _apply_edited_timing(self, start: int, end: int, units: list[dict], *,
                             commit: bool, hint: str = "",
                             update_committed_bar: bool | None = None) -> None:
        line = self.current_line()
        if not line:
            return
        start = int(start)
        end = int(end)
        clean_units = copy.deepcopy(units)
        if commit:
            self._draft_start = None
            self._draft_end = None
            line["start"] = start
            line["end"] = end
            line["units"] = clean_units
            if self._from_auto:
                self._manual_anchor_times[f"{self.page_index}:{self.line_index}"] = start
            alignment.refresh_plain(line)
            self.committed_units = copy.deepcopy(clean_units)
            self._sync_row(self.line_index)
            self.table.set_draft_range(None)
        else:
            self._draft_start = start
            self._draft_end = end
            self.table.set_draft_range(self.line_index, start, end)
        self.draft_units = copy.deepcopy(clean_units)
        bar_committed = (commit if update_committed_bar is None
                         else bool(update_committed_bar))
        self._sync_split_bar(clean_units, update_committed=bar_committed)
        self._syncing = True
        self.start_edit.setText(format_time(start))
        self.end_edit.setText(format_time(end))
        self.duration_label.setText(f"时长 {(end - start) / 1000:.2f}s")
        self._syncing = False
        self.wave.set_timing(self.wave.view_start, self.wave.view_end,
                             start, end, clean_units, self.wave.playhead)
        self._refresh_k_text(clean_units)
        self._refresh_preview()
        if commit:
            self._emit_autosave()
        if hint:
            self.status_hint.setText(hint)

    def _on_line_start_picked(self, ms: int) -> None:
        if self.wave.mode != "line":
            return
        line = self.current_line()
        if not line:
            return
        total = int(self.wave.duration_ms or self.wave.pcm_duration_ms or 0)
        new_start = max(0, int(ms))
        if total > 0 and new_start >= total - 100:
            new_start = max(0, total - 1500)
        old_start, old_end = self._effective_times(line)
        old_dur = max(100, old_end - old_start)
        if new_start >= old_end:
            span = max(1500, old_dur)
            new_end = new_start + span
            if total > 0:
                new_end = min(new_end, total)
                if new_end <= new_start + 100:
                    new_start = max(0, new_end - 100)
        else:
            new_end = old_end
        units = copy.deepcopy(self.draft_units or line.get("units", []))
        if units:
            total_cs = max(0, round((new_end - new_start) / 10.0))
            alignment.scale_durations(units, total_cs)
            new_end = new_start + sum(
                max(0, int(u.get("dur", 0))) for u in units) * 10
        auto = self._auto_commit_enabled()
        if auto:
            self._snapshot()
        self._apply_edited_timing(
            new_start, new_end, units, commit=auto,
            hint="" if auto else "时间草稿未提交 · 按 ✓ 或 Ctrl+Enter 提交",
        )
        self._maybe_auto_scroll_line(new_start, new_end)
        if self._playing:
            self._follow_line_playback()
        else:
            self._sync_idle_playhead()

    def _on_line_end_picked(self, ms: int) -> None:
        if self.wave.mode != "line":
            return
        line = self.current_line()
        if not line:
            return
        old_start, _old_end = self._effective_times(line)
        total = int(self.wave.duration_ms or self.wave.pcm_duration_ms or 0)
        new_start = old_start
        new_end = max(int(ms), new_start + 100)
        if total > 0:
            new_end = min(new_end, total)
            if new_end <= new_start + 100:
                new_end = new_start + 100
        units = copy.deepcopy(self.draft_units or line.get("units", []))
        if units:
            total_cs = max(0, round((new_end - new_start) / 10.0))
            alignment.scale_durations(units, total_cs)
            new_end = new_start + sum(
                max(0, int(u.get("dur", 0))) for u in units) * 10
        auto = self._auto_commit_enabled()
        if auto:
            self._snapshot()
        self._apply_edited_timing(
            new_start, new_end, units, commit=auto,
            hint="" if auto else "时间草稿未提交 · 按 ✓ 或 Ctrl+Enter 提交",
        )
        self._maybe_auto_scroll_line(new_start, new_end)
        if self._playing:
            self._follow_line_playback()
        else:
            self._sync_idle_playhead()

    def _on_line_boundary_started(self, which: str) -> None:
        line = self.current_line()
        page = self.current_page()
        if not line or not page:
            self._boundary_guard = False
            self._boundary_snapshot = None
            return
        eff_start, eff_end = self._effective_times(line)
        self._boundary_guard = True
        self._boundary_snapshot = {
            "which": which,
            "start": eff_start,
            "end": eff_end,
            "units": copy.deepcopy(self.draft_units or line.get("units", [])),
            "page_snapshot": copy.deepcopy(page),
            "line_index": self.line_index,
        }
        self.status_hint.setText("拖拽行边界…，视口已锁定")

    def _apply_boundary(self, which: str, start: int, end: int) -> tuple[int, int, list[dict]] | None:
        line = self.current_line()
        snap = self._boundary_snapshot
        if not line or not snap:
            return None
        snap_start = int(snap.get("start", line.get("start", 0)))
        snap_end = int(snap.get("end", line.get("end", 0)))
        units = copy.deepcopy(snap.get("units") or [])

        if self.wave.mode == "line":
            total_media = int(self.wave.duration_ms or 0)
            if which == "start":
                new_start = max(0, min(int(start), max(0, snap_end - 100)))
                new_end = snap_end
            else:
                max_end = max(snap_start + 100, total_media or snap_end)
                new_start = snap_start
                new_end = max(snap_start + 100, min(int(end), max_end))
            if units:
                total_cs = max(0, round((new_end - new_start) / 10.0))
                alignment.scale_durations(units, total_cs)
                new_end = new_start + sum(
                    max(0, int(u.get("dur", 0))) for u in units) * 10
        else:
            if which == "start":
                if units:
                    first_end = snap_start + max(0, int(units[0].get("dur", 0))) * 10
                    raw_start = max(0, min(int(start), first_end))
                    delta_cs = max(0, int(round((first_end - raw_start) / 10.0)))
                    new_start = first_end - delta_cs * 10
                    if new_start < 0:
                        new_start = 0
                        delta_cs = max(0, int(round(first_end / 10.0)))
                    new_end = snap_end
                    units[0]["dur"] = delta_cs
                else:
                    new_start = max(0, min(int(start), snap_end))
                    new_end = snap_end
            else:
                if units:
                    last_start = snap_start + sum(
                        max(0, int(u.get("dur", 0))) for u in units[:-1]) * 10
                    max_end = max(last_start, int(self.wave.duration_ms or snap_end))
                    clamped_end = max(last_start, min(int(end), max_end))
                    last_dur = max(0, int(round((clamped_end - last_start) / 10.0)))
                    units[-1]["dur"] = last_dur
                    new_start = snap_start
                    new_end = last_start + last_dur * 10
                else:
                    new_start = snap_start
                    new_end = max(snap_start, min(
                        int(end), int(self.wave.duration_ms or snap_end)))

        if self._playing:
            self.wave.playhead = max(int(new_start), min(self.wave.playhead, int(new_end)))
        self._apply_edited_timing(int(new_start), int(new_end), units, commit=False)
        if not self._playing:
            self._sync_idle_playhead()
        return int(new_start), int(new_end), units

    def _on_line_boundary_dragged(self, which: str, start: int, end: int) -> None:
        self._apply_boundary(which, start, end)

    def _on_line_boundary_committed(self, which: str, start: int, end: int) -> None:
        if which == "cancel":
            self._apply_cancelled_drag()
            self.wave._clear_snap_flash()
            return
        if which == "noop":
            self._boundary_guard = False
            self._boundary_snapshot = None
            self.wave._clear_snap_flash()
            return
        snap = self._boundary_snapshot
        applied = self._apply_boundary(which, start, end)
        self._boundary_guard = False
        self._boundary_snapshot = None
        if applied is not None:
            new_start, new_end, units = applied
            if self._auto_commit_enabled():
                if snap and snap.get("page_snapshot") is not None:
                    stack = self._undo.setdefault(self.page_index, [])
                    stack.append((int(snap.get("line_index", self.line_index)),
                                  snap["page_snapshot"]))
                    if len(stack) > 60:
                        stack.pop(0)
                    self._redo[self.page_index] = []
                self._apply_edited_timing(
                    new_start, new_end, units, commit=True,
                    hint="边界已静默提交",
                )
            else:
                self._apply_edited_timing(
                    new_start, new_end, units, commit=False,
                    hint="时间草稿未提交 · 按 ✓ 或 Ctrl+Enter 提交",
                )
            self._maybe_auto_scroll_line(new_start, new_end)
            if self._playing:
                self._follow_line_playback()
            else:
                self._sync_idle_playhead()
        self.wave._clear_snap_flash()

    def _finish_boundary_commit(self) -> None:
        line = self.current_line()
        self._boundary_guard = False
        self._boundary_snapshot = None
        if line:
            eff_start, eff_end = self._effective_times(line)
            units = copy.deepcopy(self.draft_units or line.get("units", []))
            self._apply_edited_timing(eff_start, eff_end, units, commit=True,
                                      hint="边界已静默提交")
            self._maybe_auto_scroll_line(eff_start, eff_end)
        if self._playing:
            self._follow_line_playback()
        else:
            self._sync_idle_playhead()

    def _on_split_edited(self) -> None:
        self.split_bar._ensure_durations()
        prev_units = list(self.draft_units or [])
        uniform_actor = ""
        actors = {str(u.get("actor") or "").strip() for u in prev_units if u.get("actor")}
        if len(actors) == 1:
            uniform_actor = next(iter(actors))
        units = alignment.segments_to_units(list(self.split_bar.segments))
        durs = list(self.split_bar.durations)
        for i, unit in enumerate(units):
            unit["dur"] = int(durs[i]) if i < len(durs) else 0
            if len(units) == len(prev_units) and prev_units[i].get("actor"):
                unit["actor"] = prev_units[i]["actor"]
            elif uniform_actor:
                unit["actor"] = uniform_actor
        self.draft_units = units
        self.wave.units = copy.deepcopy(units)
        self.wave.update()
        self._refresh_k_text(self.draft_units)
        self._refresh_preview()
        self.status_hint.setText(
            f"切分草稿已同步：{len(units)} 音 · ✓ 提交 / × 撤销")

    def _on_divider_finished(self) -> None:
        """分界线拖拽松手：开启自动提交时静默写入，未开启时保留草稿等待提交。"""
        line = self.current_line()
        if not line:
            return
        eff_start, _ = self._effective_times(line)
        units = copy.deepcopy(self.draft_units or line.get("units", []))
        total_cs = sum(max(0, int(u.get("dur", 0))) for u in units)
        new_end = eff_start + total_cs * 10
        auto = self._auto_commit_enabled()
        if auto:
            self._snapshot()
        self._apply_edited_timing(
            eff_start, new_end, units, commit=auto,
            hint=("已静默提交" if auto
                  else "分界线草稿未提交 · 按 ✓ 或 Ctrl+Enter 提交"),
        )
        if self._playing:
            self._follow_line_playback()
        else:
            self._sync_idle_playhead()

    def _on_unit_selected(self, index: int) -> None:
        if self._playing or self.tapping or self._pcm_playing:
            self._stop(reset_ui=False)
        self.selected_unit = index
        self.wave.selected_unit = index
        self._sync_idle_playhead()
        total = len(self.draft_units)
        self.status_hint.setText(
            f"音节 {index + 1}/{total} · 左键选中，右键/空格试听，Z/X 切换")
        self.wave.update()

    def _on_divider_draft(self, index: int, left_cs: int, right_cs: int) -> None:
        if not self.draft_units or index <= 0 or index >= len(self.draft_units):
            return
        self.draft_units[index - 1]["dur"] = int(left_cs)
        self.draft_units[index]["dur"] = int(right_cs)
        self.wave.units = copy.deepcopy(self.draft_units)
        self.split_bar.set_durations(
            [max(0, int(u.get("dur", 0))) for u in self.draft_units])
        self.split_bar.update()
        self._refresh_k_text(self.draft_units)
        self._refresh_preview()
        self.status_hint.setText(
            f"草稿 k={left_cs}/{right_cs} · 实时同步中，松手自动提交")

    def _select_unit(self, delta: int) -> None:
        if self.wave.mode != "karaoke" or not self.draft_units:
            return
        count = len(self.draft_units)
        if self.selected_unit < 0:
            idx = 0 if delta >= 0 else count - 1
        else:
            idx = max(0, min(count - 1, self.selected_unit + delta))
        self._on_unit_selected(idx)

    def _on_wave_hover(self, inside: bool) -> None:
        self._wave_hover = inside
        if inside:
            self.status_hint.setToolTip(
                "Aegisub 式快捷键：空格 播放/停止并复位，S 从起点播所选，R 播整行，"
                "Q 前 500ms、W 后 500ms、E 开头 500ms、D 末尾 500ms、T 播到音频结束；"
                "Z/X 切音节，Enter 提交，A/F 滚动，↑↓ 切行")
        else:
            self.status_hint.setToolTip("")

    def _pan_view(self, direction: int) -> None:
        span = max(300, self.wave.view_end - self.wave.view_start)
        shift = int(span * 0.15) * direction
        self.wave.view_start += shift
        self.wave.view_end += shift
        if self.wave.duration_ms > 0:
            if self.wave.view_start < 0:
                self.wave.view_end -= self.wave.view_start
                self.wave.view_start = 0
            if self.wave.view_end > self.wave.duration_ms:
                shift2 = self.wave.view_end - self.wave.duration_ms
                self.wave.view_start = max(0, self.wave.view_start - shift2)
                self.wave.view_end = self.wave.duration_ms
        self.wave.update()

    def _move_line(self, delta: int) -> None:
        page = self.current_page()
        if not page or not page.get("lines"):
            return
        idx = max(0, min(self.line_index + delta, len(page["lines"]) - 1))
        self._select_table_row(idx)
        self._select_line(idx)
        self.table.set_current_row(idx, scroll=True, emit=False)

    def eventFilter(self, obj, event):  # noqa: N802
        if not self.isVisible() or not self.isEnabled():
            return False
        focus = QApplication.focusWidget()
        text_focus = isinstance(focus, (QLineEdit, QPlainTextEdit, QTextEdit))
        if (event.type() == QEvent.KeyPress and not text_focus
                and QApplication.activeModalWidget() is None
                and self.window() is not None and self.window().isActiveWindow()
                and not (event.modifiers()
                         & (Qt.ControlModifier | Qt.AltModifier | Qt.MetaModifier))):
            key = event.key()
            actions = {
                Qt.Key_Space: self._toggle_play,
                Qt.Key_S: self._play_selection,
                Qt.Key_R: self._play_line,
                Qt.Key_T: self._play_to_end,
                Qt.Key_G: lambda: self._commit(manual=True),
                Qt.Key_Return: lambda: self._commit(manual=True),
                Qt.Key_Enter: lambda: self._commit(manual=True),
                Qt.Key_Escape: self._cancel_draft,
                Qt.Key_Q: self._play_q,
                Qt.Key_W: self._play_w,
                Qt.Key_E: self._play_e,
                Qt.Key_D: self._play_d,
                Qt.Key_Z: lambda: self._select_unit(-1),
                Qt.Key_X: lambda: self._select_unit(1),
                Qt.Key_A: lambda: self._pan_view(-1),
                Qt.Key_F: lambda: self._pan_view(1),
                Qt.Key_Left: lambda: self._select_unit(-1),
                Qt.Key_Right: lambda: self._select_unit(1),
                Qt.Key_Up: lambda: self._move_line(-1),
                Qt.Key_Down: lambda: self._move_line(1),
            }
            action = actions.get(key)
            if action is not None:
                action()
                return True
        return super().eventFilter(obj, event)

    def _on_vzoom(self, value: int) -> None:
        gain = vzoom_to_gain(value)
        self.wave.gain = gain
        self.vzoom.setToolTip(f"垂直缩放：0.03× – 32×，当前 {gain:.2f}×")
        self.wave._invalidate_wave()
        self.wave.update()
        self._schedule_save_timing_prefs()

    def _on_volume(self, value: int) -> None:
        self._schedule_save_timing_prefs()
        if self.audio_out is not None:
            self.audio_out.setVolume(value / 100.0)
        if self._pcm_sink is not None:
            try:
                self._pcm_sink.setVolume(value / 100.0)
            except Exception:  # noqa: BLE001
                pass

    def _link_sliders(self, enabled: bool) -> None:
        if self._sliders_linked and not enabled:
            try:
                self.vzoom.valueChanged.disconnect(self.volume.setValue)
                self.volume.valueChanged.disconnect(self.vzoom.setValue)
            except (TypeError, RuntimeError):
                pass
            self._sliders_linked = False
        elif enabled and not self._sliders_linked:
            self.vzoom.valueChanged.connect(self.volume.setValue)
            self.volume.valueChanged.connect(self.vzoom.setValue)
            self._sliders_linked = True
        self._save_timing_prefs()

    # ------------------------------------------------------------------ 工具栏状态持久化
    def _on_spectrum_changed(self, text: str) -> None:
        self.wave.set_spectrum(text == "频谱")
        self._save_timing_prefs()

    def _collect_timing_prefs(self) -> dict:
        return {
            "loop": bool(self._loop_enabled),
            "auto_commit": self.btn_auto.isChecked(),
            "auto_next": self.btn_auto_next.isChecked(),
            "auto_scroll": self.btn_auto_scroll.isChecked(),
            "spectrum": self.spec_seg.current() == "频谱",
            "link_sliders": self.link_button.isChecked(),
            "hzoom": int(self.hzoom.value()),
            "vzoom": int(self.vzoom.value()),
            "volume": int(self.volume.value()),
        }

    def _save_timing_prefs(self) -> None:
        if getattr(self, "_loading_prefs", True):
            return
        try:
            settings.save_timing_prefs(self._collect_timing_prefs())
        except Exception:  # noqa: BLE001
            pass

    def _schedule_save_timing_prefs(self) -> None:
        if getattr(self, "_loading_prefs", True):
            return
        timer = getattr(self, "_prefs_save_timer", None)
        if timer is not None:
            timer.start()

    def _load_timing_prefs(self) -> None:
        self._loading_prefs = True
        try:
            prefs = settings.load_timing_prefs()
            # 先断开联动，避免恢复 vzoom/volume 时互相覆盖
            self.link_button.setChecked(False)
            self._loop_enabled = bool(prefs["loop"])
            self.btn_loop.blockSignals(True)
            self.btn_loop.setChecked(self._loop_enabled)
            self.btn_loop.blockSignals(False)
            self.btn_auto.setChecked(bool(prefs["auto_commit"]))
            self.btn_auto_next.setChecked(bool(prefs["auto_next"]))
            self.btn_auto_scroll.setChecked(bool(prefs["auto_scroll"]))
            spectrum = bool(prefs["spectrum"])
            self.spec_seg.set_current("频谱" if spectrum else "波形")
            self.wave.set_spectrum(spectrum)
            self.hzoom.setValue(int(prefs["hzoom"]))
            self.vzoom.setValue(int(prefs["vzoom"]))
            self.volume.setValue(int(prefs["volume"]))
            gain = vzoom_to_gain(int(prefs["vzoom"]))
            self.wave.gain = gain
            self.vzoom.setToolTip(f"垂直缩放：0.03× – 32×，当前 {gain:.2f}×")
            self._on_volume(int(prefs["volume"]))
            self.link_button.setChecked(bool(prefs["link_sliders"]))
        except Exception:  # noqa: BLE001
            pass
        finally:
            self._loading_prefs = False
            self._prefs_save_timer.stop()

    # ------------------------------------------------------------------ 逐音打点
    def _tap_action(self) -> None:
        if self.tapping:
            self._record_tap()
            return
        line = self.current_line()
        if not line or not line.get("units"):
            return
        if (not self._pcm_available()
                and (self.player is None or self.media is None)):
            self.notified.emit("没有可播放的音频/视频")
            return
        self.tapping = True
        self.tap_bounds = []
        self.tap_units = copy.deepcopy(line.get("units", []))
        self.tap_needed = len(self.tap_units) + 1
        pre = max(0, int(line["start"]) - 1200)
        total = int(self.wave.duration_ms or self.wave.pcm_duration_ms or pre + 1000)
        self._start_playback_range(pre, total, kind="to_end")
        self.status_hint.setText(
            f"逐音打点 0/{self.tap_needed}：Ctrl+空格 或点击波形记录（Esc 取消）")

    def _record_tap(self, ms: int | None = None) -> None:
        if not self.tapping:
            return
        if self._playing:
            pos = self._now_playhead()
        elif ms is not None:
            pos = int(ms)
        else:
            pos = int(self.wave.playhead)
        if self.tap_bounds:
            pos = max(pos, self.tap_bounds[-1] + 10)
        self.tap_bounds.append(pos)
        line = self.current_line()
        units = self.tap_units
        if not line or not units:
            return
        if len(self.tap_bounds) >= 2:
            b0 = self.tap_bounds[0]
            prev_cs = 0
            tapped = min(len(units), len(self.tap_bounds) - 1)
            for i in range(tapped):
                cur_cs = round((self.tap_bounds[i + 1] - b0) / 10.0)
                dur = max(1, cur_cs - prev_cs)
                units[i]["dur"] = dur
                prev_cs += dur
            for i in range(tapped, len(units)):
                units[i]["dur"] = 0
            draft_end = b0 + prev_cs * 10
            self._draft_start = b0
            self._draft_end = draft_end
            self.draft_units = copy.deepcopy(units)
            self._sync_split_bar(self.draft_units, update_committed=False)
            self._syncing = True
            self.start_edit.setText(format_time(b0))
            self.end_edit.setText(format_time(draft_end))
            self.duration_label.setText(
                f"时长 {(draft_end - b0) / 1000:.2f}s")
            self._syncing = False
            self._refresh_k_text(self.draft_units)
            self.wave.set_playhead(pos)
            self._update_wave_view()
            self._refresh_preview()
        if len(self.tap_bounds) >= self.tap_needed:
            self._finalize_tap()
        else:
            self.status_hint.setText(
                f"逐音打点 {len(self.tap_bounds)}/{self.tap_needed}："
                "Ctrl+空格 或点击波形记录（Esc 取消）")

    def _finalize_tap(self) -> None:
        line = self.current_line()
        units = copy.deepcopy(self.tap_units)
        if not line or not units:
            return
        self._snapshot()
        bounds = self.tap_bounds[:self.tap_needed]
        b0 = bounds[0]
        prev_cs = 0
        for i in range(len(units)):
            cur_cs = round((bounds[i + 1] - b0) / 10.0)
            dur = max(1, cur_cs - prev_cs)
            units[i]["dur"] = dur
            prev_cs += dur
        line["units"] = units
        line["start"] = b0
        line["end"] = b0 + prev_cs * 10
        alignment.refresh_plain(line)
        self.tapping = False
        self.tap_bounds = []
        self._stop(reset_ui=False)
        self._sync_row(self.line_index)
        self._select_line(self.line_index)
        self.status_hint.setText(
            f"打点完成：{len(units)} 音，时长 {(line['end'] - line['start']) / 1000:.2f}s")
        self._emit_autosave()
        self.notified.emit("逐音打点完成")

    # ------------------------------------------------------------------ 保存/导航
    def _emit_autosave(self) -> None:
        if not self.artifact or not self.project:
            return
        try:
            self.artifact["ass"] = alignment.write_ass(self.project, self.artifact)
        except Exception:  # noqa: BLE001
            pass
        self.artifact["created"] = time.time()
        payload = {"artifact": copy.deepcopy(self.artifact)}
        anchors = self.manual_anchor_times()
        if anchors:
            payload["manual_anchors"] = anchors
        self.autosaveRequested.emit(payload)

    def _on_next(self) -> None:
        self._flush_pending_text_edit()
        self._commit(manual=True)
        self.nextRequested.emit()
