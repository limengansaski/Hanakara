"""样式组编辑弹窗：测试文本解析、预览分块计划和界面联动回归测试（离屏）。"""
from __future__ import annotations

import os
import re
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

try:
    from PySide6.QtCore import QObject, Signal
    from PySide6.QtWidgets import QApplication
    HAS_PYSIDE6 = True
except Exception:  # noqa: BLE001
    QObject = Signal = QApplication = None  # type: ignore
    HAS_PYSIDE6 = False


def _app():
    inst = QApplication.instance()
    return inst or QApplication([])


if HAS_PYSIDE6:
    class _FakePreviewWorker(QObject):
        rendered = Signal(int, object, str)
        finished = Signal()
        instances: list["_FakePreviewWorker"] = []

        def __init__(self, seq, styles, *, preview_with_trans, single_mode,
                     test_texts=None, template_path=None,
                     translation_speed=3, video_path=None, encoder=None,
                     parent=None):
            super().__init__(parent)
            self.seq = seq
            self.styles = [dict(s) for s in styles]
            self.preview_with_trans = bool(preview_with_trans)
            self.single_mode = bool(single_mode)
            self.test_texts = dict(test_texts or {})
            self.template_path = template_path
            self.translation_speed = translation_speed
            self.video_path = Path(video_path) if video_path else None
            self.encoder = encoder
            self.cancelled = False
            self._running = True
            type(self).instances.append(self)

        def start(self) -> None:
            self._running = True

        def isRunning(self) -> bool:  # noqa: N802
            return self._running

        def cancel(self) -> None:
            self.cancelled = True
            self._running = False

        def wait(self, _timeout: int = 0) -> bool:
            return True

        def complete(self, status: str = "libass 渲染") -> None:
            self._running = False
            self.video_path.parent.mkdir(parents=True, exist_ok=True)
            self.video_path.write_bytes(b"preview")
            self.rendered.emit(
                self.seq,
                {"video": str(self.video_path), "fps": 60,
                 "frames": 240, "width": 1920, "height": 1080},
                status,
            )

        def fail(self, status: str = "ffmpeg 渲染失败") -> None:
            self._running = False
            self.rendered.emit(self.seq, None, status)


class TestTextParserTests(unittest.TestCase):
    def test_furigana_groups_and_uniform_units(self):
        from ui.style_creator import _parse_test_units

        units = _parse_test_units(
            "{歌詞|かし}テスト{Dream|ドリーム}の{世界|せかい}へ2026{年|ねん}の{光|ひかり}")
        self.assertEqual(
            units,
            ["歌詞|かし", "テ", "ス", "ト", "Dream|ドリーム", "の",
             "世界|せかい", "へ", "2026", "年|ねん", "の", "光|ひかり"],
        )

    def test_space_gap_attached_to_next_unit(self):
        from ui.style_creator import _parse_test_units

        self.assertEqual(_parse_test_units("Hello World 2026"),
                         ["Hello", " World", " 2026"])

    def test_unmatched_braces_and_pipes_are_ignored(self):
        from ui.style_creator import _parse_test_units

        self.assertEqual(_parse_test_units("{漢字|かんじ}と{壊れ|"),
                         ["漢字|かんじ", "と", "壊", "れ"])

    def test_uniform_k_and_karaoke_text(self):
        from ui.style_creator import _karaoke_text, _preview_line_text, _uniform_k

        k12 = _uniform_k([12, 12])
        k6 = _uniform_k([6, 6])
        self.assertGreaterEqual(k12, 8)
        self.assertLessEqual(abs(k12 * 12 - k6 * 6), 12)
        self.assertEqual(_karaoke_text(["A", "B"], 20), "{\\k20}A{\\k20}B")
        self.assertEqual(_preview_line_text(["A", "B"], 20, 400),
                         "{\\k20}A{\\k20}B")
        self.assertEqual(_preview_line_text(["A"], 20, 600),
                         "{\\k20}A{\\k40}")

    def test_empty_text_falls_back_to_default_units(self):
        from ui.style_creator import _parse_test_units

        self.assertEqual(_parse_test_units("   "), [])
        self.assertEqual(_parse_test_units(""), [])

    def test_preview_source_is_1080p60(self):
        from ui.style_creator import _PREVIEW_FPS, _PREVIEW_H, _PREVIEW_W

        self.assertEqual((_PREVIEW_W, _PREVIEW_H, _PREVIEW_FPS), (1920, 1080, 60))

    def test_chunks_cover_all_frames(self):
        from ui.style_creator import _preview_chunks

        self.assertEqual(
            _preview_chunks(240, 240),
            [(240, 60), (300, 60), (360, 60), (420, 60)],
        )
        chunks = _preview_chunks(0, 143)
        self.assertEqual(len(chunks), 4)
        self.assertEqual(chunks[0][0], 0)
        self.assertEqual(sum(count for _, count in chunks), 143)
        self.assertEqual(chunks[-1][0] + chunks[-1][1], 143)

    def test_filter_trims_before_libass(self):
        from ui.style_creator import _preview_filter

        vf = _preview_filter(240, 60)
        self.assertTrue(vf.startswith("trim=start=4.000000:end=5.000000,"))
        self.assertLess(vf.index("trim="), vf.index("subtitles="))
        self.assertIn("subtitles=out.ass:original_size=1920x1080", vf)
        self.assertIn("setpts=PTS-STARTPTS", vf)
        self.assertTrue(vf.endswith("fps=60"))


