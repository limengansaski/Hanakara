"""④ 编辑时轴 / ⑤ 应用模板共用的 Miuix 风格歌词行表格组件。"""
from __future__ import annotations

from typing import Callable, Iterable

from PySide6.QtCore import QPoint, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QBrush, QColor, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QAbstractItemView, QFrame, QHeaderView, QStyledItemDelegate,
    QTableWidget, QTableWidgetItem,
)

CHECK_ROLE = int(Qt.UserRole) + 101

PLAYING_BG = "#FFFDEA"
PLAYING_CHECKED_BG = "#CEFFE7"
CHECKED_BG = "#CEFFE7"
CURRENT_BG = "#CEFFE7"
CURRENT_BORDER = "#FF5BEF"
ROW_EVEN_BG = "#FFFFFF"
ROW_ODD_BG = "#F7F8FA"
TEXT_COLOR = "#1E2430"
MUTED_ACTOR_COLOR = "#A6ABB5"
OVERLAP_TEXT_COLOR = "#FF0000"

TABLE_QSS = (
    "QTableWidget { background:transparent; border:none; font-size:11.5px; }"
    "QHeaderView::section { background:transparent; border:none;"
    " border-bottom:1px solid #EDEFF3; color:#8A909B;"
    " font-size:10.5px; padding:3px 5px; }"
)


class _LyricRowDelegate(QStyledItemDelegate):
    """全列自绘委托：绕开 Qt6 QStyleSheetStyle 忽略 item.setBackground() 的问题。"""

    def __init__(self, table: "LyricLinesTable"):
        super().__init__(table)
        self._table = table

    def sizeHint(self, option, index) -> QSize:  # noqa: N802
        if index.column() == 0:
            return QSize(34, 24)
        sz = super().sizeHint(option, index)
        return QSize(sz.width() + 10, max(24, sz.height()))

    def paint(self, painter, option, index) -> None:
        rect = option.rect
        if rect.width() <= 1 or rect.height() <= 1:
            return
        row = index.row()
        col = index.column()
        checked = row in self._table._checked  # noqa: SLF001

        painter.save()
        painter.fillRect(rect, self._table.row_bg_color(row))
        if col == 0:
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
        else:
            text = str(index.data(Qt.DisplayRole) or "")
            painter.setFont(option.font)
            painter.setPen(self._table.row_fg_color(row, col, text))
            pad_rect = rect.adjusted(6, 0, -6, 0)
            raw_align = index.data(Qt.TextAlignmentRole)
            if raw_align is None:
                align = (Qt.AlignLeft | Qt.AlignVCenter) if col == self._table._text_col else Qt.AlignCenter  # noqa: SLF001
            else:
                align = Qt.AlignmentFlag(int(raw_align))
            elided = option.fontMetrics.elidedText(
                text, Qt.ElideRight, max(0, pad_rect.width()))
            painter.drawText(pad_rect, align, elided)
        if row == self._table._current_row:  # noqa: SLF001
            border_color = QColor(CURRENT_BORDER)
            painter.fillRect(QRectF(rect.left(), rect.top(), rect.width(), 1.0), border_color)
            painter.fillRect(QRectF(rect.left(), rect.bottom(), rect.width(), 1.0), border_color)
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


