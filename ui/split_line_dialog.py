"""基于 K 音节边界的可视化多刀分行对话框（Step ④）。"""
from __future__ import annotations

import statistics

from PySide6.QtCore import QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QPainter, QPen
from PySide6.QtWidgets import (
    QFrame, QHBoxLayout, QLabel, QLineEdit, QScrollArea,
    QVBoxLayout, QWidget,
)

from core import alignment
from .dialogs import MiuixDialog
from .miuix import MiuixCheckBox
from .widgets import button

_CLAUSE_PARTICLES = frozenset("でにおがはもとへのてよねさかば")
_CLAUSE_PUNCT = frozenset("、。，．！？…・")


def _fmt_ms(ms: int) -> str:
    ms = max(0, int(ms))
    m, rem = divmod(ms, 60_000)
    s, millis = divmod(rem, 1000)
    return f"{m}:{s:02d}.{millis // 10:02d}"


def _default_cut_position(groups: list[dict], line_start_ms: int,
                          selected_unit: int = -1,
                          playhead_ms: int = -1) -> int | None:
    """按优先级推荐默认切点：选中音节 > 内部空白/标点 > 播放头最近 > 句中自然断句 > 时长中点。"""
    if len(groups) < 2:
        return None
    valid_starts = [int(g["start_idx"]) for g in groups[1:]]

    # 1. 当前波形/音节栏选中的音节
    if selected_unit > 0:
        for g in groups[1:]:
            if int(g["start_idx"]) <= selected_unit < int(g["end_idx"]):
                return int(g["start_idx"])

    # 2. 内部空白/停顿音节或句内标点
    best_blank = None
    best_dur = -1
    for gi in range(1, len(groups) - 1):
        g = groups[gi]
        txt = str(g.get("text") or "").strip()
        if g.get("is_blank"):
            dur = int(g.get("dur_cs", 0))
            if dur > best_dur:
                best_dur = dur
                best_blank = int(g["start_idx"])
        elif txt and txt in _CLAUSE_PUNCT:
            return int(groups[gi + 1]["start_idx"])
    if best_blank is not None and best_dur > 0:
        return best_blank

    # 累计时长（厘秒）
    cum_cs = [0]
    for g in groups:
        cum_cs.append(cum_cs[-1] + int(g.get("dur_cs", 0)))
    total_cs = cum_cs[-1]

    # 3. 距离当前播放头最近的切点
    if playhead_ms >= 0:
        line_end_ms = line_start_ms + total_cs * 10
        if line_start_ms < playhead_ms < line_end_ms:
            best_cut = min(
                range(1, len(groups)),
                key=lambda gi: abs((line_start_ms + cum_cs[gi] * 10) - playhead_ms),
            )
            return int(groups[best_cut]["start_idx"])

    # 4. 句中自然分句位（总时长 25%–75% 区间内优先助词或长尾音之后）
    half = total_cs / 2.0
    if total_cs > 0:
        durs = [int(g.get("dur_cs", 0)) for g in groups if not g.get("is_blank")]
        median_dur = statistics.median(durs) if durs else 0.0
        long_thresh = max(35.0, median_dur * 1.35)
        best_scored = None
        for gi in range(1, len(groups)):
            pos_cs = cum_cs[gi]
            if not (0.25 * total_cs <= pos_cs <= 0.75 * total_cs):
                continue
            prev_g = groups[gi - 1]
            prev_text = str(prev_g.get("text") or "").strip()
            prev_dur = int(prev_g.get("dur_cs", 0))
            score = 0
            if prev_text and prev_text[-1] in _CLAUSE_PARTICLES:
                score += 2
            if prev_dur >= long_thresh:
                score += 1
            if score > 0:
                key = (score, -abs(pos_cs - half))
                if best_scored is None or key > best_scored[0]:
                    best_scored = (key, int(groups[gi]["start_idx"]))
        if best_scored is not None:
            return best_scored[1]

    # 5. 总时长中点兜底
    best_gi = min(
        range(1, len(groups)),
        key=lambda gi: abs(cum_cs[gi] - half),
    )
    return int(groups[best_gi]["start_idx"]) if best_gi < len(groups) else valid_starts[0]


