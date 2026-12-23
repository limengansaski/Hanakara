"""纯 Python 核心模块回归测试（无 Qt 依赖，可在任意平台直接运行）。"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import unittest
from array import array
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core import alignment, assfile, audio, preview, projects, reading, render, settings, singers, styles, template, timing  # noqa: E402


class AlignmentTests(unittest.TestCase):
    def test_scale_durations_preserves_k0_and_exact_sum(self) -> None:
        units = [
            {"base": "", "furi": "", "marker": "#|", "dur": 0},
            {"base": "漢", "furi": "かん", "dur": 40},
            {"base": "#", "furi": "じ", "dur": 60},
            {"base": "", "furi": "", "marker": "", "dur": 0},
        ]
        alignment.scale_durations(units, 55)
        self.assertEqual(units[0]["dur"], 0)
        self.assertEqual(units[3]["dur"], 0)
        self.assertEqual(sum(u["dur"] for u in units), 55)
        self.assertGreater(units[1]["dur"], 0)
        self.assertGreater(units[2]["dur"], 0)

    def test_scale_durations_short_line_not_stretched(self) -> None:
        units = [{"base": "a", "furi": "", "dur": 5},
                 {"base": "b", "furi": "", "dur": 5},
                 {"base": "c", "furi": "", "dur": 5},
                 {"base": "d", "furi": "", "dur": 5}]
        alignment.scale_durations(units, 2)
        self.assertEqual(sum(u["dur"] for u in units), 2)
        self.assertTrue(all(u["dur"] >= 0 for u in units))

    def test_scale_durations_all_zero_input(self) -> None:
        units = [
            {"base": "", "furi": "", "marker": "#|", "dur": 0},
            {"base": "あ", "furi": "", "dur": 0},
            {"base": "い", "furi": "", "dur": 0},
        ]
        alignment.scale_durations(units, 30)
        self.assertEqual(units[0]["dur"], 0)
        self.assertEqual(units[1]["dur"] + units[2]["dur"], 30)

    def test_normalize_preserves_marker_and_extra_fields(self) -> None:
        artifact = {
            "created": 123.0,
            "pages": [{
                "name": "主词",
                "lines": [{
                    "text": "{漢|かん}あ",
                    "start": 100,
                    "end": 1100,
                    "actor": "SingerA",
                    "translation_actors": ["SingerA", "SingerB"],
                    "units": [
                        {"base": "", "furi": "", "marker": "#|", "dur": 0},
                        {"base": "漢", "furi": "かん", "dur": 50,
                         "actor": "SingerA", "issue": "short_unit", "confidence": 0.4},
                        {"base": "あ", "furi": "", "dur": 50},
                    ],
                }],
            }],
        }
        norm = alignment.normalize(artifact)
        self.assertIsNotNone(norm)
        u0, u1, _u2 = norm["pages"][0]["lines"][0]["units"]
        self.assertEqual(u0["marker"], "#|")
        self.assertEqual(u1["actor"], "SingerA")
        self.assertEqual(u1["issue"], "short_unit")
        self.assertAlmostEqual(u1["confidence"], 0.4)
        self.assertEqual(norm["pages"][0]["lines"][0]["actor"], "SingerA")
        self.assertEqual(
            norm["pages"][0]["lines"][0]["translation_actors"],
            ["SingerA", "SingerB"],
        )

    def test_reset_page_defaults_idempotent(self) -> None:
        project = {
            "id": "p1",
            "lyrics": {"pages": [{"name": "主词", "original": "あいう\nかきく"}]},
            "artifacts": {},
        }
        changed_first = alignment.reset_page_defaults(project, 0, start=0, end=5000)
        self.assertFalse(changed_first)  # build() 已生成 0-5000 默认时间
        project["artifacts"]["align"] = alignment.build(project)
        # 改成非默认后再重置
        project["artifacts"]["align"]["pages"][0]["lines"][0]["start"] = 1000
        project["artifacts"]["align"]["pages"][0]["lines"][0]["end"] = 3000
        self.assertTrue(alignment.reset_page_defaults(project, 0, start=0, end=5000))
        self.assertFalse(alignment.reset_page_defaults(project, 0, start=0, end=5000))

    def test_parse_karaoke_text_variants(self) -> None:
        text = r"{\-Alice\kf25}綺麗|き{\ko15}#|れ{\K10}い{\-Bob}{\k20}だよ"
        units = alignment.parse_karaoke_text(text)
        self.assertIsNotNone(units)
        self.assertEqual(len(units), 4)
        self.assertEqual(units[0], {"base": "綺麗", "furi": "き", "dur": 25, "actor": "Alice"})
        self.assertEqual(units[1], {"base": "#", "furi": "れ", "dur": 15})
        self.assertEqual(units[2], {"base": "い", "furi": "", "dur": 10})
        self.assertEqual(units[3], {"base": "だよ", "furi": "", "dur": 20, "actor": "Bob"})

        marker_units = alignment.parse_karaoke_text(r"{\k0}#|{\k10}あ")
        self.assertEqual(marker_units[0]["marker"], "#|")


class AssfileTests(unittest.TestCase):
    def test_parse_karaoke_uppercase_K(self) -> None:
        syls = assfile.parse_karaoke(r"{\K25}き{\kf15}み")
        self.assertEqual([s["dur"] for s in syls], [25, 15])
        self.assertEqual([s["base"] for s in syls], ["き", "み"])

    def test_save_sanitizes_comma_in_style_name(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "test.ass"
            doc = assfile.AssFile()
            vals = {k: "0" for k in assfile.STYLE_FIELDS}
            vals["Name"] = "Bad,Name"
            vals["Fontname"] = "Font,A"
            doc.styles = [assfile.Style(vals)]
            assfile.save(doc, path)
            reloaded = assfile.load(path)
            self.assertEqual(len(reloaded.styles), 1)
            self.assertNotIn(",", reloaded.styles[0].name)


class AudioPyramidTests(unittest.TestCase):
    def test_concurrent_pyramid_save_and_load(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            media = root / "song.wav"
            media.write_bytes(b"RIFF0000")
            work = root / "work"
            work.mkdir()
            samples = array("h", [((i * 137) % 20000) - 10000 for i in range(4096)])
            levels = audio.build_pyramid(samples, blocks=(256, 2048))
            self.assertEqual(len(levels), 2)

            errors: list[Exception] = []
            with mock.patch("core.projects.workdir", return_value=work):
                def worker():
                    try:
                        for _ in range(10):
                            audio.save_pyramid({"id": "t"}, media, levels)
                            loaded = audio.load_pyramid({"id": "t"}, media)
                            assert loaded is not None
                            assert len(loaded) == 2
                    except Exception as exc:  # noqa: BLE001
                        errors.append(exc)

                threads = [threading.Thread(target=worker) for _ in range(4)]
                for t in threads:
                    t.start()
                for t in threads:
                    t.join()
            self.assertEqual(errors, [])


class TrackBindingAndTemplateTests(unittest.TestCase):
    def test_resolve_track_binding_defaults_and_custom(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "settings.json"
            with mock.patch.object(settings, "SETTINGS_PATH", cfg):
                main_rule = settings.resolve_track_binding("主词", 0)
                self.assertEqual(main_rule["mode"], "dual")
                self.assertEqual(main_rule["styles"], ["K1", "K2"])
                self.assertEqual(main_rule["trans_styles"], ["K1翻译", "K2翻译"])
                self.assertTrue(main_rule["countdown"])

                harmony_rule = settings.resolve_track_binding("和声", 1)
                self.assertEqual(harmony_rule["styles"], ["K1", "K2"])
                self.assertEqual(harmony_rule["trans_styles"], ["K1翻译", "K2翻译"])
                self.assertFalse(harmony_rule["countdown"])

                duet_rule = settings.resolve_track_binding("对唱", 2)
                self.assertEqual(duet_rule["styles"], ["K1", "K2"])

                fuzzy = settings.resolve_track_binding("副歌和声", 3)
                self.assertEqual(fuzzy["rule_key"], "__default__")
                self.assertEqual(fuzzy["styles"], ["K1", "K2"])

                fallback = settings.resolve_track_binding("念白", 4)
                self.assertEqual(fallback["rule_key"], "__default__")
                self.assertEqual(fallback["styles"], ["K1", "K2"])

                data = settings.load()
                data["track_bindings"]["念白"] = {
                    "mode": "single",
                    "styles": ["和声"],
                    "trans_styles": [""],
                    "countdown": False,
                }
                settings.save(data)
                custom = settings.resolve_track_binding("念白", 4)
                self.assertEqual(custom["mode"], "single")
                self.assertEqual(custom["styles"], ["和声"])
                self.assertEqual(custom["trans_styles"], ["和声翻译"])

    def test_interleave_single_layer_and_multi_page_rows(self) -> None:
        single_rows = [
            {"start": 2000, "end": 4000, "text": r"{\k100}あ{\k100}い"},
            {"start": 4500, "end": 6000, "text": r"{\k150}う"},
            {"start": 12000, "end": 13500, "text": r"{\k150}え"},
        ]
        conv, intros = timing.interleave(
            single_rows, ["和声"], advance=1000, extend=800, sep=3000,
            countdown=True, countdown_text="●●●", countdown_style="Intro")
        self.assertEqual([r["style"] for r in conv], ["和声", "和声", "和声"])
        self.assertEqual(len(intros), 2)
        self.assertLessEqual(conv[0]["end"], conv[1]["start"])
        self.assertLessEqual(conv[1]["end"], conv[2]["start"])

        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "settings.json"
            with mock.patch.object(settings, "SETTINGS_PATH", cfg):
                rows = [
                    {"start": 2000, "end": 4000, "text": "m1", "page_index": 0, "page_name": "主词"},
                    {"start": 4200, "end": 6000, "text": "m2", "page_index": 0, "page_name": "主词"},
                    {"start": 2100, "end": 3900, "text": "h1", "page_index": 1, "page_name": "和声"},
                    {"start": 4100, "end": 5800, "text": "h2", "page_index": 1, "page_name": "和声"},
                ]
                merged, page_intros = template.interleave_rows(
                    rows, {"advance": 1000, "extend": 800, "sep": 4000,
                           "countdown": True, "countdown_text": "●●●"},
                    bindings=settings.DEFAULT_TRACK_BINDINGS)
                main_ev = [e for e in merged if e["page_index"] == 0]
                harm_ev = [e for e in merged if e["page_index"] == 1]
                self.assertEqual([e["style"] for e in main_ev], ["K1", "K2"])
                self.assertEqual([e["trans_style"] for e in main_ev], ["K1翻译", "K2翻译"])
                self.assertEqual([e["style"] for e in harm_ev], ["K1", "K2"])
                self.assertEqual([e["trans_style"] for e in harm_ev], ["K1翻译", "K2翻译"])
                # 默认只有主词生成 Intro 倒计时，和声不重复生成
                self.assertEqual(len(page_intros), 1)

                # 解耦样式组与工程级未绑定非空页检查
                proj = {
                    "lyrics": {"pages": [
                        {"name": "主词", "original": "m1"},
                        {"name": "和声", "original": "h1"},
                        {"name": "空页", "original": "   "},
                    ]},
                }
                self.assertEqual(template.unbound_nonempty_pages(proj), ["和声"])
                proj["page_style_groups"] = {"和声": "主词"}
                self.assertEqual(template.unbound_nonempty_pages(proj), [])

    def test_ensure_template_style_hooks_registers_custom_styles(self) -> None:
        doc = assfile.load(template.builtin_template())
        # 内置模板彻底去硬编码：style_table / color_table 为空，无 trans_style_table / fxgroup.trans
        raw_comments = "\n".join(ev.text for ev in doc.events if ev.comment)
        self.assertIn('remember("style_table", {})', raw_comments)
        self.assertIn('remember("color_table", {})', raw_comments)
        self.assertNotIn("trans_style_table", raw_comments)
        self.assertNotIn("fxgroup.trans", raw_comments)

        added = template._ensure_template_style_hooks(
            doc, {"K5", "副歌", "My-Style 1"}, {"K5翻译", "副歌翻译"})
        self.assertIn("K5", added)
        self.assertIn("K5翻译", added)
        self.assertIn("My-Style 1", added)
        comments = "\n".join(ev.text for ev in doc.events if ev.comment)
        self.assertIn('["K5"]=true', comments)
        self.assertIn('["副歌"]=true', comments)
        self.assertIn('["My-Style 1"]=true', comments)
        self.assertIn('["K5翻译"]=true', comments)
        self.assertIn('["副歌翻译"]=true', comments)
        self.assertIn('fxgroup.trans=(recall("trans_style_table")[line.styleref.name]==true);', comments)
        self.assertIn("not fxgroup.trans", comments)

        # 特殊字符演唱者与按需最小现场组合
        with tempfile.TemporaryDirectory() as tmp:
            from core import storage, styles as style_lib
            singers_cfg = Path(tmp) / "singers.json"
            lib_dir = Path(tmp) / "style_libraries"
            legacy_styles = Path(tmp) / "style_library.json"
            settings_cfg = Path(tmp) / "settings.json"
            singers_cfg.write_text(json.dumps({"singers": [
                {"name": "Mori Calliope", "aliases": [], "primary": "&H00400DC9&"},
                {"name": "22/7", "aliases": ["A-B・C"], "primary": "&H00112233&"},
                {"name": "未出场歌手", "aliases": [], "primary": "&H00ABCDEF&"},
            ]}, ensure_ascii=False), encoding="utf-8")
            settings_cfg.write_text("{}", encoding="utf-8")
            with mock.patch.object(singers, "SINGERS_PATH", singers_cfg), \
                    mock.patch.object(style_lib, "LIBRARY_DIR", lib_dir), \
                    mock.patch.object(style_lib, "LEGACY_PATH", legacy_styles), \
                    mock.patch.object(settings, "SETTINGS_PATH", settings_cfg), \
                    mock.patch.object(storage, "DATA", Path(tmp)), \
                    mock.patch.object(projects, "PROJECTS", Path(tmp) / "projects"):
                proj = {
                    "id": "jit1",
                    "singers": [
                        {"name": "Mori Calliope", "aliases": [], "primary": "&H00400DC9&"},
                        {"name": "22/7", "aliases": ["A-B・C"], "primary": "&H00112233&"},
                    ],
                    "lyrics": {"pages": [{"name": "主词", "original": "あい", "translation": "啊"}]},
                    "artifacts": {
                        "align": {
                            "pages": [{
                                "name": "主词",
                                "lines": [{
                                    "start": 1000, "end": 4000, "actor": "Mori Calliope",
                                    "translation": "啊",
                                    "units": [
                                        {"base": "あ", "furi": "", "dur": 100, "actor": "Mori Calliope"},
                                        {"base": "い", "furi": "", "dur": 200, "actor": "22/7"},
                                    ],
                                }],
                            }],
                        },
                    },
                }
                merged_doc, _stats = template._merge(
                    proj,
                    {
                        "countdown": False,
                        "sweep": False,
                        "translation": {"enabled": False, "auto": False},
                    },
                    lambda _m: None,
                )
                merged_comments = "\n".join(ev.text for ev in merged_doc.events if ev.comment)
                self.assertIn('["Mori Calliope"]="&H400DC9&"', merged_comments)
                self.assertIn('["22/7"]="&H112233&"', merged_comments)
                self.assertNotIn("未出场歌手", merged_comments)
                # 关闭翻译时，主词自动切到无翻译样式 K1无翻译，不含未用到的 K2/K3/标题/进度
                self.assertIn('remember("style_table", {["K1无翻译"]=true})', merged_comments)
                # 未开启倒计时/翻译/播放器/入场渐变时，连同辅助函数与 fxgroup 判断一并裁剪
                self.assertNotIn("trans_style_table", merged_comments)
                self.assertNotIn("fxgroup.trans", merged_comments)
                self.assertNotIn("function sweep_char(", merged_comments)
                self.assertNotIn("function wipe_tag(", merged_comments)
                self.assertNotIn("function prog_tag(", merged_comments)
                effects = {ev.effect for ev in merged_doc.events if ev.comment}
                names = {ev.name for ev in merged_doc.events if ev.comment}
                self.assertFalse(any("fxgroup intro" in e for e in effects))
                self.assertFalse(any("fxgroup trans" in e for e in effects))
                self.assertFalse(any("fxgroup progress" in e for e in effects))
                self.assertNotIn("sweep", names)
                self.assertNotIn("sweep_furigana", names)
                style_names = {st.name for st in merged_doc.styles}
                self.assertIn("K1无翻译", style_names)
                self.assertNotIn("K3", style_names)
                self.assertNotIn("标题", style_names)

                # 开启翻译 + 入场渐变时，动态注入 trans_style_table / fxgroup.trans 并保留 sweep
                trans_doc, _ = template._merge(
                    proj,
                    {
                        "countdown": False,
                        "sweep": True,
                        "translation": {"enabled": True, "auto": True, "speed": 3},
                    },
                    lambda _m: None,
                )
                trans_comments = "\n".join(ev.text for ev in trans_doc.events if ev.comment)
                self.assertIn('remember("trans_style_table", {["K1翻译"]=true})', trans_comments)
                self.assertIn("fxgroup.trans=", trans_comments)
                self.assertIn("not fxgroup.trans", trans_comments)
                self.assertIn("function sweep_char(", trans_comments)
                trans_names = {ev.name for ev in trans_doc.events if ev.comment}
                self.assertIn("shadow_trans", trans_names)
                self.assertIn("base_trans", trans_names)
                self.assertIn("sweep", trans_names)

                # 音乐播放器事件跟随素材总时长，而不是只到最晚字幕
                with mock.patch.object(template, "_project_media_end_ms", return_value=9000):
                    player_doc, _ = template._merge(
                        proj,
                        {
                            "countdown": False,
                            "sweep": False,
                            "translation": {"enabled": False, "auto": False},
                            "extras": {
                                "music_player": {
                                    "enabled": True,
                                    "title": "T",
                                    "artist": "A",
                                    "album": "Al",
                                    "progress": "————————————",
                                },
                            },
                        },
                        lambda _m: None,
                    )
                player_events = {
                    ev.style: ev for ev in player_doc.events
                    if not ev.comment and ev.style in ("标题", "歌手", "专辑", "进度")
                }
                self.assertEqual(set(player_events), {"标题", "歌手", "专辑", "进度"})
                self.assertEqual(player_events["标题"].end, 9000)
                self.assertEqual(player_events["进度"].end, 9000)

    def test_style_category_classification(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "settings.json"
            with mock.patch.object(settings, "SETTINGS_PATH", cfg):
                self.assertEqual(styles.classify_style("K1"), "主歌词")
                self.assertEqual(styles.classify_style("K2"), "主歌词")
                self.assertEqual(styles.classify_style("K3"), "和声 / 对唱")
                self.assertEqual(styles.classify_style("和声"), "和声 / 对唱")
                self.assertEqual(styles.classify_style("K1翻译"), "翻译")
                self.assertEqual(styles.classify_style("K3翻译"), "翻译")
                self.assertEqual(styles.classify_style("Default"), "信息 / 辅助")
                self.assertEqual(styles.classify_style("Intro"), "信息 / 辅助")
                self.assertEqual(styles.classify_style("演唱者"), "信息 / 辅助")

    def test_functional_style_isolation_and_mirrored_style_builder(self) -> None:
        for fname in ("Default", "Intro", "演唱者", "标题", "歌手", "专辑", "进度"):
            self.assertTrue(styles.is_functional_style(fname))
        self.assertFalse(styles.is_functional_style("K1"))
        self.assertFalse(styles.is_functional_style("K1翻译"))

        self.assertEqual(styles.mirror_alignment(7), 9)
        self.assertEqual(styles.mirror_alignment(9), 7)
        self.assertEqual(styles.mirror_alignment(8), 8)
        self.assertEqual(styles.resolve_horizontal_margins(7, 340, 30), (340, 30))
        self.assertEqual(styles.resolve_horizontal_margins(9, 340, 30), (30, 340))
        self.assertEqual(styles.resolve_horizontal_margins(8, 340, 30), (30, 30))

        # 默认无翻译：生成 2 个样式（1+3 镜像对调）
        built_no_trans = styles.build_style_group(
            mode="pair",
            name1="K5",
            name2="K6",
            near_margin=340,
            far_margin=30,
            margin_v1_no_trans=190,
            margin_v2_no_trans=40,
        )
        self.assertEqual([s["Name"] for s in built_no_trans], ["K5", "K6"])
        self.assertEqual(built_no_trans[0]["Alignment"], "1")
        self.assertEqual((built_no_trans[0]["MarginL"], built_no_trans[0]["MarginR"]), ("340", "30"))
        self.assertEqual(built_no_trans[1]["Alignment"], "3")
        self.assertEqual((built_no_trans[1]["MarginL"], built_no_trans[1]["MarginR"]), ("30", "340"))

        # 开启翻译套组：生成 6 个样式（无翻译原词 + 有翻译原词 + 翻译），无译与有译字号独立、其余环境共用
        built = styles.build_style_group(
            mode="pair",
            name1="K5",
            name2="K6",
            font_main="Zen Maru Gothic Black",
            size_main=98,
            size_main_no_trans=112,
            with_trans=True,
            font_trans="Maruko Gothic CJKsc Medium",
            size_trans=62,
            near_margin=340,
            far_margin=30,
            margin_v1_no_trans=40,
            margin_v2_no_trans=160,
            margin_v1=40,
            margin_v1_trans=150,
            margin_v2=285,
            margin_v2_trans=230,
        )
        self.assertEqual(
            [s["Name"] for s in built],
            ["K5无翻译", "K6无翻译", "K5", "K5翻译", "K6", "K6翻译"],
        )
        by_name = {s["Name"]: s for s in built}
        self.assertEqual(by_name["K5无翻译"]["Fontsize"], "112")
        self.assertEqual(by_name["K6无翻译"]["Fontsize"], "112")
        self.assertEqual(by_name["K5"]["Fontsize"], "98")
        self.assertEqual(by_name["K6"]["Fontsize"], "98")
        self.assertEqual(by_name["K5无翻译"]["Fontname"], by_name["K5"]["Fontname"])
        self.assertEqual(by_name["K5无翻译"]["MarginV"], "40")
        self.assertEqual(by_name["K6无翻译"]["MarginV"], "160")
        self.assertEqual(by_name["K5"]["Alignment"], "1")
        self.assertEqual((by_name["K5"]["MarginL"], by_name["K5"]["MarginR"]), ("340", "30"))
        self.assertEqual(by_name["K6"]["Alignment"], "3")
        self.assertEqual((by_name["K6"]["MarginL"], by_name["K6"]["MarginR"]), ("30", "340"))
        self.assertEqual(by_name["K5"]["Fontname"], by_name["K6"]["Fontname"])
        self.assertEqual(by_name["K5"]["Fontsize"], by_name["K6"]["Fontsize"])
        self.assertEqual(by_name["K5翻译"]["Fontname"], by_name["K6翻译"]["Fontname"])
        self.assertEqual(by_name["K5翻译"]["MarginV"], "150")
        self.assertEqual(by_name["K6翻译"]["MarginV"], "230")

        # 双套绑定：开启翻译 vs 不开启翻译自动切换
        custom_bindings = {
            "主词": {
                "mode": "dual",
                "styles": ["K1", "K2"],
                "no_trans_styles": ["K5", "K6"],
                "countdown": True,
            },
        }
        with_t = settings.resolve_track_binding("主词", 0, custom_bindings, with_translation=True)
        no_t = settings.resolve_track_binding("主词", 0, custom_bindings, with_translation=False)
        self.assertEqual(with_t["styles"], ["K1", "K2"])
        self.assertEqual(with_t["trans_styles"], ["K1翻译", "K2翻译"])
        self.assertEqual(no_t["styles"], ["K5", "K6"])
        self.assertEqual(no_t["trans_styles"], [])


class OriginalSizeFilterTests(unittest.TestCase):
    def test_read_play_res_and_missing_returns_none(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertIsNone(assfile.read_play_res(root / "missing.ass"))

            no_res = root / "no_res.ass"
            no_res.write_text("[Script Info]\nScriptType: v4.00+\n[Events]\n",
                              encoding="utf-8")
            self.assertIsNone(assfile.read_play_res(no_res))

            valid = root / "valid.ass"
            valid.write_text(
                "[Script Info]\nScriptType: v4.00+\nPlayResX: 1920\nPlayResY: 1080\n[V4+ Styles]\n",
                encoding="utf-8-sig",
            )
            self.assertEqual(assfile.read_play_res(valid), (1920, 1080))

    def test_preview_commands_include_original_size(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workdir = Path(tmp) / "work"
            (workdir / "preview").mkdir(parents=True)
            main_ass = workdir / "main.ass"
            main_ass.write_text(
                "[Script Info]\nPlayResX: 1920\nPlayResY: 1080\n",
                encoding="utf-8",
            )
            still_ass = workdir / "preview" / "still.ass"
            still_ass.write_text(
                "[Script Info]\nPlayResX: 1920\nPlayResY: 1080\n",
                encoding="utf-8",
            )
            tail_ass = workdir / "preview" / "tail.ass"
            tail_ass.write_text("[Script Info]\nScriptType: v4.00+\n",
                                encoding="utf-8")
            media = workdir / "video.mp4"
            media.write_bytes(b"")

            with mock.patch.object(preview, "ffmpeg_path", return_value="ffmpeg"):
                cmd_still = preview.still_command(media, workdir, 3000, still_ass)
                vf_still = cmd_still[cmd_still.index("-vf") + 1]
                self.assertIn("subtitles=preview/still.ass:original_size=1920x1080", vf_still)

                cmd_stream = preview.stream_command(media, workdir, 3000, tail_ass)
                vf_stream = cmd_stream[cmd_stream.index("-vf") + 1]
                self.assertIn("subtitles=preview/tail.ass:original_size=1920x1080", vf_stream)

    def test_render_ffmpeg_prep_includes_original_size(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workdir = Path(tmp) / "work"
            workdir.mkdir(parents=True)
            (workdir / "main.ass").write_text(
                "[Script Info]\nPlayResX: 1920\nPlayResY: 1080\n",
                encoding="utf-8",
            )
            plan = render._plan({"scale": "720p", "burn": True, "decode": "sw"})
            with mock.patch("shutil.which", return_value="ffmpeg"):
                cmd = render.ffmpeg_prep_command(
                    workdir / "video.mp4", workdir, plan, {"fps": 30.0},
                )
            vf = cmd[cmd.index("-vf") + 1]
            self.assertIn("scale=1280:720:flags=lanczos,ass=main.ass:original_size=1920x1080", vf)


class SingerAssImportTests(unittest.TestCase):
    def test_parse_builtin_template_color_table_and_normalize_colors(self) -> None:
        # 内置模板必须纯净：不含硬编码个人演唱者
        self.assertEqual(singers.parse_color_table_from_ass(template.builtin_template()), [])

        with tempfile.TemporaryDirectory() as tmp:
            sample = Path(tmp) / "custom.ass"
            sample.write_text(
                '[V4+ Styles]\n'
                'Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n'
                'Style: CustomX,Arial,80,&H00FFFFFF,&H000000FF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,2,2,2,10,10,10,1\n'
                '[Events]\n'
                'Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n'
                'Comment: 0,0:00:00.00,0:00:00.00,Default,,0,0,0,code once,remember("color_table", {大神澪="&H3F23C2&", 花园Serena="&H3DA2E7&&", 阿芸达栗丝="&HCAcFFF&", ["Mori Calliope"]="&H400DC9&", ["22/7"]="&H112233&"});\n',
                encoding="utf-8",
            )
            entries = singers.parse_color_table_from_ass(sample)
            by_name = {item["name"]: item for item in entries}
            self.assertEqual(by_name["大神澪"]["primary"], "&H003F23C2&")
            self.assertEqual(by_name["花园Serena"]["primary"], "&H003DA2E7&")
            self.assertEqual(by_name["阿芸达栗丝"]["primary"], "&H00CACFFF&")
            self.assertEqual(by_name["Mori Calliope"]["primary"], "&H00400DC9&")
            self.assertEqual(by_name["22/7"]["primary"], "&H00112233&")

    def test_import_from_ass_merges_without_duplicates_and_matches(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            from core import storage, styles as style_lib
            cfg = Path(tmp) / "singers.json"
            lib_dir = Path(tmp) / "style_libraries"
            legacy_styles = Path(tmp) / "style_library.json"
            cfg.write_text(
                json.dumps({"singers": singers.DEFAULT_SINGERS}, ensure_ascii=False),
                encoding="utf-8",
            )
            sample = Path(tmp) / "pack.ass"
            sample.write_text(
                '[V4+ Styles]\n'
                'Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n'
                'Style: PackStyle,Arial,80,&H00FFFFFF,&H000000FF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,2,2,2,10,10,10,1\n'
                '[Events]\n'
                'Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n'
                'Comment: 0,0:00:00.00,0:00:00.00,Default,,0,0,0,code once,remember("color_table", {大神澪="&H3F23C2&", ["22/7"]="&H112233&"});\n',
                encoding="utf-8",
            )
            with mock.patch.object(singers, "SINGERS_PATH", cfg), \
                    mock.patch.object(style_lib, "LIBRARY_DIR", lib_dir), \
                    mock.patch.object(style_lib, "LEGACY_PATH", legacy_styles), \
                    mock.patch.object(storage, "DATA", Path(tmp)), \
                    mock.patch.object(
                        singers, "_KNOWN_ALIASES_CACHE",
                        {"大神澪": ["大神ミオ", "Ookami Mio"]}):
                res = template.import_ass_pack(sample)
                self.assertEqual(res["singers_added"], 2)
                self.assertEqual(res["styles_added"], 1)
                self.assertTrue(Path(res["template_path"]).is_file())
                # 保存到 data/templates/ 的纯净模板不再含有硬编码演唱者
                self.assertEqual(singers.parse_color_table_from_ass(res["template_path"]), [])
                matched = singers.match(["夏宿り", "大神ミオ"])
                self.assertIsNotNone(matched)
                self.assertEqual(matched["name"], "大神澪")
                self.assertEqual(matched["primary"], "&H003F23C2&")

    def test_known_singer_aliases_loads_from_local_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "singer_aliases.json"
            p.write_text(
                json.dumps({"大神澪": ["大神ミオ", "Ookami Mio"]},
                           ensure_ascii=False),
                encoding="utf-8",
            )
            with mock.patch.object(singers, "_ALIAS_FILE", str(p)), \
                    mock.patch.object(singers, "_KNOWN_ALIASES_CACHE", None):
                table = singers._known_singer_aliases()
                self.assertEqual(table["大神澪"], ["大神ミオ", "Ookami Mio"])

    def test_known_singer_aliases_missing_file_is_empty(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(
                    singers, "_ALIAS_FILE", str(Path(tmp) / "nope.json")), \
                    mock.patch.object(singers, "_KNOWN_ALIASES_CACHE", None):
                self.assertEqual(singers._known_singer_aliases(), {})

    def test_manual_import_json_and_lines_and_merge(self) -> None:
        self.assertIn('"primary"', singers.AI_IMPORT_PROMPT)
        # JSON + Markdown 代码块 + #RRGGBB 转 ASS
        fenced = '```json\n[{"name": "白上フブキ", "aliases": ["白上吹雪", "Fubuki"], "primary": "#4EA8DE"}]\n```'
        recs, warns = singers.parse_manual_import(fenced)
        self.assertEqual(warns, [])
        self.assertEqual(len(recs), 1)
        self.assertEqual(recs[0]["name"], "白上フブキ")
        self.assertEqual(recs[0]["primary"], "&H00DEA84E&")

        # 逐行格式
        lines_txt = "猫又おかゆ | 猫又小粥, Okayu | #B48EAD\n戌神ころね | #EBCB8B"
        recs2, warns2 = singers.parse_manual_import(lines_txt)
        self.assertEqual(warns2, [])
        self.assertEqual(len(recs2), 2)
        self.assertEqual(recs2[0]["aliases"], ["猫又小粥", "Okayu"])
        self.assertEqual(recs2[1]["primary"], "&H008BCBEB&")

        with tempfile.TemporaryDirectory() as tmp:
            sp = Path(tmp) / "singers.json"
            with mock.patch.object(singers, "SINGERS_PATH", sp):
                added, updated = singers.merge_records(recs + recs2, mode="merge")
                self.assertEqual(added, 3)
                self.assertEqual(updated, 0)
                added2, updated2 = singers.merge_records(
                    [{"name": "白上フブキ", "aliases": ["狐狸"], "primary": "#112233"}],
                    mode="merge",
                )
                self.assertEqual((added2, updated2), (0, 1))
                loaded = singers.load()
                fubuki = next(r for r in loaded if r["name"] == "白上フブキ")
                self.assertEqual(fubuki["primary"], "&H00332211&")
                self.assertIn("狐狸", fubuki["aliases"])


class SettingsGeneralAndRenderTests(unittest.TestCase):
    def test_timing_prefs_defaults_save_and_clamp(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "settings.json"
            with mock.patch.object(settings, "SETTINGS_PATH", cfg):
                prefs = settings.load_timing_prefs()
                self.assertEqual(prefs, settings.DEFAULT_TIMING_PREFS)
                data = settings.load()
                data["gpu_device"] = "cpu"
                settings.save(data)
                merged = settings.save_timing_prefs(
                    {"loop": True, "spectrum": 1, "hzoom": -5, "vzoom": 999})
                self.assertTrue(merged["loop"])
                self.assertTrue(merged["spectrum"])
                self.assertEqual(merged["hzoom"], 0)
                self.assertEqual(merged["vzoom"], 100)
                self.assertEqual(merged["volume"], 80)
                reloaded = settings.load()
                self.assertEqual(reloaded["gpu_device"], "cpu")
                self.assertTrue(reloaded["timing_prefs"]["loop"])
                # 局部更新不应清掉之前保存的字段
                settings.save_timing_prefs({"volume": 40})
                again = settings.load_timing_prefs()
                self.assertTrue(again["loop"])
                self.assertEqual(again["volume"], 40)
    def test_settings_new_fields_and_gpu_env(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "settings.json"
            with mock.patch.object(settings, "SETTINGS_PATH", cfg):
                data = settings.load()
                data["auto_separate_on_open"] = False
                data["auto_match_singer"] = False
                data["gpu_device"] = "1"
                data["render_defaults"] = {
                    "encoder": "cpu",
                    "codec": "h264",
                    "depth": 10,  # H.264 回落 8 bit
                    "preset": "performance",
                    "rate_mode": "vbr",
                    "bitrate": 1200,
                    "vbr_quality": 20,
                    "decode": "sw",
                    "export_cover": True,
                }
                data["export_tags"] = ["卡拉OK", "4K", "卡拉OK", "中字/字幕"]
                data["default_export_tags"] = ["4K", "不存在"]
                settings.save(data)

                reloaded = settings.load()
                self.assertFalse(reloaded["auto_separate_on_open"])
                self.assertFalse(reloaded["auto_match_singer"])
                self.assertEqual(reloaded["gpu_device"], "1")
                self.assertEqual(reloaded["render_defaults"]["encoder"], "cpu")
                self.assertEqual(reloaded["render_defaults"]["depth"], 8)
                self.assertEqual(reloaded["render_defaults"]["vbr_quality"], 20)
                self.assertTrue(reloaded["render_defaults"]["export_cover"])
                self.assertEqual(reloaded["export_tags"], ["卡拉OK", "4K", "中字字幕"])
                self.assertEqual(reloaded["default_export_tags"], ["4K"])

                env_cpu = settings.apply_gpu_env({}, device="cpu")
                self.assertEqual(env_cpu["CUDA_VISIBLE_DEVICES"], "")
                env_gpu = settings.apply_gpu_env({}, device="1")
                self.assertEqual(env_gpu["CUDA_VISIBLE_DEVICES"], "1")
                env_auto = settings.apply_gpu_env({}, device="auto")
                self.assertNotIn("CUDA_VISIBLE_DEVICES", env_auto)

    def test_cpu_render_and_gpu_selection_commands(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "settings.json"
            workdir = Path(tmp) / "work"
            workdir.mkdir(parents=True)
            (workdir / "main.ass").write_text(
                "[Script Info]\nPlayResX: 1920\nPlayResY: 1080\n",
                encoding="utf-8",
            )
            media = workdir / "video.mp4"
            out = workdir / "out.mkv"
            probe = {"fps": 30.0, "duration_s": 10.0}

            with mock.patch.object(settings, "SETTINGS_PATH", cfg), \
                    mock.patch.object(settings, "dxgi_device_index", return_value="1"), \
                    mock.patch("shutil.which", return_value="ffmpeg"):
                # x265 10-bit CRF
                plan_265 = render._plan({
                    "encoder": "cpu", "codec": "hevc", "depth": 10,
                    "preset": "quality", "rate_mode": "vbr", "vbr_quality": 20,
                })
                cmd_265 = render.ffmpeg_cpu_command(
                    media, workdir, plan_265, probe, out,
                    cpu_encoders={"hevc": "libx265"},
                )
                self.assertIn("libx265", cmd_265)
                self.assertIn("yuv420p10le", cmd_265)
                self.assertIn("20", cmd_265)
                self.assertIn("-progress", cmd_265)
                self.assertIn("ass=main.ass:original_size=1920x1080", cmd_265[cmd_265.index("-vf") + 1])

                # x264 CBR
                plan_264 = render._plan({
                    "encoder": "cpu", "codec": "h264", "rate_mode": "cbr", "bitrate": 1500,
                })
                cmd_264 = render.ffmpeg_cpu_command(
                    media, workdir, plan_264, probe, out,
                    cpu_encoders={"h264": "libx264"},
                )
                self.assertIn("libx264", cmd_264)
                self.assertIn("-minrate", cmd_264)
                self.assertIn("1500k", cmd_264)

                # AV1 (libsvtav1 & libaom-av1)
                plan_av1 = render._plan({
                    "encoder": "cpu", "codec": "av1", "rate_mode": "vbr", "vbr_quality": 28,
                })
                cmd_svt = render.ffmpeg_cpu_command(
                    media, workdir, plan_av1, probe, out,
                    cpu_encoders={"av1": "libsvtav1"},
                )
                self.assertIn("libsvtav1", cmd_svt)
                cmd_aom = render.ffmpeg_cpu_command(
                    media, workdir, plan_av1, probe, out,
                    cpu_encoders={"av1": "libaom-av1"},
                )
                self.assertIn("libaom-av1", cmd_aom)
                self.assertIn("-row-mt", cmd_aom)

                # GPU device selection for NVENC & ffmpeg CUDA decode
                plan_gpu1 = render._plan({"encoder": "nvenc", "gpu_device": "1", "decode": "hw"})
                prep_gpu1 = render.ffmpeg_prep_command(media, workdir, plan_gpu1, probe)
                nv_gpu1 = render.nvenc_command(plan_gpu1, out)
                self.assertIn("-hwaccel_device", prep_gpu1)
                self.assertIn("1", prep_gpu1)
                self.assertIn("--device", nv_gpu1)
                self.assertIn("1", nv_gpu1)

                plan_cpu_dev = render._plan({"encoder": "cpu", "gpu_device": "cpu", "decode": "hw"})
                self.assertEqual(plan_cpu_dev["decode"], "sw")
                prep_cpu_dev = render.ffmpeg_prep_command(media, workdir, plan_cpu_dev, probe)
                self.assertNotIn("-hwaccel", prep_cpu_dev)

    def test_amd_amf_render_and_multi_vendor_gpu_routing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "settings.json"
            workdir = Path(tmp) / "work"
            workdir.mkdir(parents=True)
            (workdir / "main.ass").write_text(
                "[Script Info]\nPlayResX: 1920\nPlayResY: 1080\n",
                encoding="utf-8",
            )
            media = workdir / "video.mp4"
            out = workdir / "out.mkv"
            probe = {"fps": 30.0, "duration_s": 10.0}

            self.assertEqual(settings.parse_gpu_device("auto"), ("auto", ""))
            self.assertEqual(settings.parse_gpu_device("cpu"), ("cpu", ""))
            self.assertEqual(settings.parse_gpu_device("0"), ("nvidia", "0"))
            self.assertEqual(settings.parse_gpu_device("nvidia:1"), ("nvidia", "1"))
            self.assertEqual(settings.parse_gpu_device("amd:0"), ("amd", "0"))

            with mock.patch.object(settings, "SETTINGS_PATH", cfg), \
                    mock.patch.object(settings, "dxgi_device_index", return_value="1"), \
                    mock.patch("shutil.which", return_value="ffmpeg"):
                data = settings.load()
                data["gpu_device"] = "amd:0"
                settings.save(data)

                cands = preview.proxy_candidates()
                self.assertEqual(cands[0]["name"], "D3D11 + AMF")
                self.assertEqual(settings.apply_gpu_env({}), {})

                # hevc_amf 10-bit QVBR + d3d11va
                plan_amf = render._plan({
                    "encoder": "amf", "codec": "hevc", "depth": 10,
                    "preset": "quality", "rate_mode": "vbr", "vbr_quality": 22,
                    "gpu_device": "amd:0", "decode": "hw",
                })
                cmd_amf = render.ffmpeg_amf_command(
                    media, workdir, plan_amf, probe, out,
                    amf_encoders={"hevc": "hevc_amf"},
                )
                self.assertIn("-hwaccel", cmd_amf)
                self.assertIn("d3d11va", cmd_amf)
                self.assertIn("hevc_amf", cmd_amf)
                self.assertIn("main10", cmd_amf)
                self.assertIn("p010le", cmd_amf)
                self.assertIn("qvbr", cmd_amf)
                self.assertIn("22", cmd_amf)
                self.assertIn("ass=main.ass:original_size=1920x1080", cmd_amf[cmd_amf.index("-vf") + 1])

                # h264_amf CBR
                plan_264 = render._plan({
                    "encoder": "amf", "codec": "h264",
                    "rate_mode": "cbr", "bitrate": 1500, "decode": "sw",
                })
                cmd_264 = render.ffmpeg_amf_command(
                    media, workdir, plan_264, probe, out,
                    amf_encoders={"h264": "h264_amf"},
                )
                self.assertNotIn("-hwaccel", cmd_264)
                self.assertIn("h264_amf", cmd_264)
                self.assertIn("cbr", cmd_264)
                self.assertIn("1500k", cmd_264)

                # av1_amf VBR peak
                plan_av1 = render._plan({
                    "encoder": "amf", "codec": "av1",
                    "rate_mode": "vbr", "vbr_quality": 0, "bitrate": 900,
                })
                cmd_av1 = render.ffmpeg_amf_command(
                    media, workdir, plan_av1, probe, out,
                    amf_encoders={"av1": "av1_amf"},
                )
                self.assertIn("av1_amf", cmd_av1)
                self.assertIn("vbr_peak", cmd_av1)


class LyricSearchCoreTests(unittest.TestCase):
    def test_lyric_search_settings_and_postprocess(self) -> None:
        from core import lyric_search

        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "settings.json"
            with mock.patch.object(settings, "SETTINGS_PATH", cfg):
                defs = settings.load_lyric_search()
                self.assertEqual(defs["engine"], "builtin")
                self.assertEqual(defs["sources"], ["qm", "ne", "kg", "lrclib"])
                self.assertEqual(defs["limit"], 10)

                saved = settings.save_lyric_search({
                    "engine": "builtin",
                    "sources": ["ne", "lrclib", "bad_src"],
                    "default_source": "ne",
                    "keep_timestamps": False,
                    "trans_to_simplified": True,
                    "limit": 99,
                })
                self.assertEqual(saved["engine"], "builtin")
                self.assertEqual(saved["sources"], ["ne", "lrclib"])
                self.assertEqual(saved["default_source"], "ne")
                self.assertFalse(saved["keep_timestamps"])
                self.assertTrue(saved["trans_to_simplified"])
                self.assertEqual(saved["limit"], 30)

        payload = lyric_search.LyricPayload(
            original=(
                "[ti:夏宿り]\n[ar:大神ミオ]\n"
                "[00:01.00]作词：Test\n"
                "[00:02.50][00:02.60]薄<00:02.65>紅が降った跡\n"
            ),
            translation=(
                "[00:01.00]翻譯：Test\n"
                "[00:02.50]淡紅飄落的痕跡\n"
            ),
            source="ne",
            has_timestamps=True,
        )
        orig_ts, trans_ts = lyric_search.postprocess_lyrics(
            payload, keep_timestamps=True, filter_credits=True, trans_to_simplified=True,
        )
        self.assertEqual(orig_ts, "[00:02.50]薄紅が降った跡")
        self.assertIn("痕", trans_ts)
        self.assertNotIn("翻譯", trans_ts)
        self.assertNotIn("[ti:", orig_ts)
        self.assertNotIn("作词", orig_ts)

        orig_plain, trans_plain = lyric_search.postprocess_lyrics(
            payload, keep_timestamps=False, filter_credits=False, trans_to_simplified=False,
        )
        self.assertEqual(orig_plain, "作词：Test\n薄紅が降った跡")
        self.assertIn("飄", trans_plain)

    def test_search_songs_and_fetch_fallback_and_lddc_status(self) -> None:
        from core import lyric_search

        info = lyric_search.lddc_status("")
        self.assertIn("available", info)

        fake_ne = [lyric_search.SearchResult("ne", "123", "SongA", "ArtistA", "Alb", 180000)]
        fake_qm = [lyric_search.SearchResult("qm", "mid1", "SongB", "ArtistB", "Alb2", 200000)]
        with mock.patch.dict(lyric_search._BUILTIN_SEARCHERS, {
            "ne": lambda q, limit: fake_ne,
            "qm": lambda q, limit: fake_qm,
            "kg": lambda q, limit: (_ for _ in ()).throw(RuntimeError("timeout")),
            "lrclib": lambda q, limit: [],
        }):
            items, backend = lyric_search.search_songs(
                "Song", "all", cfg={"engine": "builtin", "sources": ["qm", "ne", "kg", "lrclib"]},
            )
            self.assertEqual(backend, "builtin")
            self.assertEqual([i.song_id for i in items], ["mid1", "123"])

    def test_verbatim_yrc_and_enhanced_lrc_to_alignment_units(self) -> None:
        from core import lyric_search

        yrc = (
            '{"t":0,"c":[{"tx":"作词: Test"}]}\n'
            "[1000,1500](1000,200,0)作词：Someone\n"
            "[3000,2000](3000,400,0)薄(3400,300,0)紅(3700,200,0)が"
            "(3900,500,0)降(4400,300,0)った(4700,300,0)跡\n"
        )
        vlines = lyric_search.parse_yrc(yrc)
        self.assertEqual(len(vlines), 2)
        filtered = lyric_search.filter_verbatim_lines(vlines, filter_credits=True)
        self.assertEqual(len(filtered), 1)
        self.assertEqual(filtered[0]["plain"], "薄紅が降った跡")
        self.assertEqual(filtered[0]["start"], 3000)
        self.assertEqual(filtered[0]["end"], 5000)

        enh = "[00:03.00]<00:03.00>薄<00:03.40>紅<00:03.70>が<00:03.90>降った跡\n"
        v_enh = lyric_search.parse_enhanced_lrc(enh)
        self.assertEqual(len(v_enh), 1)
        self.assertEqual(v_enh[0]["words"][0]["dur"], 400)
        self.assertEqual(v_enh[0]["words"][1]["dur"], 300)

        # 注音后带 {薄|うす}{紅|べに} 依然按逐字词长映射为 (40cs, 30cs, 20cs, 50cs, ...)
        project = {
            "id": "",
            "lyrics": {
                "pages": [{
                    "name": "主词",
                    "original": "[00:03.00]薄紅が降った跡",
                    "verbatim": filtered,
                }],
            },
            "artifacts": {
                "reading": {
                    "pages": [{
                        "name": "主词",
                        "text": "[00:03.00]{薄|うす}{紅|べに}が{降|ふ}った{跡|あと}",
                    }],
                },
            },
        }
        art = alignment.build(project)
        line = art["pages"][0]["lines"][0]
        self.assertEqual(line["start"], 3000)
        self.assertEqual(line["end"], 5000)
        durs = [u["dur"] for u in line["units"]]
        self.assertEqual(sum(durs), 200)
        self.assertEqual(durs, [20, 20, 15, 15, 20, 50, 15, 15, 15, 15])

    def test_mixed_verbatim_qrc_krc_ass_gap_and_rebuild(self) -> None:
        import zlib
        from core import alignment, lyric_search

        # QRC 解析
        qrc_lines = lyric_search.parse_qrc("[3000,2000]薄(3000,400)紅(3400,300)")
        self.assertEqual(len(qrc_lines), 1)
        self.assertEqual(qrc_lines[0]["plain"], "薄紅")
        self.assertEqual(qrc_lines[0]["words"][1], {"text": "紅", "start": 3400, "dur": 300})

        # KRC 二进制解密与解析
        krc_raw_txt = "[3000,2000]<0,400,0>薄<400,300,0>紅\n"
        comp = zlib.compress(krc_raw_txt.encode("utf-8"))
        krc_bytes = b"krc1" + bytes(b ^ lyric_search._KRC_KEY[i & 15] for i, b in enumerate(comp))
        decoded = lyric_search.decode_krc_bytes(krc_bytes)
        krc_lines = lyric_search.parse_krc(decoded)
        self.assertEqual(len(krc_lines), 1)
        self.assertEqual(krc_lines[0]["words"][1], {"text": "紅", "start": 3400, "dur": 300})

        # ASS \k 解析
        ass_lines = lyric_search.parse_ass_karaoke(
            "Dialogue: 0,0:00:03.00,0:00:05.00,Default,,0,0,0,,{\\k40}薄{\\k30}紅"
        )
        self.assertEqual(len(ass_lines), 1)
        self.assertEqual(ass_lines[0]["words"][0]["dur"], 400)

        # 逐行混合格式识别：YRC + 普通 LRC + QRC + 增强 LRC
        mixed = "\n".join([
            "[3000,1000](3000,400,0)薄(3400,600,0)紅",
            "[00:04.50]普通的句子",
            "[6000,1500]萌(6000,500)黄(6500,1000)",
            "[00:08.00]<00:08.00>山<00:08.50>色",
        ])
        converted, vlines = lyric_search.parse_mixed_verbatim(mixed, keep_timestamps=True)
        conv_lines = converted.split("\n")
        self.assertEqual(len(conv_lines), 4)
        self.assertEqual(conv_lines[0], "[00:03.00]薄紅")
        self.assertEqual(conv_lines[1], "[00:04.50]普通的句子")
        self.assertEqual(conv_lines[2], "[00:06.00]萌黄")
        self.assertEqual(conv_lines[3], "[00:08.00]山色")
        self.assertEqual([v["line_index"] for v in vlines], [0, 2, 3])

        # 词间静音停顿（>=80ms）插入空单元 + build_page_from_verbatim 覆盖旧时轴
        gap_units = [{"base": "薄", "furi": "", "dur": 0}, {"base": "紅", "furi": "", "dur": 0}]
        alignment.apply_verbatim_to_units(
            gap_units,
            {
                "plain": "薄紅", "start": 3000, "end": 4000,
                "words": [
                    {"text": "薄", "start": 3000, "dur": 300},
                    {"text": "紅", "start": 3600, "dur": 400},
                ],
            },
        )
        self.assertEqual(len(gap_units), 3)
        self.assertEqual(gap_units[1]["base"], "")
        self.assertGreaterEqual(gap_units[1]["dur"], 25)

        project = {
            "id": "v1",
            "lyrics": {"pages": [{"name": "主词", "original": "[00:03.00]薄紅", "verbatim": qrc_lines}]},
            "artifacts": {
                "reading": {"pages": [{"name": "主词", "text": "[00:03.00]{薄|うす}{紅|べに}"}]},
                "align": {
                    "pages": [{
                        "name": "主词",
                        "lines": [{"start": 0, "end": 9999, "actor": "大神澪", "units": [{"base": "薄紅", "furi": "", "dur": 999}]}],
                    }],
                },
            },
        }
        rebuilt = alignment.build_page_from_verbatim(project, 0)
        self.assertIsNotNone(rebuilt)
        r_line = rebuilt["pages"][0]["lines"][0]
        self.assertEqual(r_line["start"], 3000)
        self.assertEqual(r_line["actor"], "大神澪")
        self.assertGreater(len(r_line["units"]), 1)

        # 过滤网易云 JSON 元数据行（{"t":0,"c":[...]}）并保留原始逐字源文本
        raw_ne = (
            '{"t":0,"c":[{"tx":"作詞："},{"tx":"おぐらあすか"}]}\n'
            "[id:$00000000]\n"
            "[00:01.340]作詞：おぐらあすか\n"
            "[1340,2000](1340,400,0)薄(1740,600,0)紅\n"
        )
        raw_kept = lyric_search.clean_raw_verbatim_source(raw_ne, filter_credits=True)
        self.assertEqual(raw_kept, "[1340,2000](1340,400,0)薄(1740,600,0)紅")
        clean_orig, _ = lyric_search.postprocess_lyrics(
            lyric_search.LyricPayload(original="[00:01.34]薄紅\n" + raw_ne),
            keep_timestamps=True,
            filter_credits=True,
        )
        self.assertNotIn('"t":0', clean_orig)
        self.assertNotIn("[id:", clean_orig)
        self.assertNotIn("作詞", clean_orig)


class ReadingDeconjugationAndShiftHistoryTests(unittest.TestCase):
    def test_annotate_line_deconjugates_verbs_and_adjectives(self) -> None:
        dictionary, _ = reading.active_dictionary()
        cases = {
            "どう映ってるの": "どう{映|うつ}ってるの",
            "ふり向かない ふり向かせたい": "ふり{向|む}かない ふり{向|む}かせたい",
            "叶わないのに": "{叶|かな}わないのに",
            "思っても": "{思|おも}っても",
            "困らせちゃう 嫌われちゃう": "{困|こま}らせちゃう {嫌|きら}われちゃう",
            "泣いてばかり": "{泣|な}いてばかり",
            "想い止まらないの": "{想|おも}い{止|と}まらないの",
            "切なくなる": "{切|せつ}なくなる",
            "言えない": "{言|い}えない",
            "夜になると": "{夜|よる}になると",
        }
        for src, expected in cases.items():
            self.assertEqual(reading.annotate_line(src, dictionary), expected, src)

    def test_shift_times_history_add_dedup_and_clear(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "settings.json"
            with mock.patch.object(settings, "SETTINGS_PATH", cfg):
                self.assertEqual(settings.load_shift_times_history(), [])
                settings.add_shift_times_history({
                    "label": "主词, 0:00:00.85 提前, 开始+结束, 所选 1",
                    "mode": "time", "ms": 850, "frames": 0,
                    "direction": "backward", "affect": "selected",
                    "times": "both", "fps": 23.976,
                })
                settings.add_shift_times_history({
                    "label": "主词, 0:00:00.85 提前, 开始+结束, 所选 1",
                    "mode": "time", "ms": 850, "frames": 0,
                    "direction": "backward", "affect": "selected",
                    "times": "both", "fps": 23.976,
                })
                hist = settings.load_shift_times_history()
                self.assertEqual(len(hist), 1)
                self.assertEqual(hist[0]["ms"], 850)
                settings.clear_shift_times_history()
                self.assertEqual(settings.load_shift_times_history(), [])

    def test_singer_card_and_music_player_overlay_generation(self) -> None:
        singer_txt = template.format_singer_card_text([
            {"actor": "白上吹雪", "display": "白上フブキ"},
            {"actor": "大神澪", "display": "大神ミオ"},
            {"actor": "猫又小粥", "display": "猫又おかゆ"},
            {"actor": "戌神沁音", "display": "戌神ころね"},
        ])
        self.assertEqual(
            singer_txt,
            "{\\k1}{\\-白上吹雪}●白上フブキ● {\\k1}{\\-大神澪}●大神ミオ● "
            "{\\k1}{\\-猫又小粥}●猫又おかゆ● {\\k1}{\\-戌神沁音}●戌神ころね●",
        )
        self.assertEqual(
            template.format_player_title_text("Last|<ラスト-resort|<リゾート"),
            "{\\k100000}{\\k100000}Last|<ラスト{\\k100000}-{\\k100000}resort|<リゾート",
        )
        project = {
            "id": "ov1",
            "title": "Last|<ラスト-resort|<リゾート",
            "artist": "天音かなた",
            "singers": [{"name": "大神ミオ", "aliases": ["大神澪"]}],
            "artifacts": {
                "align": {
                    "pages": [{
                        "name": "主词",
                        "lines": [{
                            "start": 1000, "end": 5500, "actor": "大神澪",
                            "units": [{"base": "あ", "furi": "", "dur": 450}],
                        }],
                    }],
                },
            },
        }
        doc = assfile.load(template.builtin_template())
        # 测试 furigana_offset 设置边界与模板注入
        self.assertTrue(template._apply_furigana_offset(doc, {"furigana_offset": 8}, None))
        offset_comments = [ev.text for ev in doc.events if ev.comment and "furigana_offset" in ev.text]
        self.assertTrue(any('remember("furigana_offset", 8)' in txt for txt in offset_comments))
        self.assertEqual(settings.load_template_defaults({"template_defaults": {"furigana_offset": -99}})["furigana_offset"], -30)
        self.assertEqual(settings.load_template_defaults({"template_defaults": {"furigana_offset": 99}})["furigana_offset"], 40)
        rdef = settings.load_render_defaults({})
        self.assertFalse(rdef["keep_audio"])
        self.assertTrue(rdef["export_cover"])
        self.assertEqual(rdef["codec"], "av1")
        self.assertEqual(rdef["rate_mode"], "cbr")
        self.assertEqual(rdef["bitrate"], 5500)
        self.assertTrue(settings.load_render_defaults({"render_defaults": {"keep_audio": True}})["keep_audio"])
        # 扩展音频编码参数验证
        from core import render as render_core
        self.assertEqual(render_core._audio_encode_args({"codec": "wav", "depth": 32, "rate": 192000})[1], "pcm_f32le")
        self.assertEqual(render_core._audio_encode_args({"codec": "flac", "depth": 24, "rate": 96000})[1], "flac")
        self.assertEqual(render_core._audio_encode_args({"codec": "alac", "depth": 24, "rate": 88200})[1], "alac")
        self.assertEqual(render_core._audio_encode_args({"codec": "opus", "bitrate": 256, "rate": 96000})[1], "opus")
        self.assertEqual(render_core._audio_encode_args({"codec": "mp3", "bitrate": 512, "rate": 96000})[1], "mp3")

        # 只有 1 位演唱者时不生成演唱者显示卡
        player_extras = {
            "singer_card": {"enabled": True, "spec": ""},
            "music_player": {
                "enabled": True,
                "title": "Last|<ラスト-resort|<リゾート",
                "artist": "天音かなた",
                "album": "Trigger",
                "actor": "天音彼方",
                "progress": "————————————",
            },
        }
        events = template.build_overlay_events(
            project,
            {"extras": player_extras},
            206760,
            doc=doc,
        )
        by_style = {ev.style: ev for ev in events}
        self.assertEqual(set(by_style), {"标题", "歌手", "专辑", "进度"})
        # 媒体比最后一句长时播放器延长到媒体结束；媒体较短时不缩短
        long_events = template.build_overlay_events(
            project, {"extras": {"music_player": player_extras["music_player"]}},
            5500, doc=doc, media_end_ms=193533)
        self.assertEqual({ev.end for ev in long_events}, {193533})
        short_events = template.build_overlay_events(
            project, {"extras": {"music_player": player_extras["music_player"]}},
            5500, doc=doc, media_end_ms=1000)
        self.assertEqual({ev.end for ev in short_events}, {5500})

        # 至少 2 位演唱者时才生成演唱者显示卡
        duet_project = {
            "id": "ov2",
            "singers": [
                {"name": "大神ミオ", "aliases": ["大神澪"]},
                {"name": "白上フブキ", "aliases": ["白上吹雪"]},
            ],
            "artifacts": {
                "align": {
                    "pages": [{
                        "name": "主词",
                        "lines": [
                            {"start": 1000, "end": 5500, "actor": "大神澪", "units": [{"base": "あ", "furi": "", "dur": 450}]},
                            {"start": 5500, "end": 9500, "actor": "白上吹雪", "units": [{"base": "い", "furi": "", "dur": 400}]},
                        ],
                    }],
                },
            },
        }
        duet_events = template.build_overlay_events(
            duet_project,
            {"extras": {"singer_card": {"enabled": True, "spec": ""}}},
            206760,
            doc=doc,
        )
        duet_by_style = {ev.style: ev for ev in duet_events}
        self.assertEqual(set(duet_by_style), {"演唱者"})
        self.assertFalse(duet_by_style["演唱者"].comment)
        self.assertEqual(duet_by_style["演唱者"].end, 206760)
        self.assertIn("{\\k1}{\\-大神澪}●大神ミオ●", duet_by_style["演唱者"].text)
        self.assertIn("{\\k1}{\\-白上吹雪}●白上フブキ●", duet_by_style["演唱者"].text)

        self.assertEqual(by_style["标题"].name, "天音彼方")
        self.assertEqual(by_style["标题"].end, 206760)
        self.assertEqual(by_style["歌手"].text, "{\\k100000}{\\k100000}天音かなた")
        self.assertEqual(by_style["专辑"].text, "{\\k100000}{\\k100000}Trigger")
        self.assertEqual(by_style["进度"].text, "————————————")


class FontPackAndSingleStyleTimingTests(unittest.TestCase):
    def test_resolve_default_fonts_and_font_pack_provider(self) -> None:
        from core import styles

        self.addCleanup(styles.register_font_pack_provider, None)
        styles.register_font_pack_provider(None)
        self.assertEqual(
            styles.resolve_default_fonts(),
            ("Microsoft YaHei", "Microsoft YaHei"),
        )
        self.assertEqual(
            styles.resolve_default_fonts({"main": "Custom Main", "trans": "Custom Trans"}),
            ("Custom Main", "Custom Trans"),
        )
        styles.register_font_pack_provider(lambda: ("Pack Main", "Pack Trans"))
        self.assertEqual(
            styles.resolve_default_fonts(),
            ("Pack Main", "Pack Trans"),
        )

    def test_single_style_interleave_zero_overlap_and_3s_lead(self) -> None:
        from core import timing

        rows = [
            {"start": 5000, "end": 7000, "text": "{\\k200}A", "actor": ""},
            {"start": 7000, "end": 9000, "text": "{\\k200}B", "actor": ""},
            {"start": 12700, "end": 14000, "text": "{\\k130}C", "actor": ""},
        ]
        out, _intros = timing.interleave(
            rows, ["和声"], advance=3000, extend=600, sep=4000, countdown=False,
        )
        self.assertEqual([r["style"] for r in out], ["和声", "和声", "和声"])
        # 首句固定提前 3000ms
        self.assertEqual(out[0]["start"], 2000)
        # 连续句播完 overlay 后零重叠刷新
        self.assertEqual(out[1]["start"], out[0]["end"])
        self.assertEqual(out[0]["end"], 7000)
        # 间隔 3500ms（< sep=4000，> advance=3000）：提前 3000ms 出现
        self.assertEqual(out[2]["start"], 12700 - 3000)
        self.assertGreaterEqual(out[2]["start"], out[1]["end"])


class QuickGroupingMappingTests(unittest.TestCase):
    def test_extract_effective_lines_and_translation_map_skip_pure_timestamp_lines(self) -> None:
        from core import alignment, template

        orig = "[00:01.00]第一句\n[00:05.00]\n[00:06.00]第二句"
        trans = "翻译一\n\n翻译二"
        pairs = alignment.extract_effective_lines(orig, trans)
        self.assertEqual(pairs, [("[00:01.00]第一句", "翻译一"), ("[00:06.00]第二句", "翻译二")])

        project = {
            "lyrics": {
                "pages": [{"name": "主词", "original": orig, "translation": trans}],
                "raw": orig,
            },
            "artifacts": {},
        }
        tmap = template.translation_map(project)
        self.assertEqual(tmap, {(0, 0): "翻译一", (0, 1): "翻译二"})

    def test_move_lines_to_group_syncs_all_four_stores_and_sorts(self) -> None:
        from core import alignment

        project = {
            "lyrics": {
                "raw": "[00:01.00]A\n[00:05.00]\n[00:06.00]B\n[00:10.00]C",
                "pages": [{
                    "name": "主词",
                    "original": "[00:01.00]A\n[00:05.00]\n[00:06.00]B\n[00:10.00]C",
                    "translation": "译A\n\n译B\n译C",
                    "combined": "",
                    "verbatim": [
                        {"plain": "A", "start": 1000, "end": 3000, "words": []},
                        {"plain": "B", "start": 6000, "end": 8000, "words": []},
                        {"plain": "C", "start": 10000, "end": 12000, "words": []},
                    ],
                }],
            },
            "artifacts": {
                "reading": {
                    "pages": [{"name": "主词", "text": "[00:01.00]{A|えー}\n[00:06.00]{B|びー}\n[00:10.00]{C|しー}"}],
                },
                "align": {
                    "pages": [{
                        "name": "主词",
                        "lines": [
                            {"start": 1000, "end": 3000, "text": "{A|えー}", "plain": "A",
                             "actor": "甲", "units": [{"base": "A", "furi": "えー", "dur": 200}]},
                            {"start": 6000, "end": 8000, "text": "{B|びー}", "plain": "B",
                             "actor": "乙", "units": [{"base": "B", "furi": "びー", "dur": 200}]},
                            {"start": 10000, "end": 12000, "text": "{C|しー}", "plain": "C",
                             "actor": "乙", "units": [{"base": "C", "furi": "しー", "dur": 200}]},
                        ],
                    }],
                },
            },
        }
        # 先把 C (idx=2) 转入新组「对唱」，再把 B (idx=1) 转入「对唱」，应自动按时间排成 [B, C]
        r1 = alignment.move_lines_to_group(project, 0, [2], "对唱")
        self.assertEqual(r1["moved"], 1)
        self.assertEqual(r1["target_name"], "对唱")
        r2 = alignment.move_lines_to_group(project, 0, [1], "对唱")
        self.assertEqual(r2["moved"], 1)

        align_pages = project["artifacts"]["align"]["pages"]
        self.assertEqual([p["name"] for p in align_pages], ["主词", "对唱"])
        self.assertEqual([l["plain"] for l in align_pages[0]["lines"]], ["A"])
        self.assertEqual([l["plain"] for l in align_pages[1]["lines"]], ["B", "C"])
        self.assertEqual(align_pages[1]["lines"][0]["units"][0]["furi"], "びー")
        self.assertEqual(align_pages[1]["lines"][0]["actor"], "乙")

        lp0, lp1 = project["lyrics"]["pages"]
        self.assertEqual(lp0["original"], "[00:01.00]A")
        self.assertEqual(lp0["translation"], "译A")
        self.assertEqual(lp1["original"], "[00:06.00]B\n[00:10.00]C")
        self.assertEqual(lp1["translation"], "译B\n译C")
        self.assertEqual([v["plain"] for v in lp1["verbatim"]], ["B", "C"])

        rp0, rp1 = project["artifacts"]["reading"]["pages"]
        self.assertEqual(rp0["text"], "[00:01.00]{A|えー}")
        self.assertEqual(rp1["text"], "[00:06.00]{B|びー}\n[00:10.00]{C|しー}")

    def test_move_lines_to_group_remaps_anchors_updates_reading_and_cleans_empty_group(self) -> None:
        from core import alignment

        project = {
            "lyrics": {
                "raw": "[00:01.00]A\n[00:05.00]B",
                "pages": [
                    {"name": "主词", "original": "[00:01.00]A\n[00:05.00]B",
                     "translation": "译A\n译B", "combined": ""},
                    {"name": "和声", "original": "[00:03.00]H",
                     "translation": "译H", "combined": ""},
                    {"name": "尾声", "original": "[00:20.00]E",
                     "translation": "译E", "combined": ""},
                ],
            },
            "page_style_groups": {"主词": "K1/K2", "和声": "和声", "尾声": "K3/K4"},
            "manual_anchors": {"0:0": 1000, "0:1": 5000, "1:0": 3000, "2:0": 20000},
            "artifacts": {
                "reading": {
                    "text": "[00:01.00]{A|えー}\n[00:05.00]{B|びー}",
                    "rubies": 3,
                    "pages": [
                        {"name": "主词", "text": "[00:01.00]{A|えー}\n[00:05.00]{B|びー}"},
                        {"name": "和声", "text": "[00:03.00]{H|えいち}"},
                        {"name": "尾声", "text": "[00:20.00]{E|いー}"},
                    ],
                },
                "align": {
                    "pages": [
                        {"name": "主词", "lines": [
                            {"start": 1000, "end": 2500, "text": "{A|えー}", "plain": "A", "units": []},
                            {"start": 5000, "end": 7000, "text": "{B|びー}", "plain": "B", "units": []},
                        ]},
                        {"name": "和声", "lines": [
                            {"start": 3000, "end": 4500, "text": "{H|えいち}", "plain": "H", "units": []},
                        ]},
                        {"name": "尾声", "lines": [
                            {"start": 20000, "end": 22000, "text": "{E|いー}", "plain": "E", "units": []},
                        ]},
                    ],
                },
            },
        }
        # 把「和声」唯一一行移回「主词」：按时间排成 [A, H, B]，空分组「和声」应被自动清理，
        # 「尾声」页号应由 2 顺移到 1，manual_anchors 同步重映射。
        res = alignment.move_lines_to_group(project, 1, [0], "主词")
        self.assertEqual(res["moved"], 1)
        self.assertEqual(res["removed_empty_group"], "和声")
        self.assertEqual(res["target_page_idx"], 0)
        self.assertEqual([p["name"] for p in project["artifacts"]["align"]["pages"]], ["主词", "尾声"])
        self.assertEqual([p["name"] for p in project["lyrics"]["pages"]], ["主词", "尾声"])
        self.assertEqual([p["name"] for p in project["artifacts"]["reading"]["pages"]], ["主词", "尾声"])
        self.assertNotIn("和声", project["page_style_groups"])
        self.assertEqual(project["page_style_groups"]["尾声"], "K3/K4")
        self.assertEqual(
            project["manual_anchors"],
            {"0:0": 1000, "0:1": 3000, "0:2": 5000, "1:0": 20000},
        )
        self.assertEqual(
            project["artifacts"]["reading"]["text"],
            "[00:01.00]{A|えー}\n[00:03.00]{H|えいち}\n[00:05.00]{B|びー}",
        )
        self.assertEqual(project["artifacts"]["reading"]["rubies"], 4)

        # 主词页即使全部移空也不会被删除
        res2 = alignment.move_lines_to_group(project, 0, [0, 1, 2], "尾声")
        self.assertEqual(res2["removed_empty_group"], "")
        self.assertEqual([p["name"] for p in project["artifacts"]["align"]["pages"]], ["主词", "尾声"])

    def test_translation_line_count_matches_translation_map_with_timestamp_blanks(self) -> None:
        from core import template

        project = {
            "lyrics": {
                "pages": [{
                    "name": "主词",
                    "original": "[00:01.00]A\n[00:04.00]\n[00:05.00]B\n",
                    "translation": "[00:01.00]译A\n[00:04.00]占位\n[00:05.00]译B\n",
                    "combined": "",
                }],
            },
            "artifacts": {
                "align": {
                    "pages": [{
                        "name": "主词",
                        "lines": [
                            {"start": 1000, "end": 3000, "text": "A", "plain": "A", "units": []},
                            {"start": 5000, "end": 7000, "text": "B", "plain": "B", "units": []},
                        ],
                    }],
                },
            },
        }
        tmap = template.translation_map(project)
        self.assertEqual(template.translation_line_count(project), len(tmap))
        self.assertEqual(tmap, {(0, 0): "译A", (0, 1): "译B"})


class LineOpsCoreTests(unittest.TestCase):
    def _sample_project(self) -> dict:
        return {
            "lyrics": {
                "raw": "[00:01.00]薄紅\n[00:04.00]空へ",
                "pages": [
                    {
                        "name": "主词",
                        "original": "[00:01.00]薄紅\n[00:04.00]空へ",
                        "translation": "淡红\n向天空",
                        "combined": "",
                        "verbatim": [],
                    },
                    {
                        "name": "和声",
                        "original": "[00:02.00]ああ",
                        "translation": "啊",
                        "combined": "",
                        "verbatim": [],
                    },
                ],
            },
            "artifacts": {
                "reading": {
                    "text": "{薄|うす}{紅|べに}\n{空|そら}へ",
                    "rubies": 3,
                    "pages": [
                        {"name": "主词", "text": "{薄|うす}{紅|べに}\n{空|そら}へ"},
                        {"name": "和声", "text": "ああ"},
                    ],
                },
                "align": {
                    "created": 0.0,
                    "pages": [
                        {
                            "name": "主词",
                            "lines": [
                                {
                                    "start": 1000,
                                    "end": 3000,
                                    "text": "{薄|うす}{紅|べに}",
                                    "plain": "薄紅",
                                    "units": [
                                        {"base": "薄", "furi": "う", "dur": 40},
                                        {"base": "", "furi": "す", "marker": "#|", "dur": 30},
                                        {"base": "", "furi": "", "dur": 50},
                                        {"base": "紅", "furi": "べに", "dur": 80},
                                    ],
                                },
                                {
                                    "start": 4000,
                                    "end": 6000,
                                    "text": "{空|そら}へ",
                                    "plain": "空へ",
                                    "units": [
                                        {"base": "空", "furi": "そら", "dur": 120},
                                        {"base": "へ", "furi": "", "dur": 80},
                                    ],
                                },
                            ],
                        },
                        {
                            "name": "和声",
                            "lines": [
                                {
                                    "start": 2000,
                                    "end": 3000,
                                    "text": "ああ",
                                    "plain": "ああ",
                                    "units": [{"base": "あ", "furi": "", "dur": 50},
                                              {"base": "あ", "furi": "", "dur": 50}],
                                },
                            ],
                        },
                    ],
                },
            },
            "manual_anchors": {"0:1": 4000},
            "page_style_groups": {"和声": "grp-1"},
        }

    def test_units_to_annotated_text_and_k_unit_groups_protect_continuation(self) -> None:
        from core import alignment, timing
        proj = self._sample_project()
        units = proj["artifacts"]["align"]["pages"][0]["lines"][0]["units"]
        self.assertEqual(alignment.units_to_annotated_text(units), "{薄|うす}{紅|べに}")
        groups = alignment.k_unit_groups(units)
        self.assertEqual(len(groups), 3)
        self.assertEqual((groups[0]["start_idx"], groups[0]["end_idx"]), (0, 2))
        self.assertEqual(groups[0]["dur_cs"], 70)
        self.assertEqual(groups[0]["furi"], "うす")
        self.assertTrue(groups[1]["is_blank"])
        self.assertEqual(groups[2]["text"], "紅")

        # 真实 timing.line_to_units 输出使用 base == "#" 表示续读
        real_units = timing.line_to_units("{寝|ね}そべる{道|みち}で{泳|およ}いだ{空|そら}に")
        for u, d in zip(real_units, [30, 36, 30, 28, 24, 36, 60, 28, 32, 32, 18, 24, 24, 24]):
            u["dur"] = d
        annotated = alignment.units_to_annotated_text(real_units)
        self.assertIn("{道|みち}", annotated)
        self.assertIn("{泳|およ}", annotated)
        self.assertIn("{空|そら}", annotated)
        self.assertNotIn("#", alignment.plain_text(annotated))
        real_groups = alignment.k_unit_groups(real_units)
        self.assertEqual(len(real_groups), 11)
        by_text = {g["text"]: g for g in real_groups}
        self.assertEqual(by_text["道"]["furi"], "みち")
        self.assertEqual(by_text["道"]["dur_cs"], 60)
        self.assertEqual(by_text["泳"]["furi"], "およ")
        self.assertEqual(by_text["空"]["furi"], "そら")
        self.assertNotIn("#", by_text)

        # 不允许从 base == "#" 的续读处切开汉字
        proj_real = self._sample_project()
        proj_real["artifacts"]["align"]["pages"][0]["lines"][0]["units"] = real_units
        res_bad = alignment.split_line_by_k_units(proj_real, 0, 0, [5])
        self.assertEqual(res_bad["created"], 0)

    def test_delete_lines_syncs_stores_and_cleans_empty_group(self) -> None:
        from core import alignment
        proj = self._sample_project()
        res = alignment.delete_lines(proj, 0, [0])
        self.assertEqual(res["deleted"], 1)
        self.assertEqual(len(proj["artifacts"]["align"]["pages"][0]["lines"]), 1)
        self.assertEqual(proj["manual_anchors"], {"0:0": 4000})
        self.assertIn("空へ", proj["lyrics"]["pages"][0]["original"])

        res2 = alignment.delete_lines(proj, 1, [0])
        self.assertEqual(res2["removed_empty_group"], "和声")
        self.assertEqual(len(proj["artifacts"]["align"]["pages"]), 1)
        self.assertNotIn("和声", proj["page_style_groups"])

    def test_insert_and_duplicate_lines(self) -> None:
        from core import alignment
        proj = self._sample_project()
        ins = alignment.insert_line(proj, 0, 0, after=True)
        self.assertEqual(ins["inserted_idx"], 1)
        mid = proj["artifacts"]["align"]["pages"][0]["lines"][1]
        self.assertEqual((mid["start"], mid["end"]), (3000, 4000))
        self.assertEqual(proj["manual_anchors"], {"0:2": 4000})

        dup = alignment.duplicate_lines(proj, 0, [0])
        self.assertEqual(dup["duplicated"], 1)
        self.assertEqual(dup["inserted_indices"], [1])
        self.assertEqual(len(proj["artifacts"]["align"]["pages"][0]["lines"]), 4)
        self.assertEqual(proj["manual_anchors"], {"0:3": 4000})

    def test_merge_lines_karaoke_and_make_continuous(self) -> None:
        from core import alignment
        proj = self._sample_project()
        res = alignment.merge_lines_karaoke(proj, 0, [0, 1])
        self.assertEqual(res["merged"], 2)
        lines = proj["artifacts"]["align"]["pages"][0]["lines"]
        self.assertEqual(len(lines), 1)
        self.assertEqual((lines[0]["start"], lines[0]["end"]), (1000, 6000))
        self.assertIn("薄紅", lines[0]["plain"])
        self.assertIn("空へ", lines[0]["plain"])
        # 1000ms gap between 3000 and 4000 inserts dur=100 blank unit
        self.assertTrue(any(u.get("dur") == 100 and u.get("base") == "" for u in lines[0]["units"]))

        proj2 = self._sample_project()
        adj_end = alignment.make_times_continuous(proj2, 0, [0, 1], mode="end")
        self.assertEqual(adj_end["adjusted"], 1)
        self.assertEqual(proj2["artifacts"]["align"]["pages"][0]["lines"][0]["end"], 4000)

        proj3 = self._sample_project()
        adj_start = alignment.make_times_continuous(proj3, 0, [0, 1], mode="start")
        self.assertEqual(adj_start["adjusted"], 1)
        self.assertEqual(proj3["artifacts"]["align"]["pages"][0]["lines"][1]["start"], 3000)

    def test_split_line_by_k_units_trims_blanks_and_preserves_continuation(self) -> None:
        from core import alignment
        proj = self._sample_project()
        # cut=1 is inside #| continuation group -> rejected; cut=3 starts 紅 -> valid
        res_bad = alignment.split_line_by_k_units(proj, 0, 0, [1])
        self.assertEqual(res_bad["created"], 0)

        res = alignment.split_line_by_k_units(
            proj, 0, 0, [3], translations=["淡", "红"], trim_boundary_blanks=True)
        self.assertEqual(res["created"], 2)
        lines = proj["artifacts"]["align"]["pages"][0]["lines"]
        self.assertEqual(len(lines), 3)
        self.assertEqual((lines[0]["start"], lines[0]["end"]), (1000, 1700))
        self.assertEqual((lines[1]["start"], lines[1]["end"]), (2200, 3000))
        self.assertEqual(lines[0]["plain"], "薄")
        self.assertEqual(lines[1]["plain"], "紅")
        self.assertEqual(proj["manual_anchors"], {"0:2": 4000})


class NoTranslationStyleFallbackTests(unittest.TestCase):
    def test_default_and_legacy_main_group_resolve_no_trans_styles(self) -> None:
        from core import settings

        self.assertEqual(
            settings.DEFAULT_STYLE_GROUPS["主词"]["no_trans_styles"],
            ["K1无翻译", "K2无翻译"],
        )
        legacy_groups = {
            "主词": {
                "mode": "dual",
                "styles": ["K1", "K2"],
                "no_trans_styles": [],
                "trans_styles": ["K1翻译", "K2翻译"],
                "countdown": True,
            },
        }
        resolved = settings.resolve_style_group(
            "主词", 0, legacy_groups, with_translation=False)
        self.assertIsNotNone(resolved)
        self.assertEqual(resolved["styles"], ["K1无翻译", "K2无翻译"])
        self.assertEqual(resolved["trans_styles"], [])

    def test_project_track_bindings_respects_project_translation_disabled(self) -> None:
        from core import settings, template

        legacy_cfg = {
            "style_groups": {
                "主词": {
                    "mode": "dual",
                    "styles": ["K1", "K2"],
                    "no_trans_styles": [],
                    "trans_styles": ["K1翻译", "K2翻译"],
                    "countdown": True,
                },
            },
        }
        proj = {
            "translation": {"enabled": False},
            "lyrics": {"pages": [{"name": "主词", "original": "A"}]},
        }
        with mock.patch.object(settings, "load", return_value=legacy_cfg):
            bindings = template.project_track_bindings(proj)
        self.assertEqual(len(bindings), 1)
        self.assertEqual(bindings[0]["styles"], ["K1无翻译", "K2无翻译"])
        self.assertEqual(bindings[0]["trans_styles"], [])

    def test_template_no_trans_styles_and_clone_matching_base(self) -> None:
        from core import alignment, assfile, template

        tpl = assfile.load(alignment.TEMPLATE)
        k1_nt = tpl.style("K1无翻译")
        k2_nt = tpl.style("K2无翻译")
        self.assertIsNotNone(k1_nt)
        self.assertIsNotNone(k2_nt)
        self.assertEqual((k1_nt.values["Alignment"], k1_nt.values["MarginV"], k1_nt.values["Fontsize"]),
                         ("1", "220", "125"))
        self.assertEqual((k2_nt.values["Alignment"], k2_nt.values["MarginV"], k2_nt.values["Fontsize"]),
                         ("3", "40", "125"))

        # 当文档缺少 K2无翻译 时，应从 K2 克隆而非 K1
        doc = assfile.AssFile()
        doc.styles = [tpl.style("K1").clone("K1"), tpl.style("K2").clone("K2")]
        added = template._ensure_bound_styles(doc, {"K2无翻译"}, set(), lambda _m: None)
        self.assertEqual(added, ["K2无翻译"])
        cloned = doc.style("K2无翻译")
        self.assertIsNotNone(cloned)
        self.assertEqual(cloned.values["Alignment"], "3")
        self.assertEqual(cloned.values["MarginR"], "340")

    def test_singer_color_lua_parses_quoted_keys_and_no_trans_styles(self) -> None:
        from pathlib import Path
        import tempfile
        from core import assfile, template

        lua_path = Path(__file__).resolve().parent.parent / "tools" / "automation" / "autoload" / "演唱者卡上色.lua"
        lua_text = lua_path.read_text(encoding="utf-8-sig")
        self.assertIn("K1无翻译", lua_text)
        self.assertIn("K2无翻译", lua_text)
        self.assertIn('%[%s*"([^"]-)"%s*%]', lua_text)

        info = template.toolchain_info()
        if not info.get("ok"):
            self.skipTest("aegisub-cli 不可用，跳过实跑 Lua 测试")

        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            src = work / "in.ass"
            dst = work / "out.ass"
            src.write_text(
                "\n".join([
                    "[Script Info]",
                    "ScriptType: v4.00+",
                    "PlayResX: 1920",
                    "PlayResY: 1080",
                    "",
                    "[V4+ Styles]",
                    "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
                    "Style: Default,Microsoft YaHei,70,&H00FFFFFF,&H000000FF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,2,2,2,10,10,10,1",
                    "Style: K1无翻译,Microsoft YaHei,125,&H00FFFFFF,&H000000FF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,2,2,1,340,30,220,1",
                    "Style: 演唱者,Microsoft YaHei,60,&H00FFFFFF,&H000000FF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,2,2,7,40,40,40,1",
                    "",
                    "[Events]",
                    "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
                    'Comment: 0,0:00:00.00,0:00:00.00,Default,,0,0,0,code once,remember("color_table", {["大神澪"]="&H3F23C2&",["AZKi"]="&H8936FA&"}); remember("style_table", {["K1无翻译"]=true});',
                    "Dialogue: 0,0:00:01.00,0:00:03.00,K1无翻译,,0,0,0,karaoke,{\\-大神澪}{\\k100}あ{\\-AZKi}{\\k100}い",
                    "Dialogue: 0,0:00:00.00,0:00:04.00,演唱者,,0,0,0,karaoke,{\\k1}{\\-大神澪}●大神澪● {\\k1}{\\-AZKi}●AZKi●",
                ]) + "\n",
                encoding="utf-8-sig",
            )
            singer_lua = template._patched_singer(Path(info["automation"]), work)
            self.assertIsNotNone(singer_lua)
            template._run_cli(
                Path(info["cli"]), singer_lua, src, dst,
                template.SINGER_MACRO, lambda _m: None, lambda: False,
            )
            out_doc = assfile.load(dst)
            card_texts = "\n".join(ev.text for ev in out_doc.events if ev.style == "演唱者" and not ev.comment)
            self.assertIn("&H3F23C2&", card_texts)
            self.assertIn("&H8936FA&", card_texts)

    def test_singer_color_lua_excludes_card_style_from_style_table_tracks(self) -> None:
        from pathlib import Path
        import tempfile
        from core import assfile, template

        info = template.toolchain_info()
        if not info.get("ok"):
            self.skipTest("aegisub-cli 不可用，跳过实跑 Lua 测试")

        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            src = work / "in.ass"
            dst = work / "out.ass"
            src.write_text(
                "\n".join([
                    "[Script Info]",
                    "ScriptType: v4.00+",
                    "PlayResX: 1920",
                    "PlayResY: 1080",
                    "",
                    "[V4+ Styles]",
                    "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
                    "Style: Default,Microsoft YaHei,70,&H00FFFFFF,&H000000FF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,2,2,2,10,10,10,1",
                    "Style: K1无翻译,Microsoft YaHei,125,&H00FFFFFF,&H000000FF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,2,2,1,340,30,220,1",
                    "Style: 演唱者,Microsoft YaHei,60,&H00FFFFFF,&H000000FF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,2,2,7,40,40,40,1",
                    "",
                    "[Events]",
                    "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
                    'Comment: 0,0:00:00.00,0:00:00.00,Default,,0,0,0,code once,remember("color_table", {["IVI"]="&HDAB9EC&",["SUA"]="&H10E5E2&"}); remember("style_table", {["K1无翻译"]=true,["演唱者"]=true});',
                    "Dialogue: 0,0:00:05.00,0:00:10.00,K1无翻译,IVI,0,0,0,karaoke,{\\k500}{\\-IVI}あ",
                    "Comment: 0,0:00:00.00,0:00:20.00,演唱者,,0,0,0,karaoke,{\\k1}{\\-IVI}●IVI● {\\k1}{\\-SUA}●SUA●",
                ]) + "\n",
                encoding="utf-8-sig",
            )
            singer_lua = template._patched_singer(Path(info["automation"]), work)
            self.assertIsNotNone(singer_lua)
            template._run_cli(
                Path(info["cli"]), singer_lua, src, dst,
                template.SINGER_MACRO, lambda _m: None, lambda: False,
            )
            out_doc = assfile.load(dst)
            mains = [ev for ev in out_doc.events if ev.style == "演唱者" and not ev.comment and ev.layer == 1]
            self.assertEqual(len(mains), 1)
            text = mains[0].text
            self.assertNotIn(r"\t(0,10,", text)
            self.assertNotIn(r"\t(11,20,", text)
            self.assertIn(r"{\1c&HDAB9EC&\3c&HB6B6B6&", text)
            self.assertIn(r"{\1c&H10E5E2&\3c&HB6B6B6&", text)
            self.assertIn(r"\t(4850,5000,\1c&HDAB9EC&\3c&HFFFFFF&)", text)
            self.assertIn(r"\t(9850,10000,\1c&HDAB9EC&\3c&HB6B6B6&)", text)


class MultiSingerBoundaryAndFunctionalStyleTests(unittest.TestCase):
    def test_inline_fx_tag_follows_k_tag_preventing_left_shift(self) -> None:
        from core import template

        units = [
            {"base": "キ", "furi": "", "dur": 20, "actor": "Pink"},
            {"base": "ミ", "furi": "", "dur": 20, "actor": "Pink"},
            {"base": "は", "furi": "", "dur": 20, "actor": "Pink"},
            {"base": "わ", "furi": "", "dur": 20, "actor": "Yellow"},
        ]
        out = template.units_to_karaoke_text_actors(units)
        self.assertEqual(
            out,
            r"{\k20}{\-Pink}キ{\k20}ミ{\k20}は{\k20}{\-Yellow}わ",
        )

    def test_partial_actor_annotation_does_not_overwrite_whole_line(self) -> None:
        from core import singers

        line = {
            "units": [
                {"base": "薄", "furi": "", "dur": 20, "actor": "AZKi"},
                {"base": "紅", "furi": "", "dur": 20, "actor": "AZKi"},
                {"base": "が", "furi": "", "dur": 20},
                {"base": "降", "furi": "", "dur": 20},
            ],
        }
        singers.normalize_line_actors(line, default="")
        self.assertFalse(line.get("actor"))
        self.assertEqual(line["units"][0].get("actor"), "AZKi")
        self.assertEqual(line["units"][1].get("actor"), "AZKi")
        self.assertNotIn("actor", line["units"][2])
        self.assertNotIn("actor", line["units"][3])

    def test_apply_project_styles_overlays_global_functional_style(self) -> None:
        from core import alignment, assfile, styles as style_lib, template

        doc = assfile.load(alignment.TEMPLATE)
        intro_override = {k: str(doc.style("Intro").values.get(k, "0")) for k in assfile.STYLE_FIELDS}
        intro_override["Name"] = "Intro"
        intro_override["Fontsize"] = "111"
        with mock.patch.object(style_lib, "load_library", return_value=[intro_override]):
            changed = template.apply_project_styles(doc, {})
        self.assertIn("Intro", changed)
        self.assertEqual(doc.style("Intro").values["Fontsize"], "111")


class ProjectStorageOptimizationTests(unittest.TestCase):
    def test_storage_stats_and_cleanup_preserve_core_and_exports(self) -> None:
        from core import preview, projects

        self.assertEqual(preview.PROXY_GOP, 30)
        self.assertEqual(preview.PROXY_CRF, 27)
        self.assertEqual(projects.format_bytes(512), "512 B")
        self.assertEqual(projects.format_bytes(2048), "2.0 KB")
        self.assertEqual(projects.format_bytes(5 * 1024 * 1024), "5.0 MB")

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "projects"
            p1 = root / "p1"
            p2 = root / "p2"
            for p in (p1, p2):
                (p / "work" / "mili" / "project" / "assets").mkdir(parents=True)
                (p / "work" / "mili" / "home" / "cache").mkdir(parents=True)
                (p / "work" / "preview").mkdir(parents=True)
                (p / "work" / "audio").mkdir(parents=True)
                (p / "project.json").write_text(json.dumps({
                    "id": p.name,
                    "meta": {"title": p.name},
                    "source": {"video": "video.mp4"},
                    "cover": "cover.jpg",
                }), encoding="utf-8")
                (p / "video.mp4").write_bytes(b"V" * 1000)
                (p / "cover.jpg").write_bytes(b"C" * 100)
                (p / "export_out.mkv").write_bytes(b"E" * 500)
                (p / "work" / "audio" / "vocals.flac").write_bytes(b"A" * 300)
                (p / "work" / "main.ass").write_bytes(b"M" * 200)
                (p / "work" / "mili" / "alignment.json").write_bytes(b"J" * 50)
                # 可清理缓存
                (p / "work" / "mili" / "project" / "assets" / "dup.mp4").write_bytes(b"D" * 2000)
                (p / "work" / "mili" / "home" / "cache" / "em.npz").write_bytes(b"N" * 400)
                (p / "work" / "preview" / "proxy.mp4").write_bytes(b"P" * 1200)
                (p / "work" / "pcm48.raw").write_bytes(b"R" * 600)
                (p / "work" / "templated.ass").write_bytes(b"T" * 150)

            with mock.patch.object(projects, "PROJECTS", root):
                st = projects.storage_stats("p1")
                self.assertEqual(st["export_bytes"], 500)
                self.assertEqual(st["cleanable_bytes"], 2000 + 400 + 1200 + 600 + 150)
                self.assertGreater(st["core_bytes"], 1000 + 100 + 300 + 200 + 50)
                self.assertEqual(st["total_bytes"], st["core_bytes"] + st["cleanable_bytes"] + st["export_bytes"])

                res = projects.cleanup_cache("p1")
                self.assertEqual(res["freed_bytes"], 2000 + 400 + 1200 + 600 + 150)
                self.assertTrue((p1 / "video.mp4").is_file())
                self.assertTrue((p1 / "cover.jpg").is_file())
                self.assertTrue((p1 / "export_out.mkv").is_file())
                self.assertTrue((p1 / "work" / "audio" / "vocals.flac").is_file())
                self.assertTrue((p1 / "work" / "main.ass").is_file())
                self.assertTrue((p1 / "work" / "mili" / "alignment.json").is_file())
                self.assertFalse((p1 / "work" / "mili" / "project").exists())
                self.assertFalse((p1 / "work" / "preview").exists())
                self.assertFalse((p1 / "work" / "pcm48.raw").exists())
                self.assertFalse((p1 / "work" / "templated.ass").exists())

                batch = projects.cleanup_all_caches()
                self.assertEqual(batch["projects"], 2)
                self.assertEqual(batch["freed_bytes"], 2000 + 400 + 1200 + 600 + 150)
                self.assertEqual(projects.storage_stats("p2")["cleanable_bytes"], 0)

                summary = projects.project_summary("p1")
                self.assertEqual(summary["video_type"], "本地")
                self.assertTrue(summary["video_ready"])
                self.assertEqual(summary["video_bytes"], 1000)
                self.assertTrue(summary["vocals_ready"])
                self.assertEqual(summary["export_count"], 1)

                exp_res = projects.cleanup_exports("p1")
                self.assertEqual(exp_res["removed_files"], 1)
                self.assertEqual(exp_res["freed_bytes"], 500)
                self.assertFalse((p1 / "export_out.mkv").exists())
                self.assertTrue((p1 / "video.mp4").is_file())
                self.assertTrue((p1 / "work" / "main.ass").is_file())

    def test_storage_setting_default_and_roundtrip(self) -> None:
        from core import settings

        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "settings.json"
            with mock.patch.object(settings, "SETTINGS_PATH", cfg):
                self.assertTrue(settings.load_storage()["auto_clean_after_render"])
                data = settings.load()
                data["storage"] = {"auto_clean_after_render": False}
                settings.save(data)
                self.assertFalse(settings.load_storage()["auto_clean_after_render"])


if __name__ == "__main__":
    unittest.main()
