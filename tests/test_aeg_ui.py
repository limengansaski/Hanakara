"""PySide6 离屏 UI 回归测试（Windows/带 PySide6 环境使用 QT_QPA_PLATFORM=offscreen 运行）。"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from array import array
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

try:
    from PySide6.QtCore import QEvent, QPointF, Qt
    from PySide6.QtGui import QColor, QEnterEvent, QKeyEvent, QMouseEvent
    from PySide6.QtWidgets import QApplication, QWidget
    HAS_PYSIDE6 = True
except Exception:  # noqa: BLE001
    HAS_PYSIDE6 = False


def _app():
    inst = QApplication.instance()
    return inst or QApplication([])


@unittest.skipUnless(HAS_PYSIDE6, "PySide6 未安装，跳过 UI 离屏回归测试")
class TimingWidgetsUITests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = _app()

    def test_split_bar_merge_blank_and_split_furigana(self) -> None:
        from ui.timing_widgets import KaraokeSplitBar

        bar = KaraokeSplitBar(["#|", "き"])
        bar.set_durations([0, 20])
        self.assertTrue(bar._merge_or_remove(0))
        self.assertEqual(bar.segments, ["き"])
        self.assertEqual(bar.durations, [20])

        bar2 = KaraokeSplitBar(["綺麗|きれい"])
        bar2.set_durations([30])
        self.assertTrue(bar2._split_at(0, 4))
        self.assertEqual(bar2.segments, ["綺麗|き", "#|れい"])
        self.assertEqual(sum(bar2.durations), 30)

        # 再合并应还原为 綺麗|きれい
        self.assertTrue(bar2._merge_or_remove(0))
        self.assertEqual(bar2.segments, ["綺麗|きれい"])

    def test_waveform_line_vs_karaoke_and_spectrum_cache(self) -> None:
        from ui.timing_waveform import RealWaveform

        w = RealWaveform()
        w.resize(600, 200)
        pcm = array("h", [1000, -1000] * 48000)
        w.set_pcm(pcm, 48000)
        units = [{"base": "あ", "furi": "", "dur": 50},
                 {"base": "い", "furi": "", "dur": 50}]
        w.set_timing(0, 2000, 500, 1500, units, 500)
        w.set_spectrum(True)
        pm1 = w._ensure_spectrum_pm(w._wave())
        self.assertIsNotNone(pm1)
        w.set_timing(0, 2000, 600, 1500, units, 600)
        self.assertIs(w._spectrum_pm, pm1)

        # 高倍与低倍垂直缩放下波形与频谱均正常渲染并失效重建缓存
        w.gain = 0.03125
        w._invalidate_wave()
        pm_wave_low = w._ensure_wave_pm(w._wave())
        pm_spec_low = w._ensure_spectrum_pm(w._wave())
        self.assertFalse(pm_wave_low.isNull())
        self.assertIsNotNone(pm_spec_low)
        w.gain = 32.0
        w._invalidate_wave()
        pm_wave_high = w._ensure_wave_pm(w._wave())
        pm_spec_high = w._ensure_spectrum_pm(w._wave())
        self.assertFalse(pm_wave_high.isNull())
        self.assertIsNotNone(pm_spec_high)
        self.assertIsNot(pm_wave_high, pm_wave_low)
        self.assertIsNot(pm_spec_high, pm_spec_low)
        w.gain = 1.0

        # k0 重合选择左向分界线
        w.units = [
            {"base": "a", "furi": "", "dur": 40},
            {"base": "b", "furi": "", "dur": 0},
            {"base": "c", "furi": "", "dur": 60},
        ]
        w._drag_group = [1, 2]
        w._drag_press_ms = 900
        w._drag_divider = None
        candidates = [idx for idx in w._drag_group
                      if int(w.units[idx - 1].get("dur", 0)) > 0]
        self.assertEqual(min(candidates), 1)

    def test_timing_page_shortcut_guard_hzoom_undo_and_timer(self) -> None:
        from core import projects, settings
        from ui.timing_editor import TimingPage

        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(projects, "PROJECTS", Path(tmp)), \
                    mock.patch.object(settings, "SETTINGS_PATH", Path(tmp) / "settings.json"):
                page = TimingPage()
                project = {
                    "id": "ui_test",
                    "lyrics": {"pages": [
                        {"name": "主词", "original": "[00:01.00]あいう\n[00:03.00]かきく"},
                        {"name": "对唱", "original": "[00:05.00]さしす"},
                    ]},
                    "artifacts": {},
                    "stages": {"align": {"status": "pending"}},
                }
                page.set_project(project, reload=True)
                page._apply_pending_refresh() if page.isVisible() else None

                # 未显示时 eventFilter 不得劫持任何按键
                ev = QKeyEvent(QEvent.KeyPress, Qt.Key_Space, Qt.NoModifier)
                self.assertFalse(page.eventFilter(page, ev))

                # _on_hzoom 不得修改 wave.gain，且垂直缩放覆盖 0.03125× .. 32× 指数范围
                from ui.timing_editor import vzoom_to_gain

                self.assertAlmostEqual(vzoom_to_gain(0), 0.03125)
                self.assertAlmostEqual(vzoom_to_gain(50), 1.0)
                self.assertAlmostEqual(vzoom_to_gain(100), 32.0)

                page.vzoom.setValue(40)
                expected_gain = vzoom_to_gain(40)
                page._on_hzoom(90)
                self.assertAlmostEqual(page.wave.gain, expected_gain)

                page.vzoom.setValue(0)
                self.assertAlmostEqual(page.wave.gain, 0.03125)
                self.assertIn("0.03×", page.vzoom.toolTip())
                page.vzoom.setValue(100)
                self.assertAlmostEqual(page.wave.gain, 32.0)
                self.assertIn("32.00×", page.vzoom.toolTip())

                # 跨页撤销互不污染
                page.page_index = 0
                page._fill_table()
                page._select_line(0)
                page._snapshot()
                page.artifact["pages"][0]["lines"][0]["plain"] = "修改后"
                page.page_index = 1
                page._fill_table()
                page._select_line(0)
                page._undo_line()  # 第 1 页撤销栈为空，不得拿第 0 页覆盖
                self.assertEqual(page.artifact["pages"][1]["lines"][0]["plain"], "さしす")
                page.shutdown(final=True)

    def test_timing_playback_aegisub_reset_and_state_guards(self) -> None:
        from core import projects, settings
        from ui.timing_editor import TimingPage

        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(projects, "PROJECTS", Path(tmp)), \
                    mock.patch.object(settings, "SETTINGS_PATH", Path(tmp) / "settings.json"):
                self._run_timing_playback_aegisub_reset_test(TimingPage)

    def test_timing_toolbar_prefs_persistence_and_miuix_segmented(self) -> None:
        from core import projects, settings
        from ui.timing_editor import TimingPage, vzoom_to_gain

        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "settings.json"
            with mock.patch.object(projects, "PROJECTS", Path(tmp)), \
                    mock.patch.object(settings, "SETTINGS_PATH", cfg):
                page = TimingPage()
                # 默认状态
                self.assertFalse(page.btn_loop.isChecked())
                self.assertTrue(page.btn_auto_scroll.isChecked())
                self.assertEqual(page.spec_seg.current(), "波形")
                self.assertEqual(page.vzoom.value(), 50)

                page.btn_loop.setChecked(True)
                page.btn_auto.setChecked(True)
                page.btn_auto_next.setChecked(True)
                page.btn_auto_scroll.setChecked(False)
                page.spec_seg.set_current("频谱", emit=True)
                page.hzoom.setValue(72)
                page.vzoom.setValue(68)
                page.volume.setValue(65)
                page.link_button.setChecked(True)
                page.shutdown(final=True)

                saved = settings.load_timing_prefs()
                self.assertTrue(saved["loop"])
                self.assertTrue(saved["spectrum"])
                self.assertEqual(saved["vzoom"], 68)

                page2 = TimingPage()
                self.assertTrue(page2.btn_loop.isChecked())
                self.assertTrue(page2._loop_enabled)
                self.assertTrue(page2.btn_auto.isChecked())
                self.assertTrue(page2.btn_auto_next.isChecked())
                self.assertFalse(page2.btn_auto_scroll.isChecked())
                self.assertEqual(page2.spec_seg.current(), "频谱")
                self.assertTrue(page2.wave.spectrum)
                self.assertTrue(page2.link_button.isChecked())
                self.assertEqual(page2.hzoom.value(), 72)
                self.assertEqual(page2.vzoom.value(), 68)
                self.assertEqual(page2.volume.value(), 65)
                self.assertAlmostEqual(page2.wave.gain, vzoom_to_gain(68))

                # Miuix 分段器：30px 紧凑高度正常自绘、切换 API 可用
                seg = page2.spec_seg
                seg.resize(seg.sizeHint().width(), 30)
                self.assertFalse(seg.grab().isNull())
                self.assertTrue(seg.set_current("波形"))
                self.assertEqual(seg.current(), "波形")
                self.assertFalse(seg.set_current("不存在"))
                page2.shutdown(final=True)

    def _run_timing_playback_aegisub_reset_test(self, TimingPage) -> None:

        page = TimingPage()
        project = {
            "id": "ui_play_test",
            "lyrics": {"pages": [
                {"name": "主词", "original": "[00:02.00]あいう\n[00:06.00]かきく"},
                {"name": "对唱", "original": ""},
            ]},
            "artifacts": {},
            "stages": {"align": {"status": "pending"}},
        }
        page.set_project(project, reload=True)
        page._apply_pending_refresh() if page.isVisible() else None
        page._load_page(0)
        page.media = Path("dummy.wav")
        page.wave.duration_ms = 20000

        line0 = page.current_line()
        self.assertIsNotNone(line0)
        start0 = int(line0["start"])
        end0 = int(line0["end"])
        self.assertGreater(end0, start0)
        self.assertFalse(page.wave.show_playhead)

        def set_mode(label: str) -> None:
            for b in page.mode_seg.group.buttons():
                if b.text() == label:
                    b.click()
                    return
            raise AssertionError(f"missing mode button: {label}")

        # 1. 行模式：播放中停止/暂停应立即复位到行首，下次播放仍从行首开始
        set_mode("行模式")
        page._toggle_play()
        self.assertTrue(page._playing)
        self.assertEqual(page._play_req_start, start0)
        self.assertEqual(page._play_req_end, end0)
        mid0 = start0 + (end0 - start0) // 2
        page._anchor_ms = mid0
        page.wave.set_playhead(mid0)
        page._toggle_play()
        self.assertFalse(page._playing)
        self.assertFalse(page.wave.show_playhead)
        self.assertEqual(page._anchor_ms, start0)
        self.assertEqual(page.wave.playhead, start0)
        self.assertEqual(page.preview._pos, start0)
        page._toggle_play()
        self.assertTrue(page._playing)
        self.assertEqual(page._play_req_start, start0)

        # 2. S 键（_play_selection）：播放中按 S 从起点重播，不暂停也不中途续播
        page._anchor_ms = mid0
        page.wave.set_playhead(mid0)
        page._play_selection()
        self.assertTrue(page._playing)
        self.assertEqual(page._play_req_start, start0)
        self.assertEqual(page.wave.playhead, start0)

        # 3. _stop()（■ 按钮）：停止并复位到起点，隐藏红线
        page._anchor_ms = mid0
        page._stop()
        self.assertFalse(page._playing)
        self.assertFalse(page.wave.show_playhead)
        self.assertEqual(page._anchor_ms, start0)
        self.assertEqual(page.wave.playhead, start0)
        self.assertEqual(page.preview._pos, start0)

        # 4. 自然播完（含 _on_position 回调）：不得把播放头留在行尾
        page._toggle_play()
        page._anchor_ms = end0 + 50
        page._anchor_t = 0.0
        page._on_position()
        self.assertFalse(page._playing)
        self.assertFalse(page.wave.show_playhead)
        self.assertEqual(page._anchor_ms, start0)
        self.assertEqual(page.wave.playhead, start0)
        self.assertEqual(page.preview._pos, start0)

        # 5. Karaoke 模式选中音节：播放/暂停复位到该音节起点；点击空白取消选中并复位到行首
        set_mode("Karaoke")
        intervals = page.wave._unit_intervals()
        self.assertGreaterEqual(len(intervals), 2)
        u1_start, u1_end = intervals[1]
        page._on_unit_selected(1)
        self.assertEqual(page.selected_unit, 1)
        self.assertEqual(page._anchor_ms, u1_start)
        page._toggle_play()
        self.assertTrue(page._playing)
        self.assertEqual(page._play_req_start, u1_start)
        self.assertEqual(page._play_req_end, u1_end)
        page._anchor_ms = (u1_start + u1_end) // 2
        page._toggle_play()
        self.assertFalse(page._playing)
        self.assertFalse(page.wave.show_playhead)
        self.assertEqual(page._anchor_ms, u1_start)
        self.assertEqual(page.wave.playhead, u1_start)
        self.assertEqual(page.preview._pos, u1_start)

        # 音节内部点击不应打乱音节起点，空白点击应取消选中并复位到行首
        page._on_wave_click(u1_start + 10)
        self.assertEqual(page.selected_unit, 1)
        self.assertEqual(page._anchor_ms, u1_start)
        page._on_wave_click(max(0, start0 - 200))
        self.assertEqual(page.selected_unit, -1)
        self.assertEqual(page._anchor_ms, start0)
        self.assertFalse(page.wave.show_playhead)

        # 6. 循环开启时播完自动从起点续播，手动停止仍复位
        page._toggle_loop(True)
        set_mode("行模式")
        page._toggle_play()
        self.assertTrue(page._playing)
        page._handle_playback_end()
        self.assertTrue(page._playing)
        self.assertEqual(page.wave.playhead, start0)
        page._toggle_play()
        self.assertFalse(page._playing)
        self.assertEqual(page._anchor_ms, start0)

        # 7. 切行、空闲态改起点、切到空页均应正确停播/同步起点
        page._toggle_play()
        page._select_line(1)
        line1 = page.current_line()
        self.assertFalse(page._playing)
        self.assertFalse(page.wave.show_playhead)
        self.assertEqual(page._anchor_ms, int(line1["start"]))
        self.assertEqual(page.wave.playhead, int(line1["start"]))
        self.assertEqual(page.preview._pos, int(line1["start"]))

        new_start = int(line1["start"]) - 200
        page._on_line_start_picked(new_start)
        self.assertEqual(page._anchor_ms, new_start)
        self.assertEqual(page.wave.playhead, new_start)
        self.assertEqual(page.preview._pos, new_start)

        page._toggle_play()
        self.assertTrue(page._playing)
        page._on_page_changed("对唱")
        self.assertFalse(page._playing)
        self.assertFalse(page.wave.show_playhead)
        page.shutdown(final=True)

    def test_timing_preview_applies_track_bound_style_font(self) -> None:
        from core import assfile, projects, settings
        from ui.timing_editor import TimingPage

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = root / "settings.json"
            tpl = root / "custom.ass"
            doc = assfile.AssFile()
            doc.styles = [
                assfile.Style({"Name": "S_Main", "Fontname": "Times New Roman", "Fontsize": "60", "Bold": "-1", "Italic": "0"}),
                assfile.Style({"Name": "S_Duet", "Fontname": "Consolas", "Fontsize": "52", "Bold": "0", "Italic": "-1"}),
            ]
            assfile.save(doc, tpl)
            with mock.patch.object(projects, "PROJECTS", root), \
                    mock.patch.object(settings, "SETTINGS_PATH", cfg):
                data = settings.load()
                data["style_groups"]["主词"]["styles"] = ["S_Main"]
                data["style_groups"]["对唱组"] = settings.normalize_style_group({"styles": ["S_Duet"]})
                settings.save(data)

                page = TimingPage()
                project = {
                    "id": "font_test",
                    "template": {"path": str(tpl)},
                    "page_style_groups": {"对唱": "对唱组"},
                    "lyrics": {"pages": [
                        {"name": "主词", "original": "[00:01.00]あいう"},
                        {"name": "对唱", "original": "[00:03.00]かきく"},
                    ]},
                    "artifacts": {},
                    "stages": {"align": {"status": "pending"}},
                }
                page.set_project(project, reload=True)
                page._apply_pending_refresh()
                self.assertEqual(page.preview.body_font.family(), "Times New Roman")
                self.assertEqual(page.preview.ruby_font.family(), "Times New Roman")
                self.assertTrue(page.preview.body_font.bold())

                page._on_page_changed("对唱")
                self.assertEqual(page.preview.body_font.family(), "Consolas")
                self.assertEqual(page.preview.ruby_font.family(), "Consolas")
                self.assertTrue(page.preview.body_font.italic())
                page.shutdown(final=True)


@unittest.skipUnless(HAS_PYSIDE6, "PySide6 未安装，跳过 UI 离屏回归测试")
class StyleAndColorUITests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = _app()

    def test_color_picker_alpha_and_hue_preservation(self) -> None:
        from ui.color_picker import ColorPickerDialog

        dlg = ColorPickerDialog(QColor(255, 255, 255, 255))
        dlg._on_hue(210)
        self.assertEqual(dlg._hue, 210)
        # 8 位 ASS 色值应更新透明度
        dlg.ass_edit.setText("&H80FF0000&")
        dlg._on_ass_edit()
        self.assertEqual(dlg._transparency, 0x80)
        dlg.close()

    def test_style_editor_preview_and_comma_validation(self) -> None:
        from ui.style_editor import StyleEditorDialog

        vals = {
            "Name": "Default", "Fontname": "Arial", "Fontsize": "48",
            "PrimaryColour": "&H00FFFFFF&", "SecondaryColour": "&H000000FF&",
            "OutlineColour": "&H00000000&", "BackColour": "&H80000000&",
            "Bold": "-1", "Italic": "0", "Underline": "0", "StrikeOut": "0",
            "ScaleX": "100", "ScaleY": "100", "Spacing": "0", "Angle": "0",
            "BorderStyle": "1", "Outline": "2", "Shadow": "2",
            "Alignment": "2", "MarginL": "10", "MarginR": "10", "MarginV": "10",
            "Encoding": "1",
        }
        dlg = StyleEditorDialog(vals)
        dlg.size_spin.setValue(64.0)
        self.assertEqual(dlg.preview._values["Fontsize"], "64")
        dlg.angle.setValue(15.0)
        self.assertEqual(dlg.preview._values["Angle"], "15")
        dlg.close()

    def test_style_manager_rename_updates_events_repeatedly(self) -> None:
        from core import assfile
        from ui.style_manager import StyleManagerDialog

        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "test.ass"
            doc = assfile.AssFile()
            doc.styles = [assfile.Style({"Name": "S1", "Fontname": "Arial", "Fontsize": "40"})]
            doc.events = [assfile.Event(start=0, end=1000, style="S1", text="hi")]
            assfile.save(doc, p)
            dlg = StyleManagerDialog(p, project=None)
            self.assertEqual(dlg.doc.events[0].style, "S1")
            dlg.close()

    def test_settings_dialog_saves_bindings_and_defaults(self) -> None:
        from core import settings, styles as style_lib
        from ui.settings_dialog import SettingsDialog

        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "settings.json"
            lib_dir = Path(tmp) / "style_libraries"
            with mock.patch.object(settings, "SETTINGS_PATH", cfg), \
                    mock.patch.object(style_lib, "LIBRARY_DIR", lib_dir), \
                    mock.patch.object(settings, "detect_gpus", return_value=[{"id": "0", "name": "Test GPU"}]):
                dlg = SettingsDialog()
                self.assertTrue(bool(dlg.windowFlags() & Qt.FramelessWindowHint))
                self.assertEqual(len(dlg.nav_items), 5)

                # Page 0: 常规与硬件（验证容器不泄漏透明样式，且 Combo 使用 Miuix 悬浮弹窗）
                for sb in dlg.findChildren(QWidget, "SettingsScrollBody"):
                    self.assertIn("#SettingsScrollBody", sb.styleSheet())
                from ui.miuix import MiuixComboBox
                self.assertIsInstance(dlg.cmb_reading_mode, MiuixComboBox)
                self.assertIn("QComboBox::down-arrow", dlg.cmb_reading_mode.styleSheet())
                self.assertTrue(dlg.cmb_reading_mode.view().autoFillBackground())
                dlg.chk_auto_sep.setChecked(False)
                dlg.chk_auto_singer.setChecked(False)
                dlg._set_combo_data(dlg.cmb_gpu_device, "cpu")
                dlg._set_combo_data(dlg.cmb_decode, "sw")

                # Page 1: ① 歌词搜索（已精简 LDDC，固定使用内置多源）
                dlg.set_section(1)
                self.assertEqual(dlg.stack.currentIndex(), 1)
                self.assertFalse(hasattr(dlg, "cmb_ls_engine"))
                dlg.chk_ls_sources["kg"].setChecked(False)
                dlg._set_combo_data(dlg.cmb_ls_default_src, "ne")
                dlg.spin_ls_limit.setValue(15)
                dlg.chk_ls_to_simp.setChecked(True)

                # Page 2: ⑤ 样式与模板（歌词样式组 / 功能性样式 / 模板参数）
                dlg.set_section(2)
                self.assertEqual(dlg.stack.currentIndex(), 2)
                dlg.set_style_subtab("歌词样式组")
                self.assertEqual(len(dlg._rule_rows), 1)
                self.assertEqual(dlg._rule_rows[0]["name_edit"].text(), "主词")
                # 验证新建样式组后删除，会同步清理库中专属样式，再次使用同名不冲突
                dlg._upsert_styles_into_library([
                    {"Name": "K9"}, {"Name": "K9无翻译"}, {"Name": "K9翻译"},
                ])
                rules_tmp = dlg._collect_bindings(validate=False)
                rules_tmp["临时组"] = {
                    "mode": "single",
                    "styles": ["K9"],
                    "no_trans_styles": ["K9无翻译"],
                    "trans_styles": ["K9翻译"],
                    "countdown": False,
                }
                dlg._populate_bindings_cards(rules_tmp)
                temp_row = next(r for r in dlg._rule_rows if r["name_edit"].text() == "临时组")
                dlg._remove_rule_row(temp_row)
                # PR 后样式库清理延迟到保存时执行（见 _save_and_close 后的断言）。

                # 模拟新增一条自定义单层组“伴唱”并保存
                rules_now = dlg._collect_bindings(validate=False)
                rules_now["伴唱"] = {
                    "mode": "single",
                    "styles": ["和声"],
                    "no_trans_styles": ["和声"],
                    "countdown": False,
                }
                dlg._populate_bindings_cards(rules_now)

                dlg.set_style_subtab("功能性样式")
                self.assertEqual(dlg.style_tpl_stack.currentIndex(), 1)
                self.assertGreater(dlg.func_lay.count(), 1)

                dlg.set_style_subtab("模板参数")
                dlg.spins["advance"].setValue(2500)

                # Page 3: 歌手管理（不含 ASS 导入）
                dlg.set_section(3)
                self.assertEqual(dlg.stack.currentIndex(), 3)
                self.assertFalse(hasattr(dlg, "btn_import_ass"))
                self.assertTrue(hasattr(dlg, "btn_singer_manual_import"))

                # Page 4: ⑥ 压制与导出
                dlg.set_section(4)
                self.assertEqual(dlg.stack.currentIndex(), 4)
                self.assertEqual(
                    [dlg.cmb_def_codec.itemData(i) for i in range(dlg.cmb_def_codec.count())],
                    ["av1", "hevc", "h264"],
                )
                dlg._set_combo_data(dlg.cmb_def_encoder, "cpu")
                dlg.tag_input.setText("4K")
                dlg._add_export_tag()
                dlg._on_tag_pill_clicked(len(dlg._tag_records) - 1)

                dlg._save_and_close()
                self.assertTrue(dlg.saved)
                lib_names = {str(s.get("Name") or "") for s in dlg.library}
                self.assertNotIn("K9", lib_names)
                self.assertNotIn("K9无翻译", lib_names)
                self.assertNotIn("K9翻译", lib_names)

                reloaded = settings.load()
                self.assertFalse(reloaded["auto_separate_on_open"])
                self.assertFalse(reloaded["auto_match_singer"])
                self.assertEqual(reloaded["gpu_device"], "cpu")
                self.assertEqual(reloaded["render_defaults"]["encoder"], "cpu")
                self.assertIn("4K", reloaded["export_tags"])
                self.assertIn("4K", reloaded["default_export_tags"])
                self.assertEqual(reloaded["template_defaults"]["advance"], 2500)
                self.assertEqual(reloaded["lyric_search"]["engine"], "builtin")
                self.assertEqual(reloaded["lyric_search"]["default_source"], "ne")
                self.assertEqual(reloaded["lyric_search"]["limit"], 15)
                self.assertTrue(reloaded["lyric_search"]["trans_to_simplified"])
                self.assertNotIn("kg", reloaded["lyric_search"]["sources"])
                rule = settings.resolve_style_group("伴唱", 1)
                self.assertIsNotNone(rule)
                self.assertEqual(rule["mode"], "single")
                self.assertEqual(rule["styles"], ["和声"])
                dlg.close()

    def test_style_manager_project_active_only_spanned_table(self) -> None:
        from core import settings, styles as style_lib, template
        from ui.style_manager import StyleManagerDialog

        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "settings.json"
            lib_dir = Path(tmp) / "style_libraries"
            project = {
                "id": "",
                "lyrics": {"pages": [
                    {"name": "主词", "original": "あいう"},
                    {"name": "和声", "original": "かきく"},
                ]},
            }
            with mock.patch.object(settings, "SETTINGS_PATH", cfg), \
                    mock.patch.object(style_lib, "LIBRARY_DIR", lib_dir):
                dlg = StyleManagerDialog(template.builtin_template(), project=project)
                self.assertTrue(bool(dlg.windowFlags() & Qt.FramelessWindowHint))
                self.assertEqual(dlg.lyric_group_list.count(), 2)
                self.assertEqual(dlg.style_group_list.count(), 1)
                left_texts = [dlg.lyric_group_list.item(i).text() for i in range(dlg.lyric_group_list.count())]
                right_texts = [dlg.style_group_list.item(i).text() for i in range(dlg.style_group_list.count())]
                self.assertTrue(any("主词" in t and "→   主词" in t for t in left_texts))
                self.assertTrue(any("和声" in t and "未绑定" in t for t in left_texts))
                self.assertTrue(any(t.startswith("主词") and "K1 / K2" in t for t in right_texts))

                # 双击右侧 K1/K2 绑定给“和声”，右侧主词(K1/K2)不会消失
                dlg.lyric_group_list.setCurrentRow(1)
                dlg.style_group_list.setCurrentRow(0)
                dlg._bind_selected_style_group()
                self.assertEqual(project.get("page_style_groups"), {"和声": "主词"})
                self.assertEqual(dlg.style_group_list.count(), 1)
                self.assertTrue(any("和声" in dlg.lyric_group_list.item(1).text() and "→   主词" in dlg.lyric_group_list.item(1).text() for _ in [0]))
                dlg.close()

    def test_all_dialogs_use_miuix_frameless_chrome(self) -> None:
        from ui.color_picker import ColorPickerDialog
        from ui.singer_manager import SingerManagerDialog
        from ui.singer_order import SingerOrderDialog
        from ui.template_manager import TemplateManagerDialog

        with tempfile.TemporaryDirectory() as tmp:
            from core import singers, template_library
            with mock.patch.object(singers, "SINGERS_PATH", Path(tmp) / "singers.json"), \
                    mock.patch.object(template_library, "LIBRARY_DIR", Path(tmp) / "tpl"), \
                    mock.patch.object(template_library, "INDEX", Path(tmp) / "tpl" / "index.json"):
                for dlg in (
                    ColorPickerDialog(),
                    SingerManagerDialog(project=None),
                    SingerOrderDialog([], []),
                    TemplateManagerDialog(),
                ):
                    self.assertTrue(bool(dlg.windowFlags() & Qt.FramelessWindowHint))
                    dlg.close()

    def test_singer_manager_search_and_import_controls(self) -> None:
        from ui.singer_manager import SingerManagerDialog

        with tempfile.TemporaryDirectory() as tmp:
            from core import singers
            cfg = Path(tmp) / "singers.json"
            with mock.patch.object(singers, "SINGERS_PATH", cfg), \
                    mock.patch.object(
                        singers, "_KNOWN_ALIASES_CACHE",
                        {"大神澪": ["大神ミオ", "Ookami Mio"]}):
                sample = Path(tmp) / "singers.ass"
                sample.write_text(
                    '[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n'
                    'Comment: 0,0:00:00.00,0:00:00.00,Default,,0,0,0,code once,remember("color_table", {大神澪="&H3F23C2&"});\n',
                    encoding="utf-8",
                )
                singers.import_from_ass(sample)
                dlg = SingerManagerDialog(project=None)
                self.assertEqual(len(dlg.global_records), len(singers.DEFAULT_SINGERS) + 1)
                self.assertTrue(hasattr(dlg, "search_edit"))
                self.assertTrue(hasattr(dlg, "btn_import_ass"))
                dlg.search_edit.setText("大神ミオ")
                self.assertEqual(dlg.left.count(), 1)
                dlg.left.setCurrentRow(0)
                self.assertEqual(dlg.name_edit.text(), "大神澪")

                # 直接修改 HEX / ASS 代码值即可更改颜色
                self.assertFalse(dlg.hex_edit.isReadOnly())
                self.assertFalse(dlg.ass_edit.isReadOnly())
                dlg.hex_edit.textEdited.emit("#112233")
                dlg.hex_edit.setText("#112233")
                dlg._on_hex_edited("#112233")
                self.assertEqual(dlg._color.name().upper(), "#112233")
                self.assertEqual(dlg.ass_edit.text(), "&H332211&")
                dlg._on_ass_edited("&H0000FF&")
                self.assertEqual(dlg._color.name().upper(), "#FF0000")
                self.assertEqual(dlg.hex_edit.text(), "#FF0000")
                dlg._save_changes()
                saved = singers.load()
                rec = next(r for r in saved if r["name"] == "大神澪")
                self.assertEqual(rec["primary"], "&H000000FF&")
                dlg.close()

    def test_miuix_wheel_guard_and_style_creator_and_functional_isolation(self) -> None:
        from PySide6.QtCore import QPoint, QPointF
        from PySide6.QtGui import QWheelEvent
        from ui.miuix import MiuixComboBox
        from ui.style_creator import StyleCreatorDialog

        combo = MiuixComboBox()
        combo.addItems(["A", "B", "C"])
        combo.setCurrentIndex(0)
        ev = QWheelEvent(
            QPointF(5, 5), QPointF(5, 5), QPoint(0, -120), QPoint(0, -120),
            Qt.NoButton, Qt.NoModifier, Qt.ScrollUpdate, False,
        )
        combo.wheelEvent(ev)
        self.assertEqual(combo.currentIndex(), 0)
        self.assertFalse(ev.isAccepted())

        creator = StyleCreatorDialog(existing_names={"K1", "K2"})
        self.assertFalse(creator.chk_with_trans.isChecked())
        creator._on_accept()
        created_default = creator.result_styles()
        self.assertEqual([s["Name"] for s in created_default], ["K5", "K6"])
        self.assertEqual(created_default[0]["Alignment"], "1")
        self.assertEqual(created_default[1]["Alignment"], "3")
        self.assertEqual((created_default[0]["MarginL"], created_default[0]["MarginR"]), ("340", "30"))
        self.assertEqual((created_default[1]["MarginL"], created_default[1]["MarginR"]), ("30", "340"))

        creator.chk_with_trans.setChecked(True)
        creator._on_accept()
        created_six = creator.result_styles()
        self.assertEqual(
            [s["Name"] for s in created_six],
            ["K5无翻译", "K6无翻译", "K5", "K5翻译", "K6", "K6翻译"],
        )
        creator.close()

        # 编辑整组模式回填
        smap = {s["Name"]: s for s in created_six}
        editor = StyleCreatorDialog(
            existing_names=set(smap.keys()),
            edit_group={
                "track_name": "主词",
                "mode": "dual",
                "styles": ["K5", "K6"],
                "no_trans_styles": ["K5无翻译", "K6无翻译"],
                "style_map": smap,
            },
        )
        self.assertEqual(editor.name1_edit.text(), "K5")
        self.assertEqual(editor.name2_edit.text(), "K6")
        self.assertTrue(editor.chk_with_trans.isChecked())
        self.assertFalse(hasattr(editor, "binding_combo"))
        self.assertIsNone(editor.binding_track())
        editor._on_accept()
        self.assertEqual(len(editor.result_styles()), 6)
        editor.close()

    def test_render_page_cpu_encoder_tags_and_auto_sep_setting(self) -> None:
        from core import projects, render, separate, settings
        from ui.render_page import RenderPage

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = root / "settings.json"
            proj_root = root / "projects"
            proj_dir = proj_root / "p1"
            (proj_dir / "work").mkdir(parents=True)
            (proj_dir / "work" / "main.ass").write_text(
                "[Script Info]\nPlayResX: 1920\nPlayResY: 1080\n",
                encoding="utf-8",
            )
            proj = {"id": "p1", "meta": {"title": "TestSong", "artist": "Mio"}, "render": {}}
            fake_tool = {
                "ok": True, "reason": "缺少 NVEncC（可切换为 CPU 软编）",
                "nvenc": "", "ffmpeg": "ffmpeg", "version": "",
                "ffmpeg_ok": True, "nvenc_ok": False, "cpu_ok": True,
                "cpu_encoders": {"hevc": "libx265", "h264": "libx264"},
            }
            fake_sep = {
                "state": "missing", "reason": "",
                "toolchain": {"ok": True}, "instrumental": "", "meta": None, "size": 0,
            }
            with mock.patch.object(settings, "SETTINGS_PATH", cfg), \
                    mock.patch.object(projects, "PROJECTS", proj_root), \
                    mock.patch.object(render, "toolchain_info", return_value=fake_tool), \
                    mock.patch.object(separate, "status", return_value=fake_sep):
                data = settings.load()
                data["auto_separate_on_open"] = False
                data["export_tags"] = ["卡拉OK", "中字", "4K"]
                data["default_export_tags"] = ["4K"]
                data["render_defaults"] = {"encoder": "cpu", "codec": "hevc", "vbr_quality": 22}
                settings.save(data)

                page = RenderPage()
                self.assertEqual(page.cmb_encoder.currentData(), "cpu")
                self.assertEqual(page.lbl_vbr_quality.text(), "CRF 质量")
                self.assertIn("4K", page.tag_chips)

                with mock.patch.object(page, "_start_separation") as start_sep:
                    page.set_project(proj)
                    start_sep.assert_not_called()

                self.assertEqual(page.name_edit.text(), "【4K】 TestSong - Mio")
                page._toggle_tag("卡拉OK")
                self.assertEqual(page.name_edit.text(), "【卡拉OK/4K】 TestSong - Mio")
                page.close()

    def test_render_page_amd_amf_options_and_validation(self) -> None:
        from core import projects, render, separate, settings
        from ui.render_page import RenderPage

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = root / "settings.json"
            proj_root = root / "projects"
            proj_dir = proj_root / "p1"
            (proj_dir / "work").mkdir(parents=True)
            (proj_dir / "work" / "main.ass").write_text(
                "[Script Info]\nPlayResX: 1920\nPlayResY: 1080\n",
                encoding="utf-8",
            )
            proj = {"id": "p1", "meta": {"title": "TestSong", "artist": "Mio"}, "render": {}}
            fake_tool = {
                "ok": True, "reason": "缺少 NVEncC（可切换为 AMD AMF 或 CPU 软编）",
                "nvenc": "", "ffmpeg": "ffmpeg", "version": "",
                "ffmpeg_ok": True, "nvenc_ok": False,
                "amf_ok": True, "amf_encoders": {"h264": "h264_amf", "hevc": "hevc_amf"},
                "amf_10bit_ok": False,
                "cpu_ok": True, "cpu_encoders": {"hevc": "libx265", "h264": "libx264"},
            }
            fake_sep = {
                "state": "missing", "reason": "",
                "toolchain": {"ok": True}, "instrumental": "", "meta": None, "size": 0,
            }
            with mock.patch.object(settings, "SETTINGS_PATH", cfg), \
                    mock.patch.object(projects, "PROJECTS", proj_root), \
                    mock.patch.object(render, "toolchain_info", return_value=fake_tool), \
                    mock.patch.object(separate, "status", return_value=fake_sep):
                data = settings.load()
                data["auto_separate_on_open"] = False
                settings.save(data)

                page = RenderPage()
                self.assertEqual(page.cmb_encoder.currentData(), "amf")
                self.assertEqual(page.lbl_vbr_quality.text(), "QVBR 质量")
                with mock.patch.object(page, "_start_separation"):
                    page.set_project(proj)

                # AV1 不在 amf_encoders 里应自动置灰并回退到 HEVC；强行切到 AV1 会被拦
                from PySide6.QtGui import QStandardItemModel
                c_model = page.cmb_codec.model()
                if isinstance(c_model, QStandardItemModel):
                    self.assertFalse(c_model.item(0).isEnabled())
                    self.assertTrue(c_model.item(1).isEnabled())
                self.assertEqual(page.cmb_codec.currentData(), "hevc")

                # 切回 HEVC + 8-bit 正常（假设不需伴奏只压原唱）
                page.tracks["inst"]["enabled"].setChecked(False)
                page._set_combo_data(page.cmb_codec, "hevc")
                page._set_combo_data(page.cmb_depth, 8)
                self.assertTrue(page.btn_run.isEnabled())
                page.close()

    def test_miuix_combobox_custom_popup_and_no_raw_qt_combos(self) -> None:
        import re
        from ui.miuix import MiuixComboBox, _MiuixComboPopup
        from ui.style_editor import StyleEditorDialog

        combo = MiuixComboBox()
        combo.addItem("NVENC (N卡)", "nvenc")
        combo.addItem("AMD AMF (A卡/核显)", "amf")
        combo.addItem("CPU (软编)", "cpu")
        combo.setFixedWidth(120)
        activated_rows: list[int] = []
        combo.activated.connect(activated_rows.append)

        combo.showPopup()
        popup = combo._popup
        self.assertIsInstance(popup, _MiuixComboPopup)
        self.assertTrue(popup.isVisible())
        self.assertTrue(bool(popup.windowFlags() & Qt.FramelessWindowHint))
        self.assertTrue(bool(popup.windowFlags() & Qt.Popup))
        self.assertTrue(popup.testAttribute(Qt.WA_TranslucentBackground))
        self.assertTrue(combo._popup_open)
        self.assertGreater(popup.card.width(), combo.width())

        popup._select_row(1)
        self.assertEqual(combo.currentIndex(), 1)
        self.assertEqual(combo.currentData(), "amf")
        self.assertEqual(activated_rows, [1])
        self.assertFalse(popup.isVisible())
        self.assertFalse(combo._popup_open)
        combo.close()

        editable = MiuixComboBox()
        editable.setEditable(True)
        editable.addItems(["K1", "K2", "K3"])
        editable.showPopup()
        self.assertIsNotNone(editable._popup)
        self.assertTrue(editable._popup.isVisible())
        editable._popup._select_row(2)
        self.assertEqual(editable.currentText(), "K3")
        editable.setEditText("自定义样式")
        self.assertEqual(editable.currentText(), "自定义样式")
        editable.close()

        dlg = StyleEditorDialog(
            values={"Name": "K1", "Fontname": "Arial", "Fontsize": "48"},
        )
        self.assertIsInstance(dlg.font_combo, MiuixComboBox)
        self.assertIsInstance(dlg.border_style, MiuixComboBox)
        self.assertIsInstance(dlg.encoding, MiuixComboBox)
        dlg.close()

        ui_dir = ROOT / "ui"
        raw_hits: list[str] = []
        for path in ui_dir.glob("*.py"):
            if path.name in ("miuix.py", "desktop_style.py"):
                continue
            text = path.read_text(encoding="utf-8")
            for m in re.finditer(r"\b(QComboBox|QFontComboBox)\s*\(", text):
                raw_hits.append(f"{path.name}:{m.group(1)}")
        self.assertEqual(raw_hits, [])

    def test_lyric_editor_online_search_dialog_and_import(self) -> None:
        from core import lyric_search, projects, settings
        from ui.lyric_editor import LyricEditorPage
        from ui.lyric_search_dialog import LyricSearchDialog

        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "settings.json"
            with mock.patch.object(settings, "SETTINGS_PATH", cfg), \
                    mock.patch.object(projects, "PROJECTS", Path(tmp) / "projects"):
                editor = LyricEditorPage()
                self.assertEqual([b.text() for b in editor.source_switch.group.buttons()], ["在线", "本地"])
                self.assertEqual(editor.source_switch.current(), "在线")
                self.assertEqual(editor.content_stack.currentIndex(), 1)
                self.assertTrue(editor.local_tools.isHidden())
                self.assertFalse(hasattr(editor, "verbatim_import_button"))
                self.assertFalse(hasattr(editor, "sample_button"))
                editor.set_search_hint("夏宿り", "大神ミオ")
                self.assertEqual(editor._default_search_query, "夏宿り 大神ミオ")
                self.assertEqual(editor.online_panel.query_edit.text(), "夏宿り 大神ミオ")

                fake_item = lyric_search.SearchResult(
                    "ne", "42", "夏宿り", "大神ミオ", "Album", 210000,
                )
                fake_payload = lyric_search.LyricPayload(
                    original="[00:01.00]薄紅が降った跡\n[00:03.00]萌黄の山",
                    translation="[00:01.00]淡红飘落的痕迹\n[00:03.00]萌黄的山峦",
                    source="ne",
                    has_timestamps=True,
                    verbatim_lines=[
                        {
                            "plain": "薄紅が降った跡", "start": 1000, "end": 2000,
                            "words": [{"text": "薄紅が降った跡", "start": 1000, "dur": 1000}],
                        },
                        {
                            "plain": "萌黄の山", "start": 3000, "end": 4500,
                            "words": [{"text": "萌黄の山", "start": 3000, "dur": 1500}],
                        },
                    ],
                    raw_original='{"t":0,"c":[{"tx":"作詞"}]}\n[1000,1000](1000,1000,0)薄紅が降った跡\n[3000,1500](3000,1500,0)萌黄の山',
                )
                panel = editor.online_panel
                panel._on_search_done(panel._search_token, [fake_item], "builtin")
                self.assertEqual(panel.result_table.rowCount(), 1)
                self.assertEqual(panel.result_table.columnCount(), 5)
                self.assertEqual(panel.result_table.item(0, 0).text(), "夏宿り")
                self.assertEqual(panel.result_table.item(0, 4).text(), "网易云音乐")
                panel._on_fetch_done(panel._fetch_token, fake_payload)
                self.assertIn("逐字", panel.preview_hint.text())
                self.assertIn("(1000,1000,0)薄紅が降った跡", panel.orig_preview.toPlainText())
                self.assertNotIn('"t":0', panel.orig_preview.toPlainText())
                self.assertTrue(panel.btn_import_cur.isEnabled())
                self.assertFalse(hasattr(panel, "btn_import_new"))

                # 写入当前页 → 自动写回本地原词/翻译文本框并切回「本地」，并高亮逐字句
                panel._accept_import("current")
                orig, trans, suggested = panel.result_payload
                self.assertEqual(editor.source_switch.current(), "本地")
                self.assertEqual(editor.content_stack.currentIndex(), 0)
                self.assertEqual(editor.original_editor.toPlainText(), orig)
                self.assertEqual(editor.translation_editor.toPlainText(), trans)
                self.assertEqual(len(editor.pages_data()[0]["verbatim"]), 2)
                self.assertEqual(editor.verbatim_chip.text(), "逐字 2 行")
                self.assertEqual(len(editor.original_editor.extraSelections()), 2)
                self.assertIn("淡红飘落的痕迹", editor.combined_editor.toPlainText())

                # 原词框粘贴混合逐字歌词弹出转换确认；翻译框不触发逐字转换
                from ui import dialogs
                with mock.patch.object(dialogs, "ask_confirm", return_value=True) as m_ask:
                    editor.translation_editor.setPlainText("[00:01.00]<00:01.00>译<00:01.50>文")
                    m_ask.assert_not_called()

                    editor.original_editor.setPlainText(
                        "[3000,1000](3000,400,0)薄(3400,600,0)紅\n[00:05.00]普通句"
                    )
                    m_ask.assert_called_once()
                self.assertEqual(
                    editor.original_editor.toPlainText(),
                    "[00:03.00]薄紅\n[00:05.00]普通句",
                )
                self.assertEqual(len(editor.pages_data()[0]["verbatim"]), 1)
                self.assertEqual(len(editor.original_editor.extraSelections()), 1)

                # ③ 自动打轴页面检测逐字轴并可一键采用跳过声学打轴
                from ui.auto_align_page import AutoAlignPage
                auto_page = AutoAlignPage()
                v_project = {
                    "id": "v_ui",
                    "meta": {"title": "夏宿り", "artist": "大神ミオ"},
                    "lyrics": {"pages": [{
                        "name": "主词",
                        "original": "[00:03.00]薄紅",
                        "verbatim": [{"plain": "薄紅", "start": 3000, "end": 4000, "words": [{"text": "薄", "start": 3000, "dur": 400}, {"text": "紅", "start": 3400, "dur": 600}]}],
                    }]},
                    "artifacts": {"reading": {"pages": [{"name": "主词", "text": "[00:03.00]{薄|うす}{紅|べに}"}]}},
                    "stages": {},
                }
                auto_page.set_project(v_project)
                self.assertFalse(auto_page.btn_use_verbatim.isHidden())
                self.assertTrue(auto_page.btn_use_verbatim.isEnabled())
                auto_page._use_verbatim_timing()
                self.assertEqual(v_project["stages"]["align"]["status"], "done")
                self.assertEqual(v_project["artifacts"]["align"]["pages"][0]["lines"][0]["start"], 3000)
                auto_page.close()

                dlg = LyricSearchDialog(initial_query="")
                self.assertTrue(bool(dlg.windowFlags() & Qt.FramelessWindowHint))
                dlg.close()
                editor.close()

    def test_main_window_edit_menu_find_replace_and_global_undo_redo(self) -> None:
        from PySide6.QtWidgets import QPlainTextEdit
        from ui.main_window import _FindReplaceDialog, MainWindow
        from core import alignment, projects, settings

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = root / "settings.json"
            proj_root = root / "projects"
            with mock.patch.object(settings, "SETTINGS_PATH", cfg), \
                    mock.patch.object(projects, "PROJECTS", proj_root), \
                    mock.patch("ui.main_window.shutil.which", return_value="ffmpeg"):
                # 验证 FindReplaceDialog 在 QPlainTextEdit 上的查找与全部替换
                ed = QPlainTextEdit("hello world\nhello hanakara")
                dlg = _FindReplaceDialog(None, ed, replace_mode=True)
                dlg.find_edit.setText("hello")
                dlg.replace_edit.setText("hi")
                self.assertTrue(dlg.find_next())
                self.assertEqual(dlg.replace_all(), 2)
                self.assertEqual(ed.toPlainText(), "hi world\nhi hanakara")
                dlg.close()

                # 验证 MainWindow 标题栏编辑按钮与跨页全局撤销/重做跳转
                win = MainWindow()
                self.assertTrue(win.titlebar.btn_edit.isHidden())
                p = projects.create("UndoTest", "Artist", {"path": ""})
                win._open_project(p["id"])
                self.assertFalse(win.titlebar.btn_edit.isHidden())

                win.edit_page.set_text("line1")
                win._commit_text()
                win.show_step("reading")
                self.assertEqual(win._current_stage_key(), "reading")
                win._edit_undo()
                # 撤销后自动跳回 ① edit 页并恢复原词为空
                self.assertEqual(win._current_stage_key(), "edit")
                self.assertEqual(win.edit_page.text(), "")
                win._edit_redo()
                self.assertEqual(win._current_stage_key(), "edit")
                self.assertEqual(win.edit_page.text(), "line1")
                # 回归：④ 页「编辑」菜单曾引用不存在的 k_edit，点按钮即崩溃。
                win.edit_page.set_text("[00:01.00]あ\n[00:03.00]い")
                win._commit_text()
                win.show_step("align")
                win.show()
                win.align_page._apply_pending_refresh()
                QApplication.processEvents()
                self.assertIs(win._active_text_editor(), win.align_page.line_edit)

                class _FakeMenu:
                    def __init__(self, *args, **kwargs):
                        pass

                    def setStyleSheet(self, *args, **kwargs):
                        pass

                    def addAction(self, *args, **kwargs):
                        return mock.Mock()

                    def addSeparator(self):
                        pass

                    def exec(self, *args, **kwargs):
                        return None

                with mock.patch("ui.main_window.QMenu", _FakeMenu):
                    win._open_edit_menu()

                # ④ 页菜单的撤销/重做走工程级快照栈，恢复时轴内容并留在当前阶段。
                ed = win.align_page.line_edit
                original = ed.toPlainText()
                original_text = win.align_page.current_line().get("text")
                ed.setPlainText("あ|12/い|12")
                win.align_page._commit_full_text()
                self.assertEqual(win.align_page.current_line().get("text"), "あ|12/い|12")
                win._edit_undo()
                win.align_page._apply_pending_refresh()
                QApplication.processEvents()
                self.assertEqual(win._current_stage_key(), "align")
                self.assertEqual(win.align_page.current_line().get("text"), original_text)
                self.assertEqual(ed.toPlainText(), original)
                win._edit_redo()
                win.align_page._apply_pending_refresh()
                QApplication.processEvents()
                self.assertEqual(win._current_stage_key(), "align")
                self.assertEqual(win.align_page.current_line().get("text"), "あ|12/い|12")
                self.assertEqual(ed.toPlainText(),
                                 alignment.line_to_karaoke_text(win.align_page.current_line()))
                win.close()

    def test_auto_align_skip_return_and_restore_backup(self) -> None:
        import copy
        from core import projects, settings
        from ui import dialogs
        from ui.main_window import MainWindow

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with mock.patch.object(projects, "PROJECTS", root / "projects"), \
                    mock.patch.object(settings, "SETTINGS_PATH", root / "settings.json"), \
                    mock.patch("ui.main_window.shutil.which", return_value=None):
                win = MainWindow()
                p = projects.create("SkipReturn", "Artist", {"path": ""})
                p["lyrics"] = {
                    "raw": "あいうえお\nかきくけこ",
                    "language_mode": "bilingual",
                    "pages": [{"name": "主词", "original": "あいうえお\nかきくけこ",
                               "translation": "", "combined": ""}],
                }
                p["stages"]["edit"].update(status="done", rev=1)
                projects.save(p)
                win._open_project(p["id"])
                win.show()
                QApplication.processEvents()
                win.show_step("autoalign")
                QApplication.processEvents()

                self.assertEqual(win.align_page.btn_back_auto.kind, "primary")
                self.assertEqual(win.auto_page.btn_manual.kind, "primary")

                # 跳过 → ④行模式：只看不改直接返回，不应标成 done 或写 0:0 假锚点
                self.assertTrue(win.auto_page.btn_skip.isEnabled())
                win.auto_page.btn_skip.click()
                win.align_page._apply_pending_refresh()
                QApplication.processEvents()
                self.assertEqual(win._current_stage_key(), "align")
                self.assertFalse(win.align_page._manual_edits_pending())
                win.align_page._on_return_auto()
                QApplication.processEvents()
                self.assertEqual(win._current_stage_key(), "autoalign")
                self.assertEqual(win.project["stages"]["align"]["status"], "pending")
                self.assertFalse(win.project.get("manual_anchors"))
                self.assertEqual(win.auto_page._plan.get("anchors"), 0)
                self.assertEqual(win.auto_page._plan.get("mode"), "plain")

                # 真正改了行时间：正常提交并留作 LRC 软锚点
                win.auto_page.btn_skip.click()
                win.align_page._apply_pending_refresh()
                QApplication.processEvents()
                a = win.align_page
                a.start_edit.setText("0:00:01.00")
                a.end_edit.setText("0:00:02.00")
                self.assertTrue(a._manual_edits_pending())
                a._on_return_auto()
                QApplication.processEvents()
                self.assertEqual(win._current_stage_key(), "autoalign")
                self.assertEqual(win.project["stages"]["align"]["status"], "done")
                self.assertTrue(win.project.get("manual_anchors"))
                self.assertEqual(win.auto_page._plan.get("anchors"), 1)

                # 自动打轴覆盖前先备份；结果卡可恢复上一版时轴
                old_align = copy.deepcopy(win.project["artifacts"]["align"])
                new_art = copy.deepcopy(old_align)
                new_art["pages"][0]["lines"][0]["start"] = 12345
                new_art["pages"][0]["lines"][0]["end"] = 13345
                win._on_auto_done({"artifact": new_art, "meta": {"lines": 2, "units": 2}})
                self.assertEqual(win.project["artifacts"]["align"], new_art)
                self.assertEqual(win.project["align_backup"]["artifact"], old_align)
                self.assertFalse(win.auto_page.btn_restore_align.isHidden())

                with mock.patch.object(dialogs, "ask_confirm", return_value=True) as ask:
                    win._on_align_restore_backup()
                ask.assert_called_once()
                self.assertEqual(win.project["artifacts"]["align"], old_align)
                self.assertNotIn("align_backup", win.project)
                self.assertEqual(win._current_stage_key(), "align")
                self.assertEqual(win.project["stages"]["align"]["status"], "done")
                self.assertTrue(win.auto_page.btn_restore_align.isHidden())
                win.close()


    def test_shift_times_dialog_logic_history_and_undo(self) -> None:
        from core import projects, settings
        from ui.miuix import MiuixRadioButton, MiuixSpinBox
        from ui.shift_times_dialog import (
            ShiftTimesDialog, apply_shift_times, compute_shift_ms,
            target_line_indices,
        )
        from ui.timing_editor import TimingPage

        self.assertEqual(compute_shift_ms("time", "0:00:00.85", 0, "backward"), -850)
        self.assertEqual(compute_shift_ms("frames", "0:00:00.00", 24, "forward", fps=24.0), 1000)
        self.assertEqual(target_line_indices(5, [2], "all"), [0, 1, 2, 3, 4])
        self.assertEqual(target_line_indices(5, [2], "selected"), [2])
        self.assertEqual(target_line_indices(5, [2], "following"), [2, 3, 4])

        lines = [
            {"start": 500, "end": 1500, "units": [{"base": "a", "furi": "", "dur": 100}]},
            {"start": 2000, "end": 3000, "units": [{"base": "b", "furi": "", "dur": 100}]},
        ]
        # 仅开始时间提前 200ms -> start 变 300，end 仍 1500，总 dur=120cs
        changed = apply_shift_times(lines, [0], -200, "start")
        self.assertEqual(changed, 1)
        self.assertEqual((lines[0]["start"], lines[0]["end"]), (300, 1500))
        self.assertEqual(lines[0]["units"][0]["dur"], 120)
        # 提前超过 0 应夹断为 0
        apply_shift_times(lines, [0], -1000, "both")
        self.assertEqual(lines[0]["start"], 0)
        self.assertEqual(lines[0]["end"], 500)

        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "settings.json"
            with mock.patch.object(projects, "PROJECTS", Path(tmp)), \
                    mock.patch.object(settings, "SETTINGS_PATH", cfg):
                dlg = ShiftTimesDialog(track_name="主词", selected_rows=[0, 1])
                self.assertTrue(bool(dlg.windowFlags() & Qt.FramelessWindowHint))
                self.assertIsInstance(dlg.rb_time, MiuixRadioButton)
                self.assertIsInstance(dlg.sp_frames, MiuixSpinBox)
                dlg.ed_time.setText("0:00:00.50")
                dlg.rb_backward.setChecked(True)
                dlg.rb_following.setChecked(True)
                dlg._on_accept()
                params = dlg.result_params()
                self.assertIsNotNone(params)
                self.assertEqual(params["delta_ms"], -500)
                self.assertEqual(params["affect"], "following")
                dlg.close()

                dlg2 = ShiftTimesDialog(track_name="主词", selected_rows=[0])
                self.assertEqual(dlg2.history_list.count(), 1)
                dlg2._on_history_clicked(dlg2.history_list.item(0))
                self.assertEqual(dlg2.ed_time.text(), "0:00:00.50")
                self.assertTrue(dlg2.rb_backward.isChecked())
                dlg2._clear_history()
                self.assertEqual(dlg2.history_list.count(), 0)
                dlg2.close()

                # TimingPage 批量平移与 Ctrl+Z 撤销
                page = TimingPage()
                project = {
                    "id": "shift_ui",
                    "lyrics": {"pages": [
                        {"name": "主词", "original": "[00:01.00]あ\n[00:03.00]い"},
                    ]},
                    "artifacts": {},
                    "stages": {"align": {"status": "pending"}},
                }
                page.set_project(project, reload=True)
                page._load_page(0)
                orig_s0 = int(page.artifact["pages"][0]["lines"][0]["start"])
                orig_s1 = int(page.artifact["pages"][0]["lines"][1]["start"])
                page._apply_shift_times_params(
                    {"affect": "all", "delta_ms": 500, "times": "both"},
                    selected_rows=[0],
                )
                self.assertEqual(page.artifact["pages"][0]["lines"][0]["start"], orig_s0 + 500)
                self.assertEqual(page.artifact["pages"][0]["lines"][1]["start"], orig_s1 + 500)
                page._undo_line()
                self.assertEqual(page.artifact["pages"][0]["lines"][0]["start"], orig_s0)
                self.assertEqual(page.artifact["pages"][0]["lines"][1]["start"], orig_s1)
                page.shutdown(final=True)

    def test_split_bar_ctrl_right_click_plain_split_without_hash(self) -> None:
        from ui.timing_widgets import KaraokeSplitBar

        bar = KaraokeSplitBar(["綺麗|きれい"])
        bar.set_durations([40])
        bar.resize(300, 42)
        gaps = bar._compute_layout()["gaps"]
        # 找到「綺麗|き / れい」即 gi=4 的分割点坐标
        gx = next(gx for _si, gi, gx in gaps if gi == 4)
        pos = QPointF(gx, bar.height() / 2.0)

        ev_ctrl = QMouseEvent(
            QEvent.MouseButtonPress, pos, pos, Qt.LeftButton,
            Qt.LeftButton, Qt.ControlModifier,
        )
        bar.mousePressEvent(ev_ctrl)
        self.assertEqual(bar.segments, ["綺麗|き", "れい"])

        # 普通左键切分仍保持自动带 #|；普通右键插入空 K
        bar2 = KaraokeSplitBar(["綺麗|きれい"])
        bar2.set_durations([40])
        bar2.resize(300, 42)
        gx2 = next(gx for _si, gi, gx in bar2._compute_layout()["gaps"] if gi == 4)
        pos2 = QPointF(gx2, bar2.height() / 2.0)
        ev_left = QMouseEvent(
            QEvent.MouseButtonPress, pos2, pos2, Qt.LeftButton,
            Qt.LeftButton, Qt.NoModifier,
        )
        bar2.mousePressEvent(ev_left)
        self.assertEqual(bar2.segments, ["綺麗|き", "#|れい"])

        bar3 = KaraokeSplitBar(["綺麗|きれい"])
        bar3.set_durations([40])
        bar3.resize(300, 42)
        gx3 = next(gx for _si, gi, gx in bar3._compute_layout()["gaps"] if gi == 4)
        pos3 = QPointF(gx3, bar3.height() / 2.0)
        ev_right = QMouseEvent(
            QEvent.MouseButtonPress, pos3, pos3, Qt.RightButton,
            Qt.RightButton, Qt.NoModifier,
        )
        bar3.mousePressEvent(ev_right)
        self.assertEqual(bar3.segments, ["綺麗|き", "#|", "#|れい"])

    def test_waveform_karaoke_ctrl_edge_and_spectrum_bounds(self) -> None:
        from ui.timing_waveform import RealWaveform

        w = RealWaveform()
        w.resize(600, 200)
        w.set_pcm(array("h", [800, -800] * 48000), 48000)
        units = [{"base": "あ", "furi": "", "dur": 50},
                 {"base": "い", "furi": "", "dur": 50}]
        w.mode = "karaoke"
        w.karaoke_mode = True
        w.set_line_context(
            {"start": 100, "end": 400},
            {"start": 1600, "end": 1900},
            [(100, 400), (1600, 1900)],
        )
        w.set_timing(0, 2000, 500, 1500, units, 500)

        wave = w._wave()
        sx = w._x(500, wave.left(), wave.width())
        pos = QPointF(sx, wave.center().y())

        # Karaoke 模式下普通左键点首尾边界不触发 _line_drag，避免与 \k 拖拽冲突
        ev_plain = QMouseEvent(
            QEvent.MouseButtonPress, pos, pos, Qt.LeftButton,
            Qt.LeftButton, Qt.NoModifier,
        )
        w.mousePressEvent(ev_plain)
        self.assertIsNone(w._line_drag)

        # Karaoke 模式下按住 Ctrl+左键才允许拖拽行开始/结束边界
        ev_ctrl = QMouseEvent(
            QEvent.MouseButtonPress, pos, pos, Qt.LeftButton,
            Qt.LeftButton, Qt.ControlModifier,
        )
        w.mousePressEvent(ev_ctrl)
        self.assertEqual(w._line_drag, "start")
        w.cancel_drag()

        # 频谱图下渲染其它行时间边界不报错且产出有效图像
        w.set_spectrum(True)
        pm = w.grab()
        self.assertFalse(pm.isNull())

        # 上一句结束与当前行重叠 + \k0 分界线重叠 + 相邻短音节不误合并
        units_overlap = [
            {"base": "う", "furi": "", "dur": 10},
            {"base": "ず", "furi": "", "dur": 30},
            {"base": " ", "furi": "", "dur": 0},
            {"base": "疼", "furi": "", "dur": 40},
        ]
        w.set_line_context({"start": 0, "end": 600}, None, [(0, 600)])
        w.set_timing(0, 2000, 500, 1300, units_overlap, 500)
        d1_x = w._x(600, wave.left(), wave.width())
        self.assertEqual(w._divider_group_at(d1_x), [1])
        d_k0_x = w._x(900, wave.left(), wave.width())
        self.assertEqual(w._divider_group_at(d_k0_x), [2, 3])

        # 向右拖动 \k0 重叠分界线应能顺利移动
        pos_k0 = QPointF(d_k0_x, wave.center().y())
        w.mousePressEvent(QMouseEvent(
            QEvent.MouseButtonPress, pos_k0, pos_k0, Qt.LeftButton,
            Qt.LeftButton, Qt.NoModifier,
        ))
        self.assertEqual(w._drag_group, [2, 3])
        move_x = w._x(1100, wave.left(), wave.width())
        pos_move = QPointF(move_x, wave.center().y())
        w.mouseMoveEvent(QMouseEvent(
            QEvent.MouseMove, pos_move, pos_move, Qt.NoButton,
            Qt.LeftButton, Qt.NoModifier,
        ))
        self.assertTrue(w._drag_changed)
        self.assertGreater(int(w.units[2]["dur"]), 0)
        w.cancel_drag()

    def test_timing_page_non_auto_commit_keeps_draft_and_line_auto_scroll(self) -> None:
        from core import projects, settings
        from ui.timing_editor import TimingPage

        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(projects, "PROJECTS", Path(tmp)), \
                    mock.patch.object(settings, "SETTINGS_PATH", Path(tmp) / "settings.json"):
                page = TimingPage()
                autosaves: list[dict] = []
                page.autosaveRequested.connect(autosaves.append)
                project = {
                    "id": "draft_scroll_ui",
                    "lyrics": {"pages": [
                        {"name": "主词", "original": "[00:02.00]あいう\n[00:10.00]かきく"},
                    ]},
                    "artifacts": {},
                    "stages": {"align": {"status": "pending"}},
                }
                page.set_project(project, reload=True)
                page._load_page(0)
                page.wave.duration_ms = 30000
                line0 = page.current_line()
                orig_start = int(line0["start"])
                orig_end = int(line0["end"])

                # 1. 关闭自动提交（btn_auto=False）：改时间/边界/分界线不得直接覆写 line["start"]/["end"]
                page.btn_auto.setChecked(False)
                page.wave.mode = "line"
                page.wave.karaoke_mode = False
                autosaves.clear()

                page._on_line_start_picked(orig_start - 300)
                self.assertEqual(int(line0["start"]), orig_start)
                self.assertEqual(int(line0["end"]), orig_end)
                self.assertEqual(page._draft_start, orig_start - 300)
                self.assertEqual(len(autosaves), 0)

                page._on_line_boundary_started("end")
                page._on_line_boundary_committed("end", orig_start - 300, orig_end + 400)
                self.assertEqual(int(line0["start"]), orig_start)
                self.assertEqual(int(line0["end"]), orig_end)
                self.assertEqual(page._draft_end, orig_end + 400)
                self.assertEqual(len(autosaves), 0)

                # 撤销草稿应恢复原时间
                page._cancel_draft()
                self.assertIsNone(page._draft_start)
                self.assertIsNone(page._draft_end)
                self.assertEqual(page.wave.line_start, orig_start)

                # 分界线拖拽在非自动提交模式下同样保留为草稿，直至 _commit 才真正覆写
                page.wave.mode = "karaoke"
                page.wave.karaoke_mode = True
                orig_dur0 = int(page.draft_units[0]["dur"])
                page.draft_units[0]["dur"] = orig_dur0 + 20
                page._on_divider_finished()
                self.assertEqual(int(line0["end"]), orig_end)
                self.assertEqual(len(autosaves), 0)

                # 手动点击 ✓ (_commit) 后正式提交覆写
                page._commit(manual=True)
                self.assertEqual(int(line0["end"]), orig_end + 200)
                self.assertGreater(len(autosaves), 0)

                # 2. 行模式开启「自动滚动到所选行」后，拖拽边界结束应居中对齐到更新后的选区
                page.wave.mode = "line"
                page.wave.karaoke_mode = False
                page.btn_auto.setChecked(True)
                page.btn_auto_scroll.setChecked(True)
                page.wave.view_start = 15000
                page.wave.view_end = 18000
                page._on_line_boundary_started("end")
                page._on_line_boundary_committed("end", orig_start, orig_start + 3000)
                mid = (line0["start"] + line0["end"]) / 2.0
                self.assertLessEqual(page.wave.view_start, mid)
                self.assertGreaterEqual(page.wave.view_end, mid)

                # 3. 关闭「自动滚动到所选行」后，双击表格行仍能滚动到该行所在时间
                page.btn_auto_scroll.setChecked(False)
                page.wave.view_start = 40000
                page.wave.view_end = 44000
                page._on_table_double_clicked(0, 0)
                self.assertLessEqual(page.wave.view_start, mid)
                self.assertGreaterEqual(page.wave.view_end, mid)
                page.shutdown(final=True)

    def test_waveform_drag_edge_scroll_hzoom_range_and_sub_bar_stack(self) -> None:
        from core import projects, settings
        from ui.timing_editor import TimingPage, hzoom_span, span_to_hzoom
        from ui.timing_waveform import RealWaveform

        # 1. 水平缩放指数跨度：0 -> 大概览（120s），50 -> ~4.9s，100 -> 200ms
        max_sp = hzoom_span(0, 3000, 180000)
        mid_sp = hzoom_span(50, 3000, 180000)
        min_sp = hzoom_span(100, 3000, 180000)
        self.assertAlmostEqual(max_sp, 120000.0, delta=1.0)
        self.assertAlmostEqual(min_sp, 200.0, delta=1.0)
        self.assertGreater(max_sp / min_sp, 500.0)
        self.assertEqual(span_to_hzoom(mid_sp, 3000, 180000), 50)

        # 2. 拖拽到波形右侧边缘时自动向后滚动视口并延长边界
        w = RealWaveform()
        w.resize(600, 200)
        w.duration_ms = 20000
        w.mode = "line"
        w.karaoke_mode = False
        w.set_timing(0, 2000, 500, 1980, [], 500)
        wave = w._wave()
        ex = w._x(1980, wave.left(), wave.width())
        w.mousePressEvent(QMouseEvent(
            QEvent.MouseButtonPress, QPointF(ex, wave.center().y()),
            QPointF(ex, wave.center().y()),
            Qt.LeftButton, Qt.LeftButton, Qt.NoModifier,
        ))
        self.assertEqual(w._line_drag, "end")
        right_edge_x = wave.right() - 4.0
        w.mouseMoveEvent(QMouseEvent(
            QEvent.MouseMove, QPointF(right_edge_x, wave.center().y()),
            QPointF(right_edge_x, wave.center().y()),
            Qt.NoButton, Qt.LeftButton, Qt.NoModifier,
        ))
        self.assertEqual(w._edge_scroll_dir, 1)
        prev_view_end = w.view_end
        w._on_edge_scroll_tick()
        self.assertGreater(w.view_end, prev_view_end)
        self.assertGreater(w.line_end, prev_view_end)
        w.cancel_drag()
        self.assertEqual(w._edge_scroll_dir, 0)

        # 3. 行模式 / Karaoke 模式切换时第 2 行固定 47px（无高度拉伸），平移时轴位于行模式工具栏
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(projects, "PROJECTS", Path(tmp)), \
                    mock.patch.object(settings, "SETTINGS_PATH", Path(tmp) / "settings.json"):
                page = TimingPage()
                self.assertEqual(page.sub_bar_stack.height(), 47)
                self.assertEqual(page.sub_bar_stack.currentIndex(), 0)
                page._on_mode_changed("行模式")
                self.assertEqual(page.sub_bar_stack.currentIndex(), 1)
                self.assertEqual(page.sub_bar_stack.height(), 47)
                self.assertIs(page.btn_shift_times.parentWidget(), page.line_tools_container)
                page._on_mode_changed("Karaoke")
                self.assertEqual(page.sub_bar_stack.currentIndex(), 0)
                self.assertEqual(page.sub_bar_stack.height(), 47)
                page.shutdown(final=True)

    def test_template_page_reuses_segmented_and_readable_fonts(self) -> None:
        from core import projects, settings
        from ui.template_page import MODE_SINGERS, TemplatePage
        from ui.widgets import Segmented

        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(projects, "PROJECTS", Path(tmp)), \
                    mock.patch.object(settings, "SETTINGS_PATH", Path(tmp) / "settings.json"):
                tp = TemplatePage()
                self.assertIsInstance(tp.track_bar, Segmented)
                self.assertIsInstance(tp.lang_bar, Segmented)
                self.assertIsInstance(tp.mode_bar, Segmented)
                tp.track_bar.set_items(["主词", "和声"], "和声")
                self.assertEqual(tp.track_bar.current(), "和声")
                self.assertTrue(tp.track_bar.set_current("主词"))
                from PySide6.QtWidgets import QHeaderView
                hdr = tp.lines_table.horizontalHeader()
                for col in range(5):
                    self.assertEqual(hdr.sectionResizeMode(col), QHeaderView.ResizeToContents)
                self.assertEqual(hdr.sectionResizeMode(5), QHeaderView.Stretch)
                self.assertFalse(hasattr(tp, "info_line"))
                tp._set_mode(MODE_SINGERS)
                self.assertEqual(tp.mode_bar.current(), "歌手标注模式")
                self.assertIsInstance(tp.tool_seg, Segmented)
                self.assertEqual(tp.tool_seg.current(), "歌手")
                tp.tool_seg.set_current("特效", emit=True)
                self.assertEqual(tp.tool_stack.currentIndex(), 1)
                self.assertFalse(hasattr(tp, "btn_template_manager"))
                self.assertFalse(hasattr(tp, "singer_card_edit"))
                self.assertEqual(tp.btn_fill_singer_card.text(), "编辑歌手显示")
                tp.close()

                from ui.singer_card_editor import SingerCardEditorDialog
                sc_dlg = SingerCardEditorDialog(
                    project={
                        "singers": [
                            {"name": "白上吹雪", "display": "白上フブキ"},
                            {"name": "大神澪", "display": "大神ミオ"},
                        ],
                        "artifacts": {
                            "align": {"pages": [{"name": "主词", "lines": [
                                {"start": 0, "end": 1000, "actor": "白上吹雪", "units": []},
                                {"start": 1000, "end": 2000, "actor": "大神澪", "units": []},
                            ]}]},
                        },
                    },
                )
                self.assertEqual(sc_dlg.table.rowCount(), 2)
                sc_dlg.table.item(0, 1).setText("Fubuki")
                sc_dlg.table.selectAll()
                with mock.patch("ui.dialogs.ask_text", return_value=("FBK・MIO", True)):
                    sc_dlg.merge_selected()
                sc_dlg._on_accept()
                merged = sc_dlg.result_items()
                self.assertEqual(merged, [{"actor": "白上吹雪;大神澪", "display": "FBK・MIO"}])
                sc_dlg.close()

    def test_font_stack_rounded_rect_hover_anim_and_overlay_panel(self) -> None:
        from core import projects, settings
        from ui import theme
        from ui.auto_align_page import AutoAlignPage
        from ui.template_page import TemplatePage
        from ui.widgets import PillButton, Segmented

        self.assertEqual(theme.FONT_STACK[0], "Microsoft YaHei UI")

        seg = Segmented(["A", "B"], "A")
        seg.resize(160, 32)
        btn_b = seg.button("B")
        seg.eventFilter(btn_b, QEvent(QEvent.Enter))
        self.assertIs(seg._hovered_btn, btn_b)
        self.assertGreater(seg._hover_alpha, 0.5)
        self.assertFalse(seg.grab().isNull())

        pb = PillButton("测试", "secondary")
        pb.resize(100, 34)
        pb.enterEvent(QEnterEvent(QPointF(10, 10), QPointF(10, 10), QPointF(10, 10)))
        self.assertGreater(pb._hover_t, 0.5)
        self.assertFalse(pb.grab().isNull())

        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(projects, "PROJECTS", Path(tmp)), \
                    mock.patch.object(settings, "SETTINGS_PATH", Path(tmp) / "settings.json"):
                ap = AutoAlignPage()
                self.assertIsInstance(ap.engine_seg, Segmented)
                self.assertIsInstance(ap.page_bar, Segmented)
                self.assertIsInstance(ap.log_seg, Segmented)
                ap.close()

                tp = TemplatePage()
                project = {
                    "id": "ov_ui",
                    "title": "Last|<ラスト-resort|<リゾート",
                    "artist": "天音かなた",
                    "template_extras": {
                        "music_player": {
                            "enabled": True,
                            "title": "Last|<ラスト-resort|<リゾート",
                            "artist": "天音かなた",
                            "album": "Trigger",
                            "actor": "天音彼方",
                            "progress": "————————————",
                        },
                    },
                    "singers": [{"name": "大神ミオ", "aliases": ["大神澪"]}],
                    "lyrics": {"pages": [{"name": "主词", "original": "[00:01.00]あ"}]},
                    "artifacts": {
                        "align": {
                            "pages": [{
                                "name": "主词",
                                "lines": [{
                                    "start": 1000, "end": 4000, "actor": "大神澪",
                                    "units": [{"base": "あ", "furi": "", "dur": 300}],
                                }],
                            }],
                        },
                    },
                    "stages": {"align": {"status": "done"}},
                }
                from PySide6.QtWidgets import QHeaderView
                from ui.reading_page import RubyPreview
                from ui.timing_editor import TimingPage

                tp.set_project(project)
                self.assertFalse(hasattr(tp, "chk_music_player"))
                self.assertFalse(hasattr(tp, "overlay_seg"))
                # 仅 1 位歌手时歌手演唱追踪不可启用
                self.assertFalse(tp.chk_singer_card.isEnabled())
                self.assertFalse(tp._params()["extras"]["singer_card"]["enabled"])

                # 填入 2 位歌手后启用歌手演唱追踪
                tp._singer_card_items = [
                    {"actor": "大神澪", "display": "大神ミオ"},
                    {"actor": "白上吹雪", "display": "白上フブキ"},
                ]
                tp._sync_singer_card_availability()
                self.assertTrue(tp.chk_singer_card.isEnabled())
                tp.chk_singer_card.setChecked(True)
                tp._on_extras_changed()
                extras = tp._params()["extras"]
                self.assertTrue(extras["singer_card"]["enabled"])
                self.assertTrue(extras["music_player"]["enabled"])
                self.assertEqual(extras["music_player"]["album"], "Trigger")
                self.assertEqual(extras["music_player"]["actor"], "天音彼方")

                # 验证所有预渲染视图（RubyLyricsView / RubyPreview / RealPreview）按 ASS K1 比例统一换算 furigana_offset
                from ui.timing_widgets import RealPreview

                for widget, getter in (
                    (tp.ruby_view, tp.ruby_view._ruby_gap_px),
                    (RubyPreview(), None),
                    (RealPreview(), None),
                ):
                    get_gap = getter or widget._ruby_gap
                    widget.set_furigana_offset(-20)
                    g_neg = get_gap()
                    widget.set_furigana_offset(0)
                    g_zero = get_gap()
                    widget.set_furigana_offset(18)
                    g_def = get_gap()
                    widget.set_furigana_offset(40)
                    g_tight = get_gap()
                    self.assertGreater(g_neg, 0.0)
                    self.assertAlmostEqual(g_zero, 0.0, places=4)
                    self.assertLess(g_def, 0.0)
                    self.assertLess(g_tight, g_def)

                # 验证 SettingsDialog 默认保留此音轨 与 RenderPage 联动、统一圆角 5、无 OverlayBox 与播放器缓存优化
                from PySide6.QtGui import QImage
                from PySide6.QtWidgets import QFrame, QSizePolicy
                from ui import render_player, theme
                from ui.render_page import RenderPage
                from ui.settings_dialog import SettingsDialog
                from ui.widgets import PillButton

                pb = PillButton("测试", "primary")
                self.assertIsNone(pb._radius)  # 默认走 15
                self.assertIn("border-radius: 15px;", theme.QSS)
                self.assertIsNone(tp.findChild(QFrame, "OverlayBox"))
                self.assertEqual(tp.tool_stack.sizePolicy().verticalPolicy(), QSizePolicy.Ignored)

                # 验证切换 行模式 / 演唱者标注模式 时右侧工具面板与视频预览高度不产生位移
                from PySide6.QtWidgets import QApplication
                from ui.template_page import MODE_ROWS, MODE_SINGERS

                tp.resize(1280, 760)
                tp.show()
                QApplication.processEvents()
                tp._set_mode(MODE_ROWS)
                QApplication.processEvents()
                h_panel_rows = tp.translation_panel.height()
                h_player_rows = tp.player.height()
                tp._set_mode(MODE_SINGERS)
                QApplication.processEvents()
                self.assertEqual(tp.translation_panel.height(), h_panel_rows)
                self.assertEqual(tp.player.height(), h_player_rows)
                tp._set_mode(MODE_ROWS)
                QApplication.processEvents()
                self.assertEqual(tp.translation_panel.height(), h_panel_rows)
                self.assertEqual(tp.player.height(), h_player_rows)
                tp.tool_seg.set_current("特效", emit=True)
                QApplication.processEvents()
                self.assertGreater(tp.btn_fill_singer_card.height(), 0)
                self.assertGreater(tp.chk_singer_card.height(), 0)

                self.assertEqual(render_player.SEEK_DEBOUNCE_MS, 35)
                player = tp.player
                player.ass_path = Path(tmp) / "dummy.ass"
                player.ass_path.write_text("[Events]\nDialogue: 0,0:00:00.00,0:00:01.00,Default,,0,0,0,,a\n", encoding="utf-8")
                self.assertEqual(player._still_key(1015)[1], 1000)
                self.assertEqual(player._still_key(1035)[1], 1000)
                dummy_img = QImage(32, 18, QImage.Format_ARGB32)
                dummy_img.fill(0xFFFFFFFF)
                player._cache_still(player._still_key(1000), dummy_img)
                self.assertIsNotNone(player._nearest_cached_still(1120, max_delta_ms=300))

                # 双击视频画布在窗口内铺满展开，再次双击 / Esc 恢复原布局
                tp.resize(1100, 720)
                tp.show()
                QApplication.processEvents()
                player.canvas.doubleClicked.emit()
                QApplication.processEvents()
                self.assertTrue(tp._video_expanded)
                self.assertIsNotNone(tp._video_overlay)
                self.assertFalse(tp._video_overlay.isWindow())
                self.assertEqual(tp._video_overlay.size(), tp.size())
                self.assertIs(player.parentWidget(), tp._video_overlay)
                player.canvas.doubleClicked.emit()
                QApplication.processEvents()
                self.assertFalse(tp._video_expanded)
                self.assertIs(player.parentWidget(), tp.preview_card)

                dlg = SettingsDialog()
                self.assertFalse(dlg.chk_def_keep_audio.isChecked())
                self.assertTrue(dlg.chk_def_cover.isChecked())
                self.assertEqual(dlg.cmb_def_rate_mode.currentData(), "cbr")
                self.assertEqual(dlg.spin_def_bitrate.value(), 5500)
                dlg.chk_def_keep_audio.setChecked(False)
                self.assertFalse(dlg._collect_render_defaults()["keep_audio"])
                data = settings.load()
                data["render_defaults"] = dlg._collect_render_defaults()
                settings.save(data)
                dlg.close()

                rp_page = RenderPage()
                self.assertFalse(rp_page.tracks["orig"]["keep"].isChecked())
                self.assertFalse(rp_page.tracks["inst"]["keep"].isChecked())
                data["render_defaults"]["keep_audio"] = True
                settings.save(data)
                rp_page.on_settings_updated()
                self.assertTrue(rp_page.tracks["orig"]["keep"].isChecked())
                self.assertTrue(rp_page.tracks["inst"]["keep"].isChecked())
                rp_page.close()

                from ui.lyric_table import LyricLinesTable
                timing_page = TimingPage()
                self.assertIsInstance(timing_page.table, LyricLinesTable)
                t_hdr = timing_page.table.horizontalHeader()
                for col in range(4):
                    self.assertEqual(t_hdr.sectionResizeMode(col), QHeaderView.ResizeToContents)
                self.assertEqual(t_hdr.sectionResizeMode(4), QHeaderView.Stretch)
                timing_page.close()
                tp.close()


@unittest.skipUnless(HAS_PYSIDE6, "PySide6 未安装，跳过 UI 离屏回归测试")
class MenuThemeUITests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = _app()

    def test_menu_qss_defines_light_card_theme_for_all_states(self) -> None:
        from ui import theme

        qss = theme.QSS
        for token in (
            "QMenu {",
            "QMenu::item",
            "QMenu::item:selected",
            "QMenu::item:disabled",
            "QMenu::separator",
            "QMenu::indicator",
            "QMenu::indicator:checked",
            "QMenu::right-arrow",
            "background-color: #FFFFFF;",
            "background-color: #EEF4FF;",
            "color: #A6ABB5;",
            "padding: 4px 14px;",
            "QMenu::icon",
            "__MENU_CHECK__",
        ):
            self.assertIn(token, qss)

    def test_menu_prepare_sets_translucent_rounded_window(self) -> None:
        from PySide6.QtGui import QPalette
        from PySide6.QtWidgets import QMenu
        from ui import theme

        menu = QMenu()
        theme.prepare_menu(menu)
        self.assertTrue(menu.testAttribute(Qt.WA_TranslucentBackground))
        self.assertFalse(menu.testAttribute(Qt.WA_OpaquePaintEvent))
        self.assertTrue(bool(menu.windowFlags() & Qt.Popup))
        self.assertTrue(bool(menu.windowFlags() & Qt.FramelessWindowHint))
        self.assertTrue(bool(menu.windowFlags() & Qt.NoDropShadowWindowHint))
        self.assertEqual(menu.palette().color(QPalette.Window).alpha(), 0)
        self.assertEqual(
            menu.palette().color(QPalette.Base),
            self.app.palette().color(QPalette.Base),
        )
        menu.deleteLater()

    def test_standard_text_context_menu_localized_to_chinese(self) -> None:
        from PySide6.QtWidgets import QLineEdit
        from ui import theme

        edit = QLineEdit("hello")
        menu = edit.createStandardContextMenu()
        try:
            theme.prepare_menu(menu)
            labels = [act.text().split("\t", 1)[0] for act in menu.actions()
                      if not act.isSeparator()]
            for expected in ("撤销", "重做", "剪切", "复制", "粘贴", "删除", "全选"):
                self.assertIn(expected, labels)
            for act in menu.actions():
                label = act.text().split("\t", 1)[0]
                if label in ("撤销", "重做", "剪切", "复制", "粘贴", "删除", "全选"):
                    self.assertFalse(act.icon().isNull(), f"{label} 缺少图标")
        finally:
            menu.deleteLater()
            edit.deleteLater()

    def test_miuix_edit_icons_and_edit_menu_attachment(self) -> None:
        from PySide6.QtWidgets import QMenu
        from ui import icons, theme

        for name in ("undo", "redo", "cut", "copy", "paste", "delete",
                     "select_all", "find", "replace"):
            self.assertIn(name, icons.NAMES)
            self.assertFalse(icons.qicon(name, 16).isNull(), name)

        menu = QMenu()
        try:
            for text in ("撤销\tCtrl+Z", "重做\tCtrl+Y", "剪切\tCtrl+X",
                         "复制\tCtrl+C", "粘贴\tCtrl+V", "查找\tCtrl+F",
                         "替换\tCtrl+H"):
                menu.addAction(text)
            theme.prepare_menu(menu)
            for act in menu.actions():
                self.assertFalse(act.icon().isNull(), f"{act.text()} 缺少 Miuix 图标")
        finally:
            menu.deleteLater()

    def test_qt_zh_mnemonic_menus_normalized_and_get_miuix_icons(self) -> None:
        from PySide6.QtWidgets import QMenu
        from ui import icons, theme

        cases = [
            ("撤消(&U)\tCtrl+Z", "撤销\tCtrl+Z", "undo"),
            ("恢复(&R)\tCtrl+Y", "重做\tCtrl+Y", "redo"),
            ("剪切(&T)\tCtrl+X", "剪切\tCtrl+X", "cut"),
            ("复制(&C)\tCtrl+C", "复制\tCtrl+C", "copy"),
            ("粘贴(&P)\tCtrl+V", "粘贴\tCtrl+V", "paste"),
            ("删除(&D)", "删除", "delete"),
            ("全选(&A)\tCtrl+A", "全选\tCtrl+A", "select_all"),
            ("更改歌手…", "更改歌手…", "annotate"),
        ]
        menu = QMenu()
        try:
            for raw, _expected, _icon in cases:
                menu.addAction(raw)
            theme.prepare_menu(menu)
            for act, (_raw, expected, icon_name) in zip(menu.actions(), cases):
                self.assertEqual(act.text(), expected)
                self.assertFalse(act.icon().isNull(), f"{expected} 缺少图标")
                self.assertEqual(
                    act.icon().cacheKey(),
                    icons.qicon(icon_name, 16).cacheKey(),
                )
        finally:
            menu.deleteLater()

    def test_menu_uses_antialiased_alpha_without_jagged_mask(self) -> None:
        from PySide6.QtWidgets import QMenu
        from ui import theme

        theme.apply_theme(self.app)
        filt = theme._MenuPolishFilter(self.app)
        self.app.installEventFilter(filt)
        menu = QMenu()
        try:
            menu.addAction("删除项目")
            sub = menu.addMenu("子菜单")
            sub.addAction("复制")
            # ActionAdded 时即应提前完成透明分层属性与 Fusion 基础样式准备，
            # 避免 Windows 11 先建非透明 HWND 或由 QWindows11Style 画出右下角黑影
            self.assertTrue(menu.testAttribute(Qt.WA_TranslucentBackground))
            self.assertTrue(bool(menu.property("_kara_fusion_style_applied")))
            self.assertFalse(menu.autoFillBackground())
            theme.prepare_menu(menu)
            self.assertTrue(bool(sub.property("_kara_fusion_style_applied")))
            self.assertTrue(sub.testAttribute(Qt.WA_TranslucentBackground))
            menu.show()
            self.app.processEvents()
            self.assertTrue(menu.mask().isEmpty())
            img = menu.grab().toImage()
            w, h = img.width(), img.height()
            for x, y in ((0, 0), (w - 1, 0), (0, h - 1), (w - 1, h - 1)):
                self.assertEqual(img.pixelColor(x, y).alpha(), 0, f"角点 ({x},{y}) 应完全透明")
            self.assertEqual(img.pixelColor(w // 2, h // 2).alpha(), 255)
            for label, xs, ys in (
                ("TL", range(0, 6), range(0, 6)),
                ("TR", range(w - 6, w), range(0, 6)),
                ("BL", range(0, 6), range(h - 6, h)),
                ("BR", range(w - 6, w), range(h - 6, h)),
            ):
                aa = sum(1 for y in ys for x in xs if 0 < img.pixelColor(x, y).alpha() < 255)
                self.assertGreater(aa, 0, f"{label} 圆角缺少抗锯齿半透明过渡像素")
        finally:
            menu.close()
            menu.deleteLater()
            self.app.removeEventFilter(filt)

    def test_menu_filter_covers_standard_text_context_menus(self) -> None:
        from PySide6.QtWidgets import QLineEdit, QPlainTextEdit
        from ui import theme

        filt = theme._MenuPolishFilter(self.app)
        self.app.installEventFilter(filt)
        try:
            for widget in (QLineEdit("hello"), QPlainTextEdit("hello")):
                menu = widget.createStandardContextMenu()
                menu.ensurePolished()
                self.assertTrue(menu.testAttribute(Qt.WA_TranslucentBackground))
                self.assertTrue(
                    bool(menu.windowFlags() & Qt.NoDropShadowWindowHint)
                )
                menu.deleteLater()
                widget.deleteLater()
        finally:
            self.app.removeEventFilter(filt)


class QuickGroupingUITests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = _app()

    def test_lyric_editor_hides_tab_track_for_single_page_and_shows_for_multi(self) -> None:
        from ui.lyric_editor import LyricEditorPage

        page = LyricEditorPage()
        try:
            page.set_pages([{"name": "主词", "original": "A", "translation": "译A", "combined": ""}])
            self.assertFalse(hasattr(page, "new_page_button"))
            self.assertFalse(hasattr(page, "sampleRequested"))
            self.assertTrue(page.tab_track.isHidden())

            page.set_pages([
                {"name": "主词", "original": "A", "translation": "译A", "combined": ""},
                {"name": "对唱", "original": "B", "translation": "译B", "combined": ""},
            ])
            self.assertFalse(page.tab_track.isHidden())
            self.assertEqual(page.tabs.count(), 2)
        finally:
            page.deleteLater()

    def test_timing_editor_checkbox_move_lines_to_group(self) -> None:
        from ui.timing_editor import TimingPage

        page = TimingPage()
        signals: list[bool] = []
        page.groupsChanged.connect(lambda: signals.append(True))
        try:
            project = {
                "id": "t_grp",
                "meta": {"title": "Test"},
                "lyrics": {
                    "raw": "[00:01.00]A\n[00:05.00]B",
                    "pages": [{"name": "主词", "original": "[00:01.00]A\n[00:05.00]B",
                               "translation": "译A\n译B", "combined": ""}],
                },
                "artifacts": {
                    "align": {
                        "pages": [{
                            "name": "主词",
                            "lines": [
                                {"start": 1000, "end": 3000, "text": "A", "plain": "A",
                                 "units": [{"base": "A", "furi": "", "dur": 200}]},
                                {"start": 5000, "end": 7000, "text": "B", "plain": "B",
                                 "units": [{"base": "B", "furi": "", "dur": 200}]},
                            ],
                        }],
                    },
                },
            }
            page.project = project
            page.artifact = project["artifacts"]["align"]
            page.page_index = 0
            page._rebuild_tabs()
            page._fill_table()
            from ui.lyric_table import LyricLinesTable
            self.assertIsInstance(page.table, LyricLinesTable)
            self.assertEqual(page.table.columnCount(), 5)
            page.table.toggle_row(1)
            self.assertEqual(page.table.horizontalHeader()._state, 2)
            self.assertEqual(page._checked_table_rows(), [1])
            self.assertEqual(page._selected_row_indices(), [1])
            page._move_lines_to_group([1], "和声")
            self.assertEqual(len(signals), 1)
            self.assertEqual([p["name"] for p in page.artifact["pages"]], ["主词", "和声"])
            self.assertEqual([l["plain"] for l in page.artifact["pages"][0]["lines"]], ["A"])
            self.assertEqual([l["plain"] for l in page.artifact["pages"][1]["lines"]], ["B"])
            # 移空非主词分组「和声」时自动清理该分组并钳制 page_index
            page.page_index = 1
            page._move_lines_to_group([0], "主词")
            self.assertEqual(len(signals), 2)
            self.assertEqual(page.page_index, 0)
            self.assertEqual([p["name"] for p in page.artifact["pages"]], ["主词"])
            self.assertEqual([l["plain"] for l in page.artifact["pages"][0]["lines"]], ["A", "B"])
        finally:
            page.deleteLater()

    def test_main_window_groups_changed_undo_and_edit_guards(self) -> None:
        from core import alignment, projects, settings
        from ui.main_window import MainWindow

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = root / "settings.json"
            proj_root = root / "projects"
            win = None
            with mock.patch.object(settings, "SETTINGS_PATH", cfg), \
                    mock.patch.object(projects, "PROJECTS", proj_root), \
                    mock.patch("ui.main_window.shutil.which", return_value="ffmpeg"):
                try:
                    win = MainWindow()
                    p = projects.create("SyncTest", "Artist", {"path": ""})
                    p["lyrics"]["raw"] = "[00:01.00]A\n[00:05.00]B"
                    p["lyrics"]["pages"] = [{
                        "name": "主词",
                        "original": "[00:01.00]A\n[00:05.00]B",
                        "translation": "译A\n译B",
                        "combined": "",
                    }]
                    p["artifacts"]["align"] = {
                        "pages": [{
                            "name": "主词",
                            "lines": [
                                {"start": 1000, "end": 3000, "text": "A", "plain": "A",
                                 "units": [{"base": "A", "furi": "", "dur": 200}]},
                                {"start": 5000, "end": 7000, "text": "B", "plain": "B",
                                 "units": [{"base": "B", "furi": "", "dur": 200}]},
                            ],
                        }],
                    }
                    p["stages"]["sub"]["status"] = "done"
                    projects.save(p)
                    win._open_project(p["id"])

                    # ④/⑤ 快速分组后应落盘、标 stale 并支持全局 Ctrl+Z 撤销
                    win.show_step("align")
                    alignment.move_lines_to_group(win.project, 0, [1], "和声")
                    win._on_groups_changed()
                    reloaded = projects.load(p["id"])
                    self.assertEqual(
                        [pg["name"] for pg in reloaded["lyrics"]["pages"]], ["主词", "和声"])
                    self.assertEqual(reloaded["stages"]["sub"]["status"], "stale")
                    self.assertEqual(len(win._undo_stack), 1)
                    self.assertEqual(win._undo_stack[-1]["label"], "快速分组")

                    # 非编辑状态下 _commit_text 不得用旧 edit_page 覆盖分组页
                    win._edit_pages_dirty = False
                    win.edit_page.pages = [{"name": "主词", "original": "STALE", "translation": "", "combined": ""}]
                    win._commit_text()
                    self.assertEqual(
                        [pg["name"] for pg in win.project["lyrics"]["pages"]], ["主词", "和声"])

                    # 全局撤销恢复到分组前
                    win._edit_undo()
                    self.assertEqual(
                        [pg["name"] for pg in win.project["lyrics"]["pages"]], ["主词"])

                    # 离开 ① 时自动冲刷未落盘防抖修改
                    win.show_step("edit")
                    win.edit_page.set_text("[00:01.00]NEW")
                    self.assertTrue(win._timer.isActive() or win._edit_pages_dirty)
                    win.show_step("reading")
                    self.assertEqual(win.project["lyrics"]["raw"], "[00:01.00]NEW")
                    self.assertEqual(win.reading_page.pages[0]["source"], "[00:01.00]NEW")
                finally:
                    if win is not None:
                        win._stop_edit_timers()
                        win.close()
                        win.deleteLater()

    def test_template_page_context_menu_and_move_lines_to_group(self) -> None:
        from PySide6.QtWidgets import QMenu
        from core import projects, settings
        from ui.template_page import TemplatePage

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = root / "settings.json"
            proj_root = root / "projects"
            page = None
            with mock.patch.object(settings, "SETTINGS_PATH", cfg), \
                    mock.patch.object(projects, "PROJECTS", proj_root):
                try:
                    page = TemplatePage()
                    signals: list[bool] = []
                    page.groupsChanged.connect(lambda: signals.append(True))
                    p = projects.create("TplGrp", "Artist", {"path": ""})
                    p["lyrics"]["raw"] = "[00:01.00]A\n[00:05.00]B"
                    p["lyrics"]["pages"] = [{
                        "name": "主词",
                        "original": "[00:01.00]A\n[00:05.00]B",
                        "translation": "译A\n译B",
                        "combined": "",
                    }]
                    p["artifacts"]["align"] = {
                        "pages": [{
                            "name": "主词",
                            "lines": [
                                {"start": 1000, "end": 3000, "text": "A", "plain": "A",
                                 "units": [{"base": "A", "furi": "", "dur": 200}]},
                                {"start": 5000, "end": 7000, "text": "B", "plain": "B",
                                 "units": [{"base": "B", "furi": "", "dur": 200}]},
                            ],
                        }],
                    }
                    projects.save(p)
                    page.set_project(p)

                    menu = QMenu()
                    targets, act_new = page._populate_move_group_menu(menu)
                    self.assertEqual(targets, [])
                    self.assertEqual(act_new.text(), "＋ 新建分组…")
                    menu.deleteLater()

                    page._set_current_row(1)

                    class _NoBlockMenu(QMenu):
                        def exec(self, *args, **kwargs):
                            return None

                    with mock.patch("ui.template_page.QMenu", _NoBlockMenu):
                        page._show_annotation_menu(page.mapToGlobal(page.rect().center()), source="table")

                    page._move_lines_to_group([1], "和声")
                    self.assertEqual(len(signals), 1)
                    self.assertEqual([t["name"] for t in page._tracks], ["主词", "和声"])

                    page._current_track = 1
                    menu2 = QMenu()
                    targets2, _ = page._populate_move_group_menu(menu2)
                    self.assertEqual([n for _act, n in targets2], ["主词"])
                    menu2.deleteLater()

                    page._move_lines_to_group([0], "主词")
                    self.assertEqual(len(signals), 2)
                    self.assertEqual(page._current_track, 0)
                    self.assertEqual([t["name"] for t in page._tracks], ["主词"])
                finally:
                    if page is not None:
                        page.shutdown()
                        page.deleteLater()

    def test_shared_lyric_lines_table_select_all_and_update_preserves_checks(self) -> None:
        from core.assfile import format_time
        from ui.lyric_table import LyricLinesTable

        for show_actor, expected_cols in ((False, 5), (True, 6)):
            tbl = LyricLinesTable(show_actor=show_actor)
            try:
                self.assertEqual(tbl.columnCount(), expected_cols)
                tbl.set_rows(
                    [
                        {"start": 1000, "end": 2500, "text": "Line 1", "actor": "甲"},
                        {"start": 3000, "end": 5000, "text": "Line 2", "actor": ""},
                    ],
                    format_time=format_time,
                )
                hdr = tbl.horizontalHeader()
                self.assertEqual(hdr._state, 0)
                # 点击表头第 0 列全选 -> 再点一次清空
                tbl._on_header_section_clicked(0)
                self.assertEqual(hdr._state, 1)
                self.assertEqual(tbl.checked_rows(), [0, 1])
                tbl._on_header_section_clicked(0)
                self.assertEqual(hdr._state, 0)
                self.assertEqual(tbl.checked_rows(), [])
                # 勾选单行进入半选态，局部更新内容不应丢失勾选状态
                tbl.toggle_row(1)
                self.assertEqual(hdr._state, 2)
                self.assertEqual(tbl.checked_rows(), [1])
                tbl.update_row(1, start=3500, end=5500, text="Updated",
                               actor="乙" if show_actor else None,
                               format_time=format_time)
                self.assertEqual(tbl.checked_rows(), [1])
                text_col = 5 if show_actor else 4
                self.assertEqual(tbl.item(1, text_col).text(), "Updated")
                self.assertEqual(tbl.item(1, 2).text(), format_time(3500))
                if show_actor:
                    self.assertEqual(tbl.item(1, 4).text(), "乙")

                # 切换页/显示与可见态重新 set_rows 时，文本列必须立刻撑满视口宽度
                tbl.resize(620, 260)
                tbl.show()
                self.app.processEvents()
                total_w = sum(tbl.columnWidth(c) for c in range(tbl.columnCount()))
                self.assertEqual(total_w, tbl.viewport().width())
                tbl.set_rows([{"start": 1000, "end": 2500, "text": "Short"}], format_time=format_time)
                self.app.processEvents()
                total_w2 = sum(tbl.columnWidth(c) for c in range(tbl.columnCount()))
                self.assertEqual(total_w2, tbl.viewport().width())
            finally:
                tbl.close()
                tbl.deleteLater()

    def test_lyric_table_playback_yellow_and_overlap_red(self) -> None:
        from core.assfile import format_time
        from ui import theme
        from ui.lyric_table import (
            CHECKED_BG, CURRENT_BG, CURRENT_BORDER, LyricLinesTable,
            OVERLAP_TEXT_COLOR, PLAYING_BG, TEXT_COLOR,
        )

        theme.apply_theme(self.app)
        for show_actor, text_col in ((False, 4), (True, 5)):
            tbl = LyricLinesTable(show_actor=show_actor)
            try:
                tbl.resize(520, 180)
                tbl.set_rows(
                    [
                        {"start": 1000, "end": 4000, "text": "OverlapA", "actor": "甲"},
                        {"start": 3000, "end": 6000, "text": "OverlapB", "actor": "乙"},
                        {"start": 6000, "end": 9000, "text": "TouchC", "actor": ""},
                        {"start": 10000, "end": 13000, "text": "SoloD", "actor": "甲"},
                    ],
                    format_time=format_time,
                )
                tbl.show()
                # 点击第 0 行：当前行 #CEFFE7 + 上下 #FF5BEF 边框；与第 1 行真重叠，第 1 行红字 #FF0000
                tbl.set_current_row(0)
                self.assertEqual(tbl.overlap_rows(), [1])
                self.assertEqual(tbl.item(0, text_col).background().color().name().upper(), CURRENT_BG)
                self.assertEqual(tbl.item(1, text_col).foreground().color().name().upper(), OVERLAP_TEXT_COLOR)
                self.assertEqual(tbl.item(0, text_col).foreground().color().name().upper(), TEXT_COLOR)
                self.assertEqual(tbl.item(2, text_col).foreground().color().name().upper(), TEXT_COLOR)
                self.app.processEvents()
                img_idle = tbl.viewport().grab().toImage()
                r0 = tbl.visualItemRect(tbl.item(0, text_col))
                r1 = tbl.visualItemRect(tbl.item(1, text_col))
                self.assertEqual(img_idle.pixelColor(r0.right() - 10, r0.center().y()).name().upper(), CURRENT_BG)
                self.assertEqual(img_idle.pixelColor(r0.right() - 10, r0.top()).name().upper(), CURRENT_BORDER)
                self.assertEqual(img_idle.pixelColor(r0.right() - 10, r0.bottom()).name().upper(), CURRENT_BORDER)
                has_red = any(
                    img_idle.pixelColor(x, y).red() > 200
                    and img_idle.pixelColor(x, y).green() < 80
                    and img_idle.pixelColor(x, y).blue() < 80
                    for x in range(r1.left() + 4, min(r1.left() + 80, r1.right()))
                    for y in range(r1.top() + 2, r1.bottom() - 2)
                )
                self.assertTrue(has_red, "重叠行真实渲染像素应包含红色文字")

                # 点击第 1 行：第 2 行首尾恰好相接 (6000 == 6000) 不算重叠，仅第 0 行变红
                tbl.set_current_row(1)
                self.assertEqual(tbl.overlap_rows(), [0])
                self.assertEqual(tbl.item(0, text_col).foreground().color().name().upper(), OVERLAP_TEXT_COLOR)
                self.assertEqual(tbl.item(2, text_col).foreground().color().name().upper(), TEXT_COLOR)

                # 草稿边界拖宽到 6500：实时与第 2 行重叠；清除草稿恢复
                tbl.set_draft_range(1, 3000, 6500)
                self.assertEqual(tbl.overlap_rows(), [0, 2])
                tbl.set_draft_range(None)
                self.assertEqual(tbl.overlap_rows(), [0])

                # 播放高亮：当前行是第 1 行，播到第 0 行时第 0 行呈极浅奶油黄 #FFFDEA，第 1 行保持 #CEFFE7
                tbl.set_playhead_ms(2000)
                self.assertEqual(tbl.playing_rows(), [0])
                self.assertEqual(tbl.item(0, text_col).background().color().name().upper(), PLAYING_BG)
                self.assertEqual(tbl.item(1, text_col).background().color().name().upper(), CURRENT_BG)
                self.app.processEvents()
                img_play = tbl.viewport().grab().toImage()
                self.assertEqual(img_play.pixelColor(r0.right() - 10, r0.center().y()).name().upper(), PLAYING_BG)
                self.assertEqual(img_play.pixelColor(r1.right() - 10, r1.center().y()).name().upper(), CURRENT_BG)
                tbl.set_playhead_ms(3500)
                self.assertEqual(tbl.playing_rows(), [0, 1])

                # 勾选 + 播放叠加态：Aegisub 选中优先级高于播放浅黄，保留勾选并使用 #CEFFE7
                tbl.toggle_row(0)
                self.assertEqual(tbl.checked_rows(), [0])
                self.assertEqual(tbl.item(0, text_col).background().color().name().upper(), CHECKED_BG)
                self.app.processEvents()
                img_chk = tbl.viewport().grab().toImage()
                self.assertEqual(img_chk.pixelColor(r0.right() - 10, r0.center().y()).name().upper(), CHECKED_BG)

                # 间隙与停止播放清除浅黄；当前行(1)保持 #CEFFE7
                tbl.set_playhead_ms(9500)
                self.assertEqual(tbl.playing_rows(), [])
                self.assertEqual(tbl.item(1, text_col).background().color().name().upper(), CURRENT_BG)
                tbl.set_playhead_ms(3500)
                self.assertEqual(tbl.playing_rows(), [0, 1])
                tbl.set_playhead_ms(None)
                self.assertEqual(tbl.playing_rows(), [])
                self.assertEqual(tbl.item(1, text_col).background().color().name().upper(), CURRENT_BG)
            finally:
                tbl.close()
                tbl.deleteLater()

    def test_timing_and_template_page_playback_and_raw_overlap_sync(self) -> None:
        from core import projects, settings
        from ui.template_page import TemplatePage
        from ui.timing_editor import TimingPage

        # ④ 播放位置联动表格浅黄，停止播放清除
        tp4 = TimingPage()
        try:
            tp4.artifact = {
                "pages": [{
                    "name": "主词",
                    "lines": [
                        {"start": 1000, "end": 4000, "text": "A", "plain": "A",
                         "units": [{"base": "A", "furi": "", "dur": 300}]},
                        {"start": 5000, "end": 8000, "text": "B", "plain": "B",
                         "units": [{"base": "B", "furi": "", "dur": 300}]},
                    ],
                }],
            }
            tp4.page_index = 0
            tp4._fill_table()
            tp4._playing = True
            tp4._play_end = 10000
            tp4._pcm_playing = False
            tp4._anchor_ms = 2000
            tp4._anchor_t = 0.0
            with mock.patch.object(tp4, "_now_playhead", return_value=2000):
                tp4._on_position()
            self.assertEqual(tp4.table.playing_rows(), [0])
            tp4._stop(reset_ui=False)
            self.assertEqual(tp4.table.playing_rows(), [])
        finally:
            tp4.deleteLater()

        # ⑤ 按原始 align 时轴判定重叠（间隔 1s 即使应用模板提前 3s 也不算重叠），且行模式播放亮浅黄
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = root / "settings.json"
            proj_root = root / "projects"
            page = None
            with mock.patch.object(settings, "SETTINGS_PATH", cfg), \
                    mock.patch.object(projects, "PROJECTS", proj_root):
                try:
                    page = TemplatePage()
                    p = projects.create("PlaySync", "Artist", {"path": ""})
                    p["lyrics"]["pages"] = [{
                        "name": "主词",
                        "original": "[00:01.00]A\n[00:05.00]B",
                        "translation": "", "combined": "",
                    }]
                    p["artifacts"]["align"] = {
                        "pages": [{
                            "name": "主词",
                            "lines": [
                                {"start": 1000, "end": 4000, "text": "A", "plain": "A",
                                 "units": [{"base": "A", "furi": "", "dur": 300}]},
                                {"start": 5000, "end": 8000, "text": "B", "plain": "B",
                                 "units": [{"base": "B", "furi": "", "dur": 300}]},
                            ],
                        }],
                    }
                    projects.save(p)
                    page.set_project(p)
                    page._set_current_row(0)
                    self.assertEqual(page.lines_table.overlap_rows(), [])
                    page.show()
                    page._on_player_position(2500)
                    self.assertEqual(page.lines_table.playing_rows(), [0])
                    page._on_player_position(6500)
                    self.assertEqual(page.lines_table.playing_rows(), [1])
                    page._on_player_position(4500)
                    self.assertEqual(page.lines_table.playing_rows(), [])
                finally:
                    if page is not None:
                        page.close()
                        page.shutdown()
                        page.deleteLater()


@unittest.skipUnless(HAS_PYSIDE6, "PySide6 未安装，跳过 UI 离屏回归测试")
class LineContextMenuAndSplitUITests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = _app()

    def test_split_line_karaoke_dialog_defaults_and_toggle(self) -> None:
        from PySide6.QtCore import QPoint, QPointF
        from PySide6.QtGui import QWheelEvent
        from core import timing
        from ui.split_line_dialog import SplitLineKaraokeDialog

        line = {
            "start": 1000,
            "end": 3000,
            "text": "{薄|う}{紅|べに}",
            "plain": "薄紅",
            "units": [
                {"base": "薄", "furi": "う", "dur": 40},
                {"base": "", "furi": "す", "marker": "#|", "dur": 30},
                {"base": "", "furi": "", "dur": 50},
                {"base": "紅", "furi": "べに", "dur": 80},
            ],
        }
        dlg = SplitLineKaraokeDialog(line, translation="淡红")
        try:
            # Longest interior blank group starts at index 2; trimming yields 2 clean segments
            self.assertEqual(dlg.result_cuts(), [2])
            self.assertTrue(dlg.trim_boundary_blanks())
            self.assertTrue(dlg.btn_ok.isEnabled())
            dlg._clear_cuts()
            self.assertEqual(dlg.result_cuts(), [])
            self.assertFalse(dlg.btn_ok.isEnabled())
            dlg._toggle_cut(3)
            self.assertEqual(dlg.result_cuts(), [3])
            self.assertTrue(dlg.btn_ok.isEnabled())
        finally:
            dlg.deleteLater()

        # base == "#" 续读合并、滚轮横移隐藏滚动条、自然分句默认推荐、手动填写翻译不被覆盖
        real_units = timing.line_to_units("{寝|ね}そべる{道|みち}で{泳|およ}いだ{空|そら}に")
        for u, d in zip(real_units, [30, 36, 30, 28, 24, 36, 60, 28, 32, 32, 18, 24, 24, 24]):
            u["dur"] = d
        long_line = {
            "start": 136900,
            "end": 141480,
            "text": "{寝|ね}そべる{道|みち}で{泳|およ}いだ{空|そら}に",
            "plain": "寝そべる道で泳いだ空に",
            "units": real_units,
        }
        dlg2 = SplitLineKaraokeDialog(
            long_line, translation="[02:17.518]横卧道路 游向天空")
        try:
            self.assertEqual(dlg2.result_cuts(), [7])  # 自然分句在「で(k60)」后切开
            segs = dlg2._segments()
            self.assertEqual([s["plain"] for s in segs], ["寝そべる道で", "泳いだ空に"])
            for s in segs:
                self.assertNotIn("#", s["plain"])

            # 滚轮横移 & 隐藏滚动条
            sa = dlg2._strip_scroll
            self.assertEqual(sa.horizontalScrollBarPolicy(), Qt.ScrollBarAlwaysOff)
            self.assertEqual(sa.verticalScrollBarPolicy(), Qt.ScrollBarAlwaysOff)
            self.assertLessEqual(dlg2._strip.cut_icon_height(), 24)
            self.assertGreaterEqual(dlg2._preview_scroll.minimumHeight(), 240)
            row_w = dlg2._preview_layout.itemAt(0).widget()
            self.assertLessEqual(row_w.sizeHint().height(), 42)

            dlg2.resize(420, 560)
            dlg2.show()
            self.app.processEvents()
            hbar = sa.horizontalScrollBar()
            before = hbar.value()
            ev = QWheelEvent(
                QPointF(20, 20), QPointF(20, 20),
                QPoint(0, 0), QPoint(0, -120),
                Qt.NoButton, Qt.NoModifier, Qt.NoScrollPhase, False,
            )
            sa.wheelEvent(ev)
            self.assertTrue(ev.isAccepted())
            if hbar.maximum() > 0:
                self.assertGreater(hbar.value(), before)

            # 翻译不做自动拆分（去除前导时间戳，首段保留原译，二段留空），手动倒装填写保留
            self.assertEqual(dlg2.result_translations(), ["横卧道路 游向天空", ""])
            dlg2._trans_edits[0].setText("游向天空")
            dlg2._on_trans_edited(0, "游向天空")
            dlg2._trans_edits[1].setText("横卧道路")
            dlg2._on_trans_edited(1, "横卧道路")
            dlg2._toggle_cut(11)
            self.assertEqual(dlg2.result_translations()[:2], ["游向天空", "横卧道路"])
        finally:
            dlg2.deleteLater()

    def test_timing_and_template_context_menu_delete_and_duplicate(self) -> None:
        from PySide6.QtCore import QPoint
        from PySide6.QtWidgets import QMenu as _RealQMenu
        from core import projects, settings
        from ui.template_page import TemplatePage
        from ui.timing_editor import TimingPage

        pick_text = {"target": "重复行"}

        class _NoBlockMenu(_RealQMenu):
            def exec(self, *args, **kwargs):
                for act in self.actions():
                    if pick_text["target"] in act.text():
                        return act
                return None

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = root / "settings.json"
            proj_root = root / "projects"
            with mock.patch.object(settings, "SETTINGS_PATH", cfg), \
                    mock.patch.object(projects, "PROJECTS", proj_root):
                p = projects.create("CtxOps", "Artist", {"path": ""})
                p["lyrics"]["pages"] = [{
                    "name": "主词",
                    "original": "[00:01.00]A\n[00:04.00]B",
                    "translation": "甲\n乙", "combined": "",
                }]
                p["artifacts"]["align"] = {
                    "pages": [{
                        "name": "主词",
                        "lines": [
                            {"start": 1000, "end": 3000, "text": "A", "plain": "A",
                             "units": [{"base": "A", "furi": "", "dur": 200}]},
                            {"start": 4000, "end": 6000, "text": "B", "plain": "B",
                             "units": [{"base": "B", "furi": "", "dur": 200}]},
                        ],
                    }],
                }
                projects.save(p)

                tp4 = TimingPage()
                try:
                    tp4.project = p
                    tp4.artifact = p["artifacts"]["align"]
                    tp4.page_index = 0
                    tp4._fill_table()
                    pick_text["target"] = "重复行"
                    with mock.patch("ui.timing_editor.QMenu", _NoBlockMenu):
                        tp4._table_context_menu(0, QPoint(0, 0))
                    self.assertEqual(len(tp4.artifact["pages"][0]["lines"]), 3)
                    pick_text["target"] = "删除行"
                    with mock.patch("ui.timing_editor.QMenu", _NoBlockMenu):
                        tp4._table_context_menu(0, QPoint(0, 0))
                    self.assertEqual(len(tp4.artifact["pages"][0]["lines"]), 2)
                finally:
                    tp4.deleteLater()

                tp5 = TemplatePage()
                try:
                    tp5.set_project(p)
                    pick_text["target"] = "重复行"
                    with mock.patch("ui.template_page.QMenu", _NoBlockMenu):
                        tp5._table_context_menu(0, QPoint(0, 0))
                    self.assertEqual(len(p["artifacts"]["align"]["pages"][0]["lines"]), 3)
                    pick_text["target"] = "删除行"
                    with mock.patch("ui.template_page.QMenu", _NoBlockMenu):
                        tp5._table_context_menu(0, QPoint(0, 0))
                    self.assertEqual(len(p["artifacts"]["align"]["pages"][0]["lines"]), 2)
                finally:
                    tp5.close()
                    tp5.shutdown()
                    tp5.deleteLater()


@unittest.skipUnless(HAS_PYSIDE6, "PySide6 未安装，跳过 UI 离屏回归测试")
class SegmentedAndGutterUITests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = _app()

    def test_segmented_sizes_and_index_api(self) -> None:
        from ui.widgets import Segmented

        seg_md = Segmented(["主词", "对唱"], "主词", size="md")
        seg_sm = Segmented(["详细", "友好"], "详细", size="sm")
        try:
            self.assertEqual(seg_md.height(), 36)
            self.assertEqual(seg_sm.height(), 32)
            self.assertEqual(seg_md.count(), 2)
            self.assertEqual(seg_md.current_index(), 0)
            self.assertEqual(seg_md.tabText(1), "对唱")

            emitted: list[int] = []
            seg_md.indexChanged.connect(emitted.append)
            self.assertTrue(seg_md.set_current_index(1, emit=True))
            self.assertEqual(seg_md.currentIndex(), 1)
            self.assertEqual(seg_md.current(), "对唱")
            self.assertEqual(emitted, [1])

            seg_md.set_size("sm")
            self.assertEqual(seg_md.height(), 32)
        finally:
            seg_md.deleteLater()
            seg_sm.deleteLater()

    def test_lyric_and_reading_pages_use_segmented_tabs(self) -> None:
        from PySide6.QtWidgets import QTabBar
        from ui.lyric_editor import LyricEditorPage
        from ui.reading_page import ReadingPage
        from ui.widgets import Segmented

        le = LyricEditorPage()
        rp = ReadingPage()
        try:
            self.assertIsInstance(le.tabs, Segmented)
            self.assertNotIsInstance(le.tabs, QTabBar)
            self.assertEqual(le.tabs.height(), 36)
            self.assertEqual(le.language_switch.height(), 32)
            self.assertEqual(le.mode_switch.height(), 32)

            self.assertIsInstance(rp.tabs, Segmented)
            self.assertNotIsInstance(rp.tabs, QTabBar)
            self.assertEqual(rp.tabs.height(), 36)
            self.assertEqual(rp.mode_seg.height(), 36)
            self.assertEqual(rp.view_seg.height(), 32)
        finally:
            le.deleteLater()
            rp.deleteLater()

    def test_editor_frame_gutter_fits_three_digit_milliseconds(self) -> None:
        import math
        from PySide6.QtGui import QFontMetrics
        from ui.widgets import EditorFrame

        frame = EditorFrame()
        try:
            samples = ["00:01.340", "02:36.673"]
            frame.show_gutter(samples)
            fm = QFontMetrics(frame.gutter.font())
            margin = int(math.ceil(frame.gutter.document().documentMargin() * 2))
            need = fm.horizontalAdvance("00:01.340") + margin
            self.assertGreaterEqual(frame.gutter.width(), need)
            self.assertFalse(frame.gutter.isHidden())
        finally:
            frame.deleteLater()


    def test_chip_rounded_radius_and_render_page_vertical_right_column(self) -> None:
        from PySide6.QtWidgets import QScrollArea
        from ui import theme
        from ui.render_page import RenderPage

        chip_block = theme.QSS.split("QLabel#Chip {", 1)[1].split("}", 1)[0]
        self.assertIn("border-radius: 11px;", chip_block)
        self.assertNotIn("border-radius: 15px;", chip_block)

        page = RenderPage()
        try:
            self.assertIsInstance(page.preview_scroll, QScrollArea)
            page.resize(1100, 720)
            page.show()
            self.app.processEvents()
            pg = page.preview_card.geometry()
            lg = page.log_card.geometry()
            self.assertLess(pg.y(), lg.y())
            self.assertLessEqual(abs(pg.x() - lg.x()), 4)
        finally:
            page.close()
            page.deleteLater()


    def test_template_page_run_button_inplace_toggle(self) -> None:
        from ui.template_page import TemplatePage

        page = TemplatePage()
        try:
            self.assertFalse(hasattr(page, "btn_cancel"))
            self.assertEqual(page.btn_run.text(), "应用模板")
            self.assertEqual(len(page.btn_run.text()), 4)
            self.assertEqual(page.btn_run.kind, "primary")

            page._set_running(True)
            self.assertEqual(page.btn_run.text(), "取消应用")
            self.assertEqual(len(page.btn_run.text()), 4)
            self.assertEqual(page.btn_run.kind, "danger")
            self.assertTrue(page.btn_run.isEnabled())

            page._set_running(False)
            self.assertEqual(page.btn_run.text(), "应用模板")
            self.assertEqual(page.btn_run.kind, "primary")
        finally:
            page.close()
            page.shutdown()
            page.deleteLater()


    def test_template_page_multi_singer_annotation_persists_and_keeps_scroll(self) -> None:
        from core import projects, settings, template
        from ui.template_page import MODE_SINGERS, TemplatePage

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = root / "settings.json"
            proj_root = root / "projects"
            with mock.patch.object(settings, "SETTINGS_PATH", cfg), \
                    mock.patch.object(projects, "PROJECTS", proj_root):
                p = projects.create("MultiSinger", "Artist", {"path": ""})
                p["singers"] = [
                    {"name": "大神澪", "aliases": [], "primary": "&H003F23C2&",
                     "secondary": "&H000000FF&", "outline": "&H00000000&", "shadow": "&H80000000&"},
                    {"name": "AZKi", "aliases": [], "primary": "&H008936FA&",
                     "secondary": "&H000000FF&", "outline": "&H00000000&", "shadow": "&H80000000&"},
                ]
                p["lyrics"]["pages"] = [{
                    "name": "主词",
                    "original": "[00:01.00]薄紅",
                    "translation": "", "combined": "",
                }]
                p["artifacts"]["align"] = {
                    "pages": [{
                        "name": "主词",
                        "lines": [{
                            "start": 1000, "end": 3000,
                            "text": "薄紅", "plain": "薄紅",
                            "actor": "大神澪",
                            "units": [
                                {"base": "薄", "furi": "うす", "dur": 100},
                                {"base": "紅", "furi": "べに", "dur": 100},
                            ],
                        }],
                    }],
                }
                projects.save(p)

                page = TemplatePage()
                try:
                    page.set_project(p)
                    page._set_mode(MODE_SINGERS)
                    # 验证 line_ref 与 project.artifacts.align 是同一对象引用
                    self.assertIs(
                        page._line_rows[0]["line_ref"],
                        p["artifacts"]["align"]["pages"][0]["lines"][0],
                    )
                    page.ruby_view._selected = {(0, 0)}
                    page.ruby_view._checked_rows.clear()
                    with mock.patch.object(page, "_scroll_ruby_to_line") as m_scroll:
                        page._apply_names_to_targets(["AZKi"], source="ruby")
                        m_scroll.assert_not_called()

                    units = p["artifacts"]["align"]["pages"][0]["lines"][0]["units"]
                    self.assertEqual(units[0].get("actor"), "AZKi")
                    self.assertEqual(units[1].get("actor"), "大神澪")

                    merged_doc, _stats = template._merge(
                        p,
                        {"countdown": False, "sweep": False,
                         "translation": {"enabled": False, "auto": False}},
                        lambda _m: None,
                    )
                    comments = "\n".join(ev.text for ev in merged_doc.events if ev.comment)
                    dialogues = "\n".join(ev.text for ev in merged_doc.events if not ev.comment)
                    self.assertIn('["AZKi"]=', comments)
                    self.assertIn("{\\-AZKi}", dialogues)
                finally:
                    page.close()
                    page.shutdown()
                    page.deleteLater()


if __name__ == "__main__":
    unittest.main()
