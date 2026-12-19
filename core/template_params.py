"""模板观感参数（1080p 基准）的纯函数：归一、分辨率缩放、clip pad、Lua 模板改写。

UI / settings.json 永远只存 1080p 基准值；真正写进 ASS 的数值由
scale = PlayResY / 1080 动态换算。非像素参数（数量 / 时间 / 比例 / 提亮）
不参与缩放。所有文字事件的像素参数集中在这个模块，方便单测和预览复用。
"""
from __future__ import annotations

import copy
import math
import re

BASE_PLAY_RES_Y = 1080.0


def _f(key, label, kind, default, lo=None, hi=None, step=None, hint=""):
    return {"key": key, "label": label, "kind": kind, "default": default,
            "lo": lo, "hi": hi, "step": step, "hint": hint}


# 每个字段既描述默认值（1080p 基准），也驱动参数编辑界面；kind=px 才会缩放。
FIELD_GROUPS = [
    {
        "page": "通用",
        "title": "通用",
        "fields": [
            _f("intro_slices", "Intro 渐变切片数", "int", 64, 1, 256, 1),
            _f("grad_slices", "歌手渐变切片数", "int", 8, 1, 64, 1),
            _f("default_color", "默认颜色", "color", "&H6D41DD&"),
            _f("secondary_color", "次填充色 (2c)", "color", "&H000000FF&"),
            _f("furigana_offset", "注音垂直偏移", "px", 18, -30, 40, 1),
            _f("left_edge_ratio", "左边缘缓动比例", "ratio", 0.3, 0.0, 0.5, 0.05),
            _f("right_edge_ratio", "右边缘缓动比例", "ratio", 0.2, 0.0, 0.5, 0.05),
            _f("base_lighten", "未唱提亮系数", "ratio", 0.9, 0.0, 1.0, 0.05),
            _f("fade_in_ms", "淡入时长", "int", 200, 0, 3000, 10),
            _f("fade_out_ms", "淡出时长", "int", 200, 0, 3000, 10),
            _f("wipe_right_px", "入场扫光右边界余量", "px", 104, 0, 400, 1),
            _f("wipe_left_px", "入场扫光左边界余量", "px", 4, 0, 200, 1),
            _f("line_scroll_px", "换行滚动位移", "px", 400, 0, 1200, 1),
            _f("progress_pad_px", "进度条左右外扩", "px", 5, 0, 100, 1),
            _f("sweep_ms", "扫光时长", "int", 300, 0, 2000, 10),
            _f("hold_ms", "停留时长", "int", 350, 0, 2000, 10),
        ],
    },
    {
        "page": "主词",
        "title": "主词",
        "fields": [
            _f("main_shadow_bord", "描边宽度", "px", 11, 0, 80, 0.5),
            _f("main_shadow_blur", "模糊半径", "px", 6, 0, 80, 0.5),
            _f("main_shadow_shad", "投影距离", "px", 0, 0, 80, 0.5),
            _f("main_shadow_fill_color", "1c 填充色", "color", "&H6D41DD&"),
            _f("main_shadow_fill_follow_singer", "跟随歌手色", "bool", True),
            _f("main_shadow_outline_color", "3c 描边色", "color", "&HFFFFFF&"),
            _f("main_shadow_outline_follow_singer", "跟随歌手色", "bool", True),
            _f("main_shadow_shadow_color", "4c 投影色", "color", "&H333333&"),
            _f("main_base_bord", "描边宽度", "px", 4.5, 0, 80, 0.5),
            _f("main_base_shad", "投影距离", "px", 2.5, 0, 80, 0.5),
            _f("main_base_fill_color", "1c 填充色", "color", "&HFFFFFF&"),
            _f("main_base_fill_follow_singer", "歌手色提亮", "bool", True),
            _f("main_base_outline_color", "3c 描边色", "color", "&H6F6F6F&"),
            _f("main_base_outline_follow_singer", "跟随歌手色", "bool", False),
            _f("main_base_shadow_color", "4c 投影色", "color", "&H333333&"),
            _f("main_overlay_bord", "描边宽度", "px", 4.5, 0, 80, 0.5),
            _f("main_overlay_shad", "投影距离", "px", 0, 0, 80, 0.5),
            _f("main_overlay_fill_color", "1c 填充色", "color", "&H6D41DD&"),
            _f("main_overlay_fill_follow_singer", "跟随歌手色", "bool", True),
            _f("main_overlay_outline_color", "3c 描边色", "color", "&HFFFFFF&"),
            _f("main_overlay_outline_follow_singer", "跟随歌手色", "bool", False),
            _f("main_overlay_shadow_color", "4c 投影色", "color", "&H333333&"),
        ],
    },
    {
        "page": "注音",
        "title": "注音",
        "fields": [
            _f("furi_link_main", "按比例联动主词", "bool", False),
            _f("furi_shadow_bord", "描边宽度", "px", 8, 0, 80, 0.5),
            _f("furi_shadow_blur", "模糊半径", "px", 4, 0, 80, 0.5),
            _f("furi_shadow_shad", "投影距离", "px", 0, 0, 80, 0.5),
            _f("furi_base_bord", "描边宽度", "px", 3, 0, 80, 0.5),
            _f("furi_base_shad", "投影距离", "px", 2.5, 0, 80, 0.5),
            _f("furi_overlay_bord", "描边宽度", "px", 3, 0, 80, 0.5),
            _f("furi_overlay_shad", "投影距离", "px", 2.5, 0, 80, 0.5),
            _f("furi_base_trans_bord", "描边宽度", "px", 0, 0, 80, 0.5),
            _f("furi_base_trans_shad", "投影距离", "px", 0, 0, 80, 0.5),
        ],
    },
    {
        "page": "翻译",
        "title": "翻译",
        "fields": [
            _f("trans_shadow_bord", "描边宽度", "px", 6, 0, 80, 0.5),
            _f("trans_shadow_blur", "模糊半径", "px", 4, 0, 80, 0.5),
            _f("trans_shadow_shad", "投影距离", "px", 3, 0, 80, 0.5),
            _f("trans_shadow_fill_color", "1c 填充色", "color", "&H6F6F6F&"),
            _f("trans_shadow_fill_follow_singer", "跟随歌手色", "bool", False),
            _f("trans_shadow_outline_color", "3c 描边色", "color", "&H6F6F6F&"),
            _f("trans_shadow_outline_follow_singer", "跟随歌手色", "bool", False),
            _f("trans_shadow_shadow_color", "4c 投影色", "color", "&H6F6F6F&"),
            _f("trans_base_bord", "描边宽度", "px", 6, 0, 80, 0.5),
            _f("trans_base_shad", "投影距离", "px", 0, 0, 80, 0.5),
            _f("trans_base_fill_color", "1c 填充色", "color", "&HF0F0F0&"),
            _f("trans_base_fill_follow_singer", "跟随歌手色", "bool", False),
            _f("trans_base_outline_color", "3c 描边色", "color", "&HFFFFFF&"),
            _f("trans_base_outline_follow_singer", "跟随歌手色", "bool", True),
        ],
    },
    {
        "page": "开场 / 特效",
        "title": "开场 / 特效",
        "fields": [
            _f("intro_bord", "描边宽度", "px", 8, 0, 80, 0.5),
            _f("intro_shad", "投影距离", "px", 4, 0, 80, 0.5),
            _f("intro_fill_color", "1c 填充色", "color", "&H6D41DD&"),
            _f("intro_fill_follow_singer", "跟随歌手色", "bool", True),
            _f("intro_outline_color", "3c 描边色", "color", "&HFFFFFF&"),
            _f("intro_outline_follow_singer", "跟随歌手色", "bool", False),
            _f("intro_shadow_color", "4c 投影色", "color", "&H333333&"),
            _f("sweep_bord", "主词描边宽度", "px", 4.5, 0, 80, 0.5),
            _f("sweep_furigana_bord", "注音描边宽度", "px", 2.5, 0, 80, 0.5),
            _f("sweep_fill_color", "1c 填充色", "color", "&H6D41DD&"),
            _f("sweep_fill_follow_singer", "跟随歌手色", "bool", True),
            _f("sweep_outline_color", "3c 描边色", "color", "&HFFFFFF&"),
            _f("sweep_outline_follow_singer", "跟随歌手色", "bool", False),
            _f("sweep_ms", "扫光时长", "int", 300, 0, 2000, 10),
            _f("hold_ms", "停留时长", "int", 350, 0, 2000, 10),
        ],
    },
]

