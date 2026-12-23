"""本地设置：API 配置、轨道样式绑定与模板默认参数，存在数据目录下，不进程序目录。"""
from __future__ import annotations

import copy
import json
import os
import re
import shutil
import subprocess

from . import storage, template_params

CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0
_GPU_LINE_RE = re.compile(r"DeviceId\s*#(\d+)\s*:\s*(.+?)(?:\s*\(PCI.*)?$")
_GPU_CACHE: list[dict] | None = None
_VENDOR_NAMES = {0x10DE: "nvidia", 0x1002: "amd", 0x8086: "intel"}
_GPU_DEV_RE = re.compile(r"^(nvidia|amd|intel):(\d+)$")

DEFAULT_EXPORT_TAGS = ["Hanakara", "カラオケ", "卡拉OK", "中字", "Live", "Hi-Res", "双版", "纯K自用"]
DEFAULT_ACTIVE_EXPORT_TAGS = ["卡拉OK", "中字"]
DEFAULT_RENDER_PARAMS = {
    "encoder": "nvenc",      # nvenc / amf / cpu
    "codec": "av1",          # av1 / hevc / h264
    "depth": 8,              # 8 / 10
    "preset": "quality",     # quality / default / performance
    "rate_mode": "cbr",      # vbr / cbr
    "bitrate": 5500,         # kbps
    "vbr_quality": 0,        # 0 = auto; 1-51 CRF/CQ
    "decode": "hw",          # hw / sw
    "export_cover": True,
    "keep_audio": False,
}

SETTINGS_PATH = storage.DATA / "settings.json"

DEFAULT_TIMING_PREFS = {
    "loop": False,
    "auto_commit": False,
    "auto_next": False,
    "auto_scroll": True,
    "spectrum": False,
    "link_sliders": False,
    "hzoom": 45,
    "vzoom": 50,
    "volume": 80,
}
_TIMING_BOOL_KEYS = ("loop", "auto_commit", "auto_next", "auto_scroll",
                     "spectrum", "link_sliders")
_TIMING_INT_KEYS = ("hzoom", "vzoom", "volume")

DEFAULT_LYRIC_SEARCH = {
    "engine": "builtin",            # builtin (内置多源)
    "lddc_dir": "",                 # 保留兼容字段
    "sources": ["qm", "ne", "kg", "lrclib"],
    "default_source": "all",        # all / qm / ne / kg / lrclib
    "prefer_verbatim": True,
    "keep_timestamps": True,
    "filter_credits": True,
    "auto_bilingual": True,
    "trans_to_simplified": False,
    "limit": 10,
}
_LYRIC_SOURCE_IDS = ("qm", "ne", "kg", "lrclib")

DEFAULT_STYLE_GROUPS = {
    "主词": {
        "mode": "dual",
        "styles": ["K1", "K2"],
        "no_trans_styles": ["K1无翻译", "K2无翻译"],
        "trans_styles": ["K1翻译", "K2翻译"],
        "countdown": True,
    },
}

DEFAULT_TRACK_BINDINGS = {
    "主词": {
        "mode": "dual",
        "styles": ["K1", "K2"],
        "no_trans_styles": [],
        "trans_styles": ["K1翻译", "K2翻译"],
        "countdown": True,
    },
    "__default__": {
        "mode": "dual",
        "styles": ["K1", "K2"],
        "no_trans_styles": ["K1无翻译", "K2无翻译"],
        "trans_styles": ["K1翻译", "K2翻译"],
        "countdown": False,
    },
}

DEFAULT_TEMPLATE_PARAMS = {
    "advance": 3000,
    "extend": 1000,
    "sep": 4000,
    "countdown": True,
    "countdown_text": "●●●",
    "play_res": [1920, 1080],
    "singer_color": True,
    "furigana_offset": 18,
    # 模板观感（1080p 基准）参数；旧 settings.json 无此字段时由
    # load_template_defaults 自动回退到 template_params 的默认值。
    "template_style": template_params.default_params(),
}

DEFAULT_STORAGE = {
    "auto_clean_after_render": True,
}

