"""统一 Miuix / HyperOS 风格界面动效系统。

提供克制、流畅、可全局开关的渐入/渐出与轻微位移动效：
- 顶层窗口 / 弹窗（`fade_in_window` / `fade_out_window`）
- 子页面 / `QStackedWidget` 切换（`fade_in_widget`，动画完立即卸载临时 OpacityEffect）
- 全局事件过滤器（`install_global_animations` 自动挂载所有 `QStackedWidget`）
"""
from __future__ import annotations

from typing import Callable

from PySide6.QtCore import (
    QAbstractAnimation, QEasingCurve, QEvent, QObject,
    QParallelAnimationGroup, QPoint, QPropertyAnimation,
)
from PySide6.QtWidgets import (
    QApplication, QGraphicsOpacityEffect, QStackedWidget, QWidget,
)

_ENABLED = True


def is_enabled() -> bool:
    return bool(_ENABLED)


def set_enabled(enabled: bool) -> None:
    global _ENABLED
    _ENABLED = bool(enabled)


def _stop_window_anim(widget: QWidget) -> None:
    prev = getattr(widget, "_kara_win_anim", None)
    if prev is not None:
        try:
            prev.stop()
        except RuntimeError:
            pass
        widget._kara_win_anim = None  # noqa: SLF001


def fade_in_window(widget: QWidget | None, *, duration_ms: int = 170,
                   slide_dy: int = 0) -> QAbstractAnimation | None:
    """顶层窗口 / 弹出层渐入（可选轻微上浮 `slide_dy` 像素）。"""
    if widget is None:
        return None
    _stop_window_anim(widget)
    if not _ENABLED:
        widget.setWindowOpacity(1.0)
        return None

    opacity_anim = QPropertyAnimation(widget, b"windowOpacity", widget)
    opacity_anim.setDuration(max(1, int(duration_ms)))
    opacity_anim.setStartValue(0.0)
    opacity_anim.setEndValue(1.0)
    opacity_anim.setEasingCurve(QEasingCurve.Type.OutCubic)

    use_slide = (slide_dy > 0 and widget.isWindow() and not widget.isMaximized())
    if use_slide:
        end_pos = widget.pos()
        start_pos = QPoint(end_pos.x(), end_pos.y() + int(slide_dy))
        pos_anim = QPropertyAnimation(widget, b"pos", widget)
        pos_anim.setDuration(max(1, int(duration_ms)))
        pos_anim.setStartValue(start_pos)
        pos_anim.setEndValue(end_pos)
        pos_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        group = QParallelAnimationGroup(widget)
        group.addAnimation(opacity_anim)
        group.addAnimation(pos_anim)
        anim: QAbstractAnimation = group
    else:
        anim = opacity_anim

    widget.setWindowOpacity(0.0)
    widget._kara_win_anim = anim  # noqa: SLF001 - 保活

    def _clear() -> None:
        if getattr(widget, "_kara_win_anim", None) is anim:
            widget._kara_win_anim = None  # noqa: SLF001

    anim.finished.connect(_clear)
    anim.start()
    return anim


def fade_out_window(widget: QWidget | None, on_finished: Callable[[], None], *,
                    duration_ms: int = 110) -> QPropertyAnimation | None:
    """顶层窗口 / 弹窗渐出并在结束后执行 `on_finished`。"""
    if widget is None or not _ENABLED or not widget.isVisible():
        on_finished()
        return None
    _stop_window_anim(widget)
    anim = QPropertyAnimation(widget, b"windowOpacity", widget)
    anim.setDuration(max(1, int(duration_ms)))
    anim.setStartValue(float(widget.windowOpacity()))
    anim.setEndValue(0.0)
    anim.setEasingCurve(QEasingCurve.Type.InCubic)
    widget._kara_win_anim = anim  # noqa: SLF001 - 保活

    def _done() -> None:
        if getattr(widget, "_kara_win_anim", None) is anim:
            widget._kara_win_anim = None  # noqa: SLF001
        on_finished()

    anim.finished.connect(_done)
    anim.start()
    return anim


def fade_in_widget(widget: QWidget | None, *,
                   duration_ms: int = 150) -> QPropertyAnimation | None:
    """子页面轻量渐入；结束后立即卸载临时 OpacityEffect，避免影响阴影/视频绘制。"""
    if widget is None or not _ENABLED or not widget.isVisible():
        return None
    existing = widget.graphicsEffect()
    if existing is not None and not getattr(widget, "_kara_fade_effect", False):
        return None
    prev = getattr(widget, "_kara_widget_anim", None)
    if prev is not None:
        try:
            prev.stop()
        except RuntimeError:
            pass
        widget._kara_widget_anim = None  # noqa: SLF001

    if isinstance(existing, QGraphicsOpacityEffect) and getattr(
            widget, "_kara_fade_effect", False):
        effect = existing
    else:
        effect = QGraphicsOpacityEffect(widget)
        widget._kara_fade_effect = True  # noqa: SLF001
        widget.setGraphicsEffect(effect)

    effect.setOpacity(0.0)
    anim = QPropertyAnimation(effect, b"opacity", widget)
    anim.setDuration(max(1, int(duration_ms)))
    anim.setStartValue(0.0)
    anim.setEndValue(1.0)
    anim.setEasingCurve(QEasingCurve.Type.OutCubic)
    widget._kara_widget_anim = anim  # noqa: SLF001 - 保活

    def _cleanup() -> None:
        if getattr(widget, "_kara_widget_anim", None) is anim:
            widget._kara_widget_anim = None  # noqa: SLF001
        if getattr(widget, "_kara_fade_effect", False):
            try:
                widget.setGraphicsEffect(None)
            except RuntimeError:
                pass
            widget._kara_fade_effect = False  # noqa: SLF001

    anim.finished.connect(_cleanup)
    anim.start()
    return anim


def hook_stacked_widget(stack: QStackedWidget) -> None:
    """自动给任意 QStackedWidget 的页面切换挂载轻量渐入动效。"""
    if not isinstance(stack, QStackedWidget):
        return
    if getattr(stack, "_kara_stack_fade_hooked", False):
        return
    stack._kara_stack_fade_hooked = True  # noqa: SLF001

    def _on_changed(index: int) -> None:
        if index >= 0 and stack.isVisible():
            fade_in_widget(stack.widget(index), duration_ms=150)

    stack.currentChanged.connect(_on_changed)


class _GlobalAnimFilter(QObject):
    """全局拦截 QStackedWidget，确保所有页面/Tab 切换自动拥有统一渐入动效。"""

    def eventFilter(self, watched, event):  # noqa: N802
        if isinstance(watched, QStackedWidget):
            etype = event.type()
            if etype in (QEvent.Type.Polish, QEvent.Type.Show):
                hook_stacked_widget(watched)
        return super().eventFilter(watched, event)


def install_global_animations(app: QApplication) -> None:
    """在 QApplication 上安装全局动效过滤器（幂等）。"""
    if getattr(app, "_kara_global_anim_filter", None) is None:
        filt = _GlobalAnimFilter(app)
        app.installEventFilter(filt)
        app._kara_global_anim_filter = filt  # noqa: SLF001 - 保活
    for widget in app.allWidgets():
        if isinstance(widget, QStackedWidget):
            hook_stacked_widget(widget)