DEFAULT_STYLE_PARAMS = {
    f["key"]: f["default"] for g in FIELD_GROUPS for f in g["fields"]
}
FIELD_BY_KEY = {f["key"]: f for g in FIELD_GROUPS for f in g["fields"]}
PX_KEYS = frozenset(k for k, f in FIELD_BY_KEY.items() if f["kind"] == "px")


def default_params() -> dict:
    """返回可变的 1080p 默认模板观感配置。"""
    return copy.deepcopy(DEFAULT_STYLE_PARAMS)


def _as_bool(value, fallback: bool) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    low = str(value).strip().lower()
    if low in ("1", "true", "yes", "on", "是"):
        return True
    if low in ("0", "false", "no", "off", "否"):
        return False
    return bool(fallback)


def _clamp(value, lo, hi):
    if lo is not None and value < lo:
        value = lo
    if hi is not None and value > hi:
        value = hi
    return value


def normalize_color(value, fallback: str) -> str:
    """接受 #RRGGBB / RRGGBB / &HBBGGRR& / &HAABBGGRR&，统一成 ASS 颜色。"""
    text = str(value or "").strip()
    m = re.fullmatch(r"#([0-9A-Fa-f]{6})", text)
    if m:
        rgb = m.group(1).upper()
        return "&H" + rgb[4:6] + rgb[2:4] + rgb[0:2] + "&"
    m = re.fullmatch(r"&[Hh]([0-9A-Fa-f]{6,8})&?", text)
    if m:
        return "&H" + m.group(1).upper() + "&"
    m = re.fullmatch(r"([0-9A-Fa-f]{6})", text)
    if m:
        rgb = m.group(1).upper()
        return "&H" + rgb[4:6] + rgb[2:4] + rgb[0:2] + "&"
    return str(fallback)