_DEFAULTS = {
    "reading_mode": "local",
    "reading_preview_align": "left",
    "api_base": "https://api.deepseek.com/v1",
    "api_model": "deepseek-chat",
    "api_key": "",
    "milikara_dir": "",
    "align_engine": "milikara",
    "fa_kara_dir": "",
    "fa_kara_python": "",
    "fa_kara_model": "",
    "ruby_font_px": 18,
    "auto_separate_on_open": True,
    "auto_match_singer": True,
    "gpu_device": "auto",
    "render_defaults": copy.deepcopy(DEFAULT_RENDER_PARAMS),
    "export_tags": list(DEFAULT_EXPORT_TAGS),
    "default_export_tags": list(DEFAULT_ACTIVE_EXPORT_TAGS),
    "track_bindings": copy.deepcopy(DEFAULT_TRACK_BINDINGS),
    "style_groups": copy.deepcopy(DEFAULT_STYLE_GROUPS),
    "template_defaults": copy.deepcopy(DEFAULT_TEMPLATE_PARAMS),
    "timing_prefs": copy.deepcopy(DEFAULT_TIMING_PREFS),
    "lyric_search": copy.deepcopy(DEFAULT_LYRIC_SEARCH),
    "storage": copy.deepcopy(DEFAULT_STORAGE),
    "shift_times_history": [],
}


def derive_translation_style(style_name: str) -> str:
    name = str(style_name or "").strip()
    if not name:
        return ""
    if name == "Default":
        return "K1翻译"
    if name.endswith("翻译"):
        return name
    return f"{name}翻译"


def normalize_track_binding(raw: dict | None,
                            fallback: dict | None = None) -> dict:
    base = fallback or DEFAULT_TRACK_BINDINGS["__default__"]
    src = raw if isinstance(raw, dict) else {}
    mode = "single" if str(src.get("mode") or base.get("mode") or "dual").strip() == "single" else "dual"
    need = 1 if mode == "single" else 2

    fb_styles = [str(s or "").strip() for s in (base.get("styles") or ["K1", "K2"]) if str(s or "").strip()]
    if not fb_styles:
        fb_styles = ["K1", "K2"]
    while len(fb_styles) < 2:
        fb_styles.append("K2" if fb_styles[0] == "K1" else fb_styles[0])

    raw_styles = src.get("styles")
    if isinstance(raw_styles, list):
        cleaned = [str(s or "").strip() for s in raw_styles if str(s or "").strip()]
    else:
        cleaned = []
    if not cleaned:
        styles = fb_styles[:need]
    elif need == 1:
        styles = [cleaned[0]]
    else:
        s0 = cleaned[0]
        s1 = cleaned[1] if len(cleaned) >= 2 else (fb_styles[1] if fb_styles[1] != s0 else ("K2" if s0 == "K1" else s0))
        styles = [s0, s1]

    # 翻译样式名锁定为 <主样式名>翻译
    trans_styles = [derive_translation_style(style_name) for style_name in styles]

    raw_no_trans = src.get("no_trans_styles")
    if isinstance(raw_no_trans, list):
        cleaned_nt = [str(s or "").strip() for s in raw_no_trans if str(s or "").strip()]
    else:
        cleaned_nt = []
    if not cleaned_nt:
        no_trans_styles: list[str] = []
    elif need == 1:
        no_trans_styles = [cleaned_nt[0]]
    else:
        nt0 = cleaned_nt[0]
        nt1 = cleaned_nt[1] if len(cleaned_nt) >= 2 else nt0
        no_trans_styles = [nt0, nt1]

    countdown = bool(src["countdown"]) if "countdown" in src else bool(base.get("countdown", False))
    return {
        "mode": mode,
        "styles": styles,
        "no_trans_styles": no_trans_styles,
        "trans_styles": trans_styles,
        "countdown": countdown,
    }


def load_track_bindings(data: dict | None = None) -> dict[str, dict]:
    src = data if isinstance(data, dict) else load()
    raw_map = src.get("track_bindings")
    if not isinstance(raw_map, dict) or not raw_map:
        return copy.deepcopy(DEFAULT_TRACK_BINDINGS)

    out: dict[str, dict] = {}
    for key, val in raw_map.items():
        clean_key = str(key or "").strip()
        if not clean_key or not isinstance(val, dict):
            continue
        fb = DEFAULT_TRACK_BINDINGS.get(clean_key, DEFAULT_TRACK_BINDINGS["__default__"])
        out[clean_key] = normalize_track_binding(val, fb)

    if "主词" not in out:
        out["主词"] = copy.deepcopy(DEFAULT_TRACK_BINDINGS["主词"])
    if "__default__" not in out:
        out["__default__"] = copy.deepcopy(DEFAULT_TRACK_BINDINGS["__default__"])
    return out


