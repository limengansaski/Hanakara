"""Miuix 在线歌词搜索面板与可选弹窗，支持 chenmozhijin/LDDC 内核与内置多源回退。"""
from __future__ import annotations

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtWidgets import (
    QAbstractItemView, QHBoxLayout, QHeaderView, QLabel, QLineEdit,
    QPlainTextEdit, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from core import lyric_search, settings
from . import dialogs
from .miuix import MiuixCheckBox, MiuixComboBox
from .theme import C
from .widgets import Card, button


_DETACHED_WORKERS: list[QThread] = []


def _forget_worker(worker: QThread) -> None:
    if worker in _DETACHED_WORKERS:
        _DETACHED_WORKERS.remove(worker)
    worker.deleteLater()


class _SearchWorker(QThread):
    done = Signal(int, list, str)
    failed = Signal(int, str)

    def __init__(self, token: int, keyword: str, source: str, parent=None):
        super().__init__(parent)
        self._token = token
        self._keyword = keyword
        self._source = source

    def run(self) -> None:
        try:
            items, backend = lyric_search.search_songs(self._keyword, self._source)
            self.done.emit(self._token, items, backend)
        except Exception as exc:  # noqa: BLE001
            self.failed.emit(self._token, str(exc) or type(exc).__name__)


class _FetchWorker(QThread):
    done = Signal(int, object)
    failed = Signal(int, str)

    def __init__(self, token: int, item: lyric_search.SearchResult, parent=None):
        super().__init__(parent)
        self._token = token
        self._item = item

    def run(self) -> None:
        try:
            payload = lyric_search.fetch_lyrics(self._item)
            self.done.emit(self._token, payload)
        except Exception as exc:  # noqa: BLE001
            self.failed.emit(self._token, str(exc) or type(exc).__name__)


class LyricSearchPanel(QWidget):
    """可内嵌到 ① 导入歌词页的 Miuix 在线歌词搜索与双栏预览面板。"""

    importRequested = Signal(str, str, str, str, list)
    cancelRequested = Signal()

    def __init__(self, parent=None, initial_query: str = "",
                 show_cancel: bool = False):
        super().__init__(parent)
        self._cfg = settings.load_lyric_search()
        self._search_token = 0
        self._fetch_token = 0
        self._workers: list[QThread] = []
        self._results: list[lyric_search.SearchResult] = []
        self._current_item: lyric_search.SearchResult | None = None
        self._current_payload: lyric_search.LyricPayload | None = None
        self.import_mode: str = "current"
        self.result_payload: tuple[str, str, str] | None = None
        self.result_verbatim: list[dict] = []

        self._build_ui(initial_query, show_cancel=show_cancel)
        if initial_query.strip():
            self._start_search()

    def engine_subtitle(self) -> str:
        lddc_info = lyric_search.lddc_status(self._cfg.get("lddc_dir", ""))
        engine = self._cfg.get("engine", "auto")
        if engine == "builtin":
            return "内置多源引擎，覆盖 QQ / 网易云 / 酷狗 / LRCLIB"
        if lddc_info["available"]:
            return f"LDDC 内核，{lddc_info['reason']}"
        return "内置多源引擎，未安装 LDDC 时自动回退"

    # ------------------------------------------------------------------ UI
    def _build_ui(self, initial_query: str, show_cancel: bool = False) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(10)

        top_card = Card()
        top_card.v.setContentsMargins(14, 10, 14, 10)
        srow = QHBoxLayout()
        srow.setSpacing(8)

        self.query_edit = QLineEdit(initial_query.strip())
        self.query_edit.setPlaceholderText("输入歌名、歌手或关键词，回车搜索")
        self.query_edit.returnPressed.connect(self._start_search)
        srow.addWidget(self.query_edit, 1)

        self.source_combo = MiuixComboBox()
        self.source_combo.setFixedWidth(136)
        self._populate_sources()
        srow.addWidget(self.source_combo)

        self.btn_search = button("搜索", "Primary")
        self.btn_search.setFixedHeight(34)
        self.btn_search.clicked.connect(self._start_search)
        srow.addWidget(self.btn_search)
        top_card.v.addLayout(srow)
        root.addWidget(top_card)

        mid = QHBoxLayout()
        mid.setSpacing(10)

        left_card = Card("搜索结果")
        self.result_hint = QLabel("")
        self.result_hint.setStyleSheet(f"color:{C['sub']}; font-size:11.5px;")
        left_card.head.addWidget(self.result_hint)

        self.result_table = QTableWidget(0, 5)
        self.result_table.setHorizontalHeaderLabels(["歌名", "歌手", "专辑", "时长", "来源"])
        self.result_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.result_table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.result_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.result_table.setShowGrid(False)
        self.result_table.setAlternatingRowColors(True)
        self.result_table.setWordWrap(False)
        self.result_table.setTextElideMode(Qt.ElideRight)
        self.result_table.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.result_table.verticalHeader().setVisible(False)
        self.result_table.verticalHeader().setDefaultSectionSize(32)
        hdr = self.result_table.horizontalHeader()
        hdr.setHighlightSections(False)
        hdr.setSectionResizeMode(0, QHeaderView.Stretch)
        hdr.setSectionResizeMode(1, QHeaderView.Interactive)
        hdr.setSectionResizeMode(2, QHeaderView.Interactive)
        hdr.setSectionResizeMode(3, QHeaderView.Fixed)
        hdr.setSectionResizeMode(4, QHeaderView.Fixed)
        self.result_table.setColumnWidth(1, 110)
        self.result_table.setColumnWidth(2, 110)
        self.result_table.setColumnWidth(3, 56)
        self.result_table.setColumnWidth(4, 78)
        self.result_table.setStyleSheet(
            "QTableWidget { background:#FFFFFF; border:1px solid #EAEDF3;"
            " border-radius:12px; alternate-background-color:#FAFBFD; outline:none; }"
            "QHeaderView::section { background:#F7F8FA; border:none;"
            " border-bottom:1px solid #ECEEF3; color:#7E8594; font-size:11.5px;"
            " font-weight:600; padding:6px 8px; }"
            "QTableWidget::item { padding:4px 6px; color:#1E2430; }"
            "QTableWidget::item:selected { background:#EAF1FF; color:#1D5FD1; }"
        )
        self.result_table.currentCellChanged.connect(
            lambda row, _c, _pr, _pc: self._on_result_selected(row)
        )
        self.result_table.cellDoubleClicked.connect(
            lambda _r, _c: self._accept_import("current")
        )
        left_card.v.addWidget(self.result_table, 1)
        mid.addWidget(left_card, 6)

        right_card = Card("歌词预览")
        self.preview_hint = QLabel("")
        self.preview_hint.setStyleSheet(f"color:{C['sub']}; font-size:11.5px;")
        right_card.head.addWidget(self.preview_hint)

        preview_qss = (
            "QPlainTextEdit { background:#F7F8FB; border:1px solid #EAEDF3;"
            " border-radius:10px; padding:8px; color:#1E2430; font-size:12px; }"
        )
        self.orig_preview = QPlainTextEdit()
        self.orig_preview.setReadOnly(True)
        self.orig_preview.setPlaceholderText("选择左侧搜索结果后预览原词…")
        self.orig_preview.setStyleSheet(preview_qss)
        right_card.v.addWidget(self.orig_preview, 3)

        self.trans_label = QLabel("翻译")
        self.trans_label.setStyleSheet(f"color:{C['sub']}; font-size:11.5px; font-weight:600;")
        self.trans_preview = QPlainTextEdit()
        self.trans_preview.setReadOnly(True)
        self.trans_preview.setPlaceholderText("该曲目未提供翻译")
        self.trans_preview.setStyleSheet(preview_qss)
        self.trans_label.hide()
        self.trans_preview.hide()
        right_card.v.addWidget(self.trans_label)
        right_card.v.addWidget(self.trans_preview, 2)
        mid.addWidget(right_card, 5)
        root.addLayout(mid, 1)

        foot_card = Card()
        foot_card.v.setContentsMargins(14, 10, 14, 10)
        foot = QHBoxLayout()
        foot.setSpacing(12)
        self.chk_keep_ts = MiuixCheckBox("保留时间戳")
        self.chk_keep_ts.setChecked(bool(self._cfg.get("keep_timestamps", True)))
        self.chk_filter_credits = MiuixCheckBox("过滤制作人员行")
        self.chk_filter_credits.setChecked(bool(self._cfg.get("filter_credits", True)))
        self.chk_to_simp = MiuixCheckBox("翻译转简体")
        self.chk_to_simp.setChecked(bool(self._cfg.get("trans_to_simplified", False)))
        for chk in (self.chk_keep_ts, self.chk_filter_credits, self.chk_to_simp):
            chk.toggled.connect(self._refresh_preview)
            foot.addWidget(chk)

        foot.addStretch(1)
        self.btn_cancel = button("取消", "Secondary")
        self.btn_cancel.clicked.connect(self.cancelRequested.emit)
        self.btn_cancel.setVisible(show_cancel)
        self.btn_import_cur = button("写入原词与翻译", "Primary")
        self.btn_import_cur.setEnabled(False)
        self.btn_import_cur.clicked.connect(lambda: self._accept_import("current"))
        foot.addWidget(self.btn_cancel)
        foot.addWidget(self.btn_import_cur)
        foot_card.v.addLayout(foot)
        root.addWidget(foot_card)

    def _populate_sources(self) -> None:
        prev = self.source_combo.currentData()
        self.source_combo.clear()
        self.source_combo.addItem("全部聚合", "all")
        enabled = set(self._cfg.get("sources") or [s[0] for s in lyric_search.SOURCES])
        for code, label in lyric_search.SOURCES:
            if code in enabled:
                self.source_combo.addItem(label, code)
        target = prev if prev else self._cfg.get("default_source", "all")
        idx = self.source_combo.findData(target)
        if idx < 0:
            idx = self.source_combo.findData(self._cfg.get("default_source", "all"))
        self.source_combo.setCurrentIndex(max(0, idx))

    def set_query(self, query: str, auto_search: bool = False) -> None:
        clean = str(query or "").strip()
        self.query_edit.setText(clean)
        if auto_search and clean:
            self._start_search()

    def reload_settings(self) -> None:
        self._cfg = settings.load_lyric_search()
        self._populate_sources()
        self.chk_keep_ts.setChecked(bool(self._cfg.get("keep_timestamps", True)))
        self.chk_filter_credits.setChecked(bool(self._cfg.get("filter_credits", True)))
        self.chk_to_simp.setChecked(bool(self._cfg.get("trans_to_simplified", False)))
        self._refresh_preview()

    # ------------------------------------------------------------------ 异步搜索与获取
    def _track_worker(self, w: QThread) -> None:
        self._workers.append(w)
        w.finished.connect(lambda: self._workers.remove(w) if w in self._workers else None)
        w.start()

    def _start_search(self) -> None:
        query = self.query_edit.text().strip()
        if not query:
            self.query_edit.setFocus()
            return
        self._search_token += 1
        token = self._search_token
        self._fetch_token += 1
        self._results = []
        self._current_item = None
        self._current_payload = None
        self.result_table.setRowCount(0)
        self.orig_preview.clear()
        self.trans_preview.clear()
        self.trans_label.hide()
        self.trans_preview.hide()
        self.btn_import_cur.setEnabled(False)
        self.result_hint.setText("搜索中…")
        self.preview_hint.setText("")
        self.btn_search.setEnabled(False)

        source = self.source_combo.currentData() or "all"
        worker = _SearchWorker(token, query, source, self)
        worker.done.connect(self._on_search_done)
        worker.failed.connect(self._on_search_failed)
        self._track_worker(worker)

    def _on_search_done(self, token: int, items: list, backend: str) -> None:
        if token != self._search_token:
            return
        self.btn_search.setEnabled(True)
        self._results = list(items or [])
        if not self._results:
            self.result_hint.setText("无匹配结果")
            return
        self.result_hint.setText(f"{len(self._results)} 条")
        self.result_table.setRowCount(len(self._results))
        for row_idx, r in enumerate(self._results):
            title = r.title or "未知曲目"
            artist = r.artist or "未知歌手"
            album = r.album or "—"
            dur = r.duration_text
            src = r.source_label
            cells = (
                (title, Qt.AlignVCenter | Qt.AlignLeft),
                (artist, Qt.AlignVCenter | Qt.AlignLeft),
                (album, Qt.AlignVCenter | Qt.AlignLeft),
                (dur, Qt.AlignCenter),
                (src, Qt.AlignCenter),
            )
            for col_idx, (val, align) in enumerate(cells):
                item = QTableWidgetItem(val)
                item.setTextAlignment(align)
                item.setToolTip(val)
                self.result_table.setItem(row_idx, col_idx, item)
        self.result_table.blockSignals(True)
        self.result_table.selectRow(0)
        self.result_table.blockSignals(False)
        self._on_result_selected(0)

    def _on_search_failed(self, token: int, msg: str) -> None:
        if token != self._search_token:
            return
        self.btn_search.setEnabled(True)
        self.result_hint.setText(f"搜索失败：{msg}")

    def _on_result_selected(self, row: int) -> None:
        if not (0 <= row < len(self._results)):
            return
        item = self._results[row]
        self._current_item = item
        self._current_payload = None
        self._fetch_token += 1
        token = self._fetch_token
        self.btn_import_cur.setEnabled(False)
        self.preview_hint.setText(f"正在获取《{item.title}》…")
        self.orig_preview.clear()
        self.trans_preview.clear()

        worker = _FetchWorker(token, item, self)
        worker.done.connect(self._on_fetch_done)
        worker.failed.connect(self._on_fetch_failed)
        self._track_worker(worker)

    def _on_fetch_done(self, token: int, payload_obj) -> None:
        if token != self._fetch_token:
            return
        self._current_payload = payload_obj
        self._refresh_preview()

    def _on_fetch_failed(self, token: int, msg: str) -> None:
        if token != self._fetch_token:
            return
        self.preview_hint.setText(f"获取失败：{msg}")
        self.btn_import_cur.setEnabled(False)

    def _processed_texts(self) -> tuple[str, str]:
        if self._current_payload is None:
            return "", ""
        return lyric_search.postprocess_lyrics(
            self._current_payload,
            keep_timestamps=self.chk_keep_ts.isChecked(),
            filter_credits=self.chk_filter_credits.isChecked(),
            trans_to_simplified=self.chk_to_simp.isChecked(),
        )

    def _refresh_preview(self) -> None:
        if self._current_payload is None:
            return
        orig, trans = self._processed_texts()
        raw_src = self._current_payload.raw_original or self._current_payload.original
        raw_display = lyric_search.clean_raw_verbatim_source(
            raw_src,
            filter_credits=self.chk_filter_credits.isChecked(),
        )
        self.orig_preview.setPlainText(raw_display or orig)
        has_trans = bool(trans.strip())
        self.trans_label.setVisible(has_trans)
        self.trans_preview.setVisible(has_trans)
        if has_trans:
            self.trans_preview.setPlainText(trans)
        else:
            self.trans_preview.clear()

        has_orig = bool(orig.strip())
        self.btn_import_cur.setEnabled(has_orig)
        if not has_orig:
            self.preview_hint.setText("该版本无可导入的歌词正文")
            return
        n_orig = len([l for l in orig.splitlines() if l.strip()])
        n_trans = len([l for l in trans.splitlines() if l.strip()]) if has_trans else 0
        src = self._current_item.source_label if self._current_item else ""
        verb_tag = " · 逐字" if (self._current_payload and self._current_payload.is_verbatim) else ""
        info = f"{src}{verb_tag} · 原词 {n_orig} 行"
        if n_trans:
            info += f" · 翻译 {n_trans} 行"
        self.preview_hint.setText(info)

    def _accept_import(self, mode: str) -> None:
        orig, trans = self._processed_texts()
        if not orig.strip():
            return
        self.import_mode = mode
        suggested = self._current_item.title if self._current_item else "搜索歌词"
        self.result_payload = (orig, trans, suggested or "搜索歌词")
        if self._current_payload and self._current_payload.verbatim_lines:
            self.result_verbatim = lyric_search.filter_verbatim_lines(
                self._current_payload.verbatim_lines,
                filter_credits=self.chk_filter_credits.isChecked(),
            )
        else:
            self.result_verbatim = []
        self.importRequested.emit(
            mode, orig, trans, suggested or "搜索歌词", list(self.result_verbatim),
        )

    def shutdown(self) -> None:
        self._search_token += 1
        self._fetch_token += 1
        for w in list(self._workers):
            for sig in ("done", "failed", "finished"):
                attr = getattr(w, sig, None)
                if attr is not None:
                    try:
                        attr.disconnect()
                    except (RuntimeError, TypeError):
                        pass
            if w.isRunning():
                w.setParent(None)
                if w not in _DETACHED_WORKERS:
                    _DETACHED_WORKERS.append(w)
                w.finished.connect(lambda worker=w: _forget_worker(worker))
                if not w.isRunning():
                    _forget_worker(w)
            else:
                w.deleteLater()
        self._workers.clear()


class LyricSearchDialog(dialogs.MiuixDialog):
    """兼容旧调用方式的独立在线搜索弹窗包装。"""

    def __init__(self, parent=None, initial_query: str = ""):
        self.panel = LyricSearchPanel(initial_query=initial_query, show_cancel=True)
        super().__init__(
            parent,
            title="在线搜索歌词",
            subtitle=f"当前引擎：{self.panel.engine_subtitle()}",
            surface="root",
            resizable=True,
        )
        self.resize(960, 600)
        self.setMinimumSize(820, 480)
        self.panel.setParent(self)
        self.body.addWidget(self.panel, 1)
        self.panel.importRequested.connect(self._on_panel_import)
        self.panel.cancelRequested.connect(self.reject)

    @property
    def import_mode(self) -> str:
        return self.panel.import_mode

    @property
    def result_payload(self):
        return self.panel.result_payload

    @property
    def result_verbatim(self) -> list[dict]:
        return self.panel.result_verbatim

    def _on_panel_import(self, *_args) -> None:
        self.accept()

    def done(self, r: int) -> None:  # noqa: N802
        self.panel.shutdown()
        super().done(r)

    def closeEvent(self, event) -> None:  # noqa: N802
        self.panel.shutdown()
        super().closeEvent(event)
