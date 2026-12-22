"""歌词编辑页：顶部标签页，每页包含原词、翻译、合成三个框。

命名约定：<模块>.<角色>，例如 LyricEditorPage.OriginalEditor。
第一页的「原词」是管线输入；其余页如对唱、和声、自定义只做编辑辅助。
"""
from __future__ import annotations

import re

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor, QTextFormat
from PySide6.QtWidgets import (
    QApplication, QDialog, QFileDialog, QFrame, QGridLayout, QHBoxLayout,
    QLabel, QLineEdit, QMenu, QPlainTextEdit, QSizePolicy, QStackedWidget,
    QTabBar, QTextEdit, QVBoxLayout, QWidget,
)

from core import lyric_search

from . import dialogs
from .lyric_search_dialog import LyricSearchPanel
from .theme import C
from .widgets import Card, Chip, EditorFrame, PillButton, Segmented, button

TS_RE = re.compile(r"^\[(\d{1,2}):(\d{2})(?:[.:](\d{2,3}))?\]")
HEADER_RE = re.compile(r"^\[(ti|ar|al|by|offset|length|re|ve)\s*:", re.I)
CREDIT_RE = re.compile(r"^\s*(作词|作詞|作曲|编曲|編曲|混音|母带|母帶|"
                       r"lyrics?|composer|arranger|mixed\s*by)\s*[:：]", re.I)


def _is_header(line: str) -> bool:
    s = line.strip()
    return bool(HEADER_RE.match(s) or (TS_RE.match(s) and " - " in s) or CREDIT_RE.match(s))


def _content(text: str) -> list[str]:
    return [l.strip() for l in text.split("\n") if l.strip() and not _is_header(l)]


def combine_basic(original: str, translated: str) -> str:
    a, b = _content(original), _content(translated)
    out = []
    for i in range(max(len(a), len(b))):
        if i < len(a):
            out.append(a[i])
        if i < len(b):
            out.append(b[i])
    return "\n".join(out)


def split_basic(combined: str) -> tuple[str, str]:
    orig, trans = [], []
    for i, line in enumerate(_content(combined)):
        (orig if i % 2 == 0 else trans).append(line)
    return "\n".join(orig), "\n".join(trans)


def clear_timestamps(text: str) -> str:
    out = []
    for line in text.split("\n"):
        s = line.strip()
        m = TS_RE.match(s)
        out.append(s[m.end():].strip() if m else s)
    return "\n".join(out)


def count_timestamps(text: str) -> int:
    return sum(1 for l in text.split("\n") if TS_RE.match(l.strip()))


def has_timestamps(text: str) -> bool:
    return any(TS_RE.match(l.strip()) for l in text.split("\n") if l.strip())


def overlay_timestamps(reference: str, target: str) -> str:
    """按内容行把 reference 的时间戳覆盖到 target；空行/头标签不参与配对。"""
    ref_lines = [l for l in reference.split("\n") if l.strip() and not _is_header(l)]
    out = []
    idx = 0
    for line in target.split("\n"):
        s = line.strip()
        if not s or _is_header(s):
            out.append(s)
            continue
        stamp = ""
        if idx < len(ref_lines):
            m = TS_RE.match(ref_lines[idx])
            if m:
                stamp = m.group(0)
        idx += 1
        body = TS_RE.sub("", s).strip()
        out.append(f"{stamp}{body}" if stamp else body)
    return "\n".join(out)


