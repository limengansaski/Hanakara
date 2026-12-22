"""③ 编辑时轴的数据模型：行 / 音节 / 时间。

对外只暴露纯 dict，方便直接存 project.json 的 artifacts.align：
{
  "created": 0.0,
  "pages": [
    {"name": "主词", "lines": [
       {"text": "{漢|かん}...",   # ② 出来的注音原文，不含时间戳
        "plain": "漢...",         # 去掉注音后的可读文本
        "start": 11630, "end": 13260,
        "units": [{"base": "漢", "furi": "かん", "dur": 16}, ...]}
    ]}
  ]
}
"""
from __future__ import annotations

import copy
import re
import time
from pathlib import Path

from . import assfile, projects, reading as reading_core, singers, timing

TS_PREFIX = re.compile(r"^\s*\[(\d{1,3}):(\d{2})(?:[.:](\d{2,3}))?\]")
ANNOT_RE = timing.ANNOT_RE


def parse_timestamp(raw: str) -> tuple[int | None, str]:
    match = TS_PREFIX.match(raw)
    if not match:
        return None, raw.strip()
    frac = (match.group(3) or "0").ljust(3, "0")[:3]
    ms = (int(match.group(1)) * 60 + int(match.group(2))) * 1000 + int(frac)
    return ms, raw[match.end():].strip()


def plain_text(text: str) -> str:
    """去掉注音标记和时间戳，得到这行真正显示的字。"""
    _, body = parse_timestamp(text)
    body = ANNOT_RE.sub(lambda m: m.group(1), body)
    return body.strip()


def unit_segment(unit: dict) -> str:
    if unit.get("marker"):
        return str(unit["marker"])
    base = unit.get("base", "")
    furi = unit.get("furi", "")
    if furi:
        return f"{base}|{furi}"
    return base


def segments_to_units(segments: list[str]) -> list[dict]:
    units: list[dict] = []
    for segment in segments:
        if segment in ("", "#|", "#"):
            units.append({"base": "", "furi": "", "marker": segment})
            continue
        base, sep, furi = segment.partition("|")
        if sep:
            furi = furi.lstrip("<")
        units.append({"base": base or "#", "furi": furi if sep else ""})
    return units or [{"base": "", "furi": ""}]


def apply_durations(units: list[dict], start: int, end: int) -> None:
    durations = timing.distribute_durations(units, start, end)
    for unit, dur in zip(units, durations):
        unit["dur"] = int(dur)


def apply_verbatim_to_units(units: list[dict], vline: dict) -> tuple[int, int]:
    """将在线检索得到的逐字毫秒时间映射到 units，units 可能已带注音；返回 (start, end)。"""
    words = vline.get("words") or []
    start = int(vline.get("start", 0))
    end = int(vline.get("end", start))
    if end <= start and words:
        start = int(words[0].get("start", 0))
        end = int(words[-1].get("start", start)) + int(words[-1].get("dur", 0))
    if end <= start:
        end = start + max(1000, len(units) * 200)
        apply_durations(units, start, end)
        return start, end

    word_chars: list[str] = []
    char_durs: list[float] = []
    char_gaps_before: list[int] = []
    prev_end: int | None = None
    for w in words:
        w_text = str(w.get("text") or "")
        if not w_text:
            continue
        w_start = int(w.get("start", start))
        w_dur = max(0, int(w.get("dur", 0)))
        gap_ms = 0
        if prev_end is not None and w_start - prev_end >= 80:
            gap_ms = w_start - prev_end
        per = float(w_dur) / len(w_text)
        for ci, ch in enumerate(w_text):
            word_chars.append(ch)
            char_durs.append(per)
            char_gaps_before.append(gap_ms if ci == 0 else 0)
        prev_end = w_start + w_dur

    pos = 0
    total_chars = len(word_chars)
    new_units: list[dict] = []
    i = 0
    while i < len(units):
        u = units[i]
        if u.get("marker"):
            u["dur"] = 0
            new_units.append(u)
            i += 1
            continue
        base = str(u.get("base") or "")
        if not base or base == "#":
            u["dur"] = 0
            new_units.append(u)
            i += 1
            continue

        group = [i]
        j = i + 1
        while j < len(units) and not units[j].get("marker") and units[j].get("base") == "#":
            group.append(j)
            j += 1

        ms_acc = 0.0
        gap_before_group = 0
        for bi, ch in enumerate(base):
            while pos < total_chars and word_chars[pos].isspace() and not ch.isspace():
                if bi == 0 and gap_before_group == 0:
                    gap_before_group = max(gap_before_group, char_gaps_before[pos])
                pos += 1
            if ch.isspace() and pos < total_chars and not word_chars[pos].isspace():
                continue
            if pos < total_chars:
                if bi == 0:
                    gap_before_group = max(gap_before_group, char_gaps_before[pos])
                ms_acc += char_durs[pos]
                pos += 1

        if gap_before_group >= 80 and new_units:
            new_units.append({
                "base": "",
                "furi": "",
                "dur": max(8, int(round(gap_before_group / 10.0))),
            })

        group_cs = max(len(group), int(round(ms_acc / 10.0))) if ms_acc > 0 else 0
        q, rem = divmod(group_cs, len(group))
        for rank, gidx in enumerate(group):
            units[gidx]["dur"] = q + (1 if rank < rem else 0)
            new_units.append(units[gidx])
        i = j

    units[:] = new_units
    total_cs = max(1, int(round((end - start) / 10.0)))
    scale_durations(units, total_cs)
    return start, end


def refresh_plain(line: dict) -> None:
    line["plain"] = "".join(
        u.get("base", "") for u in line.get("units", []) if u.get("base") != "#"
    ) or line.get("plain", "")


def line_text_from_units(line: dict) -> str:
    """把 units 还原成 ② 的 {base|furi} 形式，# 续段变成 {#|furi}。"""
    out: list[str] = []
    for unit in line.get("units", []):
        base = unit.get("base", "")
        furi = unit.get("furi", "")
        if furi:
            out.append(f"{{{base}|{furi}}}")
        else:
            out.append(base)
    return "".join(out)


def _normalize_page(page: dict) -> dict:
    lines = []
    for line in page.get("lines") or []:
        units = []
        for u in line.get("units") or []:
            unit: dict = {
                "base": str(u.get("base", "")),
                "furi": str(u.get("furi", "")),
                "dur": int(u.get("dur", 0)),
            }
            if "marker" in u and isinstance(u.get("marker"), str):
                unit["marker"] = u["marker"]
            actor = str(u.get("actor") or "").strip()
            if actor:
                unit["actor"] = actor
            for extra_key in ("issue", "issues", "confidence", "reason"):
                if extra_key in u and u.get(extra_key) is not None:
                    unit[extra_key] = copy.deepcopy(u[extra_key])
            units.append(unit)
        start = int(line.get("start", 0))
        end = int(line.get("end", start))
        if end <= start:
            end = start + max(1000, len(units) * 200)
        if not any(int(u.get("dur", 0)) for u in units):
            apply_durations(units, start, end)
        text = str(line.get("text") or "")
        plain = str(line.get("plain") or plain_text(text) or "".join(
            u.get("base", "") for u in units if u.get("base") != "#"))
        out = {"text": text, "plain": plain, "start": start,
               "end": end, "units": units}
        # ⑤ 的演唱者标注存在行上；normalize 不能把它丢掉，否则模板链路拿不到。
        for key in ("actor", "singer"):
            value = str(line.get(key) or "").strip()
            if value:
                out[key] = value
        # 翻译视图的逐字演唱者标注，与翻译字符一一对应；空串表示沿用行 actor。
        trans_actors = line.get("translation_actors")
        if isinstance(trans_actors, list) and trans_actors:
            out["translation_actors"] = [
                str(value or "").strip() for value in trans_actors]
        lines.append(out)
    return {"name": str(page.get("name") or "主词"), "lines": lines}


