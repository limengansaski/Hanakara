"""⑤ 应用模板：逐字轴 → 双行交错 → K1/K2 模板展开 → 演唱者卡上色 → main.ass。

分工：
  1. 双行交错用 core.timing.interleave，复刻 karaoke-helper v1.00 `set_style`，
     已在 DA・LI・LA 上与原脚本逐条对齐：47/47 事件一致；
  2. 模板展开必须用 Aegisub 的 Karaoke Templater：调用随包的 aegisub-cli.exe + automation 脚本，
     与 Aegisub 内跑出来的结果完全一致；
  3. 演唱者卡上色.lua 在模板展开之后跑。脚本宏名是中文，aegisub-cli 不支持中文宏名，
     运行时生成一份 ASCII 宏名的补丁副本。
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from . import alignment, assfile, audio, colors, projects, settings, singers, storage, template_params, timing
from . import styles as style_lib

CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0

DEFAULT_PARAMS = {
    "advance": 3000,
    "extend": 1000,
    "sep": 4000,
    "countdown": True,
    "countdown_text": "●●●",
    "play_res": [1920, 1080],
    "singer_color": True,
    "sweep": True,
}

# 模板里被引用、但 1.ASS 没定义的样式：先从同类样式克隆一份，后续交给样式管理器
STYLE_FALLBACKS = {
    "标题": ("演唱者", {"Fontsize": "110", "Alignment": "8", "MarginV": "120"}),
    "歌手": ("演唱者", {"Fontsize": "90", "Alignment": "8", "MarginV": "240"}),
    "专辑": ("演唱者", {"Fontsize": "64", "Alignment": "8", "MarginV": "340"}),
    "进度": ("Intro", {"Fontsize": "90", "Alignment": "2"}),
    "和声K1": ("和声", {"MarginV": "670"}),
    "和声K2": ("和声", {"MarginV": "40"}),
    "和声K1翻译": ("和声翻译", {"MarginV": "610"}),
    "和声K2翻译": ("和声翻译", {"MarginV": "170"}),
}

SINGER_SCRIPT = "演唱者卡上色.lua"
SINGER_REGISTER = "aegisub.register_macro(script_name, script_description, singer_card)"
SINGER_REGISTER_ASCII = (
    'aegisub.register_macro("SingerColor/Apply", script_description, singer_card)')
TEMPLATE_MACRO = "Apply karaoke template"
SINGER_MACRO = "SingerColor/Apply"


class TemplateError(RuntimeError):
    """模板链路的可读错误。"""


class Cancelled(RuntimeError):
    """用户取消。"""


# ---------------------------------------------------------------- 工具链
def builtin_template() -> Path:
    return Path(__file__).resolve().parent.parent / "resources" / "template_k1k2.ass"


def tools_dir() -> Path:
    return storage.program_dir() / "tools"


def toolchain_info() -> dict:
    """找 aegisub-cli 和 automation 目录；返回给 ⑤ 页面显示。"""
    info = {"ok": False, "cli": "", "automation": "", "reason": ""}
    tools = tools_dir()
    cli_candidates = [tools / "aegisub-cli.exe"]
    env_cli = os.environ.get("KARA_AEGISUB_CLI")
    if env_cli:
        p = Path(env_cli)
        cli_candidates.append(p if p.suffix.lower() == ".exe" else p / "aegisub-cli.exe")
    cli = next((p for p in cli_candidates if p.is_file()), None)
    auto_candidates = [tools / "automation"]
    env_auto = os.environ.get("KARA_AEGISUB_AUTOMATION")
    if env_auto:
        auto_candidates.append(Path(env_auto))
    auto_candidates.append(Path(r"C:\Program Files\Aegisub\automation"))
    automation = next((p for p in auto_candidates
                       if (p / "autoload" / "kara-templater.lua").is_file()), None)
    info["cli"] = str(cli) if cli else ""
    info["automation"] = str(automation) if automation else ""
    if not cli:
        info["reason"] = f"缺少 aegisub-cli.exe：放到 {tools / 'aegisub-cli.exe'}"
    elif not automation:
        info["reason"] = "缺少 Aegisub automation 脚本：kara-templater.lua / karaskel.lua"
    else:
        info["ok"] = True
    return info


def pack_info(path: Path) -> dict:
    """读模板包：样式数、模板行数、PlayRes、缺样式、字体。"""
    doc = assfile.load(path)
    names = {st.name for st in doc.styles}
    templates = sum(1 for e in doc.events if e.comment
                    and e.effect.lower().startswith(("template", "code")))
    missing = [name for name in STYLE_FALLBACKS if name not in names]
    fonts = []
    for st in doc.styles:
        font = st.values.get("Fontname", "")
        if font and font not in fonts:
            fonts.append(font)
    play = [doc.info.get("PlayResX"), doc.info.get("PlayResY")]
    return {"path": str(path), "styles": len(doc.styles), "templates": templates,
            "missing_styles": missing, "fonts": fonts,
            "play_res": [int(x) for x in play if x and str(x).isdigit()] or None}


# ---------------------------------------------------------------- 输入/交错
def _artifact(project: dict) -> dict:
    # build 会保留旧时间轴，同时补齐后来在①新增的歌词页，空页也保留。
    art = alignment.build(project)
    if not art:
        raise TemplateError("还没有④时轴：先完成「④ 编辑时轴」")
    return art


def karaoke_rows(artifact: dict,
                 translation_map: dict[tuple[int, int], str] | None = None
                 ) -> list[dict]:
    """④ artifact → 单层卡拉OK行，每行一整串 {\\kX} 文本。

    行内局部演唱者标成 {\\-名字} 内联标签：只在切换演唱者的第一个音节前写一次；
    如果回到整行默认演唱者，会补回 {\\-默认名字}。多人用分号连接。

    translation_map 的 key 是 (page_index, line_index)，用于 ⑤ 翻译轨。
    """
    rows = []
    for page_index, page in enumerate(artifact.get("pages") or []):
        for line_index, line in enumerate(page.get("lines") or []):
            units = line.get("units") or []
            if not units:
                continue
            start = int(line.get("start", 0))
            end = int(line.get("end", start))
            if end <= start:
                end = start + 1000
            actor = str(line.get("actor") or line.get("singer") or "").strip()
            rows.append({"start": start, "end": end,
                         "text": units_to_karaoke_text_actors(units, actor),
                         "actor": actor, "effect": "karaoke",
                         "page_index": page_index,
                         "line_index": line_index,
                         "page_name": str(page.get("name") or "主词"),
                         "translation": (translation_map or {}).get(
                             (page_index, line_index), ""),
                         "translation_actors": [
                             str(value or "").strip()
                             for value in (line.get("translation_actors") or [])]})
    return rows


def _clean_actor_tag(actor: str) -> str:
    return re.sub(r'[\\{}]', "", str(actor or "")).strip()


def _singer_display_lookup(project: dict | None) -> dict[str, str]:
    """根据工程演唱者记录建立「标签名 -> 显示名」映射：标签名可为别名或本名，显示名为原名。"""
    mapping: dict[str, str] = {}
    for rec in singers.project_singers(project) if project else []:
        name = str(rec.get("name") or "").strip()
        if not name:
            continue
        mapping[name] = name
        for alias in rec.get("aliases") or []:
            a = str(alias or "").strip()
            if a:
                mapping.setdefault(a, name)
    return mapping


def collect_project_singer_card_items(project: dict | None) -> list[dict]:
    """按字幕出现顺序采集演唱者卡条目 [{"actor": 标签名, "display": 展示名}, ...]。"""
    if not project:
        return []
    display_map = _singer_display_lookup(project)
    art = _artifact(project)
    ordered_actors: list[str] = []
    seen: set[str] = set()
    for page in art.get("pages") or []:
        for line in page.get("lines") or []:
            line_actor = str(line.get("actor") or line.get("singer") or "").strip()
            units = line.get("units") or []
            if units:
                for u in units:
                    act = str(u.get("actor") or line_actor or "").strip()
                    if act and act not in seen:
                        seen.add(act)
                        ordered_actors.append(act)
            elif line_actor and line_actor not in seen:
                seen.add(line_actor)
                ordered_actors.append(line_actor)
    if not ordered_actors:
        for rec in singers.project_singers(project):
            name = str(rec.get("name") or "").strip()
            aliases = [str(a or "").strip() for a in (rec.get("aliases") or []) if str(a or "").strip()]
            actor_key = aliases[0] if aliases else name
            if actor_key and actor_key not in seen:
                seen.add(actor_key)
                ordered_actors.append(actor_key)
    return [
        {"actor": act, "display": display_map.get(act, act)}
        for act in ordered_actors
    ]


def parse_singer_card_spec(spec: str, project: dict | None = None) -> list[dict]:
    """解析用户输入的演唱者显示卡文本，支持「白上吹雪=白上フブキ, 大神澪=大神ミオ」或换行分隔。"""
    display_map = _singer_display_lookup(project)
    items: list[dict] = []
    for raw in re.split(r"[\n,，]+", str(spec or "")):
        part = raw.strip()
        if not part:
            continue
        if "=" in part:
            act, disp = part.split("=", 1)
        elif ":" in part or "：" in part:
            act, disp = re.split(r"[:：]", part, maxsplit=1)
        else:
            act, disp = part, display_map.get(part, part)
        act = _clean_actor_tag(act)
        disp = disp.strip() or act
        if act:
            items.append({"actor": act, "display": disp})
    return items


def format_singer_card_text(items: list[dict]) -> str:
    """生成与「演唱者卡上色.lua」联动的演唱者卡 \\k 文本。"""
    chunks: list[str] = []
    for item in items:
        actor = _clean_actor_tag(item.get("actor") or "")
        disp = str(item.get("display") or actor).strip()
        if not actor or not disp:
            continue
        chunks.append(f"{{\\k1}}{{\\-{actor}}}●{disp}●")
    return " ".join(chunks)


def format_player_title_text(title: str) -> str:
    """格式化音乐播放器「标题」行，支持 Last|<ラスト-resort|<リゾート 分段带 \\k100000。"""
    raw = str(title or "").strip()
    if not raw:
        return ""
    if "\\k" in raw.lower():
        return raw
    if "-" in raw and not raw.startswith("-") and not raw.endswith("-"):
        parts = raw.split("-")
        out = f"{{\\k100000}}{{\\k100000}}{parts[0].strip()}"
        for seg in parts[1:]:
            seg_clean = seg.strip()
            out += f"{{\\k100000}}-{{\\k100000}}{seg_clean}"
        return out
    return f"{{\\k100000}}{{\\k100000}}{raw}"


def format_player_meta_text(text: str) -> str:
    raw = str(text or "").strip()
    if not raw:
        return ""
    if "\\k" in raw.lower():
        return raw
    return f"{{\\k100000}}{{\\k100000}}{raw}"


def build_overlay_events(project: dict, params: dict, max_end_ms: int,
                         doc: assfile.AssFile | None = None,
                         log=None, media_end_ms: int = 0) -> list[assfile.Event]:
    """构造「演唱者显示卡」与「音乐播放器模式」事件。

    演唱者显示卡持续到最晚字幕结束；音乐播放器连同进度条持续到字幕结束
    与素材结束中较晚的那个，避免整曲结尾没有播放器信息。
    """
    if max_end_ms <= 0:
        return []
    raw_extras = params.get("extras")
    if not isinstance(raw_extras, dict):
        raw_extras = (project or {}).get("template_extras")
    if not isinstance(raw_extras, dict):
        return []

    available_styles = ({s.name for s in doc.styles} if doc is not None else None)
    events: list[assfile.Event] = []
    player_end_ms = max(max_end_ms, int(media_end_ms or 0))

    def can_use_style(style_name: str) -> bool:
        if available_styles is None or style_name in available_styles:
            return True
        if callable(log):
            log(f"当前模板缺少「{style_name}」样式，已跳过对应显示层")
        return False

    singer_cfg = raw_extras.get("singer_card") or {}
    if isinstance(singer_cfg, dict) and singer_cfg.get("enabled"):
        items = singer_cfg.get("items")
        if isinstance(items, str):
            parsed = parse_singer_card_spec(items, project)
        elif isinstance(items, list):
            parsed = [
                {"actor": _clean_actor_tag(it.get("actor") or ""),
                 "display": str(it.get("display") or it.get("actor") or "").strip()}
                for it in items if isinstance(it, dict)
            ]
        else:
            parsed = []
        if not parsed and singer_cfg.get("spec"):
            parsed = parse_singer_card_spec(str(singer_cfg["spec"]), project)
        if not parsed:
            parsed = collect_project_singer_card_items(project)
        if len(parsed) < 2:
            if callable(log) and parsed:
                log("演唱者显示卡需要至少 2 位演唱者，已跳过")
        else:
            card_text = format_singer_card_text(parsed)
            if card_text and can_use_style("演唱者"):
                events.append(_event(0, 0, max_end_ms, "演唱者", "karaoke", card_text, name=""))

    player_cfg = raw_extras.get("music_player") or {}
    if isinstance(player_cfg, dict) and player_cfg.get("enabled"):
        actor = _clean_actor_tag(player_cfg.get("actor") or "")
        meta = (project or {}).get("meta") or {}
        title_txt = format_player_title_text(
            player_cfg.get("title") or meta.get("title") or (project or {}).get("title") or "")
        artist_txt = format_player_meta_text(
            player_cfg.get("artist") or meta.get("artist") or (project or {}).get("artist") or "")
        album_txt = format_player_meta_text(player_cfg.get("album") or "")
        progress_txt = str(player_cfg.get("progress") or "————————————").strip() or "————————————"
        for st_name, txt in (("标题", title_txt),
                             ("歌手", artist_txt),
                             ("专辑", album_txt),
                             ("进度", progress_txt)):
            if txt and can_use_style(st_name):
                events.append(_event(0, 0, player_end_ms, st_name, "karaoke", txt, name=actor))
    return events


def units_to_karaoke_text_actors(units: list[dict],
                                 default_actor: str = "") -> str:
    """逐音 k 文本；按换人位置插入 Aegisub inline-fx 标签。

    相邻的两个带振假名的正文单元，如「不|ふ」「乱|ら」，默认会被 Karaskel
    合并成一个注音布局组，显示成连续的「ふらん」。标注页的视觉单元是
    「不 / ふ」「乱 / らん」分开的，这里给后一个单元的振假名加 `!` 前缀，
    强制 Karaskel 断组，让视频里的注音分组与标注页一致。
    """
    # 从空格开始，保证每行正文的第一个音节前一定有 {\-演唱者}；
    # 否则单演唱者行，即行级 actor 相同的行，不会输出任何 inline-fx 标签。
    current = ""
    out: list[str] = []
    previous_visual_has_furi = False
    for unit in units:
        dur = max(0, int(unit.get("dur", 0)))
        effective = str(unit.get("actor") or default_actor or "").strip()
        actor_tag = ""
        if effective != current:
            tag_actor = _clean_actor_tag(effective)
            # 必须紧跟在 {\kX} 之后，否则 Aegisub parse_karaoke_data 会把标签归入前一音节。
            actor_tag = ("{\\-" + tag_actor + "}") if tag_actor else "{\\-}"
            current = effective
        marker = unit.get("marker")
        if marker:
            out.append(f"{{\\k{dur}}}{actor_tag}{marker}")
            continue
        base = unit.get("base", "")
        furi = unit.get("furi", "")
        if base not in ("", "#"):
            # 新视觉单元：若上一单元带注音、本单元也带注音，则强制断组。
            if furi and previous_visual_has_furi:
                furi = "!" + str(furi)
            previous_visual_has_furi = bool(furi)
        body = f"{base}|{furi}" if furi else base
        out.append(f"{{\\k{dur}}}{actor_tag}{body}")
    return "".join(out)


def effective_params(params: dict | None = None) -> dict:
    return {**DEFAULT_PARAMS, **settings.load_template_defaults(), **(params or {})}


def project_pages(project: dict | None) -> list[dict]:
    pages = ((project or {}).get("lyrics") or {}).get("pages") or []
    if not pages:
        art = alignment.normalize(((project or {}).get("artifacts") or {}).get("align"))
        pages = (art or {}).get("pages") or []
    out: list[dict] = []
    for idx, page in enumerate(pages):
        name = str(page.get("name") or ("主词" if idx == 0 else f"页{idx + 1}")).strip()
        out.append({"page_index": idx, "page_name": name or f"页{idx + 1}"})
    return out or [{"page_index": 0, "page_name": "主词"}]


def page_bound_style_group(project: dict | None, page_name: str,
                           page_index: int = 0) -> str:
    mapping = (project or {}).get("page_style_groups")
    if isinstance(mapping, dict):
        bound = str(mapping.get(page_name) or "").strip()
        if bound:
            return bound
    return "主词" if int(page_index) == 0 else ""


def _page_has_content(project: dict | None, page_index: int, page_name: str) -> bool:
    lyrics_pages = ((project or {}).get("lyrics") or {}).get("pages") or []
    src_page = next((p for p in lyrics_pages if str(p.get("name") or "").strip() == page_name), None)
    if src_page is None and 0 <= page_index < len(lyrics_pages):
        src_page = lyrics_pages[page_index]
    if isinstance(src_page, dict) and str(src_page.get("original") or "").strip():
        return True
    art = alignment.normalize(((project or {}).get("artifacts") or {}).get("align"))
    art_pages = (art or {}).get("pages") or []
    art_page = next((p for p in art_pages if str(p.get("name") or "").strip() == page_name), None)
    if art_page is None and 0 <= page_index < len(art_pages):
        art_page = art_pages[page_index]
    if isinstance(art_page, dict):
        for ln in art_page.get("lines") or []:
            if str(ln.get("text") or "").strip():
                return True
            if any(str(u.get("base") or u.get("furi") or "").strip() for u in (ln.get("units") or [])):
                return True
    return False


def unbound_nonempty_pages(project: dict | None,
                           style_groups: dict | None = None) -> list[str]:
    groups = (settings.load_style_groups({"style_groups": style_groups})
              if style_groups is not None else settings.load_style_groups())
    missing: list[str] = []
    for pg in project_pages(project):
        pname = pg["page_name"]
        pidx = pg["page_index"]
        bound = page_bound_style_group(project, pname, pidx)
        if bound and bound in groups:
            continue
        if _page_has_content(project, pidx, pname):
            missing.append(pname)
    return missing


def project_track_bindings(project: dict | None,
                           bindings: dict | None = None) -> list[dict]:
    proj = project or {}
    trans_cfg = proj.get("translation")
    if not isinstance(trans_cfg, dict) or "enabled" not in trans_cfg:
        trans_cfg = (proj.get("template_params") or {}).get("translation")
    with_trans = bool(trans_cfg.get("enabled", True)) if isinstance(trans_cfg, dict) else True
    out: list[dict] = []
    if bindings is not None:
        for pg in project_pages(project):
            resolved = settings.resolve_track_binding(
                pg["page_name"], pg["page_index"], bindings,
                with_translation=with_trans)
            out.append({
                "page_index": pg["page_index"],
                "page_name": pg["page_name"],
                "bound": True,
                "style_group": resolved.get("rule_key", ""),
                **resolved,
            })
        return out

    groups = settings.load_style_groups()
    for pg in project_pages(project):
        pname = pg["page_name"]
        pidx = pg["page_index"]
        bound_name = page_bound_style_group(project, pname, pidx)
        resolved = settings.resolve_style_group(
            bound_name, pidx, groups, with_translation=with_trans)
        if resolved is None:
            out.append({
                "page_index": pidx,
                "page_name": pname,
                "bound": False,
                "style_group": "",
                "mode": "dual",
                "styles": [],
                "no_trans_styles": [],
                "trans_styles": [],
                "countdown": False,
            })
        else:
            out.append({
                "page_index": pidx,
                "page_name": pname,
                "bound": True,
                **resolved,
            })
    return out


def style_usage_map(project: dict | None,
                    bindings: dict | None = None) -> dict[str, list[str]]:
    if not project:
        return {}
    usage: dict[str, list[str]] = {}

    def add(style_name: str, label: str) -> None:
        key = str(style_name or "").strip()
        if not key:
            return
        bucket = usage.setdefault(key, [])
        if label not in bucket:
            bucket.append(label)

    for info in project_track_bindings(project, bindings):
        pname = info["page_name"]
        styles = info.get("styles") or []
        trans = info.get("trans_styles") or []
        single = info.get("mode") == "single" or len(styles) <= 1
        for i, st in enumerate(styles):
            add(st, pname if single else f"{pname}·层{i + 1}")
        for i, tst in enumerate(trans):
            if tst:
                add(tst, f"{pname}·译" if single else f"{pname}·译{i + 1}")
    return usage


def all_translation_styles(project: dict | None = None,
                           bindings: dict | None = None) -> set[str]:
    out = set(TRANSLATION_STYLES)
    for grp in settings.load_style_groups().values():
        for tst in grp.get("trans_styles") or []:
            if str(tst or "").strip():
                out.add(str(tst).strip())
    if bindings is not None:
        rules = settings.load_track_bindings({"track_bindings": bindings})
        for rule in rules.values():
            for tst in rule.get("trans_styles") or []:
                if str(tst or "").strip():
                    out.add(str(tst).strip())
    if project:
        for info in project_track_bindings(project, bindings):
            for tst in info.get("trans_styles") or []:
                if str(tst or "").strip():
                    out.add(str(tst).strip())
    return out


def interleave_rows(rows: list[dict], params: dict,
                    bindings: dict | None = None,
                    *, page_style_groups: dict | None = None) -> tuple[list[dict], list[dict]]:
    if not rows:
        return [], []
    params = effective_params(params)
    groups: dict[tuple[int, str], list[dict]] = {}
    order: list[tuple[int, str]] = []
    for row in rows:
        pidx = int(row.get("page_index", 0) or 0)
        pname = str(row.get("page_name") or ("主词" if pidx == 0 else f"页{pidx + 1}")).strip()
        key = (pidx, pname)
        if key not in groups:
            groups[key] = []
            order.append(key)
        groups[key].append(row)

    converted_all: list[dict] = []
    intros_all: list[dict] = []
    global_countdown = bool(params.get("countdown", True))
    trans_cfg = params.get("translation")
    with_trans = bool(params.get("_keep_trans_templates")) or (
        bool(trans_cfg.get("enabled", True)) if isinstance(trans_cfg, dict) else True
    )

    style_groups = settings.load_style_groups() if bindings is None else None
    for pidx, pname in order:
        if bindings is not None:
            binding = settings.resolve_track_binding(
                pname, pidx, bindings, with_translation=with_trans)
        else:
            gname = str((page_style_groups or {}).get(pname) or "").strip()
            binding = settings.resolve_style_group(
                gname, pidx, style_groups, with_translation=with_trans)
            if binding is None:
                binding = settings.resolve_style_group(
                    "主词", 0, style_groups, with_translation=with_trans)
        styles = list(binding.get("styles") or ["K1", "K2"])
        trans_styles = list(binding.get("trans_styles") or [])
        style_to_trans = {
            st: (trans_styles[i] if i < len(trans_styles) else "")
            for i, st in enumerate(styles)
        }
        page_rows = sorted(
            groups[(pidx, pname)],
            key=lambda r: (int(r.get("start", 0)), int(r.get("end", 0)),
                           int(r.get("line_index", 0))),
        )
        page_cd = global_countdown and bool(binding.get("countdown", False))
        converted, intros = timing.interleave(
            page_rows, styles,
            advance=int(params["advance"]), extend=int(params["extend"]),
            sep=int(params["sep"]), countdown=page_cd,
            countdown_text=str(params["countdown_text"]), countdown_style="Intro")
        for ev in converted:
            ev["trans_style"] = style_to_trans.get(ev.get("style", ""), "")
        converted_all.extend(converted)
        intros_all.extend(intros)

    converted_all.sort(key=lambda r: (
        int(r.get("start", 0)), int(r.get("end", 0)),
        int(r.get("page_index", 0) or 0), int(r.get("line_index", 0) or 0)))
    intros_all.sort(key=lambda r: (int(r.get("start", 0)), int(r.get("end", 0))))
    return converted_all, intros_all


# ---------------------------------------------------------------- 翻译轨
TRANSLATION_EFFECT = "kara_translation"
TRANSLATION_STYLE_MAP = {
    "K1": "K1翻译", "K2": "K2翻译", "K3": "K3翻译", "K4": "K4翻译",
    "和声": "和声翻译", "和声K1": "和声K1翻译", "和声K2": "和声K2翻译",
    "Default": "K1翻译",
}


def _strip_translation_line(raw: str) -> str:
    _stamp, body = alignment.parse_timestamp(str(raw or ""))
    return body.strip()


def translation_line_count(project: dict) -> int:
    """工程歌词翻译轨里的有效行数，与 _translation_map 共用同一套行过滤规则。"""
    pages = (project or {}).get("lyrics", {}).get("pages") or []
    total = 0
    for page in pages:
        orig_raw = str(page.get("original") or "")
        trans_raw = str(page.get("translation") or "")
        if orig_raw.splitlines():
            pairs = alignment.extract_effective_lines(orig_raw, trans_raw)
            if pairs:
                total += sum(1 for _o, t in pairs if _strip_translation_line(t))
                continue
        total += sum(1 for line in trans_raw.splitlines()
                     if _strip_translation_line(line))
    return total


def _translation_map(project: dict, artifact: dict) -> dict[tuple[int, int], str]:
    """把「导入歌词」页的翻译行对齐到 ④ 的页/行序号。"""
    lyrics_pages = (project or {}).get("lyrics", {}).get("pages") or []
    by_name: dict[str, dict] = {}
    for page in lyrics_pages:
        by_name.setdefault(str(page.get("name") or ""), page)
    out: dict[tuple[int, int], str] = {}
    for page_index, art_page in enumerate(artifact.get("pages") or []):
        name = str(art_page.get("name") or "")
        source = by_name.get(name)
        if source is None and page_index < len(lyrics_pages):
            source = lyrics_pages[page_index]
        if source is None:
            continue
        candidates: list[str] = []
        if str(source.get("original") or "").splitlines():
            for _orig, text in alignment.extract_effective_lines(
                str(source.get("original") or ""),
                str(source.get("translation") or ""),
            ):
                candidates.append(_strip_translation_line(text))
        if not candidates:
            trans_lines = str(source.get("translation") or "").splitlines()
            candidates = [_strip_translation_line(line)
                          for line in trans_lines if line.strip()]
        art_lines = art_page.get("lines") or []
        for line_index in range(len(art_lines)):
            text = candidates[line_index] if line_index < len(candidates) else ""
            if text:
                out[(page_index, line_index)] = text
    return out


def translation_map(project: dict) -> dict[tuple[int, int], str]:
    """UI 用：翻译原文按 ④ 对齐页/行序号映射。"""
    artifact = alignment.build(project) if project else None
    if not artifact:
        return {}
    return _translation_map(project, artifact)


def _translation_k_cs(speed) -> int:
    """UI 的「渐变速度」就是每个翻译字的 \\k 时长，单位为 10ms。"""
    try:
        value = int(round(float(speed)))
    except (TypeError, ValueError):
        value = 3
    return max(1, min(50, value))


def translation_speed(project: dict | None = None) -> int:
    """工程翻译设置的逐字 \\k，即「渐变速度」，范围 1–50，默认 3。"""
    cfg = ((project or {}).get("translation") or {})
    return _translation_k_cs(cfg.get("speed", 3))


def _translation_style(row: dict) -> str:
    if "trans_style" in row:
        return str(row.get("trans_style") or "").strip()
    if "和声" in str(row.get("page_name") or ""):
        return "和声翻译"
    base = str(row.get("style") or "K1")
    return TRANSLATION_STYLE_MAP.get(base, settings.derive_translation_style(base))


TRANSLATION_STYLES = set(TRANSLATION_STYLE_MAP.values())
TRANSLATION_TEMPLATE_EFFECTS = {
    "shadow_trans", "base_trans", "furigana_base_trans",
}


def _translation_source_from_rows(converted: list[dict], speed) -> list[assfile.Event]:
    """翻译作为 K1翻译/K2翻译/和声翻译 的模板源行。

    ASS 脚本自身已经有 shadow_trans/base_trans/furigana_base_trans，
    这里只负责每行时间对齐，并给每个字一个 {\\kx}，x 为渐变速度值。
    """
    k_cs = _translation_k_cs(speed)
    events: list[assfile.Event] = []
    for row in converted:
        body = str(row.get("translation") or "").strip()
        if not body:
            continue
        t_style = _translation_style(row)
        if not t_style:
            continue
        # 每个字符一个 k 标签；逐字演唱者色用 inline-fx 标签插入，
        # 翻译视图里按字标注的颜色和模板 grad_color 的取色保持一致。
        line_actor = str(row.get("actor") or "").strip()
        per_char = [str(value or "").strip()
                    for value in (row.get("translation_actors") or [])]
        pieces: list[str] = []
        current_inline: str | None = None
        for index, char in enumerate(body):
            desired = (per_char[index]
                       if index < len(per_char) and per_char[index]
                       else line_actor)
            inline = _clean_actor_tag(desired)
            actor_tag = ""
            if inline != (current_inline or ""):
                # 必须紧跟在 {\kX} 之后，否则 Aegisub 会把换人标签归入前一字符。
                actor_tag = ("{\\-" + inline + "}") if inline else "{\\-}"
                current_inline = inline
            pieces.append(f"{{\\k{k_cs}}}{actor_tag}{char}")
        events.append(_event(
            0, int(row["start"]), int(row["end"]),
            t_style, "karaoke", "".join(pieces),
            name=line_actor))
    return events


def translation_source_events(project: dict,
                              params: dict | None = None
                              ) -> list[assfile.Event]:
    params = effective_params(params)
    cfg = params.get("translation") or {}
    if not isinstance(cfg, dict):
        cfg = {}
    artifact = _artifact(project)
    trans_map = _translation_map(project, artifact)
    if not trans_map:
        return []
    rows = karaoke_rows(artifact, trans_map)
    converted, _intros = interleave_rows(
        rows, params, page_style_groups=(project or {}).get("page_style_groups"))
    return _translation_source_from_rows(converted, cfg.get("speed", 3))


def _translation_template_ok(doc: assfile.AssFile,
                             extra_styles: set[str] | None = None) -> bool:
    styles = {style.name for style in doc.styles}
    known = TRANSLATION_STYLES | (extra_styles or set())
    if not any(name in styles for name in known):
        return False
    names = {event.name for event in doc.events if event.comment}
    return bool(TRANSLATION_TEMPLATE_EFFECTS & names)


def _translation_only_doc(project: dict, params: dict, log
                          ) -> tuple[assfile.AssFile, list[assfile.Event]]:
    """生成只含翻译源行的临时模板文档，复用 ASS 自带 trans 模板。"""
    merge_params = {**params,
                    "_keep_trans_templates": True,
                    "translation": {
                        **(params.get("translation") or {}),
                        "enabled": False, "auto": False}}
    doc, _stats = _merge(project, merge_params, log)
    source = translation_source_events(project, params)
    used_trans = {event.style for event in source if event.style}
    if used_trans:
        _ensure_bound_styles(doc, set(), used_trans, log)
        _ensure_template_style_hooks(doc, set(), used_trans, log)
        _normalize_fonts(doc, log)
        _normalize_translation_metrics(doc, log, used_trans)
        _ensure_furigana_styles(doc, log)
    doc.events = [event for event in doc.events if event.comment]
    doc.events.extend(source)
    # 模板注释必须排在源行前，Aegisub 的 macro 校验只扫描前若干行。
    doc.events.sort(key=lambda event: (not event.comment, event.start, event.end))
    return doc, source


def _render_translation_events(project: dict, workdir: Path, params: dict,
                               log) -> list[assfile.Event]:
    """用项目 ASS 自带的 trans 模板，单独把翻译渲染成成品 fx 事件。"""
    info = toolchain_info()
    if not info["ok"]:
        raise TemplateError(info["reason"])
    cli = Path(info["cli"])
    automation = Path(info["automation"])
    doc, source = _translation_only_doc(project, params, log)
    if not source:
        return []
    if not _translation_template_ok(doc, all_translation_styles(project)):
        raise TemplateError("当前模板没有可用的翻译样式或 trans 模板")
    src = Path(workdir) / "_translation_src.ass"
    out = Path(workdir) / "_translation_out.ass"
    assfile.save(doc, src)
    try:
        _run_cli(cli, automation / "autoload" / "kara-templater.lua",
                 src, out, TEMPLATE_MACRO, log, lambda: False)
        rendered = assfile.load(out)
    finally:
        for path in (src, out):
            try:
                path.unlink()
            except OSError:
                pass
    return [event for event in rendered.events if not event.comment]


def remove_translations(workdir: Path, main_name: str = "main.ass",
                        extra_styles: set[str] | None = None) -> int:
    """移除 main.ass 里所有翻译轨事件和源行注释，保留原词特效。"""
    main_path = Path(workdir) / main_name
    if not main_path.is_file():
        return 0
    doc = assfile.load(main_path)
    trans_set = TRANSLATION_STYLES | all_translation_styles() | (extra_styles or set())
    kept = [event for event in doc.events
            if (event.style not in trans_set
                and event.effect != "kara_translation")]
    removed = len(doc.events) - len(kept)
    if removed:
        doc.events = kept
        assfile.save(doc, main_path)
    return removed


def clean_translation_source_comments(workdir: Path,
                                      main_name: str = "main.ass",
                                      extra_styles: set[str] | None = None) -> int:
    """Templater 过后歌手卡脚本会把源行留成注释，这里清掉不影响渲染。"""
    main_path = Path(workdir) / main_name
    if not main_path.is_file():
        return 0
    doc = assfile.load(main_path)
    trans_set = TRANSLATION_STYLES | all_translation_styles() | (extra_styles or set())
    kept = [event for event in doc.events
            if not (event.comment and event.style in trans_set)]
    removed = len(doc.events) - len(kept)
    if removed:
        doc.events = kept
        assfile.save(doc, main_path)
    return removed


def inject_translations(project: dict, workdir: Path,
                        params: dict | None = None,
                        main_name: str = "main.ass",
                        log=None) -> dict:
    """手动应用：用模板自带的 trans 模板重渲染翻译并追加到 main.ass。"""
    log = log or (lambda _line: None)
    params = effective_params(params)
    main_path = Path(workdir) / main_name
    if not main_path.is_file():
        raise TemplateError("还没有 main.ass：请先点击「应用模板」")
    cfg = params.get("translation") or {}
    if not isinstance(cfg, dict):
        cfg = {}
    k_cs = _translation_k_cs(cfg.get("speed", 3))
    source = translation_source_events(project, params)
    trans_set = all_translation_styles(project)
    if not source:
        removed = remove_translations(workdir, main_name, trans_set)
        return {"applied": False, "rows": 0, "events": 0,
                "removed": removed, "speed": k_cs,
                "k_cs": k_cs, "k_ms": k_cs * 10,
                "styles": [], "fallback_styles": []}
    try:
        rendered = _render_translation_events(project, workdir, params, log)
    except TemplateError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise TemplateError(f"翻译渲染失败：{exc}") from exc
    if not rendered:
        raise TemplateError("翻译模板没有生成任何事件")
    doc = assfile.load(main_path)
    # 旧 main.ass 里的翻译样式可能仍带 Encoding=134 / 缺字体名；
    # 先归一，保证这次重渲染出的逐字坐标与 libass 实际字宽一致。
    _normalize_fonts(doc, log)
    _normalize_translation_metrics(doc, log, trans_set)
    doc.events = [event for event in doc.events
                  if (event.style not in trans_set
                      and event.effect != "kara_translation")]
    comments = [event for event in doc.events if event.comment]
    dialogues = [event for event in doc.events if not event.comment]
    dialogues.extend(rendered)
    dialogues.sort(key=lambda event: (event.start, event.end,
                                      event.layer, event.style))
    doc.events = comments + dialogues
    assfile.save(doc, main_path)
    styles = sorted({event.style for event in rendered})
    log(f"翻译轨已按模板渲染：{len(source)} 行 → {len(rendered)} 条 · "
        f"每字 k{k_cs} · {','.join(styles)}")
    return {"applied": True, "rows": len(source), "events": len(rendered),
            "speed": k_cs, "k_cs": k_cs, "k_ms": k_cs * 10,
            "styles": styles, "fallback_styles": []}


# ---------------------------------------------------------------- 模板合并
def _ensure_styles(doc: assfile.AssFile, log) -> list[str]:
    added = []
    names = {st.name for st in doc.styles}
    for name, (base_name, overrides) in STYLE_FALLBACKS.items():
        if name in names:
            continue
        base = doc.style(base_name)
        if base is None:
            log(f"模板缺少样式 {name}，也找不到参考样式 {base_name}，跳过")
            continue
        style = base.clone(name)
        style.values.update(overrides)
        doc.styles.append(style)
        names.add(name)
        added.append(name)
    if added:
        log(f"模板缺样式，已按同类样式补齐：{'、'.join(added)}")
    return added


def _check_required_styles(doc: assfile.AssFile,
                           extra_required: set[str] | None = None) -> None:
    names = {st.name for st in doc.styles}
    required = ["Default", "Intro"] + sorted(extra_required or set())
    if not extra_required:
        required.extend(["K1", "K2"])
    missing = [n for n in dict.fromkeys(required) if n not in names]
    if missing:
        raise TemplateError("模板缺少基础样式：" + "、".join(missing))


def _ensure_bound_styles(doc: assfile.AssFile,
                         main_styles: set[str],
                         trans_styles: set[str],
                         log) -> list[str]:
    added: list[str] = []
    existing = {st.name for st in doc.styles}
    main_base = doc.style("K1") or doc.style("Default")
    trans_base = doc.style("K1翻译") or doc.style("Default")
    for name in sorted(main_styles):
        if not name or name in existing:
            continue
        base = (doc.style(name[:-3]) if name.endswith("无翻译") else None) or main_base
        if base is not None:
            doc.styles.append(base.clone(name))
            existing.add(name)
            added.append(name)
    for name in sorted(trans_styles):
        if not name or name in existing:
            continue
        if trans_base is not None:
            doc.styles.append(trans_base.clone(name))
            existing.add(name)
            added.append(name)
    if added and log:
        log("自动补齐绑定样式：" + "、".join(added))
    return added


_STYLE_TABLE_RE = re.compile(r'remember\("style_table"\s*,\s*\{')
_TRANS_TABLE_RE = re.compile(r'remember\("trans_style_table"\s*,\s*\{')


def _lua_str(text: str) -> str:
    """将任意文本安全转义为 Lua 双引号字符串字面量。"""
    s = str(text or "").replace("\r", "").replace("\n", "")
    s = s.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{s}"'


def _lua_table_span(text: str, marker_re: re.Pattern[str]) -> tuple[int, int] | None:
    match = marker_re.search(text)
    if not match:
        return None
    start = match.end()
    depth, i = 1, start
    while i < len(text):
        if text[i] == "{":
            depth += 1
        elif text[i] == "}":
            depth -= 1
            if depth == 0:
                return start, i
        i += 1
    return None


def _inject_trans_fxgroup_into_code_syl(text: str) -> str:
    """为不含 fxgroup.trans 的纯净模板在 code syl all 行现场注入翻译分组逻辑。"""
    if "fxgroup.trans=" in text:
        return text
    trans_stmt = ' fxgroup.trans=(recall("trans_style_table")[line.styleref.name]==true);'
    if "fxgroup.normal=" in text:
        text = text.replace("fxgroup.normal=", trans_stmt.lstrip() + " fxgroup.normal=", 1)
    else:
        text = text.rstrip() + trans_stmt
    if "not fxgroup.trans" not in text:
        text = re.sub(r"fxgroup\.normal\s*=\s*\(", "fxgroup.normal=(not fxgroup.trans and ", text, count=1)
    return text


def _ensure_template_style_hooks(doc: assfile.AssFile,
                                 main_styles: set[str],
                                 trans_styles: set[str],
                                 log=None,
                                 replace: bool = False) -> list[str]:
    """把当前工程用到的样式同步注册进模板的 style_table 和翻译分组。"""
    added: list[str] = []
    clean_main = sorted({str(s).strip() for s in main_styles if str(s).strip()})
    clean_trans = sorted({str(s).strip() for s in trans_styles if str(s).strip()})
    has_trans_table_hook = any(
        ev.comment and "trans_style_table" in ev.text for ev in doc.events
    )
    for event in doc.events:
        if not event.comment:
            continue
        if "style_table" in event.text and (replace or clean_main):
            span = _lua_table_span(event.text, _STYLE_TABLE_RE)
            if span:
                start, end = span
                if replace:
                    new_body = ",".join(f"[{_lua_str(n)}]=true" for n in clean_main)
                    event.text = event.text[:start] + new_body + event.text[end:]
                    added.extend(clean_main)
                else:
                    body = event.text[start:end]
                    new_entries: list[str] = []
                    for name in clean_main:
                        qname = _lua_str(name)
                        if (re.search(rf'(?:^|[,{{\s]){re.escape(name)}\s*=', body)
                                or f'[{qname}]' in body):
                            continue
                        new_entries.append(f"[{qname}]=true")
                        added.append(name)
                    if new_entries:
                        joiner = "" if not body.strip() else (
                            "" if body.rstrip().endswith(",") else ",")
                        event.text = (event.text[:end] + joiner
                                      + ",".join(new_entries) + event.text[end:])
        if clean_trans and "trans_style_table" in event.text:
            span = _lua_table_span(event.text, _TRANS_TABLE_RE)
            if span:
                start, end = span
                if replace:
                    new_body = ",".join(f"[{_lua_str(n)}]=true" for n in clean_trans)
                    event.text = event.text[:start] + new_body + event.text[end:]
                    added.extend(clean_trans)
                else:
                    body = event.text[start:end]
                    new_t: list[str] = []
                    for name in clean_trans:
                        qname = _lua_str(name)
                        if (re.search(rf'(?:^|[,{{\s]){re.escape(name)}\s*=', body)
                                or f'[{qname}]' in body):
                            continue
                        new_t.append(f"[{qname}]=true")
                        added.append(name)
                    if new_t:
                        joiner = "" if not body.strip() else (
                            "" if body.rstrip().endswith(",") else ",")
                        event.text = (event.text[:end] + joiner
                                      + ",".join(new_t) + event.text[end:])
        elif clean_trans and not has_trans_table_hook and "style_table" in event.text:
            entries = ",".join(f"[{_lua_str(n)}]=true" for n in clean_trans)
            event.text = event.text.rstrip() + f' remember("trans_style_table", {{{entries}}});'
            has_trans_table_hook = True
            added.extend(clean_trans)

        if clean_trans and "fxgroup.kara=" in event.text and "fxgroup.trans=" not in event.text:
            event.text = _inject_trans_fxgroup_into_code_syl(event.text)
        elif clean_trans and "fxgroup.trans=" in event.text:
            m = re.search(r"fxgroup\.trans\s*=\s*\(", event.text)
            if m:
                start = m.end()
                depth, i = 1, start
                in_str = False
                escaped = False
                while i < len(event.text):
                    ch = event.text[i]
                    if in_str:
                        if escaped:
                            escaped = False
                        elif ch == "\\":
                            escaped = True
                        elif ch == '"':
                            in_str = False
                    else:
                        if ch == '"':
                            in_str = True
                        elif ch == "(":
                            depth += 1
                        elif ch == ")":
                            depth -= 1
                            if depth == 0:
                                break
                    i += 1
                if depth == 0:
                    expr = event.text[start:i]
                    extra_clauses: list[str] = []
                    for name in clean_trans:
                        qname = _lua_str(name)
                        if qname in expr or f'"{name}"' in expr:
                            continue
                        extra_clauses.append(f" or line.styleref.name=={qname}")
                        added.append(name)
                    if extra_clauses:
                        event.text = (event.text[:i]
                                      + "".join(extra_clauses)
                                      + event.text[i:])
    if added and log:
        log("模板脚本已注册样式：" + "、".join(dict.fromkeys(added)))
    return added


def _event(layer: int, start: int, end: int, style: str, effect: str,
           text: str, comment: bool = False,
           name: str = "") -> assfile.Event:
    return assfile.Event(layer=layer, start=max(0, int(start)), end=max(0, int(end)),
                         style=style, name=name, effect=effect, text=text,
                         comment=comment)


FONT_FACE_ALIASES = {
    # ASS 里的“完整字面名”在 GDI/libass 中可能解析不一致，统一归一到实际字体名
    "source han serif": "Source Han Sans JP",
    "zen maru gothic black": "Zen Maru Gothic",
    "zen maru gothic bold": "Zen Maru Gothic",
}
_FONT_FILE_NAMES: set[str] | None = None


def _font_file_names() -> set[str]:
    """用户字体目录里实际存在的字体文件名，去掉分隔符和后缀。

    Windows 注册表可能漏登记用户字体。例如 1.ASS 使用的
    MarukoGothicCJKsc-Medium.ttf 只装了文件、没有 Fonts 键，
    但 GDI / fontconfig 仍能按完整字面名找到它，不能误判为缺字体。
    """
    global _FONT_FILE_NAMES
    if _FONT_FILE_NAMES is not None:
        return _FONT_FILE_NAMES
    names: set[str] = set()
    if os.name == "nt":
        roots = [
            Path(os.environ.get("WINDIR") or r"C:\Windows") / "Fonts",
            Path(os.environ.get("LOCALAPPDATA") or "") /
            "Microsoft" / "Windows" / "Fonts",
        ]
        for root in roots:
            try:
                entries = list(root.iterdir())
            except OSError:
                continue
            for item in entries:
                if item.suffix.lower() not in (".ttf", ".otf", ".ttc"):
                    continue
                key = re.sub(r"[^0-9a-z]+", "", item.stem.lower())
                if key:
                    names.add(key)
    _FONT_FILE_NAMES = names
    return names
FONT_FALLBACKS = ["Source Han Sans JP", "Microsoft YaHei", "Meiryo",
                  "Yu Gothic", "MS Gothic"]
_FONT_WEIGHT_WORDS = (
    "black", "heavy", "semibold", "bold", "medium", "normal", "regular",
    "light",
)


def _font_available(name: str, installed: list[str] | None = None) -> bool:
    if not name:
        return False
    installed = installed if installed is not None else _installed_fonts()
    if not installed:
        return True
    n = name.strip().lower()
    low = [f.lower() for f in installed]
    return any(n == f or n in f or f in n for f in low)


def _installed_font_match(name: str, installed: list[str]) -> str | None:
    """返回系统里真实存在的拼接字体名。

    Aegisub 的 text_extents 与 libass 必须解析到同一个实际字体；仅“模糊可用”
    会让测量用 Tahoma 回退、渲染却用 Maruko，从而出现逐字大空隙。
    """
    low = str(name or "").strip().lower()
    if not low:
        return None
    exact = [font for font in installed if font.lower() == low]
    if exact:
        return exact[0]
    file_key = re.sub(r"[^0-9a-z]+", "", low)
    if file_key and file_key in _font_file_names():
        return name
    alias = FONT_FACE_ALIASES.get(low)
    candidates: list[str] = []
    for wanted in [alias, name]:
        if not wanted:
            continue
        w = str(wanted).strip().lower()
        found = [font for font in installed if w in font.lower()]
        if found:
            candidates = found
            if alias:
                break
    if not candidates:
        return None
    source = str(alias or name).lower()
    for weight in _FONT_WEIGHT_WORDS:
        if weight in source:
            weighted = [font for font in candidates
                        if weight in font.lower()]
            if weighted:
                candidates = weighted
                break
    for preferred in ("Regular", "Normal", "Book"):
        for font in candidates:
            if preferred.lower() in font.lower():
                return font
    return sorted(candidates, key=len)[0]


def _normalize_fonts(doc: assfile.AssFile, log) -> list[str]:
    """把字面名归一到实际存在字体，并给缺字体样式选择已安装回退字体。"""
    installed = _installed_fonts()
    if not installed:
        return []
    changes: list[str] = []
    for st in doc.styles:
        font = str(st.values.get("Fontname") or "").strip()
        if not font:
            continue
        target = _installed_font_match(font, installed)
        if target is None:
            for fallback in FONT_FALLBACKS:
                target = _installed_font_match(fallback, installed)
                if target:
                    break
        if target and target != font:
            st.values["Fontname"] = target
            item = f"{st.name}: {font} → {target}"
            if item not in changes:
                changes.append(item)
    if changes:
        log("字体归一化：" + "；".join(changes[:12])
            + (f" 等 {len(changes)} 项" if len(changes) > 12 else ""))
    return changes


def _normalize_translation_metrics(doc: assfile.AssFile, log,
                                   extra_styles: set[str] | None = None) -> list[str]:
    """翻译样式必须紧凑：Spacing=0、ScaleX=100、Encoding=1。

    Encoding 134 即 GB2312 会让 Aegisub 的 GDI 测量回退到全角字宽，
    62 字号按 62px/字，而 libass 按字体实际字宽渲染，约 42px/字；
    逐字 \\pos 就会拉开 20px 的空隙。Encoding=1 时 Aegisub 与 libass
    使用同一套字体度量，逐字位置自然紧凑。
    """
    changed: list[str] = []
    trans_set = TRANSLATION_STYLES | all_translation_styles() | (extra_styles or set())
    for st in doc.styles:
        base = st.name[:-9] if st.name.endswith("-furigana") else st.name
        if base not in trans_set:
            continue
        dirty = False
        if str(st.values.get("Spacing", "0")).strip() not in ("", "0", "0.0"):
            st.values["Spacing"] = "0"
            dirty = True
        try:
            scale_x = float(str(st.values.get("ScaleX", "100")))
        except (TypeError, ValueError):
            scale_x = 100.0
        if abs(scale_x - 100.0) > 1e-6:
            st.values["ScaleX"] = "100"
            dirty = True
        encoding = str(st.values.get("Encoding", "1")).strip()
        if encoding != "1":
            st.values["Encoding"] = "1"
            dirty = True
        if dirty:
            changed.append(st.name)
    if changed and log:
        log("翻译样式字距/编码已归一：" + "、".join(changed))
    return changed


def _ensure_furigana_styles(doc: assfile.AssFile, log) -> list[str]:
    """显式建立 <style>-furigana，保证 Karaskel 按实际字体测量假名。"""
    added: list[str] = []
    existing = {st.name for st in doc.styles}
    for st in list(doc.styles):
        if st.name.endswith("-furigana"):
            continue
        name = st.name + "-furigana"
        if name in existing:
            continue
        fs = st.clone(name)
        for key, factor in (("Fontsize", 0.5), ("Outline", 0.5),
                            ("Shadow", 0.5)):
            try:
                val = float(str(fs.values.get(key, "0")).strip())
                fs.values[key] = f"{val * factor:g}"
            except (TypeError, ValueError):
                pass
        doc.styles.append(fs)
        existing.add(name)
        added.append(name)
    if added:
        log(f"已显式补齐 {len(added)} 个振假名样式，供 Karaskel 宽度测量用")
    return added


def _target_play_res(project: dict, params: dict, log) -> tuple[int, int]:
    res = params.get("play_res") or [1920, 1080]
    fallback = (max(1, int(res[0])), max(1, int(res[1])))
    try:
        from . import render
        info = render.media_info(project)
        w = int(info.get("display_width") or info.get("width") or 0)
        h = int(info.get("display_height") or info.get("height") or 0)
        if w > 0 and h > 0:
            if (w, h) != fallback:
                log(f"PlayRes 对齐视频：{fallback[0]}×{fallback[1]} → {w}×{h}")
            return w, h
    except Exception:  # noqa: BLE001
        pass
    return fallback


def _project_media_end_ms(project: dict) -> int:
    """工程素材总时长（毫秒）。素材缺失或探测失败时返回 0。"""
    try:
        from . import render
        info = render.media_info(project)
        return int(round(float(info.get("duration_s") or 0) * 1000))
    except Exception:  # noqa: BLE001
        return 0


_THEME_DEFAULT_RE = re.compile(
    r'(remember\("default_color"\s*,\s*")&H[0-9A-Fa-f]{6,8}&("\))')


def _template_own_colors(doc: assfile.AssFile) -> bool:
    """模板自带非空 color_table 时，以模板配色为准。"""
    for event in doc.events:
        if not event.comment:
            continue
        text = event.text
        if 'remember("color_table"' in text and 'remember("default_color"' in text:
            span = _color_table_span(text)
            if span and "=" in text[span[0]:span[1]]:
                return True
    return False


def _apply_project_theme(doc: assfile.AssFile, project: dict, log) -> dict:
    """把新建工程匹配到的演唱者配色注入模板颜色变量/默认样式。"""
    theme = (project or {}).get("theme") or {}
    primary = str(theme.get("primary") or "").strip()
    if not primary:
        return theme
    primary_rgb = colors.qcolor_to_ass_rgb(colors.ass_to_qcolor(primary))
    changed = 0
    for event in doc.events:
        if not event.comment or "default_color" not in event.text:
            continue
        new_text, count = _THEME_DEFAULT_RE.subn(
            lambda m: m.group(1) + primary_rgb + m.group(2), event.text)
        if count:
            event.text = new_text
            changed += count
    default = doc.style("Default")
    if default is not None:
        default.values["PrimaryColour"] = primary
        for key, theme_key in (("SecondaryColour", "secondary"),
                               ("OutlineColour", "outline"),
                               ("BackColour", "shadow")):
            value = str(theme.get(theme_key) or "").strip()
            if value:
                default.values[key] = value
    if changed or default is not None:
        log(f"已应用演唱者配色：{theme.get('singer') or '工程主题'} "
            f"{primary}")
    return theme


_COLOR_TABLE_RE = re.compile(r'remember\("color_table"\s*,\s*\{')


def _color_table_span(text: str) -> tuple[int, int] | None:
    match = _COLOR_TABLE_RE.search(text)
    if not match:
        return None
    start = match.end()
    depth, i = 1, start
    while i < len(text):
        if text[i] == "{":
            depth += 1
        elif text[i] == "}":
            depth -= 1
            if depth == 0:
                return start, i
        i += 1
    return None


_INLINE_ACTOR_TAG_RE = re.compile(r"\{\\-[^}]*\}")


def _collect_used_actors(events: list[assfile.Event]) -> set[str]:
    """扫描所有字幕事件，收集实际用到的演唱者名字集合。"""
    used: set[str] = set()
    for ev in events:
        if ev.comment:
            continue
        for part in str(ev.name or "").split(";"):
            clean = part.strip().lstrip("-")
            if clean:
                used.add(clean)
        for tag in _INLINE_ACTOR_TAG_RE.findall(ev.text or ""):
            for piece in tag[1:-1].split("\\-")[1:]:
                actor_seg = piece.split("\\", 1)[0]
                for part in actor_seg.split(";"):
                    clean = part.strip().lstrip("-")
                    if clean:
                        used.add(clean)
    return used


def _apply_singer_colors(doc: assfile.AssFile, project: dict, log,
                         used_actors: set[str] | None = None) -> list[str]:
    """按需将本次用到的演唱者名字/代表色注入模板 color_table，使用 Lua 安全引号键。"""
    proj_records = singers.project_singers(project)
    global_records = singers.load()
    merged_records: list[dict] = list(proj_records)
    seen_names = {str(r.get("name") or "").strip() for r in proj_records}
    for rec in global_records:
        nm = str(rec.get("name") or "").strip()
        if nm and nm not in seen_names:
            merged_records.append(rec)
            seen_names.add(nm)
    if not merged_records:
        return []
    target = None
    for event in doc.events:
        if event.comment and "color_table" in event.text:
            span = _color_table_span(event.text)
            if span:
                target = (event, span)
                break
    if target is None:
        log("模板没有 color_table，跳过演唱者颜色注入")
        return []
    event, (start, end) = target
    body = event.text[start:end]
    existing: set[str] = set()
    for m in re.finditer(r'(?:\[\s*"((?:\\.|[^"\\])+)"\s*\]|([^,={}"\s]+))\s*=', body):
        k = (m.group(1) or m.group(2) or "").strip()
        if m.group(1):
            k = k.replace('\\"', '"').replace("\\\\", "\\")
        if k:
            existing.add(k)

    additions: list[str] = []
    added_names: list[str] = []
    for record in merged_records:
        name = str(record.get("name") or "").strip()
        if not name:
            continue
        color = colors.qcolor_to_ass_rgb(
            colors.ass_to_qcolor(record.get("primary") or "&H00FFFFFF&"))
        candidates = [name]
        for alias in record.get("aliases") or []:
            alias = str(alias or "").strip()
            if alias and alias not in candidates:
                candidates.append(alias)
        for candidate in candidates:
            if used_actors is not None and candidate not in used_actors:
                continue
            if candidate in existing:
                continue
            additions.append(f'[{_lua_str(candidate)}]="{color}"')
            if candidate not in added_names:
                added_names.append(candidate)
            existing.add(candidate)
    if not additions:
        return added_names
    joiner = "" if not body.strip() else ("," if not body.rstrip().endswith(",") else "")
    event.text = event.text[:end] + joiner + ",".join(additions) + event.text[end:]
    log("模板 color_table 已按需注入演唱者配色：" + "、".join(added_names))
    return added_names


def _remove_lua_stmt(text: str, marker_re: re.Pattern[str]) -> str:
    """从 code once / code syl 行中移除匹配的 remember(...) 或赋值语句。"""
    m = marker_re.search(text)
    if not m:
        return text
    start = m.start()
    i = m.end()
    depth = 1
    in_str = False
    escaped = False
    while i < len(text) and depth > 0:
        ch = text[i]
        if in_str:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_str = False
        else:
            if ch == '"':
                in_str = True
            elif ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
        i += 1
    while i < len(text) and text[i] in " \t;":
        i += 1
    return (text[:start] + text[i:]).strip()


def _prune_unused_template_features(
    doc: assfile.AssFile,
    *,
    has_intro: bool,
    has_trans: bool,
    has_progress: bool,
    has_sweep: bool = True,
    used_styles: set[str],
) -> None:
    """现场裁剪未启用的特效模块，包括模板行、辅助函数与分组判断，以及未用到的样式。"""
    kept_events: list[assfile.Event] = []
    for ev in doc.events:
        if ev.comment:
            eff = ev.effect.lower()
            if "template" in eff:
                if not has_intro and "fxgroup intro" in eff:
                    continue
                if not has_trans and "fxgroup trans" in eff:
                    continue
                if not has_progress and "fxgroup progress" in eff:
                    continue
                if not has_sweep and ev.name in ("sweep", "sweep_furigana"):
                    continue
            elif "code once" in eff:
                if not has_sweep and "function sweep_char(" in ev.text:
                    continue
                if not has_intro and "function wipe_tag(" in ev.text:
                    continue
                if not has_progress and "function prog_tag(" in ev.text:
                    continue
                if not has_intro:
                    ev.text = _remove_lua_stmt(ev.text, re.compile(r'remember\("intro_slices"\s*,'))
                if not has_trans:
                    ev.text = _remove_lua_stmt(ev.text, re.compile(r'remember\("trans_style_table"\s*,'))
            elif "code syl" in eff:
                if not has_intro:
                    ev.text = re.sub(r'\s*fxgroup\.intro\s*=[^;]*;?', '', ev.text).strip()
                if not has_progress:
                    ev.text = re.sub(r'\s*fxgroup\.progress\s*=[^;]*;?', '', ev.text).strip()
                    ev.text = re.sub(r'\s*and\s+not\s+fxgroup\.progress', '', ev.text)
                    ev.text = re.sub(r'not\s+fxgroup\.progress\s+and\s*', '', ev.text)
                if not has_trans:
                    ev.text = _remove_lua_stmt(ev.text, re.compile(r'fxgroup\.trans\s*=\s*\('))
                    ev.text = re.sub(r'\s*fxgroup\.trans\s*=[^;]*;?', '', ev.text).strip()
                    ev.text = re.sub(r'\s*and\s+not\s+fxgroup\.trans', '', ev.text)
                    ev.text = re.sub(r'not\s+fxgroup\.trans\s+and\s*', '', ev.text)
        kept_events.append(ev)
    doc.events = kept_events

    keep_names = {"Default"} | {str(s).strip() for s in used_styles if str(s).strip()}
    doc.styles = [st for st in doc.styles if st.name in keep_names]


def import_ass_pack(path: str | Path) -> dict:
    """导入外部 .ass 模板时拆解入库：演唱者 -> singers.json，样式 -> style_libraries，纯净模板 -> data/templates/。"""
    src = Path(path)
    if not src.is_file():
        raise TemplateError(f"模板文件不存在：{src}")
    _merged_singers, s_stats = singers.import_from_ass(src)
    doc = assfile.load(src)
    existing_styles = style_lib.load_library(style_lib.DEFAULT_NAME)
    known_names = {str(s.get("Name") or "").strip() for s in existing_styles}
    styles_added = 0
    for st in doc.styles:
        if st.name and st.name not in known_names:
            existing_styles.append(dict(st.values))
            known_names.add(st.name)
            styles_added += 1
    if styles_added:
        style_lib.save_library(style_lib.DEFAULT_NAME, existing_styles)

    # 剥离模板里的硬编码 color_table，保存纯净模板到用户模板目录
    for ev in doc.events:
        if ev.comment and "color_table" in ev.text:
            span = _color_table_span(ev.text)
            if span:
                ev.text = ev.text[:span[0]] + ev.text[span[1]:]
    with tempfile.TemporaryDirectory() as tmp_dir:
        from . import template_library  # noqa: PLC0415

        tmp_ass = Path(tmp_dir) / src.name
        assfile.save(doc, tmp_ass)
        entry = template_library.import_template(tmp_ass, name=src.stem)
    return {
        "template_path": str(entry["path"]),
        "singers_added": int(s_stats.get("added", 0)),
        "styles_added": styles_added,
    }


def _style_sidecar(project: dict | None) -> Path | None:
    if not project or not project.get("id"):
        return None
    try:
        return projects.workdir(project) / "project_styles.json"
    except Exception:  # noqa: BLE001
        return None


def store_project_styles(project: dict, styles: list) -> None:
    """把样式管理器“当前脚本”的完整样式表保存到工程数据。

    同时写 work/project_styles.json：应用模板时即使工程 JSON 的保存发生
    回退/覆盖，也能拿到最新样式，不会继续用模板原始 Tahoma 定义。
    """
    rows = []
    for style in styles:
        values = style.values if hasattr(style, "values") else dict(style)
        rows.append({key: str(values.get(key, "0")) for key in assfile.STYLE_FIELDS})
    project["template_styles"] = rows
    sidecar = _style_sidecar(project)
    if sidecar is not None:
        try:
            sidecar.write_text(json.dumps(
                {"styles": rows}, ensure_ascii=False, indent=1),
                encoding="utf-8")
        except OSError:
            pass


def project_styles(project: dict | None) -> list[assfile.Style]:
    raw: list = []
    sidecar = _style_sidecar(project)
    if sidecar is not None and sidecar.is_file():
        try:
            payload = json.loads(sidecar.read_text(encoding="utf-8"))
            if isinstance(payload, dict):
                payload = payload.get("styles") or []
            if isinstance(payload, list):
                raw = payload
        except (OSError, ValueError):
            raw = []
    if not raw:
        raw = (project or {}).get("template_styles") or []
    styles: list[assfile.Style] = []
    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, dict):
            continue
        values = {key: str(item.get(key, "0"))
                  for key in assfile.STYLE_FIELDS}
        name = str(values.get("Name") or "").strip()
        if not name or name in seen:
            continue
        values["Name"] = name
        seen.add(name)
        styles.append(assfile.Style(values))
    return styles


def apply_project_styles(doc: assfile.AssFile, project: dict | None,
                         log=None) -> list[str]:
    """先叠加全局样式库（含功能性样式），再叠加工程级样式覆盖模板同名样式。"""
    global_styles: list[assfile.Style] = []
    try:
        from . import styles as style_lib
        raw_lib = style_lib.load_library(style_lib.DEFAULT_NAME) or []
        for item in raw_lib:
            if not isinstance(item, dict):
                continue
            vals = {key: str(item.get(key, "0")) for key in assfile.STYLE_FIELDS}
            if vals.get("Name"):
                global_styles.append(assfile.Style(vals))
    except Exception:  # noqa: BLE001
        global_styles = []
    overrides = project_styles(project)
    if not global_styles and not overrides:
        return []
    current = {style.name: style for style in doc.styles}
    changed: list[str] = []
    changed_seen: set[str] = set()
    for style in (*global_styles, *overrides):
        existing = current.get(style.name)
        if existing is not None:
            existing.values = dict(style.values)
        else:
            doc.styles.append(style)
            current[style.name] = style
        if style.name not in changed_seen:
            changed_seen.add(style.name)
            changed.append(style.name)
    if changed and log:
        log(f"工程样式覆盖模板：{len(changed)} 个同名样式")
    return changed


def _apply_furigana_offset(doc: assfile.AssFile, params: dict, log) -> int | None:
    """将设置里的 furigana_offset 同步写入模板脚本的 remember(\"furigana_offset\", N)。"""
    raw = params.get("furigana_offset")
    if raw is None:
        return None
    try:
        offset = max(-30, min(40, int(raw)))
    except (TypeError, ValueError):
        return None
    pat = re.compile(r'(remember\(\s*"furigana_offset"\s*,\s*)(-?\d+)(\s*\))')
    updated = False
    for event in doc.events:
        if not event.comment or "furigana_offset" not in event.text:
            continue
        new_text, count = pat.subn(lambda m: f"{m.group(1)}{offset}{m.group(3)}", event.text)
        if count > 0:
            event.text = new_text
            updated = True
    if updated and callable(log):
        log(f"模板振假名垂直偏移：furigana_offset = {offset}")
    return offset if updated else None


def _merge(project: dict, params: dict, log, *,
           bindings: dict | None = None) -> tuple[assfile.AssFile, dict]:
    params = effective_params(params)
    template_path = Path(params.get("template") or builtin_template())
    if not template_path.is_file():
        raise TemplateError(f"模板文件不存在：{template_path}")
    doc = assfile.load(template_path)
    # PlayRes 必须与目标视频分辨率一致，避免 aegisub-cli 的坐标/宽度测量漂移
    target_w, target_h = _target_play_res(project, params, log)
    doc.info["PlayResX"] = str(target_w)
    doc.info["PlayResY"] = str(target_h)
    doc.info.setdefault("ScriptType", "v4.00+")
    doc.info.setdefault("WrapStyle", "0")
    doc.info.setdefault("ScaledBorderAndShadow", "yes")
    # 配置永远按 1080p 基准保存；这里按 PlayResY/1080 自动缩放并写入 Lua 模板。
    applied_style = template_params.apply_template_doc(
        doc, params.get("template_style"), target_h,
        furigana_offset=params.get("furigana_offset"))
    if target_h != 1080:
        log(f"模板像素参数按 PlayResY 缩放：×{applied_style['scale']:.3f}")
    added = _ensure_styles(doc, log)
    own_colors = _template_own_colors(doc)
    if own_colors:
        theme = {}
        log("使用 ASS 模板自带的演唱者色与样式，跳过工程主题覆盖")
    else:
        theme = _apply_project_theme(doc, project, log)
    # 样式管理器保存的“当前脚本”样式优先，再做字体归一，
    # 保证 Aegisub 测量与 libass 渲染使用同一个真实字体。
    project_style_changes = apply_project_styles(doc, project, log)

    rows = karaoke_rows(_artifact(project), _translation_map(
        project, _artifact(project)))
    if not rows:
        raise TemplateError("④ 时轴里没有可用的歌词行")
    converted, intros = interleave_rows(
        rows, params, bindings=bindings,
        page_style_groups=(project or {}).get("page_style_groups"))
    used_main_styles = {str(ev.get("style") or "").strip()
                        for ev in converted if str(ev.get("style") or "").strip()}
    dialogues = []
    for ev in converted:
        dialogues.append(_event(0, ev["start"], ev["end"], ev.get("style", "K1"),
                                "karaoke", ev.get("text", ""),
                                name=str(ev.get("actor") or "")))
    for ev in intros:
        dialogues.append(_event(0, ev["start"], ev["end"], "Intro", "",
                                ev.get("text", ""),
                                name=str(ev.get("actor") or "")))
    max_end_ms = max((e.end for e in dialogues), default=0)
    overlay_events = build_overlay_events(
        project, params, max_end_ms, doc=doc, log=log,
        media_end_ms=_project_media_end_ms(project))
    if overlay_events:
        dialogues.extend(overlay_events)
        overlay_end_ms = max((e.end for e in overlay_events), default=max_end_ms)
        log(f"已附加显示卡/播放器事件：{len(overlay_events)} 行，"
            f"结束于 {assfile.format_time(overlay_end_ms)}")
    trans_cfg = params.get("translation") or {}
    if not isinstance(trans_cfg, dict):
        trans_cfg = {}
    trans_rows = 0
    trans_events: list[assfile.Event] = []
    used_trans_styles: set[str] = set()
    k_cs = _translation_k_cs(trans_cfg.get("speed", 3))
    if trans_cfg.get("enabled") and trans_cfg.get("auto"):
        trans_events = _translation_source_from_rows(converted, k_cs)
        trans_rows = len(trans_events)
        used_trans_styles = {e.style for e in trans_events if e.style}
        extra_trans = all_translation_styles(project) | used_trans_styles
        if trans_rows:
            _ensure_bound_styles(doc, used_main_styles, used_trans_styles, log)
            if not _translation_template_ok(doc, extra_trans):
                log("模板缺少翻译样式/trans 模板，已跳过自动翻译")
                trans_events = []
                trans_rows = 0
                used_trans_styles = set()
            else:
                dialogues.extend(trans_events)
                log(f"翻译源行：{trans_rows} 行 · 每字 k{k_cs}"
                    "，由模板 trans 分组渲染")
    else:
        _ensure_bound_styles(doc, used_main_styles, set(), log)
    _check_required_styles(doc, used_main_styles)
    used_kara_styles = used_main_styles | {ev.style for ev in overlay_events if ev.style}
    _ensure_template_style_hooks(doc, used_kara_styles, used_trans_styles, log, replace=True)
    used_actors = _collect_used_actors(dialogues)
    singer_colors = _apply_singer_colors(doc, project, log, used_actors=used_actors)
    all_used_styles = (
        {"Default"} | used_kara_styles | used_trans_styles
        | {ev.style for ev in dialogues if ev.style}
    )
    _prune_unused_template_features(
        doc,
        has_intro=bool(intros),
        has_trans=bool(trans_events) or bool(params.get("_keep_trans_templates")),
        has_progress=any(ev.style == "进度" for ev in dialogues),
        has_sweep=bool(params.get("sweep", True)),
        used_styles=all_used_styles,
    )
    extra_trans_all = all_translation_styles(project) | used_trans_styles
    font_changes = _normalize_fonts(doc, log)
    translation_metrics = _normalize_translation_metrics(doc, log, extra_trans_all)
    furi_added = _ensure_furigana_styles(doc, log)
    dialogues.sort(key=lambda e: (e.start, e.end))

    comments = [e for e in doc.events if e.comment]
    doc.events = comments + dialogues
    stats = {"lines": len(rows), "dialogue": len(dialogues),
             "intros": len(intros), "added_styles": added,
             "furigana_styles_added": len(furi_added),
             "font_fallbacks": font_changes,
             "project_styles": project_style_changes,
             "translation_style_fixes": translation_metrics,
             "theme": theme,
             "singer_colors": singer_colors,
             "annotated_lines": sum(1 for row in rows if row.get("actor")),
             "translation": {
                 "applied": bool(trans_rows),
                 "rows": trans_rows,
                 "speed": k_cs,
                 "k_cs": k_cs,
                 "k_ms": k_cs * 10,
                 "styles": sorted({e.style for e in trans_events})
                 if trans_rows else [],
                 "fallback_styles": []},
             "play_res": [target_w, target_h],
             "template": str(template_path)}
    log(f"双行交错：{len(rows)} 行 → {len(dialogues)} 条，含 {len(intros)} 条 Intro")
    return doc, stats


# ---------------------------------------------------------------- aegisub-cli
def _decode(raw: bytes) -> str:
    for enc in ("utf-8", "gb18030"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", "replace")


def _run_cli(cli: Path, script: Path, src: Path, dst: Path, macro: str,
             log, cancelled, timeout: int = 900) -> None:
    cmd = [str(cli), "--loglevel", "3", "--automation", str(script),
           str(src), str(dst), macro]
    log(f"› aegisub-cli {macro}")
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            stdin=subprocess.DEVNULL, creationflags=CREATE_NO_WINDOW)
    started = time.monotonic()
    while True:
        try:
            out, _ = proc.communicate(timeout=0.2)
            break
        except subprocess.TimeoutExpired:
            if cancelled():
                proc.kill()
                proc.communicate()
                raise Cancelled() from None
            if time.monotonic() - started > timeout:
                proc.kill()
                proc.communicate()
                raise TemplateError(f"aegisub-cli 超时 {timeout}s：{macro}") from None
    if cancelled():
        raise Cancelled()
    text = _decode(out or b"")
    for line in text.splitlines():
        line = line.strip()
        if line and "[main]" not in line and "dialog_progress" not in line:
            log(line[:300])
    if proc.returncode != 0:
        tail = "\n".join(text.strip().splitlines()[-4:])
        raise TemplateError(f"aegisub-cli 失败，退出码 {proc.returncode}：{macro}\n{tail}")
    if not dst.is_file():
        raise TemplateError(f"aegisub-cli 没有输出文件：{dst.name}")


def _singer_script_path(automation: Path) -> Path | None:
    path = automation / "autoload" / SINGER_SCRIPT
    return path if path.is_file() else None


def _patched_singer(automation: Path, workdir: Path) -> Path | None:
    src = _singer_script_path(automation)
    if not src:
        return None
    text = src.read_text(encoding="utf-8-sig", errors="replace")
    if SINGER_REGISTER not in text:
        return None
    dst = workdir / "_singercolor_ascii.lua"
    dst.write_text(text.replace(SINGER_REGISTER, SINGER_REGISTER_ASCII), encoding="utf-8")
    return dst


# ---------------------------------------------------------------- 校验/字体
def _installed_fonts() -> list[str]:
    if os.name != "nt":
        return []
    try:
        import winreg
    except ImportError:
        return []
    names: set[str] = set()
    base = r"SOFTWARE\Microsoft\Windows NT\CurrentVersion\Fonts"
    for root in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        try:
            with winreg.OpenKey(root, base) as key:
                for i in range(winreg.QueryInfoKey(key)[1]):
                    name = winreg.EnumValue(key, i)[0]
                    names.add(re.sub(r"\s*\([^)]*\)$", "", name).strip())
        except OSError:
            continue
    return sorted(names)


def _missing_fonts(styles: list[assfile.Style]) -> list[str]:
    installed = _installed_fonts()
    if not installed:
        return []
    low = [f.lower() for f in installed]

    def found(name: str) -> bool:
        n = name.lower()
        if any(n == f or n in f or f in n for f in low):
            return True
        key = re.sub(r"[^0-9a-z]+", "", n)
        return bool(key) and key in _font_file_names()

    out = []
    for style in styles:
        font = (style.values.get("Fontname") or "").strip()
        if font and font not in out and not found(font):
            out.append(font)
    return out


def _validate(main_path: Path, log) -> dict:
    doc = assfile.load(main_path)
    dialogues = [e for e in doc.events if not e.comment]
    leftover = [e for e in dialogues if e.effect.lower().startswith("template")]
    if leftover:
        raise TemplateError(f"模板没有展开干净：还有 {len(leftover)} 条 template 行")
    furi = sorted(st.name for st in doc.styles if st.name.endswith("-furigana"))
    missing_fonts = _missing_fonts(doc.styles)
    if missing_fonts:
        log("可能缺字体，渲染时会 fallback：" + "、".join(missing_fonts))
    return {"events": len(dialogues), "styles": len(doc.styles),
            "furigana_styles": furi, "missing_fonts": missing_fonts,
            "size": main_path.stat().st_size if main_path.is_file() else 0}


# ---------------------------------------------------------------- 主流程
def apply_project(project: dict, workdir: Path, params: dict | None = None,
                  progress=None, log=None, cancelled=None, *,
                  bindings: dict | None = None) -> dict:
    """跑 ⑤ 全流程，返回 {"meta": ..., "ass": "main.ass"}。"""
    params = effective_params(params)
    workdir = Path(workdir)
    workdir.mkdir(parents=True, exist_ok=True)
    progress = progress or (lambda pct, msg: None)
    log = log or (lambda line: None)
    cancelled = cancelled or (lambda: False)
    started = time.monotonic()

    info = toolchain_info()
    if not info["ok"]:
        raise TemplateError(info["reason"])
    cli = Path(info["cli"])
    automation = Path(info["automation"])

    progress(5, "合并模板")
    merged = workdir / "merged.ass"
    doc, stats = _merge(project, params, log, bindings=bindings)
    assfile.save(doc, merged)
    log(f"已写 {merged.name}：{len(doc.styles)} 个样式 / {len(doc.events)} 条事件")
    if cancelled():
        raise Cancelled()

    progress(30, "展开模板")
    templated = workdir / "templated.ass"
    for p_old in (templated, workdir / "main.ass"):
        try:
            p_old.unlink()
        except OSError:
            pass
    _run_cli(cli, automation / "autoload" / "kara-templater.lua",
             merged, templated, TEMPLATE_MACRO, log, cancelled)
    log(f"Karaoke Templater 完成：{templated.stat().st_size / 1048576:.1f}MB")
    if cancelled():
        raise Cancelled()

    main_path = workdir / "main.ass"
    singer_used = False
    progress(75, "演唱者卡上色")
    singer = None
    if params.get("singer_color"):
        singer = _patched_singer(automation, workdir)
    if singer:
        # 脚本找不到演唱者卡片时会记一行日志然后正常退出
        try:
            _run_cli(cli, singer, templated, main_path, SINGER_MACRO, log, cancelled)
            singer_used = True
        except TemplateError as exc:
            log(f"演唱者卡上色失败，跳过：{exc}")
    if not singer_used or not main_path.is_file():
        shutil.copyfile(templated, main_path)
    if cancelled():
        raise Cancelled()

    progress(85, "整理翻译")
    translation_meta = stats.get("translation") or {
        "applied": False, "rows": 0, "speed": 3,
        "k_cs": 3, "k_ms": 30, "styles": [],
        "fallback_styles": []}
    extra_trans_all = all_translation_styles(project) | set(
        translation_meta.get("styles") or [])
    if translation_meta.get("applied"):
        clean_translation_source_comments(workdir, main_path.name, extra_trans_all)

    # 模板展开/歌手卡上色后样式可能被重写，最后再归一一次翻译样式，
    # 保证 Aegisub 预览测量与 libass 成片渲染使用相同字体/编码。
    final_doc = assfile.load(main_path)
    _normalize_fonts(final_doc, log)
    _normalize_translation_metrics(final_doc, log, extra_trans_all)
    assfile.save(final_doc, main_path)

    progress(90, "校验产物")
    check = _validate(main_path, log)
    elapsed = round(time.monotonic() - started, 1)
    meta = {
        **stats,
        "ass": main_path.name,
        "play_res": [int(doc.info.get("PlayResX", 1920)),
                     int(doc.info.get("PlayResY", 1080))],
        "params": params,
        "singer_color": singer_used,
        "translation": translation_meta,
        "events": check["events"],
        "styles": check["styles"],
        "furigana_styles": check["furigana_styles"],
        "missing_fonts": check["missing_fonts"],
        "size": check["size"],
        "elapsed_s": elapsed,
        "created": time.time(),
    }
    progress(100, "完成")
    log(f"完成：{check['events']} 条事件 / {check['styles']} 个样式 / {elapsed}s")
    return {"meta": meta, "ass": main_path.name}


# ---------------------------------------------------------------- 预览
PREVIEW_NAME = "preview.jpg"


def preview_time_ms(meta: dict | None, project: dict) -> int:
    """默认预览第一句歌词中点。"""
    try:
        art = alignment.normalize((project.get("artifacts") or {}).get("align"))
        if art and art["pages"] and art["pages"][0]["lines"]:
            line = art["pages"][0]["lines"][0]
            return int((int(line["start"]) + int(line["end"])) / 2)
    except (KeyError, IndexError, ValueError):
        pass
    return 3000


def preview_frame(project: dict, workdir: Path, at_ms: int | None = None,
                  ass_name: str = "main.ass") -> Path:
    """用 ffmpeg + libass 渲染一帧，有视频用视频，没有就黑底。"""
    workdir = Path(workdir)
    ass = workdir / ass_name
    if not ass.is_file():
        raise TemplateError("还没有 main.ass，先生成")
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise TemplateError("PATH 里找不到 ffmpeg")
    if at_ms is None:
        at_ms = preview_time_ms(None, project)
    out = workdir / PREVIEW_NAME
    sec = max(0.0, (int(at_ms) + 200) / 1000.0)
    play_res = assfile.read_play_res(ass)
    escaped_ass = (
        ass_name.replace("\\", r"\\")
        .replace(":", r"\:")
        .replace("'", r"\'")
        .replace("[", r"\[")
        .replace("]", r"\]")
        .replace(",", r"\,")
        .replace(";", r"\;")
    )
    sub_vf = (f"subtitles={escaped_ass}:original_size={play_res[0]}x{play_res[1]}"
              if play_res is not None else f"subtitles={escaped_ass}")
    media = audio.project_media(project)
    if media:
        cmd = [ffmpeg, "-v", "error", "-y", "-i", str(media), "-ss", f"{sec:.3f}",
               "-vf", sub_vf, "-frames:v", "1",
               "-s", "1280x720", "-q:v", "3", str(out)]
    else:
        cmd = [ffmpeg, "-v", "error", "-y", "-f", "lavfi",
               "-i", f"color=c=0x202020:s=1920x1080:d={sec + 2:.3f}",
               "-ss", f"{sec:.3f}", "-vf", sub_vf,
               "-frames:v", "1", "-s", "1280x720", "-q:v", "3", str(out)]
    try:
        proc = subprocess.run(cmd, cwd=str(workdir), capture_output=True,
                              timeout=600, creationflags=CREATE_NO_WINDOW)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise TemplateError(f"ffmpeg 预览失败：{exc}") from None
    if proc.returncode != 0 or not out.is_file():
        err = _decode(proc.stderr).strip().splitlines()
        raise TemplateError("ffmpeg 预览失败：" + (err[-1] if err else "未知错误"))
    return out