# v2 的 *_dynamic 开关 → 统一 *_follow_singer 字段。旧 settings.json 自动迁移，
# 新字段已存在时以新字段为准。
_LEGACY_FOLLOW_ALIASES = {
    "main_shadow_fill_dynamic": "main_shadow_fill_follow_singer",
    "main_shadow_outline_dynamic": "main_shadow_outline_follow_singer",
    "main_base_fill_dynamic": "main_base_fill_follow_singer",
    "main_overlay_fill_dynamic": "main_overlay_fill_follow_singer",
    "trans_base_outline_dynamic": "trans_base_outline_follow_singer",
    "intro_fill_dynamic": "intro_fill_follow_singer",
    "sweep_fill_dynamic": "sweep_fill_follow_singer",
}


def normalize_params(raw=None) -> dict:
    """只接受已登记的字段并夹到合法范围；缺失/坏值回退 1080p 默认值。

    旧工程 / 旧 settings.json 没有 template_style 字段时，本函数直接返回
    DEFAULT_STYLE_PARAMS，因此所有调用点都能自然回退。
    """
    src = raw if isinstance(raw, dict) else {}
    if src:
        migrated = None
        for old_key, new_key in _LEGACY_FOLLOW_ALIASES.items():
            if old_key in src and new_key not in src:
                if migrated is None:
                    migrated = dict(src)
                migrated[new_key] = src[old_key]
        if migrated is not None:
            src = migrated
    out = default_params()
    for key, spec in FIELD_BY_KEY.items():
        if key not in src:
            continue
        value = src.get(key)
        kind = spec["kind"]
        default = spec["default"]
        try:
            if kind == "color":
                out[key] = normalize_color(value, default)
            elif kind == "bool":
                out[key] = _as_bool(value, bool(default))
            elif kind == "int":
                out[key] = int(_clamp(int(float(value)), spec["lo"], spec["hi"]))
            elif kind == "px" or kind == "ratio":
                val = float(value)
                if not math.isfinite(val):
                    raise ValueError(value)
                out[key] = round(_clamp(val, spec["lo"], spec["hi"]), 4)
            else:
                if value in ("", None):
                    out[key] = default
        except (TypeError, ValueError):
            out[key] = copy.deepcopy(default)
    return out