class LyricLinesTable(QTableWidget):
    """统一歌词行表格：自绘勾选框、表头三态全选、拖动连选、长按多选与 Shift 连选。

    - `show_actor=True`（⑤ 应用模板）：6 列 `[☑, #, 开始, 结束, 歌手, 文本]`
    - `show_actor=False`（④ 编辑时轴）：5 列 `[☑, #, 开始, 结束, 文本]`
    """

    currentRowChanged = Signal(int)
    rowActivated = Signal(int)
    rowDoubleClicked = Signal(int)
    selectionChanged = Signal(list)
    longPressMultiSelectChanged = Signal(bool)
    rowContextMenuRequested = Signal(int, QPoint)

    def __init__(self, *, show_actor: bool = True, parent=None):
        self._show_actor = bool(show_actor)
        self._col_count = 6 if self._show_actor else 5
        self._actor_col = 4 if self._show_actor else -1
        self._text_col = 5 if self._show_actor else 4
        super().__init__(0, self._col_count, parent)

        self._checked: set[int] = set()
        self._current_row: int | None = None
        self._anchor_row: int | None = None
        self._row_ranges: list[tuple[int, int]] = []
        self._draft_range: tuple[int, int, int] | None = None
        self._playing_rows: set[int] = set()
        self._overlap_rows: set[int] = set()
        self._last_playhead_ms: int | None = None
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

        self._long_press = QTimer(self)
        self._long_press.setSingleShot(True)
        self._long_press.setInterval(250)
        self._long_press.timeout.connect(self._on_long_press)

        header = _CheckHeader(Qt.Horizontal, self)
        self.setHorizontalHeader(header)
        headers = (
            ["", "#", "开始", "结束", "歌手", "文本"]
            if self._show_actor
            else ["", "#", "开始", "结束", "文本"]
        )
        self.setHorizontalHeaderLabels(headers)
        self.verticalHeader().setVisible(False)
        self.verticalHeader().setDefaultSectionSize(24)
        self.setAlternatingRowColors(False)
        self.setShowGrid(False)
        self.setFrameShape(QFrame.NoFrame)
        self.setEditTriggers(QTableWidget.NoEditTriggers)
        self.setSelectionBehavior(QTableWidget.SelectRows)
        self.setSelectionMode(QAbstractItemView.NoSelection)
        self.setFocusPolicy(Qt.NoFocus)
        self.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.setMouseTracking(True)
        self.viewport().setMouseTracking(True)
        self.setTextElideMode(Qt.ElideRight)
        self.setItemDelegate(_LyricRowDelegate(self))
        self.setStyleSheet(TABLE_QSS)

        for col in range(self._col_count):
            item = self.horizontalHeaderItem(col)
            if item is not None:
                item.setTextAlignment(
                    Qt.AlignCenter if col < self._text_col
                    else (Qt.AlignLeft | Qt.AlignVCenter)
                )
        for col in range(self._col_count - 1):
            header.setSectionResizeMode(col, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(self._text_col, QHeaderView.Stretch)
        header.setStretchLastSection(True)
        header.setMinimumSectionSize(32)
        self.setMinimumHeight(150)

        header.sectionClicked.connect(self._on_header_section_clicked)
        self.cellDoubleClicked.connect(self._on_cell_double_clicked)

    # ------------------------------------------------------------------ 数据 API
    @staticmethod
    def _fmt_time(value, formatter: Callable[[int], str] | None) -> str:
        if formatter is not None and isinstance(value, (int, float)):
            return str(formatter(int(value)))
        return str(value if value is not None else "")

    def set_rows(self, rows: list[dict], *,
                 format_time: Callable[[int], str] | None = None) -> None:
        self.stop_interaction()
        self._checked.clear()
        self._playing_rows.clear()
        self._overlap_rows.clear()
        self._draft_range = None
        self._last_playhead_ms = None
        self._row_ranges = []
        self._anchor_row = None
        self._current_row = None
        self.setUpdatesEnabled(False)
        try:
            self.clearContents()
            self.setRowCount(len(rows))
            for row, rec in enumerate(rows):
                raw_s = rec.get("start")
                raw_e = rec.get("end")
                s_ms = int(raw_s) if isinstance(raw_s, (int, float)) else 0
                e_ms = int(raw_e) if isinstance(raw_e, (int, float)) else 0
                self._row_ranges.append((s_ms, e_ms))

                check_item = QTableWidgetItem()
                check_item.setData(CHECK_ROLE, False)
                check_item.setFlags(Qt.ItemIsEnabled)
                self.setItem(row, 0, check_item)

                idx_item = QTableWidgetItem(str(row + 1))
                idx_item.setTextAlignment(Qt.AlignCenter)
                idx_item.setForeground(QBrush(QColor(TEXT_COLOR)))
                self.setItem(row, 1, idx_item)

                start_item = QTableWidgetItem(self._fmt_time(raw_s, format_time))
                start_item.setTextAlignment(Qt.AlignCenter)
                start_item.setForeground(QBrush(QColor(TEXT_COLOR)))
                self.setItem(row, 2, start_item)

                end_item = QTableWidgetItem(self._fmt_time(raw_e, format_time))
                end_item.setTextAlignment(Qt.AlignCenter)
                end_item.setForeground(QBrush(QColor(TEXT_COLOR)))
                self.setItem(row, 3, end_item)

                if self._show_actor:
                    actor = str(rec.get("actor") or "")
                    actor_item = QTableWidgetItem(actor or "—")
                    actor_item.setTextAlignment(Qt.AlignCenter)
                    actor_item.setToolTip(actor)
                    actor_item.setForeground(QBrush(
                        QColor(TEXT_COLOR) if actor else QColor(MUTED_ACTOR_COLOR)))
                    self.setItem(row, self._actor_col, actor_item)

                text = str(rec.get("text") or "")
                text_item = QTableWidgetItem(text)
                text_item.setToolTip(text)
                text_item.setForeground(QBrush(QColor(TEXT_COLOR)))
                self.setItem(row, self._text_col, text_item)
        finally:
            self.setUpdatesEnabled(True)
        self._fit_columns()
        self._sync_header_state()

    def clear_rows(self) -> None:
        self.set_rows([])

    def _fit_columns(self) -> None:
        for col in range(1, self._text_col):
            self.resizeColumnToContents(col)
        if self.columnWidth(0) < 32:
            self.setColumnWidth(0, 32)
        header = self.horizontalHeader()
        if header is not None:
            header.resizeSections()
        self.updateGeometries()

    def showEvent(self, event):  # noqa: N802
        super().showEvent(event)
        self._fit_columns()

    def update_row(self, row: int, *, start=None, end=None, text: str | None = None,
                   actor: str | None = None,
                   format_time: Callable[[int], str] | None = None) -> None:
        if not (0 <= row < self.rowCount()):
            return
        range_changed = False
        if row < len(self._row_ranges):
            cur_s, cur_e = self._row_ranges[row]
            if isinstance(start, (int, float)):
                cur_s = int(start)
                range_changed = True
            if isinstance(end, (int, float)):
                cur_e = int(end)
                range_changed = True
            if range_changed:
                self._row_ranges[row] = (cur_s, cur_e)
        if start is not None:
            item = self.item(row, 2)
            val = self._fmt_time(start, format_time)
            if item is None:
                item = QTableWidgetItem(val)
                item.setTextAlignment(Qt.AlignCenter)
                self.setItem(row, 2, item)
            else:
                item.setText(val)
        if end is not None:
            item = self.item(row, 3)
            val = self._fmt_time(end, format_time)
            if item is None:
                item = QTableWidgetItem(val)
                item.setTextAlignment(Qt.AlignCenter)
                self.setItem(row, 3, item)
            else:
                item.setText(val)
        if self._show_actor and actor is not None:
            actor_s = str(actor)
            item = self.item(row, self._actor_col)
            if item is None:
                item = QTableWidgetItem(actor_s or "—")
                item.setTextAlignment(Qt.AlignCenter)
                self.setItem(row, self._actor_col, item)
            else:
                item.setText(actor_s or "—")
            item.setForeground(QBrush(
                QColor(TEXT_COLOR) if actor_s else QColor(MUTED_ACTOR_COLOR)))
            item.setToolTip(actor_s)
        if text is not None:
            text_s = str(text)
            item = self.item(row, self._text_col)
            if item is None:
                item = QTableWidgetItem(text_s)
                self.setItem(row, self._text_col, item)
            else:
                item.setText(text_s)
            item.setToolTip(text_s)
        if range_changed:
            self._recompute_overlaps()
            if self._last_playhead_ms is not None:
                self.set_playhead_ms(self._last_playhead_ms)
        self.refresh_row_style(row)

    def _effective_row_range(self, row: int) -> tuple[int, int]:
        if self._draft_range is not None and self._draft_range[0] == row:
            return (self._draft_range[1], self._draft_range[2])
        if 0 <= row < len(self._row_ranges):
            return self._row_ranges[row]
        return (0, 0)

    def set_draft_range(self, row: int | None, start: int | None = None,
                        end: int | None = None) -> None:
        if row is None or start is None or end is None:
            new_draft = None
        else:
            new_draft = (int(row), int(start), int(end))
        if new_draft == self._draft_range:
            return
        self._draft_range = new_draft
        self._recompute_overlaps()
        if self._last_playhead_ms is not None:
            self.set_playhead_ms(self._last_playhead_ms)

    def playing_rows(self) -> list[int]:
        return sorted(self._playing_rows)

    def overlap_rows(self) -> list[int]:
        return sorted(self._overlap_rows)

    def set_playing_rows(self, rows: Iterable[int]) -> None:
        count = self.rowCount()
        wanted = {int(r) for r in rows if 0 <= int(r) < count}
        changed = wanted.symmetric_difference(self._playing_rows)
        if not changed:
            return
        self._playing_rows = wanted
        for row in changed:
            self.refresh_row_style(row)

    def set_playhead_ms(self, pos_ms: int | None) -> list[int]:
        self._last_playhead_ms = None if pos_ms is None else int(pos_ms)
        if pos_ms is None:
            self.set_playing_rows(())
            return []
        pos = int(pos_ms)
        matched = [
            row for row in range(self.rowCount())
            if (
                ((rng := self._effective_row_range(row))[1] > rng[0] and rng[0] <= pos < rng[1])
                or (rng[1] == rng[0] and rng[1] > 0 and pos == rng[0])
            )
        ]
        self.set_playing_rows(matched)
        return matched

    def _recompute_overlaps(self) -> None:
        cur = self._current_row
        wanted: set[int] = set()
        if cur is not None and 0 <= cur < self.rowCount():
            cs, ce = self._effective_row_range(cur)
            if ce > cs:
                for row in range(self.rowCount()):
                    if row == cur:
                        continue
                    rs, re = self._effective_row_range(row)
                    if re > rs and cs < re and rs < ce:
                        wanted.add(row)
        changed = wanted.symmetric_difference(self._overlap_rows)
        if not changed:
            return
        self._overlap_rows = wanted
        for row in changed:
            self.refresh_row_style(row)

    def row_bg_color(self, row: int) -> QColor:
        if row == self._current_row:
            return QColor(CURRENT_BG)
        if row in self._checked:
            return QColor(CHECKED_BG)
        if row in self._playing_rows:
            return QColor(PLAYING_BG)
        return QColor(ROW_ODD_BG if (row % 2 == 1) else ROW_EVEN_BG)

    def row_fg_color(self, row: int, col: int, text: str) -> QColor:
        if row in self._overlap_rows:
            return QColor(OVERLAP_TEXT_COLOR)
        if self._show_actor and col == self._actor_col and (not text or text == "—"):
            return QColor(MUTED_ACTOR_COLOR)
        return QColor(TEXT_COLOR)

    def refresh_row_style(self, row: int) -> None:
        if not (0 <= row < self.rowCount()):
            return
        checked = row in self._checked
        check_item = self.item(row, 0)
        if check_item is not None:
            check_item.setData(CHECK_ROLE, checked)
        brush = QBrush(self.row_bg_color(row))
        for col in range(self._col_count):
            item = self.item(row, col)
            if item is None:
                continue
            item.setBackground(brush)
            if col >= 1:
                fg = self.row_fg_color(row, col, item.text().strip())
                item.setForeground(QBrush(fg))
        self.viewport().update()

    # ------------------------------------------------------------------ 选择 API
    def checked_rows(self) -> list[int]:
        return sorted(self._checked)

    def checked_set(self) -> set[int]:
        return set(self._checked)

    def set_checked_rows(self, rows: Iterable[int], *, emit: bool = True) -> None:
        count = self.rowCount()
        wanted = {int(r) for r in rows if 0 <= int(r) < count}
        changed = wanted.symmetric_difference(self._checked)
        self._checked = wanted
        for row in changed:
            self.refresh_row_style(row)
        self._sync_header_state()
        if emit and changed:
            self.selectionChanged.emit(sorted(self._checked))

    def toggle_row(self, row: int, *, emit: bool = True) -> None:
        if not (0 <= row < self.rowCount()):
            return
        if row in self._checked:
            self._checked.discard(row)
        else:
            self._checked.add(row)
        self.refresh_row_style(row)
        self._sync_header_state()
        if emit:
            self.selectionChanged.emit(sorted(self._checked))

    def clear_checked(self, *, emit: bool = True) -> None:
        self._anchor_row = None
        self.set_checked_rows((), emit=emit)

    def current_row(self) -> int | None:
        return self._current_row

    def set_current_row(self, row: int | None, *, scroll: bool = False,
                        emit: bool = False) -> None:
        if row is not None and not (0 <= row < self.rowCount()):
            row = None
        old = self._current_row
        self._current_row = row
        if old is not None and old != row:
            self.refresh_row_style(old)
        if row is not None:
            self.refresh_row_style(row)
            if scroll:
                item = self.item(row, 0)
                if item is not None:
                    self.scrollToItem(item, QAbstractItemView.PositionAtCenter)
        if row != old:
            self._recompute_overlaps()
        if emit and row is not None and row != old:
            self.currentRowChanged.emit(row)

    def is_long_press_active(self) -> bool:
        return bool(self._long_press_used)

    def stop_interaction(self) -> None:
        was_long = self._long_press_used
        self._long_press.stop()
        self._pressing = False
        self._paint_active = False
        self._long_press_used = False
        self._last_paint_row = -1
        self.viewport().setCursor(Qt.ArrowCursor)
        if was_long:
            self.longPressMultiSelectChanged.emit(False)

    def _sync_header_state(self) -> None:
        total = self.rowCount()
        selected = len(self._checked)
        state = 0
        if total and selected == total:
            state = 1
        elif selected:
            state = 2
        header = self.horizontalHeader()
        if isinstance(header, _CheckHeader):
            header.set_check_state(state)

    def _on_header_section_clicked(self, column: int) -> None:
        if column != 0 or self.rowCount() <= 0:
            return
        total = self.rowCount()
        if len(self._checked) == total:
            self.set_checked_rows((), emit=True)
        else:
            self.set_checked_rows(range(total), emit=True)

    # ------------------------------------------------------------------ 鼠标事件
    def _row_at(self, pos: QPoint) -> int:
        index = self.indexAt(pos)
        return index.row() if index.isValid() else -1

    def _auto_scroll(self, pos: QPoint) -> None:
        bar = self.verticalScrollBar()
        vp = self.viewport()
        if pos.y() < 18:
            bar.setValue(bar.value() - max(6, bar.singleStep()))
        elif pos.y() > vp.height() - 18:
            bar.setValue(bar.value() + max(6, bar.singleStep()))

    def _paint_rows_to(self, row: int) -> None:
        if not self._paint_active:
            return
        start = self._last_paint_row if self._last_paint_row >= 0 else row
        step = 1 if row >= start else -1
        changed = False
        for current in range(start, row + step, step):
            if 0 <= current < self.rowCount():
                was = current in self._checked
                if self._paint_value and not was:
                    self._checked.add(current)
                    self.refresh_row_style(current)
                    changed = True
                elif not self._paint_value and was:
                    self._checked.discard(current)
                    self.refresh_row_style(current)
                    changed = True
        self._last_paint_row = row
        if changed:
            self._sync_header_state()
            self.selectionChanged.emit(sorted(self._checked))

    def _on_long_press(self) -> None:
        if not self._pressing or self._press_moved:
            return
        if self._press_row < 0 or self._press_col == 0:
            return
        self._long_press_used = True
        self._paint_active = True
        self._paint_value = True
        self._last_paint_row = self._press_row
        was = self._press_row in self._checked
        self._checked.add(self._press_row)
        self._anchor_row = self._press_row
        self.refresh_row_style(self._press_row)
        self._sync_header_state()
        self.viewport().setCursor(Qt.CrossCursor)
        if not was:
            self.selectionChanged.emit(sorted(self._checked))
        self.longPressMultiSelectChanged.emit(True)

    def _on_cell_double_clicked(self, row: int, column: int) -> None:
        if column == 0 or self._long_press_used or not (0 <= row < self.rowCount()):
            return
        self.set_current_row(row, emit=False)
        self.rowDoubleClicked.emit(row)

    def mousePressEvent(self, event):  # noqa: N802
        if event.button() == Qt.LeftButton:
            self._long_press.stop()
            pos = event.position().toPoint()
            index = self.indexAt(pos)
            row = index.row() if index.isValid() else -1
            col = index.column() if index.isValid() else -1
            self._pressing = row >= 0
            self._press_row, self._press_col = row, col
            self._press_pos = pos
            self._press_used = False
            self._press_moved = False
            self._long_press_used = False
            self._paint_active = False
            self._last_paint_row = row
            if row >= 0:
                previous_anchor = self._anchor_row
                self._anchor_row = row
                if (event.modifiers() & Qt.ShiftModifier) and previous_anchor is not None:
                    lo, hi = sorted((previous_anchor, row))
                    wanted = set(self._checked) | set(range(lo, hi + 1))
                    self.set_checked_rows(wanted, emit=True)
                    self.set_current_row(row, emit=True)
                    self._press_used = True
                elif col == 0:
                    self.set_current_row(row, emit=False)
                    self.toggle_row(row, emit=True)
                    self._press_used = True
                    self._paint_active = True
                    self._paint_value = row in self._checked
                else:
                    self.set_current_row(row, emit=True)
                    self._long_press.start()
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):  # noqa: N802
        if self._pressing:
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
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):  # noqa: N802
        if event.button() == Qt.LeftButton:
            self._long_press.stop()
            self.viewport().setCursor(Qt.ArrowCursor)
            if self._pressing:
                row = self._press_row
                moved = self._press_moved
                used = self._press_used or self._long_press_used or self._paint_active
                was_long = self._long_press_used
                self._pressing = False
                self._paint_active = False
                self._last_paint_row = -1
                if was_long:
                    self.longPressMultiSelectChanged.emit(False)
                if not moved and not used and row >= 0 and self._press_col != 0:
                    self.rowActivated.emit(row)
        super().mouseReleaseEvent(event)

    def contextMenuEvent(self, event):  # noqa: N802
        row = self.indexAt(event.pos()).row()
        self.rowContextMenuRequested.emit(row, event.globalPos())
