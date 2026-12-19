"""Aegisub 风格单样式编辑器。"""
from __future__ import annotations

from PySide6.QtCore import QPointF, QRect, Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontDatabase, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QButtonGroup, QCheckBox, QComboBox, QGridLayout, QGroupBox, QHBoxLayout,
    QLabel, QLineEdit, QPushButton, QSizePolicy, QVBoxLayout, QWidget,
)

from core import colors
from . import dialogs
from .color_picker import ColorPickerDialog, _checkerboard, configure_spin
from .fonts import ass_font_base
from .miuix import MiuixCheckBox, MiuixComboBox, MiuixDoubleSpinBox, MiuixSpinBox
from .widgets import button


class ColorSwatch(QWidget):
    colorChanged = Signal()

    def __init__(self, title: str, ass_value: str, parent=None):
        super().__init__(parent)
        self._title = title
        self._ass = ass_value or "&H00FFFFFF&"
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(4)
        label = QLabel(title)
        label.setAlignment(Qt.AlignCenter)
        label.setStyleSheet("color:#5F6673; font-size:11px;")
        lay.addWidget(label)
        self.button = QPushButton()
        self.button.setFixedHeight(34)
        self.button.setCursor(Qt.PointingHandCursor)
        self.button.clicked.connect(self._pick)
        lay.addWidget(self.button)
        self._sync()

    def ass(self) -> str:
        return self._ass

    def qcolor(self) -> QColor:
        return colors.ass_to_qcolor(self._ass)

    def _sync(self) -> None:
        c = self.qcolor()
        rgba = f"rgba({c.red()},{c.green()},{c.blue()},{c.alpha()})"
        self.button.setStyleSheet(
            f"QPushButton {{ background:{rgba}; border:1px solid #BFC5D0;"
            " border-radius:6px; }")
        self.button.setToolTip(f"{colors.ass_display(self._ass)}  {self._ass}")

    def set_qcolor(self, color: QColor) -> None:
        self._ass = colors.qcolor_to_ass(color)
        self._sync()

    def _pick(self) -> None:
        picked = ColorPickerDialog.get_color(self, self.qcolor())
        if picked is None:
            return
        self.set_qcolor(picked)
        self.colorChanged.emit()