def normalize(artifact: dict | None) -> dict | None:
    if not isinstance(artifact, dict) or not artifact.get("pages"):
        return None
    pages = [_normalize_page(p) for p in artifact["pages"] if isinstance(p, dict)]
    if not pages:
        return None
    return {"created": float(artifact.get("created", time.time())), "pages": pages}


def _source_pages(project: dict) -> list[dict]:
    """所有导入歌词页，包括主词、对唱、和声等，空页也保留。

    ② 的注音结果只覆盖实际注音过的页；其它页直接回退到 ① 的原词，
    不能因为某一页没有注音/为空就把整页从 ④⑤ 的轨道里丢掉。
    """
    reading = (project.get("artifacts") or {}).get("reading") or {}
    read_by_name: dict[str, str] = {}
    for page in reading.get("pages") or []:
        name = str(page.get("name") or "主词")
        text = str(page.get("text") or "")
        if text.strip():
            read_by_name[name] = text
    lyrics = project.get("lyrics") or {}
    pages: list[dict] = []
    for i, page in enumerate(lyrics.get("pages") or []):
        name = str(page.get("name") or ("主词" if i == 0 else f"页{i + 1}"))
        text = read_by_name.get(name)
        if text is None:
            text = str(page.get("original") or "")
        pages.append({
            "name": name,
            "source": text,
            "verbatim": page.get("verbatim") or [],
        })
    if not pages:
        for page in reading.get("pages") or []:
            pages.append({"name": page.get("name") or "主词",
                          "source": page.get("text") or ""})
    if not pages and (lyrics.get("raw") or "").strip():
        pages.append({"name": "主词", "source": lyrics["raw"]})
    return pages


def _build_source_page(page: dict) -> dict:
    parsed: list[dict] = []
    for raw in (page["source"] or "").splitlines():
        if not raw.strip():
            continue
        start, body = parse_timestamp(raw)
        if not body:
            continue
        parsed.append({"start": start, "text": body})
    if not parsed:
        return {"name": page.get("name") or "主词", "lines": []}
    vlines = [v for v in (page.get("verbatim") or []) if isinstance(v, dict) and v.get("words")]
    by_plain: dict[str, list[tuple[int, dict]]] = {}
    for vidx, vl in enumerate(vlines):
        key = re.sub(r"\s+", "", str(vl.get("plain") or ""))
        if key:
            by_plain.setdefault(key, []).append((vidx, vl))
    used_vlines: set[int] = set()

    def _match_verbatim(idx: int, body_text: str) -> dict | None:
        key = re.sub(r"\s+", "", plain_text(body_text))
        bucket = by_plain.get(key)
        while bucket:
            vidx, vl = bucket.pop(0)
            if vidx not in used_vlines:
                used_vlines.add(vidx)
                return vl
        if len(vlines) == len(parsed) and 0 <= idx < len(vlines) and idx not in used_vlines:
            used_vlines.add(idx)
            return vlines[idx]
        return None

    if not any(item["start"] is not None for item in parsed):
        # 没有 LRC 行时间戳，但若带逐字歌词，仍可还原精准起点与每字 k 时长；否则恢复 Aegisub 默认 0:00-0:05
        lines_out = []
        for idx, item in enumerate(parsed):
            units = timing.line_to_units(item["text"])
            vl = _match_verbatim(idx, item["text"])
            if vl is not None:
                start, end = apply_verbatim_to_units(units, vl)
            else:
                start, end = 0, 5000
                apply_durations(units, start, end)
            lines_out.append({
                "text": item["text"],
                "plain": plain_text(item["text"]),
                "start": start, "end": end,
                "units": units,
            })
        return {"name": page.get("name") or "主词", "lines": lines_out}

    # 先给没有时间戳的行估一个起点
    starts: list[int] = []
    running = 0
    for item in parsed:
        if item["start"] is not None:
            running = int(item["start"])
        starts.append(running)
        plain = plain_text(item["text"])
        running += max(1400, len(plain) * 220)

    lines_out = []
    for i, item in enumerate(parsed):
        units = timing.line_to_units(item["text"])
        vl = _match_verbatim(i, item["text"])
        if vl is not None:
            start, end = apply_verbatim_to_units(units, vl)
        else:
            start = starts[i]
            if i + 1 < len(starts):
                end = max(start + 400, starts[i + 1] - 200)
            else:
                plain = plain_text(item["text"])
                end = start + max(1800, len(plain) * 240)
            apply_durations(units, start, end)
        lines_out.append({
            "text": item["text"],
            "plain": plain_text(item["text"]),
            "start": start, "end": end,
            "units": units,
        })
    return {"name": page.get("name") or "主词", "lines": lines_out}


def build(project: dict) -> dict:
    """保留已有时间轴，同时补齐后来新增的歌词页，空页也不丢。"""
    existing = normalize((project.get("artifacts") or {}).get("align"))
    existing_by_name: dict[str, dict] = {}
    if existing:
        for page in existing.get("pages") or []:
            existing_by_name[str(page.get("name") or "主词")] = page

    pages_out: list[dict] = []
    source_names: set[str] = set()
    for src_page in _source_pages(project):
        name = str(src_page.get("name") or "主词")
        source_names.add(name)
        old = existing_by_name.get(name)
        if old is None or not (old.get("lines") or []):
            pages_out.append(_build_source_page(src_page))
        else:
            pages_out.append(old)
    # 已有 align 的页面即使 ① 里暂时清空也保留，不可删除
    for page in (existing or {}).get("pages") or []:
        name = str(page.get("name") or "主词")
        if name not in source_names:
            pages_out.append(page)
    if not pages_out:
        pages_out = [{"name": "主词", "lines": []}]
    # 单演唱者工程：所有行默认该演唱者；多人行行级留空、逐音标注。
    singers.normalize_pages(pages_out, singers.default_actor(project))
    return {"created": (existing or {}).get("created", time.time()),
            "pages": pages_out}


def build_page_from_verbatim(project: dict, page_index: int = 0) -> dict | None:
    """用最新 ② 注音或 ① 原词，配合 ① verbatim 逐字轴重建指定页 align 数据。"""
    if not project:
        return None
    src_pages = _source_pages(project)
    if not (0 <= int(page_index) < len(src_pages)):
        return None
    artifact = build(project)
    pages_out = artifact.get("pages") or []
    rebuilt = _build_source_page(src_pages[int(page_index)])
    if 0 <= int(page_index) < len(pages_out):
        old_lines = pages_out[int(page_index)].get("lines") or []
        new_lines = rebuilt.get("lines") or []
        if len(old_lines) == len(new_lines):
            for old_l, new_l in zip(old_lines, new_lines):
                for key in ("actor", "singer", "translation_actors"):
                    if old_l.get(key) and not new_l.get(key):
                        new_l[key] = copy.deepcopy(old_l[key])
        pages_out[int(page_index)] = rebuilt
    else:
        pages_out.append(rebuilt)
    singers.normalize_pages(pages_out, singers.default_actor(project))
    project.setdefault("artifacts", {})["align"] = artifact
    return artifact


def reset_page_defaults(project: dict, page_index: int,
                        start: int = 0, end: int = 5000) -> bool:
    """把新建页恢复成 Aegisub 新行默认区间 0:00.00–0:05.00。

    已经是默认值时不改动工程、不写盘，避免每次进「手动补时轴」都白存一次。
    """
    artifact = build(project)
    pages = artifact.get("pages") or []
    if not (0 <= int(page_index) < len(pages)):
        return False
    page = pages[int(page_index)]
    start, end = int(start), int(end)
    changed = False
    for line in page.get("lines") or []:
        old_units = line.get("units") or []
        old_durs = tuple(int(u.get("dur", 0)) for u in old_units)
        old_start = int(line.get("start", 0))
        old_end = int(line.get("end", 0))
        units = copy.deepcopy(old_units)
        if not units:
            units = timing.line_to_units(line.get("text") or "")
            changed = True
        apply_durations(units, start, end)
        new_durs = tuple(int(u.get("dur", 0)) for u in units)
        if old_start != start or old_end != end or old_durs != new_durs:
            changed = True
        line["units"] = units
        line["start"], line["end"] = start, end
        refresh_plain(line)
    if changed:
        project.setdefault("artifacts", {})["align"] = artifact
    return changed