class ImportModeDialog(QDialog):
    """导入文件时询问：单语 → 原词；双语 → 合成。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowFlags(Qt.Dialog | Qt.FramelessWindowHint)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setModal(True)
        self.resize(420, 260)
        self.choice: str | None = None

        outer = QVBoxLayout(self)
        outer.setContentsMargins(16, 16, 16, 16)
        card = QFrame()
        card.setObjectName("DialogCard")
        outer.addWidget(card)
        lay = QVBoxLayout(card)
        lay.setContentsMargins(22, 18, 22, 18)
        lay.setSpacing(12)

        t = QLabel("导入方式")
        t.setObjectName("DialogTitle")
        h = QLabel("单语歌词进「原词」，双语歌词进「合成」。")
        h.setObjectName("DialogHint")
        h.setWordWrap(True)
        lay.addWidget(t)
        lay.addWidget(h)

        row = QHBoxLayout()
        row.setSpacing(8)
        single = button("单语 → 原词", "Secondary")
        dual = button("双语 → 合成", "Primary")
        single.clicked.connect(lambda: self._pick("single"))
        dual.clicked.connect(lambda: self._pick("dual"))
        row.addWidget(single)
        row.addWidget(dual)
        lay.addLayout(row)
        lay.addStretch(1)

        foot = QHBoxLayout()
        foot.addStretch(1)
        cancel = button("取消", "Secondary")
        cancel.clicked.connect(self.reject)
        foot.addWidget(cancel)
        lay.addLayout(foot)
        self._center_on_parent()

    def _pick(self, choice: str) -> None:
        self.choice = choice
        self.accept()

    def _center_on_parent(self) -> None:
        parent = self.parentWidget()
        if parent is not None:
            geo = parent.window().geometry()
            self.move(geo.center().x() - self.width() // 2,
                      geo.center().y() - self.height() // 2)

    def mousePressEvent(self, e):  # noqa: N802
        if e.button() == Qt.LeftButton:
            self._drag = e.globalPosition().toPoint() - self.frameGeometry().topLeft()

    def mouseMoveEvent(self, e):  # noqa: N802
        if hasattr(self, "_drag") and self._drag is not None and e.buttons() & Qt.LeftButton:
            self.move(e.globalPosition().toPoint() - self._drag)

    def mouseReleaseEvent(self, e):  # noqa: N802
        self._drag = None


class ChoiceDialog(QDialog):
    """覆盖方向、清除目标等场景的选项对话框。"""

    def __init__(self, parent, title: str, hint: str, options: list[str]):
        super().__init__(parent)
        self.setWindowFlags(Qt.Dialog | Qt.FramelessWindowHint)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setModal(True)
        self.resize(440, 250)
        self.choice: str | None = None
        self._drag = None

        outer = QVBoxLayout(self)
        outer.setContentsMargins(16, 16, 16, 16)
        card = QFrame()
        card.setObjectName("DialogCard")
        outer.addWidget(card)
        lay = QVBoxLayout(card)
        lay.setContentsMargins(22, 18, 22, 18)
        lay.setSpacing(12)

        head = QHBoxLayout()
        col = QVBoxLayout()
        col.setSpacing(3)
        t = QLabel(title)
        t.setObjectName("DialogTitle")
        h = QLabel(hint)
        h.setObjectName("DialogHint")
        h.setWordWrap(True)
        col.addWidget(t)
        col.addWidget(h)
        head.addLayout(col, 1)
        close = button("✕", "Ghost")
        close.setFixedSize(30, 30)
        close.clicked.connect(self.reject)
        head.addWidget(close, 0, Qt.AlignTop)
        lay.addLayout(head)

        grid = QGridLayout()
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(8)
        for i, opt in enumerate(options):
            btn = button(opt, "Secondary")
            btn.clicked.connect(lambda _=False, o=opt: self._pick(o))
            grid.addWidget(btn, i // 2, i % 2)
        for col_i in range(2):
            grid.setColumnStretch(col_i, 1)
        lay.addLayout(grid)
        lay.addStretch(1)

        foot = QHBoxLayout()
        foot.addStretch(1)
        cancel = button("取消", "Secondary")
        cancel.clicked.connect(self.reject)
        foot.addWidget(cancel)
        lay.addLayout(foot)
        self._center_on_parent()

    def _pick(self, choice: str) -> None:
        self.choice = choice
        self.accept()

    def _center_on_parent(self) -> None:
        parent = self.parentWidget()
        if parent is not None:
            geo = parent.window().geometry()
            self.move(geo.center().x() - self.width() // 2,
                      geo.center().y() - self.height() // 2)

    def mousePressEvent(self, e):  # noqa: N802
        if e.button() == Qt.LeftButton:
            self._drag = e.globalPosition().toPoint() - self.frameGeometry().topLeft()

    def mouseMoveEvent(self, e):  # noqa: N802
        if getattr(self, "_drag", None) is not None and e.buttons() & Qt.LeftButton:
            self.move(e.globalPosition().toPoint() - self._drag)

    def mouseReleaseEvent(self, e):  # noqa: N802
        self._drag = None


class EffectiveLinesDialog(QDialog):
    """列出会进入管线的有效行。"""

    def __init__(self, parent, rows: list[dict]):
        super().__init__(parent)
        self.setWindowFlags(Qt.Dialog | Qt.FramelessWindowHint)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setModal(True)
        self.resize(620, 520)
        self._drag = None

        outer = QVBoxLayout(self)
        outer.setContentsMargins(16, 16, 16, 16)
        card = QFrame()
        card.setObjectName("DialogCard")
        outer.addWidget(card)
        lay = QVBoxLayout(card)
        lay.setContentsMargins(22, 18, 22, 18)
        lay.setSpacing(10)

        head = QHBoxLayout()
        col = QVBoxLayout()
        col.setSpacing(3)
        t = QLabel("有效行")
        t.setObjectName("DialogTitle")
        h = QLabel(f"共 {len(rows)} 行，不含空行、头标签和纯时间戳行")
        h.setObjectName("DialogHint")
        col.addWidget(t)
        col.addWidget(h)
        head.addLayout(col, 1)
        close = button("✕", "Ghost")
        close.setFixedSize(30, 30)
        close.clicked.connect(self.reject)
        head.addWidget(close, 0, Qt.AlignTop)
        lay.addLayout(head)

        view = QPlainTextEdit()
        view.setReadOnly(True)
        view.setObjectName("Mono")
        lines = []
        for i, item in enumerate(rows, 1):
            stamp = ""
            if item.get("t") is not None:
                ms = int(item["t"])
                stamp = f"[{ms // 60000:02d}:{ms % 60000 // 1000:02d}.{ms % 1000 // 10:02d}]"
            lines.append(f"{i:>3}  {stamp:<11}{item.get('text', '')}")
        view.setPlainText("\n".join(lines))
        lay.addWidget(view, 1)

        foot = QHBoxLayout()
        foot.addStretch(1)
        ok = button("确认", "Primary")
        ok.clicked.connect(self.accept)
        foot.addWidget(ok)
        lay.addLayout(foot)
        self._center_on_parent()

    def _center_on_parent(self) -> None:
        parent = self.parentWidget()
        if parent is not None:
            geo = parent.window().geometry()
            self.move(geo.center().x() - self.width() // 2,
                      geo.center().y() - self.height() // 2)

    def mousePressEvent(self, e):  # noqa: N802
        if e.button() == Qt.LeftButton:
            self._drag = e.globalPosition().toPoint() - self.frameGeometry().topLeft()

    def mouseMoveEvent(self, e):  # noqa: N802
        if getattr(self, "_drag", None) is not None and e.buttons() & Qt.LeftButton:
            self.move(e.globalPosition().toPoint() - self._drag)

    def mouseReleaseEvent(self, e):  # noqa: N802
        self._drag = None


class LyricEditorPage(QWidget):
    edited = Signal(str)
    pagesChanged = Signal()
    saveRequested = Signal()
    nextRequested = Signal()
    notified = Signal(str)

    def __init__(self):
        super().__init__()
        self.pages: list[dict] = []
        self.page_index = 0
        self._loading = False
        self._saved_at = ""
        self.view_mode = "detail"
        self._times: dict[str, list[str]] = {}
        self.language_mode = "bilingual"
        self._default_search_query = ""
        self._last_declined_verbatim = ""
        self._reordering_tabs = False

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(12)

        root.addWidget(self._build_toolbar())
        self.content_stack = QStackedWidget()
        self.lyrics_card = self._build_lyrics_card()
        self.online_panel = LyricSearchPanel(show_cancel=False)
        self.online_panel.importRequested.connect(self._apply_online_import)
        self.content_stack.addWidget(self.lyrics_card)
        self.content_stack.addWidget(self.online_panel)
        root.addWidget(self.content_stack, 1)
        root.addWidget(self._build_action_card())

        self.set_pages([{"name": "主词", "original": "", "translation": "", "combined": ""}])
        self.set_stats({}, [])
        self._set_source_mode("在线")
    # ------------------------------------------------------------ 构建
    def _build_toolbar(self) -> Card:
        card = Card()
        row = QHBoxLayout()
        row.setSpacing(8)
        self.source_switch = Segmented(["在线", "本地"], "在线")
        self.source_switch.setFixedHeight(34)
        self.source_switch.setAccessibleName("LyricEditorPage.SourceSwitch")
        self.source_switch.changed.connect(self._set_source_mode)
        row.addWidget(self.source_switch)

        self.local_tools = QWidget()
        tools_lay = QHBoxLayout(self.local_tools)
        tools_lay.setContentsMargins(0, 0, 0, 0)
        tools_lay.setSpacing(8)
        self.import_button = button("导入文件", "Secondary")
        self.combine_button = button("合成", "Secondary")
        self.split_button = button("分解", "Secondary")
        self.overlay_button = button("覆盖时间轴", "Secondary")
        self.clear_button = button("清除时间轴", "Secondary")
        self.convert_button = button("繁简", "Secondary")
        self.convert_button.setToolTip("只转换当前页的翻译")
        for b in (self.import_button, self.combine_button,
                  self.split_button, self.overlay_button, self.clear_button,
                  self.convert_button):
            tools_lay.addWidget(b)

        row.addStretch(1)
        row.addWidget(self.local_tools)
        row.addStretch(1)
        card.v.addLayout(row)
        self.import_button.clicked.connect(self._import)
        self.combine_button.clicked.connect(self._combine)
        self.split_button.clicked.connect(self._split)
        self.overlay_button.clicked.connect(self._overlay)
        self.clear_button.clicked.connect(self._clear_timestamps)
        self.convert_button.clicked.connect(self._convert_text)
        return card

    def _build_lyrics_card(self) -> Card:
        card = Card("歌词")

        self.language_switch = Segmented(["单语", "双语"], "双语")
        self.language_switch.setAccessibleName("LyricEditorPage.LanguageSwitch")
        self.language_switch.changed.connect(self._set_language_mode)
        self.mode_switch = Segmented(["详细", "友好"], "详细")
        self.mode_switch.setAccessibleName("LyricEditorPage.ViewModeSwitch")
        self.mode_switch.changed.connect(self._set_view_mode)
        card.head.addWidget(self.language_switch)
        card.head.addWidget(self.mode_switch)

        track = QFrame()
        track.setObjectName("TabTrack")
        track_lay = QHBoxLayout(track)
        track_lay.setContentsMargins(3, 3, 3, 3)
        track_lay.setSpacing(3)
        self.tabs = QTabBar()
        self.tabs.setObjectName("LyricEditorPage.PageTabs")
        self.tabs.setExpanding(False)
        self.tabs.setMovable(False)
        self.tabs.setDrawBase(False)
        self.tabs.setUsesScrollButtons(False)
        self.tabs.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Fixed)
        self.tabs.setElideMode(Qt.ElideRight)
        self.tabs.currentChanged.connect(self._on_tab_changed)
        track_lay.addWidget(self.tabs, 0, Qt.AlignVCenter)

        track.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Fixed)
        self.tab_track = track
        self.tab_track.setVisible(False)
        card.v.addWidget(track, 0, Qt.AlignHCenter)

        grid = QGridLayout()
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(4)
        self.original_editor, self.original_label, self.original_count, self.original_frame, self.original_header = \
            self._make_box(grid, 0, "原词", "LyricEditorPage.OriginalEditor", "粘贴或导入歌词，一行一句")
        self.translation_editor, self.translation_label, self.translation_count, self.translation_frame, self.translation_header = \
            self._make_box(grid, 1, "翻译", "LyricEditorPage.TranslationEditor", "可选：翻译，按行对应原词")
        self.combined_editor, self.combined_label, self.combined_count, self.combined_frame, self.combined_header = \
            self._make_box(grid, 2, "合成", "LyricEditorPage.CombinedEditor", "点「合成」生成原词与翻译的交叉结果")
        self.lyrics_grid = grid
        for col, weight in enumerate((5, 4, 3)):
            grid.setColumnStretch(col, weight)
        card.v.addLayout(grid)

        self.stats_row = QHBoxLayout()
        self.stats_row.setSpacing(8)
        self.total_chip = Chip("总行 0")
        self.empty_chip = Chip("空行 0")
        self.timestamp_chip = Chip("带时间 0")
        self.verbatim_chip = Chip("逐字 0")
        for chip in (self.total_chip, self.empty_chip, self.timestamp_chip, self.verbatim_chip):
            self.stats_row.addWidget(chip)
        self.stats_row.addStretch(1)
        card.v.addLayout(self.stats_row)

        self.original_editor.textChanged.connect(self._on_text_changed)
        self.translation_editor.textChanged.connect(self._on_text_changed)
        self.combined_editor.textChanged.connect(self._on_text_changed)
        return card

    def _make_box(self, grid: QGridLayout, col: int, name: str,
                  object_name: str, placeholder: str):
        header = QWidget()
        head = QHBoxLayout(header)
        head.setContentsMargins(0, 0, 0, 0)
        head.setSpacing(6)
        label = QLabel(name)
        label.setStyleSheet("font-size:12.5px; font-weight:600; color:#2A2F3A;")
        count = QLabel("0 行")
        count.setStyleSheet(f"color:{C['faint']}; font-size:11px;")
        head.addWidget(label)
        head.addStretch(1)
        head.addWidget(count)
        grid.addWidget(header, 0, col)
        frame = EditorFrame(placeholder)
        frame.setMinimumHeight(180)
        frame.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        editor = frame.editor
        editor.setObjectName(object_name)
        grid.addWidget(frame, 1, col)
        return editor, label, count, frame, header

    def _build_action_card(self) -> Card:
        card = Card()
        row = QHBoxLayout()
        row.setSpacing(8)
        self.summary_label = QLabel("已保存 —")
        self.summary_label.setStyleSheet(f"color:{C['sub']}; font-size:12px;")
        row.addWidget(self.summary_label)
        row.addStretch(1)
        self.query_button = button("查询有效行", "Secondary")
        self.next_button = button("下一步：注音", "Primary")
        row.addWidget(self.query_button)
        row.addWidget(self.next_button)
        card.v.addLayout(row)
        self.query_button.clicked.connect(self._show_effective_lines)
        self.next_button.clicked.connect(self.nextRequested.emit)
        return card

    # ------------------------------------------------------------ 页
    def _on_tab_changed(self, index: int) -> None:
        if index < 0 or index >= len(self.pages):
            return
        self.page_index = index
        self._load_page(index)

    def _load_page(self, index: int) -> None:
        page = self.pages[index]
        self._loading = True
        for editor, key in ((self.original_editor, "original"),
                            (self.translation_editor, "translation"),
                            (self.combined_editor, "combined")):
            editor.blockSignals(True)
            editor.setPlainText(page.get(key) or "")
            editor.blockSignals(False)
        self._loading = False
        if self.view_mode == "friendly":
            self._apply_friendly()
        self._update_counts()
        self._refresh_verbatim_highlights()

    def _boxes(self):
        return (("original", self.original_editor, self.original_frame),
                ("translation", self.translation_editor, self.translation_frame),
                ("combined", self.combined_editor, self.combined_frame))

    @staticmethod
    def _split_times(text: str) -> tuple[list[str], list[str]]:
        times: list[str] = []
        bodies: list[str] = []
        for line in text.split("\n"):
            stripped = line.strip()
            match = TS_RE.match(stripped)
            if match:
                times.append(match.group(0))
                bodies.append(TS_RE.sub("", stripped).strip())
            else:
                times.append("")
                bodies.append(stripped)
        return times, bodies

    @staticmethod
    def _compose(times: list[str], bodies: list[str]) -> str:
        out = []
        for i, body in enumerate(bodies):
            stamp = times[i] if i < len(times) else ""
            out.append(f"{stamp}{body}" if stamp else body)
        return "\n".join(out)

    def set_language_mode(self, mode: str) -> None:
        key = "单语" if mode in ("single", "单语") else "双语"
        for btn in self.language_switch.group.buttons():
            btn.setChecked(btn.text() == key)
        self._apply_language(key, emit=False)

    def _set_language_mode(self, mode: str) -> None:
        self._apply_language(mode, emit=True)

    def _apply_language(self, mode: str, emit: bool = True) -> None:
        single = mode.startswith("单")
        self.language_mode = "single" if single else "bilingual"
        for widget in (self.translation_header, self.translation_frame,
                       self.combined_header, self.combined_frame):
            widget.setVisible(not single)
        for btn in (self.combine_button, self.split_button,
                    self.overlay_button, self.clear_button, self.convert_button):
            btn.setVisible(not single)
        for i in range(3):
            weights = (1, 0, 0) if single else (1, 1, 1)
            self.lyrics_grid.setColumnStretch(i, weights[i])
        if emit:
            self.pagesChanged.emit()

    def _set_view_mode(self, mode: str) -> None:
        target = "friendly" if mode in ("友好", "friendly") else "detail"
        if target == self.view_mode:
            return
        if target == "friendly":
            self.view_mode = "friendly"
            self._apply_friendly()
            return
        # 回到详细模式：把时间拼回文本
        self._loading = True
        page = self.pages[self.page_index]
        for key, editor, frame in self._boxes():
            bodies = editor.toPlainText().split("\n")
            composed = self._compose(self._times.get(key, []), bodies)
            page[key] = composed
            editor.blockSignals(True)
            editor.setPlainText(composed)
            editor.blockSignals(False)
            frame.hide_gutter()
        self._loading = False
        self.view_mode = "detail"
        self._update_counts()
        self.pagesChanged.emit()

    @staticmethod
    def _gutter_lines(times: list[str], dedupe: bool = False) -> list[str]:
        out = [t.strip("[]") if t else "" for t in times]
        if dedupe:
            for i in range(1, len(out)):
                if out[i] and out[i] == out[i - 1]:
                    out[i] = ""
        return out

    def _apply_friendly(self) -> None:
        page = self.pages[self.page_index]
        self._times = {}
        for key, editor, frame in self._boxes():
            times, bodies = self._split_times(page.get(key) or "")
            self._times[key] = times
            editor.blockSignals(True)
            editor.setPlainText("\n".join(bodies))
            editor.blockSignals(False)
            frame.show_gutter(self._gutter_lines(times, dedupe=(key == "combined")))
        self._update_counts()

    def _field_text(self, key: str) -> str:
        return self.pages[self.page_index].get(key) or ""

    def _set_field(self, key: str, text: str) -> None:
        page = self.pages[self.page_index]
        page[key] = text
        editor = {"original": self.original_editor,
                  "translation": self.translation_editor,
                  "combined": self.combined_editor}[key]
        frame = {"original": self.original_frame,
                 "translation": self.translation_frame,
                 "combined": self.combined_frame}[key]
        editor.blockSignals(True)
        if self.view_mode == "friendly":
            times, bodies = self._split_times(text)
            self._times[key] = times
            editor.setPlainText("\n".join(bodies))
            frame.show_gutter(self._gutter_lines(times, dedupe=(key == "combined")))
        else:
            editor.setPlainText(text)
        editor.blockSignals(False)
        self._update_counts()
        if key == "original":
            self._refresh_verbatim_highlights()
        self.pagesChanged.emit()
        if key == "original":
            self.edited.emit(self.text())

    def _refresh_verbatim_highlights(self) -> None:
        if not (0 <= self.page_index < len(self.pages)):
            return
        page = self.pages[self.page_index]
        vlines = list(page.get("verbatim") or [])
        if hasattr(self, "verbatim_chip"):
            self.verbatim_chip.setText(f"逐字 {len(vlines)} 行" if vlines else "逐字 0")
            self.verbatim_chip.setProperty("variant", "strong" if vlines else "")
            st = self.verbatim_chip.style()
            if st is not None:
                st.unpolish(self.verbatim_chip)
                st.polish(self.verbatim_chip)
            self.verbatim_chip.update()

        if not vlines:
            self.original_editor.setExtraSelections([])
            return

        v_plains = {
            re.sub(r"\s+", "", str(v.get("plain") or ""))
            for v in vlines if v.get("plain")
        }
        v_indices = {int(v["line_index"]) for v in vlines if "line_index" in v}
        selections: list[QTextEdit.ExtraSelection] = []
        block = self.original_editor.document().begin()
        idx = 0
        while block.isValid():
            clean = TS_RE.sub("", block.text()).strip()
            norm = re.sub(r"\s+", "", clean)
            if norm and (norm in v_plains or idx in v_indices):
                sel = QTextEdit.ExtraSelection()
                sel.format.setBackground(QColor("#E8F2FF"))
                sel.format.setProperty(QTextFormat.FullWidthSelection, True)
                cur = self.original_editor.textCursor()
                cur.setPosition(block.position())
                sel.cursor = cur
                selections.append(sel)
            block = block.next()
            idx += 1
        self.original_editor.setExtraSelections(selections)

    def _on_text_changed(self) -> None:
        if self._loading or not (0 <= self.page_index < len(self.pages)):
            return
        sender = self.sender()
        page = self.pages[self.page_index]
        if self.view_mode == "friendly":
            for key, editor, _frame in self._boxes():
                bodies = editor.toPlainText().split("\n")
                page[key] = self._compose(self._times.get(key, []), bodies)
        else:
            page["original"] = self.original_editor.toPlainText()
            page["translation"] = self.translation_editor.toPlainText()
            page["combined"] = self.combined_editor.toPlainText()

        # 只在原词框识别逐字歌词，翻译框不识别
        if sender is self.original_editor:
            check_text = page["original"] if self.view_mode == "friendly" else self.original_editor.toPlainText()
            n_verb = lyric_search.count_verbatim_lines(check_text)
            if n_verb > 0 and check_text != self._last_declined_verbatim:
                if dialogs.ask_confirm(
                    self,
                    "检测到逐字歌词",
                    f"在原词中检测到 {n_verb} 行逐字歌词，支持混合格式逐行识别。\n"
                    "是否自动提取逐字时间轴并转换为标准 LRC 显示？\n"
                    "转换后逐字句将以浅蓝底色标出。",
                    ok_text="转换并保留逐字轴",
                    cancel_text="保持原样",
                ):
                    converted, vlines = lyric_search.parse_mixed_verbatim(
                        check_text, keep_timestamps=True)
                    if vlines:
                        page["verbatim"] = vlines
                    else:
                        page.pop("verbatim", None)
                    self._last_declined_verbatim = ""
                    self._set_field("original", converted)
                    self.notified.emit(f"已转换 {len(vlines)} 行逐字歌词并保留逐字轴")
                    return
                self._last_declined_verbatim = check_text

        self._update_counts()
        self._refresh_verbatim_highlights()
        self.pagesChanged.emit()
        if self.page_index == 0:
            self.edited.emit(self.text())

    def _update_counts(self) -> None:
        for editor, label in ((self.original_editor, self.original_count),
                              (self.translation_editor, self.translation_count),
                              (self.combined_editor, self.combined_count)):
            n = len([l for l in editor.toPlainText().split("\n") if l.strip()])
            label.setText(f"{n} 行")

    def _sync_tab_track_visibility(self) -> None:
        """只有分组页超过 1 个时（如 ④/⑤ 已快速分组或旧多页工程）才显示切换标签栏。"""
        if hasattr(self, "tab_track"):
            self.tab_track.setVisible(len(self.pages) > 1)

    def add_page(self, name: str, original: str = "",
                 translation: str = "", combined: str = "") -> None:
        self.pages.append({"name": name, "original": original,
                           "translation": translation, "combined": combined})
        self.tabs.blockSignals(True)
        self.tabs.addTab(name)
        self.tabs.blockSignals(False)
        index = len(self.pages) - 1
        self.tabs.setCurrentIndex(index)
        self.page_index = index
        self._load_page(index)
        self._sync_tab_track_visibility()
        self.pagesChanged.emit()

    # ------------------------------------------------------------ 数据
    def text(self) -> str:
        return self.pages[0].get("original", "") if self.pages else ""

    def set_text(self, text: str) -> None:
        if not self.pages:
            self.add_page("主词")
        if self.page_index == 0:
            self._set_field("original", text)
        else:
            self.pages[0]["original"] = text

    def pages_data(self) -> list[dict]:
        out: list[dict] = []
        for p in self.pages:
            rec: dict = {
                "name": p.get("name") or "主词",
                "original": p.get("original") or "",
                "translation": p.get("translation") or "",
                "combined": p.get("combined") or "",
            }
            if p.get("verbatim"):
                rec["verbatim"] = list(p["verbatim"])
            out.append(rec)
        return out

    def set_pages(self, pages: list[dict]) -> None:
        self.pages = []
        self.tabs.blockSignals(True)
        while self.tabs.count():
            self.tabs.removeTab(0)
        self.tabs.blockSignals(False)
        for page in pages or []:
            rec: dict = {
                "name": page.get("name") or "主词",
                "original": page.get("original") or page.get("text") or "",
                "translation": page.get("translation") or "",
                "combined": page.get("combined") or "",
            }
            if page.get("verbatim"):
                rec["verbatim"] = list(page["verbatim"])
            self.pages.append(rec)
        if not self.pages:
            self.pages = [{"name": "主词", "original": "",
                           "translation": "", "combined": ""}]
        # 第一页固定叫「主词」，且不可删除 / 重命名
        self.pages[0]["name"] = "主词"
        self.tabs.blockSignals(True)
        for page in self.pages:
            self.tabs.addTab(page["name"])
        self.tabs.blockSignals(False)
        self.page_index = 0
        self.tabs.setCurrentIndex(0)
        self._load_page(0)
        self._sync_tab_track_visibility()

    def set_stats(self, stats: dict, issues: list | None = None) -> None:
        self.total_chip.setText(f"总行 {stats.get('total', 0)}")
        self.empty_chip.setText(f"空行 {stats.get('empty', 0)}")
        self.timestamp_chip.setText(f"带时间 {stats.get('with_time', 0)}")
        self._effective = stats.get("effective", 0)
        self._errors = sum(1 for i in (issues or []) if i.get("level") == "error")
        self._refresh_summary()

    def set_saved(self, stamp: str) -> None:
        self._saved_at = stamp
        self._refresh_summary()

    def _refresh_summary(self) -> None:
        if hasattr(self, "summary_label"):
            saved = f"已保存 {self._saved_at}" if self._saved_at else "已保存 —"
            self.summary_label.setText(saved)

    # ------------------------------------------------------------ 动作
    def _convert_text(self) -> None:
        text = self.pages[self.page_index].get("translation") or ""
        if not text.strip():
            self.notified.emit("当前页没有翻译")
            return
        dialog = ChoiceDialog(self, "繁简转换", "只转换当前页的翻译。",
                              ["简体 → 繁体", "繁体 → 简体"])
        if not dialog.exec() or not dialog.choice:
            return
        from core.convert import to_simplified, to_traditional
        convert = to_traditional if dialog.choice.startswith("简") else to_simplified
        self._set_field("translation", convert(text))
        self.notified.emit("翻译已转换为繁体" if dialog.choice.startswith("简") else "翻译已转换为简体")

    def _show_effective_lines(self) -> None:
        from core.pipeline import effective_lines
        rows = effective_lines(self.text())
        EffectiveLinesDialog(self, rows).exec()

    def set_search_hint(self, title: str, artist: str = "") -> None:
        parts = [str(title or "").strip(), str(artist or "").strip()]
        self._default_search_query = " ".join(p for p in parts if p)
        self.online_panel.set_query(self._default_search_query, auto_search=False)
        has_lyrics = any(str(p.get("original") or "").strip() for p in self.pages)
        target = "本地" if has_lyrics else "在线"
        self.source_switch.set_current(target)
        self._set_source_mode(target)

    def on_settings_updated(self) -> None:
        self.online_panel.reload_settings()

    def _set_source_mode(self, mode: str) -> None:
        online = mode == "在线"
        self.content_stack.setCurrentIndex(1 if online else 0)
        self.local_tools.setVisible(not online)
        if online and not self.online_panel.query_edit.text().strip() and self._default_search_query:
            self.online_panel.set_query(self._default_search_query, auto_search=False)

    def _apply_online_import(self, mode: str, orig: str, trans: str,
                             suggested: str, verbatim: list) -> None:
        from core import settings

        self._set_field("original", orig)
        v_list = list(verbatim or [])
        if v_list:
            self.pages[self.page_index]["verbatim"] = v_list
        else:
            self.pages[self.page_index].pop("verbatim", None)
        self._refresh_verbatim_highlights()

        cfg = settings.load_lyric_search()
        if trans.strip():
            self._set_field("translation", trans)
            if cfg.get("auto_bilingual", True):
                self.set_language_mode("bilingual")
                self._set_field("combined", combine_basic(orig, trans))
        else:
            self._set_field("translation", "")
            if self.language_mode == "bilingual":
                self._set_field("combined", "")

        self.pagesChanged.emit()
        self.source_switch.set_current("本地")
        self._set_source_mode("本地")
        self.notified.emit("已写入逐字歌词" if v_list else "已写入原词与翻译")

    def closeEvent(self, event) -> None:  # noqa: N802
        self.online_panel.shutdown()
        super().closeEvent(event)

    def _import(self) -> None:
        from pathlib import Path
        path, _ = QFileDialog.getOpenFileName(
            self, "导入歌词", "", "歌词文件 (*.lrc *.txt);;所有文件 (*)")
        if not path:
            return
        try:
            text = Path(path).read_text(encoding="utf-8", errors="replace")
        except OSError:
            return
        dialog = ImportModeDialog(self)
        if not dialog.exec() or not dialog.choice:
            return
        if dialog.choice == "dual":
            self._set_field("combined", text)
        else:
            self._set_field("original", text)

    def _combine(self) -> None:
        text = combine_basic(self._field_text("original"),
                             self._field_text("translation"))
        self._set_field("combined", text)

    def _split(self) -> None:
        original, translation = split_basic(self._field_text("combined"))
        self._set_field("original", original)
        self._set_field("translation", translation)

    def _overlay(self) -> None:
        dialog = ChoiceDialog(self, "覆盖时间轴",
                              "把时间戳从一栏覆盖到另一栏。",
                              ["原词 → 翻译", "翻译 → 原词"])
        if dialog.exec() and dialog.choice:
            self._do_overlay(dialog.choice)

    def _do_overlay(self, direction: str) -> None:
        if direction.startswith("原词"):
            src_key, dst_key = "original", "translation"
        else:
            src_key, dst_key = "translation", "original"
        source = self._field_text(src_key)
        if not has_timestamps(source):
            self.notified.emit("来源那一栏没有时间戳")
            return
        lines = self._field_text(dst_key).split("\n")
        lines = overlay_timestamps(source, "\n".join(lines)).split("\n")
        self._set_field(dst_key, "\n".join(lines))
        self.notified.emit(f"已覆盖到{'翻译' if dst_key == 'translation' else '原词'}")

    def _clear_timestamps(self) -> None:
        dialog = ChoiceDialog(self, "清除时间轴", "选择要清除的栏。",
                              ["原词", "翻译", "合成", "全部"])
        if dialog.exec() and dialog.choice:
            self._do_clear(dialog.choice)

    def _do_clear(self, choice: str) -> None:
        keys = {"原词": ["original"], "翻译": ["translation"],
                "合成": ["combined"], "全部": ["original", "translation", "combined"]}[choice]

        removed = 0
        for key in keys:
            lines = (self.pages[self.page_index].get(key) or "").split("\n")
            for i, line in enumerate(lines):
                stripped = TS_RE.sub("", line.strip()).strip()
                if stripped != line.strip():
                    removed += 1
                lines[i] = stripped
            self._set_field(key, "\n".join(lines))
        self.notified.emit(f"已清除 {removed} 处时间戳" if removed else "这些行没有时间戳")