class AlignRadio(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        grid = QGridLayout(self)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setSpacing(3)
        self.group = QButtonGroup(self)
        self.group.setExclusive(True)
        for value in range(1, 10):
            row = 2 - (value - 1) // 3
            col = (value - 1) % 3
            btn = QPushButton(str(value))
            btn.setCheckable(True)
            btn.setFixedSize(30, 27)
            btn.setStyleSheet(
                "QPushButton { border:1px solid #C9CED8; border-radius:4px;"
                " background:white; font-size:11px; }"
                "QPushButton:checked { background:#3482FF; color:white;"
                " border-color:#3482FF; }")
            self.group.addButton(btn, value)
            grid.addWidget(btn, row, col)
        self.group.button(2).setChecked(True)

    def set_value(self, value: int) -> None:
        button = self.group.button(max(1, min(9, int(value))))
        if button is not None:
            button.setChecked(True)

    def value(self) -> int:
        checked = self.group.checkedId()
        return checked if 1 <= checked <= 9 else 2


class StylePreview(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._values: dict = {}
        self._text = "Aegisub\\N0123 月語"
        self._bg: QColor | None = None
        self.setMinimumHeight(190)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)

    def set_style(self, values: dict) -> None:
        self._values = dict(values)
        self.update()

    def set_text(self, text: str) -> None:
        self._text = text or "Aegisub"
        self.update()

    def set_background(self, color: QColor | None) -> None:
        self._bg = color
        self.update()

    @staticmethod
    def _ass_bool(val) -> bool:
        try:
            return int(float(str(val or "0"))) != 0
        except (TypeError, ValueError):
            return False

    def paintEvent(self, event):  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        rect = self.rect().adjusted(1, 1, -1, -1)
        _checkerboard(p, rect, 12)
        if self._bg is not None:
            p.setPen(Qt.NoPen)
            p.setBrush(self._bg)
            p.drawRect(rect)
            p.setBrush(Qt.NoBrush)
        v = self._values
        font = ass_font_base(str(v.get("Fontname") or "Arial"))
        font.setBold(self._ass_bool(v.get("Bold")))
        font.setItalic(self._ass_bool(v.get("Italic")))
        font.setUnderline(self._ass_bool(v.get("Underline")))
        font.setStrikeOut(self._ass_bool(v.get("StrikeOut")))
        try:
            spacing = float(str(v.get("Spacing") or 0))
        except ValueError:
            spacing = 0.0
        if spacing:
            font.setLetterSpacing(QFont.AbsoluteSpacing, spacing)
        try:
            base_size = max(2.0, float(str(v.get("Fontsize") or 48)))
        except ValueError:
            base_size = 48.0
        try:
            sx = max(0.05, float(str(v.get("ScaleX") or 100)) / 100.0)
        except ValueError:
            sx = 1.0
        try:
            sy = max(0.05, float(str(v.get("ScaleY") or 100)) / 100.0)
        except ValueError:
            sy = 1.0
        try:
            angle = float(str(v.get("Angle") or 0))
        except ValueError:
            angle = 0.0
        text = str(self._text or "").replace("\\N", "\n").replace("\\n", "\n")
        p.setFont(font)
        cap = min(base_size * 0.72, 68.0)
        path = QPainterPath()
        for size in (cap, cap * 0.82, cap * 0.65,
                     cap * 0.48, max(8.0, cap * 0.32)):
            font.setPointSizeF(size)
            p.setFont(font)
            path = QPainterPath()
            y = 0.0
            max_w = 0.0
            for line in text.split("\n"):
                tp = QPainterPath()
                tp.addText(0, y, font, line)
                path.addPath(tp)
                max_w = max(max_w, tp.boundingRect().width())
                y += p.fontMetrics().height()
            if (max_w * sx <= rect.width() - 48
                    and path.boundingRect().height() * sy <= rect.height() - 36):
                break
        bounds = path.boundingRect()
        p.save()
        p.translate(rect.center())
        if angle:
            p.rotate(-angle)
        p.scale(sx, sy)
        p.translate(-bounds.width() / 2 - bounds.left(),
                    -bounds.height() / 2 - bounds.top())
        try:
            outline = max(0.0, float(str(v.get("Outline") or 0)))
        except ValueError:
            outline = 0.0
        try:
            shadow = max(0.0, float(str(v.get("Shadow") or 0)))
        except ValueError:
            shadow = 0.0
        border_style = str(v.get("BorderStyle") or "1")
        if border_style == "3":
            pad = max(2.0, outline)
            box_rect = bounds.adjusted(-pad, -pad, pad, pad)
            if shadow:
                p.fillRect(box_rect.translated(shadow, shadow),
                           colors.ass_to_qcolor(v.get("BackColour") or "&H80000000&"))
            p.fillRect(box_rect, colors.ass_to_qcolor(
                v.get("OutlineColour") or "&H00000000&"))
        else:
            if shadow:
                p.save()
                p.translate(shadow, shadow)
                p.fillPath(path, colors.ass_to_qcolor(
                    v.get("BackColour") or "&H80000000&"))
                p.restore()
            if outline:
                pen = QPen(colors.ass_to_qcolor(
                    v.get("OutlineColour") or "&H00000000&"),
                    outline * 2.0, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
                p.strokePath(path, pen)
        p.fillPath(path, colors.ass_to_qcolor(
            v.get("PrimaryColour") or "&H00FFFFFF&"))
        p.restore()
        p.end()


class StyleEditorDialog(dialogs.MiuixDialog):
    def __init__(self, values: dict, parent=None, on_apply=None,
                 preview_text: str = "Aegisub\\N0123 月語",
                 scope: str = ""):
        self._scope = str(scope or "").strip()
        super().__init__(
            parent,
            title="样式编辑器",
            subtitle=f"作用范围：{self._scope}" if self._scope else "",
            surface="root",
            resizable=True,
        )
        self.resize(960, 590)
        self._original = dict(values)
        self._values = dict(values)
        self._on_apply = on_apply
        self._preview_bg: QColor | None = None
        self._updating = True
        self._build(preview_text)
        self._load_values(values)
        self._updating = False
        self._values = self.values()
        self._update_preview()

    def _build(self, preview_text: str) -> None:
        body = QHBoxLayout()
        body.setSpacing(10)

        left = QVBoxLayout()
        left.setSpacing(8)
        left.addWidget(QLabel("样式名称"))
        self.name_edit = QLineEdit()
        left.addWidget(self.name_edit)

        font_box = QGroupBox("字体")
        fg = QGridLayout(font_box)
        fg.setHorizontalSpacing(8)
        fg.setVerticalSpacing(6)
        self.font_combo = MiuixComboBox()
        self.font_combo.setEditable(True)
        self.font_combo.setInsertPolicy(QComboBox.NoInsert)
        self.font_combo.addItems(sorted(QFontDatabase.families()))
        completer = self.font_combo.completer()
        if completer is not None:
            completer.setFilterMode(Qt.MatchContains)
            completer.setCaseSensitivity(Qt.CaseInsensitive)
        self.size_spin = configure_spin(MiuixDoubleSpinBox(), 104)
        self.size_spin.setRange(1, 500)
        self.size_spin.setDecimals(2)
        fg.addWidget(self.font_combo, 0, 0, 1, 2)
        fg.addWidget(self.size_spin, 0, 2)
        self.bold = MiuixCheckBox("粗体(B)")
        self.italic = MiuixCheckBox("斜体(I)")
        self.underline = MiuixCheckBox("下划线(U)")
        self.strike = MiuixCheckBox("删除线(S)")
        checks = QHBoxLayout()
        checks.setSpacing(12)
        for box in (self.bold, self.italic, self.underline, self.strike):
            checks.addWidget(box)
        checks.addStretch(1)
        fg.addLayout(checks, 1, 0, 1, 3)
        left.addWidget(font_box)

        color_box = QGroupBox("颜色")
        cg = QGridLayout(color_box)
        cg.setHorizontalSpacing(8)
        cg.setVerticalSpacing(4)
        self.colors = {
            "PrimaryColour": ColorSwatch("主要颜色", self._values.get("PrimaryColour", "&H00FFFFFF&")),
            "SecondaryColour": ColorSwatch("次要颜色", self._values.get("SecondaryColour", "&H000000FF&")),
            "OutlineColour": ColorSwatch("描边", self._values.get("OutlineColour", "&H00000000&")),
            "BackColour": ColorSwatch("阴影", self._values.get("BackColour", "&H80000000&")),
        }
        for col, (key, widget) in enumerate(self.colors.items()):
            cg.addWidget(widget, 0, col)
        left.addWidget(color_box)

        bottom = QHBoxLayout()
        bottom.setSpacing(10)
        margin_box = QGroupBox("边距")
        mg = QGridLayout(margin_box)
        self.margin_l = configure_spin(MiuixSpinBox(), 78)
        self.margin_r = configure_spin(MiuixSpinBox(), 78)
        self.margin_v = configure_spin(MiuixSpinBox(), 78)
        for spin in (self.margin_l, self.margin_r, self.margin_v):
            spin.setRange(0, 9999)
        mg.addWidget(QLabel("左"), 0, 0); mg.addWidget(self.margin_l, 0, 1)
        mg.addWidget(QLabel("右"), 0, 2); mg.addWidget(self.margin_r, 0, 3)
        mg.addWidget(QLabel("垂直"), 1, 0); mg.addWidget(self.margin_v, 1, 1)
        bottom.addWidget(margin_box, 1)
        align_box = QGroupBox("对齐")
        ag = QHBoxLayout(align_box)
        self.align = AlignRadio()
        ag.addWidget(self.align)
        bottom.addWidget(align_box)
        left.addLayout(bottom)
        left.addStretch(1)
        body.addLayout(left, 4)

        right = QVBoxLayout()
        right.setSpacing(8)
        outline_box = QGroupBox("描边")
        og = QGridLayout(outline_box)
        self.outline_spin = configure_spin(MiuixDoubleSpinBox(), 100)
        self.outline_spin.setRange(0, 50)
        self.outline_spin.setDecimals(2)
        self.shadow_spin = configure_spin(MiuixDoubleSpinBox(), 100)
        self.shadow_spin.setRange(0, 50)
        self.shadow_spin.setDecimals(2)
        self.border_style = MiuixComboBox()
        self.border_style.addItem("描边", "1")
        self.border_style.addItem("不透明背景框", "3")
        og.addWidget(QLabel("边框"), 0, 0); og.addWidget(self.outline_spin, 0, 1)
        og.addWidget(QLabel("阴影"), 0, 2); og.addWidget(self.shadow_spin, 0, 3)
        og.addWidget(QLabel("边框样式"), 1, 0); og.addWidget(self.border_style, 1, 1, 1, 3)
        right.addWidget(outline_box)

        misc_box = QGroupBox("杂项")
        mg2 = QGridLayout(misc_box)
        self.scale_x = configure_spin(MiuixDoubleSpinBox(), 100)
        self.scale_y = configure_spin(MiuixDoubleSpinBox(), 100)
        self.angle = configure_spin(MiuixDoubleSpinBox(), 100)
        self.spacing = configure_spin(MiuixDoubleSpinBox(), 100)
        for spin in (self.scale_x, self.scale_y):
            spin.setRange(0, 500)
            spin.setDecimals(2)
            spin.setSuffix(" %")
        self.angle.setRange(-360, 360)
        self.angle.setDecimals(2)
        self.spacing.setRange(-100, 200)
        self.spacing.setDecimals(3)
        self.encoding = MiuixComboBox()
        for label, value in (
                ("0 - 自动", "0"), ("1 - 默认", "1"),
                ("128 - Shift_JIS", "128"), ("134 - GB2312", "134"),
                ("136 - Big5", "136"), ("162 - Turkish", "162"),
                ("163 - Vietnamese", "163"), ("177 - Hebrew", "177"),
                ("178 - Arabic", "178"), ("204 - Cyrillic", "204"),
                ("222 - Thai", "222"), ("238 - 中欧", "238"),
                ("255 - UTF-8", "255")):
            self.encoding.addItem(label, value)
        mg2.addWidget(QLabel("水平缩放"), 0, 0); mg2.addWidget(self.scale_x, 0, 1)
        mg2.addWidget(QLabel("垂直缩放"), 0, 2); mg2.addWidget(self.scale_y, 0, 3)
        mg2.addWidget(QLabel("旋转"), 1, 0); mg2.addWidget(self.angle, 1, 1)
        mg2.addWidget(QLabel("间距"), 1, 2); mg2.addWidget(self.spacing, 1, 3)
        mg2.addWidget(QLabel("编码"), 2, 0); mg2.addWidget(self.encoding, 2, 1, 1, 3)
        right.addWidget(misc_box)

        preview_box = QGroupBox("预览")
        pv = QVBoxLayout(preview_box)
        self.preview = StylePreview()
        pv.addWidget(self.preview, 1)
        prow = QHBoxLayout()
        self.preview_text = QLineEdit(preview_text)
        self.preview_bg = QPushButton("背景色")
        self.preview_bg.setFixedHeight(28)
        self.preview_bg.clicked.connect(self._pick_preview_bg)
        prow.addWidget(self.preview_text, 1)
        prow.addWidget(self.preview_bg)
        pv.addLayout(prow)
        right.addWidget(preview_box, 1)
        body.addLayout(right, 6)
        self.body.addLayout(body, 1)

        bottom_buttons = QHBoxLayout()
        bottom_buttons.setSpacing(8)
        bottom_buttons.addStretch(1)
        self.btn_cancel = button("取消", "Secondary")
        self.btn_apply = button("应用", "Secondary")
        self.btn_ok = button("确认", "Primary")
        self.btn_ok.setDefault(True)
        bottom_buttons.addWidget(self.btn_cancel)
        bottom_buttons.addWidget(self.btn_apply)
        bottom_buttons.addWidget(self.btn_ok)
        self.body.addLayout(bottom_buttons)
        self.btn_ok.clicked.connect(self._confirm)
        self.btn_cancel.clicked.connect(self.reject)
        self.btn_apply.clicked.connect(self._apply)
        self.preview_text.textChanged.connect(self.preview.set_text)
        self.preview_text.setText(preview_text)
        for box in (self.bold, self.italic, self.underline, self.strike):
            box.stateChanged.connect(self._update_preview)
        self.font_combo.currentTextChanged.connect(self._update_preview)
        for spin in (self.size_spin, self.outline_spin, self.shadow_spin,
                     self.scale_x, self.scale_y, self.angle, self.spacing):
            spin.valueChanged.connect(self._update_preview)
        self.border_style.currentIndexChanged.connect(self._update_preview)
        self.align.group.idClicked.connect(self._update_preview)
        for _key, swatch in self.colors.items():
            swatch.colorChanged.connect(self._update_preview)
        self.preview.set_text(preview_text)

    def _load_values(self, values: dict) -> None:
        self._updating = True
        self.name_edit.setText(values.get("Name") or "")
        self._set_font_name(values.get("Fontname") or "Arial")
        self._set_float(self.size_spin, values.get("Fontsize"), 48)
        self.bold.setChecked(StylePreview._ass_bool(values.get("Bold")))
        self.italic.setChecked(StylePreview._ass_bool(values.get("Italic")))
        self.underline.setChecked(StylePreview._ass_bool(values.get("Underline")))
        self.strike.setChecked(StylePreview._ass_bool(values.get("StrikeOut")))
        for key, swatch in self.colors.items():
            swatch._ass = values.get(key) or swatch.ass()
            swatch._sync()
        self._set_float(self.outline_spin, values.get("Outline"), 2)
        self._set_float(self.shadow_spin, values.get("Shadow"), 2)
        index = self.border_style.findData(values.get("BorderStyle") or "1")
        self.border_style.setCurrentIndex(max(0, index))
        self.align.set_value(self._int(values.get("Alignment"), 2))
        self._set_int(self.margin_l, values.get("MarginL"), 0)
        self._set_int(self.margin_r, values.get("MarginR"), 0)
        self._set_int(self.margin_v, values.get("MarginV"), 0)
        self._set_float(self.scale_x, values.get("ScaleX"), 100)
        self._set_float(self.scale_y, values.get("ScaleY"), 100)
        self._set_float(self.angle, values.get("Angle"), 0)
        self._set_float(self.spacing, values.get("Spacing"), 0)
        idx = self.encoding.findData(values.get("Encoding") or "1")
        if idx < 0:
            self.encoding.addItem(f"{values.get('Encoding')} - 自定义",
                                  values.get("Encoding") or "1")
            idx = self.encoding.count() - 1
        self.encoding.setCurrentIndex(max(0, idx))
        self._updating = False
        self._update_preview()

    def _set_font_name(self, name: str) -> None:
        """字体不在系统列表时也保留原始字符串，绝不回退到 Tahoma。"""
        name = str(name or "Arial").strip() or "Arial"
        index = -1
        for i in range(self.font_combo.count()):
            if self.font_combo.itemText(i).strip() == name:
                index = i
                break
        if index < 0:
            self.font_combo.insertItem(0, name)
            index = 0
        self.font_combo.setCurrentIndex(index)
        line_edit = self.font_combo.lineEdit()
        if line_edit is not None:
            line_edit.setText(name)
            line_edit.setCursorPosition(0)

    @staticmethod
    def _set_float(spin: MiuixDoubleSpinBox, value, default: float) -> None:
        try:
            spin.setValue(float(str(value)))
        except (TypeError, ValueError):
            spin.setValue(default)

    @staticmethod
    def _set_int(spin: MiuixSpinBox, value, default: int) -> None:
        try:
            spin.setValue(int(float(str(value))))
        except (TypeError, ValueError):
            spin.setValue(default)

    @staticmethod
    def _int(value, default: int) -> int:
        try:
            return int(float(str(value)))
        except (TypeError, ValueError):
            return default

    def values(self) -> dict:
        values = dict(self._values)
        values["Name"] = self.name_edit.text().strip()
        font_name = self.font_combo.currentText().strip()
        values["Fontname"] = font_name or str(
            self._values.get("Fontname") or "Arial")
        values["Fontsize"] = f"{self.size_spin.value():g}"
        values["Bold"] = "-1" if self.bold.isChecked() else "0"
        values["Italic"] = "-1" if self.italic.isChecked() else "0"
        values["Underline"] = "-1" if self.underline.isChecked() else "0"
        values["StrikeOut"] = "-1" if self.strike.isChecked() else "0"
        for key, swatch in self.colors.items():
            values[key] = swatch.ass()
        values["Outline"] = f"{self.outline_spin.value():g}"
        values["Shadow"] = f"{self.shadow_spin.value():g}"
        values["BorderStyle"] = self.border_style.currentData() or "1"
        values["Alignment"] = str(self.align.value())
        values["MarginL"] = str(self.margin_l.value())
        values["MarginR"] = str(self.margin_r.value())
        values["MarginV"] = str(self.margin_v.value())
        values["ScaleX"] = f"{self.scale_x.value():g}"
        values["ScaleY"] = f"{self.scale_y.value():g}"
        values["Angle"] = f"{self.angle.value():g}"
        values["Spacing"] = f"{self.spacing.value():g}"
        values["Encoding"] = self.encoding.currentData() or "1"
        return values

    def _update_preview(self) -> None:
        if self._updating:
            return
        self.preview.set_style(self.values())

    def _pick_preview_bg(self) -> None:
        picked = ColorPickerDialog.get_color(self, self._preview_bg or QColor("#202020"))
        if picked is None:
            return
        picked.setAlpha(255)
        self._preview_bg = picked
        self.preview.set_background(picked)
        self.preview_bg.setStyleSheet(
            f"QPushButton {{ background:{picked.name()}; color:white;"
            " border:1px solid #BFC5D0; border-radius:5px; }")

    def _apply(self) -> bool:
        values = self.values()
        name = values.get("Name") or ""
        if not name:
            dialogs.show_warning(self, "样式编辑器", "样式名称不能为空")
            return False
        if "," in name or "\n" in name or "\r" in name:
            dialogs.show_warning(self, "样式编辑器", "样式名称不能包含英文逗号或换行符")
            return False
        if self._on_apply is not None:
            if self._on_apply(dict(values)) is False:
                return False
        self._values = values
        return True

    def _confirm(self) -> None:
        if self._apply():
            self.accept()

    def _has_unsaved_values(self) -> bool:
        try:
            return self.values() != dict(self._values)
        except Exception:  # noqa: BLE001
            return True

    def reject(self) -> None:  # noqa: N802
        # 关闭前确认未应用的修改，避免丢失。
        if self._has_unsaved_values():
            choice = dialogs.ask_choice(
                self, "样式编辑器", "样式有未应用的修改，是否应用？",
                [("cancel", "取消", "Ghost"),
                 ("discard", "不保存", "Secondary"),
                 ("save", "保存并关闭", "Primary")])
            if choice == "save":
                if self._apply():
                    self.accept()
                return
            if choice != "discard":
                return
        super().reject()
