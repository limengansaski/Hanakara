"""② 注音页面：按①的标签页逐页注音，本地词表 / 在线 API 两种模式。"""
from __future__ import annotations

import re
import time
import urllib.request

from PySide6.QtCore import (
    QPointF, QRectF, QRegularExpression, Qt, QThread, QTimer, Signal,
)
from PySide6.QtGui import (
    QColor, QFont, QFontMetrics, QPainter, QPen, QSyntaxHighlighter,
    QTextCharFormat,
)
from PySide6.QtWidgets import (
    QApplication, QFileDialog, QFrame, QGridLayout, QHBoxLayout, QLabel,
    QLineEdit, QPlainTextEdit, QProgressBar, QScrollArea, QSizePolicy,
    QTabBar, QVBoxLayout, QWidget,
)

from core import online, reading, settings, storage
from .theme import C
from .widgets import Card, EditorFrame, Segmented, button

JMDICT_URL = "https://www.edrdg.org/pub/Nihongo/JMdict_e.gz"
TS_RE = re.compile(r"^\[\d{1,3}:\d{2}(?:[.:]\d{2,3})?\]")
# 预渲染整段对齐方式：设置值 → 界面文字
PREVIEW_ALIGNS = (("left", "居左"), ("center", "居中"), ("right", "居右"))

_DETACHED_WORKERS: list[QThread] = []


def _forget_worker(worker: QThread) -> None:
    if worker in _DETACHED_WORKERS:
        _DETACHED_WORKERS.remove(worker)
    worker.deleteLater()


class DictDownloadJob(QThread):
    progressed = Signal(int, str)
    done = Signal(int)
    failed = Signal(str)

    def __init__(self, url: str = JMDICT_URL):
        super().__init__()
        self.url = url
        self._cancel = False

    def cancel(self) -> None:
        self._cancel = True

    def run(self) -> None:
        tmp = storage.DATA / "JMdict_e.gz.part"
        try:
            tmp.parent.mkdir(parents=True, exist_ok=True)
            request = urllib.request.Request(
                self.url, headers={"User-Agent": "karaoke-workbench/1.0"})
            with urllib.request.urlopen(request, timeout=60) as resp, \
                    open(tmp, "wb") as fh:
                total = int(resp.headers.get("Content-Length") or 0)
                got = 0
                while not self._cancel:
                    chunk = resp.read(256 * 1024)
                    if not chunk:
                        break
                    fh.write(chunk)
                    got += len(chunk)
                    if total:
                        pct = min(75, int(got * 75 / total))
                        self.progressed.emit(
                            pct, f"下载 {got // 1048576}MB / {total // 1048576}MB")
            if self._cancel:
                tmp.unlink(missing_ok=True)
                self.failed.emit("已取消")
                return
            self.progressed.emit(80, "解析词典…")
            count = reading.build_full_from_jmdict(
                tmp, progress=lambda c: self.progressed.emit(85, f"解析 {c} 词"))
            tmp.unlink(missing_ok=True)
            self.done.emit(count)
        except Exception as exc:  # noqa: BLE001
            tmp.unlink(missing_ok=True)
            self.failed.emit(str(exc))


class OnlineJob(QThread):
    done = Signal(object)
    failed = Signal(str)

    def __init__(self, text: str, reference: str, base_url: str,
                 model: str, api_key: str):
        super().__init__()
        self.text = text
        self.reference = reference
        self.base_url = base_url
        self.model = model
        self.api_key = api_key

    def run(self) -> None:
        try:
            result = online.annotate_online(
                self.text, self.reference, self.base_url, self.model,
                self.api_key)
            self.done.emit(result)
        except Exception as exc:  # noqa: BLE001
            self.failed.emit(str(exc))


def split_timestamps(text: str) -> tuple[list[str], list[str]]:
    """把带时间戳的注音结果拆成 时间列 与 正文列。"""
    times: list[str] = []
    bodies: list[str] = []
    for line in text.split("\n"):
        match = TS_RE.match(line)
        if match:
            times.append(match.group(0)[1:-1])
            bodies.append(line[match.end():])
        else:
            times.append("")
            bodies.append(line)
    return times, bodies


class AnnotationHighlighter(QSyntaxHighlighter):
    """给注音结果里的 {汉字|かな} 加底色，时间戳压灰。"""

    def __init__(self, document):
        super().__init__(document)
        self._ruby_re = QRegularExpression(r"\{[^{}\n]+\|[^{}\n]+\}")
        self._ts_re = QRegularExpression(r"^\[\d{1,3}:\d{2}(?:[.:]\d{2,3})?\]")
        self._ruby_fmt = QTextCharFormat()
        self._ruby_fmt.setBackground(QColor("#E4EEFF"))
        self._ruby_fmt.setForeground(QColor("#2F6FE0"))
        self._ts_fmt = QTextCharFormat()
        self._ts_fmt.setForeground(QColor("#A0A6B1"))
        self._warn_fmt = QTextCharFormat()
        self._warn_fmt.setBackground(QColor("#FFE58F"))
        self._warning_lines: set[int] = set()

    def set_warning_lines(self, lines) -> None:
        new = {int(n) for n in lines if int(n) >= 0}
        if new == self._warning_lines:
            return
        self._warning_lines = new
        self.rehighlight()

    def highlightBlock(self, text: str) -> None:  # noqa: N802
        match = self._ts_re.match(text)
        if match.hasMatch():
            self.setFormat(0, match.capturedLength(), self._ts_fmt)
        it = self._ruby_re.globalMatch(text)
        while it.hasNext():
            match = it.next()
            self.setFormat(match.capturedStart(), match.capturedLength(),
                           self._ruby_fmt)
        if self.currentBlock().blockNumber() in self._warning_lines:
            self.setFormat(0, len(text), self._warn_fmt)