def clone_pages(pages: list[dict]) -> list[dict]:
    return copy.deepcopy(pages)


# ---------------------------------------------------------------- ③ 输出 ASS
TEMPLATE = Path(__file__).resolve().parent.parent / "resources" / "template_k1k2.ass"
PLAY_RES = (1920, 1080)


def _default_style() -> assfile.Style:
    try:
        doc = assfile.load(TEMPLATE)
        found = doc.style("Default")
        if found is not None:
            return assfile.Style(dict(found.values))
    except (OSError, ValueError):
        pass
    return assfile.Style({
        "Name": "Default", "Fontname": "Source Han Serif", "Fontsize": "71",
        "PrimaryColour": "&H00FFFFFF", "SecondaryColour": "&H000000FF",
        "OutlineColour": "&H00000000", "BackColour": "&H00000000",
        "Bold": "0", "Italic": "0", "Underline": "0", "StrikeOut": "0",
        "ScaleX": "100", "ScaleY": "100", "Spacing": "0", "Angle": "0",
        "BorderStyle": "1", "Outline": "1.99999", "Shadow": "1.99999",
        "Alignment": "2", "MarginL": "11", "MarginR": "11",
        "MarginV": "101", "Encoding": "1",
    })


def to_ass(artifact: dict) -> assfile.AssFile:
    """③ 原时轴 ASS：Default 单样式，逐音 \\k，base|furi，不加引导/尾随空 k。"""
    doc = assfile.AssFile()
    doc.info.update({"ScriptType": "v4.00+", "PlayResX": str(PLAY_RES[0]),
                     "PlayResY": str(PLAY_RES[1]), "WrapStyle": "0",
                     "ScaledBorderAndShadow": "yes"})
    doc.styles = [_default_style()]
    events: list[assfile.Event] = []
    for page in artifact.get("pages") or []:
        for line in page.get("lines") or []:
            units = line.get("units") or []
            durations = [max(0, int(u.get("dur", 0))) for u in units]
            if sum(durations) <= 0:
                durations = timing.distribute_durations(
                    units, int(line.get("start", 0)), int(line.get("end", 0)))
            for unit, d in zip(units, durations):
                unit["dur"] = d
            text = units_to_karaoke_text(units)
            events.append(assfile.Event(
                start=int(line.get("start", 0)), end=int(line.get("end", 0)),
                style="Default", effect="karaoke", text=text))
    events.sort(key=lambda e: (e.start, e.end))
    doc.events = events
    return doc


def write_ass(project: dict, artifact: dict, filename: str = "timing.ass") -> str:
    """把 ③ 结果写到 <project>/work/timing.ass，返回相对 work 的文件名。"""
    work = projects.workdir(project)
    path = work / filename
    assfile.save(to_ass(artifact), path)
    return path.name


# ---------------------------------------------------------------- 完整 k 文本
K_RE = re.compile(r"\{\\[kK](?:[fo]?)(\d+)\}([^{}]*)")
SEG_RE = re.compile(r"([^{}]*)(?:\\[kK](?:[fo]?)(\d+))?")
_TAG_BLOCK_RE = re.compile(r"\{([^{}]*)\}")
_K_TAG_INNER_RE = re.compile(r"\\[kK](?:[fo]?)(\d+)")
_ACTOR_TAG_INNER_RE = re.compile(r"\\-([^\\}]*)")


def units_to_karaoke_text(units: list[dict]) -> str:
    out = []
    for unit in units:
        dur = max(0, int(unit.get("dur", 0)))
        marker = unit.get("marker")
        if marker:
            out.append(f"{{\\k{dur}}}{marker}")
            continue
        base = unit.get("base", "")
        furi = unit.get("furi", "")
        body = f"{base}|{furi}" if furi else base
        out.append(f"{{\\k{dur}}}{body}")
    return "".join(out)


def line_to_karaoke_text(line: dict) -> str:
    return units_to_karaoke_text(line.get("units") or [])


def _make_parsed_unit(dur: int, body: str, actor: str) -> dict:
    if body in ("", "#|", "#"):
        unit: dict = {"base": "", "furi": "", "marker": body, "dur": int(dur)}
    else:
        base, sep, furi = body.partition("|")
        unit = {
            "base": base,
            "furi": furi.lstrip("<") if sep else "",
            "dur": int(dur),
        }
    if actor:
        unit["actor"] = actor
    return unit


def parse_karaoke_text(text: str) -> list[dict] | None:
    """把 {\\kX}base|furi... 解析回 units，兼容 \\kf/\\ko/\\K 与 \\-actor；无 k 标签返回 None。"""
    text = str(text or "")
    units: list[dict] = []
    found_k = False
    pending_actor = ""
    current_dur: int | None = None
    current_body: list[str] = []
    current_actor = ""
    pos = 0

    for match in _TAG_BLOCK_RE.finditer(text):
        plain = text[pos:match.start()]
        if plain:
            if current_dur is None:
                current_dur = 0
                current_actor = pending_actor
            current_body.append(plain)
        block = match.group(1)
        am = _ACTOR_TAG_INNER_RE.search(block)
        has_actor = am is not None
        block_actor = am.group(1).strip() if has_actor else ""
        kms = list(_K_TAG_INNER_RE.finditer(block))
        if kms:
            found_k = True
            for km_idx, km in enumerate(kms):
                if current_dur is not None:
                    units.append(_make_parsed_unit(
                        current_dur, "".join(current_body), current_actor))
                current_dur = int(km.group(1))
                current_body = []
                if has_actor and km_idx == 0:
                    current_actor = block_actor
                    pending_actor = ""
                else:
                    current_actor = pending_actor
        elif has_actor:
            if current_dur is not None and not current_body:
                current_actor = block_actor
            else:
                pending_actor = block_actor
        pos = match.end()

    if not found_k:
        return None
    tail = text[pos:]
    if current_dur is not None:
        if tail:
            current_body.append(tail)
        units.append(_make_parsed_unit(
            current_dur, "".join(current_body), current_actor))
    return units or None


def scale_durations(units: list[dict], total_cs: int) -> None:
    """行边界拖动后，按比例缩放各音时长，保留相对 k 值与 k=0 空 K。"""
    if not units:
        return
    total_cs = max(0, int(total_cs))
    old_durs = [max(0, int(u.get("dur", 0))) for u in units]
    old = sum(old_durs)
    if old <= 0:
        targets = [i for i, u in enumerate(units)
                   if not u.get("marker") and (u.get("base") or u.get("furi"))]
        if not targets:
            targets = list(range(len(units)))
        base_dur, extra = divmod(total_cs, len(targets))
        for unit in units:
            unit["dur"] = 0
        for rank, idx in enumerate(targets):
            units[idx]["dur"] = base_dur + (1 if rank < extra else 0)
        return

    scaled = [0 if d == 0 else max(0, round(d * total_cs / old))
              for d in old_durs]
    diff = total_cs - sum(scaled)
    if diff > 0:
        target_idx = next(
            (i for i in range(len(units) - 1, -1, -1) if old_durs[i] > 0),
            len(units) - 1,
        )
        scaled[target_idx] += diff
    elif diff < 0:
        for floor_val in (1, 0):
            if diff >= 0:
                break
            for i in range(len(scaled) - 1, -1, -1):
                if diff >= 0:
                    break
                if scaled[i] <= floor_val:
                    continue
                take = min(scaled[i] - floor_val, -diff)
                if take > 0:
                    scaled[i] -= take
                    diff += take
    for unit, dur in zip(units, scaled):
        unit["dur"] = int(dur)