def resolve_track_binding(page_name: str, page_index: int = 0,
                          bindings: dict | None = None,
                          *, with_translation: bool = True) -> dict:
    rules = (load_track_bindings({"track_bindings": bindings})
             if bindings is not None else load_track_bindings())
    name = str(page_name or "").strip() or ("主词" if int(page_index) == 0 else "")
    rule_key = "__default__"
    if name in rules:
        rule_key = name
    elif "和声" in name and "和声" in rules:
        rule_key = "和声"
    elif "对唱" in name and "对唱" in rules:
        rule_key = "对唱"
    fb = DEFAULT_TRACK_BINDINGS.get(rule_key, DEFAULT_TRACK_BINDINGS["__default__"])
    resolved = normalize_track_binding(rules.get(rule_key), fb)
    resolved["rule_key"] = rule_key
    if not with_translation and resolved.get("no_trans_styles"):
        resolved["styles"] = list(resolved["no_trans_styles"])
        resolved["trans_styles"] = []
    return resolved


def normalize_style_group(raw: dict | None,
                          fallback: dict | None = None) -> dict:
    return normalize_track_binding(raw, fallback or DEFAULT_STYLE_GROUPS["主词"])


def load_style_groups(data: dict | None = None) -> dict[str, dict]:
    src = data if isinstance(data, dict) else load()
    raw_groups = src.get("style_groups")
    out: dict[str, dict] = {}
    if isinstance(raw_groups, dict) and raw_groups:
        for key, val in raw_groups.items():
            clean_key = str(key or "").strip()
            if not clean_key or not isinstance(val, dict):
                continue
            fb = DEFAULT_STYLE_GROUPS.get(clean_key, DEFAULT_STYLE_GROUPS["主词"])
            out[clean_key] = normalize_style_group(val, fb)
    else:
        raw_bindings = src.get("track_bindings")
        if isinstance(raw_bindings, dict) and raw_bindings:
            main_rule = raw_bindings.get("主词")
            out["主词"] = normalize_style_group(
                main_rule if isinstance(main_rule, dict) else None,
                DEFAULT_STYLE_GROUPS["主词"],
            )
            seen_styles: set[tuple[str, ...]] = {tuple(out["主词"].get("styles") or [])}
            for key, val in raw_bindings.items():
                clean_key = str(key or "").strip()
                if not clean_key or clean_key in ("主词", "和声", "对唱", "__default__"):
                    continue
                if not isinstance(val, dict):
                    continue
                norm = normalize_style_group(val, DEFAULT_STYLE_GROUPS["主词"])
                sig = tuple(norm.get("styles") or [])
                if sig in seen_styles:
                    continue
                seen_styles.add(sig)
                out[clean_key] = norm

    if "主词" not in out:
        out["主词"] = copy.deepcopy(DEFAULT_STYLE_GROUPS["主词"])
    return out


def resolve_style_group(group_name: str = "", page_index: int = 0,
                        style_groups: dict | None = None,
                        *, with_translation: bool = True) -> dict | None:
    groups = (load_style_groups({"style_groups": style_groups})
              if style_groups is not None else load_style_groups())
    gname = str(group_name or "").strip()
    if not gname:
        if int(page_index) != 0:
            return None
        gname = "主词"
    if gname not in groups:
        if int(page_index) != 0:
            return None
        gname = "主词"
    fb = DEFAULT_STYLE_GROUPS.get(gname, DEFAULT_STYLE_GROUPS["主词"])
    resolved = normalize_style_group(groups.get(gname), fb)
    resolved["style_group"] = gname
    if not with_translation:
        nt = list(resolved.get("no_trans_styles") or [])
        if not nt and fb.get("no_trans_styles") and resolved.get("styles") == fb.get("styles"):
            nt = list(fb["no_trans_styles"])
        if not nt and resolved.get("styles"):
            try:
                from . import styles as style_lib
                existing_names = {
                    str(item.get("Name") or "")
                    for lib_name in style_lib.list_libraries()
                    for item in (style_lib.load_library(lib_name) or [])
                    if isinstance(item, dict)
                }
                candidates = [f"{s}无翻译" for s in resolved["styles"]]
                if all(c in existing_names for c in candidates):
                    nt = candidates
            except Exception:  # noqa: BLE001
                pass
        if nt:
            resolved["styles"] = nt
            resolved["trans_styles"] = []
    return resolved


