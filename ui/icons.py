"""手绘的 Miuix / HyperOS 风格线性图标，纯矢量，不依赖图片资源。

所有图标都在 24×24 的坐标里画，再按目标矩形缩放；线宽默认 1.7px，
圆头圆角，整体接近 HyperOS 3 的细线图标。
"""
from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPainterPath, QPen, QPixmap

NAMES = {
    "import", "annotate", "waveform", "timing", "template", "render",
    "video", "audio", "file", "folder", "image", "source", "name", "tag",
    "refresh", "play", "export", "settings", "link",
    "undo", "redo", "cut", "copy", "paste", "delete", "select_all",
    "find", "replace",
}


def paint_icon(p: QPainter, name: str, rect: QRectF, color: str = "#5F6673",
               width: float = 1.7) -> None:
    if rect.width() <= 0 or rect.height() <= 0:
        return
    p.save()
    p.setRenderHint(QPainter.Antialiasing)
    pen = QPen(QColor(color), width, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
    p.setPen(pen)
    p.setBrush(Qt.NoBrush)

    def pt(x: float, y: float) -> QPointF:
        return QPointF(rect.x() + x * rect.width() / 24.0,
                       rect.y() + y * rect.height() / 24.0)

    def line(*points: tuple[float, float]) -> None:
        path = QPainterPath(pt(*points[0]))
        for xy in points[1:]:
            path.lineTo(pt(*xy))
        p.drawPath(path)

    def circle(cx: float, cy: float, r: float, filled: bool = False) -> None:
        box = QRectF(pt(cx - r, cy - r), pt(cx + r, cy + r))
        p.setBrush(QColor(color) if filled else Qt.NoBrush)
        p.drawEllipse(box)

    def rrect(x: float, y: float, w: float, h: float, radius: float) -> None:
        r = radius * rect.width() / 24.0
        p.drawRoundedRect(QRectF(pt(x, y), pt(x + w, y + h)), r, r)

    def triangle(points: tuple[tuple[float, float], ...]) -> None:
        path = QPainterPath(pt(*points[0]))
        for xy in points[1:]:
            path.lineTo(pt(*xy))
        path.closeSubpath()
        p.setBrush(QColor(color))
        p.drawPath(path)

    if name in ("render", "video"):
        rrect(3, 5, 18, 14, 3)
        triangle(((10, 9), (10, 15), (15.5, 12)))
    elif name == "audio":
        line((7, 16), (7, 6))
        line((16, 16), (16, 4))
        line((7, 6), (16, 4))
        p.setBrush(QColor(color))
        p.drawEllipse(QRectF(pt(4.5, 15.5), pt(9.5, 20.5)))
        p.drawEllipse(QRectF(pt(13.5, 15.5), pt(18.5, 20.5)))
    elif name in ("file", "import"):
        path = QPainterPath(pt(6, 3))
        for item in (("line", (15, 3)), ("line", (20, 8)), ("line", (20, 21)),
                     ("line", (6, 21)), ("line", (6, 3))):
            path.lineTo(pt(*item[1]))
        p.drawPath(path)
        line((15, 3), (15, 8))
        line((15, 8), (20, 8))
        line((9, 13), (16, 13))
        line((9, 17), (15, 17))
        if name == "import":
            line((12, 9), (12, 18))
            line((9, 15), (12, 18), (15, 15))
    elif name == "folder":
        path = QPainterPath(pt(3, 7))
        for item in (("line", (9, 7)), ("line", (11, 9)), ("line", (21, 9)),
                     ("line", (21, 19)), ("line", (3, 19)), ("line", (3, 7))):
            path.lineTo(pt(*item[1]))
        p.drawPath(path)
    elif name == "image":
        rrect(3, 4, 18, 16, 3)
        circle(8.5, 9, 1.6, filled=True)
        line((5, 18), (10, 13), (13, 16), (16, 12), (20, 18))
    elif name == "source":
        circle(12, 12, 9)
        line((3, 12), (21, 12))
        path = QPainterPath(pt(12, 3))
        path.cubicTo(pt(17, 6), pt(17, 18), pt(12, 21))
        path.cubicTo(pt(7, 18), pt(7, 6), pt(12, 3))
        p.drawPath(path)
    elif name == "name":
        line((5, 6), (19, 6))
        line((12, 6), (12, 20))
        line((9, 20), (15, 20))
        line((5, 6), (5, 9))
        line((19, 6), (19, 9))
    elif name == "tag":
        path = QPainterPath(pt(4, 4))
        for item in (("line", (14, 4)), ("line", (20, 10)), ("line", (12, 19)),
                     ("line", (4, 11)), ("line", (4, 4))):
            path.lineTo(pt(*item[1]))
        p.drawPath(path)
        circle(8.5, 8.5, 1.3, filled=True)
    elif name == "refresh":
        path = QPainterPath(pt(19.5, 10))
        path.cubicTo(pt(18, 5.4), pt(13.4, 3), pt(8.8, 4.2))
        path.cubicTo(pt(4.2, 5.4), pt(2.4, 10.2), pt(3.6, 14.4))
        path.cubicTo(pt(4.8, 18.6), pt(9.2, 21), pt(13.6, 19.8))
        path.cubicTo(pt(16.4, 19), pt(18.4, 16.8), pt(19.6, 14))
        p.drawPath(path)
        line((19.5, 10), (19.8, 5.5), (15.6, 6.2))
    elif name == "play":
        triangle(((8, 5), (8, 19), (19, 12)))
    elif name == "export":
        line((4, 17), (4, 20), (20, 20), (20, 17))
        line((12, 15), (12, 4))
        line((8, 8), (12, 4), (16, 8))
    elif name == "annotate":
        path = QPainterPath(pt(4, 20))
        for item in (("line", (6, 14)), ("line", (15, 5)), ("line", (19, 9)),
                     ("line", (10, 18)), ("line", (4, 20))):
            path.lineTo(pt(*item[1]))
        p.drawPath(path)
        line((13, 7), (17, 11))
    elif name == "waveform":
        for x, h in ((4, 8), (8, 14), (12, 19), (16, 15), (20, 9)):
            line((x, 12 - h / 2), (x, 12 + h / 2))
    elif name == "timing":
        circle(12, 12, 9)
        line((12, 7), (12, 12), (15.5, 15))
    elif name == "template":
        path = QPainterPath(pt(12, 3))
        for item in (("line", (21, 8)), ("line", (12, 13)), ("line", (3, 8)),
                     ("line", (12, 3))):
            path.lineTo(pt(*item[1]))
        p.drawPath(path)
        line((3, 12), (12, 17), (21, 12))
        line((3, 16), (12, 21), (21, 16))
    elif name == "settings":
        for x, y in ((7, 7), (17, 7), (7, 17), (17, 17)):
            circle(x, y, 1.5, filled=True)
        circle(12, 12, 1.5, filled=True)
    elif name == "link":
        # Miuix 线性方括号 [ 逆时针旋转 90°：开口朝上的 U 形锁扣。
        # 在 24 格坐标系里加宽到 17 格，避免小按钮里显得又窄又挤。
        line((3.5, 5.0), (3.5, 19.0), (20.5, 19.0), (20.5, 5.0))
    elif name == "undo":
        line((8, 6), (4, 10), (8, 14))
        path = QPainterPath(pt(4.5, 10))
        path.lineTo(pt(14, 10))
        path.quadTo(pt(20, 10), pt(20, 15.5))
        path.quadTo(pt(20, 19.5), pt(15.5, 19.5))
        path.lineTo(pt(9, 19.5))
        p.drawPath(path)
    elif name == "redo":
        line((16, 6), (20, 10), (16, 14))
        path = QPainterPath(pt(19.5, 10))
        path.lineTo(pt(10, 10))
        path.quadTo(pt(4, 10), pt(4, 15.5))
        path.quadTo(pt(4, 19.5), pt(8.5, 19.5))
        path.lineTo(pt(15, 19.5))
        p.drawPath(path)
    elif name == "cut":
        circle(6.5, 17.5, 2.5)
        circle(6.5, 6.5, 2.5)
        line((8.5, 8.2), (19.5, 18.5))
        line((8.5, 15.8), (19.5, 5.5))
    elif name == "copy":
        rrect(9, 9, 11, 11, 2.2)
        path = QPainterPath(pt(15, 9))
        path.lineTo(pt(15, 6.2))
        path.quadTo(pt(15, 4), pt(12.8, 4))
        path.lineTo(pt(6.2, 4))
        path.quadTo(pt(4, 4), pt(4, 6.2))
        path.lineTo(pt(4, 12.8))
        path.quadTo(pt(4, 15), pt(6.2, 15))
        path.lineTo(pt(9, 15))
        p.drawPath(path)
    elif name == "paste":
        rrect(5, 6, 14, 15, 2.2)
        rrect(8.5, 3.5, 7, 4, 1.5)
        line((8.5, 12), (15.5, 12))
        line((8.5, 16), (13, 16))
    elif name == "delete":
        line((4.5, 7), (19.5, 7))
        path = QPainterPath(pt(9, 7))
        path.lineTo(pt(9, 5))
        path.quadTo(pt(9, 4), pt(10, 4))
        path.lineTo(pt(14, 4))
        path.quadTo(pt(15, 4), pt(15, 5))
        path.lineTo(pt(15, 7))
        p.drawPath(path)
        path = QPainterPath(pt(6.5, 7))
        path.lineTo(pt(7.5, 19))
        path.quadTo(pt(7.7, 20.5), pt(9.2, 20.5))
        path.lineTo(pt(14.8, 20.5))
        path.quadTo(pt(16.3, 20.5), pt(16.5, 19))
        path.lineTo(pt(17.5, 7))
        p.drawPath(path)
        line((10.5, 11), (10.5, 16.5))
        line((13.5, 11), (13.5, 16.5))
    elif name == "select_all":
        line((4, 8), (4, 5), (7, 5))
        line((17, 5), (20, 5), (20, 8))
        line((20, 16), (20, 19), (17, 19))
        line((7, 19), (4, 19), (4, 16))
        rrect(8, 8, 8, 8, 1.5)
    elif name == "find":
        circle(11, 11, 6.2)
        line((15.8, 15.8), (20, 20))
    elif name == "replace":
        line((5, 9), (17, 9))
        line((13.5, 5.5), (17, 9), (13.5, 12.5))
        line((19, 15), (7, 15))
        line((10.5, 11.5), (7, 15), (10.5, 18.5))
    p.restore()


_ICON_CACHE: dict[tuple, QIcon] = {}


def qicon(name: str, size: int = 16, *,
          color: str = "#4A5160",
          active_color: str = "#2A6BDB",
          disabled_color: str = "#B0B6C2") -> QIcon:
    """将纯矢量图标渲染为 2x 高 DPI 三态 QIcon（带缓存）。"""
    key = (name, int(size), color, active_color, disabled_color)
    cached = _ICON_CACHE.get(key)
    if cached is not None:
        return cached
    icon = QIcon()
    px_size = max(1, int(size) * 2)

    def render(stroke: str) -> QPixmap:
        pm = QPixmap(px_size, px_size)
        pm.fill(Qt.transparent)
        painter = QPainter(pm)
        paint_icon(painter, name, QRectF(2.0, 2.0, px_size - 4.0, px_size - 4.0),
                   color=stroke, width=3.1)
        painter.end()
        pm.setDevicePixelRatio(2.0)
        return pm

    normal = render(color)
    active = render(active_color)
    disabled = render(disabled_color)
    icon.addPixmap(normal, QIcon.Mode.Normal)
    icon.addPixmap(active, QIcon.Mode.Active)
    icon.addPixmap(active, QIcon.Mode.Selected)
    icon.addPixmap(disabled, QIcon.Mode.Disabled)
    _ICON_CACHE[key] = icon
    return icon