class RubyInlineEdit(QLineEdit):
    cancelled = Signal()

    def keyPressEvent(self, event):  # noqa: N802
        if event.key() == Qt.Key_Escape:
            self.cancelled.emit()
            event.accept()
            return
        super().keyPressEvent(event)


class RubyPreview(QWidget):
    """预渲染：把 {主体|注音} 画成上方振假名，点击注音可原位修改。"""

    rubyEdited = Signal(int, int, str, str)  # line, ruby index, base, new reading
    _RUBY_RE = re.compile(r"\{([^{}|\n]+)\|([^{}|\n]+)\}")

    def __init__(self):
        super().__init__()
        self._lines: list[dict] = []
        self._placements: list[dict] = []
        self._draws: list[dict] = []
        self._hover = -1
        self._editing = False
        self._edit_line = -1
        self._edit_ruby = -1
        self._edit_base = ""
        self._content_height = 240
        self._align = "left"
        try:
            self._furigana_offset = int(
                settings.load_template_defaults().get("furigana_offset", 18))
        except Exception:  # noqa: BLE001
            self._furigana_offset = 18
        self.body_font = QFont(self.font())
        self.body_font.setPointSizeF(12.5)
        self.ruby_font = QFont(self.font())
        self.ruby_font.setPointSizeF(7.0)
        self.setMouseTracking(True)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Minimum)
        self._editor = RubyInlineEdit(self)
        self._editor.setStyleSheet(
            "QLineEdit { background:#FFFFFF; border:1px solid #3482FF;"
            " border-radius:7px; padding:1px 4px; color:#1E2430;"
            " font-size:9.5pt; }")
        self._editor.hide()
        self._editor.returnPressed.connect(self._commit_edit)
        self._editor.editingFinished.connect(self._commit_edit)
        self._editor.cancelled.connect(self._cancel_edit)

    # ---------------------------------------------------------------- 解析
    def set_source(self, text: str) -> None:
        self._cancel_edit()
        lines = []
        for raw in (text or "").split("\n"):
            match = TS_RE.match(raw)
            ts = match.group(0) if match else ""
            body = raw[match.end():] if match else raw
            tokens: list[dict] = []
            ruby_index = 0
            pos = 0
            for m in self._RUBY_RE.finditer(body):
                if m.start() > pos:
                    tokens.append({"kind": "text", "text": body[pos:m.start()]})
                tokens.append({"kind": "ruby", "base": m.group(1),
                               "reading": m.group(2), "index": ruby_index})
                ruby_index += 1
                pos = m.end()
            if pos < len(body):
                tokens.append({"kind": "text", "text": body[pos:]})
            lines.append({"raw": raw, "ts": ts, "tokens": tokens})
        self._lines = lines
        self._layout()
        self.update()

    # ---------------------------------------------------------------- 对齐
    def set_alignment(self, mode: str) -> None:
        """设置整段对齐：left / center / right。"""
        mode = mode if mode in ("left", "center", "right") else "left"
        if mode == self._align:
            return
        self._align = mode
        self._layout()
        self.update()

    def _ruby_gap(self) -> float:
        body_h = max(16, QFontMetrics(self.body_font).height())
        ruby_h = max(11, QFontMetrics(self.ruby_font).height())
        return settings.furigana_gap_px(body_h, ruby_h, self._furigana_offset)

    def set_furigana_offset(self, offset: int) -> None:
        offset = max(-30, min(40, int(offset)))
        if offset == self._furigana_offset:
            return
        self._furigana_offset = offset
        self._layout()
        self.update()

    # ---------------------------------------------------------------- 布局
    def _layout(self) -> None:
        self._placements = []
        self._draws = []
        if not self._lines:
            self._content_height = 120
            if self.minimumHeight() != 120:
                self.setMinimumHeight(120)
            return
        body_fm = QFontMetrics(self.body_font)
        ruby_fm = QFontMetrics(self.ruby_font)
        body_h = max(16, body_fm.height())
        ruby_h = max(11, ruby_fm.height())
        gap = self._ruby_gap()
        line_gap = 14
        left = 14.0
        right = max(left + 120, self.width() - 18.0)
        avail = right - left
        row_h = max(float(body_h), ruby_h + gap + body_h)

        # 第一遍：按宽度折行，把每个可视行收集成一组排版单元
        rows: list[list[dict]] = []
        items: list[dict] = []
        used = 0.0

        def flush() -> None:
            nonlocal items, used
            if items:
                rows.append(items)
            items = []
            used = 0.0

        for line_index, line in enumerate(self._lines):
            if not line["tokens"]:
                flush()
                rows.append([])
                continue
            for token in line["tokens"]:
                if token["kind"] == "text":
                    for ch in token["text"]:
                        w = body_fm.horizontalAdvance(ch)
                        if used + w > avail and items:
                            flush()
                        items.append({"kind": "text", "text": ch, "w": w})
                        used += w
                else:
                    base = token["base"]
                    reading = token["reading"]
                    base_w = body_fm.horizontalAdvance(base)
                    ruby_w = ruby_fm.horizontalAdvance(reading)
                    block_w = max(base_w, ruby_w) + 4.0
                    if used + block_w > avail and items:
                        flush()
                    items.append({
                        "kind": "ruby", "line": line_index, "ruby": token["index"],
                        "base": base, "reading": reading, "w": block_w,
                        "ruby_w": ruby_w, "base_w": base_w,
                    })
                    used += block_w
            flush()

        # 第二遍：按对齐方式把每个可视行放到对应水平位置
        y = 14.0
        for row in rows:
            if not row:
                y += body_h + line_gap
                continue
            total = sum(item["w"] for item in row)
            if self._align == "center":
                x = left + max(0.0, (avail - total) / 2.0)
            elif self._align == "right":
                x = left + max(0.0, avail - total)
            else:
                x = left
            for item in row:
                if item["kind"] == "text":
                    baseline = y + ruby_h + gap + body_fm.ascent()
                    self._draws.append({"kind": "text", "text": item["text"],
                                        "x": x, "baseline": baseline})
                    x += item["w"]
                    continue
                block_w = item["w"]
                rect = QRectF(x - 2.0, y - 2.0, block_w + 4.0, row_h + 4.0)
                placement = {
                    "line": item["line"], "ruby": item["ruby"],
                    "base": item["base"], "reading": item["reading"],
                    "rect": rect,
                }
                self._placements.append(placement)
                self._draws.append({
                    "kind": "ruby", "x": x, "y": y,
                    "block_w": block_w, "base": item["base"],
                    "reading": item["reading"],
                    "ruby_w": item["ruby_w"], "base_w": item["base_w"],
                    "placement": placement,
                })
                x += block_w
            y += row_h + line_gap
        self._content_height = int(y + 8)
        if self.minimumHeight() != self._content_height:
            self.setMinimumHeight(self._content_height)

    def resizeEvent(self, event):  # noqa: N802
        super().resizeEvent(event)
        self._layout()
        self.update()

    def sizeHint(self):  # noqa: N802
        from PySide6.QtCore import QSize
        return QSize(560, self._content_height)

    # ---------------------------------------------------------------- 绘制
    def paintEvent(self, _event):  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        body_fm = QFontMetrics(self.body_font)
        ruby_fm = QFontMetrics(self.ruby_font)
        for draw in self._draws:
            if draw["kind"] != "ruby":
                continue
            placement = draw["placement"]
            hovered = self._placements.index(placement) == self._hover
            bg = QColor("#E1ECFF" if hovered else "#EEF4FF")
            p.setPen(Qt.NoPen)
            p.setBrush(bg)
            p.drawRoundedRect(placement["rect"], 7, 7)
            p.setPen(QPen(QColor("#3482FF"), 1.2))
            p.setBrush(Qt.NoBrush)
            y_line = placement["rect"].bottom() - 1.0
            p.drawLine(QPointF(placement["rect"].left() + 4, y_line),
                       QPointF(placement["rect"].right() - 4, y_line))
        for draw in self._draws:
            if draw["kind"] == "text":
                p.setFont(self.body_font)
                p.setPen(QColor("#3A3F4A"))
                p.drawText(QPointF(draw["x"], draw["baseline"]), draw["text"])
                continue
            x = draw["x"]
            y = draw["y"]
            block_w = draw["block_w"]
            # 主体
            p.setFont(self.body_font)
            p.setPen(QColor("#1E2430"))
            base_x = x + (block_w - draw["base_w"]) / 2.0
            body_baseline = y + ruby_fm.height() + self._ruby_gap() + body_fm.ascent()
            p.drawText(QPointF(base_x, body_baseline), draw["base"])
            # 注音
            p.setFont(self.ruby_font)
            p.setPen(QColor("#2F6FE0"))
            ruby_x = x + (block_w - draw["ruby_w"]) / 2.0
            p.drawText(QPointF(ruby_x, y + ruby_fm.ascent()), draw["reading"])
        p.end()

    # ---------------------------------------------------------------- 交互
    def _hit(self, pos) -> int:
        for i, placement in enumerate(self._placements):
            if placement["rect"].adjusted(-2, -2, 2, 2).contains(QPointF(pos)):
                return i
        return -1

    def mouseMoveEvent(self, event):  # noqa: N802
        index = self._hit(event.position())
        if index != self._hover:
            self._hover = index
            self.setCursor(Qt.PointingHandCursor if index >= 0 else Qt.ArrowCursor)
            self.update()
        super().mouseMoveEvent(event)

    def leaveEvent(self, event):  # noqa: N802
        self._hover = -1
        self.setCursor(Qt.ArrowCursor)
        self.update()
        super().leaveEvent(event)

    def mousePressEvent(self, event):  # noqa: N802
        if event.button() == Qt.LeftButton:
            pos = event.position()
            index = self._hit(pos)
            if index >= 0:
                self._begin_edit(index, pos=pos)
                event.accept()
                return
        super().mousePressEvent(event)

    def _begin_edit(self, index: int, pos=None) -> None:
        if self._editing:
            self._commit_edit()
            if pos is not None:
                index = self._hit(pos)
        if not (0 <= index < len(self._placements)):
            return
        placement = self._placements[index]
        self._editing = True
        self._edit_line = placement["line"]
        self._edit_ruby = placement["ruby"]
        self._edit_base = placement["base"]
        self._editor.setText(placement["reading"])
        width = max(140, int(placement["rect"].width()) + 28)
        self._editor.setFixedWidth(width)
        self._editor.setFixedHeight(28)
        rect = placement["rect"]
        x = max(4, min(int(rect.left()), max(4, self.width() - width - 4)))
        y = int(rect.bottom()) + 2
        if y + 28 > self.height():
            y = max(4, int(rect.top()) - 30)
        self._editor.move(x, y)
        self._editor.show()
        self._editor.raise_()
        self._editor.setFocus()
        self._editor.selectAll()

    def _commit_edit(self) -> None:
        if not self._editing:
            return
        self._editing = False
        text = self._editor.text().strip()
        self._editor.hide()
        line = self._edit_line
        ruby = self._edit_ruby
        base = self._edit_base
        self._edit_line = self._edit_ruby = -1
        if text != "" and (line, ruby) != (-1, -1):
            self.rubyEdited.emit(line, ruby, base, text)
        elif text == "" and (line, ruby) != (-1, -1):
            self.rubyEdited.emit(line, ruby, base, "")

    def _cancel_edit(self) -> None:
        self._editing = False
        self._edit_line = self._edit_ruby = -1
        self._editor.hide()