def load_template_defaults(data: dict | None = None) -> dict:
    src = data if isinstance(data, dict) else load()
    raw = src.get("template_defaults")
    if not isinstance(raw, dict):
        raw = {}
    out = copy.deepcopy(DEFAULT_TEMPLATE_PARAMS)
    for key in ("advance", "extend", "sep"):
        if key in raw:
            try:
                out[key] = max(0, int(raw[key]))
            except (TypeError, ValueError):
                pass
    if "countdown" in raw:
        out["countdown"] = bool(raw["countdown"])
    if "countdown_text" in raw:
        txt = str(raw["countdown_text"] or "").strip()
        out["countdown_text"] = txt or DEFAULT_TEMPLATE_PARAMS["countdown_text"]
    if "play_res" in raw and isinstance(raw["play_res"], (list, tuple)) and len(raw["play_res"]) >= 2:
        try:
            w = max(1, int(raw["play_res"][0]))
            h = max(1, int(raw["play_res"][1]))
            out["play_res"] = [w, h]
        except (TypeError, ValueError):
            pass
    if "singer_color" in raw:
        out["singer_color"] = bool(raw["singer_color"])
    if "furigana_offset" in raw:
        try:
            out["furigana_offset"] = max(-30, min(40, int(raw["furigana_offset"])))
        except (TypeError, ValueError):
            pass
    # 模板观感参数：旧配置没有 template_style 字段 -> normalize_params(None)
    # 回退到 1080p 默认值；有该字段但缺个别键则逐个回退。
    raw_style = raw.get("template_style")
    style = template_params.normalize_params(
        raw_style if isinstance(raw_style, dict) else None)
    if "furigana_offset" in raw:
        style["furigana_offset"] = out["furigana_offset"]
    else:
        try:
            out["furigana_offset"] = max(
                -30, min(40, int(style.get("furigana_offset", 18))))
        except (TypeError, ValueError):
            pass
        style["furigana_offset"] = out["furigana_offset"]
    out["template_style"] = style
    return out


ASS_BASE_FONTSIZE = 100.0


def load_template_style(data: dict | None = None) -> dict:
    """1080p 基准的模板观感参数；旧配置缺字段时自动回退到默认值。"""
    return dict(load_template_defaults(data).get("template_style") or {})


def save_template_style(style: dict) -> dict:
    """把 1080p 基准模板观感参数写回 settings.json，并同步 furigana_offset。"""
    data = load()
    td = load_template_defaults(data)
    normalized = template_params.normalize_params(style)
    td["template_style"] = normalized
    td["furigana_offset"] = int(normalized["furigana_offset"])
    data["template_defaults"] = td
    save(data)
    return normalized

def furigana_gap_px(base_px: float, furi_h: float, offset: int) -> float:
    """按 ASS K1 基准字号 100 把 furigana_offset 换算为预渲染假名与正文间的像素间距。"""
    gap = -(float(offset) / ASS_BASE_FONTSIZE) * max(1.0, float(base_px))
    return max(-float(furi_h) * 0.75, gap)


def parse_gpu_device(value: str | None) -> tuple[str, str]:
    raw = str(value or "auto").strip().lower()
    if raw in ("", "auto"):
        return "auto", ""
    if raw == "cpu":
        return "cpu", ""
    if raw.isdigit():
        return "nvidia", str(int(raw))
    match = _GPU_DEV_RE.match(raw)
    if match:
        return match.group(1), str(int(match.group(2)))
    return "auto", ""


