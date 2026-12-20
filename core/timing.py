"""③ 原时轴：把①原词 + ②注音转换成 Aegisub 作业 ASS，并做双行交错转换。

双行交错逻辑按 karaoke-helper.lua 的 set_style 复刻：
  - 行依次交替 K1/K2，或使用指定样式对，如 K3/K4、和声K1/和声K2
  - 每行前补 `{\\kX}` 引导、尾部补 `{\\k20}`
  - 首行提前 advance、末行延后 extend，间隔超过 sep 视为新小节
  - 可选生成 Intro 倒计时行
"""
from __future__ import annotations

import re
from pathlib import Path

from . import assfile

TS_PREFIX = re.compile(r"^\s*\[(\d{1,3}):(\d{2})(?:[.:](\d{2,3}))?\]")
ANNOT_RE = re.compile(r"\{([^{}|]+)\|([^{}]+)\}")
SMALL_KANA = set("ぁぃぅぇぉゃゅょゎゕゖァィゥェォャュョヮヵヶ")
KANA_RE = re.compile(r"[\u3040-\u309F\u30A0-\u30FF\u30FC]")

DEFAULT_INTERLEAVE = {
    "advance": 2000,
    "extend": 1000,
    "sep": 4000,
    "countdown": True,
    "countdown_text": "●●●",
    "countdown_style": "Intro",
}


def strip_timestamp(line: str) -> str:
    return TS_PREFIX.sub("", line).strip()


def split_mora(text: str) -> list[str]:
    out: list[str] = []
    current = ""
    for ch in text:
        if ch in SMALL_KANA and current:
            current += ch
        else:
            if current:
                out.append(current)
            current = ch
    if current:
        out.append(current)
    return out


def is_kana(ch: str) -> bool:
    return bool(KANA_RE.match(ch))


def line_to_units(line: str) -> list[dict]:
    """一行原词 → 音单位：{base, furi}；base 为 '#' 表示隐藏。"""
    text = strip_timestamp(line)
    units: list[dict] = []
    pending_prefix = ""

    def add_plain(chunk: str) -> None:
        i = 0
        while i < len(chunk):
            ch = chunk[i]
            if is_kana(ch):
                j = i
                while j < len(chunk) and is_kana(chunk[j]):
                    j += 1
                for mora in split_mora(chunk[i:j]):
                    units.append({"base": mora, "furi": ""})
                i = j
            elif ch.isspace() or ch in "、。，．！？…「」『』（）()[]【】・":
                units.append({"base": ch, "furi": ""})
                i += 1
            else:
                units.append({"base": ch, "furi": ""})
                i += 1

    pos = 0
    for match in ANNOT_RE.finditer(text):
        add_plain(text[pos:match.start()])
        base, reading = match.group(1), match.group(2)
        moras = split_mora(reading) or [""]
        for idx, mora in enumerate(moras):
            units.append({"base": base if idx == 0 else "#", "furi": mora})
        pos = match.end()
    add_plain(text[pos:])
    if pending_prefix and units:
        units[0]["base"] = pending_prefix + units[0]["base"]
    return units


def units_to_karaoke(units: list[dict], durations: list[int] | None = None) -> str:
    out = []
    for i, unit in enumerate(units):
        dur = durations[i] if durations and i < len(durations) else 0
        base = unit.get("base", "")
        furi = unit.get("furi", "")
        body = f"{base}|{furi}" if furi else base
        out.append(f"{{\\k{int(dur)}}}{body}")
    return "".join(out)


def distribute_durations(units: list[dict], start: int, end: int) -> list[int]:
    """原型用：把行时长平均分给各音，正式编辑器会逐音调整。"""
    count = len(units)
    if count <= 0 or end <= start:
        return [0] * count
    total_cs = (end - start) // 10
    base, extra = divmod(total_cs, count)
    return [base + (1 if i < extra else 0) for i in range(count)]


def line_to_karaoke(line: str) -> str:
    return units_to_karaoke(line_to_units(line))