class PreviewEventTests(unittest.TestCase):
    @staticmethod
    def _dual(*, speed=3, with_trans=True, units1=None, units2=None):
        from ui.style_creator import _build_preview_events

        units1 = list(units1 or ["甲", "乙", "丙", "丁"])
        units2 = list(units2 or ["戊", "己", "庚", "辛"])
        return _build_preview_events(
            units1, units2, "第一行翻译 ab", "第二行翻译",
            ["K1", "K2"], ["K1翻译", "K2翻译"],
            single_mode=False, k=17, speed=speed, with_trans=with_trans)

    @staticmethod
    def _lead_cs(text: str) -> int:
        match = re.match(r"^\{\\k(\d+)\}", text or "")
        return int(match.group(1)) if match else 0

    def test_dual_rows_interleave_and_sweeps_alternate(self):
        result = self._dual()
        fill = 4 * 17 * 10
        events = result["events"]
        main = [e for e in events if e.style in ("K1", "K2")]
        self.assertTrue(any(e.style == "K1" for e in main))
        self.assertTrue(any(e.style == "K2" for e in main))
        # 两行同时显示：存在 K1 与 K2 事件时间重叠
        self.assertTrue(any(
            a.style != b.style and a.start < b.end and b.start < a.end
            for a in main for b in main))
        # 窗口 [2D, 4D] 内恰好 K1 扫完接 K2 扫，互不重叠
        ws, we = result["window_start"], result["window_end"]
        self.assertEqual((ws, we), (2 * fill, 4 * fill))
        sweeps = []
        for ev in main:
            units_len = 4
            start = ev.start + self._lead_cs(ev.text) * 10
            end = start + units_len * 17 * 10
            if start < we and end > ws:
                sweeps.append((start, end, ev.style))
        sweeps.sort()
        self.assertEqual([s[2] for s in sweeps], ["K1", "K2"])
        self.assertEqual(sweeps[0][0], ws)
        self.assertEqual(sweeps[0][1], sweeps[1][0])
        self.assertEqual(sweeps[1][1], we)

    def test_translation_uses_template_k_speed_and_main_span(self):
        for speed in (3, 5):
            result = self._dual(speed=speed)
            events = result["events"]
            main_spans = {(e.style, e.start, e.end) for e in events
                          if e.style in ("K1", "K2")}
            trans = [e for e in events if e.style in ("K1翻译", "K2翻译")]
            self.assertEqual({e.style for e in trans}, {"K1翻译", "K2翻译"})
            for ev in trans:
                tags = re.findall(r"\{\\k(\d+)\}", ev.text)
                self.assertTrue(tags)
                self.assertEqual(set(tags), {str(speed)})
                base = ev.style[: -len("翻译")]
                self.assertIn((base, ev.start, ev.end), main_spans)
                body = "第一行翻译 ab" if base == "K1" else "第二行翻译"
                self.assertEqual(len(tags), len(body))
            # 翻译 k 不是主词的均 k
            self.assertNotIn(str(17), {
                tag for ev in trans
                for tag in re.findall(r"\{\\k(\d+)\}", ev.text)})

    def test_no_translation_only_main_events(self):
        result = self._dual(with_trans=False)
        events = result["events"]
        self.assertTrue(events)
        self.assertFalse(any(e.style.endswith("翻译") for e in events))
        self.assertFalse(any(e.comment for e in events))

    def test_single_mode_translation_and_exit_tail(self):
        from ui.style_creator import _build_preview_events

        result = _build_preview_events(
            ["甲", "乙"], [], "翻译 ab", "", ["K1"], ["K1翻译"],
            single_mode=True, k=20, speed=3, with_trans=True)
        events = result["events"]
        main = [e for e in events if e.style == "K1"]
        trans = [e for e in events if e.style == "K1翻译"]
        # 单个样式模式：2 句顺序播完 overlay 后在同一框内零重叠刷新下一句
        self.assertEqual(len(main), 2)
        self.assertEqual(len(trans), 1)
        self.assertEqual((main[0].start, main[0].end), (0, 600))
        self.assertEqual((main[1].start, main[1].end), (600, 1400))
        self.assertEqual(main[1].start, main[0].end)
        self.assertEqual((trans[0].start, trans[0].end), (main[0].start, main[0].end))
        self.assertEqual(set(re.findall(r"\{\\k(\d+)\}", trans[0].text)), {"3"})
        self.assertEqual(len(re.findall(r"\{\\k3\}", trans[0].text)), len("翻译 ab"))
        self.assertEqual(result["window_start"], 0)
        self.assertEqual(result["window_end"], 1400)
        self.assertEqual(result["doc_end"], 1400)


