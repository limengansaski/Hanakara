"""全局 UI 动效系统（ui/anim.py）单元测试。"""
from __future__ import annotations

import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent
from PySide6.QtGui import QShowEvent
from PySide6.QtWidgets import (
    QApplication, QDialog, QGraphicsDropShadowEffect, QMenu, QStackedWidget,
    QWidget,
)


def _app() -> QApplication:
    return QApplication.instance() or QApplication([])


class UIAnimationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = _app()

    def setUp(self) -> None:
        from ui import anim
        anim.set_enabled(True)

    def tearDown(self) -> None:
        from ui import anim
        anim.set_enabled(True)

    def test_fade_in_and_out_window_and_callback(self) -> None:
        from ui import anim

        win = QWidget()
        win.resize(120, 80)
        win.show()
        try:
            a_in = anim.fade_in_window(win, duration_ms=10)
            self.assertIsNotNone(a_in)
            a_in.setCurrentTime(10)
            self.app.processEvents()
            self.assertAlmostEqual(win.windowOpacity(), 1.0, delta=0.05)

            done: list[bool] = []
            a_out = anim.fade_out_window(win, lambda: done.append(True), duration_ms=10)
            self.assertIsNotNone(a_out)
            a_out.finished.emit()
            self.assertEqual(done, [True])
        finally:
            win.close()
            win.deleteLater()

    def test_fade_in_widget_cleans_temp_effect_and_skips_existing_effect(self) -> None:
        from ui import anim

        host = QWidget()
        child = QWidget(host)
        shadowed = QWidget(host)
        shadow = QGraphicsDropShadowEffect(shadowed)
        shadowed.setGraphicsEffect(shadow)
        host.show()
        try:
            a = anim.fade_in_widget(child, duration_ms=10)
            self.assertIsNotNone(a)
            self.assertTrue(getattr(child, "_kara_fade_effect", False))
            self.assertIsNotNone(child.graphicsEffect())
            a.finished.emit()
            self.assertFalse(getattr(child, "_kara_fade_effect", False))
            self.assertIsNone(child.graphicsEffect())

            # 已有非淡入 graphicsEffect（如阴影）的控件必须安全跳过
            self.assertIsNone(anim.fade_in_widget(shadowed, duration_ms=10))
            self.assertIs(shadowed.graphicsEffect(), shadow)
        finally:
            host.close()
            host.deleteLater()

    def test_install_global_animations_hooks_stacked_widget_switches(self) -> None:
        from ui import anim

        anim.install_global_animations(self.app)
        stack = QStackedWidget()
        p0 = QWidget()
        p1 = QWidget()
        stack.addWidget(p0)
        stack.addWidget(p1)
        stack.show()
        try:
            anim.hook_stacked_widget(stack)
            self.assertTrue(getattr(stack, "_kara_stack_fade_hooked", False))
            stack.setCurrentIndex(1)
            self.assertTrue(getattr(p1, "_kara_fade_effect", False))
            self.assertIsNotNone(getattr(p1, "_kara_widget_anim", None))
            p1._kara_widget_anim.finished.emit()
            self.assertIsNone(p1.graphicsEffect())
        finally:
            stack.close()
            stack.deleteLater()

    def test_menu_show_triggers_fade_in(self) -> None:
        from ui import theme

        menu = QMenu()
        menu.addAction("复制")
        filt = theme._MenuPolishFilter(self.app)
        try:
            filt.eventFilter(menu, QShowEvent())
            self.assertIsNotNone(getattr(menu, "_kara_win_anim", None))
        finally:
            menu.deleteLater()

    def test_miuix_dialog_done_works_with_and_without_animations(self) -> None:
        from ui import anim
        from ui.dialogs import MiuixDialog

        dlg = MiuixDialog(title="测试")
        dlg.show()
        try:
            dlg.done(QDialog.Accepted)
            self.assertEqual(dlg.result(), QDialog.Accepted)
            win_anim = getattr(dlg, "_kara_win_anim", None)
            if win_anim is not None:
                win_anim.finished.emit()
            self.assertFalse(dlg.isVisible())

            anim.set_enabled(False)
            dlg.show()
            dlg.done(QDialog.Rejected)
            self.assertEqual(dlg.result(), QDialog.Rejected)
            self.assertFalse(dlg.isVisible())
        finally:
            dlg.deleteLater()


if __name__ == "__main__":
    unittest.main()