def extract_effective_lines(original: str,
                            translation: str = "") -> list[tuple[str, str]]:
    """按与 `_build_source_page` 完全一致的规则提取有效歌词行与对应翻译。

    跳过空白行与纯时间戳空行（如 `[00:12.00]`），确保原词有效行号、
    对齐行号与翻译行号严格一一对应。
    """
    orig_lines = str(original or "").splitlines()
    trans_lines = str(translation or "").splitlines()
    out: list[tuple[str, str]] = []
    for idx, raw in enumerate(orig_lines):
        if not raw.strip():
            continue
        _start, body = parse_timestamp(raw)
        if not body:
            continue
        trans = trans_lines[idx] if idx < len(trans_lines) else ""
        out.append((raw, trans))
    return out


def _match_page_by_name(pages: list[dict], name: str, fallback_idx: int | None = None) -> int | None:
    for idx, page in enumerate(pages):
        if str(page.get("name") or "") == name:
            return idx
    if fallback_idx is not None and 0 <= fallback_idx < len(pages):
        return fallback_idx
    return None


def _sync_combined_text(page: dict) -> None:
    orig_lines = str(page.get("original") or "").splitlines()
    trans_lines = str(page.get("translation") or "").splitlines()
    if not trans_lines or not any(t.strip() for t in trans_lines):
        page["combined"] = str(page.get("original") or "")
        return
    combined: list[str] = []
    for idx, line in enumerate(orig_lines):
        combined.append(line)
        t = trans_lines[idx] if idx < len(trans_lines) else ""
        if t.strip():
            combined.append(t)
    page["combined"] = "\n".join(combined)


def move_lines_to_group(project: dict, src_page_idx: int,
                        line_indices: list[int], target_group_name: str,
                        *, create_if_missing: bool = True) -> dict:
    """无损将源分组中的指定行转移到目标分组（同步全部跨阶段数据表并按时间戳排序）。

    同步范围：
      1. `project["artifacts"]["align"]["pages"]`（完整 start/end/units/actor/translation_actors 等）
      2. `project["lyrics"]["pages"]`（original / translation / combined / verbatim）
      3. `project["artifacts"]["reading"]["pages"]`（若存在）及其顶层 `text` / `rubies`
      4. `project["manual_anchors"]`（按转移/排序后的新 `(page, line)` 无损重映射）
      5. `project["lyrics"]["raw"]`（同步首页原词）
      6. 若非主词分组（`src_page_idx > 0`）被移空，自动清理该空分组及其 `page_style_groups` 绑定
    """
    target_name = str(target_group_name or "").strip()
    if not project or not target_name:
        return {"moved": 0, "src_page_idx": src_page_idx,
                "target_page_idx": -1, "target_name": target_name,
                "removed_empty_group": ""}

    artifact = build(project)
    if not artifact or not artifact.get("pages"):
        return {"moved": 0, "src_page_idx": src_page_idx,
                "target_page_idx": -1, "target_name": target_name,
                "removed_empty_group": ""}
    align_pages = artifact["pages"]
    if not (0 <= src_page_idx < len(align_pages)):
        return {"moved": 0, "src_page_idx": src_page_idx,
                "target_page_idx": -1, "target_name": target_name,
                "removed_empty_group": ""}

    src_align = align_pages[src_page_idx]
    src_name = str(src_align.get("name") or ("主词" if src_page_idx == 0 else f"页{src_page_idx + 1}"))
    if target_name == src_name:
        return {"moved": 0, "src_page_idx": src_page_idx,
                "target_page_idx": src_page_idx, "target_name": target_name,
                "removed_empty_group": ""}

    src_lines = list(src_align.get("lines") or [])
    picked = sorted({int(i) for i in (line_indices or []) if 0 <= int(i) < len(src_lines)})
    if not picked:
        return {"moved": 0, "src_page_idx": src_page_idx,
                "target_page_idx": -1, "target_name": target_name,
                "removed_empty_group": ""}
    picked_set = set(picked)

    lyrics = project.setdefault("lyrics", {})
    lyrics_pages = lyrics.get("pages")
    if not isinstance(lyrics_pages, list) or not lyrics_pages:
        lyrics_pages = [{"name": src_name, "original": "", "translation": "",
                         "combined": "", "verbatim": []}]
        lyrics["pages"] = lyrics_pages

    # 查找/创建目标页（align / lyrics / reading）
    dst_align_idx = _match_page_by_name(align_pages, target_name)
    if dst_align_idx is None:
        if not create_if_missing:
            return {"moved": 0, "src_page_idx": src_page_idx,
                    "target_page_idx": -1, "target_name": target_name,
                    "removed_empty_group": ""}
        align_pages.append({"name": target_name, "lines": []})
        dst_align_idx = len(align_pages) - 1
    orig_dst_align_idx = dst_align_idx

    src_lyric_idx = _match_page_by_name(lyrics_pages, src_name, src_page_idx)
    dst_lyric_idx = _match_page_by_name(lyrics_pages, target_name)
    if dst_lyric_idx is None:
        lyrics_pages.append({"name": target_name, "original": "", "translation": "",
                             "combined": "", "verbatim": []})
        dst_lyric_idx = len(lyrics_pages) - 1

    reading = (project.get("artifacts") or {}).get("reading")
    reading_pages = reading.get("pages") if isinstance(reading, dict) and isinstance(reading.get("pages"), list) else None
    src_read_idx = _match_page_by_name(reading_pages, src_name) if reading_pages is not None else None
    dst_read_idx = _match_page_by_name(reading_pages, target_name) if reading_pages is not None else None
    if reading_pages is not None and dst_read_idx is None:
        reading_pages.append({"name": target_name, "text": ""})
        dst_read_idx = len(reading_pages) - 1

    # 1. 对齐页（artifacts.align.pages）
    dst_align = align_pages[dst_align_idx]
    kept_align: list[dict] = []
    moved_align: list[dict] = []
    moved_src_indices: list[int] = []
    anchor_remap: dict[tuple[int, int], tuple[int, int]] = {}
    for i, item in enumerate(src_lines):
        if i in picked_set:
            moved_align.append(item)
            moved_src_indices.append(i)
        else:
            anchor_remap[(src_page_idx, i)] = (src_page_idx, len(kept_align))
            kept_align.append(item)

    # 2. 原词/翻译/逐字（lyrics.pages）
    src_lp = lyrics_pages[src_lyric_idx] if src_lyric_idx is not None else None
    dst_lp = lyrics_pages[dst_lyric_idx]
    src_pairs = (extract_effective_lines(src_lp.get("original") or "",
                                         src_lp.get("translation") or "")
                 if src_lp is not None else [])
    dst_pairs = extract_effective_lines(dst_lp.get("original") or "",
                                        dst_lp.get("translation") or "")
    kept_pairs: list[tuple[str, str]] = []
    moved_pairs: list[tuple[str, str]] = []
    for i, _item in enumerate(src_lines):
        pair = src_pairs[i] if i < len(src_pairs) else (
            str(src_lines[i].get("plain") or src_lines[i].get("text") or ""), "")
        if i in picked_set:
            moved_pairs.append(pair)
        else:
            kept_pairs.append(pair)

    # 3. 注音缓存页（artifacts.reading.pages）
    src_read_lines: list[str] = []
    dst_read_lines: list[str] = []
    if reading_pages is not None and src_read_idx is not None and dst_read_idx is not None:
        src_rp = reading_pages[src_read_idx]
        dst_rp = reading_pages[dst_read_idx]
        src_read_lines = [orig for orig, _t in extract_effective_lines(src_rp.get("text") or "")]
        dst_read_lines = [orig for orig, _t in extract_effective_lines(dst_rp.get("text") or "")]

    kept_read: list[str] = []
    moved_read: list[str] = []
    if reading_pages is not None and src_read_idx is not None:
        for i, item in enumerate(src_lines):
            rline = src_read_lines[i] if i < len(src_read_lines) else (
                str(item.get("text") or item.get("plain") or ""))
            if i in picked_set:
                moved_read.append(rline)
            else:
                kept_read.append(rline)

    # 4. 逐字缓存（verbatim）
    src_vlines = [v for v in (src_lp.get("verbatim") or []) if isinstance(v, dict)] if src_lp is not None else []
    dst_vlines = [v for v in (dst_lp.get("verbatim") or []) if isinstance(v, dict)]
    moved_plains = {re.sub(r"\s+", "", plain_text(str(item.get("plain") or item.get("text") or "")))
                    for item in moved_align}
    kept_vlines: list[dict] = []
    moved_vlines: list[dict] = []
    for vl in src_vlines:
        vkey = re.sub(r"\s+", "", str(vl.get("plain") or ""))
        if vkey and vkey in moved_plains:
            moved_vlines.append(vl)
        else:
            kept_vlines.append(vl)

    # 目标页按 (start, 原顺序) 排序，确保时轴单调不乱序
    existing_dst_align = list(dst_align.get("lines") or [])
    combined_records: list[tuple[int, int, dict, tuple[str, str], str | None, int, int]] = []
    order = 0
    for i, item in enumerate(existing_dst_align):
        pair = dst_pairs[i] if i < len(dst_pairs) else (
            str(item.get("plain") or item.get("text") or ""), "")
        rline = dst_read_lines[i] if i < len(dst_read_lines) else (
            str(item.get("text") or item.get("plain") or "")
            if reading_pages is not None and dst_read_idx is not None else None)
        combined_records.append((int(item.get("start", 0)), order, item, pair, rline,
                                 orig_dst_align_idx, i))
        order += 1
    for i, item in enumerate(moved_align):
        pair = moved_pairs[i]
        rline = moved_read[i] if i < len(moved_read) else None
        combined_records.append((int(item.get("start", 0)), order, item, pair, rline,
                                 src_page_idx, moved_src_indices[i]))
        order += 1
    combined_records.sort(key=lambda rec: (rec[0], rec[1]))
    for new_idx, rec in enumerate(combined_records):
        anchor_remap[(rec[5], rec[6])] = (orig_dst_align_idx, new_idx)

    src_align["lines"] = kept_align
    dst_align["lines"] = [rec[2] for rec in combined_records]
    project.setdefault("artifacts", {})["align"] = artifact

    if src_lp is not None:
        src_lp["original"] = "\n".join(p[0] for p in kept_pairs)
        src_lp["translation"] = "\n".join(p[1] for p in kept_pairs)
        if src_vlines:
            src_lp["verbatim"] = kept_vlines
        _sync_combined_text(src_lp)

    dst_lp["original"] = "\n".join(rec[3][0] for rec in combined_records)
    dst_lp["translation"] = "\n".join(rec[3][1] for rec in combined_records)
    if moved_vlines or dst_vlines:
        merged_v = dst_vlines + moved_vlines
        merged_v.sort(key=lambda v: int(v.get("start", 0)))
        dst_lp["verbatim"] = merged_v
    _sync_combined_text(dst_lp)

    if reading_pages is not None and src_read_idx is not None and dst_read_idx is not None:
        reading_pages[src_read_idx]["text"] = "\n".join(kept_read)
        reading_pages[dst_read_idx]["text"] = "\n".join(
            rec[4] for rec in combined_records if rec[4] is not None)

    # 5. 非主词分组被移空时自动清理该空分组
    removed_empty_group = ""
    if src_page_idx > 0 and not kept_align:
        removed_empty_group = src_name
        align_pages.pop(src_page_idx)
        if src_lyric_idx is not None and 0 < src_lyric_idx < len(lyrics_pages):
            lyrics_pages.pop(src_lyric_idx)
        if reading_pages is not None and src_read_idx is not None and 0 <= src_read_idx < len(reading_pages):
            reading_pages.pop(src_read_idx)
        if isinstance(project.get("page_style_groups"), dict):
            project["page_style_groups"].pop(src_name, None)
        if dst_align_idx > src_page_idx:
            dst_align_idx -= 1

    # 6. 重映射 manual_anchors 软锚点
    raw_anchors = project.get("manual_anchors")
    if isinstance(raw_anchors, dict) and raw_anchors:
        new_anchors: dict[str, int] = {}
        for key, value in raw_anchors.items():
            try:
                page_s, line_s = str(key).split(":", 1)
                page_i, line_i = int(page_s), int(line_s)
                start_ms = int(value)
            except (TypeError, ValueError):
                continue
            if (page_i, line_i) in anchor_remap:
                new_p, new_l = anchor_remap[(page_i, line_i)]
            elif page_i == src_page_idx or page_i == orig_dst_align_idx:
                continue
            else:
                new_p, new_l = page_i, line_i
            if removed_empty_group:
                if new_p == src_page_idx:
                    continue
                if new_p > src_page_idx:
                    new_p -= 1
            new_anchors[f"{new_p}:{new_l}"] = start_ms
        if new_anchors:
            project["manual_anchors"] = new_anchors
        else:
            project.pop("manual_anchors", None)

    # 7. 同步 artifacts.reading 顶层镜像字段（text / rubies），避免切到 ② 时误判变更
    if isinstance(reading, dict) and reading_pages is not None:
        reading["text"] = next(
            (str(rp.get("text") or "") for rp in reading_pages if str(rp.get("text") or "").strip()),
            "",
        )
        reading["rubies"] = sum(
            reading_core.ruby_count(str(rp.get("text") or "")) for rp in reading_pages
        )

    if lyrics_pages:
        lyrics["raw"] = str(lyrics_pages[0].get("original") or "")

    return {
        "moved": len(moved_align),
        "src_page_idx": src_page_idx,
        "target_page_idx": dst_align_idx,
        "target_name": target_name,
        "removed_empty_group": removed_empty_group,
    }


