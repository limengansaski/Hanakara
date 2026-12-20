"""本地全局 ASS 样式库目录：data/style_libraries/*.json。

一级「样式管理器」的“可用样式库目录”下拉框对应这里的多套库。
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from . import storage
from .assfile import STYLE_FIELDS, load as load_ass

LIBRARY_DIR = storage.DATA / "style_libraries"
LEGACY_PATH = storage.DATA / "style_library.json"
DEFAULT_NAME = "我的样式库"
DEFAULT_MAIN_FONT = "Microsoft YaHei"
DEFAULT_TRANS_FONT = "Microsoft YaHei"

_FONT_PACK_PROVIDER = None


def register_font_pack_provider(provider) -> None:
    """预留字体包扩展接口：注册返回 (main_font, trans_font) 或 {"main", "trans"} 的回调。"""
    global _FONT_PACK_PROVIDER
    _FONT_PACK_PROVIDER = provider


def resolve_default_fonts(font_pack: dict | None = None) -> tuple[str, str]:
    """解析新建样式组的默认 (主词字体, 翻译字体)，默认回退微软雅黑。"""
    raw = font_pack
    if raw is None and callable(_FONT_PACK_PROVIDER):
        try:
            raw = _FONT_PACK_PROVIDER()
        except Exception:  # noqa: BLE001
            raw = None
    if isinstance(raw, dict):
        main_f = str(raw.get("main") or "").strip() or DEFAULT_MAIN_FONT
        trans_f = str(raw.get("trans") or "").strip() or DEFAULT_TRANS_FONT
        return main_f, trans_f
    if isinstance(raw, (tuple, list)) and len(raw) >= 2:
        main_f = str(raw[0] or "").strip() or DEFAULT_MAIN_FONT
        trans_f = str(raw[1] or "").strip() or DEFAULT_TRANS_FONT
        return main_f, trans_f
    return DEFAULT_MAIN_FONT, DEFAULT_TRANS_FONT

_BAD_NAME = re.compile(r'[\\/:*?"<>|\s]+')


def _safe_name(name: str) -> str:
    name = _BAD_NAME.sub("_", str(name or "").strip()).strip("_")
    return name or DEFAULT_NAME


def _path(name: str) -> Path:
    return LIBRARY_DIR / f"{_safe_name(name)}.json"


def _style(raw: dict) -> dict:
    return {key: str(raw.get(key, "0")) for key in STYLE_FIELDS}


def _builtin_styles() -> list[dict]:
    path = Path(__file__).resolve().parent.parent / "resources" / "template_k1k2.ass"
    try:
        doc = load_ass(path)
        return [_style(dict(st.values)) for st in doc.styles]
    except Exception:  # noqa: BLE001
        return []


def ensure_libraries() -> None:
    LIBRARY_DIR.mkdir(parents=True, exist_ok=True)
    if any(LIBRARY_DIR.glob("*.json")):
        return
    styles = []
    if LEGACY_PATH.is_file():
        try:
            raw = json.loads(LEGACY_PATH.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                raw = raw.get("styles") or []
            if isinstance(raw, list):
                styles = [_style(x) for x in raw if isinstance(x, dict)]
        except (OSError, ValueError):
            pass
    if not styles:
        styles = _builtin_styles()
    save_library(DEFAULT_NAME, styles)


def list_libraries() -> list[str]:
    ensure_libraries()
    names = []
    for path in sorted(LIBRARY_DIR.glob("*.json")):
        names.append(path.stem)
    return names or [DEFAULT_NAME]


def library_path(name: str) -> Path:
    ensure_libraries()
    return _path(name)


def load_library(name: str) -> list[dict]:
    ensure_libraries()
    path = _path(name)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            data = data.get("styles") or []
        if isinstance(data, list):
            return [_style(x) for x in data if isinstance(x, dict)]
    except (OSError, ValueError):
        pass
    return []


def save_library(name: str, styles: list[dict]) -> Path:
    LIBRARY_DIR.mkdir(parents=True, exist_ok=True)
    path = _path(name)
    path.write_text(json.dumps(
        {"name": _safe_name(name),
         "styles": [_style(x) for x in styles]},
        ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def create_library(name: str, styles: list[dict] | None = None) -> str:
    ensure_libraries()
    safe = _safe_name(name)
    path = _path(safe)
    n = 2
    base = safe
    while path.exists():
        safe = f"{base}_{n}"
        n += 1
        path = _path(safe)
    save_library(safe, styles or [])
    return safe


def delete_library(name: str) -> None:
    path = _path(name)
    try:
        path.unlink()
    except OSError:
        pass
    ensure_libraries()


# 兼容旧接口：默认第一套库
def load() -> list[dict]:
    ensure_libraries()
    return load_library(list_libraries()[0])


def save(styles: list[dict]) -> None:
    ensure_libraries()
    save_library(list_libraries()[0], styles)


def add_or_replace(style: dict) -> list[dict]:
    styles = load()
    rec = _style(style)
    name = str(rec.get("Name") or "").strip()
    rec["Name"] = name
    for i, old in enumerate(styles):
        if str(old.get("Name") or "").strip() == name:
            styles[i] = rec
            break
    else:
        styles.append(rec)
    save(styles)
    return styles


STYLE_CATEGORIES = ("主歌词", "和声 / 对唱", "翻译", "信息 / 辅助")

FUNCTIONAL_STYLE_GROUPS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("倒计时", ("Intro",)),
    ("歌手演唱追踪", ("演唱者",)),
    ("音乐播放器", ("标题", "歌手", "专辑", "进度")),
    ("系统基础", ("Default",)),
)
FUNCTIONAL_STYLES: frozenset[str] = frozenset(
    name for _grp, names in FUNCTIONAL_STYLE_GROUPS for name in names
)


def is_functional_style(name: str) -> bool:
    """判断样式是否属于受保护的功能性样式，这类样式名称锁定、禁止删除。"""
    return str(name or "").strip() in FUNCTIONAL_STYLES


def functional_group(name: str) -> str:
    clean = str(name or "").strip()
    for group_name, names in FUNCTIONAL_STYLE_GROUPS:
        if clean in names:
            return group_name
    return ""


def builtin_style_map() -> dict[str, dict]:
    """返回内置模板中的默认样式字典，按 Name 索引，用于恢复默认。"""
    return {
        str(st.get("Name") or "").strip(): dict(st)
        for st in _builtin_styles()
        if str(st.get("Name") or "").strip()
    }


def mirror_alignment(align: int) -> int:
    """ASS 九宫格水平镜像：1↔3、4↔6、7↔9，其余 2/5/8 保持居中。"""
    mapping = {1: 3, 3: 1, 4: 6, 6: 4, 7: 9, 9: 7}
    try:
        a = int(align)
    except (TypeError, ValueError):
        return 7
    return mapping.get(a, a if 1 <= a <= 9 else 7)


def resolve_horizontal_margins(align: int, near: int = 340, far: int = 30) -> tuple[int, int]:
    """根据九宫格对齐 1-9 计算 (MarginL, MarginR)。

    - 左列 1/4/7 → (near, far)
    - 右列 3/6/9 → (far, near)
    - 中列 2/5/8 → (far, far)
    """
    n = max(0, int(near))
    f = max(0, int(far))
    try:
        a = int(align)
    except (TypeError, ValueError):
        a = 7
    if a in (1, 4, 7):
        return n, f
    if a in (3, 6, 9):
        return f, n
    return f, f


def _base_lyric_style(name: str, font: str, size: int, *,
                      align: int, margin_l: int, margin_r: int, margin_v: int,
                      is_trans: bool = False,
                      template_style: dict | None = None) -> dict:
    values = {key: "0" for key in STYLE_FIELDS}
    if template_style:
        values.update(_style(template_style))
    else:
        values.update({
            "PrimaryColour": "&H00FFFFFF&",
            "SecondaryColour": "&H00FFFFFF&" if is_trans else "&H000000FF&",
            "OutlineColour": "&H00000000&",
            "BackColour": "&H00000000&",
            "Bold": "-1" if is_trans else "0",
            "ScaleX": "100",
            "ScaleY": "100",
            "BorderStyle": "1",
            "Outline": "5" if is_trans else "2",
            "Shadow": "0" if is_trans else "2",
            "Encoding": "0" if is_trans else "128",
        })
    values["Name"] = str(name).strip()
    if str(font or "").strip():
        values["Fontname"] = str(font).strip()
    values["Fontsize"] = str(max(8, int(size)))
    values["Alignment"] = str(max(1, min(9, int(align))))
    values["MarginL"] = str(max(0, int(margin_l)))
    values["MarginR"] = str(max(0, int(margin_r)))
    values["MarginV"] = str(max(0, int(margin_v)))
    return _style(values)


def build_style_group(
    *,
    mode: str = "pair",
    name1: str = "K5",
    name2: str = "K6",
    font_main: str = "Zen Maru Gothic Black",
    size_main: int = 100,
    size_main_no_trans: int | None = None,
    with_trans: bool = False,
    font_trans: str = "Maruko Gothic CJKsc Medium",
    size_trans: int = 62,
    align_single: int = 2,
    near_margin: int = 340,
    far_margin: int = 30,
    margin_v1_no_trans: int = 190,
    margin_v2_no_trans: int = 40,
    margin_v1: int = 285,
    margin_v1_trans: int = 230,
    margin_v2: int = 40,
    margin_v2_trans: int = 170,
    base_main: dict | None = None,
    base_trans: dict | None = None,
) -> list[dict]:
    """按排版模式生成歌词样式组。默认无翻译生成 1/2 套，开启翻译套组时生成 3/6 套。

    - 双行交错模式 pair：第 1 行锁定 Alignment=1，左下 MarginL=near、MarginR=far；
      第 2 行锁定 Alignment=3，右下 MarginL=far、MarginR=near；
      无翻译原词与有翻译原词共用字体、对齐与水平边距，字号与离底高度 MarginV 独立配置。
    """
    n1 = str(name1 or "").strip()
    if not n1:
        raise ValueError("主样式名称不能为空")
    sz_nt = int(size_main if size_main_no_trans is None else size_main_no_trans)
    out: list[dict] = []
    if mode == "pair":
        n2 = str(name2 or "").strip()
        if not n2 or n2 == n1:
            raise ValueError("双行交错模式下两个样式名称必须非空且互不相同")
        l1, r1 = resolve_horizontal_margins(1, near_margin, far_margin)
        l2, r2 = resolve_horizontal_margins(3, near_margin, far_margin)
        if not with_trans:
            out.append(_base_lyric_style(
                n1, font_main, sz_nt, align=1,
                margin_l=l1, margin_r=r1, margin_v=margin_v1_no_trans,
                is_trans=False, template_style=base_main))
            out.append(_base_lyric_style(
                n2, font_main, sz_nt, align=3,
                margin_l=l2, margin_r=r2, margin_v=margin_v2_no_trans,
                is_trans=False, template_style=base_main))
            return out

        out.append(_base_lyric_style(
            f"{n1}无翻译", font_main, sz_nt, align=1,
            margin_l=l1, margin_r=r1, margin_v=margin_v1_no_trans,
            is_trans=False, template_style=base_main))
        out.append(_base_lyric_style(
            f"{n2}无翻译", font_main, sz_nt, align=3,
            margin_l=l2, margin_r=r2, margin_v=margin_v2_no_trans,
            is_trans=False, template_style=base_main))
        out.append(_base_lyric_style(
            n1, font_main, size_main, align=1,
            margin_l=l1, margin_r=r1, margin_v=margin_v1,
            is_trans=False, template_style=base_main))
        out.append(_base_lyric_style(
            f"{n1}翻译", font_trans, size_trans, align=1,
            margin_l=l1, margin_r=r1, margin_v=margin_v1_trans,
            is_trans=True, template_style=base_trans))
        out.append(_base_lyric_style(
            n2, font_main, size_main, align=3,
            margin_l=l2, margin_r=r2, margin_v=margin_v2,
            is_trans=False, template_style=base_main))
        out.append(_base_lyric_style(
            f"{n2}翻译", font_trans, size_trans, align=3,
            margin_l=l2, margin_r=r2, margin_v=margin_v2_trans,
            is_trans=True, template_style=base_trans))
        return out

    a = max(1, min(9, int(align_single)))
    ls, rs = resolve_horizontal_margins(a, near_margin, far_margin)
    if not with_trans:
        out.append(_base_lyric_style(
            n1, font_main, sz_nt, align=a,
            margin_l=ls, margin_r=rs, margin_v=margin_v1_no_trans,
            is_trans=False, template_style=base_main))
        return out

    out.append(_base_lyric_style(
        f"{n1}无翻译", font_main, sz_nt, align=a,
        margin_l=ls, margin_r=rs, margin_v=margin_v1_no_trans,
        is_trans=False, template_style=base_main))
    out.append(_base_lyric_style(
        n1, font_main, size_main, align=a,
        margin_l=ls, margin_r=rs, margin_v=margin_v1,
        is_trans=False, template_style=base_main))
    out.append(_base_lyric_style(
        f"{n1}翻译", font_trans, size_trans, align=a,
        margin_l=ls, margin_r=rs, margin_v=margin_v1_trans,
        is_trans=True, template_style=base_trans))
    return out


def classify_style(name: str, bindings: dict | None = None) -> str:
    """按绑定规则或样式名归类到四个标准分类。"""
    clean = str(name or "").strip()
    if not clean:
        return "信息 / 辅助"
    if is_functional_style(clean):
        return "信息 / 辅助"
    if bindings is None:
        from . import settings  # noqa: PLC0415
        bindings = settings.load_track_bindings()

    trans_set: set[str] = set()
    main_set: set[str] = {"K1", "K2"}
    other_set: set[str] = {"K3", "K4", "和声", "和声K1", "和声K2"}
    for key, rule in (bindings or {}).items():
        if not isinstance(rule, dict):
            continue
        for tst in rule.get("trans_styles") or []:
            if str(tst or "").strip():
                trans_set.add(str(tst).strip())
        for st in (rule.get("styles") or []) + (rule.get("no_trans_styles") or []):
            s = str(st or "").strip()
            if not s:
                continue
            if key == "主词":
                main_set.add(s)
            else:
                other_set.add(s)

    if (clean.endswith("翻译") and not clean.endswith("无翻译")) or clean in trans_set:
        return "翻译"
    if clean in main_set:
        return "主歌词"
    if clean in other_set:
        return "和声 / 对唱"
    return "信息 / 辅助"