class PreviewEncoderTests(unittest.TestCase):
    def test_encoder_args_are_h264_yuv420p(self):
        from ui import style_creator as sc

        expected = {"cpu": "libx264", "nvenc": "h264_nvenc", "amf": "h264_amf"}
        for encoder, codec in expected.items():
            args = sc._preview_encoder_args(encoder)
            self.assertEqual(args[args.index("-c:v") + 1], codec)
            self.assertEqual(args[args.index("-pix_fmt") + 1], "yuv420p")

    def test_encoder_reads_setting_and_respects_only_cpu(self):
        from ui import style_creator as sc

        with patch.object(sc.settings, "load_render_defaults",
                          return_value={"encoder": "nvenc"}), \
                patch.object(sc.settings, "load_gpu_device", return_value="auto"):
            self.assertEqual(sc._preview_encoder(), "nvenc")
        with patch.object(sc.settings, "load_render_defaults",
                          return_value={"encoder": "amf"}), \
                patch.object(sc.settings, "load_gpu_device", return_value="auto"):
            self.assertEqual(sc._preview_encoder(), "amf")
        with patch.object(sc.settings, "load_render_defaults",
                          return_value={"encoder": "nvenc"}), \
                patch.object(sc.settings, "load_gpu_device", return_value="cpu"):
            self.assertEqual(sc._preview_encoder(), "cpu")
        with patch.object(sc.settings, "load_render_defaults",
                          return_value={"encoder": "av1"}), \
                patch.object(sc.settings, "load_gpu_device", return_value="auto"):
            self.assertEqual(sc._preview_encoder(), "cpu")

    def test_hardware_failure_falls_back_to_cpu_once(self):
        from ui import style_creator as sc

        attempts: list[str] = []
        warnings: list[str] = []

        def attempt(encoder: str) -> bool:
            attempts.append(encoder)
            return encoder == "cpu"

        ok = sc._run_preview_encoders(
            "nvenc", attempt, fallback=warnings.append)
        self.assertTrue(ok)
        self.assertEqual(attempts, ["nvenc", "cpu"])
        self.assertEqual(warnings, ["nvenc"])

    def test_cancel_stops_fallback_attempt(self):
        from ui import style_creator as sc

        attempts: list[str] = []
        warnings: list[str] = []
        state = {"cancelled": False}

        def attempt(encoder: str) -> bool:
            attempts.append(encoder)
            state["cancelled"] = True
            return False

        ok = sc._run_preview_encoders(
            "nvenc", attempt, cancelled=lambda: state["cancelled"],
            fallback=warnings.append)
        self.assertFalse(ok)
        self.assertEqual(attempts, ["nvenc"])
        self.assertEqual(warnings, [])