# ---------------------------------------------------------------- 4/5 表格行编辑（4-store 无损同步）
def _format_lrc_line(ms: int, body: str) -> str:
    ms = max(0, int(ms))
    minutes, rem = divmod(ms, 60_000)
    seconds, millis = divmod(rem, 1000)
    centis = millis // 10
    return f"[{minutes:02d}:{seconds:02d}.{centis:02d}]{body}"


def _is_continuation_unit(unit: dict) -> bool:
    marker = str(unit.get("marker") or "")
    if marker == "#|":
        return True
    return not marker and str(unit.get("base") or "") == "#"


def _is_blank_unit(unit: dict) -> bool:
    if _is_continuation_unit(unit):
        return False
    marker = str(unit.get("marker") or "")
    base = str(unit.get("base") or "")
    furi = str(unit.get("furi") or "")
    if marker == "#":
        return True
    return not (base + furi).strip()


def units_to_annotated_text(units: list[dict]) -> str:
    """将 units 还原为 `{漢字|かな}` / 纯文本格式，把 `#` / `#|` 续读并回前一个主字。"""
    entries: list[tuple[str, str]] = []
    for unit in units or []:
        marker = str(unit.get("marker") or "")
        base = str(unit.get("base") or "")
        furi = str(unit.get("furi") or "")
        if _is_continuation_unit(unit):
            if entries:
                prev_base, prev_furi = entries[-1]
                entries[-1] = (prev_base, prev_furi + furi)
            continue
        if marker in ("#", "#|"):
            continue
        if base:
            entries.append((base, furi))
        elif furi:
            entries.append((furi, ""))
    out: list[str] = []
    for base, furi in entries:
        if furi and base:
            out.append(f"{{{base}|{furi}}}")
        elif base:
            out.append(base)
        elif furi:
            out.append(furi)
    return "".join(out)


def k_unit_groups(units: list[dict]) -> list[dict]:
    """按可切分的 K 音节块分组，`#` / `#|` 续读标记紧跟其前一个主字音节，防止切开汉字读音。"""
    groups: list[dict] = []
    n = len(units or [])
    for idx in range(n):
        unit = units[idx]
        marker = str(unit.get("marker") or "")
        base = str(unit.get("base") or "")
        furi = str(unit.get("furi") or "")
        dur = max(0, int(unit.get("dur", 0)))
        if _is_continuation_unit(unit) and groups:
            g = groups[-1]
            g["end_idx"] = idx + 1
            g["dur_cs"] += dur
            g["furi"] += furi
            continue
        groups.append({
            "start_idx": idx,
            "end_idx": idx + 1,
            "text": base if base else ("" if marker else furi),
            "furi": furi,
            "dur_cs": dur,
            "is_blank": _is_blank_unit(unit),
        })
    return groups


