"""演唱者配色库：本地 data/singers.json + 新建工程自动匹配。"""
from __future__ import annotations

import difflib
import json
import re
import unicodedata
from pathlib import Path

from . import storage

SINGERS_PATH = storage.DATA / "singers.json"

DEFAULT_SINGERS = [
    {
        "name": "天音かなた",
        "aliases": ["天音彼方", "天音", "かなた", "Kanata"],
        "primary": "&H00E57C36&",
        "secondary": "&H000000FF&",
        "outline": "&H00000000&",
        "shadow": "&H80000000&",
    },
    {
        "name": "星街すいせい",
        "aliases": ["星街彗星", "すいせい", "Suisei"],
        "primary": "&H00ECAC7B&",
        "secondary": "&H000000FF&",
        "outline": "&H00000000&",
        "shadow": "&H80000000&",
    },
    {
        "name": "AZKi",
        "aliases": ["アズキ"],
        "primary": "&H008936FA&",
        "secondary": "&H000000FF&",
        "outline": "&H00000000&",
        "shadow": "&H80000000&",
    },
    {
        "name": "ときのそら",
        "aliases": ["时乃空", "そら", "Sora"],
        "primary": "&H00FB692A&",
        "secondary": "&H000000FF&",
        "outline": "&H00000000&",
        "shadow": "&H80000000&",
    },
]

_PUNCT_RE = re.compile(r"[\s\-_·・/\\().,，。!！?？:：;；\[\]【】『』「」]+")
_COLOR_TABLE_CALL_RE = re.compile(r'remember\("color_table"\s*,\s*\{')
_COLOR_KV_RE = re.compile(
    r'(?:\[\s*"((?:\\.|[^"\\])+)"\s*\]|([^,={}"\s]+))\s*=\s*"([^"]*)"'
)
_ASS_HEX_RE = re.compile(r"H([0-9A-Fa-f]{6,8})", re.IGNORECASE)

def _normalize_ass_color(value: str) -> str:
    """将 ASS color_table 里的颜色规范为 &HAABBGGRR&，兼容多余 &、小写与 6/7/8 位 hex。"""
    match = _ASS_HEX_RE.search(str(value or ""))
    if not match:
        return "&H00FFFFFF&"
    digits = match.group(1).upper()
    return f"&H{digits.zfill(8)}&"


def _normalize(text: str) -> str:
    text = unicodedata.normalize("NFKC", str(text or "")).lower()
    return _PUNCT_RE.sub("", text)



_KNOWN_ALIASES_CACHE: dict[str, list[str]] | None = None
_ALIAS_FILE = "singer_aliases.json"


