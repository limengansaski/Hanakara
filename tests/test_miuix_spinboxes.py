"""MiuixSpinBox / MiuixDoubleSpinBox 的上下按钮与滚轮保护回归。"""
from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

try:
    from PySide6.QtCore import QPoint, QPointF, QRect, Qt
    from PySide6.QtGui import QWheelEvent
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import (
        QAbstractSpinBox, QApplication, QSpinBox, QStyle, QStyleOptionSpinBox,
    )
    HAS_PYSIDE6 = True
except Exception:  # noqa: BLE001
    HAS_PYSIDE6 = False


def _app():
    return QApplication.instance() or QApplication([])


@unittest.skipUnless(HAS_PYSIDE6, "PySide6 未安装，跳过数值框 UI 测试")
class MiuixSpinBoxUITests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = _app()

    def _click_up(self, spin):
        QTest.mouseClick(spin, Qt.LeftButton, Qt.NoModifier,
                         QPoint(spin.width() - 10, max(2, spin.height() // 4)))
        QApplication.processEvents()

    def _click_down(self, spin):
        QTest.mouseClick(spin, Qt.LeftButton, Qt.NoModifier,
                         QPoint(spin.width() - 10, min(spin.height() - 2,
                                                      spin.height() * 3 // 4)))
        QApplication.processEvents()

    def test_spinbox_up_and_down_buttons_work(self):
        from ui.miuix import MiuixSpinBox
        spin = MiuixSpinBox()
        spin.setRange(0, 20)
        spin.setValue(5)
        spin.resize(140, 30)
        spin.show()
        QTest.qWait(30)
        self.assertEqual(spin.buttonSymbols(), QAbstractSpinBox.NoButtons)
        self.assertEqual(spin._zone(QPoint(spin.width() - 5, 5)), -1)
        self.assertEqual(spin._zone(QPoint(spin.width() - 5, spin.height() - 5)), 1)
        self._click_up(spin)
        self.assertEqual(spin.value(), 6)
        self._click_down(spin)
        self.assertEqual(spin.value(), 5)
        self._click_down(spin)
        self.assertEqual(spin.value(), 4)
        spin.close()

    def test_double_spinbox_up_and_down_buttons_work(self):
        from ui.miuix import MiuixDoubleSpinBox
        spin = MiuixDoubleSpinBox()
        spin.setDecimals(2)
        spin.setRange(-10, 10)
        spin.setSingleStep(0.5)
        spin.setValue(1.5)
        spin.resize(140, 30)
        spin.show()
        QTest.qWait(30)
        self.assertEqual(spin.buttonSymbols(), QAbstractSpinBox.NoButtons)
        self._click_up(spin)
        self.assertAlmostEqual(spin.value(), 2.0)
        self._click_down(spin)
        self.assertAlmostEqual(spin.value(), 1.5)
        self._click_down(spin)
        self.assertAlmostEqual(spin.value(), 1.0)
        spin.close()

    def test_wheel_never_changes_spinbox_or_double_spinbox(self):
        from ui.miuix import MiuixDoubleSpinBox, MiuixSpinBox
        for cls, initial in ((MiuixSpinBox, 5), (MiuixDoubleSpinBox, 1.5)):
            with self.subTest(cls=cls.__name__):
                spin = cls()
                spin.setRange(-100, 100)
                if cls is MiuixDoubleSpinBox:
                    spin.setDecimals(2)
                    spin.setSingleStep(0.5)
                spin.setValue(initial)
                spin.show()
                spin.setFocus(Qt.OtherFocusReason)
                QTest.qWait(20)
                self.assertTrue(spin.hasFocus())
                before = spin.value()
                ev = QWheelEvent(QPointF(5, 5), QPointF(5, 5), QPoint(0, 0),
                                 QPoint(0, -120), Qt.NoButton, Qt.NoModifier,
                                 Qt.ScrollUpdate, False)
                QApplication.sendEvent(spin, ev)
                self.assertEqual(spin.value(), before)
                spin.close()

    def test_style_editor_uses_miuix_spinboxes_and_theme_button_zones(self):
        from ui import theme
        from ui.miuix import MiuixDoubleSpinBox, MiuixSpinBox
        from ui.style_editor import StyleEditorDialog
        vals = {
            "Name": "Default", "Fontname": "Arial", "Fontsize": "48",
            "PrimaryColour": "&H00FFFFFF&", "SecondaryColour": "&H000000FF&",
            "OutlineColour": "&H00000000&", "BackColour": "&H80000000&",
            "Bold": "-1", "Italic": "0", "Underline": "0", "StrikeOut": "0",
            "ScaleX": "100", "ScaleY": "100", "Spacing": "0", "Angle": "0",
            "BorderStyle": "1", "Outline": "2", "Shadow": "2",
            "Alignment": "2", "MarginL": "10", "MarginR": "10",
            "MarginV": "10", "Encoding": "1",
        }
        dlg = StyleEditorDialog(vals)
        spins = dlg.findChildren(QAbstractSpinBox)
        self.assertEqual(len(spins), 10)
        self.assertTrue(all(isinstance(spin, (MiuixSpinBox, MiuixDoubleSpinBox))
                            for spin in spins))
        self.assertEqual(sum(isinstance(s, MiuixDoubleSpinBox) for s in spins), 7)
        self.assertEqual(sum(isinstance(s, MiuixSpinBox) for s in spins), 3)
        dlg.close()
        self.assertIn("subcontrol-position: top right;", theme.QSS)
        self.assertIn("subcontrol-position: bottom right;", theme.QSS)
        self.assertNotIn("height: 50%;", theme.QSS)

    def test_theme_native_spin_down_button_rect_and_click(self):
        from ui import theme
        old = self.app.styleSheet()
        self.app.setStyleSheet(theme.QSS.replace("__FONT__", "Arial")
                              .replace("__MONO__", "Consolas"))
        spin = QSpinBox()
        try:
            spin.setRange(0, 100)
            spin.setValue(50)
            spin.resize(120, 32)
            spin.show()
            QTest.qWait(30)
            opt = QStyleOptionSpinBox()
            spin.initStyleOption(opt)
            opt.rect = QRect(0, 0, spin.width(), spin.height())
            up = spin.style().subControlRect(QStyle.CC_SpinBox, opt,
                                             QStyle.SC_SpinBoxUp, spin)
            down = spin.style().subControlRect(QStyle.CC_SpinBox, opt,
                                               QStyle.SC_SpinBoxDown, spin)
            self.assertEqual(up.height(), down.height())
            self.assertEqual(down.y(), up.y() + up.height())
            QTest.mouseClick(spin, Qt.LeftButton, Qt.NoModifier, up.center())
            QApplication.processEvents()
            self.assertEqual(spin.value(), 51)
            QTest.mouseClick(spin, Qt.LeftButton, Qt.NoModifier, down.center())
            QApplication.processEvents()
            self.assertEqual(spin.value(), 50)
        finally:
            spin.close()
            self.app.setStyleSheet(old)

    def test_template_style_dialog_uses_miuix_spinbox_classes(self):
        from core import template_params
        from ui.miuix import MiuixDoubleSpinBox, MiuixSpinBox
        from ui.template_style_dialog import TemplateStyleDialog
        dlg = TemplateStyleDialog(template_params.default_params(),
                                  auto_preview=False)
        try:
            self.assertIsInstance(dlg._editors["intro_slices"], MiuixSpinBox)
            self.assertIsInstance(dlg._editors["main_shadow_bord"], MiuixDoubleSpinBox)
            self.assertIsInstance(dlg._editors["fade_in_ms"], MiuixSpinBox)
            self.assertIsInstance(dlg._editors["left_edge_ratio"], MiuixDoubleSpinBox)
        finally:
            dlg._shutdown_preview()
            dlg.close()


if __name__ == "__main__":
    unittest.main()