def _linked(p: dict) -> dict:
    """furi_link_main 为真时，注音描边/模糊按主词比例联动（先于分辨率缩放）。"""
    if not p.get("furi_link_main"):
        return p
    p = copy.deepcopy(p)
    p["furi_shadow_bord"] = p["main_shadow_bord"] * 8.0 / 11.0
    p["furi_shadow_blur"] = p["main_shadow_blur"] * 4.0 / 6.0
    p["furi_base_bord"] = p["main_base_bord"] * 2.0 / 3.0
    p["furi_overlay_bord"] = p["main_overlay_bord"] * 2.0 / 3.0
    return p


def resolution_scale(play_res_y) -> float:
    """1080p 基准 → 目标画布高度的缩放因子（保留浮点精度）。"""
    try:
        value = float(play_res_y)
    except (TypeError, ValueError):
        value = BASE_PLAY_RES_Y
    if not math.isfinite(value) or value <= 0:
        value = BASE_PLAY_RES_Y
    return value / BASE_PLAY_RES_Y


def scaled_params(params=None, play_res_y=1080.0) -> dict:
    """返回按 PlayResY/1080 缩放后的运行期参数；输入仍为 1080p 基准值。"""
    p = _linked(normalize_params(params))
    scale = resolution_scale(play_res_y)
    out = copy.deepcopy(p)
    for key in PX_KEYS:
        out[key] = round(float(p[key]) * scale, 3)
    return out


# layer -> (bord key, blur key, 1080p 原始 pad 最小值)
CLIP_BASE_PADS = {
    "shadow": ("main_shadow_bord", "main_shadow_blur", 16),
    "base": ("main_base_bord", None, 5),
    "overlay": ("main_overlay_bord", None, 5),
    "base_trans": ("trans_base_bord", None, 6),
    "furigana_shadow": ("furi_shadow_bord", "furi_shadow_blur", 14),
    "furigana_base": ("furi_base_bord", None, 4),
    "furigana_base_trans": ("furi_base_trans_bord", None, 3),
    "furigana_overlay": ("furi_overlay_bord", None, 4),
    "intro": ("intro_bord", None, 4),
}


def clip_pads(params=None, play_res_y=1080.0, scaled: dict | None = None) -> dict:
    """每个带 clip 的层计算 pad，保证 pad >= 放大后的 (bord + blur)。

    base 值来自原模板 pad 的 1080p 基准（shadow=16、base/overlay=5、...），
    也随分辨率缩放；两者取大，避免高分辨率发光边缘被遮罩裁出竖纹。
    """
    sp = scaled if scaled is not None else scaled_params(params, play_res_y)
    scale = resolution_scale(play_res_y)
    out = {}
    for layer, (bord_key, blur_key, base_pad) in CLIP_BASE_PADS.items():
        stroke = float(sp.get(bord_key, 0) or 0)
        if blur_key:
            stroke += float(sp.get(blur_key, 0) or 0)
        needed = max(float(base_pad) * scale, stroke)
        out[layer] = max(1, int(math.ceil(round(needed, 6))))
    return out

# ------------------------------------------------------------------ Lua 改写
def _fmt(value) -> str:
    """Lua/ASS 数值格式：去尾零，不输出科学计数法。"""
    if isinstance(value, bool):
        return "1" if value else "0"
    try:
        number = float(value)
    except (TypeError, ValueError):
        return "0"
    text = f"{number:.4f}".rstrip("0").rstrip(".")
    if text in ("", "-0"):
        return "0"
    return text