class _HorizontalWheelScrollArea(QScrollArea):
    """隐藏横竖滚动条，将鼠标滚轮（纵向/横向）平滑转为左右滚动。"""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)

    def wheelEvent(self, event):  # noqa: N802
        hbar = self.horizontalScrollBar()
        if hbar.maximum() <= hbar.minimum():
            event.ignore()
            return
        pix = event.pixelDelta()
        if not pix.isNull():
            delta = pix.x() if abs(pix.x()) > abs(pix.y()) else pix.y()
            step = int(delta)
        else:
            ang = event.angleDelta()
            delta = ang.x() if abs(ang.x()) > abs(ang.y()) else ang.y()
            step = int(round(delta * 0.4))
            if step == 0 and delta != 0:
                step = 1 if delta > 0 else -1
        if step != 0:
            hbar.setValue(hbar.value() - step)
            event.accept()
            return
        event.ignore()


class _SentenceCutStrip(QWidget):
    """整句连排紧凑切点条：合并注音直接顶在汉字头上，字间悬停/点击切换小巧 ✂ 切点。"""

    cutToggled = Signal(int)

    STRIP_H = 60
    GAP = 14
    PAD_X = 12
    ICON_W = 18
    ICON_H = 20

    def __init__(self, groups: list[dict], parent: QWidget | None = None):
        super().__init__(parent)
        self._groups = list(groups or [])
        self._cuts: set[int] = set()
        self._hover_cut: int | None = None
        self._group_rects: list[QRectF] = []
        self._gap_rects: dict[int, QRectF] = {}
        self._gap_icon_rects: dict[int, QRectF] = {}
        self._gap_centers: list[tuple[int, float]] = []

        self._furi_font = QFont(self.font())
        self._furi_font.setPointSizeF(9.0)
        self._main_font = QFont(self.font())
        self._main_font.setPointSizeF(14.0)
        self._main_font.setBold(True)
        self._dur_font = QFont(self.font())
        self._dur_font.setPointSizeF(8.0)
        self._icon_font = QFont(self.font())
        self._icon_font.setPointSizeF(10.0)

        self.setFixedHeight(self.STRIP_H)
        self.setMouseTracking(True)
        self.setCursor(Qt.ArrowCursor)
        self._compute_layout()

    def set_cuts(self, cuts: set[int]) -> None:
        self._cuts = {int(c) for c in cuts}
        self.update()

    def cut_icon_height(self) -> int:
        return self.ICON_H

    def gap_rects(self) -> dict[int, QRectF]:
        return dict(self._gap_icon_rects)

    def _compute_layout(self) -> None:
        ffm = QFontMetricsF(self._furi_font)
        mfm = QFontMetricsF(self._main_font)
        dfm = QFontMetricsF(self._dur_font)

        self._group_rects.clear()
        self._gap_rects.clear()
        self._gap_icon_rects.clear()
        self._gap_centers.clear()

        x = float(self.PAD_X)
        icon_y = (self.STRIP_H - self.ICON_H) / 2.0
        for gi, g in enumerate(self._groups):
            if gi > 0:
                cut_idx = int(g["start_idx"])
                gap_rect = QRectF(x, 4.0, float(self.GAP), float(self.STRIP_H - 8))
                center_x = x + self.GAP / 2.0
                icon_rect = QRectF(
                    center_x - self.ICON_W / 2.0,
                    icon_y,
                    float(self.ICON_W),
                    float(self.ICON_H),
                )
                self._gap_rects[cut_idx] = gap_rect
                self._gap_icon_rects[cut_idx] = icon_rect
                self._gap_centers.append((cut_idx, center_x))
                x += self.GAP

            is_blank = bool(g.get("is_blank"))
            main_text = "␣" if is_blank else str(g.get("text") or "·")
            furi_text = str(g.get("furi") or "")
            dur_text = f"k{int(g.get('dur_cs', 0))}"

            w = max(
                mfm.horizontalAdvance(main_text),
                ffm.horizontalAdvance(furi_text) if furi_text else 0.0,
                dfm.horizontalAdvance(dur_text),
                20.0,
            ) + 6.0
            self._group_rects.append(QRectF(x, 4.0, w, float(self.STRIP_H - 8)))
            x += w

        total_w = max(240, int(round(x + self.PAD_X)))
        self.setMinimumWidth(total_w)

    def _nearest_cut(self, px: float) -> int | None:
        if not self._gap_centers:
            return None
        return min(self._gap_centers, key=lambda item: abs(item[1] - px))[0]

    def mouseMoveEvent(self, event):  # noqa: N802
        cut = self._nearest_cut(event.position().x())
        if cut != self._hover_cut:
            self._hover_cut = cut
            self.setCursor(Qt.PointingHandCursor if cut is not None else Qt.ArrowCursor)
            self.update()
        super().mouseMoveEvent(event)

    def leaveEvent(self, event):  # noqa: N802
        if self._hover_cut is not None:
            self._hover_cut = None
            self.setCursor(Qt.ArrowCursor)
            self.update()
        super().leaveEvent(event)

    def mousePressEvent(self, event):  # noqa: N802
        if event.button() == Qt.LeftButton:
            cut = self._nearest_cut(event.position().x())
            if cut is not None:
                self.cutToggled.emit(cut)
                event.accept()
                return
        super().mousePressEvent(event)

    def paintEvent(self, event):  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)

        outer = QRectF(0.5, 0.5, self.width() - 1.0, self.height() - 1.0)
        p.setPen(QPen(QColor("#E4E8F0"), 1.0))
        p.setBrush(QColor("#FFFFFF"))
        p.drawRoundedRect(outer, 10.0, 10.0)

        if not self._groups:
            p.end()
            return

        # 交替绘制分段柔和底色，直观呈现分句结果
        p.save()
        p.setClipRect(outer.adjusted(1.0, 1.0, -1.0, -1.0))
        seg_idx = 0
        seg_start_x = 0.0
        for gi, g in enumerate(self._groups):
            if gi > 0 and int(g["start_idx"]) in self._cuts:
                cx = self._gap_centers[gi - 1][1]
                p.fillRect(
                    QRectF(seg_start_x, 0.0, cx - seg_start_x, float(self.height())),
                    QColor("#FFFFFF" if seg_idx % 2 == 0 else "#F2F7FF"),
                )
                seg_start_x = cx
                seg_idx += 1
        p.fillRect(
            QRectF(seg_start_x, 0.0, self.width() - seg_start_x, float(self.height())),
            QColor("#FFFFFF" if seg_idx % 2 == 0 else "#F2F7FF"),
        )
        p.restore()

        # 绘制整句连排字符：顶行注音 + 中行主字 + 底行 k 值
        for gi, g in enumerate(self._groups):
            r = self._group_rects[gi]
            is_blank = bool(g.get("is_blank"))
            furi_text = str(g.get("furi") or "")
            main_text = "␣" if is_blank else str(g.get("text") or "·")
            dur_text = f"k{int(g.get('dur_cs', 0))}"

            if furi_text:
                p.setFont(self._furi_font)
                p.setPen(QColor("#6E7480"))
                p.drawText(QRectF(r.left() - 4, 5.0, r.width() + 8, 13.0),
                           Qt.AlignHCenter | Qt.AlignBottom, furi_text)

            p.setFont(self._main_font)
            p.setPen(QColor("#9AA1AE" if is_blank else "#1E2430"))
            p.drawText(QRectF(r.left() - 2, 18.0, r.width() + 4, 24.0),
                       Qt.AlignCenter, main_text)

            p.setFont(self._dur_font)
            p.setPen(QColor("#9AA1AE"))
            p.drawText(QRectF(r.left() - 2, 42.0, r.width() + 4, 13.0),
                       Qt.AlignHCenter | Qt.AlignTop, dur_text)

        # 绘制字间切点与小巧 ✂ 图标
        for cut_idx, center_x in self._gap_centers:
            active = cut_idx in self._cuts
            hovered = cut_idx == self._hover_cut
            icon_rect = self._gap_icon_rects[cut_idx]
            if active:
                p.setPen(QPen(QColor("#3482FF"), 1.5))
                p.drawLine(center_x, 8.0, center_x, self.height() - 8.0)
                p.setPen(QPen(QColor("#2A72E8"), 1.0))
                p.setBrush(QColor("#3482FF"))
                p.drawRoundedRect(icon_rect, 6.0, 6.0)
                p.setFont(self._icon_font)
                p.setPen(QColor("#FFFFFF"))
                p.drawText(icon_rect, Qt.AlignCenter, "✂")
            elif hovered:
                p.setPen(QPen(QColor("#9BBDFC"), 1.0))
                p.setBrush(QColor("#EAF1FF"))
                p.drawRoundedRect(icon_rect, 6.0, 6.0)
                p.setFont(self._icon_font)
                p.setPen(QColor("#2A6BDB"))
                p.drawText(icon_rect, Qt.AlignCenter, "✂")
            else:
                p.setPen(QPen(QColor("#DCE2EC"), 1.0))
                mid_y = self.height() / 2.0
                p.drawLine(center_x, mid_y - 5.0, center_x, mid_y + 5.0)

        p.end()