class ReadingPage(QWidget):
    nextRequested = Signal(dict)
    autosaveRequested = Signal(dict)
    notified = Signal(str)

    def __init__(self):
        super().__init__()
        self.project: dict | None = None
        self.pages: list[dict] = [{"name": "主词", "source": "", "result": "",
                                   "warnings": []}]
        self.current = 0
        self.result_mode = "detail"
        self._status = "pending"
        self._config = settings.load()
        self._preview_align = self._config.get("reading_preview_align", "left")
        if self._preview_align not in ("left", "center", "right"):
            self._preview_align = "left"
        self._dict_job: DictDownloadJob | None = None
        self._online_job: OnlineJob | None = None
        self._loading = False

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(12)

        self.tabs = Segmented(["主词"], "主词", size="md")
        self.tabs.setObjectName("ReadingPage.PageTabs")
        self.tabs.indexChanged.connect(self._on_tab_changed)
        root.addWidget(self.tabs, 0, Qt.AlignLeft)

        columns = QHBoxLayout()
        columns.setSpacing(12)
        columns.addWidget(self._build_mode_card(), 4)
        columns.addWidget(self._build_result_card(), 6)
        root.addLayout(columns, 1)

        action = QHBoxLayout()
        action.addStretch(1)
        self.btn_next = button("下一步：自动打轴", "Primary")
        self.btn_next.clicked.connect(self._next)
        action.addWidget(self.btn_next)
        root.addLayout(action)

        self._refresh_dict_label()
        self._load_config_into_fields()

        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.setInterval(700)
        self._save_timer.timeout.connect(self._autosave)
        self.result_view.textChanged.connect(self._schedule_autosave)
        self.reference_edit.textChanged.connect(self._schedule_autosave)

    # ------------------------------------------------------------ 构建
    def _build_mode_card(self) -> Card:
        card = Card("注音方式")
        row = QHBoxLayout()
        self._mode = "online" if self._config.get("reading_mode") == "online" else "local"
        self.mode_seg = Segmented(["本地", "在线"], "在线" if self._mode == "online" else "本地", size="md")
        self.mode_seg.changed.connect(self._on_mode_changed)
        row.addWidget(self.mode_seg)
        row.addStretch(1)
        self.dict_label = QLabel("")
        self.dict_label.setStyleSheet(f"color:{C['sub']}; font-size:11px;")
        row.addWidget(self.dict_label)
        card.v.addLayout(row)

        self.local_panel = self._build_local_panel()
        self.online_panel = self._build_online_panel()
        card.v.addWidget(self.local_panel, 1)
        card.v.addWidget(self.online_panel, 1)
        self.local_panel.setVisible(self._mode == "local")
        self.online_panel.setVisible(self._mode == "online")

        bar = QHBoxLayout()
        bar.setSpacing(10)
        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.progress.setTextVisible(False)
        self.progress.setFixedHeight(8)
        self.msg = QLabel("待运行")
        self.msg.setStyleSheet(f"color:{C['sub']}; font-size:11px;")
        self.msg.setWordWrap(True)
        bar.addWidget(self.progress, 1)
        self.progress_row = QWidget()
        self.progress_row.setLayout(bar)
        self.progress_row.hide()
        card.v.addWidget(self.progress_row)
        card.v.addWidget(self.msg)
        return card

    def _build_local_panel(self) -> QWidget:
        panel = QWidget()
        lay = QVBoxLayout(panel)
        lay.setContentsMargins(0, 4, 0, 0)
        lay.setSpacing(8)
        hint = QLabel("本地用内置词表做最长匹配；多音词/人名/当て字可能不准，可切在线或手改。")
        hint.setWordWrap(True)
        hint.setStyleSheet(f"color:{C['sub']}; font-size:11px;")
        lay.addWidget(hint)
        row = QHBoxLayout()
        row.setSpacing(8)
        self.btn_download = button("下载完整词表", "Secondary")
        self.btn_local = button("本页注音", "Primary")
        self.btn_local_all = button("全部页注音", "Secondary")
        row.addWidget(self.btn_download)
        row.addWidget(self.btn_local)
        row.addWidget(self.btn_local_all)
        row.addStretch(1)
        lay.addLayout(row)
        self.btn_local.clicked.connect(lambda: self._run_local(single=True))
        self.btn_local_all.clicked.connect(lambda: self._run_local(single=False))
        self.btn_download.clicked.connect(self._download_dict)
        lay.addStretch(1)
        return panel

    def _build_online_panel(self) -> QWidget:
        panel = QWidget()
        lay = QVBoxLayout(panel)
        lay.setContentsMargins(0, 4, 0, 0)
        lay.setSpacing(8)
        form = QGridLayout()
        form.setHorizontalSpacing(8)
        form.setVerticalSpacing(6)
        self.base_edit = QLineEdit(self._config.get("api_base", ""))
        self.base_edit.setPlaceholderText("https://api.deepseek.com/v1")
        self.model_edit = QLineEdit(self._config.get("api_model", ""))
        self.model_edit.setPlaceholderText("deepseek-chat")
        self.key_edit = QLineEdit(self._config.get("api_key", ""))
        self.key_edit.setEchoMode(QLineEdit.Password)
        self.key_edit.setPlaceholderText("sk-…，仅保存在本机数据目录")
        for row, (label, widget) in enumerate((
                ("Base URL", self.base_edit), ("模型", self.model_edit),
                ("API Key", self.key_edit))):
            name = QLabel(label)
            name.setObjectName("FieldLabel")
            form.addWidget(name, row, 0)
            form.addWidget(widget, row, 1)
        form.setColumnStretch(1, 1)
        lay.addLayout(form)

        ref_head = QHBoxLayout()
        ref_label = QLabel("参考歌词，可选，仅用于辅助判断")
        ref_label.setObjectName("FieldLabel")
        ref_head.addWidget(ref_label)
        ref_head.addStretch(1)
        self.btn_ref_import = button("导入", "Ghost")
        ref_head.addWidget(self.btn_ref_import)
        lay.addLayout(ref_head)
        self.reference_edit = QPlainTextEdit()
        self.reference_edit.setObjectName("Mono")
        self.reference_edit.setMinimumHeight(110)
        self.reference_edit.setPlaceholderText(
            "已有注音/原文片段，仅帮助模型判断读音；不会被注音或输出。")
        lay.addWidget(self.reference_edit, 1)
        self.btn_ref_import.clicked.connect(self._import_reference)

        row = QHBoxLayout()
        self.btn_online = button("本页注音", "Primary")
        row.addWidget(self.btn_online)
        row.addStretch(1)
        lay.addLayout(row)
        self.btn_online.clicked.connect(self._run_online)
        return panel

    def _build_result_card(self) -> Card:
        card = Card("注音结果")
        self.align_seg = Segmented(
            [label for _, label in PREVIEW_ALIGNS],
            dict(PREVIEW_ALIGNS)[self._preview_align],
            size="sm")
        self.align_seg.changed.connect(self._on_preview_align_changed)
        self.align_seg.hide()
        card.head.addWidget(self.align_seg)
        self.view_seg = Segmented(["详细", "友好", "预渲染"], "详细", size="sm")
        self.view_seg.changed.connect(self._on_view_mode_changed)
        card.head.addWidget(self.view_seg)
        self.result_frame = EditorFrame("注音结果会出现在这里。")
        self.result_frame.setMinimumHeight(240)
        self.result_view = self.result_frame.editor
        self.result_view.textChanged.connect(self._on_result_edited)
        self._highlighter = AnnotationHighlighter(self.result_view.document())
        card.v.addWidget(self.result_frame, 1)
        self.preview_view = RubyPreview()
        self.preview_view.set_alignment(self._preview_align)
        self.preview_view.rubyEdited.connect(self._on_ruby_edited)
        self.preview_scroll = QScrollArea()
        self.preview_scroll.setWidgetResizable(True)
        self.preview_scroll.setFrameShape(QFrame.NoFrame)
        self.preview_scroll.setMinimumHeight(240)
        self.preview_scroll.setStyleSheet(
            "QScrollArea { background:transparent; border:none; }"
            "QScrollArea > QWidget > QWidget { background:transparent; }")
        self.preview_scroll.setWidget(self.preview_view)
        self.preview_scroll.hide()
        card.v.addWidget(self.preview_scroll, 1)
        self.result_info = QLabel("—")
        self.result_info.setStyleSheet(f"color:{C['sub']}; font-size:11px;")
        card.v.addWidget(self.result_info)
        return card

    # ------------------------------------------------------------ 页面数据
    def set_project(self, project: dict | None, pages: list[dict],
                    artifact: dict | None = None) -> None:
        if self._save_timer.isActive():
            self._save_timer.stop()
        self.project = project
        if project:
            self._status = project["stages"]["reading"]["status"]
            self.reference_edit.blockSignals(True)
            self.reference_edit.setPlainText(
                project.get("lyrics", {}).get("reading_reference", ""))
            self.reference_edit.blockSignals(False)
        self._apply_pages(pages)
        if artifact:
            self._apply_artifact(artifact)
        else:
            for page in self.pages:
                page["result"] = ""
                page["warnings"] = []
            self._load_current()
        self._rebuild_tabs()
        self._refresh_stage_status()

    def set_pages(self, pages: list[dict]) -> None:
        self._apply_pages(pages)
        self._rebuild_tabs()

    def _apply_pages(self, pages: list[dict]) -> None:
        old = {p["name"]: (p.get("result", ""), p.get("warnings") or [])
               for p in self.pages}
        self.pages = []
        for page in pages or []:
            name = page.get("name") or "主词"
            result, warnings = old.get(name, ("", []))
            self.pages.append({"name": name, "source": page.get("original") or "",
                               "result": result, "warnings": warnings})
        if not self.pages:
            self.pages = [{"name": "主词", "source": "", "result": "",
                           "warnings": []}]
        self.current = min(self.current, len(self.pages) - 1)
        self._load_current()

    def _apply_artifact(self, artifact: dict) -> None:
        entries = artifact.get("pages")
        if not entries and artifact.get("text"):
            entries = [{"name": self.pages[0]["name"], "text": artifact["text"]}]
        by_name = {e.get("name"): e for e in entries or []}
        for page in self.pages:
            entry = by_name.get(page["name"])
            if entry is None:
                page["result"] = ""
                page["warnings"] = []
            else:
                page["result"] = entry.get("text", "")
                page["warnings"] = list(entry.get("warnings") or [])
        self._load_current()

    def _rebuild_tabs(self) -> None:
        names = [page["name"] for page in self.pages] or ["主词"]
        cur_name = names[self.current] if 0 <= self.current < len(names) else names[0]
        self.tabs.blockSignals(True)
        self.tabs.set_items(names, cur_name)
        self.tabs.set_current_index(self.current)
        self.tabs.blockSignals(False)

    def _load_current(self) -> None:
        if not self.pages:
            return
        page = self.pages[self.current]
        self._loading = True
        result = page["result"]
        if self.result_mode == "preview":
            self.result_frame.hide()
            self.preview_scroll.show()
            self.preview_view.set_source(result)
        elif self.result_mode == "friendly":
            self.preview_scroll.hide()
            self.result_frame.show()
            times, bodies = split_timestamps(result)
            self.result_view.setReadOnly(True)
            self.result_view.setPlainText("\n".join(bodies))
            self.result_frame.show_gutter(times)
        else:
            self.preview_scroll.hide()
            self.result_frame.show()
            self.result_frame.hide_gutter()
            self.result_view.setReadOnly(False)
            self.result_view.setPlainText(result)
        self._loading = False
        self._sync_warning_highlight()
        self._update_result_info()

    def _sync_warning_highlight(self) -> None:
        if not self.pages:
            return
        warnings = self.pages[self.current].get("warnings") or []
        if self.result_mode == "detail":
            self._highlighter.set_warning_lines(
                {int(w.get("line", 0)) - 1 for w in warnings
                 if int(w.get("line", 0)) > 0})
        else:
            self._highlighter.set_warning_lines(set())

    def _store_current(self) -> None:
        if (0 <= self.current < len(self.pages)
                and self.result_mode == "detail"):
            self.pages[self.current]["result"] = self.result_view.toPlainText()

    def _on_tab_changed(self, index: int) -> None:
        if index < 0 or index >= len(self.pages):
            return
        self._store_current()
        self.current = index
        self._load_current()
        self._schedule_autosave()

    def _on_result_edited(self) -> None:
        if self._loading:
            return
        self._update_result_info()

    def _on_view_mode_changed(self, label: str) -> None:
        self._store_current()
        if label == "预渲染":
            self.result_mode = "preview"
        elif label == "友好":
            self.result_mode = "friendly"
        else:
            self.result_mode = "detail"
        self.align_seg.setVisible(self.result_mode == "preview")
        self._load_current()
        self._schedule_autosave()

    def _on_preview_align_changed(self, label: str) -> None:
        mode = {text: key for key, text in PREVIEW_ALIGNS}.get(label, "left")
        if mode == self._preview_align:
            return
        self._preview_align = mode
        self.preview_view.set_alignment(mode)
        self._config["reading_preview_align"] = mode
        settings.save(self._config)

    def _on_ruby_edited(self, line: int, ruby: int, base: str,
                        reading: str) -> None:
        if not (0 <= self.current < len(self.pages)):
            return
        page = self.pages[self.current]
        lines = page["result"].split("\n")
        if not (0 <= line < len(lines)):
            return
        raw = lines[line]
        match = TS_RE.match(raw)
        ts = match.group(0) if match else ""
        body = raw[match.end():] if match else raw
        parts: list[str] = []
        index = 0
        pos = 0
        for m in RubyPreview._RUBY_RE.finditer(body):
            parts.append(body[pos:m.start()])
            if index == ruby:
                parts.append(f"{{{base}|{reading}}}" if reading.strip() else base)
            else:
                parts.append(m.group(0))
            index += 1
            pos = m.end()
        parts.append(body[pos:])
        lines[line] = ts + "".join(parts)
        page["result"] = "\n".join(lines)
        self._load_current()
        self._update_result_info()
        self._schedule_autosave()

    # ------------------------------------------------------------ 自动保存
    def _schedule_autosave(self) -> None:
        if self._loading or self.project is None:
            return
        self._save_timer.start()

    def _autosave(self) -> None:
        if self.project is None:
            return
        if self.result_mode == "detail":
            self._store_current()
        self._persist_reference()
        self.autosaveRequested.emit({"artifact": self._build_artifact()})

    def flush_autosave(self) -> None:
        if self._save_timer.isActive():
            self._save_timer.stop()
            self._autosave()

    def shutdown(self) -> None:
        if self._save_timer.isActive():
            self._save_timer.stop()
        for attr in ("_dict_job", "_online_job"):
            job = getattr(self, attr, None)
            setattr(self, attr, None)
            if job is None:
                continue
            for sig in ("progressed", "done", "failed", "finished"):
                s = getattr(job, sig, None)
                if s is not None:
                    try:
                        s.disconnect()
                    except (RuntimeError, TypeError):
                        pass
            cancel = getattr(job, "cancel", None)
            if callable(cancel):
                cancel()
            if job.isRunning():
                job.setParent(None)
                if job not in _DETACHED_WORKERS:
                    _DETACHED_WORKERS.append(job)
                job.finished.connect(lambda w=job: _forget_worker(w))
                if not job.isRunning():
                    _forget_worker(job)
            else:
                job.deleteLater()

    def set_saved(self, stamp: str) -> None:
        pass

    def _build_artifact(self) -> dict | None:
        pages = [{"name": p["name"], "text": p["result"],
                  "source_lines": len(p["source"].split("\n")),
                  "warnings": list(p.get("warnings") or [])}
                 for p in self.pages if p["result"].strip()]
        if not pages:
            return None
        mode = "online" if self._mode == "online" else "local"
        artifact = {
            "mode": mode,
            "pages": pages,
            "text": pages[0]["text"],
            "created": time.time(),
            "rubies": sum(reading.ruby_count(p["text"]) for p in pages),
        }
        if mode == "online":
            artifact["model"] = self.model_edit.text().strip()
            artifact["api_base"] = self.base_edit.text().strip()
        else:
            artifact["dict"] = reading.active_dictionary()[1]
        return artifact

    # ------------------------------------------------------------ 状态
    def set_status(self, status: str) -> None:
        self._status = status
        self._refresh_stage_status()

    def _refresh_stage_status(self) -> None:
        pass

    # ------------------------------------------------------------ 模式
    def _on_mode_changed(self, label: str) -> None:
        online_mode = label == "在线"
        self._mode = "online" if online_mode else "local"
        self.online_panel.setVisible(online_mode)
        self.local_panel.setVisible(not online_mode)
        self._config["reading_mode"] = self._mode
        settings.save(self._config)

    def _load_config_into_fields(self) -> None:
        self.base_edit.setText(self._config.get("api_base", ""))
        self.model_edit.setText(self._config.get("api_model", ""))
        self.key_edit.setText(self._config.get("api_key", ""))

    def _persist_api(self) -> None:
        self._config.update({
            "api_base": self.base_edit.text().strip(),
            "api_model": self.model_edit.text().strip(),
            "api_key": self.key_edit.text().strip(),
        })
        settings.save(self._config)

    def _persist_reference(self) -> None:
        if self.project is not None:
            self.project.setdefault("lyrics", {})["reading_reference"] = \
                self.reference_edit.toPlainText()

    def _refresh_dict_label(self) -> None:
        info = reading.status()
        text = f"词表 {info['light']}"
        if info["full_available"]:
            text += f" / 完整 {info['full']}"
        self.dict_label.setText(text)

    # ------------------------------------------------------------ 本地
    def _run_local(self, single: bool = True) -> None:
        self._store_current()
        targets = [self.current] if single else list(range(len(self.pages)))
        dictionary, label = reading.active_dictionary()
        done = 0
        for index in targets:
            page = self.pages[index]
            if not page["source"].strip():
                continue
            page["result"] = reading.annotate(page["source"], dictionary)
            page["warnings"] = []
            done += 1
        if not done:
            self.notified.emit("没有可注音的歌词")
            return
        self._load_current()
        self._schedule_autosave()
        self.notified.emit(f"本地注音完成：{label}，{done} 页")

    def _download_dict(self) -> None:
        if self._dict_job is not None and self._dict_job.isRunning():
            self.notified.emit("词表正在下载")
            return
        self.progress_row.show()
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.msg.setText("连接 edrdg.org…")
        self.btn_download.setEnabled(False)
        job = DictDownloadJob()
        self._dict_job = job
        job.progressed.connect(lambda v, m, j=job: (self.progress.setValue(v), self.msg.setText(m)) if j is self._dict_job else None)
        job.done.connect(lambda c, j=job: self._dict_done(c, j))
        job.failed.connect(lambda e, j=job: self._dict_failed(e, j))
        job.finished.connect(lambda j=job: (
            self.btn_download.setEnabled(True) if j is self._dict_job else None,
            setattr(self, "_dict_job", None) if j is self._dict_job else None,
            j.deleteLater(),
        ))
        job.start()

    def _dict_done(self, count: int, job=None) -> None:
        if job is not None and job is not self._dict_job:
            return
        self.progress.setValue(100)
        self.msg.setText(f"完整词表就绪：{count} 词")
        self._refresh_dict_label()
        self.notified.emit(f"完整词表已就绪：{count} 词")

    def _dict_failed(self, err: str, job=None) -> None:
        if job is not None and job is not self._dict_job:
            return
        self.progress.setValue(0)
        self.msg.setText("下载失败")
        self.progress_row.show()
        self.notified.emit(f"词表下载失败：{err}")

    # ------------------------------------------------------------ 在线
    def _run_online(self) -> None:
        self._store_current()
        page = self.pages[self.current]
        if not page["source"].strip():
            self.notified.emit("当前标签页没有歌词")
            return
        self._persist_api()
        if not self.key_edit.text().strip():
            self.notified.emit("先填 API Key")
            return
        if self._online_job is not None and self._online_job.isRunning():
            self.notified.emit("在线注音进行中")
            return
        self.progress_row.show()
        self.progress.setRange(0, 0)
        self.msg.setText(f"请求模型中：{page['name']}")
        self.btn_online.setEnabled(False)
        self._persist_reference()
        job = OnlineJob(page["source"], self.reference_edit.toPlainText(),
                        self.base_edit.text().strip(),
                        self.model_edit.text().strip(),
                        self.key_edit.text().strip())
        pid = (self.project or {}).get("id")
        target_name = page["name"]
        self._online_job = job
        job.done.connect(lambda payload, j=job, p=pid, pn=target_name: self._online_done(payload, j, p, pn))
        job.failed.connect(lambda err, j=job, p=pid: self._online_failed(err, j, p))
        job.finished.connect(lambda j=job: (
            (self.btn_online.setEnabled(True), self.progress.setRange(0, 100),
             setattr(self, "_online_job", None)) if j is self._online_job else None,
            j.deleteLater(),
        ))
        job.start()

    def _online_done(self, payload, job=None, pid=None, page_name: str | None = None) -> None:
        if job is not None and job is not self._online_job:
            return
        if pid is not None and (self.project or {}).get("id") != pid:
            return
        if isinstance(payload, str):
            payload = {"text": payload, "warnings": []}
        target_idx = self.current
        if page_name is not None:
            found_idx = next((i for i, p in enumerate(self.pages) if p.get("name") == page_name), None)
            if found_idx is None:
                return
            target_idx = found_idx
        if not (0 <= target_idx < len(self.pages)):
            return
        page = self.pages[target_idx]
        result = str(payload.get("text") or "")
        warnings = list(payload.get("warnings") or [])
        page["result"] = result
        page["warnings"] = warnings
        if target_idx == self.current:
            self._load_current()
        self.progress.setValue(100)
        self._schedule_autosave()
        if warnings:
            self.msg.setText(
                f"在线注音完成：{len(warnings)} 行已回退本地，请人工核对黄色行")
            self.msg.setStyleSheet(
                f"color:{C['warn']}; font-size:11px; font-weight:500;")
            self.notified.emit(
                f"在线注音完成；{len(warnings)} 行已回退本地，请核对黄色行")
        else:
            self.msg.setText("完成")
            self.msg.setStyleSheet(f"color:{C['sub']}; font-size:11px;")
            self.notified.emit("在线注音完成")
        check = online.validate_output(page["source"], result)
        if not check["ok"]:
            self.msg.setText(check["issues"][0]["msg"])
            self.msg.setStyleSheet(f"color:{C['bad']}; font-size:11px;")
            self.notified.emit(f"注意：{check['issues'][0]['msg']}")

    def _online_failed(self, err: str, job=None, pid=None) -> None:
        if job is not None and job is not self._online_job:
            return
        if pid is not None and (self.project or {}).get("id") != pid:
            return
        self.progress.setValue(0)
        self.msg.setText("失败")
        self.msg.setStyleSheet(f"color:{C['sub']}; font-size:11px;")
        self.notified.emit(f"在线注音失败：{err}")

    # ------------------------------------------------------------ 结果
    def _update_result_info(self) -> None:
        text = self.pages[self.current]["result"] if self.pages else ""
        rubies = reading.ruby_count(text)
        lines = len(text.split("\n")) if text else 0
        warnings = (self.pages[self.current].get("warnings") or []) if self.pages else []
        info = (f"{self.pages[self.current]['name']} · {lines} 行 · "
                f"注音 {rubies} 处") if self.pages else "—"
        if self.project and self.pages:
            raw_pages = (self.project.get("lyrics") or {}).get("pages") or []
            if 0 <= self.current < len(raw_pages):
                v_cnt = len(raw_pages[self.current].get("verbatim") or [])
                if v_cnt > 0:
                    info += f" · 含逐字轴 {v_cnt} 行"
        if warnings:
            info += f" · {len(warnings)} 行已回退本地，请人工核对黄色行"
            self.result_info.setStyleSheet(
                f"color:{C['warn']}; font-size:11px; font-weight:500;")
        else:
            self.result_info.setStyleSheet(f"color:{C['sub']}; font-size:11px;")
        self.result_info.setText(info)

    def _import_reference(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "导入参考歌词", "", "文本 (*.txt *.lrc);;所有文件 (*)")
        if not path:
            return
        try:
            from pathlib import Path
            self.reference_edit.setPlainText(
                Path(path).read_text(encoding="utf-8", errors="replace"))
        except OSError as exc:
            self.notified.emit(f"读取失败：{exc}")

    def on_settings_updated(self) -> None:
        self.preview_view.set_furigana_offset(
            int(settings.load_template_defaults().get("furigana_offset", 18)))

    def _next(self) -> None:
        if not self.project:
            self.notified.emit("没有打开工程")
            return
        if 0 <= self.current < len(self.pages) and self.result_mode == "detail":
            self._store_current()
        self._persist_reference()
        artifact = self._build_artifact()
        if not artifact:
            self.notified.emit("结果是空的")
            return
        self.nextRequested.emit(artifact)