def _set_num(text: str, tag: str, value) -> tuple[str, int]:
    """只替换 \\bord / \\blur / \\shad 的数值，不动其它文本。"""
    pat = re.compile(r"\\" + re.escape(tag) + r"(?![A-Za-z])-?[0-9.]+")
    out, count = pat.subn(lambda _m: "\\" + tag + _fmt(value), text, count=1)
    return out, count


def _raw_gradient(arg: str) -> str:
    """把 !lighten_color(<grad_color(...)>, factor)! 拆回 !grad_color(...)!。"""
    s = str(arg or "").strip()
    prefix = "!lighten_color("
    if not (s.startswith(prefix) and s.endswith(")!")):
        return s
    inner = s[len(prefix):-2]
    depth = 0
    for i, ch in enumerate(inner):
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        elif ch == "," and depth == 0:
            grad = inner[:i].strip()
            return ("!" + grad + "!") if grad else s
    return s


# (slot, follow_singer key, fixed colour key) —— 所有层的 1c / 3c 都带开关。
_COLOR_SLOTS = {
    "shadow": [
        ("1c", "main_shadow_fill_follow_singer", "main_shadow_fill_color"),
        ("3c", "main_shadow_outline_follow_singer", "main_shadow_outline_color"),
    ],
    "base": [
        ("1c", "main_base_fill_follow_singer", "main_base_fill_color"),
        ("3c", "main_base_outline_follow_singer", "main_base_outline_color"),
    ],
    "overlay": [
        ("1c", "main_overlay_fill_follow_singer", "main_overlay_fill_color"),
        ("3c", "main_overlay_outline_follow_singer", "main_overlay_outline_color"),
    ],
    "progress_shadow": [
        ("1c", "main_shadow_fill_follow_singer", "main_shadow_fill_color"),
        ("3c", "main_shadow_outline_follow_singer", "main_shadow_outline_color"),
    ],
    "progress_base": [
        ("1c", "main_base_fill_follow_singer", "main_base_fill_color"),
        ("3c", "main_base_outline_follow_singer", "main_base_outline_color"),
    ],
    "progress": [
        ("1c", "main_overlay_fill_follow_singer", "main_overlay_fill_color"),
        ("3c", "main_overlay_outline_follow_singer", "main_overlay_outline_color"),
    ],
    # 注音颜色统一复用主词同层配置（UI 不留任何颜色项）
    "furigana_shadow": [
        ("1c", "main_shadow_fill_follow_singer", "main_shadow_fill_color"),
        ("3c", "main_shadow_outline_follow_singer", "main_shadow_outline_color"),
    ],
    "furigana_base": [
        ("1c", "main_base_fill_follow_singer", "main_base_fill_color"),
        ("3c", "main_base_outline_follow_singer", "main_base_outline_color"),
    ],
    "furigana_overlay": [
        ("1c", "main_overlay_fill_follow_singer", "main_overlay_fill_color"),
        ("3c", "main_overlay_outline_follow_singer", "main_overlay_outline_color"),
    ],
    "furigana_base_trans": [
        ("1c", "main_base_fill_follow_singer", "main_base_fill_color"),
        ("3c", "main_base_outline_follow_singer", "main_base_outline_color"),
    ],
    "shadow_trans": [
        ("1c", "trans_shadow_fill_follow_singer", "trans_shadow_fill_color"),
        ("3c", "trans_shadow_outline_follow_singer", "trans_shadow_outline_color"),
    ],
    "base_trans": [
        ("1c", "trans_base_fill_follow_singer", "trans_base_fill_color"),
        ("3c", "trans_base_outline_follow_singer", "trans_base_outline_color"),
    ],
    "intro": [
        ("1c", "intro_fill_follow_singer", "intro_fill_color"),
        ("3c", "intro_outline_follow_singer", "intro_outline_color"),
    ],
    "sweep": [
        ("1c", "sweep_fill_follow_singer", "sweep_fill_color"),
        ("3c", "sweep_outline_follow_singer", "sweep_outline_color"),
    ],
    "sweep_furigana": [
        ("1c", "sweep_fill_follow_singer", "sweep_fill_color"),
        ("3c", "sweep_outline_follow_singer", "sweep_outline_color"),
    ],
}