def load_gpu_device(data: dict | None = None) -> str:
    src = data if isinstance(data, dict) else load()
    raw = str(src.get("gpu_device") or "auto").strip().lower()
    vendor, idx = parse_gpu_device(raw)
    if vendor == "auto":
        return "auto"
    if vendor == "cpu":
        return "cpu"
    if raw.isdigit():
        return idx
    return f"{vendor}:{idx}"


def apply_gpu_env(env: dict, device: str | None = None) -> dict:
    raw = load_gpu_device() if device is None else device
    vendor, idx = parse_gpu_device(raw)
    if vendor == "cpu":
        env["CUDA_VISIBLE_DEVICES"] = ""
    elif vendor == "nvidia" and idx.isdigit():
        env["CUDA_VISIBLE_DEVICES"] = idx
    return env


def _detect_dxgi_gpus() -> list[dict]:
    if os.name != "nt":
        return []
    try:
        import ctypes
        import ctypes.wintypes as wt

        class _LUID(ctypes.Structure):
            _fields_ = [("LowPart", wt.DWORD), ("HighPart", wt.LONG)]

        class _DXGI_DESC1(ctypes.Structure):
            _fields_ = [
                ("Description", ctypes.c_wchar * 128),
                ("VendorId", wt.UINT), ("DeviceId", wt.UINT),
                ("SubSysId", wt.UINT), ("Revision", wt.UINT),
                ("DedicatedVideoMemory", ctypes.c_size_t),
                ("DedicatedSystemMemory", ctypes.c_size_t),
                ("SharedSystemMemory", ctypes.c_size_t),
                ("AdapterLuid", _LUID), ("Flags", wt.UINT),
            ]

        class _GUID(ctypes.Structure):
            _fields_ = [
                ("Data1", wt.DWORD), ("Data2", wt.WORD),
                ("Data3", wt.WORD), ("Data4", ctypes.c_ubyte * 8),
            ]

        iid = _GUID(
            0x770AAE78, 0xF26F, 0x4DBA,
            (ctypes.c_ubyte * 8)(0xA8, 0x29, 0x25, 0x3C, 0x83, 0xD1, 0xB3, 0x87),
        )
        dxgi = ctypes.windll.dxgi
        factory = ctypes.c_void_p()
        if dxgi.CreateDXGIFactory1(ctypes.byref(iid), ctypes.byref(factory)) != 0 or not factory:
            return []
        vtbl = ctypes.cast(factory, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
        enum_fn = ctypes.WINFUNCTYPE(
            ctypes.c_long, ctypes.c_void_p, wt.UINT, ctypes.POINTER(ctypes.c_void_p),
        )(vtbl[12])
        rel_fn = ctypes.WINFUNCTYPE(wt.ULONG, ctypes.c_void_p)(vtbl[2])

        out: list[dict] = []
        seen_adapters: set[tuple[int, int, int, str]] = set()
        vendor_counts: dict[str, int] = {}
        try:
            i = 0
            while i < 32:
                ad = ctypes.c_void_p()
                if enum_fn(factory, i, ctypes.byref(ad)) != 0 or not ad:
                    break
                try:
                    avtbl = ctypes.cast(ad, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
                    get_desc1 = ctypes.WINFUNCTYPE(
                        ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(_DXGI_DESC1),
                    )(avtbl[10])
                    arel = ctypes.WINFUNCTYPE(wt.ULONG, ctypes.c_void_p)(avtbl[2])
                    try:
                        desc = _DXGI_DESC1()
                        if get_desc1(ad, ctypes.byref(desc)) == 0:
                            if not (desc.Flags & 2):  # 跳过 Microsoft Basic Render Driver
                                name = desc.Description.strip() or "GPU"
                                key = (int(desc.VendorId), int(desc.DeviceId), int(desc.SubSysId), name)
                                if key not in seen_adapters:
                                    seen_adapters.add(key)
                                    vendor = _VENDOR_NAMES.get(int(desc.VendorId), "other")
                                    vidx = vendor_counts.get(vendor, 0)
                                    vendor_counts[vendor] = vidx + 1
                                    out.append({
                                        "id": f"{vendor}:{vidx}",
                                        "vendor": vendor,
                                        "index": str(vidx),
                                        "dxgi_index": i,
                                        "name": name,
                                    })
                    finally:
                        arel(ad)
                finally:
                    i += 1
        finally:
            rel_fn(factory)
        return out
    except Exception:  # noqa: BLE001
        return []


def detect_gpus(force: bool = False) -> list[dict]:
    """检测本机可用的 NVIDIA / AMD / Intel GPU 列表。"""
    global _GPU_CACHE
    if _GPU_CACHE is not None and not force:
        return [dict(item) for item in _GPU_CACHE]

    gpus = _detect_dxgi_gpus()
    if not gpus:
        seen: set[str] = set()
        nvenc = storage.program_dir() / "tools" / "NVEncC" / "NVEncC64.exe"
        if nvenc.is_file():
            try:
                proc = subprocess.run(
                    [str(nvenc), "--check-device"],
                    capture_output=True, timeout=5, creationflags=CREATE_NO_WINDOW,
                )
                text = (proc.stdout or b"").decode("utf-8", "replace")
                for line in text.splitlines():
                    m = _GPU_LINE_RE.search(line.strip())
                    if m:
                        gid = str(int(m.group(1)))
                        if gid not in seen:
                            seen.add(gid)
                            gpus.append({
                                "id": f"nvidia:{gid}",
                                "vendor": "nvidia",
                                "index": gid,
                                "name": m.group(2).strip(),
                            })
            except (OSError, subprocess.TimeoutExpired):
                pass

    if not gpus:
        seen_smi: set[str] = set()
        smi = shutil.which("nvidia-smi")
        if smi:
            try:
                proc = subprocess.run(
                    [smi, "--query-gpu=index,name", "--format=csv,noheader"],
                    capture_output=True, timeout=5, creationflags=CREATE_NO_WINDOW,
                )
                text = (proc.stdout or b"").decode("utf-8", "replace")
                for line in text.splitlines():
                    if "," not in line:
                        continue
                    idx, name = line.split(",", 1)
                    idx = idx.strip()
                    if idx.isdigit() and idx not in seen_smi:
                        seen_smi.add(idx)
                        gpus.append({
                            "id": f"nvidia:{int(idx)}",
                            "vendor": "nvidia",
                            "index": str(int(idx)),
                            "name": name.strip(),
                        })
            except (OSError, subprocess.TimeoutExpired):
                pass

    _GPU_CACHE = gpus
    return [dict(item) for item in gpus]


def dxgi_device_index(vendor: str, index: str = "0") -> str | None:
    """按厂商和序号查找对应的 Windows DXGI 适配器索引，供 d3d11va -hwaccel_device 使用。"""
    v = str(vendor or "").strip().lower()
    idx = str(index or "0").strip() or "0"
    for item in detect_gpus():
        if item.get("vendor") == v and str(item.get("index") or "0") == idx:
            dx = item.get("dxgi_index")
            if dx is not None:
                return str(int(dx))
    for item in detect_gpus():
        if item.get("vendor") == v:
            dx = item.get("dxgi_index")
            if dx is not None:
                return str(int(dx))
    return None


def _clean_tag(raw: str) -> str:
    txt = str(raw or "").strip()
    for ch in ("/", "／", "【", "】", "[", "]"):
        txt = txt.replace(ch, "")
    return txt.strip()


def load_export_tags(data: dict | None = None) -> list[str]:
    src = data if isinstance(data, dict) else load()
    raw = src.get("export_tags")
    if not isinstance(raw, list):
        return list(DEFAULT_EXPORT_TAGS)
    out: list[str] = []
    seen: set[str] = set()
    for item in raw:
        tag = _clean_tag(item)
        if not tag or tag in seen:
            continue
        seen.add(tag)
        out.append(tag)
    return out or list(DEFAULT_EXPORT_TAGS)


def load_default_export_tags(data: dict | None = None) -> list[str]:
    src = data if isinstance(data, dict) else load()
    all_tags = load_export_tags(src)
    if "default_export_tags" not in src or not isinstance(src.get("default_export_tags"), list):
        return [t for t in DEFAULT_ACTIVE_EXPORT_TAGS if t in all_tags]
    wanted = {_clean_tag(item) for item in src.get("default_export_tags") or []}
    return [t for t in all_tags if t in wanted]


def load_render_defaults(data: dict | None = None) -> dict:
    src = data if isinstance(data, dict) else load()
    raw = src.get("render_defaults")
    if not isinstance(raw, dict):
        raw = {}
    out = copy.deepcopy(DEFAULT_RENDER_PARAMS)
    enc = str(raw.get("encoder") or out["encoder"]).strip().lower()
    out["encoder"] = enc if enc in ("nvenc", "amf", "cpu") else "nvenc"
    codec = str(raw.get("codec") or out["codec"]).strip().lower()
    out["codec"] = codec if codec in ("av1", "hevc", "h264") else "av1"
    try:
        depth = int(raw.get("depth", out["depth"]))
    except (TypeError, ValueError):
        depth = 8
    out["depth"] = 10 if (depth >= 10 and out["codec"] in ("hevc", "av1")) else 8
    preset = str(raw.get("preset") or out["preset"]).strip().lower()
    out["preset"] = preset if preset in ("quality", "default", "performance") else "quality"
    rate_mode = str(raw.get("rate_mode") or out["rate_mode"]).strip().lower()
    out["rate_mode"] = "cbr" if rate_mode == "cbr" else "vbr"
    try:
        out["bitrate"] = max(100, min(60000, int(raw.get("bitrate", out["bitrate"]))))
    except (TypeError, ValueError):
        pass
    try:
        out["vbr_quality"] = max(0, min(51, int(round(float(raw.get("vbr_quality", out["vbr_quality"]))))))
    except (TypeError, ValueError):
        pass
    decode = str(raw.get("decode") or out["decode"]).strip().lower()
    out["decode"] = "sw" if decode == "sw" else "hw"
    out["export_cover"] = bool(raw.get("export_cover", out["export_cover"]))
    out["keep_audio"] = bool(raw.get("keep_audio", out["keep_audio"]))
    return out


def load_timing_prefs(data: dict | None = None) -> dict:
    """④ 编辑时轴工具栏开关与滑杆状态。"""
    src = data if isinstance(data, dict) else load()
    raw = src.get("timing_prefs")
    if not isinstance(raw, dict):
        raw = {}
    out = copy.deepcopy(DEFAULT_TIMING_PREFS)
    for key in _TIMING_BOOL_KEYS:
        if key in raw:
            out[key] = bool(raw[key])
    for key in _TIMING_INT_KEYS:
        if key in raw:
            try:
                out[key] = max(0, min(100, int(round(float(raw[key])))))
            except (TypeError, ValueError):
                pass
    return out


def save_timing_prefs(prefs: dict | None) -> dict:
    data = load()
    merged = load_timing_prefs(
        {"timing_prefs": {**load_timing_prefs(data), **(prefs or {})}})
    data["timing_prefs"] = merged
    save(data)
    return merged


def load_lyric_search(data: dict | None = None) -> dict:
    """① 导入歌词页在线搜索配置，引擎支持 LDDC / 内置多源。"""
    src = data if isinstance(data, dict) else load()
    raw = src.get("lyric_search")
    if not isinstance(raw, dict):
        raw = {}
    out = copy.deepcopy(DEFAULT_LYRIC_SEARCH)
    engine = str(raw.get("engine") or out["engine"]).strip().lower()
    out["engine"] = engine if engine in ("auto", "lddc", "builtin") else "auto"
    out["lddc_dir"] = str(raw.get("lddc_dir") or "").strip()

    raw_sources = raw.get("sources")
    if isinstance(raw_sources, (list, tuple)):
        cleaned: list[str] = []
        seen: set[str] = set()
        for item in raw_sources:
            s = str(item or "").strip().lower()
            if s in _LYRIC_SOURCE_IDS and s not in seen:
                seen.add(s)
                cleaned.append(s)
        if cleaned:
            out["sources"] = cleaned

    def_src = str(raw.get("default_source") or out["default_source"]).strip().lower()
    out["default_source"] = (
        def_src if def_src in ("all", *_LYRIC_SOURCE_IDS) else "all"
    )
    for bkey in ("prefer_verbatim", "keep_timestamps", "filter_credits",
                 "auto_bilingual", "trans_to_simplified"):
        if bkey in raw:
            out[bkey] = bool(raw[bkey])
    try:
        out["limit"] = max(5, min(30, int(raw.get("limit", out["limit"]))))
    except (TypeError, ValueError):
        pass
    return out


def save_lyric_search(prefs: dict | None) -> dict:
    data = load()
    merged = load_lyric_search(
        {"lyric_search": {**load_lyric_search(data), **(prefs or {})}})
    data["lyric_search"] = merged
    save(data)
    return merged


def load_shift_times_history(data: dict | None = None) -> list[dict]:
    """④ 编辑时轴平移历史记录，最近 30 条。"""
    src = data if isinstance(data, dict) else load()
    raw = src.get("shift_times_history")
    if not isinstance(raw, list):
        return []
    out: list[dict] = []
    for item in raw[:30]:
        if not isinstance(item, dict):
            continue
        label = str(item.get("label") or "").strip()
        if not label:
            continue
        mode = "frames" if str(item.get("mode") or "") == "frames" else "time"
        direction = "backward" if str(item.get("direction") or "") == "backward" else "forward"
        affect = str(item.get("affect") or "selected")
        if affect not in ("all", "selected", "following"):
            affect = "selected"
        times = str(item.get("times") or "both")
        if times not in ("both", "start", "end"):
            times = "both"
        try:
            ms = max(0, int(item.get("ms", 0) or 0))
        except (TypeError, ValueError):
            ms = 0
        try:
            frames = max(0, int(item.get("frames", 0) or 0))
        except (TypeError, ValueError):
            frames = 0
        try:
            fps = float(item.get("fps", 23.976) or 23.976)
            if fps <= 0:
                fps = 23.976
        except (TypeError, ValueError):
            fps = 23.976
        out.append({
            "label": label,
            "mode": mode,
            "ms": ms,
            "frames": frames,
            "direction": direction,
            "affect": affect,
            "times": times,
            "fps": round(fps, 3),
        })
    return out


def add_shift_times_history(entry: dict) -> list[dict]:
    data = load()
    hist = load_shift_times_history(data)
    cleaned = load_shift_times_history({"shift_times_history": [entry]})
    if not cleaned:
        return hist
    new_item = cleaned[0]
    hist = [h for h in hist if h.get("label") != new_item["label"]]
    hist.insert(0, new_item)
    data["shift_times_history"] = hist[:30]
    save(data)
    return data["shift_times_history"]


def clear_shift_times_history() -> None:
    data = load()
    data["shift_times_history"] = []
    save(data)


def load_storage(data: dict | None = None) -> dict:
    src = data if isinstance(data, dict) else load()
    raw = src.get("storage")
    if not isinstance(raw, dict):
        raw = {}
    out = copy.deepcopy(DEFAULT_STORAGE)
    if "auto_clean_after_render" in raw:
        out["auto_clean_after_render"] = bool(raw["auto_clean_after_render"])
    return out


def _normalize_payload(data: dict) -> dict:
    data["auto_separate_on_open"] = bool(data.get("auto_separate_on_open", True))
    data["auto_match_singer"] = bool(data.get("auto_match_singer", True))
    data["gpu_device"] = load_gpu_device(data)
    data["render_defaults"] = load_render_defaults(data)
    data["export_tags"] = load_export_tags(data)
    data["default_export_tags"] = load_default_export_tags(data)
    data["track_bindings"] = load_track_bindings(data)
    data["style_groups"] = load_style_groups(data)
    data["template_defaults"] = load_template_defaults(data)
    data["timing_prefs"] = load_timing_prefs(data)
    data["lyric_search"] = load_lyric_search(data)
    data["storage"] = load_storage(data)
    data["shift_times_history"] = load_shift_times_history(data)
    return data


def load() -> dict:
    data = copy.deepcopy(_DEFAULTS)
    try:
        raw = json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            data.update({k: v for k, v in raw.items() if k in _DEFAULTS})
            if "style_groups" not in raw:
                data.pop("style_groups", None)
    except (OSError, ValueError):
        pass
    return _normalize_payload(data)


def save(data: dict) -> None:
    SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
    payload = copy.deepcopy(_DEFAULTS)
    for k in _DEFAULTS:
        if k in data:
            payload[k] = data[k]
    _normalize_payload(payload)
    try:
        SETTINGS_PATH.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError:
        pass