class SplitLineKaraokeDialog(MiuixDialog):
    """按 K 音节边界多刀分割歌词行的可视化弹窗。"""

    def __init__(self, line: dict, *, translation: str = "",
                 selected_unit: int = -1, playhead_ms: int = -1,
                 parent=None):
        super().__init__(
            parent,
            title="按 K 音节分割行",
            subtitle="滚轮可左右移动整句，点击字间切开或取消；汉字续读会自动合并到字头上。",
            surface="root",
            resizable=True,
        )
        self.resize(820, 560)
        self.setMinimumSize(680, 460)
        self._line = line or {}
        self._units = list(self._line.get("units") or [])
        self._line_start = int(self._line.get("start", 0))
        self._groups = alignment.k_unit_groups(self._units)
        raw_trans = str(translation or self._line.get("translation") or "")
        _ts, clean_trans = alignment.parse_timestamp(raw_trans)
        self._base_translation = clean_trans
        self._cuts: set[int] = set()
        self._manual_translations: dict[int, str] = (
            {0: self._base_translation} if self._base_translation else {}
        )
        self._trans_edits: list[QLineEdit] = []

        rec = _default_cut_position(
            self._groups, self._line_start, selected_unit, playhead_ms)
        if rec is not None:
            self._cuts.add(rec)

        self._build_ui()
        self._strip.set_cuts(self._cuts)
        self._rebuild_preview()

    def _build_ui(self) -> None:
        strip_card = QFrame()
        strip_card.setObjectName("DialogCard")
        sc_lay = QVBoxLayout(strip_card)
        sc_lay.setContentsMargins(12, 10, 12, 10)
        sc_lay.setSpacing(6)

        sc_lbl = QLabel("整句切点条（滚轮左右移动 · 点击字间切开或取消）")
        sc_lbl.setStyleSheet("font-size: 12px; font-weight: 600; color: #2A2F3A;")
        sc_lay.addWidget(sc_lbl)

        self._strip_scroll = _HorizontalWheelScrollArea()
        self._strip_scroll.setFixedHeight(64)
        self._strip = _SentenceCutStrip(self._groups)
        self._strip.cutToggled.connect(self._toggle_cut)
        self._strip_scroll.setWidget(self._strip)
        sc_lay.addWidget(self._strip_scroll)

        sc_ctrl = QHBoxLayout()
        sc_ctrl.setContentsMargins(0, 0, 0, 0)
        sc_ctrl.setSpacing(8)
        self.chk_trim_blanks = MiuixCheckBox("自动裁去分段边界的空白/停顿音节")
        self.chk_trim_blanks.setChecked(True)
        self.chk_trim_blanks.toggled.connect(lambda _c: self._rebuild_preview())
        sc_ctrl.addWidget(self.chk_trim_blanks)
        sc_ctrl.addStretch(1)
        self.btn_clear_cuts = button("清空切点", "Secondary")
        self.btn_clear_cuts.setFixedHeight(26)
        self.btn_clear_cuts.clicked.connect(self._clear_cuts)
        sc_ctrl.addWidget(self.btn_clear_cuts)
        sc_lay.addLayout(sc_ctrl)
        self.body.addWidget(strip_card)

        prev_card = QFrame()
        prev_card.setObjectName("DialogCard")
        pv_lay = QVBoxLayout(prev_card)
        pv_lay.setContentsMargins(12, 10, 12, 10)
        pv_lay.setSpacing(6)

        pv_head = QHBoxLayout()
        pv_head.setContentsMargins(0, 0, 0, 0)
        pv_head.setSpacing(10)
        pv_lbl = QLabel("分割结果预览（手动填写各段翻译）")
        pv_lbl.setStyleSheet("font-size: 12px; font-weight: 600; color: #2A2F3A;")
        pv_head.addWidget(pv_lbl)
        if self._base_translation:
            ref_lbl = QLabel(f"原译：{self._base_translation}")
            ref_lbl.setTextInteractionFlags(Qt.TextSelectableByMouse)
            ref_lbl.setStyleSheet("font-size: 11.5px; color: #6E7480;")
            pv_head.addWidget(ref_lbl, 1)
        else:
            pv_head.addStretch(1)
        pv_lay.addLayout(pv_head)

        self._preview_scroll = QScrollArea()
        self._preview_scroll.setWidgetResizable(True)
        self._preview_scroll.setFrameShape(QFrame.NoFrame)
        self._preview_scroll.setMinimumHeight(240)
        self._preview_host = QWidget()
        self._preview_layout = QVBoxLayout(self._preview_host)
        self._preview_layout.setContentsMargins(0, 0, 0, 0)
        self._preview_layout.setSpacing(4)
        self._preview_scroll.setWidget(self._preview_host)
        pv_lay.addWidget(self._preview_scroll, 1)
        self.body.addWidget(prev_card, 1)

        foot = QHBoxLayout()
        foot.setSpacing(8)
        foot.addStretch(1)
        self.btn_cancel = button("取消", "Secondary")
        self.btn_cancel.clicked.connect(self.reject)
        self.btn_ok = button("确认分割", "Primary")
        self.btn_ok.clicked.connect(self.accept)
        foot.addWidget(self.btn_cancel)
        foot.addWidget(self.btn_ok)
        self.body.addLayout(foot)

    def _toggle_cut(self, unit_idx: int) -> None:
        if unit_idx in self._cuts:
            self._cuts.remove(unit_idx)
        else:
            self._cuts.add(unit_idx)
        self._strip.set_cuts(self._cuts)
        self._rebuild_preview()

    def _clear_cuts(self) -> None:
        self._cuts.clear()
        self._strip.set_cuts(self._cuts)
        self._rebuild_preview()

    def _on_trans_edited(self, seg_idx: int, text: str) -> None:
        self._manual_translations[seg_idx] = text

    def _segments(self) -> list[dict]:
        cuts = sorted(self._cuts)
        boundaries = [0] + cuts + [len(self._units)]
        cum_cs = [0]
        for u in self._units:
            cum_cs.append(cum_cs[-1] + max(0, int(u.get("dur", 0))))
        trim = self.chk_trim_blanks.isChecked()
        segs: list[dict] = []
        for seg_i in range(len(boundaries) - 1):
            lo, hi = boundaries[seg_i], boundaries[seg_i + 1]
            if trim:
                while lo < hi and alignment._is_blank_unit(self._units[lo]):
                    lo += 1
                while hi > lo and alignment._is_blank_unit(self._units[hi - 1]):
                    hi -= 1
            if lo >= hi:
                continue
            seg_units = self._units[lo:hi]
            annotated = alignment.units_to_annotated_text(seg_units)
            segs.append({
                "start": self._line_start + cum_cs[lo] * 10,
                "end": self._line_start + cum_cs[hi] * 10,
                "plain": alignment.plain_text(annotated),
                "annotated": annotated,
            })
        return segs

    def _rebuild_preview(self) -> None:
        self._trans_edits.clear()
        while self._preview_layout.count():
            item = self._preview_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()

        segs = self._segments()
        for i, seg in enumerate(segs):
            row = QFrame()
            row.setStyleSheet(
                "QFrame { background: #F7F9FC; border: 1px solid #EAEDF3; border-radius: 8px; }"
            )
            rl = QHBoxLayout(row)
            rl.setContentsMargins(10, 4, 10, 4)
            rl.setSpacing(8)

            meta = QLabel(f"#{i + 1}  {_fmt_ms(seg['start'])} → {_fmt_ms(seg['end'])}")
            meta.setFixedWidth(150)
            meta.setStyleSheet("font-size: 11px; color: #6E7480; border: none; background: transparent;")
            rl.addWidget(meta)

            txt = QLabel(seg["plain"] or "（空行）")
            txt.setStyleSheet(
                "font-size: 12.5px; font-weight: 600; color: #1E2430; border: none; background: transparent;"
            )
            rl.addWidget(txt, 1)

            edit = QLineEdit()
            edit.setPlaceholderText("手动填写此段翻译（可选）")
            edit.setStyleSheet(
                "QLineEdit { padding: 3px 9px; font-size: 12px; border-radius: 8px; "
                "min-height: 22px; max-height: 26px; background: #FFFFFF; "
                "border: 1px solid #E2E6EE; color: #1E2430; }"
                "QLineEdit:focus { border: 1px solid #9BBDFC; }"
            )
            edit.setMinimumWidth(240)
            edit.setMaximumWidth(320)
            if i in self._manual_translations:
                edit.setText(self._manual_translations[i])
            edit.textEdited.connect(lambda val, idx=i: self._on_trans_edited(idx, val))
            self._trans_edits.append(edit)
            rl.addWidget(edit)
            self._preview_layout.addWidget(row)

        self._preview_layout.addStretch(1)
        can_confirm = len(segs) >= 2 and bool(self._cuts)
        self.btn_ok.setEnabled(can_confirm)
        if can_confirm:
            self.btn_ok.setText(f"确认分割（分为 {len(segs)} 行）")
        else:
            self.btn_ok.setText("确认分割")

    def result_cuts(self) -> list[int]:
        return sorted(self._cuts)

    def result_translations(self) -> list[str]:
        return [ed.text() for ed in self._trans_edits]

    def trim_boundary_blanks(self) -> bool:
        return bool(self.chk_trim_blanks.isChecked())
