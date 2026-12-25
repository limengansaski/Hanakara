"""ASS 颜色（&HAABBGGRR&）与 Qt QColor（或无 Qt 时的轻量回退）的双向转换。"""
from __future__ import annotations

import re

try:
    from PySide6.QtGui import QColor  # type: ignore[import-not-found]
except ImportError:
    class QColor:  # type: ignore[no-redef]
        """无 PySide6 环境（如 Android / 纯 Python 核心）下的轻量 QColor 兼容实现。"""

        HexRgb = 0

        def __init__(self, *args):
            self._valid = False
            self._r = self._g = self._b = 0
            self._a = 255
            if len(args) == 1:
                arg = args[0]
                if isinstance(arg, QColor):
                    self._r, self._g, self._b, self._a = arg._r, arg._g, arg._b, arg._a
                    self._valid = arg._valid
                elif isinstance(arg, str):
                    self._parse_str(arg)
            elif len(args) in (3, 4):
                try:
                    r, g, b = int(args[0]), int(args[1]), int(args[2])
                    a = int(args[3]) if len(args) == 4 else 255
                    if all(0 <= v <= 255 for v in (r, g, b, a)):
                        self._r, self._g, self._b, self._a = r, g, b, a
                        self._valid = True
                except (TypeError, ValueError):
                    pass

        def _parse_str(self, s: str) -> None:
            s = s.strip()
            m = re.match(r"^#([0-9A-Fa-f]{6}|[0-9A-Fa-f]{8}|[0-9A-Fa-f]{3})$", s)
            if not m:
                return
            h = m.group(1)
            if len(h) == 3:
                self._r = int(h[0] * 2, 16)
                self._g = int(h[1] * 2, 16)
                self._b = int(h[2] * 2, 16)
                self._a = 255
            elif len(h) == 6:
                self._r = int(h[0:2], 16)
                self._g = int(h[2:4], 16)
                self._b = int(h[4:6], 16)
                self._a = 255
            else:  # Qt #AARRGGBB
                self._a = int(h[0:2], 16)
                self._r = int(h[2:4], 16)
                self._g = int(h[4:6], 16)
                self._b = int(h[6:8], 16)
            self._valid = True

        def isValid(self) -> bool:
            return self._valid

        def red(self) -> int:
            return self._r

        def green(self) -> int:
            return self._g

        def blue(self) -> int:
            return self._b

        def alpha(self) -> int:
            return self._a

        def setAlpha(self, a: int) -> None:
            self._a = max(0, min(255, int(a)))

        def name(self, _fmt: int = HexRgb) -> str:
            return f"#{self._r:02x}{self._g:02x}{self._b:02x}"

        def __eq__(self, other: object) -> bool:
            if not isinstance(other, QColor):
                return NotImplemented
            return (self._valid, self._r, self._g, self._b, self._a) == (
                other._valid, other._r, other._g, other._b, other._a
            )

        def __repr__(self) -> str:
            return f"QColor({self._r}, {self._g}, {self._b}, {self._a})"


_ASS_RE = re.compile(r"^&?H([0-9A-Fa-f]{6}|[0-9A-Fa-f]{8})&?$")


def ass_to_qcolor(value: str, fallback: str = "&H00FFFFFF&") -> QColor:
    """ASS 颜色 → QColor。6 位视为 BBGGRR + alpha=00，即不透明。"""
    text = str(value or "").strip()
    match = _ASS_RE.match(text)
    if not match:
        if text == fallback:
            return QColor(255, 255, 255, 255)
        match = _ASS_RE.match(str(fallback or ""))
        if not match:
            return QColor(255, 255, 255, 255)
    digits = match.group(1)
    if len(digits) == 6:
        alpha, bb, gg, rr = "00", digits[0:2], digits[2:4], digits[4:6]
    else:
        alpha, bb, gg, rr = digits[0:2], digits[2:4], digits[4:6], digits[6:8]
    try:
        return QColor(int(rr, 16), int(gg, 16), int(bb, 16),
                      255 - int(alpha, 16))
    except ValueError:
        return QColor(255, 255, 255, 255)


def qcolor_to_ass(color: QColor | str) -> str:
    qc = QColor(color) if not isinstance(color, QColor) else color
    if not qc.isValid():
        qc = QColor(255, 255, 255, 255)
    alpha = max(0, min(255, 255 - qc.alpha()))  # ASS 00=不透明
    return (f"&H{alpha:02X}{qc.blue():02X}{qc.green():02X}"
            f"{qc.red():02X}&")


def ass_display(value: str) -> str:
    qc = ass_to_qcolor(value)
    return f"#{qc.red():02X}{qc.green():02X}{qc.blue():02X}"


def qcolor_to_ass_rgb(color: QColor | str) -> str:
    """Aegisub 选色器里的 ASS 字段：&HBBGGRR&，不含 alpha。"""
    qc = QColor(color) if not isinstance(color, QColor) else color
    if not qc.isValid():
        qc = QColor(255, 255, 255)
    return f"&H{qc.blue():02X}{qc.green():02X}{qc.red():02X}&"


def ass_rgb_to_qcolor(value: str) -> QColor:
    qc = ass_to_qcolor(value)
    qc.setAlpha(255)
    return qc


def qcolor_to_html(color: QColor | str) -> str:
    qc = QColor(color) if not isinstance(color, QColor) else color
    return qc.name(QColor.HexRgb).upper() if qc.isValid() else "#FFFFFF"


def parse_color(text: str, fallback: str = "#FFFFFF") -> QColor:
    text = str(text or "").strip()
    if _ASS_RE.match(text):
        return ass_to_qcolor(text, qcolor_to_ass(fallback))
    qc = QColor(text)
    if not qc.isValid():
        qc = QColor(fallback)
    return qc