@unittest.skipUnless(HAS_PYSIDE6, "需要 PySide6")
class StyleCreatorTestTextTests(unittest.TestCase):
    def setUp(self):
        _app()
        from ui.style_creator import StyleCreatorDialog
        self.dlg = StyleCreatorDialog(existing_names={"K1", "K2"})

    def tearDown(self):
        self.dlg._stop_preview_worker()
        self.dlg.close()

    def test_test_text_defaults(self):
        from ui.style_creator import (
            DEFAULT_TEST_MAIN_1, DEFAULT_TEST_MAIN_2,
            DEFAULT_TEST_TRANS_1, DEFAULT_TEST_TRANS_2,
        )
        self.assertEqual(self.dlg.test_main1.text(), DEFAULT_TEST_MAIN_1)
        self.assertEqual(self.dlg.test_main2.text(), DEFAULT_TEST_MAIN_2)
        self.assertEqual(self.dlg.test_trans1.text(), DEFAULT_TEST_TRANS_1)
        self.assertEqual(self.dlg.test_trans2.text(), DEFAULT_TEST_TRANS_2)
        self.dlg.test_main1.setText("テスト")
        self.assertEqual(self.dlg._preview_texts()["main1"], "テスト")

    def test_preview_template_and_translation_speed_args(self):
        from ui.style_creator import StyleCreatorDialog

        self.assertEqual(self.dlg._translation_speed, 3)
        self.assertTrue(self.dlg._template_path)
        other = StyleCreatorDialog(
            existing_names={"K1", "K2"},
            template_path="C:/tmp/custom_template.ass",
            translation_speed=7,
        )
        try:
            self.assertEqual(other._template_path, "C:/tmp/custom_template.ass")
            self.assertEqual(other._translation_speed, 7)
        finally:
            other._stop_preview_worker()
            other.close()

    def test_test_text_fields_are_standard_line_edits(self):
        from PySide6.QtWidgets import QLineEdit

        edits = (self.dlg.test_main1, self.dlg.test_main2,
                 self.dlg.test_trans1, self.dlg.test_trans2)
        for edit in edits:
            self.assertIsInstance(edit, QLineEdit)
            self.assertTrue(edit.isClearButtonEnabled())
        self.assertEqual(self.dlg.mode_seg.current(), "双行交错")
        self.assertEqual(self.dlg.set_seg.current(), "无翻译")
        self.assertEqual(
            self.dlg.preview_title_lbl.text(), "实时预览 · 无翻译 · 尚未生成")
        self.assertEqual(
            self.dlg.preview_title_lbl.toolTip(), "点击应用修改后生成预览")
        self.dlg.test_main1.setText("测试")
        self.assertEqual(self.dlg.test_main1.text(), "测试")

    def test_apply_button_replaces_removed_controls(self):
        self.assertFalse(hasattr(self.dlg, "btn_refresh_preview"))
        self.assertFalse(hasattr(self.dlg, "btn_test_reset"))
        self.assertFalse(hasattr(self.dlg, "test_hint"))
        self.assertEqual(self.dlg.btn_apply_preview.text(), "应用修改")
        self.assertEqual(self.dlg.btn_apply_preview.kind, "primary")
        self.assertTrue(self.dlg.btn_apply_preview.isEnabled())

    def test_preview_canvas_has_double_click_viewer(self):
        self.assertEqual(
            self.dlg.preview_canvas.toolTip(), "完整预览生成后可双击")
        self.assertTrue(hasattr(self.dlg.preview_canvas, "doubleClicked"))

    def test_cleared_preview_ignores_late_video_frames(self):
        canvas = self.dlg.preview_canvas
        canvas._image = None
        canvas._video_path = ""
        canvas._on_video_frame(object())
        self.assertIsNone(canvas._image)

    def test_fields_follow_mode_and_translation(self):
        dlg = self.dlg
        # 默认双行、无翻译：原词 2 行可见，翻译字段隐藏
        self.assertFalse(dlg.test_main2.isHidden())
        self.assertTrue(dlg.test_trans1.isHidden())
        self.assertTrue(dlg.test_trans2.isHidden())

        dlg.chk_with_trans.setChecked(True)
        self.assertFalse(dlg.test_trans1.isHidden())
        self.assertFalse(dlg.test_trans2.isHidden())

        dlg.set_seg.set_current("无翻译", emit=True)
        self.assertTrue(dlg.test_trans1.isHidden())
        self.assertFalse(dlg.test_main1.isHidden())

        dlg.set_seg.set_current("有翻译", emit=True)
        self.assertFalse(dlg.test_trans1.isHidden())

        dlg.mode_seg.set_current("单个样式", emit=True)
        self.assertTrue(dlg.test_main2.isHidden())
        self.assertTrue(dlg.test_trans2.isHidden())
        self.assertFalse(dlg.test_trans1.isHidden())

    def test_edit_group_starts_with_translation_tab(self):
        from core import styles as style_lib
        from ui.style_creator import StyleCreatorDialog

        smap = {s["Name"]: s for s in style_lib.build_style_group(
            mode="pair", name1="K1", name2="K2", with_trans=True)}
        dlg = StyleCreatorDialog(
            existing_names=set(smap),
            base_main=smap.get("K1"),
            base_trans=smap.get("K1翻译"),
            edit_group={
                "track_name": "主词",
                "mode": "dual",
                "styles": ["K1", "K2"],
                "no_trans_styles": ["K1无翻译", "K2无翻译"],
                "style_map": smap,
            },
        )
        try:
            self.assertTrue(dlg.chk_with_trans.isChecked())
            self.assertFalse(dlg.test_trans1.isHidden())
            self.assertFalse(dlg.test_trans2.isHidden())
        finally:
            dlg._stop_preview_worker()
            dlg.close()


