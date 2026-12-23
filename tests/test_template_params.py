"""模板观感参数：1080p 基准缩放、clip pad、颜色模式切换与旧配置回退。"""
from __future__ import annotations

import copy
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core import assfile, projects, settings, template, template_params as tp  # noqa: E402
from core import template_preview  # noqa: E402


def _doc():
    return assfile.load(template.builtin_template())


def _text(doc, name):
    return next(e.text for e in doc.events if e.name == name)


class TemplateParamScalingTests(unittest.TestCase):
    def test_every_field_has_metadata_and_default(self):
        self.assertEqual(set(tp.DEFAULT_STYLE_PARAMS), set(tp.FIELD_BY_KEY))
        for group in tp.FIELD_GROUPS:
            for field in group["fields"]:
                self.assertEqual(tp.DEFAULT_STYLE_PARAMS[field["key"]], field["default"])
        self.assertEqual(tp.DEFAULT_STYLE_PARAMS, tp.normalize_params(None))

    def test_1080p_baseline_resolution_samples(self):
        for height, scale in ((720, 2 / 3), (1080, 1.0), (1440, 4 / 3), (2160, 2.0)):
            with self.subTest(height=height):
                sp = tp.scaled_params({}, height)
                self.assertAlmostEqual(tp.resolution_scale(height), scale, places=6)
                self.assertAlmostEqual(sp["main_shadow_bord"], 11 * scale, places=2)
                self.assertAlmostEqual(sp["main_shadow_blur"], 6 * scale, places=2)
                self.assertAlmostEqual(sp["main_base_bord"], 4.5 * scale, places=2)
                self.assertAlmostEqual(sp["furigana_offset"], 18 * scale, places=2)
                self.assertAlmostEqual(sp["wipe_right_px"], 104 * scale, places=1)
                self.assertAlmostEqual(sp["line_scroll_px"], 400 * scale, places=1)
                self.assertAlmostEqual(sp["progress_pad_px"], 5 * scale, places=2)

    def test_non_pixel_values_do_not_scale(self):
        s = tp.scaled_params({}, 2160)
        self.assertEqual(s["intro_slices"], 64)
        self.assertEqual(s["grad_slices"], 8)
        self.assertEqual(s["fade_in_ms"], 200)
        self.assertEqual(s["fade_out_ms"], 200)
        self.assertEqual(s["sweep_ms"], 300)
        self.assertEqual(s["hold_ms"], 350)
        self.assertAlmostEqual(s["base_lighten"], 0.9)
        self.assertAlmostEqual(s["left_edge_ratio"], 0.3)
        self.assertAlmostEqual(s["right_edge_ratio"], 0.2)

    def test_clip_pad_is_never_less_than_scaled_bord_plus_blur(self):
        for height in (720, 1080, 1440, 2160):
            with self.subTest(height=height):
                s = tp.scaled_params({}, height)
                pads = tp.clip_pads({}, height, scaled=s)
                for layer, (b, blur, base) in tp.CLIP_BASE_PADS.items():
                    stroke = s[b] + (s[blur] if blur else 0)
                    self.assertGreaterEqual(pads[layer], stroke - 1e-9, layer)
                    self.assertGreaterEqual(pads[layer], int(base * height / 1080), layer)
        self.assertEqual(tp.clip_pads({}, 1080)["shadow"], 17)
        self.assertEqual(tp.clip_pads({}, 2160)["shadow"], 34)
        self.assertGreater(tp.clip_pads({}, 2160)["intro"], tp.clip_pads({}, 1080)["intro"])

    def test_invalid_scale_and_bad_values_fall_back(self):
        self.assertEqual(tp.resolution_scale(0), 1.0)
        self.assertEqual(tp.resolution_scale(None), 1.0)
        p = tp.normalize_params({"main_shadow_bord": "not-a-number",
                                 "intro_slices": 99999, "fade_in_ms": -5})
        self.assertEqual(p["main_shadow_bord"], 11)
        self.assertEqual(p["intro_slices"], 256)
        self.assertEqual(p["fade_in_ms"], 0)

    def test_furigana_link_main_ratios(self):
        p = tp.default_params()
        p["main_shadow_bord"] = 22
        p["main_shadow_blur"] = 12
        p["main_base_bord"] = 9
        p["main_overlay_bord"] = 9
        p["furi_link_main"] = True
        s = tp.scaled_params(p, 1080)
        self.assertAlmostEqual(s["furi_shadow_bord"], 16.0)
        self.assertAlmostEqual(s["furi_shadow_blur"], 8.0)
        self.assertAlmostEqual(s["furi_base_bord"], 6.0)
        self.assertAlmostEqual(s["furi_overlay_bord"], 6.0)