_FOUR_C = {
    "shadow": "main_shadow_shadow_color",
    "base": "main_base_shadow_color",
    "overlay": "main_overlay_shadow_color",
    "progress_shadow": "main_shadow_shadow_color",
    "progress_base": "main_base_shadow_color",
    "progress": "main_overlay_shadow_color",
    "furigana_shadow": "main_shadow_shadow_color",
    "furigana_base": "main_base_shadow_color",
    "furigana_overlay": "main_overlay_shadow_color",
    "furigana_base_trans": "main_base_shadow_color",
    "shadow_trans": "trans_shadow_shadow_color",
    "intro": "intro_shadow_color",
}

# 开启 follow_singer 时，从哪里取该行的 grad_color 动态参数：
# 1c/3c 表示取该模板行原本的 1c/3c 参数；CENTER 表示非切片行使用中心渐变。
_DYNAMIC_ARG_FROM = {
    "shadow": {"1c": "1c", "3c": "1c"},
    "base": {"1c": "1c", "3c": "1c"},
    "overlay": {"1c": "1c", "3c": "1c"},
    "progress_shadow": {"1c": "1c", "3c": "1c"},
    "progress_base": {"1c": "1c", "3c": "1c"},
    "progress": {"1c": "1c", "3c": "1c"},
    "furigana_shadow": {"1c": "1c", "3c": "1c"},
    "furigana_base": {"1c": "1c", "3c": "1c"},
    "furigana_overlay": {"1c": "1c", "3c": "1c"},
    "furigana_base_trans": {"1c": "1c", "3c": "1c"},
    "shadow_trans": {"1c": "CENTER", "3c": "CENTER"},
    "base_trans": {"1c": "3c", "3c": "3c"},
    "intro": {"1c": "1c", "3c": "1c"},
    "sweep": {"1c": "1c", "3c": "1c"},
    "sweep_furigana": {"1c": "1c", "3c": "1c"},
}

# 这些行的 3c 是从 1c 的 lighten_color(grad_color(...), factor) 里拆出纯渐变。
_RAW_GRADIENT_3C = frozenset({
    "base", "progress_base", "furigana_base", "furigana_base_trans",
})

_NUM_TAG_MAP = {
    "intro": {"bord": "intro_bord", "shad": "intro_shad"},
    "shadow": {"bord": "main_shadow_bord", "blur": "main_shadow_blur",
               "shad": "main_shadow_shad"},
    "shadow_trans": {"bord": "trans_shadow_bord", "blur": "trans_shadow_blur",
                     "shad": "trans_shadow_shad"},
    "base": {"bord": "main_base_bord", "shad": "main_base_shad"},
    "base_trans": {"bord": "trans_base_bord", "shad": "trans_base_shad"},
    "overlay": {"bord": "main_overlay_bord", "shad": "main_overlay_shad"},
    "progress_shadow": {"bord": "main_shadow_bord", "blur": "main_shadow_blur",
                        "shad": "main_shadow_shad"},
    "progress_base": {"bord": "main_base_bord", "shad": "main_base_shad"},
    "progress": {"bord": "main_overlay_bord", "shad": "main_overlay_shad"},
    "furigana_shadow": {"bord": "furi_shadow_bord", "blur": "furi_shadow_blur",
                        "shad": "furi_shadow_shad"},
    "furigana_base": {"bord": "furi_base_bord", "shad": "furi_base_shad"},
    "furigana_base_trans": {"bord": "furi_base_trans_bord",
                            "shad": "furi_base_trans_shad"},
    "furigana_overlay": {"bord": "furi_overlay_bord",
                         "shad": "furi_overlay_shad"},
    "sweep": {"bord": "sweep_bord"},
    "sweep_furigana": {"bord": "sweep_furigana_bord"},
}

_BAND_PAD_LAYER = {
    "intro": "intro",
    "shadow": "shadow",
    "base": "base",
    "overlay": "overlay",
    "base_trans": "base_trans",
    "furigana_shadow": "furigana_shadow",
    "furigana_base": "furigana_base",
    "furigana_base_trans": "furigana_base_trans",
    "furigana_overlay": "furigana_overlay",
}