@unittest.skipUnless(HAS_PYSIDE6, "需要 PySide6")
class PreviewGroupBehaviorTests(unittest.TestCase):
    def setUp(self):
        _app()
        from ui import style_creator as sc
        self.sc = sc
        _FakePreviewWorker.instances.clear()
        self._worker_patch = patch.object(
            sc, "_RealPreviewWorker", _FakePreviewWorker)
        self._worker_patch.start()
        self.addCleanup(self._worker_patch.stop)
        self._encoder_patch = patch.object(
            sc, "_preview_encoder", return_value="nvenc")
        self._encoder_patch.start()
        self.addCleanup(self._encoder_patch.stop)

    def _make_dialog(self, *, with_trans: bool = False, show: bool = True):
        dlg = self.sc.StyleCreatorDialog(existing_names={"K1", "K2"})
        dlg.preview_canvas.set_video = Mock()
        dlg.preview_canvas.clear_video = Mock()
        self.addCleanup(self._close, dlg)
        if with_trans:
            dlg.chk_with_trans.setChecked(True)
        if show:
            dlg.show()
            _app().processEvents()
        return dlg

    @staticmethod
    def _close(dlg) -> None:
        dlg._stop_preview_worker()
        dlg.close()

    def test_initial_show_starts_both_groups_once(self):
        dlg = self._make_dialog(with_trans=True)
        self.assertEqual(
            set(dlg._workers),
            {self.sc._GROUP_NO_TRANS, self.sc._GROUP_WITH_TRANS},
        )
        self.assertEqual(len(_FakePreviewWorker.instances), 2)
        self.assertEqual(
            {g: w.preview_with_trans for g, w in dlg._workers.items()},
            {self.sc._GROUP_NO_TRANS: False, self.sc._GROUP_WITH_TRANS: True},
        )
        self.assertTrue(all(w.encoder == "nvenc"
                            for w in dlg._workers.values()))
        self.assertEqual(dlg._displayed_group, self.sc._GROUP_WITH_TRANS)
        self.assertEqual(
            dlg.preview_title_lbl.text(), "实时预览 · 有翻译 · 渲染中…")
        self.assertEqual(
            dlg.preview_canvas.toolTip(), "完整预览生成后可双击")
        self.assertFalse(dlg._can_open_preview_viewer())
        dlg.hide()
        dlg.show()
        _app().processEvents()
        self.assertEqual(len(_FakePreviewWorker.instances), 2)

    def test_initial_show_without_translation_starts_one_group(self):
        dlg = self._make_dialog()
        self.assertEqual(set(dlg._workers), {self.sc._GROUP_NO_TRANS})
        self.assertEqual(len(_FakePreviewWorker.instances), 1)
        self.assertEqual(
            dlg.preview_title_lbl.text(), "实时预览 · 无翻译 · 渲染中…")

    def test_enabling_translation_loads_group_without_apply(self):
        dlg = self._make_dialog()
        no_worker = dlg._workers[self.sc._GROUP_NO_TRANS]
        no_worker.complete()
        _app().processEvents()
        count = len(_FakePreviewWorker.instances)

        dlg.chk_with_trans.setChecked(True)
        _app().processEvents()
        self.assertEqual(
            set(dlg._workers), {self.sc._GROUP_WITH_TRANS})
        self.assertEqual(len(_FakePreviewWorker.instances), count + 1)
        self.assertTrue(dlg._workers[self.sc._GROUP_WITH_TRANS].preview_with_trans)
        self.assertEqual(dlg._displayed_group, self.sc._GROUP_WITH_TRANS)
        self.assertEqual(
            dlg.preview_title_lbl.text(), "实时预览 · 有翻译 · 渲染中…")
        self.assertIn(self.sc._GROUP_NO_TRANS, dlg._ready_groups)

        with_worker = dlg._workers[self.sc._GROUP_WITH_TRANS]
        with_worker.complete()
        _app().processEvents()
        self.assertEqual(
            dlg.preview_title_lbl.text(),
            "实时预览 · 有翻译 · 1920×1080 60fps",
        )
        self.assertTrue(dlg._can_open_preview_viewer())
        self.assertEqual(
            dlg._ready_groups,
            {self.sc._GROUP_NO_TRANS, self.sc._GROUP_WITH_TRANS},
        )

    def test_enabling_translation_while_rendering_starts_second_group(self):
        dlg = self._make_dialog()
        no_worker = dlg._workers[self.sc._GROUP_NO_TRANS]
        dlg.chk_with_trans.setChecked(True)
        _app().processEvents()
        self.assertEqual(
            set(dlg._workers),
            {self.sc._GROUP_NO_TRANS, self.sc._GROUP_WITH_TRANS},
        )
        self.assertEqual(len(_FakePreviewWorker.instances), 2)
        self.assertEqual(dlg._displayed_group, self.sc._GROUP_WITH_TRANS)
        self.assertEqual(
            dlg.preview_title_lbl.text(), "实时预览 · 有翻译 · 渲染中…")

        with_worker = dlg._workers[self.sc._GROUP_WITH_TRANS]
        with_worker.complete()
        _app().processEvents()
        self.assertEqual(
            dlg.preview_title_lbl.text(),
            "实时预览 · 有翻译 · 1920×1080 60fps",
        )
        self.assertTrue(dlg._can_open_preview_viewer())
        self.assertIn(self.sc._GROUP_NO_TRANS, dlg._pending_groups)
        self.assertTrue(no_worker.isRunning())

    def test_apply_reads_current_form_and_edits_do_not_render(self):
        dlg = self._make_dialog(with_trans=True, show=False)
        self.assertEqual(len(_FakePreviewWorker.instances), 0)
        dlg.name1_edit.setText("PX")
        dlg.name2_edit.setText("PY")
        dlg.test_main1.setText("新的主词")
        dlg.test_main2.setText("第二句")
        dlg.test_trans1.setText("新翻译")
        dlg.size_main_nt_spin.setValue(123)
        dlg.btn_apply_preview.click()
        _app().processEvents()
        self.assertEqual(
            set(dlg._workers),
            {self.sc._GROUP_NO_TRANS, self.sc._GROUP_WITH_TRANS},
        )
        self.assertEqual(len(_FakePreviewWorker.instances), 2)
        for worker in dlg._workers.values():
            self.assertEqual(worker.test_texts["main1"], "新的主词")
            self.assertEqual(worker.test_texts["main2"], "第二句")
            self.assertEqual(worker.test_texts["trans1"], "新翻译")
            self.assertEqual(worker.encoder, "nvenc")
        styles = {s["Name"]: s for s in dlg._workers[
            self.sc._GROUP_NO_TRANS].styles}
        self.assertEqual(int(styles["PX无翻译"]["Fontsize"]), 123)

        count = len(_FakePreviewWorker.instances)
        dlg.test_main1.setText("未应用的文本")
        dlg.mode_seg.set_current("单个样式", emit=True)
        dlg.set_seg.set_current("无翻译", emit=True)
        _app().processEvents()
        self.assertEqual(len(_FakePreviewWorker.instances), count)
        self.assertEqual(len(dlg._workers), 2)
        self.assertTrue(dlg.preview_title_lbl.text().endswith("渲染中…"))

    def test_groups_complete_independently_and_tabs_switch_without_render(self):
        dlg = self._make_dialog(with_trans=True)
        no_worker = dlg._workers[self.sc._GROUP_NO_TRANS]
        with_worker = dlg._workers[self.sc._GROUP_WITH_TRANS]

        no_worker.complete()
        _app().processEvents()
        self.assertIn(self.sc._GROUP_NO_TRANS, dlg._ready_groups)
        self.assertEqual(dlg._displayed_group, self.sc._GROUP_WITH_TRANS)
        self.assertEqual(
            dlg.preview_title_lbl.text(), "实时预览 · 有翻译 · 渲染中…")
        self.assertFalse(dlg._can_open_preview_viewer())

        dlg.set_seg.set_current("无翻译", emit=True)
        _app().processEvents()
        self.assertEqual(dlg._displayed_group, self.sc._GROUP_NO_TRANS)
        self.assertEqual(
            dlg.preview_title_lbl.text(),
            "实时预览 · 无翻译 · 1920×1080 60fps",
        )
        self.assertTrue(dlg._can_open_preview_viewer())
        self.assertEqual(dlg.preview_canvas.toolTip(), "双击打开独立预览")
        self.assertEqual(
            dlg.preview_canvas.set_video.call_args_list[-1].args[0],
            no_worker.video_path,
        )
        self.assertEqual(len(_FakePreviewWorker.instances), 2)

        dlg.set_seg.set_current("有翻译", emit=True)
        _app().processEvents()
        self.assertEqual(dlg._displayed_group, self.sc._GROUP_WITH_TRANS)
        self.assertEqual(
            dlg.preview_title_lbl.text(), "实时预览 · 有翻译 · 渲染中…")
        self.assertFalse(dlg._can_open_preview_viewer())
        self.assertEqual(len(_FakePreviewWorker.instances), 2)

        with_worker.complete()
        _app().processEvents()
        self.assertEqual(
            dlg.preview_title_lbl.text(),
            "实时预览 · 有翻译 · 1920×1080 60fps",
        )
        self.assertTrue(dlg._can_open_preview_viewer())
        self.assertEqual(
            dlg.preview_canvas.set_video.call_args_list[-1].args[0],
            with_worker.video_path,
        )

    def test_failed_reapply_keeps_last_preview_but_blocks_viewer(self):
        dlg = self._make_dialog()
        old_worker = dlg._workers[self.sc._GROUP_NO_TRANS]
        old_worker.complete()
        _app().processEvents()
        self.assertTrue(dlg._can_open_preview_viewer())
        old_path = old_worker.video_path
        video_calls = dlg.preview_canvas.set_video.call_count

        dlg.btn_apply_preview.click()
        _app().processEvents()
        new_worker = dlg._workers[self.sc._GROUP_NO_TRANS]
        self.assertIsNot(new_worker, old_worker)
        self.assertEqual(
            dlg.preview_title_lbl.text(), "实时预览 · 无翻译 · 渲染中…")
        self.assertFalse(dlg._can_open_preview_viewer())

        new_worker.fail("ffmpeg 渲染失败")
        _app().processEvents()
        self.assertEqual(
            dlg.preview_title_lbl.text(), "实时预览 · 无翻译 · 渲染失败")
        self.assertEqual(dlg.preview_title_lbl.toolTip(), "ffmpeg 渲染失败")
        self.assertFalse(dlg._can_open_preview_viewer())
        self.assertEqual(dlg._videos[self.sc._GROUP_NO_TRANS], old_path)
        self.assertTrue(old_path.is_file())
        self.assertEqual(
            dlg.preview_canvas.set_video.call_count, video_calls)
        self.assertTrue(dlg.btn_apply_preview.isEnabled())

    def test_stale_group_result_is_discarded(self):
        dlg = self._make_dialog()
        old_worker = dlg._workers[self.sc._GROUP_NO_TRANS]
        old_seq = old_worker.seq
        old_path = old_worker.video_path
        dlg.btn_apply_preview.click()
        _app().processEvents()
        new_worker = dlg._workers[self.sc._GROUP_NO_TRANS]
        self.assertGreater(new_worker.seq, old_seq)
        self.assertIsNot(new_worker, old_worker)

        old_worker.video_path.write_bytes(b"stale")
        old_worker._running = False
        old_worker.rendered.emit(
            old_seq, {"video": str(old_worker.video_path)}, "旧结果")
        _app().processEvents()
        self.assertFalse(old_path.exists())
        self.assertEqual(dlg._workers[self.sc._GROUP_NO_TRANS], new_worker)
        self.assertIn(self.sc._GROUP_NO_TRANS, dlg._pending_groups)
        self.assertEqual(
            dlg.preview_title_lbl.text(), "实时预览 · 无翻译 · 渲染中…")

    def test_disabling_translation_removes_old_group(self):
        dlg = self._make_dialog(with_trans=True)
        no_worker = dlg._workers[self.sc._GROUP_NO_TRANS]
        with_worker = dlg._workers[self.sc._GROUP_WITH_TRANS]
        no_worker.complete()
        with_worker.complete()
        _app().processEvents()
        with_path = with_worker.video_path
        self.assertTrue(with_path.is_file())

        dlg.chk_with_trans.setChecked(False)
        dlg.btn_apply_preview.click()
        _app().processEvents()
        self.assertEqual(set(dlg._workers), {self.sc._GROUP_NO_TRANS})
        self.assertNotIn(self.sc._GROUP_WITH_TRANS, dlg._videos)
        self.assertFalse(with_path.exists())
        self.assertEqual(dlg._displayed_group, self.sc._GROUP_NO_TRANS)
        self.assertEqual(
            dlg.preview_title_lbl.text(), "实时预览 · 无翻译 · 渲染中…")

    def test_close_cancels_and_removes_preview_files(self):
        dlg = self._make_dialog()
        worker = dlg._workers[self.sc._GROUP_NO_TRANS]
        directory = dlg._preview_dir
        self.assertIsNotNone(directory)
        dlg.close()
        _app().processEvents()
        self.assertTrue(worker.cancelled)
        self.assertEqual(dlg._workers, {})
        self.assertIsNone(dlg._preview_dir)
        self.assertFalse(directory.exists())


if __name__ == "__main__":
    unittest.main()
