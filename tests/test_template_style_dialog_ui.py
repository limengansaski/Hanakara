"""模板参数观感弹窗 UI 回归：滚轮守卫、动态色联动、折叠高阶字段与背景/画布。"""
from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

try:
    from PySide6.QtCore import QPoint, QPointF, Qt
    from PySide6.QtGui import QWheelEvent
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QAbstractSpinBox, QApplication, QComboBox, QLabel
    HAS_PYSIDE6 = True
except Exception:  # noqa: BLE001
    HAS_PYSIDE6 = False


def _app():
    inst = QApplication.instance()
    return inst or QApplication([])


@unittest.skipUnless(HAS_PYSIDE6, "PySide6 未安装，跳过模板参数弹窗 UI 测试")
class TemplateStyleDialogUITests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = _app()

    def _make_dialog(self, initial=None):
        from ui.template_style_dialog import TemplateStyleDialog
        from core import template_params
        dlg = TemplateStyleDialog(
            initial if initial is not None else template_params.default_params(),
            auto_preview=False)
        self.addCleanup(dlg._shutdown_preview)
        self.addCleanup(dlg.close)
        return dlg

    def test_section_titles_and_sweep_fields_are_reorganized(self) -> None:
        from core import template_params as tp
        dlg = self._make_dialog()
        labels = {w.text() for w in dlg.findChildren(QLabel)}
        for title in ("核心参数", "阴影 / 外发光", "未唱底色", "已唱扫色",
                      "联动", "注音翻译", "正文", "Intro", "入场扫光"):
            self.assertIn(title, labels)
        for old in ("阴影 / 外发光层 (shadow)", "联动开关", "翻译阴影层 (shadow_trans)",
                    "Intro 开场", "入场扫光 (sweep)"):
            self.assertNotIn(old, labels)
        general = next(g for g in tp.FIELD_GROUPS if g["page"] == "通用")
        sections = dlg._sections_for(general)
        core = {f["key"] for f in sections[0]["fields"]}
        self.assertEqual(core, {"default_color", "furigana_offset", "base_lighten",
                                "fade_in_ms", "fade_out_ms"})
        adv = next(s for s in sections if s.get("collapsible"))
        self.assertIn("intro_slices", {f["key"] for f in adv["fields"]})
        self.assertNotIn("sweep_ms", {f["key"] for f in adv["fields"]})
        fx = next(g for g in tp.FIELD_GROUPS if g["page"] == "开场 / 特效")
        sweep = next(s for s in dlg._sections_for(fx) if s["title"] == "入场扫光")
        self.assertIn("sweep_ms", {f["key"] for f in sweep["fields"]})
        self.assertIn("hold_ms", {f["key"] for f in sweep["fields"]})

    def test_wheel_over_spin_scrolls_outer_area_without_changing_value(self) -> None:
        dlg = self._make_dialog()
        dlg.resize(1100, 680)
        dlg.show()
        QTest.qWait(80)
        dlg.page_seg.set_current("主词", emit=True)  # 字段多，保证可滚
        QTest.qWait(30)
        self.assertEqual(dlg.page_stack.currentIndex(), 1)
        spin = dlg._editors["main_shadow_bord"]
        bar = dlg.page_stack.currentWidget().verticalScrollBar()
        self.assertGreater(bar.maximum(), 0)
        before_value = spin.value()
        before_scroll = bar.value()
        pos = QPointF(spin.mapTo(dlg, spin.rect().center()))
        QTest.wheelEvent(dlg.windowHandle(), pos, QPoint(0, -120))
        QTest.qWait(40)
        self.assertEqual(spin.value(), before_value)
        self.assertGreater(bar.value(), before_scroll)

    def test_all_spinboxes_ignore_wheel_value_changes(self) -> None:
        dlg = self._make_dialog()
        widgets = list(dlg.findChildren(QAbstractSpinBox))
        self.assertGreater(len(widgets), 30)
        for widget in widgets:
            before = widget.value()
            ev = QWheelEvent(QPointF(5, 5), QPointF(5, 5), QPoint(0, 0), QPoint(0, 120),
                             Qt.NoButton, Qt.NoModifier, Qt.ScrollUpdate, False)
            QApplication.sendEvent(widget, ev)
            self.assertEqual(widget.value(), before, str(widget))
        # 背景已改为 Segmented 胶囊按钮，不存在原生 QComboBox
        self.assertEqual(dlg.findChildren(QComboBox), [])
        self.assertEqual([b.text() for b in dlg.bg_seg.group.buttons()],
                         ["深灰", "纯黑", "浅灰"])

    def test_miuix_shell_segmented_pages_and_miuix_footer_buttons(self) -> None:
        from ui import dialogs
        from ui.widgets import PillButton, Segmented
        dlg = self._make_dialog()
        self.assertIsInstance(dlg, dialogs.MiuixDialog)
        self.assertTrue(dlg.testAttribute(Qt.WA_TranslucentBackground))
        self.assertTrue(bool(dlg.windowFlags() & Qt.FramelessWindowHint))
        self.assertEqual(dlg.title_label.text(), "模板参数（1080p 基准）")
        self.assertEqual(dlg.subtitle_label.text(), "")
        self.assertIsInstance(dlg.page_seg, Segmented)
        self.assertEqual([b.text() for b in dlg.page_seg.group.buttons()],
                         ["通用", "主词", "注音", "翻译", "开场 / 特效"])
        self.assertEqual(dlg.page_seg.current(), "通用")
        dlg.page_seg.set_current("主词", emit=True)
        self.assertEqual(dlg.page_stack.currentIndex(), 1)
        dlg.page_stack.setCurrentIndex(2)
        self.assertEqual(dlg.page_seg.current(), "注音")
        for b in (dlg.btn_save, dlg.btn_cancel, dlg.btn_defaults):
            self.assertIsInstance(b, PillButton)
        self.assertEqual(dlg.btn_save.kind, "primary")
        self.assertEqual(dlg.btn_cancel.kind, "secondary")
        self.assertEqual(dlg.btn_defaults.kind, "secondary")
        self.assertIsNotNone(dlg.btn_close_x)

    def test_grid_alignment_between_normal_and_dynamic_rows(self) -> None:
        dlg = self._make_dialog()
        dlg.resize(1100, 680)
        dlg.show()
        QTest.qWait(80)
        dlg.page_seg.set_current("主词", emit=True)
        QTest.qWait(30)
        input_keys = ("main_shadow_bord", "main_shadow_blur",
                      "main_shadow_fill_color", "main_shadow_outline_color",
                      "main_shadow_shadow_color", "main_base_bord",
                      "main_base_fill_color", "main_overlay_bord",
                      "main_overlay_fill_color")
        xs = {dlg._editors[k].mapTo(dlg, QPoint(0, 0)).x() for k in input_keys}
        self.assertEqual(len(xs), 1, xs)
        lead_keys = ("main_shadow_bord", "main_shadow_fill_color",
                     "main_shadow_outline_color", "main_base_bord")
        lead_xs = {dlg._row_lead[k].mapTo(dlg, QPoint(0, 0)).x() for k in lead_keys}
        self.assertEqual(len(lead_xs), 1, lead_xs)
        self.assertEqual({dlg._row_lead[k].width() for k in lead_keys}, {dlg._label_width})

    def test_follow_singer_pair_disables_fixed_editor_and_swatch(self) -> None:
        dlg = self._make_dialog()
        self.assertEqual(len(dlg._follow_pairs), 14)
        for dyn_key, color_key in dlg._follow_pairs.items():
            check = dlg._follow_checks[dyn_key]
            edit = dlg._editors[color_key]
            sw = dlg._swatches[color_key]
            check.setChecked(True)
            self.assertFalse(edit.isEnabled(), dyn_key)
            self.assertFalse(sw.isEnabled(), dyn_key)
            self.assertEqual(sw.text(), "")
            check.setChecked(False)
            self.assertTrue(edit.isEnabled(), dyn_key)
            self.assertTrue(sw.isEnabled(), dyn_key)
            self.assertNotIn("✓", sw.text())

    def test_advanced_section_collapsed_by_default_and_values_roundtrip(self) -> None:
        from core import template_params as tp
        initial = tp.default_params()
        initial["intro_slices"] = 77
        initial["left_edge_ratio"] = 0.42
        initial["secondary_color"] = "&H123456&"
        dlg = self._make_dialog(initial)
        self.assertFalse(dlg.advanced_toggle.isChecked())
        self.assertTrue(dlg.advanced_body.isHidden())
        self.assertEqual(dlg._editors["intro_slices"].value(), 77)
        self.assertAlmostEqual(dlg._editors["left_edge_ratio"].value(), 0.42, places=2)
        dlg._editors["progress_pad_px"].setValue(12)
        dlg.advanced_toggle.click()
        self.assertFalse(dlg.advanced_body.isHidden())
        dlg.advanced_toggle.click()
        self.assertTrue(dlg.advanced_body.isHidden())
        dlg.accept()
        result = dlg.result_params()
        self.assertEqual(result["intro_slices"], 77)
        self.assertEqual(result["secondary_color"], "&H123456&")
        self.assertEqual(result["progress_pad_px"], 12.0)
        again = self._make_dialog(result)
        self.assertTrue(again.advanced_body.isHidden())
        self.assertEqual(again._editors["intro_slices"].value(), 77)
        self.assertEqual(again._editors["secondary_color"].text(), "&H123456&")

    def test_furigana_link_disables_and_syncs_linked_fields_then_restores(self) -> None:
        dlg = self._make_dialog()
        link = dlg._editors["furi_link_main"]
        self.assertFalse(link.isChecked())
        dlg._editors["main_shadow_bord"].setValue(22)
        dlg._editors["main_shadow_blur"].setValue(12)
        dlg._editors["main_base_bord"].setValue(9)
        dlg._editors["main_overlay_bord"].setValue(9)
        link.setChecked(True)
        self.assertAlmostEqual(dlg._editors["furi_shadow_bord"].value(), 16.0)
        self.assertAlmostEqual(dlg._editors["furi_shadow_blur"].value(), 8.0)
        self.assertAlmostEqual(dlg._editors["furi_base_bord"].value(), 6.0)
        self.assertAlmostEqual(dlg._editors["furi_overlay_bord"].value(), 6.0)
        for key in ("furi_shadow_bord", "furi_shadow_blur",
                    "furi_base_bord", "furi_overlay_bord"):
            self.assertFalse(dlg._editors[key].isEnabled())
        dlg._editors["main_shadow_bord"].setValue(44)
        self.assertAlmostEqual(dlg._editors["furi_shadow_bord"].value(), 32.0)
        link.setChecked(False)
        # 取消联动后恢复独立值，并重新可编辑
        self.assertAlmostEqual(dlg._editors["furi_shadow_bord"].value(), 8.0)
        self.assertTrue(dlg._editors["furi_shadow_bord"].isEnabled())
        link.setChecked(True)
        dlg._reset_defaults()
        self.assertFalse(link.isChecked())
        self.assertTrue(dlg._editors["furi_shadow_bord"].isEnabled())
        self.assertAlmostEqual(dlg._editors["furi_shadow_bord"].value(), 8.0)

    def test_preview_background_switch_and_adaptive_16_9_canvas(self) -> None:
        dlg = self._make_dialog()
        self.assertEqual(dlg.bg_seg.current(), "深灰")
        self.assertEqual(dlg.preview_canvas._background.name(), "#4a4f57")
        dlg.bg_seg.set_current("纯黑", emit=True)
        self.assertEqual(dlg.preview_canvas._background.name(), "#000000")
        dlg.bg_seg.set_current("浅灰", emit=True)
        self.assertEqual(dlg.preview_canvas._background.name(), "#e5e8ee")
        from PySide6.QtWidgets import QScrollArea
        self.assertIsInstance(dlg.preview_scroll, QScrollArea)
        self.assertTrue(dlg.preview_scroll.widgetResizable())
        self.assertTrue(dlg.preview_canvas.hasHeightForWidth())
        self.assertEqual(dlg.preview_canvas.heightForWidth(800), 450)
        dlg.show()
        QTest.qWait(80)
        width = dlg.preview_canvas.width()
        self.assertGreater(width, 640)
        self.assertEqual(dlg.preview_canvas.height(),
                         dlg.preview_canvas.heightForWidth(width))
        dlg.resize(1100, 680)
        QTest.qWait(80)
        self.assertLess(dlg.preview_canvas.width(), width)
        self.assertEqual(dlg.preview_canvas.height(),
                         dlg.preview_canvas.heightForWidth(dlg.preview_canvas.width()))

    def test_verbose_subtitles_removed_and_preview_text_area_present(self) -> None:
        dlg = self._make_dialog()
        self.assertFalse(hasattr(dlg, "preview_status"))
        labels = [w.text() for w in dlg.findChildren(QLabel)]
        for bad in ("数值按 1080p 基准填写", "所有数值都按", "主词的三层",
                    "可逐项独立微调", "翻译正文的 3c", "进度 shadow/base/已唱",
                    "预览已刷新", "保存后回 ⑤", "第一行：已唱", "继续应用模板"):
            self.assertFalse(any(bad in text for text in labels), bad)
        from core import template_preview
        self.assertEqual({k: e.text() for k, e in dlg.preview_text_edits.items()},
                         template_preview.DEFAULT_PREVIEW_TEXTS)
        self.assertEqual([lbl for lbl in ("第一行主词", "第一行翻译",
                                          "第二行主词", "第二行翻译")
                          if lbl in labels],
                         ["第一行主词", "第一行翻译", "第二行主词", "第二行翻译"])
        dlg.preview_text_edits["line1_main"].setText("テスト")
        dlg.preview_text_edits["line1_translation"].setText("测试")
        self.assertEqual(dlg._preview_texts()["line1_main"], "テスト")
        self.assertEqual(dlg._preview_texts()["line1_translation"], "测试")
        dlg._start_preview_worker = lambda: None
        dlg._request_preview()
        pending = dlg._pending_preview
        self.assertEqual(pending[-1]["line1_main"], "テスト")
        self.assertEqual(pending[-1]["line1_translation"], "测试")
        self.assertEqual(pending[3], True)
        self.assertEqual(pending[4], "深灰")
        dlg._pending_preview = None

    def test_follow_singer_captions_and_default_states(self) -> None:
        dlg = self._make_dialog()
        self.assertEqual(dlg._follow_checks["main_base_fill_follow_singer"].text(),
                         "歌手色提亮")
        self.assertEqual(dlg._follow_checks["main_shadow_fill_follow_singer"].text(),
                         "跟随歌手色")
        self.assertTrue(dlg._follow_checks["main_shadow_fill_follow_singer"].isChecked())
        self.assertFalse(dlg._follow_checks["main_base_outline_follow_singer"].isChecked())
        # 注音页已无任何颜色字段
        from core import template_params as tp
        group = next(g for g in tp.FIELD_GROUPS if g["page"] == "注音")
        for section in dlg._sections_for(group):
            for field in section["fields"]:
                self.assertNotIn("color", field["key"])
                self.assertNotIn("follow_singer", field["key"])


    def test_preview_canvas_reuses_video_loop_component_and_shows_busy(self):
        from ui.style_creator import _LayoutPreviewCanvas
        dlg = self._make_dialog()
        self.assertIsInstance(dlg.preview_canvas, _LayoutPreviewCanvas)
        self.assertFalse(dlg.preview_canvas._busy)
        dlg.preview_canvas.set_busy(True)
        self.assertTrue(dlg.preview_canvas._busy)
        self.assertIn("渲染中", dlg.preview_canvas._busy_message)
        dlg.preview_canvas.set_busy(False)
        self.assertFalse(dlg.preview_canvas._busy)

    def test_shutdown_releases_player_and_removes_preview_temp_files(self):
        from unittest import mock
        dlg = self._make_dialog()
        root = dlg._preview_root
        (root / "leftover.tmp").write_text("stale", encoding="utf-8")
        with mock.patch.object(dlg.preview_canvas, "release_player") as release:
            dlg._shutdown_preview()
            release.assert_called_once_with()
        self.assertFalse(root.exists())
        self.assertIsNone(dlg._active_preview_path)
        # 关闭/accept/closeEvent 可能重复调用：必须幂等。
        dlg._shutdown_preview()

    def test_new_request_cancels_stale_worker_and_discards_old_result(self):
        from ui import template_style_dialog as tsd

        class _Signal:
            def __init__(self):
                self.slots = []

            def connect(self, slot):
                self.slots.append(slot)

            def emit(self, *args):
                for slot in list(self.slots):
                    slot(*args)

        class _FakeWorker:
            def __init__(self, seq, style, show_translation, multi_singer,
                         background, preview_texts, workdir, parent=None):
                self.seq = seq
                self.workdir = Path(workdir)
                self.cancelled = False
                self.started = False
                self.rendered = _Signal()
                self.finished = _Signal()

            def start(self):
                self.started = True

            def cancel(self):
                self.cancelled = True

            def isRunning(self):
                return False

            def wait(self, _ms=0):
                return True

            def deleteLater(self):
                pass

        dlg = self._make_dialog()
        dlg.preview_canvas.set_video = mock.Mock()
        with mock.patch.object(tsd, "_PreviewWorker", _FakeWorker):
            dlg._request_preview()
            first = dlg._preview_worker
            self.assertEqual(first.seq, 1)
            self.assertTrue(first.started)
            self.assertTrue(dlg.preview_canvas._busy)
            first.workdir.mkdir(parents=True, exist_ok=True)
            stale = first.workdir / "preview.mp4"
            stale.write_bytes(b"stale video")

            dlg._request_preview()
            self.assertTrue(first.cancelled)
            self.assertIs(dlg._preview_worker, first)
            self.assertEqual(dlg._pending_preview[0], 2)
            # 旧任务回传的成功路径必须被丢弃，并立刻启动最新 pending。
            dlg._on_preview_rendered(first.seq, str(stale), "")
            self.assertFalse(first.workdir.exists())
            dlg.preview_canvas.set_video.assert_not_called()
            second = dlg._preview_worker
            self.assertIsNot(second, first)
            self.assertEqual(second.seq, 2)
            self.assertTrue(second.started)
            self.assertTrue(dlg.preview_canvas._busy)

            second.workdir.mkdir(parents=True, exist_ok=True)
            video = second.workdir / "preview.mp4"
            video.write_bytes(b"fresh video")
            dlg._on_preview_rendered(second.seq, str(video), "")
            self.assertEqual(dlg._active_preview_path, video)
            dlg.preview_canvas.set_video.assert_called_once_with(video)
            self.assertFalse(dlg.preview_canvas._busy)
            self.assertIsNone(dlg._preview_worker)

    def test_play_pause_button_and_cached_bg_preserve_position_and_zoom(self):
        import tempfile
        from pathlib import Path
        from unittest.mock import MagicMock
        from PySide6.QtCore import Qt
        from PySide6.QtGui import QKeyEvent
        from PySide6.QtCore import QEvent

        dlg = self._make_dialog()
        dlg.show()
        self.assertEqual(dlg.btn_play_pause.text(), "暂停")
        dlg.preview_canvas.playbackPausedChanged.emit(True)
        self.assertEqual(dlg.btn_play_pause.text(), "继续")
        dlg.preview_canvas.playbackPausedChanged.emit(False)
        self.assertEqual(dlg.btn_play_pause.text(), "暂停")

        with tempfile.TemporaryDirectory() as tmp:
            p_dark = Path(tmp) / "dark.mp4"
            p_black = Path(tmp) / "black.mp4"
            p_dark.write_bytes(b"a")
            p_black.write_bytes(b"b")
            dlg._preview_videos = {"深灰": str(p_dark), "纯黑": str(p_black)}
            dlg.preview_canvas.set_video = MagicMock()
            dlg._schedule_preview = MagicMock()
            dlg._on_preview_background_changed("纯黑")
            dlg.preview_canvas.set_video.assert_called_once_with(
                p_black, preserve_position=True)
            dlg._schedule_preview.assert_not_called()

        # 双击放大，再次双击或 Esc 恢复且不关闭弹窗
        dlg.preview_canvas.doubleClicked.emit()
        self.assertTrue(dlg._preview_zoomed)
        self.assertTrue(dlg.page_seg.isHidden())
        self.assertTrue(dlg.page_stack.isHidden())
        self.assertTrue(dlg._preview_texts_box.isHidden())
        esc = QKeyEvent(QEvent.Type.KeyPress, Qt.Key_Escape, Qt.NoModifier)
        dlg.keyPressEvent(esc)
        self.assertFalse(dlg._preview_zoomed)
        self.assertFalse(dlg.page_seg.isHidden())
        self.assertFalse(dlg.page_stack.isHidden())
        self.assertFalse(dlg._preview_texts_box.isHidden())
        self.assertTrue(dlg.isVisible())


if __name__ == "__main__":
    unittest.main()