def _color_arg(text: str, slot: str) -> str | None:
    m = re.search(r"\\" + re.escape(slot) + r"([^\\}]*)", text)
    return m.group(1).strip() if m else None


def _dynamic_arg_for(name: str, slot: str, slot_args: dict) -> str | None:
    """返回开启「跟随歌手色」时该层该槽要写入的 !grad_color(...)! 表达式。"""
    source = _DYNAMIC_ARG_FROM.get(name, {}).get(slot)
    if source is None:
        return None
    if source == "CENTER":
        return "!grad_color($si, line, $center)!"
    arg = slot_args.get(source)
    if arg is None:
        return None
    if name in _RAW_GRADIENT_3C and slot == "3c":
        return _raw_gradient(arg)
    return arg


def _set_color_arg(text: str, slot: str, value: str) -> str:
    """把 \1c/3c/4c 的整段取值（固定 &H..& 或 !函数!）换掉，保留分隔空格。"""
    pat = re.compile(r"\\" + re.escape(slot) + r"([^\\}]*)")
    m = pat.search(text)
    if not m:
        return text
    old = m.group(1)
    tail = old[len(old.rstrip()):]
    return text[:m.start()] + "\\" + slot + value + tail + text[m.end():]


def _append_override(text: str, fragment: str) -> str:
    """在事件末尾的 override 块闭合 } 前追加一个 tag。"""
    if fragment in text:
        return text
    close = text.rfind("}")
    if close < 0:
        return text
    return text[:close] + " " + fragment + text[close:]


def _set_remember(text: str, key: str, literal: str) -> str:
    pat = re.compile(r'(remember\(\s*"' + re.escape(key)
                     + r'"\s*,\s*)(?:"[^"]*"|[^)]*?)(\s*\))')
    return pat.sub(lambda m: m.group(1) + literal + m.group(2), text, count=1)


def _replace_band_pads(text: str, pad: int) -> str:
    """band_l / band_r 的最后一个参数是 clip 外扩 pad；括号配对后替换。"""
    out = text
    pos = 0
    while True:
        m = re.search(r"band_[lr]\(", out[pos:])
        if not m:
            break
        start = pos + m.end() - 1  # '(' 的位置
        depth = 0
        i = start
        while i < len(out):
            if out[i] == "(":
                depth += 1
            elif out[i] == ")":
                depth -= 1
                if depth == 0:
                    break
            i += 1
        if i >= len(out):
            break
        inner = out[start + 1:i]
        depth = 0
        last_comma = -1
        for j, ch in enumerate(inner):
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
            elif ch == "," and depth == 0:
                last_comma = j
        if last_comma >= 0:
            new_inner = inner[:last_comma + 1] + str(pad)
            out = out[:start + 1] + new_inner + out[i:]
            pos = start + 1 + len(new_inner) + 1
        else:
            pos = i + 1
    return out