class TemplateRewriteTests(unittest.TestCase):
    def test_dynamic_color_expression_is_default(self):
        doc = _doc()
        tp.apply_template_doc(doc, {}, 1080)
        self.assertIn("\\1c!grad_color(", _text(doc, "shadow"))
        self.assertIn("\\3c!grad_color(", _text(doc, "shadow"))
        self.assertIn("lighten_color(", _text(doc, "base"))

    def test_static_color_switch_replaces_dynamic_expression(self):
        p = tp.default_params()
        p["main_shadow_fill_follow_singer"] = False
        p["main_shadow_fill_color"] = "#112233"
        p["main_shadow_outline_follow_singer"] = False
        p["main_shadow_outline_color"] = "&H445566&"
        p["main_base_fill_follow_singer"] = False
        p["main_base_fill_color"] = "&H778899&"
        doc = _doc()
        tp.apply_template_doc(doc, p, 1080)
        shadow = _text(doc, "shadow")
        self.assertIn("\\1c&H332211&", shadow)  # #112233 -> ASS BBGGRR
        self.assertIn("\\3c&H445566&", shadow)
        self.assertNotIn("\\1c!grad_color(", shadow)
        self.assertIn("\\1c&H778899&", _text(doc, "base"))
        self.assertNotIn("lighten_color(", _text(doc, "base"))
        # 切回动态色
        p["main_shadow_fill_follow_singer"] = True
        doc2 = _doc()
        tp.apply_template_doc(doc2, p, 1080)
        self.assertIn("\\1c!grad_color(", _text(doc2, "shadow"))

    def test_every_layer_supports_follow_singer_for_1c_and_3c(self):
        slots = tp._COLOR_SLOTS
        self.assertEqual(set(slots), {
            "shadow", "base", "overlay", "progress_shadow", "progress_base",
            "progress", "furigana_shadow", "furigana_base", "furigana_overlay",
            "furigana_base_trans", "shadow_trans", "base_trans", "intro",
            "sweep", "sweep_furigana"})
        for name, entries in slots.items():
            self.assertEqual([e[0] for e in entries], ["1c", "3c"], name)
            for _slot, follow_key, color_key in entries:
                self.assertEqual(tp.FIELD_BY_KEY[follow_key]["kind"], "bool")
                self.assertIn(follow_key, tp.DEFAULT_STYLE_PARAMS)
                self.assertIn(color_key, tp.DEFAULT_STYLE_PARAMS)

    def test_follow_singer_defaults_match_original_template(self):
        p = tp.default_params()
        expected = {
            "main_shadow_fill_follow_singer": True,
            "main_shadow_outline_follow_singer": True,
            "main_base_fill_follow_singer": True,
            "main_base_outline_follow_singer": False,
            "main_overlay_fill_follow_singer": True,
            "main_overlay_outline_follow_singer": False,
            "trans_shadow_fill_follow_singer": False,
            "trans_shadow_outline_follow_singer": False,
            "trans_base_fill_follow_singer": False,
            "trans_base_outline_follow_singer": True,
            "intro_fill_follow_singer": True,
            "intro_outline_follow_singer": False,
            "sweep_fill_follow_singer": True,
            "sweep_outline_follow_singer": False,
        }
        for key, value in expected.items():
            self.assertEqual(p[key], value, key)

    def test_all_follow_true_uses_dynamic_and_false_uses_fixed_colors(self):
        p = tp.default_params()
        for entries in tp._COLOR_SLOTS.values():
            for _slot, follow_key, _color_key in entries:
                p[follow_key] = True
        doc = _doc()
        tp.apply_template_doc(doc, p, 1080)
        for name, entries in tp._COLOR_SLOTS.items():
            for slot, _follow_key, _color_key in entries:
                arg = tp._color_arg(_text(doc, name), slot)
                self.assertTrue(arg and arg.startswith("!"), (name, slot, arg))
        p = tp.default_params()
        for entries in tp._COLOR_SLOTS.values():
            for _slot, follow_key, _color_key in entries:
                p[follow_key] = False
        doc = _doc()
        tp.apply_template_doc(doc, p, 1080)
        for name, entries in tp._COLOR_SLOTS.items():
            for slot, _follow_key, color_key in entries:
                self.assertEqual(tp._color_arg(_text(doc, name), slot), p[color_key],
                                 (name, slot))

    def test_furigana_colors_reuse_main_layer_slots(self):
        p = tp.default_params()
        # 改主词三层颜色与跟随状态，注音必须自动得到相同配置
        p["main_shadow_fill_follow_singer"] = False
        p["main_shadow_fill_color"] = "&H112233&"
        p["main_shadow_outline_follow_singer"] = False
        p["main_shadow_outline_color"] = "&H223344&"
        p["main_shadow_shadow_color"] = "&H334455&"
        p["main_base_fill_follow_singer"] = False
        p["main_base_fill_color"] = "&H445566&"
        p["main_base_outline_follow_singer"] = True
        p["main_base_shadow_color"] = "&H556677&"
        p["main_overlay_fill_follow_singer"] = False
        p["main_overlay_fill_color"] = "&H667788&"
        p["main_overlay_outline_follow_singer"] = True
        p["main_overlay_shadow_color"] = "&H778899&"
        doc = _doc()
        tp.apply_template_doc(doc, p, 1080)
        for furi, main in (("furigana_shadow", "shadow"),
                           ("furigana_base", "base"),
                           ("furigana_overlay", "overlay"),
                           ("furigana_base_trans", "base")):
            for slot in ("1c", "3c", "4c"):
                self.assertEqual(tp._color_arg(_text(doc, furi), slot),
                                 tp._color_arg(_text(doc, main), slot),
                                 (furi, main, slot))

    def test_furigana_page_has_no_color_fields(self):
        group = next(g for g in tp.FIELD_GROUPS if g["page"] == "注音")
        for field in group["fields"]:
            key = field["key"]
            self.assertNotIn("color", key)
            self.assertNotIn("follow_singer", key)

    def test_lighten_factor_is_not_resolution_scaled(self):
        p = tp.default_params()
        p["base_lighten"] = 0.5
        doc = _doc()
        tp.apply_template_doc(doc, p, 2160)
        self.assertIn(", 0.5)!", _text(doc, "base"))
        self.assertNotIn(", 0.5000)!", _text(doc, "base"))

    def test_rewrite_scales_geometry_with_playres_y(self):
        doc = _doc()
        tp.apply_template_doc(doc, {}, 2160)
        shadow = _text(doc, "shadow")
        self.assertIn("\\bord22", shadow)
        self.assertIn("\\blur12", shadow)
        self.assertIn("\\fad(200,200)", shadow)
        self.assertIn('recall("grad_slices")),34)', shadow)
        self.assertIn("\\bord16", _text(doc, "intro"))
        self.assertIn('recall("intro_slices")),16)', _text(doc, "intro"))
        self.assertIn('remember("furigana_offset", 36)',
                      next(e.text for e in doc.events if e.comment and "remember" in e.text))
        self.assertIn("prog_tag(line, $sleft-10, $sright+10", _text(doc, "progress"))
        self.assertIn("$center-800", _text(doc, "line_scroll"))
        self.assertIn("sweep_char(line, $center, 300, 350)", _text(doc, "sweep"))
        self.assertIn("\\bord9", _text(doc, "base"))
        self.assertIn("\\bord12", _text(doc, "base_trans"))
        self.assertIn("\\bord6", _text(doc, "furigana_base"))
        self.assertIn("\\bord16", _text(doc, "furigana_shadow"))
        self.assertIn("\\blur8", _text(doc, "furigana_shadow"))

    def test_rewrite_defaults_at_1080_are_template_baseline(self):
        doc = _doc()
        tp.apply_template_doc(doc, {}, 1080)
        self.assertIn("\\bord11", _text(doc, "shadow"))
        self.assertIn("\\blur6", _text(doc, "shadow"))
        self.assertIn('recall("grad_slices")),17)', _text(doc, "shadow"))
        self.assertIn("\\bord4.5", _text(doc, "base"))
        self.assertIn("\\bord6", _text(doc, "base_trans"))
        self.assertIn("\\bord3", _text(doc, "furigana_base"))
        self.assertIn("\\bord8", _text(doc, "intro"))
        self.assertIn('remember("intro_slices", 64)', next(
            e.text for e in doc.events if e.comment and "remember" in e.text))
        self.assertIn('"default_color", "&H6D41DD&"', next(
            e.text for e in doc.events if e.comment and "remember" in e.text))

    def test_second_and_fourth_color_overrides_are_written(self):
        p = tp.default_params()
        p["secondary_color"] = "&H102030&"
        p["main_base_shadow_color"] = "&HABCDEF&"
        p["main_shadow_shadow_color"] = "&HABCDEF&"
        doc = _doc()
        tp.apply_template_doc(doc, p, 1080)
        self.assertIn("\\2c&H102030&", _text(doc, "base"))
        self.assertIn("\\4c&HABCDEF&", _text(doc, "base"))
        self.assertIn("\\4c&HABCDEF&", _text(doc, "shadow"))  # 补上的 4c 槽

    def test_apply_is_idempotent(self):
        doc = _doc()
        tp.apply_template_doc(doc, {"main_shadow_bord": 16}, 1440)
        once = [e.text for e in doc.events]
        tp.apply_template_doc(doc, {"main_shadow_bord": 16}, 1440)
        self.assertEqual(once, [e.text for e in doc.events])

    def test_merge_injects_scaled_values_for_target_playres(self):
        project = {
            "id": "tpl-scale-test",
            "lyrics": {"pages": [{"name": "主词", "original": "あい"}]},
            "artifacts": {"align": {"pages": [{"name": "主词", "lines": [{
                "start": 1000, "end": 4000, "text": "あい",
                "units": [{"base": "あ", "furi": "", "dur": 1000},
                          {"base": "い", "furi": "", "dur": 2000}],
            }]}]}},
            "singers": [],
        }
        params = {"countdown": False, "sweep": False,
                  "translation": {"enabled": False, "auto": False}}
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(template, "_target_play_res",
                                  return_value=(1280, 720)), \
                mock.patch.object(projects, "PROJECTS", Path(tmp) / "projects"):
            doc, stats = template._merge(project, params, lambda _m: None)
        self.assertEqual(stats["play_res"], [1280, 720])
        shadow = _text(doc, "shadow")
        self.assertIn("\\bord7.333", shadow)
        self.assertIn("\\blur4", shadow)
        self.assertIn('recall("grad_slices")),12)', shadow)