def _known_singer_aliases() -> dict[str, list[str]]:
    """本机演唱者别名表：数据目录下的 singer_aliases.json，仅本地使用。"""
    global _KNOWN_ALIASES_CACHE
    if _KNOWN_ALIASES_CACHE is not None:
        return _KNOWN_ALIASES_CACHE
    out: dict[str, list[str]] = {}
    try:
        raw = json.loads(
            (storage.DATA / _ALIAS_FILE).read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            for name, values in raw.items():
                key = str(name or "").strip()
                if not key:
                    continue
                if isinstance(values, str):
                    values = re.split(r"[,，、;；\s]+", values)
                if not isinstance(values, list):
                    continue
                cleaned = [str(v).strip() for v in values if str(v).strip()]
                if cleaned:
                    out[key] = cleaned
    except (OSError, ValueError):
        pass
    _KNOWN_ALIASES_CACHE = out
    return out


def _record(raw: dict) -> dict:
    aliases = raw.get("aliases") or []
    if isinstance(aliases, str):
        aliases = re.split(r"[,，、;；\s]+", aliases)
    aliases = [str(a).strip() for a in aliases if str(a).strip()]
    return {
        "name": str(raw.get("name") or "").strip(),
        "aliases": aliases,
        "primary": str(raw.get("primary") or "&H00FFFFFF&"),
        "secondary": str(raw.get("secondary") or "&H000000FF&"),
        "outline": str(raw.get("outline") or "&H00000000&"),
        "shadow": str(raw.get("shadow") or "&H80000000&"),
    }


def _load_raw() -> list[dict]:
    try:
        data = json.loads(SINGERS_PATH.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            data = data.get("singers")
        if isinstance(data, list):
            return [_record(x) for x in data if isinstance(x, dict)]
    except (OSError, ValueError):
        pass
    defaults = [_record(x) for x in DEFAULT_SINGERS]
    builtin = Path(__file__).resolve().parent.parent / "resources" / "template_k1k2.ass"
    if not builtin.is_file():
        builtin = storage.program_dir() / "resources" / "template_k1k2.ass"
    if builtin.is_file():
        merged, _ = merge_from_ass(builtin, defaults, update_existing=False)
        return merged
    return defaults


def load() -> list[dict]:
    return _load_raw()


def save(records: list[dict]) -> None:
    SINGERS_PATH.parent.mkdir(parents=True, exist_ok=True)
    payload = {"singers": [_record(x) for x in records]}
    SINGERS_PATH.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def palette(record: dict) -> dict:
    return {
        "singer": record.get("name") or "",
        "primary": record.get("primary") or "&H00FFFFFF&",
        "secondary": record.get("secondary") or "&H000000FF&",
        "outline": record.get("outline") or "&H00000000&",
        "shadow": record.get("shadow") or "&H80000000&",
    }


def find(name: str) -> dict | None:
    text = _normalize(name)
    if not text:
        return None
    for record in load():
        if _normalize(record.get("name")) == text:
            return record
    return None


def record_from_theme(theme: dict) -> dict:
    name = str(theme.get("singer") or "未命名")
    existing = find(name)
    if existing:
        out = dict(existing)
        for key in ("primary", "secondary", "outline", "shadow"):
            if theme.get(key):
                out[key] = str(theme[key])
        return out
    return {
        "name": name,
        "aliases": [],
        "primary": str(theme.get("primary") or "&H00FFFFFF&"),
        "secondary": str(theme.get("secondary") or "&H000000FF&"),
        "outline": str(theme.get("outline") or "&H00000000&"),
        "shadow": str(theme.get("shadow") or "&H80000000&"),
    }


def project_singers(project: dict | None) -> list[dict]:
    if not project:
        return []
    raw = project.get("singers")
    if isinstance(raw, list):
        return [_record(x) for x in raw if isinstance(x, dict)]
    theme = project.get("theme") or {}
    if theme.get("singer"):
        return [record_from_theme(theme)]
    return []


def save_project_singers(project: dict, records: list[dict]) -> None:
    project["singers"] = [_record(x) for x in records]


def default_actor(project: dict | None) -> str:
    """工程只有一个演唱者时，整曲默认都用这个人。"""
    records = project_singers(project)
    if len(records) == 1:
        return str(records[0].get("name") or "").strip()
    return ""


def _actor_set(value: str) -> set[str]:
    return {part.strip() for part in str(value or "").split(";")
            if part.strip()}


def normalize_line_actors(line: dict, default: str = "") -> None:
    """单人行 → 行级 actor；多人行 → 行级留空，逐音写 actor。"""
    units = line.get("units") or []
    if not units:
        return
    line_actor = str(line.get("actor") or line.get("singer") or "").strip()
    effective: list[str] = []
    for unit in units:
        actor = str(unit.get("actor") or line_actor or default or "").strip()
        effective.append(actor)
    all_names: set[str] = set()
    for actor in effective:
        all_names |= _actor_set(actor)
    if not all_names:
        return
    if len(all_names) == 1 and all(effective):
        name = next(iter(all_names))
        line["actor"] = name
        line.pop("singer", None)
        for unit in units:
            unit.pop("actor", None)
        return
    # 多演唱者行：行级 actor 必须留空，所有人写进逐音数据。
    line.pop("actor", None)
    line.pop("singer", None)
    for unit, actor in zip(units, effective):
        if actor:
            unit["actor"] = actor
        else:
            unit.pop("actor", None)


def normalize_pages(pages: list[dict], default: str = "") -> None:
    for page in pages or []:
        for line in page.get("lines") or []:
            normalize_line_actors(line, default)


def ensure_project_actors(project: dict) -> bool:
    """打开工程时落实单人行/多人行的 actor 规则；返回是否有改动。"""
    import copy

    default = default_actor(project)
    changed = False
    for key in ("align", "autoalign"):
        artifact = (project.get("artifacts") or {}).get(key) or {}
        pages = artifact.get("pages") or []
        if not pages:
            continue
        before = copy.deepcopy(pages)
        normalize_pages(pages, default)
        if pages != before:
            changed = True
    return changed


def match(texts: list[str]) -> dict | None:
    """在标题/歌手/文件名里模糊匹配名称或别名；返回最佳记录。"""
    blob = _normalize(" ".join(str(x or "") for x in texts))
    if not blob:
        return None
    best = None
    best_score = 0.0
    for record in load():
        terms = [record.get("name") or ""] + list(record.get("aliases") or [])
        for term in terms:
            norm = _normalize(term)
            if len(norm) < 2:
                continue
            if norm in blob:
                score = 1000.0 + len(norm) * 10
            else:
                ratio = difflib.SequenceMatcher(None, norm, blob).ratio()
                if ratio < 0.58:
                    continue
                score = ratio * 100 + len(norm)
            if score > best_score:
                best_score = score
                best = record
    return best


def _extract_color_table_body(text: str) -> str:
    match = _COLOR_TABLE_CALL_RE.search(text)
    if not match:
        return ""
    start = match.end()
    depth, i = 1, start
    while i < len(text):
        ch = text[i]
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return text[start:i]
        i += 1
    return ""


def _dedupe_aliases(name: str, aliases: list[str]) -> list[str]:
    seen = {_normalize(name)}
    out: list[str] = []
    for alias in aliases:
        clean = str(alias or "").strip()
        norm = _normalize(clean)
        if not clean or not norm or norm in seen:
            continue
        seen.add(norm)
        out.append(clean)
    return out


def parse_color_table_from_ass(path: str | Path) -> list[dict]:
    """解析 ASS 模板 color_table 里的全部演唱者与代表色。"""
    p = Path(path)
    if not p.is_file():
        return []
    try:
        text = p.read_text(encoding="utf-8-sig", errors="replace")
    except OSError:
        return []
    body = _extract_color_table_body(text)
    if not body:
        return []
    entries: list[dict] = []
    seen_names: set[str] = set()
    for match in _COLOR_KV_RE.finditer(body):
        raw_name = (match.group(1) or match.group(2) or "").strip()
        if match.group(1):
            raw_name = raw_name.replace('\\"', '"').replace("\\\\", "\\")
        raw_color = match.group(3) or ""
        norm = _normalize(raw_name)
        if not raw_name or not norm or norm in seen_names:
            continue
        seen_names.add(norm)
        aliases = _dedupe_aliases(
            raw_name, list(_known_singer_aliases().get(raw_name, ())),
        )
        entries.append(_record({
            "name": raw_name,
            "aliases": aliases,
            "primary": _normalize_ass_color(raw_color),
        }))
    return entries


def merge_from_ass(
    path: str | Path,
    existing: list[dict] | None = None,
    *,
    update_existing: bool = False,
) -> tuple[list[dict], dict]:
    """将 ASS 模板 color_table 合并到给定演唱者列表，不修改原列表；返回合并结果与统计。"""
    base = [_record(x) for x in (existing if existing is not None else load())]
    entries = parse_color_table_from_ass(path)
    if not entries:
        return base, {"total": 0, "added": 0, "updated": 0, "skipped": 0}

    lookup: dict[str, int] = {}

    def _register(rec: dict, idx: int) -> None:
        for term in [rec.get("name") or "", *(rec.get("aliases") or [])]:
            norm = _normalize(term)
            if norm and norm not in lookup:
                lookup[norm] = idx

    for idx, rec in enumerate(base):
        _register(rec, idx)

    added = updated = skipped = 0
    for entry in entries:
        terms = [entry["name"], *entry.get("aliases", [])]
        hit_idx = next(
            (lookup[_normalize(t)] for t in terms if _normalize(t) in lookup),
            None,
        )
        if hit_idx is not None:
            rec = base[hit_idx]
            candidate_aliases = [entry["name"], *entry.get("aliases", [])]
            rec["aliases"] = _dedupe_aliases(
                rec["name"], [*(rec.get("aliases") or []), *candidate_aliases],
            )
            _register(rec, hit_idx)
            if update_existing:
                rec["primary"] = entry["primary"]
                updated += 1
            else:
                skipped += 1
            continue
        new_idx = len(base)
        rec = _record(entry)
        base.append(rec)
        _register(rec, new_idx)
        added += 1

    return base, {
        "total": len(entries),
        "added": added,
        "updated": updated,
        "skipped": skipped,
    }


def import_from_ass(
    path: str | Path,
    *,
    update_existing: bool = False,
) -> tuple[list[dict], dict]:
    """解析 ASS 模板并合并保存到 data/singers.json。"""
    merged, stats = merge_from_ass(path, load(), update_existing=update_existing)
    if stats["total"] > 0:
        save(merged)
    return merged, stats


# ------------------------------------------------------------------ 手动批量导入 & AI 整理提示词
AI_IMPORT_PROMPT = """请将我提供的歌手/角色资料整理为标准 JSON 数组，直接输出纯 JSON 代码块（不要额外解释）：
格式要求如下：
```json
[
  {
    "name": "歌手主名（优先使用原名/日文原名）",
    "aliases": ["中文译名", "常见简称", "英文名"],
    "primary": "#RRGGBB"
  }
]
```
字段说明：
1. `name`（必填）：歌手标准名。
2. `aliases`（可选）：别名数组，用于歌词与工程自动匹配；若无别名请填 `[]`。
3. `primary`（可选）：代表色，优先填 `#RRGGBB` 十六进制颜色（也可填 ASS `&H00BBGGRR&`）；未知时填 `#FFFFFF`。"""

_HTML_HEX_RE = re.compile(r"^#?([0-9A-Fa-f]{6})$")
_HTML_HASH_HEX_RE = re.compile(r"^#([0-9A-Fa-f]{6})$")
_STRICT_ASS_HEX_RE = re.compile(r"^&?H([0-9A-Fa-f]{6,8})&*$")
_CODE_FENCE_RE = re.compile(r"^\s*```(?:json|JSON)?\s*\n?|\n?\s*```\s*$")


def _normalize_color_input(value: str) -> str:
    raw = str(value or "").strip()
    if not raw:
        return "&H00FFFFFF&"
    m_html = _HTML_HEX_RE.match(raw)
    if m_html:
        hx = m_html.group(1).upper()
        rr, gg, bb = hx[0:2], hx[2:4], hx[4:6]
        return f"&H00{bb}{gg}{rr}&"
    if _STRICT_ASS_HEX_RE.match(raw):
        return _normalize_ass_color(raw)
    return "&H00FFFFFF&"


def parse_manual_import(text: str) -> tuple[list[dict], list[str]]:
    """解析手动粘贴的歌手数据（支持 JSON 数组/对象 或 逐行 `名字 | 别名1, 别名2 | #RRGGBB`）。"""
    raw = _CODE_FENCE_RE.sub("", str(text or "").strip()).strip()
    if not raw:
        return [], []

    records: list[dict] = []
    warnings: list[str] = []

    if raw[0] in ("[", "{"):
        try:
            parsed = json.loads(raw)
        except ValueError as exc:
            return [], [f"JSON 解析失败：{exc}"]
        if isinstance(parsed, dict):
            if isinstance(parsed.get("singers"), list):
                items = parsed["singers"]
            else:
                items = [parsed]
        elif isinstance(parsed, list):
            items = parsed
        else:
            return [], ["JSON 顶层必须是数组或对象"]
        for idx, item in enumerate(items, 1):
            if not isinstance(item, dict):
                warnings.append(f"第 {idx} 项不是对象，已跳过")
                continue
            rec = _record(item)
            if not rec["name"]:
                warnings.append(f"第 {idx} 项缺少 name 字段，已跳过")
                continue
            rec["primary"] = _normalize_color_input(item.get("primary") or rec["primary"])
            for ckey in ("secondary", "outline", "shadow"):
                if item.get(ckey):
                    rec[ckey] = _normalize_color_input(item.get(ckey))
            rec["aliases"] = _dedupe_aliases(rec["name"], rec["aliases"])
            records.append(rec)
        return records, warnings

    for lineno, line in enumerate(raw.splitlines(), 1):
        s = line.strip()
        if not s or s.startswith("#") or s.startswith("//"):
            continue
        parts = [p.strip() for p in s.split("|")]
        name = parts[0] if parts else ""
        if not name:
            warnings.append(f"第 {lineno} 行缺少歌手名，已跳过")
            continue
        aliases_raw = ""
        color_raw = ""
        if len(parts) == 2:
            p1 = parts[1]
            if _HTML_HASH_HEX_RE.match(p1) or _STRICT_ASS_HEX_RE.match(p1):
                color_raw = p1
            else:
                aliases_raw = p1
        elif len(parts) >= 3:
            aliases_raw = parts[1]
            color_raw = parts[2]
        rec = _record({
            "name": name,
            "aliases": aliases_raw,
            "primary": _normalize_color_input(color_raw),
        })
        rec["aliases"] = _dedupe_aliases(rec["name"], rec["aliases"])
        records.append(rec)
    return records, warnings


def merge_records(records: list[dict], mode: str = "merge") -> tuple[int, int]:
    """将解析出的歌手列表合并保存到全局 singers.json，返回 (added, updated)。"""
    cleaned = []
    for r in records:
        if not str(r.get("name") or "").strip():
            continue
        rec = _record(r)
        rec["primary"] = _normalize_color_input(rec.get("primary"))
        cleaned.append(rec)
    if mode == "replace":
        deduped: list[dict] = []
        seen: set[str] = set()
        for rec in cleaned:
            key = _normalize(rec["name"])
            if not key or key in seen:
                continue
            seen.add(key)
            deduped.append(rec)
        save(deduped)
        return len(deduped), 0

    current = load()
    by_norm: dict[str, int] = {}
    for idx, rec in enumerate(current):
        k = _normalize(rec.get("name") or "")
        if k and k not in by_norm:
            by_norm[k] = idx

    added = updated = 0
    for rec in cleaned:
        k = _normalize(rec["name"])
        if not k:
            continue
        if k in by_norm:
            if mode == "add_only":
                continue
            target = current[by_norm[k]]
            target["primary"] = rec["primary"]
            target["aliases"] = _dedupe_aliases(
                target["name"], [*(target.get("aliases") or []), *(rec.get("aliases") or [])]
            )
            updated += 1
        else:
            by_norm[k] = len(current)
            current.append(rec)
            added += 1

    if added or updated:
        save(current)
    return added, updated