def _sync_reading_and_raw(project: dict, reading: dict | None,
                          reading_pages: list[dict] | None,
                          lyrics: dict, lyrics_pages: list[dict]) -> None:
    if isinstance(reading, dict) and reading_pages is not None:
        reading["text"] = next(
            (str(rp.get("text") or "") for rp in reading_pages if str(rp.get("text") or "").strip()),
            "",
        )
        reading["rubies"] = sum(
            reading_core.ruby_count(str(rp.get("text") or "")) for rp in reading_pages
        )
    if lyrics_pages:
        lyrics["raw"] = str(lyrics_pages[0].get("original") or "")


def _remap_page_anchors(project: dict, page_idx: int,
                        line_map: dict[int, int],
                        *, removed_page: bool = False) -> None:
    raw_anchors = project.get("manual_anchors")
    if not isinstance(raw_anchors, dict) or not raw_anchors:
        return
    new_anchors: dict[str, int] = {}
    for key, value in raw_anchors.items():
        try:
            page_s, line_s = str(key).split(":", 1)
            page_i, line_i = int(page_s), int(line_s)
            start_ms = int(value)
        except (TypeError, ValueError):
            continue
        if removed_page:
            if page_i == page_idx:
                continue
            if page_i > page_idx:
                page_i -= 1
            new_anchors[f"{page_i}:{line_i}"] = start_ms
            continue
        if page_i == page_idx:
            if line_i not in line_map:
                continue
            line_i = line_map[line_i]
        new_anchors[f"{page_i}:{line_i}"] = start_ms
    if new_anchors:
        project["manual_anchors"] = new_anchors
    else:
        project.pop("manual_anchors", None)


def _page_stores(project: dict, page_idx: int):
    artifact = build(project)
    if not artifact or not artifact.get("pages"):
        return None
    align_pages = artifact["pages"]
    if not (0 <= page_idx < len(align_pages)):
        return None
    align_page = align_pages[page_idx]
    page_name = str(align_page.get("name") or ("主词" if page_idx == 0 else f"页{page_idx + 1}"))
    lyrics = project.setdefault("lyrics", {})
    lyrics_pages = lyrics.get("pages")
    if not isinstance(lyrics_pages, list) or not lyrics_pages:
        lyrics_pages = [{"name": page_name, "original": "", "translation": "",
                         "combined": "", "verbatim": []}]
        lyrics["pages"] = lyrics_pages
    lyric_idx = _match_page_by_name(lyrics_pages, page_name, page_idx)
    if lyric_idx is None:
        lyrics_pages.append({"name": page_name, "original": "", "translation": "",
                             "combined": "", "verbatim": []})
        lyric_idx = len(lyrics_pages) - 1
    lp = lyrics_pages[lyric_idx]
    reading = (project.get("artifacts") or {}).get("reading")
    reading_pages = (reading.get("pages")
                     if isinstance(reading, dict) and isinstance(reading.get("pages"), list)
                     else None)
    read_idx = _match_page_by_name(reading_pages, page_name) if reading_pages is not None else None
    align_lines = list(align_page.get("lines") or [])
    pairs = extract_effective_lines(lp.get("original") or "", lp.get("translation") or "")
    read_lines = (
        [orig for orig, _t in extract_effective_lines(reading_pages[read_idx].get("text") or "")]
        if reading_pages is not None and read_idx is not None else []
    )
    return (artifact, align_pages, align_page, page_name, align_lines,
            lyrics, lyrics_pages, lyric_idx, lp, pairs,
            reading, reading_pages, read_idx, read_lines)


def _pair_at(pairs: list[tuple[str, str]], align_lines: list[dict], idx: int) -> tuple[str, str]:
    if idx < len(pairs):
        return pairs[idx]
    item = align_lines[idx]
    return (str(item.get("plain") or item.get("text") or ""), "")


def _read_at(read_lines: list[str], align_lines: list[dict], idx: int) -> str:
    if idx < len(read_lines):
        return read_lines[idx]
    item = align_lines[idx]
    return str(item.get("text") or item.get("plain") or "")


def _commit_page_stores(project: dict, artifact: dict, align_page: dict,
                        align_lines: list[dict], lyrics: dict,
                        lyrics_pages: list[dict], lp: dict,
                        pairs: list[tuple[str, str]],
                        reading: dict | None,
                        reading_pages: list[dict] | None,
                        read_idx: int | None,
                        read_lines: list[str]) -> None:
    align_page["lines"] = align_lines
    project.setdefault("artifacts", {})["align"] = artifact
    lp["original"] = "\n".join(p[0] for p in pairs)
    lp["translation"] = "\n".join(p[1] for p in pairs)
    _sync_combined_text(lp)
    if reading_pages is not None and read_idx is not None:
        reading_pages[read_idx]["text"] = "\n".join(read_lines)
    _sync_reading_and_raw(project, reading, reading_pages, lyrics, lyrics_pages)