# ---------------------------------------------------------------- 双行交错
def _interleave_single(rows: list[dict], style: str,
                       advance: int, extend: int, sep: int,
                       countdown: bool, countdown_text: str,
                       countdown_style: str) -> tuple[list[dict], list[dict]]:
    """单个样式单句刷新：播完 overlay 后零重叠刷新下一句，首句/大间隔最多提前 advance（默认 3s）。"""
    last: dict | None = None
    prev_sing_end = 0
    first_advances: list[int] = []
    section_starts: list[int] = []

    for index, line in enumerate(rows):
        sing_start = int(line["start"])
        sing_end = int(line["end"])
        if last is not None and sing_start < last["end"]:
            # 连续句：截断上一句尾部余量，避免在同一个样式框内重叠
            clamped_end = max(prev_sing_end, sing_start)
            tail_cs = max(0, (clamped_end - prev_sing_end) // 10)
            if last["text"].endswith("{\\k20}"):
                last["text"] = last["text"][:-6] + (f"{{\\k{tail_cs}}}" if tail_cs > 0 else "")
            last["end"] = clamped_end

        if last is None or sing_start >= last["end"] + sep:
            if last is not None:
                extra = min(max(0, extend - 200), max(0, sing_start - last["end"]))
                if extra > 0:
                    last["end"] += extra
                    last["text"] += f"{{\\k{extra // 10}}}"
            min_start = last["end"] if last is not None else 0
            new_start = max(min_start, sing_start - advance)
            first_advances.append(max(0, sing_start - new_start))
            section_starts.append(index)
        else:
            # 播完上一句 overlay (+ tail) 后刷新下一句，最早不超过 sing_start - advance
            new_start = max(last["end"], sing_start - advance)

        lead = max(0, sing_start - new_start) // 10
        line["text"] = f"{{\\k{lead}}}" + line["text"] + "{\\k20}"
        line["start"] = new_start
        line["end"] = sing_end + 200
        line["style"] = style
        prev_sing_end = sing_end
        last = line

    if rows:
        last_row = rows[-1]
        tail_ext = max(0, extend - 200)
        if tail_ext > 0:
            last_row["end"] += tail_ext
            last_row["text"] += f"{{\\k{tail_ext // 10}}}"

    intros: list[dict] = []
    if countdown:
        for i, idx in enumerate(section_starts):
            if idx >= len(rows):
                continue
            first = rows[idx]
            intros.append({
                "start": first["start"],
                "end": first["start"] + first_advances[i],
                "style": countdown_style,
                "text": countdown_text,
                "actor": str(first.get("actor") or ""),
                "effect": "",
                "comment": False,
            })
    return rows, intros


def interleave(lines: list[dict], styles_pair: list[str],
               advance: int = 2000, extend: int = 1000, sep: int = 4000,
               countdown: bool = True, countdown_text: str = "●●●",
               countdown_style: str = "Intro") -> tuple[list[dict], list[dict]]:
    """按 karaoke-helper 的 set_style 逻辑转换。lines 会被复制并返回。"""
    rows = [dict(line) for line in lines]
    styles = [str(s).strip() for s in (styles_pair or []) if str(s).strip()] or ["K1", "K2"]
    if len(styles) == 1:
        return _interleave_single(
            rows, styles[0], advance, extend, sep,
            countdown, countdown_text, countdown_style)
    layers: list[dict | None] = [None, None]
    layer_i = 0
    first_advances: list[int] = []
    section_starts: list[int] = []

    for index, line in enumerate(rows):
        last = layers[layer_i]
        if last is None:
            if layer_i == 0:
                new_start = max(0, line["start"] - advance)
                first_advances.append(line["start"] - new_start)
                section_starts.append(index)
            else:
                new_start = layers[1 - layer_i]["start"] + first_advances[-1]
        else:
            new_start = last["end"]
            prev = layers[1 - layer_i]
            if prev is not None and line["start"] >= prev["end"] + sep:
                extra = min(max(0, extend - 200), max(0, line["start"] - prev["end"]))
                if extra > 0:
                    prev["end"] = prev["end"] + extra
                    prev["text"] += f"{{\\k{extra // 10}}}"
                layers = [None, None]
                layer_i = 0
                new_start = max(prev["end"], line["start"] - advance)
                first_advances.append(line["start"] - new_start)
                section_starts.append(index)

        lead = max(0, line["start"] - new_start) // 10
        line["text"] = f"{{\\k{lead}}}" + line["text"] + "{\\k20}"
        line["start"] = new_start
        line["end"] = line["end"] + 200
        line["style"] = styles[layer_i]
        layers[layer_i] = line
        layer_i = 1 - layer_i

    if rows:
        last = rows[-1]
        extra = max(0, extend - 200)
        if extra > 0:
            last["end"] += extra
            last["text"] += f"{{\\k{extra // 10}}}"

    intros: list[dict] = []
    if countdown:
        for idx in section_starts:
            if idx >= len(rows):
                continue
            first = rows[idx]
            intros.append({
                "start": first["start"],
                "end": first["start"] + first_advances[section_starts.index(idx)],
                "style": countdown_style,
                "text": countdown_text,
                "actor": str(first.get("actor") or ""),
                "effect": "",
                "comment": False,
            })
    return rows, intros


# ---------------------------------------------------------------- 工程组装
def template_styles(template_path: str | Path) -> list[assfile.Style]:
    doc = assfile.load(template_path)
    return doc.styles


def template_comments(template_path: str | Path) -> list[assfile.Event]:
    doc = assfile.load(template_path)
    return [ev for ev in doc.events if ev.comment or ev.effect]


def make_style_set(styles: list[assfile.Style], extra: list[str]) -> list[assfile.Style]:
    out = [assfile.Style(dict(s.values)) for s in styles]
    names = {s.name for s in out}
    base = next((s for s in out if s.name == "Default"), out[0] if out else None)
    if base is None:
        return out
    for name in extra:
        if name not in names:
            out.append(base.clone(name))
            names.add(name)
    return out


def build_events(pages: list[dict], page_groups: dict[str, dict],
                 timings: dict[int, tuple[int, int]] | None = None) -> tuple[list[dict], list[dict]]:
    """pages: [{name, original}]；timings: 全局行号→(start,end)。

    返回 (lyric_events, intro_events)。
    """
    all_lines: list[dict] = []
    intro_events: list[dict] = []
    line_index = 0
    for page in pages:
        config = page_groups.get(page.get("name"), {})
        pair = config.get("styles") or ["K1", "K2"]
        params = {**DEFAULT_INTERLEAVE, **config.get("params", {})}
        page_lines: list[dict] = []
        for raw in (page.get("original") or "").split("\n"):
            if not raw.strip():
                continue
            start, end = (timings or {}).get(line_index, (0, 0))
            units = line_to_units(raw)
            durations = distribute_durations(units, start, end) if end > start else None
            page_lines.append({
                "start": start,
                "end": end,
                "text": units_to_karaoke(units, durations),
                "style": pair[0],
                "effect": "karaoke",
            })
            line_index += 1
        if not page_lines:
            continue
        converted, intros = interleave(page_lines, pair, **params)
        all_lines.extend(converted)
        intro_events.extend(intros)
    return all_lines, intro_events


def events_to_ass(events: list[dict], styles: list[assfile.Style],
                  play_res: tuple[int, int] = (1920, 1080),
                  comments: list[assfile.Event] | None = None) -> assfile.AssFile:
    doc = assfile.AssFile()
    doc.info.update({"ScriptType": "v4.00+", "PlayResX": str(play_res[0]),
                     "PlayResY": str(play_res[1]), "WrapStyle": "0"})
    doc.styles = styles
    doc.events = []
    for ev in events:
        doc.events.append(assfile.Event(
            layer=int(ev.get("layer", 0)),
            start=int(ev["start"]), end=int(ev["end"]),
            style=ev.get("style", "Default"), name=ev.get("name", ""),
            effect=ev.get("effect", ""), text=ev.get("text", ""),
            comment=bool(ev.get("comment", False)),
        ))
    if comments:
        doc.events.extend(comments)
    doc.events.sort(key=lambda e: (e.comment, e.start, e.layer))
    return doc


# ---------------------------------------------------------------- 翻译
STYLE_TRANS_MAP = {
    "K1": "K1翻译", "K2": "K2翻译", "K3": "K3翻译", "K4": "K4翻译",
    "和声": "和声翻译", "和声K1": "和声K1翻译", "和声K2": "和声K2翻译",
    "Default": "K1翻译",
}


def import_translation(path: str | Path, main_events: list[dict]) -> list[dict]:
    """导入翻译 ASS，把每行时间同步到对应主歌词行，使用双行交错后的时间。"""
    doc = assfile.load(path)
    trans = [ev for ev in doc.events if not ev.comment]
    result: list[dict] = []
    for ev, main in zip(trans, main_events):
        style = STYLE_TRANS_MAP.get(main.get("style", "Default"), "K1翻译")
        text = ev.text
        if "\\fad(" not in text:
            text = "{\\fad(300,300)}" + text
        result.append({
            "start": int(main["start"]),
            "end": int(main["end"]),
            "style": style,
            "text": text,
            "effect": "karaoke",
        })
    return result