class TemplateSettingsFallbackTests(unittest.TestCase):
    def test_old_settings_without_template_style_use_defaults(self):
        d = settings.load_template_defaults({"template_defaults": {"advance": 123}})
        self.assertEqual(d["advance"], 123)
        self.assertEqual(d["template_style"], tp.default_params())

    def test_partial_style_fills_missing_fields(self):
        d = settings.load_template_defaults({"template_defaults": {
            "template_style": {"main_shadow_bord": 20}}})
        self.assertEqual(d["template_style"]["main_shadow_bord"], 20)
        self.assertEqual(d["template_style"]["main_shadow_blur"], 6)
        self.assertEqual(d["template_style"]["main_shadow_fill_follow_singer"], True)

    def test_legacy_dynamic_flag_migrates_to_follow_singer(self):
        p = tp.normalize_params({"main_shadow_fill_dynamic": False,
                                 "intro_fill_dynamic": False})
        self.assertFalse(p["main_shadow_fill_follow_singer"])
        self.assertFalse(p["intro_fill_follow_singer"])
        self.assertTrue(p["main_shadow_outline_follow_singer"])

    def test_top_level_furigana_syncs_into_template_style(self):
        d = settings.load_template_defaults({"template_defaults": {
            "furigana_offset": -99}})
        self.assertEqual(d["furigana_offset"], -30)
        self.assertEqual(d["template_style"]["furigana_offset"], -30)

    def test_style_only_furigana_flows_to_legacy_top_level(self):
        d = settings.load_template_defaults({"template_defaults": {
            "template_style": {"furigana_offset": 7}}})
        self.assertEqual(d["furigana_offset"], 7)
        self.assertEqual(d["template_style"]["furigana_offset"], 7)

    def test_save_template_style_roundtrips_to_user_settings(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "settings.json"
            with mock.patch.object(settings, "SETTINGS_PATH", cfg):
                style = tp.default_params()
                style["main_shadow_bord"] = 20
                saved = settings.save_template_style(style)
                loaded = settings.load()
                self.assertEqual(saved["main_shadow_bord"], 20)
                self.assertEqual(loaded["template_defaults"]["template_style"]["main_shadow_bord"], 20)
                self.assertEqual(loaded["template_defaults"]["furigana_offset"], 18)
                self.assertTrue(cfg.is_file())


@unittest.skipUnless(template.toolchain_info().get("ok") and shutil.which("ffmpeg"),
                     "需要 aegisub-cli/automation 与 ffmpeg 才能跑真实预览")
class TemplatePreviewPipelineTests(unittest.TestCase):
    def test_real_1080p_preview_pipeline_returns_image(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = template_preview.render_preview(
                Path(tmp), tp.default_params(), show_translation=True,
                multi_singer=True)
            self.assertTrue(path.is_file())
            self.assertGreater(path.stat().st_size, 10000)
            head = path.read_bytes()[:3]
            self.assertIn(head, (b"\xff\xd8\xff", b"\x89PN"))
            from PIL import Image
            with Image.open(path) as image:
                self.assertEqual(image.size, (1280, 720))

    def test_preview_background_choices_render_expected_corner(self):
        from PIL import Image
        with tempfile.TemporaryDirectory() as tmp:
            for i, (name, hex_color) in enumerate(
                    template_preview.PREVIEW_BACKGROUNDS.items()):
                path = template_preview.render_preview(
                    Path(tmp) / f"bg{i}", tp.default_params(), background=name)
                with Image.open(path) as image:
                    pixel = image.convert("RGB").getpixel((3, 3))
                expected = tuple(bytes.fromhex(hex_color))
                self.assertLess(sum(abs(a - b) for a, b in zip(pixel, expected)), 18,
                                (name, pixel, expected))

    def test_sample_project_toggles_translation_and_singer_mode(self):
        a = template_preview.sample_project(show_translation=False,
                                            multi_singer=False)
        line = a["artifacts"]["align"]["pages"][0]["lines"][0]
        self.assertEqual(line["actor"], "星乃")
        self.assertEqual(a["lyrics"]["pages"][0]["translation"], "")
        expected_n = len(template_preview.parse_preview_units(
            template_preview.DEFAULT_PREVIEW_TEXTS["line1_main"]))
        self.assertEqual(len(line["units"]), expected_n)
        self.assertTrue(any(u.get("furi") for u in line["units"]))


class TemplatePreviewTextTests(unittest.TestCase):
    def test_preview_texts_override_main_translation_and_units(self):
        texts = {"line1_main": "テスト", "line1_translation": "测试",
                 "line2_main": "あいう", "line2_translation": "甲乙"}
        project = template_preview.sample_project(multi_singer=True,
                                                  preview_texts=texts)
        page = project["lyrics"]["pages"][0]
        self.assertEqual(page["original"], "テスト\nあいう")
        self.assertEqual(page["translation"], "测试\n甲乙")
        lines = project["artifacts"]["align"]["pages"][0]["lines"]
        self.assertEqual([line["text"] for line in lines], ["テスト", "あいう"])
        self.assertEqual([u["dur"] for u in lines[0]["units"]], [434, 433, 433])
        self.assertEqual(sum(u["dur"] for u in lines[1]["units"]), 8000)
        self.assertTrue(all(u.get("furi") == "" for u in lines[0]["units"]))

    def test_preview_multi_singer_translation_gets_inline_fx_tags(self):
        from core import alignment
        project = template_preview.sample_project(multi_singer=True)
        art = alignment.build(project)
        rows = template.karaoke_rows(art, template._translation_map(project, art))
        self.assertTrue(rows)
        for row in rows:
            self.assertEqual(len(row["translation_actors"]), len(row["translation"]))
            self.assertTrue(all(v == "星乃;月音" for v in row["translation_actors"]))
        converted, _ = template.interleave_rows(
            rows, template.effective_params({"countdown": False}))
        src = template._translation_source_from_rows(converted, 3)
        self.assertTrue(src)
        for event in src:
            self.assertIn("星乃;月音", event.text)

    def test_preview_background_values_are_clearly_distinct(self):
        bg = template_preview.PREVIEW_BACKGROUNDS
        self.assertEqual(bg["纯黑"], "000000")
        self.assertEqual(bg["深灰"], "4A4F57")
        self.assertEqual(bg["浅灰"], "E5E8EE")
        def rgb(name):
            return tuple(int(bg[name][i:i + 2], 16) for i in (0, 2, 4))
        self.assertGreater(sum(abs(a - b) for a, b in zip(rgb("深灰"), rgb("纯黑"))), 100)
        self.assertGreater(sum(abs(a - b) for a, b in zip(rgb("浅灰"), rgb("深灰"))), 100)


class TemplateAnimationTimelineTests(unittest.TestCase):
    @staticmethod
    def _unit_tags(text: str) -> list[tuple[int, str]]:
        # 只统计后面真正跟着歌词文本的 \k（允许紧跟 {\-歌手} 内联标签）；开头的预卷、结尾的 200ms 尾巴不算单元。
        return [(int(k), body) for k, body in
                re.findall(r"\{\\k(\d+)\}(?:\{\\-[^{}]*\})?([^{}]*)", text or "") if body]

    @staticmethod
    def _lines(built: dict) -> list[dict]:
        return built["project"]["artifacts"]["align"]["pages"][0]["lines"]

    def test_parse_preview_units_supports_custom_furigana_syntax(self):
        units = template_preview.parse_preview_units("{止|や}んだ{蝉|せみ}")
        self.assertEqual(units, [("止", "や"), ("ん", ""), ("だ", ""), ("蝉", "せ"), ("#", "み")])
        built = template_preview.build_animation_timeline(
            tp.default_params(),
            preview_texts={"line1_main": "{桜|さくら}が咲く",
                           "line2_main": "{星|ほし}の{夜|よる}"})
        self.assertIn("桜|さ", built["main_events"][0].text)
        self.assertIn("#|く", built["main_events"][0].text)
        self.assertIn("星|ほ", built["main_events"][1].text)
        self.assertIn("夜|よ", built["main_events"][1].text)

    def test_single_mode_timeline_in_unified_demo_api(self):
        built = template_preview.build_animation_timeline(
            tp.default_params(), mode="single")
        self.assertEqual(built["mode"], "single")
        self.assertEqual([e.style for e in built["main_events"]], ["K1", "K1"])
        self.assertEqual(built["main_events"][1].start, built["main_events"][0].end)

    def test_six_source_lines_are_contiguous_and_units_use_ms(self):
        built = template_preview.build_animation_timeline(tp.default_params())
        lines = self._lines(built)
        l1 = template_preview.DEFAULT_PREVIEW_TEXTS["line1_main"]
        l2 = template_preview.DEFAULT_PREVIEW_TEXTS["line2_main"]
        n1 = len(template_preview.parse_preview_units(l1))
        n2 = len(template_preview.parse_preview_units(l2))
        self.assertEqual(len(lines), 6)
        self.assertEqual([line["text"] for line in lines], [l1, l2] * 3)
        self.assertEqual(lines[0]["start"], 600)
        for i, line in enumerate(lines):
            self.assertEqual(sum(u["dur"] for u in line["units"]),
                             line["end"] - line["start"])
            self.assertEqual(len(line["units"]), n1 if i % 2 == 0 else n2)
        for i in range(5):
            self.assertEqual(lines[i + 1]["start"], lines[i]["end"])
        # 稳态单周期截取 [starts[2], starts[4]]，无片头冷启动或片尾空档。
        period_ms = lines[4]["start"] - lines[2]["start"]
        self.assertEqual(built["advance_ms"], 600)
        self.assertEqual(built["loop_start_ms"], lines[2]["start"])
        self.assertEqual(built["loop_end_ms"], lines[4]["start"])
        self.assertGreater(built["start_frame"], 0)
        self.assertLessEqual(abs(built["duration_ms"] - period_ms), 40)
        self.assertEqual(built["fps"], 30)
        self.assertEqual((built["width"], built["height"]), (1920, 1080))
        self.assertTrue(built["params"]["sweep"])

    def test_interleave_preloads_next_line_without_sweep_overlap(self):
        built = template_preview.build_animation_timeline(tp.default_params())
        main = built["main_events"]
        phases = built["phases"]
        self.assertEqual([e.style for e in main], ["K1", "K2"] * 3)
        # 六句逐字扫色窗口严格首尾相接，无任何 40% 重叠。
        for i in range(1, 6):
            self.assertEqual(phases[i]["sweep_start"], phases[i - 1]["sweep_end"])
        # K2 第 1 句在 K1 第 1 句扫色时已作为未唱 base 提前淡入等待。
        self.assertEqual(main[1].start, phases[0]["sweep_start"])
        self.assertLess(main[1].start, phases[0]["sweep_end"])
        # K1 第 1 句事件结束的同一刻，第 3 句 K1 刷新出现；此时 K2 正在扫色。
        self.assertEqual(main[2].start, main[0].end)
        self.assertGreater(main[2].start, phases[0]["sweep_end"])
        self.assertLess(main[2].start, phases[1]["sweep_end"])
        self.assertLess(main[2].start, main[1].end)
        # K2 第 1 句结束后，第 4 句 K2 在新 K1 扫色期间提前出现。
        self.assertEqual(main[3].start, main[1].end)
        self.assertGreater(main[3].start, phases[1]["sweep_end"])
        self.assertLess(main[3].start, phases[2]["sweep_end"])
        self.assertLess(main[3].start, main[2].end)
        # 首尾循环边界相位一致：均有 K1 正在起唱，且上一句 K2 处于延长淡出中。
        for boundary, k1_idx, prev_k2_idx in (
            (built["loop_start_ms"], 2, 1),
            (built["loop_end_ms"], 4, 3),
        ):
            self.assertEqual(phases[k1_idx]["sweep_start"], boundary)
            self.assertLess(main[k1_idx].start, boundary)
            self.assertGreater(main[prev_k2_idx].end, boundary)
        self.assertEqual(main[0].start, 0)
        self.assertEqual(phases[0]["sweep_start"], built["advance_ms"])

    def test_uniform_karaoke_tags_cover_each_line_and_furigana(self):
        built = template_preview.build_animation_timeline(tp.default_params())
        main = built["main_events"]
        p1 = [f"{b}|{f}" if f else b for b, f in template_preview.parse_preview_units(
            template_preview.DEFAULT_PREVIEW_TEXTS["line1_main"])]
        p2 = [f"{b}|{f}" if f else b for b, f in template_preview.parse_preview_units(
            template_preview.DEFAULT_PREVIEW_TEXTS["line2_main"])]
        expected = [p1, p2] * 3
        for event, bodies, phase in zip(main, expected, built["phases"]):
            tags = self._unit_tags(event.text)
            self.assertEqual([k for k, _ in tags], [built["k_cs"]] * len(bodies))
            self.assertEqual([body.replace("|!", "|") for _, body in tags], bodies)
            # 每个字的实际 \k 时长（k_cs 为厘秒）之和严格等于该行扫色窗口。
            self.assertEqual(sum(k * 10 for k, _ in tags),
                             phase["sweep_end"] - phase["sweep_start"])
            lead_cs = int(re.match(r"\{\\k(\d+)\}", event.text).group(1))
            self.assertEqual(event.start + lead_cs * 10, phase["sweep_start"])
        self.assertGreaterEqual(built["k_cs"], 3)
        # 公开 units[].dur 是毫秒；送入 karaoke_rows 的副本换回厘秒。
        for line, kline in zip(self._lines(built),
                               built["render_project"]["artifacts"]["align"]
                                   ["pages"][0]["lines"]):
            self.assertEqual([u["dur"] for u in kline["units"]],
                             [u["dur"] // 10 for u in line["units"]])

    def test_translation_rows_sync_with_main_and_keep_multi_singer_tags(self):
        built = template_preview.build_animation_timeline(tp.default_params())
        main = built["main_events"]
        trans = built["translation_events"]
        self.assertEqual([e.style for e in trans], ["K1翻译", "K2翻译"] * 3)
        for main_ev, trans_ev in zip(main, trans):
            self.assertEqual((trans_ev.start, trans_ev.end),
                             (main_ev.start, main_ev.end))
            self.assertIn("星乃;月音", trans_ev.text)
        for main_ev in main:
            self.assertIn("星乃;月音", main_ev.text)
        counts = [len(re.findall(r"\{\\k3\}", ev.text)) for ev in trans]
        self.assertEqual(counts,
                         [len(template_preview.DEFAULT_PREVIEW_TEXTS[k])
                          for k in ("line1_translation", "line2_translation") * 3])

    def test_translation_and_multi_singer_toggles(self):
        built = template_preview.build_animation_timeline(
            tp.default_params(), show_translation=False, multi_singer=False)
        self.assertEqual(built["translation_events"], [])
        self.assertEqual([e.style for e in built["main_events"]],
                         ["K1", "K2"] * 3)
        self.assertIn(r"{\-星乃}", built["main_events"][0].text)
        self.assertNotIn("月音", built["main_events"][0].text)
        self.assertFalse(any(e.style.endswith("翻译") for e in built["events"]))
        period_ms = built["loop_end_ms"] - built["loop_start_ms"]
        self.assertLessEqual(abs(built["duration_ms"] - period_ms), 40)

    def test_animation_params_sync_current_style_and_furigana(self):
        style = tp.default_params()
        style["furigana_offset"] = -20
        style["fade_in_ms"] = 310
        params = template_preview.animation_params(style)
        self.assertEqual(params["furigana_offset"], -20)
        self.assertEqual(params["template_style"]["furigana_offset"], -20)
        self.assertEqual(params["template_style"]["fade_in_ms"], 310)
        self.assertEqual(params["play_res"], [1920, 1080])

    def test_custom_texts_are_split_into_equal_karaoke_units(self):
        texts = {"line1_main": "テスト", "line1_translation": "测试",
                 "line2_main": "あいうえお", "line2_translation": "甲乙"}
        built = template_preview.build_animation_timeline(
            tp.default_params(), preview_texts=texts)
        tags = [self._unit_tags(ev.text) for ev in built["main_events"]]
        self.assertEqual([len(t) for t in tags], [3, 5] * 3)
        self.assertEqual({k for t in tags for k, _ in t}, {built["k_cs"]})
        self.assertEqual([body for _, body in tags[1]], list("あいうえお"))
        self.assertEqual([body for _, body in tags[3]], list("あいうえお"))
        for line in self._lines(built):
            self.assertEqual(sum(u["dur"] for u in line["units"]),
                             line["end"] - line["start"])
        short = template_preview.build_animation_timeline(
            tp.default_params(),
            preview_texts={"line1_main": "あ", "line2_main": "い"})
        short_period = short["loop_end_ms"] - short["loop_start_ms"]
        self.assertLessEqual(abs(short["duration_ms"] - short_period), 40)

    def test_animation_filter_renders_1080p_ass_at_960x540_30fps(self):
        vf = template_preview._animation_filter(
            "main.ass", 30, 60, source_width=1920, source_height=1080,
            width=960, height=540, fps=30)
        self.assertIn("trim=start=1.000000:end=3.000000,", vf)
        self.assertIn("subtitles=main.ass:original_size=1920x1080", vf)
        self.assertIn("fps=30", vf)
        self.assertIn("scale=960:540", vf)
        vf_native = template_preview._animation_filter(
            "main.ass", 30, 60, source_width=1920, source_height=1080,
            width=1920, height=1080, fps=30)
        self.assertNotIn("scale=", vf_native)





@unittest.skipUnless(template.toolchain_info().get("ok") and shutil.which("ffmpeg"),
                     "需要 aegisub-cli/automation 与 ffmpeg 才能跑动态预览")
class TemplateAnimationRenderTests(unittest.TestCase):
    def test_real_animation_pipeline_uses_custom_params_and_makes_loopable_mp4(self):
        style = tp.default_params()
        style.update({"fade_in_ms": 310, "fade_out_ms": 420,
                      "sweep_ms": 460, "hold_ms": 280,
                      "main_shadow_bord": 20.0, "main_base_bord": 7.0,
                      "main_shadow_blur": 9.0, "furigana_offset": -20})
        with tempfile.TemporaryDirectory() as tmp:
            result = template_preview.render_animation(
                Path(tmp), style, encoder="cpu", show_translation=True,
                multi_singer=True)
            video = Path(result["video"])
            self.assertTrue(video.is_file())
            self.assertGreater(video.stat().st_size, 10000)
            self.assertEqual((result["width"], result["height"], result["fps"]),
                             (1920, 1080, 30))
            self.assertEqual(result["frames"],
                             int(round(result["duration_ms"] * 30 / 1000.0)))
            period_ms = result["loop_end_ms"] - result["loop_start_ms"]
            self.assertGreater(result["start_frame"], 0)
            self.assertLessEqual(abs(result["duration_ms"] - period_ms), 40)
            merged = assfile.load(Path(tmp) / "merged.ass")
            source = "\n".join(e.text for e in merged.events if e.comment)
            self.assertIn(r"\fad(310,420)", source)
            self.assertIn("sweep_char(line, $center, 460, 280)", source)
            self.assertIn(r"\bord20", source)
            self.assertIn(r"\bord7", source)
            self.assertIn('remember("furigana_offset", -20)', source)
            main = assfile.load(Path(tmp) / "main.ass")
            in_use = [e for e in main.events if not e.comment]
            self.assertTrue(in_use)
            self.assertTrue(any(e.style == "K1" for e in in_use))
            self.assertTrue(any(e.style == "K2" for e in in_use))
            # 实际 apply_project 的 6 条源行就是预览时间轴的 K1→K2→K1→K2→K1→K2，
            # 说明渲染走的样式绑定、advance 与单位换算和测试用的纯时间轴一致。
            built = template_preview.build_animation_timeline(
                style, show_translation=True, multi_singer=True)
            merged_main = [e for e in merged.events
                           if not e.comment and e.style in ("K1", "K2")]
            self.assertEqual(
                [(e.style, e.start, e.end, e.text) for e in merged_main],
                [(e.style, e.start, e.end, e.text)
                 for e in built["main_events"]],
            )
            trans_styles = ("K1翻译", "K2翻译")
            self.assertEqual(
                len([e for e in merged.events
                     if not e.comment and e.style in trans_styles]), 6)
            self.assertFalse(any(not e.comment and e.effect.lower().startswith("template")
                                 for e in main.events))
            ffprobe = shutil.which("ffprobe")
            if ffprobe:
                out = subprocess.check_output([
                    ffprobe, "-v", "error", "-select_streams", "v:0",
                    "-show_entries", "stream=width,height,avg_frame_rate,nb_frames",
                    "-of", "csv=p=0", str(video)], text=True).strip()
                self.assertEqual(out, f"1920,1080,30/1,{result['frames']}")


class PreviewLoopFallbackTests(unittest.TestCase):
    def _make_canvas(self):
        from unittest.mock import patch
        from PySide6.QtWidgets import QApplication
        from PySide6.QtMultimedia import QMediaPlayer
        from ui.template_style_dialog import _PreviewCanvas

        app = QApplication.instance() or QApplication([])
        canvas = _PreviewCanvas()
        calls = []

        class FakePlayer:
            def __init__(self):
                self._status = QMediaPlayer.MediaStatus.EndOfMedia

            def mediaStatus(self):
                return self._status

            def setPosition(self, pos):
                calls.append(("pos", pos))

            def play(self):
                calls.append(("play",))

            def pause(self):
                calls.append(("pause",))

            def stop(self):
                calls.append(("stop",))

            def setSource(self, url):
                calls.append(("src", url.toString()))

        canvas._player = FakePlayer()
        canvas._video_path = "dummy.mp4"
        return app, canvas, calls, QMediaPlayer

    def test_end_of_media_restarts_loop_from_zero(self):
        from unittest.mock import patch
        _app, canvas, calls, QMediaPlayer = self._make_canvas()
        try:
            with patch("ui.style_creator.QTimer.singleShot",
                       side_effect=lambda _ms, fn: fn()):
                canvas._on_media_status_changed(QMediaPlayer.MediaStatus.EndOfMedia)
            self.assertEqual(calls, [("pos", 0), ("play",)])
        finally:
            canvas._player = None
            canvas.deleteLater()

    def test_stopped_state_at_end_of_media_restarts_loop(self):
        from unittest.mock import patch
        _app, canvas, calls, QMediaPlayer = self._make_canvas()
        try:
            with patch("ui.style_creator.QTimer.singleShot",
                       side_effect=lambda _ms, fn: fn()):
                canvas._on_playback_state_changed(
                    QMediaPlayer.PlaybackState.StoppedState)
            self.assertEqual(calls, [("pos", 0), ("play",)])
        finally:
            canvas._player = None
            canvas.deleteLater()

    def test_manual_pause_prevents_loop_restart(self):
        from unittest.mock import patch
        _app, canvas, calls, QMediaPlayer = self._make_canvas()
        try:
            canvas.stop_playback()
            calls.clear()
            with patch("ui.style_creator.QTimer.singleShot",
                       side_effect=lambda _ms, fn: fn()):
                canvas._on_media_status_changed(QMediaPlayer.MediaStatus.EndOfMedia)
                canvas._on_playback_state_changed(
                    QMediaPlayer.PlaybackState.StoppedState)
            self.assertEqual(calls, [])
            canvas.resume_playback()
            calls.clear()
            with patch("ui.style_creator.QTimer.singleShot",
                       side_effect=lambda _ms, fn: fn()):
                canvas._on_media_status_changed(QMediaPlayer.MediaStatus.EndOfMedia)
            self.assertEqual(calls, [("pos", 0), ("play",)])
        finally:
            canvas._player = None
            canvas.deleteLater()

    def test_clear_video_resets_pause_and_pending_flags(self):
        _app, canvas, _calls, _QMediaPlayer = self._make_canvas()
        try:
            canvas.stop_playback()
            canvas._loop_restart_pending = True
            canvas.clear_video()
            self.assertFalse(canvas._user_paused)
            self.assertFalse(canvas._loop_restart_pending)
        finally:
            canvas._player = None
            canvas.deleteLater()


if __name__ == "__main__":
    unittest.main()