def apply_template_doc(doc, params=None, play_res_y=1080.0,
                       furigana_offset=None) -> dict:
    """把 1080p 配置按 play_res_y 缩放后写进 ASS 模板文档（原地修改）。

    返回 {"scale": float, "clip_pads": {...}, "changed_events": int}。
    自定义模板若缺少某个模板行，就只跳过该行，不报错。
    """
    p = normalize_params(params)
    if furigana_offset is not None:
        try:
            p["furigana_offset"] = _clamp(int(round(float(furigana_offset))),
                                          -30, 40)
        except (TypeError, ValueError):
            pass
    sp = scaled_params(p, play_res_y)
    pads = clip_pads(p, play_res_y, scaled=sp)
    scale = resolution_scale(play_res_y)
    changed = 0

    for ev in doc.events:
        if not getattr(ev, "comment", False):
            continue
        old = ev.text or ""
        text = old

        # --- code once 全局常量 ----------------------------------------
        if 'remember("intro_slices"' in text:
            text = _set_remember(text, "intro_slices", str(int(sp["intro_slices"])))
            text = _set_remember(text, "grad_slices", str(int(sp["grad_slices"])))
            text = _set_remember(text, "default_color", '"' + sp["default_color"] + '"')
            text = _set_remember(text, "furigana_offset", _fmt(sp["furigana_offset"]))
            text = _set_remember(text, "left_edge_ratio", _fmt(p["left_edge_ratio"]))
            text = _set_remember(text, "right_edge_ratio", _fmt(p["right_edge_ratio"]))
        if "function wipe_tag(" in text:
            text = re.sub(
                r"(local a, b = r \+ )([0-9.]+)(, l - )([0-9.]+)",
                lambda m: (m.group(1) + _fmt(sp["wipe_right_px"]) + m.group(3)
                           + _fmt(sp["wipe_left_px"])),
                text, count=1)
        # 所有 lighten_color 调用点（base / furi_base / furi_base_trans / progress_base）
        # 共用一个提亮系数；它不是像素参数，不随分辨率缩放。
        text = re.sub(r"(lighten_color\(.*?,\s*)[0-9.]+(\)!)",
                      lambda m: m.group(1) + _fmt(p["base_lighten"]) + m.group(2),
                      text)
        name = str(getattr(ev, "name", "") or "")

        # --- 时间 / 位移类（不按分辨率缩放）------------------------------
        if name in ("sweep", "sweep_furigana"):
            text = re.sub(
                r"sweep_char\(line, \$center, [^,]+, [^)]+\)",
                "sweep_char(line, $center, %s, %s)" % (
                    _fmt(sp["sweep_ms"]), _fmt(sp["hold_ms"])),
                text, count=1)
        if name == "line_scroll":
            text = re.sub(
                r"\$center([+-])[0-9.]+",
                lambda m: "$center" + m.group(1) + _fmt(sp["line_scroll_px"]),
                text)
        if name == "progress":
            text = re.sub(r"\$sleft\s*-\s*[0-9.]+",
                          "$sleft-" + _fmt(sp["progress_pad_px"]), text)
            text = re.sub(r"\$sright\s*\+\s*[0-9.]+",
                          "$sright+" + _fmt(sp["progress_pad_px"]), text)

        # --- \fad 与 \bord / \blur / \shad -----------------------------
        text = re.sub(r"\\fad\([^)]*\)",
                      lambda _m: "\\fad(" + _fmt(sp["fade_in_ms"]) + ","
                      + _fmt(sp["fade_out_ms"]) + ")", text)
        for tag, key in _NUM_TAG_MAP.get(name, {}).items():
            text, _n = _set_num(text, tag, sp[key])

        # --- clip 外扩 pad：>= bord + blur 且随分辨率缩放 ---------------
        layer = _BAND_PAD_LAYER.get(name)
        if layer and layer in pads:
            text = _replace_band_pads(text, pads[layer])

        # --- 1c / 3c 颜色：跟随歌手色 / 静态固定色 ------------------------
        slots = _COLOR_SLOTS.get(name, [])
        if slots:
            slot_args = {slot: _color_arg(text, slot) for slot, _, _ in slots}
            for slot, follow_key, color_key in slots:
                arg = slot_args.get(slot)
                if arg is None:
                    continue
                if bool(p.get(follow_key)):
                    # 从该行的 grad_color 原参数生成动态表达式（1c 提亮/3c 渐变）
                    use = _dynamic_arg_for(name, slot, slot_args) or arg
                else:
                    use = str(p.get(color_key) or arg)
                text = _set_color_arg(text, slot, use)

        # --- 4c：模板中有就替换，没有就补上（shad=0 时本来不可见）--------
        color4 = _FOUR_C.get(name)
        if color4:
            if _color_arg(text, "4c") is not None:
                text = _set_color_arg(text, "4c", str(p[color4]))
            else:
                text = _append_override(text, "\\4c" + str(p[color4]))

        # --- 2c 兼容槽：每个使用 \1c 的模板事件都带一声明 ---------------
        if "\\1c" in text and "\\2c" not in text:
            text = _append_override(text, "\\2c" + str(p["secondary_color"]))

        if text != old:
            ev.text = text
            changed += 1

    return {"scale": scale, "clip_pads": pads, "changed_events": changed}