def _make_blank_align_line(start: int, end: int, text: str = "",
                           translation: str = "") -> dict:
    start = max(0, int(start))
    end = max(start + 100, int(end))
    dur_cs = max(0, (end - start) // 10)
    units: list[dict] = []
    if text:
        body_chars = list(text)
        base_d, extra = divmod(dur_cs, max(1, len(body_chars)))
        for idx, ch in enumerate(body_chars):
            units.append({"base": ch, "furi": "", "dur": base_d + (1 if idx < extra else 0)})
    else:
        units.append({"base": "", "furi": "", "dur": dur_cs})
    item: dict = {
        "start": start,
        "end": end,
        "text": text,
        "plain": plain_text(text) if text else "",
        "units": units,
    }
    if translation:
        item["translation"] = translation
    return item


def delete_lines(project: dict, page_idx: int, line_indices: list[int]) -> dict:
    """无损删除指定行，同步 4 套数据表；若非主词分组被删空则自动清理该分组。"""
    stores = _page_stores(project, page_idx)
    if stores is None:
        return {"deleted": 0, "page_idx": page_idx, "removed_empty_group": ""}
    (artifact, align_pages, align_page, page_name, align_lines,
     lyrics, lyrics_pages, lyric_idx, lp, pairs,
     reading, reading_pages, read_idx, read_lines) = stores
    picked = sorted({int(i) for i in (line_indices or []) if 0 <= int(i) < len(align_lines)})
    if not picked:
        return {"deleted": 0, "page_idx": page_idx, "removed_empty_group": ""}
    picked_set = set(picked)

    kept_align: list[dict] = []
    kept_pairs: list[tuple[str, str]] = []
    kept_read: list[str] = []
    line_map: dict[int, int] = {}
    deleted_plains: set[str] = set()
    for i, item in enumerate(align_lines):
        if i in picked_set:
            key = re.sub(r"\s+", "", plain_text(str(item.get("plain") or item.get("text") or "")))
            if key:
                deleted_plains.add(key)
            continue
        line_map[i] = len(kept_align)
        kept_align.append(item)
        kept_pairs.append(_pair_at(pairs, align_lines, i))
        if reading_pages is not None and read_idx is not None:
            kept_read.append(_read_at(read_lines, align_lines, i))

    vlines = [v for v in (lp.get("verbatim") or []) if isinstance(v, dict)]
    if vlines and deleted_plains:
        lp["verbatim"] = [
            v for v in vlines
            if re.sub(r"\s+", "", str(v.get("plain") or "")) not in deleted_plains
        ]

    _commit_page_stores(
        project, artifact, align_page, kept_align,
        lyrics, lyrics_pages, lp, kept_pairs,
        reading, reading_pages, read_idx, kept_read,
    )

    removed_empty_group = ""
    if page_idx > 0 and not kept_align:
        removed_empty_group = page_name
        align_pages.pop(page_idx)
        if 0 < lyric_idx < len(lyrics_pages):
            lyrics_pages.pop(lyric_idx)
        if reading_pages is not None and read_idx is not None and 0 <= read_idx < len(reading_pages):
            reading_pages.pop(read_idx)
        if isinstance(project.get("page_style_groups"), dict):
            project["page_style_groups"].pop(page_name, None)
        _remap_page_anchors(project, page_idx, {}, removed_page=True)
        _sync_reading_and_raw(project, reading, reading_pages, lyrics, lyrics_pages)
    else:
        _remap_page_anchors(project, page_idx, line_map)

    return {"deleted": len(picked), "page_idx": page_idx,
            "removed_empty_group": removed_empty_group}


def insert_line(project: dict, page_idx: int, ref_idx: int, *,
                after: bool = True, text: str = "",
                translation: str = "") -> dict:
    """在指定行前/后插入一行，按邻近行间隙智能生成默认起止时间。"""
    stores = _page_stores(project, page_idx)
    if stores is None:
        return {"inserted_idx": -1, "page_idx": page_idx}
    (artifact, _align_pages, align_page, _page_name, align_lines,
     lyrics, lyrics_pages, _lyric_idx, lp, pairs,
     reading, reading_pages, read_idx, read_lines) = stores

    n = len(align_lines)
    if n == 0:
        insert_pos = 0
        start, end = 0, 2000
    else:
        ref = max(0, min(n - 1, int(ref_idx)))
        if after:
            insert_pos = ref + 1
            start = int(align_lines[ref].get("end", 0))
            if insert_pos < n:
                nxt_start = int(align_lines[insert_pos].get("start", start))
                end = nxt_start if nxt_start >= start + 100 else start + 2000
            else:
                end = start + 2000
        else:
            insert_pos = ref
            end = int(align_lines[ref].get("start", 0))
            if ref > 0:
                prev_end = int(align_lines[ref - 1].get("end", 0))
                if end >= prev_end + 100:
                    start = prev_end
                else:
                    start = max(0, end - 2000)
            else:
                start = max(0, end - 2000)
            if end < start + 100:
                end = start + 2000

    clean_text = str(text or "")
    clean_trans = str(translation or "")
    new_item = _make_blank_align_line(start, end, clean_text, clean_trans)

    new_align = list(align_lines)
    new_pairs = [_pair_at(pairs, align_lines, i) for i in range(n)]
    new_read = ([_read_at(read_lines, align_lines, i) for i in range(n)]
                if reading_pages is not None and read_idx is not None else [])

    new_align.insert(insert_pos, new_item)
    new_pairs.insert(insert_pos, (_format_lrc_line(start, clean_text), clean_trans))
    if reading_pages is not None and read_idx is not None:
        new_read.insert(insert_pos, clean_text)

    line_map = {i: (i + 1 if i >= insert_pos else i) for i in range(n)}
    _commit_page_stores(
        project, artifact, align_page, new_align,
        lyrics, lyrics_pages, lp, new_pairs,
        reading, reading_pages, read_idx, new_read,
    )
    _remap_page_anchors(project, page_idx, line_map)
    return {"inserted_idx": insert_pos, "page_idx": page_idx}


def duplicate_lines(project: dict, page_idx: int, line_indices: list[int]) -> dict:
    """深拷贝选中行并紧接在最后一条选中行之后插入，同步 4 套数据表。"""
    stores = _page_stores(project, page_idx)
    if stores is None:
        return {"duplicated": 0, "inserted_indices": [], "page_idx": page_idx}
    (artifact, _align_pages, align_page, _page_name, align_lines,
     lyrics, lyrics_pages, _lyric_idx, lp, pairs,
     reading, reading_pages, read_idx, read_lines) = stores

    n = len(align_lines)
    picked = sorted({int(i) for i in (line_indices or []) if 0 <= int(i) < n})
    if not picked:
        return {"duplicated": 0, "inserted_indices": [], "page_idx": page_idx}

    insert_pos = picked[-1] + 1
    new_align = list(align_lines)
    new_pairs = [_pair_at(pairs, align_lines, i) for i in range(n)]
    new_read = ([_read_at(read_lines, align_lines, i) for i in range(n)]
                if reading_pages is not None and read_idx is not None else [])

    clones_align = [copy.deepcopy(align_lines[i]) for i in picked]
    clones_pairs = [_pair_at(pairs, align_lines, i) for i in picked]
    clones_read = ([_read_at(read_lines, align_lines, i) for i in picked]
                   if reading_pages is not None and read_idx is not None else [])

    new_align[insert_pos:insert_pos] = clones_align
    new_pairs[insert_pos:insert_pos] = clones_pairs
    if reading_pages is not None and read_idx is not None:
        new_read[insert_pos:insert_pos] = clones_read

    shift = len(picked)
    line_map = {i: (i + shift if i >= insert_pos else i) for i in range(n)}
    _commit_page_stores(
        project, artifact, align_page, new_align,
        lyrics, lyrics_pages, lp, new_pairs,
        reading, reading_pages, read_idx, new_read,
    )
    _remap_page_anchors(project, page_idx, line_map)
    return {
        "duplicated": shift,
        "inserted_indices": list(range(insert_pos, insert_pos + shift)),
        "page_idx": page_idx,
    }


def merge_lines_karaoke(project: dict, page_idx: int, line_indices: list[int]) -> dict:
    """将 ≥2 行按卡拉OK方式合并为 1 行，保留各音节 k 值并在行间间隙插入静音空音。"""
    stores = _page_stores(project, page_idx)
    if stores is None:
        return {"merged": 0, "target_idx": -1, "page_idx": page_idx}
    (artifact, _align_pages, align_page, _page_name, align_lines,
     lyrics, lyrics_pages, _lyric_idx, lp, pairs,
     reading, reading_pages, read_idx, read_lines) = stores

    n = len(align_lines)
    picked = sorted({int(i) for i in (line_indices or []) if 0 <= int(i) < n})
    if len(picked) < 2:
        return {"merged": 0, "target_idx": -1, "page_idx": page_idx}

    first_idx = picked[0]
    picked_set = set(picked)

    merged_units: list[dict] = []
    merged_texts: list[str] = []
    merged_trans: list[str] = []
    merged_reads: list[str] = []
    prev_end = int(align_lines[first_idx].get("end", 0))
    actors: set[str] = set()
    trans_actors: set[str] = set()

    for pos, i in enumerate(picked):
        item = align_lines[i]
        cur_start = int(item.get("start", 0))
        cur_end = int(item.get("end", cur_start))
        if pos > 0:
            gap_cs = max(0, (cur_start - prev_end) // 10)
            if gap_cs > 0:
                merged_units.append({"base": "", "furi": "", "dur": gap_cs})
        for u in item.get("units") or []:
            merged_units.append(copy.deepcopy(u))
        prev_end = max(prev_end, cur_end)

        orig_raw, trans_raw = _pair_at(pairs, align_lines, i)
        _ts, orig_body = parse_timestamp(orig_raw)
        body = orig_body or str(item.get("plain") or item.get("text") or "").strip()
        if body:
            merged_texts.append(body)
        if trans_raw.strip():
            merged_trans.append(trans_raw.strip())
        if reading_pages is not None and read_idx is not None:
            rline = _read_at(read_lines, align_lines, i).strip()
            if rline:
                merged_reads.append(rline)
        if item.get("actor"):
            actors.add(str(item["actor"]))
        if item.get("translation_actor"):
            trans_actors.add(str(item["translation_actor"]))

    merged_start = int(align_lines[first_idx].get("start", 0))
    merged_end = max(int(align_lines[i].get("end", 0)) for i in picked)
    merged_plain = " ".join(merged_texts)
    merged_item = copy.deepcopy(align_lines[first_idx])
    merged_item["start"] = merged_start
    merged_item["end"] = max(merged_start, merged_end)
    merged_item["text"] = " ".join(merged_reads) if merged_reads else merged_plain
    merged_item["plain"] = plain_text(merged_plain)
    merged_item["units"] = merged_units
    if len(actors) == 1:
        merged_item["actor"] = next(iter(actors))
    if len(trans_actors) == 1:
        merged_item["translation_actor"] = next(iter(trans_actors))

    new_align: list[dict] = []
    new_pairs: list[tuple[str, str]] = []
    new_read: list[str] = []
    line_map: dict[int, int] = {}
    target_new_idx = -1
    for i in range(n):
        if i == first_idx:
            target_new_idx = len(new_align)
            line_map[i] = target_new_idx
            new_align.append(merged_item)
            new_pairs.append((
                _format_lrc_line(merged_start, merged_plain),
                " ".join(merged_trans),
            ))
            if reading_pages is not None and read_idx is not None:
                new_read.append(" ".join(merged_reads) if merged_reads else merged_plain)
        elif i in picked_set:
            continue
        else:
            line_map[i] = len(new_align)
            new_align.append(align_lines[i])
            new_pairs.append(_pair_at(pairs, align_lines, i))
            if reading_pages is not None and read_idx is not None:
                new_read.append(_read_at(read_lines, align_lines, i))

    _commit_page_stores(
        project, artifact, align_page, new_align,
        lyrics, lyrics_pages, lp, new_pairs,
        reading, reading_pages, read_idx, new_read,
    )
    _remap_page_anchors(project, page_idx, line_map)
    return {"merged": len(picked), "target_idx": target_new_idx, "page_idx": page_idx}


def make_times_continuous(project: dict, page_idx: int, line_indices: list[int],
                          *, mode: str = "end") -> dict:
    """使选中行的相邻时轴首尾连续（mode='end' 改结束时间，'start' 改开始时间）。"""
    stores = _page_stores(project, page_idx)
    if stores is None:
        return {"adjusted": 0, "page_idx": page_idx}
    (artifact, _align_pages, align_page, _page_name, align_lines,
     lyrics, lyrics_pages, _lyric_idx, lp, pairs,
     reading, reading_pages, read_idx, read_lines) = stores

    n = len(align_lines)
    picked = sorted({int(i) for i in (line_indices or []) if 0 <= int(i) < n})
    if len(picked) < 2:
        return {"adjusted": 0, "page_idx": page_idx}

    new_align = list(align_lines)
    new_pairs = [_pair_at(pairs, align_lines, i) for i in range(n)]
    new_read = ([_read_at(read_lines, align_lines, i) for i in range(n)]
                if reading_pages is not None and read_idx is not None else [])
    adjusted = 0

    for a, b in zip(picked, picked[1:]):
        la = new_align[a]
        lb = new_align[b]
        a_start, a_end = int(la.get("start", 0)), int(la.get("end", 0))
        b_start, b_end = int(lb.get("start", 0)), int(lb.get("end", 0))
        if mode == "start":
            if b_start != a_end:
                new_b_start = min(a_end, max(0, b_end))
                lb["start"] = new_b_start
                scale_durations(lb.get("units") or [], max(0, (b_end - new_b_start) // 10))
                orig_raw, trans_raw = new_pairs[b]
                _ts, body = parse_timestamp(orig_raw)
                new_pairs[b] = (_format_lrc_line(new_b_start, body or orig_raw), trans_raw)
                adjusted += 1
        else:
            if a_end != b_start:
                new_a_end = max(a_start, b_start)
                la["end"] = new_a_end
                scale_durations(la.get("units") or [], max(0, (new_a_end - a_start) // 10))
                adjusted += 1

    _commit_page_stores(
        project, artifact, align_page, new_align,
        lyrics, lyrics_pages, lp, new_pairs,
        reading, reading_pages, read_idx, new_read,
    )
    return {"adjusted": adjusted, "page_idx": page_idx}


def split_line_by_k_units(project: dict, page_idx: int, line_idx: int,
                          split_unit_indices: list[int], *,
                          translations: list[str] | None = None,
                          trim_boundary_blanks: bool = True) -> dict:
    """按 K 音节边界多刀分割指定行（保护 `#|` 续读汉字，精确累计 `dur*10` 时间戳）。"""
    stores = _page_stores(project, page_idx)
    if stores is None:
        return {"created": 0, "inserted_indices": [], "page_idx": page_idx}
    (artifact, _align_pages, align_page, _page_name, align_lines,
     lyrics, lyrics_pages, _lyric_idx, lp, pairs,
     reading, reading_pages, read_idx, read_lines) = stores

    n = len(align_lines)
    if not (0 <= line_idx < n):
        return {"created": 0, "inserted_indices": [], "page_idx": page_idx}

    src_item = align_lines[line_idx]
    units = list(src_item.get("units") or [])
    groups = k_unit_groups(units)
    valid_group_starts = {g["start_idx"] for g in groups[1:]}
    cuts = sorted({int(c) for c in (split_unit_indices or []) if int(c) in valid_group_starts})
    if not cuts or not units:
        return {"created": 0, "inserted_indices": [], "page_idx": page_idx}

    # 按切点切成多段 [lo, hi)
    boundaries = [0] + cuts + [len(units)]
    line_start = int(src_item.get("start", 0))
    orig_raw, orig_trans = _pair_at(pairs, align_lines, line_idx)
    cum_cs = [0]
    for u in units:
        cum_cs.append(cum_cs[-1] + max(0, int(u.get("dur", 0))))

    new_seg_align: list[dict] = []
    new_seg_pairs: list[tuple[str, str]] = []
    new_seg_read: list[str] = []

    for seg_i in range(len(boundaries) - 1):
        lo, hi = boundaries[seg_i], boundaries[seg_i + 1]
        if trim_boundary_blanks:
            while lo < hi and _is_blank_unit(units[lo]):
                lo += 1
            while hi > lo and _is_blank_unit(units[hi - 1]):
                hi -= 1
        if lo >= hi:
            continue
        seg_units = [copy.deepcopy(u) for u in units[lo:hi]]
        seg_start = line_start + cum_cs[lo] * 10
        seg_end = line_start + cum_cs[hi] * 10
        if seg_end < seg_start:
            seg_end = seg_start
        seg_annotated = units_to_annotated_text(seg_units)
        seg_plain = plain_text(seg_annotated)
        if translations is not None and seg_i < len(translations):
            seg_trans = str(translations[seg_i] or "")
        else:
            seg_trans = orig_trans if seg_i == 0 else ""

        seg_item = copy.deepcopy(src_item)
        seg_item["start"] = seg_start
        seg_item["end"] = seg_end
        seg_item["units"] = seg_units
        seg_item["text"] = seg_annotated
        seg_item["plain"] = seg_plain
        if seg_trans:
            seg_item["translation"] = seg_trans
        else:
            seg_item.pop("translation", None)
        new_seg_align.append(seg_item)
        new_seg_pairs.append((_format_lrc_line(seg_start, seg_plain), seg_trans))
        new_seg_read.append(seg_annotated)

    if len(new_seg_align) < 2:
        return {"created": 0, "inserted_indices": [], "page_idx": page_idx}

    new_align = list(align_lines)
    new_pairs = [_pair_at(pairs, align_lines, i) for i in range(n)]
    new_read = ([_read_at(read_lines, align_lines, i) for i in range(n)]
                if reading_pages is not None and read_idx is not None else [])

    new_align[line_idx:line_idx + 1] = new_seg_align
    new_pairs[line_idx:line_idx + 1] = new_seg_pairs
    if reading_pages is not None and read_idx is not None:
        new_read[line_idx:line_idx + 1] = new_seg_read

    delta = len(new_seg_align) - 1
    line_map = {i: (i + delta if i > line_idx else i) for i in range(n)}
    _commit_page_stores(
        project, artifact, align_page, new_align,
        lyrics, lyrics_pages, lp, new_pairs,
        reading, reading_pages, read_idx, new_read,
    )
    _remap_page_anchors(project, page_idx, line_map)
    return {
        "created": len(new_seg_align),
        "inserted_indices": list(range(line_idx, line_idx + len(new_seg_align))),
        "page_idx": page_idx,
    }
