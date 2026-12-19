"""异形视频 16:9 画布：分辨率计算与 SAR/旋转边界回归测试。"""
from __future__ import annotations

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

from core import aspect  # noqa: E402


class AspectGeometryTests(unittest.TestCase):
    def test_16_9_inputs_take_fast_path(self) -> None:
        for w, h in ((1920, 1080), (1280, 720), (2560, 1440), (3840, 2160),
                     (1366, 768)):
            with self.subTest(w=w, h=h):
                p = aspect.plan_canvas(w, h)
                self.assertFalse(p.needs_adapt)
                self.assertTrue(p.square_pixels)
                self.assertEqual((p.target_w, p.target_h), (w, h))
                self.assertEqual(aspect.build_filter(p), "")

    def test_ultrawide_pads_top_bottom_dynamically(self) -> None:
        p = aspect.plan_canvas(2560, 1080)
        self.assertTrue(p.needs_adapt)
        self.assertEqual((p.target_w, p.target_h), (2560, 1440))
        self.assertEqual((p.inner_w, p.inner_h), (2560, 1080))
        self.assertIn("pad=2560:1440:(ow-iw)/2:(oh-ih)/2:black",
                      aspect.build_filter(p))
        p4k = aspect.plan_canvas(3840, 1600)
        self.assertEqual((p4k.target_w, p4k.target_h), (3840, 2160))

    def test_4_3_square_and_portrait_get_pillarboxes(self) -> None:
        for (w, h), expected in (
                ((1440, 1080), (1920, 1080)),
                ((1080, 1080), (1920, 1080)),
                ((1080, 1920), (3414, 1920)),
                ((960, 720), (1280, 720))):
            with self.subTest(w=w, h=h):
                p = aspect.plan_canvas(w, h)
                self.assertTrue(p.needs_adapt)
                self.assertEqual((p.target_w, p.target_h), expected)
                self.assertEqual((p.target_w, p.target_h),
                                 (p.target_w // 2 * 2, p.target_h // 2 * 2))
                self.assertIn("setsar=1", aspect.build_filter(p))

    def test_odd_pixels_round_to_even_canvas(self) -> None:
        p = aspect.plan_canvas(2561, 1080)
        self.assertEqual((p.target_w, p.target_h), (2562, 1442))
        self.assertGreaterEqual(p.target_w, p.display_w)
        self.assertGreaterEqual(p.target_h, p.display_h)
        p2 = aspect.plan_canvas(1001, 400)
        self.assertEqual((p2.target_w, p2.target_h), (1002, 564))
        self.assertEqual((p2.target_w % 2, p2.target_h % 2), (0, 0))

    def test_sar_is_used_for_real_display_size(self) -> None:
        self.assertEqual(aspect.display_dimensions(1440, 1080, sar="4:3"),
                         (1920.0, 1080.0))
        # 非方形像素：虽然 DAR 是 16:9，仍要归一成方形像素（不跳过）
        p = aspect.plan_canvas(1440, 1080, sar="4:3", dar="16:9")
        self.assertFalse(p.square_pixels)
        self.assertTrue(p.needs_adapt)
        self.assertEqual((p.target_w, p.target_h), (1920, 1080))
        # DAR 回退（SAR 缺失/无效）
        dw, dh = aspect.display_dimensions(720, 480, sar="N/A", dar="16:9")
        self.assertAlmostEqual(dw / dh, 16 / 9, places=5)
        self.assertEqual(aspect.parse_ratio("n/a"), None)
        self.assertEqual(aspect.parse_ratio("0:1"), None)

    def test_playres_follows_display_dimensions(self) -> None:
        from core import render, template
        with mock.patch.object(render, "media_info", return_value={
                "width": 1440, "height": 1080,
                "display_width": 1920, "display_height": 1080,
                "canvas_width": 1920, "canvas_height": 1080}):
            w, h = template._target_play_res({}, {"play_res": [1920, 1080]},
                                             lambda _s: None)
        self.assertEqual((w, h), (1920, 1080))

    def test_rotation_swaps_display_dimensions(self) -> None:
        p = aspect.plan_canvas(1920, 1080, rotation=90)
        self.assertEqual((p.display_w, p.display_h), (1080.0, 1920.0))
        self.assertEqual((p.target_w, p.target_h), (3414, 1920))
        self.assertTrue(p.needs_adapt)
        self.assertEqual(aspect.plan_canvas(1920, 1080, rotation=-90).target_w, 3414)
        self.assertFalse(aspect.plan_canvas(1920, 1080, rotation=180).needs_adapt)
        # 竖着编码但旋转 90° 后显示 1920×1080：显示比已是 16:9，可走快速路径
        self.assertFalse(aspect.plan_canvas(1080, 1920, rotation=90).needs_adapt)


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"),
                     "需要 PATH 里的 ffmpeg/ffprobe")
class AspectAdaptationIntegrationTests(unittest.TestCase):
    def test_ensure_16x9_reencodes_4_3_and_probe_agrees(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "src_4x3.mp4"
            subprocess.run([
                "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                "-f", "lavfi", "-i", "testsrc2=size=160x120:rate=10",
                "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000",
                "-t", "0.6", "-c:v", "libx264", "-preset", "ultrafast",
                "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(src),
            ], check=True, capture_output=True, timeout=60)
            res = aspect.ensure_16x9(src)
            self.assertEqual(res["status"], "adapted")
            out = Path(res["path"])
            self.assertTrue(out.is_file())
            after = aspect.probe_video(out)
            self.assertEqual(after["width"] % 2, 0)
            self.assertEqual(after["height"] % 2, 0)
            self.assertLessEqual(
                abs(after["width"] / after["height"] - 16 / 9), 0.01)
            self.assertEqual(after["sample_aspect_ratio"], "1:1")
            self.assertFalse(aspect.plan_for_probe(after).needs_adapt)
            # 再检查原 16:9 输入不会重编码
            plain = Path(tmp) / "plain.mp4"
            subprocess.run([
                "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                "-f", "lavfi", "-i", "color=c=black:s=160x90:r=10",
                "-t", "0.3", "-c:v", "libx264", "-preset", "ultrafast",
                "-pix_fmt", "yuv420p", str(plain),
            ], check=True, capture_output=True, timeout=60)
            unchanged = aspect.ensure_16x9(plain)
            self.assertEqual(unchanged["status"], "unchanged")
            self.assertEqual(unchanged["path"], str(plain))


if __name__ == "__main__":
    unittest.main()