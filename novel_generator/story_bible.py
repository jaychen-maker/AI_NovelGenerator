# novel_generator/story_bible.py
# -*- coding: utf-8 -*-
"""
story_bible：长篇一致性设定库（P0）

目录结构（位于小说输出目录 filepath 下，属于运行时产物）：
    story_bible/
        world.json          世界观规则 / 地理 / 势力 / 时间线 / 禁忌
        characters.json     人物档案（状态、物品、能力、事件）
        relations.json      人物关系边（有向 + 变更历史）
        threads.json        伏笔 / 因果链 / 承诺
        chapter_plan.json   每章出场人物、地点、时间锚与伏笔安排
        deltas/
            chapter_001.json  按章追加的增量账本（只追加，不覆盖）

设计约束：
- 纯标准库实现，不调用 LLM、不访问网络，可离线迁移与校验；
- 老文件 Novel_architecture.txt / character_state.txt / Novel_directory.txt 只读；
- 所有写入采用“临时文件 + os.replace”，避免留下半截 JSON；
- story_bible 已存在时默认不覆盖，保护正在写作的项目。

命令行（离线迁移 / 校验 / 投影）：
    python novel_generator/story_bible.py --filepath <小说输出目录>
    python novel_generator/story_bible.py --filepath <目录> --validate-only
    python novel_generator/story_bible.py --filepath <目录> --project 10
    python novel_generator/story_bible.py --filepath <目录> --append-delta delta.json
"""

from __future__ import annotations

import argparse
import copy
import json
import os
import re
import sys
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

SCHEMA_VERSION = 1
BIBLE_DIRNAME = "story_bible"
DELTAS_DIRNAME = "deltas"

_BIBLE_FILES = {
    "world": "world.json",
    "characters": "characters.json",
    "relations": "relations.json",
    "threads": "threads.json",
    "chapter_plan": "chapter_plan.json",
}

CHARACTER_STATUSES = ("alive", "dead", "missing", "unknown")
THREAD_STATUSES = ("open", "advanced", "paid", "abandoned")
THREAD_KINDS = ("foreshadow", "causal", "promise")
RELATION_TYPES = ("盟友", "敌对", "亲属", "师徒", "恋人", "债主", "上下级", "未知")
WORLD_RULE_TYPES = ("法则", "地理", "势力", "时间", "禁忌", "设定")
WORLD_RULE_STATUSES = ("canon", "proposed", "rejected")


# ---------------------------------------------------------------------------
# 基础工具：路径、读写、ID
# ---------------------------------------------------------------------------

def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def bible_paths(filepath: str) -> Dict[str, str]:
    root = os.path.join(filepath, BIBLE_DIRNAME)
    paths = {"root": root, "deltas": os.path.join(root, DELTAS_DIRNAME)}
    for key, filename in _BIBLE_FILES.items():
        paths[key] = os.path.join(root, filename)
    return paths


def bible_exists(filepath: str) -> bool:
    return os.path.exists(os.path.join(filepath, BIBLE_DIRNAME, _BIBLE_FILES["world"]))


def _read_text(path: str) -> str:
    try:
        with open(path, "r", encoding="utf-8") as f:
            return f.read()
    except (FileNotFoundError, OSError):
        return ""


def _load_json(path: str, default: Any) -> Any:
    if not os.path.exists(path):
        return copy.deepcopy(default)
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, json.JSONDecodeError) as e:
        print(f"[story_bible] 读取 {path} 失败，使用空结构：{e}", file=sys.stderr)
        return copy.deepcopy(default)


def _atomic_write_json(path: str, data: Any) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp_path = f"{path}.tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.write("\n")
    os.replace(tmp_path, path)


def _empty_world(source: str = "") -> Dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "updated_at": None,
        "source": source,
        "rules": [],
        "geography": [],
        "factions": [],
        "timeline": [],
        "taboos": [],
    }


def _empty_characters(source: str = "") -> Dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "updated_at": None,
        "source": source,
        "characters": [],
    }


def _empty_relations(source: str = "") -> Dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "updated_at": None,
        "source": source,
        "relations": [],
    }


def _empty_threads(source: str = "") -> Dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "updated_at": None,
        "source": source,
        "threads": [],
    }


def _empty_chapter_plan(source: str = "") -> Dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "updated_at": None,
        "source": source,
        "chapters": {},
    }


def load_bible(filepath: str) -> Dict[str, Any]:
    """读取五个 JSON；缺失的文件返回空结构，便于校验与投影容错。"""
    paths = bible_paths(filepath)
    return {
        "world": _load_json(paths["world"], _empty_world()),
        "characters": _load_json(paths["characters"], _empty_characters()),
        "relations": _load_json(paths["relations"], _empty_relations()),
        "threads": _load_json(paths["threads"], _empty_threads()),
        "chapter_plan": _load_json(paths["chapter_plan"], _empty_chapter_plan()),
    }


def save_bible(filepath: str, bible: Dict[str, Any]) -> None:
    """写入五个 JSON；统一刷新 updated_at，并保证目录存在。"""
    paths = bible_paths(filepath)
    os.makedirs(paths["root"], exist_ok=True)
    now = _now()
    for key, filename in _BIBLE_FILES.items():
        doc = copy.deepcopy(bible.get(key) or {})
        doc["schema_version"] = SCHEMA_VERSION
        doc["updated_at"] = now
        _atomic_write_json(os.path.join(paths["root"], filename), doc)


# ---------------------------------------------------------------------------
# 文本解析工具
# ---------------------------------------------------------------------------

_SECTION_HEADER_RE = re.compile(r"^#===\s*\d+\)\s*(.*?)\s*===\s*$")
_KV_RE = re.compile(r"^(.*?)[：:](.*)$")
_TREE_CHARS = set("│├└─┌┐┘┤┬┴┼-+|` \t")
_META_HINTS = ("仅给出", "不要解释", "要求：", "要求:", "示例", "例：", "例:", "......")
_SECTION_ALIASES = {
    "物品": "items",
    "能力": "abilities",
    "状态": "status",
    "主要角色间关系网": "relations",
    "关系网": "relations",
    "触发或加深的事件": "events",
    "事件": "events",
}


def _strip_tree(line: str) -> str:
    s = line.strip()
    i = 0
    while i < len(s) and s[i] in _TREE_CHARS:
        i += 1
    return s[i:].strip()


def _is_entry_line(raw: str) -> bool:
    s = raw.lstrip()
    return ("│" in raw) or s.startswith(("├", "└"))


def _clean_name(name: str) -> str:
    s = (name or "").strip()
    s = re.sub(r"^[\-\*\d]+[\.、\)]\s*", "", s).strip()
    s = re.sub(r"^[（(].*?[）)]\s*", "", s).strip()
    return s


def _split_kv(text: str) -> Tuple[str, str]:
    m = _KV_RE.match((text or "").strip())
    if not m:
        return "", (text or "").strip()
    return _clean_name(m.group(1)), m.group(2).strip()


def _is_meta(text: str) -> bool:
    return any(hint in text for hint in _META_HINTS)


def _short_name(text: str, limit: int = 24) -> str:
    s = re.split(r"[：:，,。；;（(]", text, maxsplit=1)[0].strip()
    s = re.sub(r"^[\-\d\.、\)\s]+", "", s)
    return (s or text)[:limit]


_ENTITY_VERBS = ("位于", "坐落", "地处", "处于", "控制", "掌控", "把持", "垄断", "争夺", "由", "与", "和")


def _entity_name(text: str, limit: int = 16) -> str:
    """从“空间结构：柳溪镇位于北境……”这类条目里取一个短名字（迁移用的粗提取）。"""
    body = text
    m = re.match(r"^[^：:]{1,12}[：:](.*)$", text)
    if m:
        body = m.group(1).strip()
    body = re.split(r"[，,。；;（(]", body, maxsplit=1)[0].strip()
    for verb in _ENTITY_VERBS:
        if verb in body:
            candidate = body.split(verb, maxsplit=1)[0].strip()
            if len(candidate) >= 2:
                body = candidate
                break
    return (body or _short_name(text))[:limit]


def _normalize_section(name: str) -> str:
    if "世界观" in name:
        return "world"
    if "角色" in name:
        return "characters"
    if ("情节" in name) or ("三幕" in name) or ("架构" in name and "章" not in name):
        return "plot"
    if "核心种子" in name:
        return "seed"
    if "设定" in name:
        return "meta"
    return "other"


def split_architecture_sections(text: str) -> Dict[str, List[str]]:
    """按 `#=== n) 标题 ===` 切分 Novel_architecture.txt；找不到时返回空 dict。"""
    sections: Dict[str, List[str]] = {}
    current: Optional[str] = None
    buffer: List[str] = []
    for line in (text or "").splitlines():
        m = _SECTION_HEADER_RE.match(line.strip())
        if m:
            if current is not None:
                sections.setdefault(current, []).extend(buffer)
            current = _normalize_section(m.group(1))
            buffer = []
            continue
        if current is not None:
            buffer.append(line)
    if current is not None:
        sections.setdefault(current, []).extend(buffer)
    return sections


# ---------------------------------------------------------------------------
# Novel_architecture.txt -> world / threads
# ---------------------------------------------------------------------------

def _classify_world_line(heading: str, text: str) -> str:
    blob = f"{heading} {text}"
    if any(k in blob for k in ("禁忌", "禁止", "不可", "忌讳", "违者", "代价")):
        return "taboos"
    if any(k in blob for k in ("时间轴", "历史", "年表", "纪年", "纪元", "时间线", "年前")):
        return "timeline"
    if any(k in blob for k in ("势力", "组织", "宗门", "家族", "阶层", "权力", "派系", "王国", "帝国", "联盟", "门派")):
        return "factions"
    if any(k in blob for k in ("地理", "地形", "空间", "城市", "城镇", "村庄", "山脉", "河流", "气候", "建筑", "地域", "大陆", "海洋", "镇", "城")):
        return "geography"
    return "rules"


def _world_rule_type(text: str) -> str:
    if "时间" in text:
        return "时间"
    if any(k in text for k in ("法则", "规则", "物理", "魔法", "体系", "能量", "科技", "机制", "漏洞")):
        return "法则"
    return "设定"


def parse_world_section(lines: List[str], source: str = "Novel_architecture.txt#world") -> Dict[str, Any]:
    world = _empty_world(source)
    heading = ""
    counters = {"rules": 0, "geography": 0, "factions": 0, "timeline": 0, "taboos": 0}
    seen = {key: set() for key in counters}

    for raw in lines or []:
        if not raw.strip():
            continue
        is_bullet = raw.lstrip().startswith(("-", "•", "·", "*"))
        text = _strip_tree(raw)
        if not text or text.startswith("#===") or _is_meta(text):
            continue
        if (not is_bullet) and text.endswith(("：", ":")) and len(text) <= 30:
            heading = text.rstrip("：:")
            continue
        if len(text) < 4:
            continue

        category = _classify_world_line(heading, text)
        key_text = text.strip()
        if key_text in seen[category]:
            continue
        seen[category].add(key_text)
        counters[category] += 1

        if category == "rules":
            world["rules"].append({
                "id": f"W-R{counters[category]:03d}",
                "type": _world_rule_type(text),
                "statement": text,
                "scope": "global",
                "immutable": False,
                "since_chapter": None,
                "source_chapter": None,
                "status": "canon",
                "tags": [heading] if heading else [],
                "evidence": heading,
            })
        elif category == "geography":
            world["geography"].append({
                "id": f"W-G{counters[category]:03d}",
                "name": _entity_name(text),
                "description": text,
                "distance_days": {},
                "source_chapter": None,
            })
        elif category == "factions":
            world["factions"].append({
                "id": f"W-F{counters[category]:03d}",
                "name": _entity_name(text),
                "description": text,
                "goal": "",
                "source_chapter": None,
            })
        elif category == "timeline":
            world["timeline"].append({
                "id": f"W-T{counters[category]:03d}",
                "story_day": None,
                "event": text,
                "chapter": None,
            })
        else:  # taboos
            world["taboos"].append({
                "id": f"W-X{counters[category]:03d}",
                "statement": text,
                "consequence": "",
                "source_chapter": None,
            })
    return world


def parse_plot_threads(lines: List[str], source: str = "Novel_architecture.txt#plot") -> Dict[str, Any]:
    doc = _empty_threads(source)
    act = ""
    seen = set()
    count = 0
    keywords = ("伏笔", "回收", "埋设", "悬念", "线索")

    for raw in lines or []:
        text = _strip_tree(raw)
        if not text or _is_meta(text):
            continue
        if any(k in text for k in ("第一幕", "第二幕", "第三幕")) and len(text) <= 30:
            act = text
            continue
        if not any(k in text for k in keywords):
            continue
        if text in seen:
            continue
        seen.add(text)
        count += 1
        if count > 80:
            break
        title = ""
        inline = re.search(r"[（(]伏笔[：:]\s*([^）)]+)[）)]", text)
        if inline:
            title = inline.group(1).strip()
        else:
            recovery = re.match(r"^伏笔回收[：:]\s*(.*)$", text)
            if recovery:
                title = recovery.group(1).strip()
            else:
                title = re.split(r"[：:（(]", text, maxsplit=1)[0].strip()
        title = title[:40].rstrip("。；; ") or text[:40]
        doc["threads"].append({
            "id": f"T-{count:03d}",
            "kind": "foreshadow",
            "title": title,
            "detail": text,
            "act": act,
            "setup_chapter": None,
            "due": [None, None],
            "status": "open",
            "payoff_chapter": None,
            "depends_on": [],
            "owner": None,
            "source_chapter": None,
            "source": "Novel_architecture.txt",
        })
    return doc


# ---------------------------------------------------------------------------
# character_state.txt -> characters / relations
# ---------------------------------------------------------------------------

def _infer_status(body_text: str) -> str:
    if any(k in body_text for k in ("死亡", "已死", "身亡", "阵亡", "尸体")):
        return "dead"
    if any(k in body_text for k in ("失踪", "下落不明", "不知所踪")):
        return "missing"
    return "unknown"


def _infer_relation_type(text: str) -> str:
    if any(k in text for k in ("敌", "仇", "对立", "背叛", "追杀", "威胁", "结怨")):
        return "敌对"
    if any(k in text for k in ("师", "徒", "授业", "弟子")):
        return "师徒"
    if any(k in text for k in ("父", "母", "子", "女", "兄", "弟", "姐", "妹", "妻", "夫", "血缘", "家族")):
        return "亲属"
    if any(k in text for k in ("恋", "爱", "婚")):
        return "恋人"
    if any(k in text for k in ("债", "欠", "契约", "交易")):
        return "债主"
    if any(k in text for k in ("盟友", "合作", "同盟", "朋友", "同伴", "伙伴", "信任")):
        return "盟友"
    return "未知"


_POLARITY = {
    "敌对": -0.8,
    "亲属": 0.6,
    "盟友": 0.7,
    "恋人": 0.9,
    "师徒": 0.5,
    "债主": -0.1,
    "上下级": 0.2,
    "未知": 0.0,
}


def parse_character_state(
    text: str,
    source: str = "character_state.txt",
) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """解析 LLM 维护的树状 character_state.txt，输出人物档案与关系边。"""
    characters: List[Dict[str, Any]] = []
    relation_entries: List[Tuple[Dict[str, Any], str, str]] = []
    by_name: Dict[str, Dict[str, Any]] = {}
    used_ids = set()

    def new_char_id() -> str:
        n = 1
        while f"C-{n:03d}" in used_ids:
            n += 1
        used_ids.add(f"C-{n:03d}")
        return f"C-{n:03d}"

    def new_char(name: str, description: str = "", origin: str = source) -> Dict[str, Any]:
        return {
            "id": new_char_id(),
            "name": name,
            "aliases": [],
            "status": "unknown",
            "location": "",
            "first_chapter": None,
            "last_seen_chapter": None,
            "arc_stage": "",
            "description": description,
            "body_state": "",
            "psychology": "",
            "inventory": [],
            "abilities": [],
            "secrets": [],
            "events": [],
            "notes": [],
            "state_history": [],
            "source": origin,
        }

    current: Optional[Dict[str, Any]] = None
    section: Optional[str] = None
    in_new_characters = False

    for raw in (text or "").splitlines():
        if not raw.strip():
            continue
        stripped = _strip_tree(raw)
        if not stripped or stripped.startswith("..."):
            continue
        if "新出场角色" in stripped:
            in_new_characters = True
            current = None
            section = None
            continue

        plain = stripped.rstrip("：:").strip()
        if plain in _SECTION_ALIASES:
            section = _SECTION_ALIASES[plain]
            continue

        if _is_entry_line(raw):
            if current is None:
                continue
            name, value = _split_kv(stripped)
            if not name and not value:
                continue
            if section == "items":
                if name:
                    current["inventory"].append({
                        "item": name,
                        "description": value,
                        "state": "normal",
                        "since_chapter": None,
                    })
            elif section == "abilities":
                if name:
                    current["abilities"].append({
                        "name": name,
                        "description": value,
                        "limit": "",
                        "since_chapter": None,
                    })
            elif section == "status":
                if "身体" in name:
                    current["body_state"] = value
                elif "心理" in name:
                    current["psychology"] = value
                elif name:
                    current["notes"].append(f"{name}：{value}")
            elif section == "relations":
                if name:
                    relation_entries.append((current, name, value))
            elif section == "events":
                current["events"].append({
                    "name": name or value[:20],
                    "description": value,
                })
            continue

        # 顶层行：角色名，或“新出场角色”下的一行式角色
        name, value = _split_kv(stripped)
        if not name or name in ("角色名", "角色"):
            continue
        if _is_meta(name) or _is_meta(stripped):
            continue

        existing = by_name.get(name)
        if existing:
            current = existing
            if value and not existing.get("description"):
                existing["description"] = value
        else:
            current = new_char(name, description=value)
            characters.append(current)
            by_name[name] = current
        section = None

    # 推断生死状态
    for char in characters:
        status = _infer_status(char.get("body_state", ""))
        if status != "unknown":
            char["status"] = status

    # 关系边：目标角色不在档案里时按“推断角色”补一个占位，避免关系断裂
    def resolve(name: str) -> Optional[Dict[str, Any]]:
        target = by_name.get(name)
        if target:
            return target
        base = re.sub(r"[（(].*?[）)]$", "", name).strip()
        target = by_name.get(base)
        if target:
            return target
        target = new_char(name, origin="inferred_from_relation")
        characters.append(target)
        by_name[name] = target
        if base:
            by_name.setdefault(base, target)
        return target

    relations: List[Dict[str, Any]] = []
    seen_relations = set()
    for src, target_name, description in relation_entries:
        target = resolve(target_name)
        if target is None or target is src:
            continue
        rtype = _infer_relation_type(description)
        key = (src["id"], target["id"], rtype)
        if key in seen_relations:
            continue
        seen_relations.add(key)
        relations.append({
            "id": f"REL-{len(relations) + 1:03d}",
            "from": src["id"],
            "to": target["id"],
            "type": rtype,
            "polarity": _POLARITY.get(rtype, 0.0),
            "intensity": 3,
            "since_chapter": None,
            "symmetric": rtype in ("亲属", "恋人", "盟友"),
            "history": [],
            "evidence": description,
            "source": "character_state.txt",
        })

    characters_doc = _empty_characters(source)
    characters_doc["characters"] = characters
    relations_doc = _empty_relations("character_state.txt#relations")
    relations_doc["relations"] = relations
    return characters_doc, relations_doc


# ---------------------------------------------------------------------------
# Novel_directory.txt -> chapter_plan
# ---------------------------------------------------------------------------

def _load_blueprint_parser():
    try:
        from chapter_directory_parser import parse_chapter_blueprint
        return parse_chapter_blueprint
    except ImportError:
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        if root not in sys.path:
            sys.path.insert(0, root)
        try:
            from chapter_directory_parser import parse_chapter_blueprint
            return parse_chapter_blueprint
        except ImportError:
            return None


def _minimal_directory_parse(text: str) -> List[Dict[str, Any]]:
    results: List[Dict[str, Any]] = []
    pattern = re.compile(r"^第\s*(\d+)\s*章\s*-\s*\[?(.*?)\]?\s*$", re.MULTILINE)
    matches = list(pattern.finditer(text or ""))
    for i, match in enumerate(matches):
        start = match.end()
        end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        block = text[start:end]

        def grab(label: str) -> str:
            m = re.search(rf"{label}[：:]\s*(.*)", block)
            return m.group(1).strip() if m else ""

        results.append({
            "chapter_number": int(match.group(1)),
            "chapter_title": match.group(2).strip(),
            "chapter_role": grab("本章定位"),
            "chapter_purpose": grab("核心作用"),
            "suspense_level": grab("悬念密度"),
            "foreshadowing": grab("伏笔操作"),
            "plot_twist_level": grab("认知颠覆"),
            "chapter_summary": grab("本章简述"),
        })
    return results


def parse_directory_chapter_plan(text: str) -> Dict[str, Dict[str, Any]]:
    """把章节目录解析成 chapter_plan.chapters；没有目录时返回空 dict。"""
    if not (text or "").strip():
        return {}
    parser = _load_blueprint_parser()
    items: List[Dict[str, Any]] = []
    if parser:
        try:
            items = parser(text) or []
        except Exception:
            items = []
    if not items:
        items = _minimal_directory_parse(text)

    chapters: Dict[str, Dict[str, Any]] = {}
    for item in items:
        num = item.get("chapter_number")
        if not isinstance(num, int):
            continue
        chapters[str(num)] = {
            "chapter": num,
            "title": item.get("chapter_title", ""),
            "cast": [],
            "pov": "",
            "location": "",
            "story_day": None,
            "plant": [],
            "advance": [],
            "payoff": [],
            "must_not": [],
            "notes": {
                "role": item.get("chapter_role", ""),
                "purpose": item.get("chapter_purpose", ""),
                "suspense": item.get("suspense_level", ""),
                "foreshadow": item.get("foreshadowing", ""),
                "twist": item.get("plot_twist_level", ""),
                "summary": item.get("chapter_summary", ""),
            },
            "source": "Novel_directory.txt",
        }
    return chapters


# ---------------------------------------------------------------------------
# 迁移 / bootstrap
# ---------------------------------------------------------------------------

def build_bible_from_texts(
    architecture_text: str = "",
    character_state_text: str = "",
    directory_text: str = "",
) -> Dict[str, Any]:
    """从三份旧文本构建完整设定库（纯解析，不调用模型）。"""
    architecture_text = architecture_text or ""
    character_state_text = character_state_text or ""
    sections = split_architecture_sections(architecture_text)

    world_lines = sections.get("world")
    if not world_lines:
        world = parse_world_section(architecture_text.splitlines(),
                                    source="Novel_architecture.txt（未找到世界观章节，按全文兜底）")
    else:
        world = parse_world_section(world_lines)

    characters_doc, relations_doc = parse_character_state(character_state_text)
    threads_doc = parse_plot_threads(sections.get("plot", []))

    plan_doc = _empty_chapter_plan()
    chapters = parse_directory_chapter_plan(directory_text)
    plan_doc["chapters"] = chapters
    plan_doc["source"] = "Novel_directory.txt" if chapters else "none"

    return {
        "world": world,
        "characters": characters_doc,
        "relations": relations_doc,
        "threads": threads_doc,
        "chapter_plan": plan_doc,
    }


def bootstrap_story_bible(
    filepath: str,
    architecture_text: Optional[str] = None,
    character_state_text: Optional[str] = None,
    directory_text: Optional[str] = None,
    overwrite: bool = False,
) -> Dict[str, Any]:
    """
    一次性迁移 / 架构生成后的自动 bootstrap。

    - 只读 Novel_architecture.txt、character_state.txt、Novel_directory.txt；
    - story_bible 已存在时默认跳过，返回 created=False；
    - overwrite=True 才会重建（命令行 --force）。
    """
    filepath = os.path.abspath(filepath)
    paths = bible_paths(filepath)

    if architecture_text is None:
        architecture_text = _read_text(os.path.join(filepath, "Novel_architecture.txt"))
    if character_state_text is None:
        character_state_text = _read_text(os.path.join(filepath, "character_state.txt"))
    if directory_text is None:
        directory_text = _read_text(os.path.join(filepath, "Novel_directory.txt"))

    has_source = bool((architecture_text or "").strip() or (character_state_text or "").strip())
    if not has_source:
        return {
            "created": False,
            "reason": "未找到可用的 Novel_architecture.txt 或 character_state.txt",
            "dir": paths["root"],
        }

    if bible_exists(filepath) and not overwrite:
        return {
            "created": False,
            "reason": "story_bible 已存在，未覆盖（如需重建请使用 --force）",
            "dir": paths["root"],
        }

    bible = build_bible_from_texts(architecture_text, character_state_text, directory_text)
    save_bible(filepath, bible)
    issues = validate_bible(bible)

    return {
        "created": True,
        "dir": paths["root"],
        "counts": _bible_counts(bible),
        "issues": issues,
    }


def _bible_counts(bible: Dict[str, Any]) -> Dict[str, int]:
    world = bible.get("world") or {}
    return {
        "rules": len(world.get("rules") or []),
        "geography": len(world.get("geography") or []),
        "factions": len(world.get("factions") or []),
        "timeline": len(world.get("timeline") or []),
        "taboos": len(world.get("taboos") or []),
        "characters": len((bible.get("characters") or {}).get("characters") or []),
        "relations": len((bible.get("relations") or {}).get("relations") or []),
        "threads": len((bible.get("threads") or {}).get("threads") or []),
        "chapters": len((bible.get("chapter_plan") or {}).get("chapters") or {}),
    }


# ---------------------------------------------------------------------------
# 校验
# ---------------------------------------------------------------------------

def _issue(level: str, code: str, message: str, where: str = "") -> Dict[str, str]:
    return {"level": level, "code": code, "message": message, "where": where}


def _check_id(obj: Dict[str, Any], seen: set, issues: List[Dict[str, str]], where: str, label: str) -> Optional[str]:
    oid = obj.get("id")
    if not isinstance(oid, str) or not oid.strip():
        issues.append(_issue("ERROR", "MISSING_ID", f"{label}缺少 id", where))
        return None
    if oid in seen:
        issues.append(_issue("ERROR", "DUPLICATE_ID", f"{label} id 重复：{oid}", where))
        return oid
    seen.add(oid)
    return oid


def validate_bible(bible: Dict[str, Any]) -> List[Dict[str, str]]:
    """结构 + 引用 + 基础一致性校验；返回问题列表（ERROR/WARN/INFO）。"""
    issues: List[Dict[str, str]] = []
    if not isinstance(bible, dict):
        return [_issue("ERROR", "BAD_BIBLE", "设定库不是 JSON 对象")]

    world = bible.get("world") or {}
    world_ids = set()
    for key, label in (
        ("rules", "世界观规则"),
        ("geography", "地理条目"),
        ("factions", "势力条目"),
        ("timeline", "时间线条目"),
        ("taboos", "禁忌条目"),
    ):
        items = world.get(key)
        if not isinstance(items, list):
            issues.append(_issue("ERROR", "BAD_LIST", f"world.{key} 不是数组", f"world.json/{key}"))
            continue
        for idx, item in enumerate(items):
            where = f"world.json/{key}[{idx}]"
            if not isinstance(item, dict):
                issues.append(_issue("ERROR", "BAD_ITEM", f"{label}不是对象", where))
                continue
            _check_id(item, world_ids, issues, where, label)
            if key == "rules":
                if not str(item.get("statement") or "").strip():
                    issues.append(_issue("ERROR", "EMPTY_STATEMENT", "规则缺少 statement", where))
                if item.get("type") not in WORLD_RULE_TYPES:
                    issues.append(_issue("WARN", "BAD_RULE_TYPE", f"规则 type 不合法：{item.get('type')}", where))
                if item.get("status") not in WORLD_RULE_STATUSES:
                    issues.append(_issue("WARN", "BAD_RULE_STATUS", f"规则 status 不合法：{item.get('status')}", where))
            elif key in ("geography", "factions"):
                if not str(item.get("name") or "").strip():
                    issues.append(_issue("WARN", "EMPTY_NAME", f"{label}缺少 name", where))
            elif key == "timeline":
                if not str(item.get("event") or "").strip():
                    issues.append(_issue("WARN", "EMPTY_EVENT", "时间线条目缺少 event", where))
                if item.get("story_day") is not None and not isinstance(item.get("story_day"), (int, float)):
                    issues.append(_issue("WARN", "BAD_STORY_DAY", "story_day 应为数字或 null", where))
            elif key == "taboos":
                if not str(item.get("statement") or "").strip():
                    issues.append(_issue("ERROR", "EMPTY_TABOO", "禁忌缺少 statement", where))

    char_doc = bible.get("characters") or {}
    characters = char_doc.get("characters")
    char_ids = set()
    char_names: Dict[str, str] = {}
    if not isinstance(characters, list):
        issues.append(_issue("ERROR", "BAD_CHARACTERS", "characters.characters 不是数组", "characters.json"))
        characters = []
    for idx, char in enumerate(characters):
        where = f"characters.json/characters[{idx}]"
        if not isinstance(char, dict):
            issues.append(_issue("ERROR", "BAD_ITEM", "人物不是对象", where))
            continue
        _check_id(char, char_ids, issues, where, "人物")
        name = str(char.get("name") or "").strip()
        if not name:
            issues.append(_issue("ERROR", "EMPTY_NAME", "人物缺少 name", where))
        else:
            if name in char_names:
                issues.append(_issue("WARN", "DUPLICATE_NAME", f"人物名重复：{name}", where))
            char_names[name] = char.get("id", "")
        if char.get("status") not in CHARACTER_STATUSES:
            issues.append(_issue("WARN", "BAD_STATUS", f"人物 status 不合法：{char.get('status')}", where))
        for key in ("inventory", "abilities", "events", "state_history"):
            if not isinstance(char.get(key), list):
                issues.append(_issue("WARN", "BAD_LIST", f"人物 {key} 不是数组", where))

    rel_doc = bible.get("relations") or {}
    relations = rel_doc.get("relations")
    rel_ids = set()
    if not isinstance(relations, list):
        issues.append(_issue("ERROR", "BAD_RELATIONS", "relations.relations 不是数组", "relations.json"))
        relations = []
    for idx, rel in enumerate(relations):
        where = f"relations.json/relations[{idx}]"
        if not isinstance(rel, dict):
            issues.append(_issue("ERROR", "BAD_ITEM", "关系不是对象", where))
            continue
        _check_id(rel, rel_ids, issues, where, "关系")
        frm, to = rel.get("from"), rel.get("to")
        if frm not in char_ids:
            issues.append(_issue("ERROR", "DANGLING_FROM", f"关系起点不存在：{frm}", where))
        if to not in char_ids:
            issues.append(_issue("ERROR", "DANGLING_TO", f"关系终点不存在：{to}", where))
        if frm == to and frm:
            issues.append(_issue("ERROR", "SELF_RELATION", "关系起点与终点相同", where))
        if rel.get("type") not in RELATION_TYPES:
            issues.append(_issue("WARN", "BAD_RELATION_TYPE", f"关系 type 不合法：{rel.get('type')}", where))
        polarity = rel.get("polarity")
        if not isinstance(polarity, (int, float)) or not (-1 <= polarity <= 1):
            issues.append(_issue("WARN", "BAD_POLARITY", "polarity 应为 -1 到 1 的数字", where))

    thread_doc = bible.get("threads") or {}
    threads = thread_doc.get("threads")
    thread_ids = set()
    if not isinstance(threads, list):
        issues.append(_issue("ERROR", "BAD_THREADS", "threads.threads 不是数组", "threads.json"))
        threads = []
    for idx, thread in enumerate(threads):
        where = f"threads.json/threads[{idx}]"
        if not isinstance(thread, dict):
            issues.append(_issue("ERROR", "BAD_ITEM", "伏笔不是对象", where))
            continue
        _check_id(thread, thread_ids, issues, where, "伏笔")
        if thread.get("kind") not in THREAD_KINDS:
            issues.append(_issue("WARN", "BAD_THREAD_KIND", f"伏笔 kind 不合法：{thread.get('kind')}", where))
        if thread.get("status") not in THREAD_STATUSES:
            issues.append(_issue("WARN", "BAD_THREAD_STATUS", f"伏笔 status 不合法：{thread.get('status')}", where))
        due = thread.get("due")
        if not isinstance(due, list) or len(due) != 2:
            issues.append(_issue("WARN", "BAD_DUE", "due 应为 [起, 止] 两元素数组", where))
        elif isinstance(due[0], int) and isinstance(due[1], int) and due[0] > due[1]:
            issues.append(_issue("ERROR", "BAD_DUE_RANGE", f"due 起始章大于结束章：{due}", where))

    plan_doc = bible.get("chapter_plan") or {}
    chapters = plan_doc.get("chapters")
    if not isinstance(chapters, dict):
        issues.append(_issue("ERROR", "BAD_CHAPTER_PLAN", "chapter_plan.chapters 不是对象", "chapter_plan.json"))
        chapters = {}

    prev_day: Optional[float] = None
    sorted_keys = []
    for key in chapters.keys():
        try:
            sorted_keys.append((int(key), key))
        except (TypeError, ValueError):
            issues.append(_issue("ERROR", "BAD_CHAPTER_KEY", f"章号不是整数：{key}", "chapter_plan.json"))
    for _, key in sorted(sorted_keys):
        chapter = chapters.get(key) or {}
        where = f"chapter_plan.json/chapters[{key}]"
        if not isinstance(chapter, dict):
            issues.append(_issue("ERROR", "BAD_ITEM", "章节计划不是对象", where))
            continue
        cast = chapter.get("cast")
        if not isinstance(cast, list):
            issues.append(_issue("WARN", "BAD_CAST", "cast 不是数组", where))
            cast = []
        for cid in cast:
            if cid not in char_ids:
                issues.append(_issue("ERROR", "DANGLING_CAST", f"出场人物不存在：{cid}", where))
        for field in ("plant", "advance", "payoff", "must_not"):
            values = chapter.get(field)
            if not isinstance(values, list):
                issues.append(_issue("WARN", "BAD_PLAN_LIST", f"{field} 不是数组", where))
                continue
            for tid in values:
                if tid not in thread_ids:
                    issues.append(_issue("ERROR", "DANGLING_THREAD", f"{field} 引用的伏笔不存在：{tid}", where))
        day = chapter.get("story_day")
        if day is not None:
            if not isinstance(day, (int, float)):
                issues.append(_issue("WARN", "BAD_STORY_DAY", "story_day 应为数字或 null", where))
            else:
                if prev_day is not None and day < prev_day:
                    issues.append(_issue("WARN", "TIME_BACKTRACK", f"story_day 比上一章小：{day} < {prev_day}", where))
                prev_day = day

    return issues


def summarize_issues(issues: List[Dict[str, str]]) -> Dict[str, int]:
    summary = {"ERROR": 0, "WARN": 0, "INFO": 0}
    for issue in issues or []:
        level = issue.get("level", "INFO")
        summary[level] = summary.get(level, 0) + 1
    return summary


# ---------------------------------------------------------------------------
# 增量账本 deltas
# ---------------------------------------------------------------------------

def delta_path(filepath: str, chapter: int) -> str:
    return os.path.join(bible_paths(filepath)["deltas"], f"chapter_{int(chapter):03d}.json")


def validate_delta(delta: Dict[str, Any]) -> List[Dict[str, str]]:
    issues: List[Dict[str, str]] = []
    if not isinstance(delta, dict):
        return [_issue("ERROR", "BAD_DELTA", "delta 不是 JSON 对象")]
    chapter = delta.get("chapter")
    if not isinstance(chapter, int) or chapter <= 0:
        issues.append(_issue("ERROR", "BAD_CHAPTER", "delta.chapter 必须是正整数", "delta"))
    for field in ("events", "state_changes", "relation_changes", "new_entities"):
        if field in delta and not isinstance(delta.get(field), list):
            issues.append(_issue("ERROR", "BAD_LIST", f"delta.{field} 不是数组", "delta"))
    for idx, change in enumerate(delta.get("state_changes") or []):
        where = f"delta.state_changes[{idx}]"
        if not isinstance(change, dict):
            issues.append(_issue("ERROR", "BAD_ITEM", "状态变化不是对象", where))
            continue
        if not change.get("char") or not change.get("field"):
            issues.append(_issue("ERROR", "MISSING_FIELD", "状态变化缺少 char / field", where))
        if "to" not in change:
            issues.append(_issue("ERROR", "MISSING_TO", "状态变化缺少 to", where))
    for idx, change in enumerate(delta.get("relation_changes") or []):
        where = f"delta.relation_changes[{idx}]"
        if not isinstance(change, dict):
            issues.append(_issue("ERROR", "BAD_ITEM", "关系变化不是对象", where))
            continue
        if not change.get("from") or not change.get("to"):
            issues.append(_issue("ERROR", "MISSING_FIELD", "关系变化缺少 from / to", where))
    threads = delta.get("threads")
    if threads is not None:
        if not isinstance(threads, dict):
            issues.append(_issue("ERROR", "BAD_THREADS", "delta.threads 不是对象", "delta"))
        else:
            for key in ("opened", "advanced", "closed"):
                if key in threads and not isinstance(threads.get(key), list):
                    issues.append(_issue("ERROR", "BAD_LIST", f"delta.threads.{key} 不是数组", "delta"))
    return issues


def append_delta(filepath: str, delta: Dict[str, Any], overwrite: bool = False) -> str:
    """校验并追加一个按章增量；默认不覆盖已有章节。"""
    issues = validate_delta(delta)
    errors = [i for i in issues if i.get("level") == "ERROR"]
    if errors:
        raise ValueError("delta 校验失败：" + json.dumps(errors, ensure_ascii=False))

    payload = copy.deepcopy(delta)
    chapter = int(payload["chapter"])
    payload["chapter"] = chapter
    payload.setdefault("schema_version", SCHEMA_VERSION)
    payload.setdefault("created_at", _now())

    path = delta_path(filepath, chapter)
    if os.path.exists(path) and not overwrite:
        raise FileExistsError(f"{path} 已存在；增量账本默认只追加，如需重写请显式 overwrite")
    _atomic_write_json(path, payload)
    return path


def load_deltas(filepath: str, up_to_chapter: Optional[int] = None) -> List[Dict[str, Any]]:
    deltas_dir = bible_paths(filepath)["deltas"]
    if not os.path.isdir(deltas_dir):
        return []
    deltas: List[Dict[str, Any]] = []
    for name in os.listdir(deltas_dir):
        m = re.match(r"^chapter_(\d+)\.json$", name)
        if not m:
            continue
        chapter = int(m.group(1))
        if up_to_chapter is not None and chapter > up_to_chapter:
            continue
        data = _load_json(os.path.join(deltas_dir, name), None)
        if isinstance(data, dict):
            data.setdefault("chapter", chapter)
            deltas.append(data)
    deltas.sort(key=lambda d: int(d.get("chapter", 0)))
    return deltas


# ---------------------------------------------------------------------------
# 投影：由增量账本重放出任意章的状态
# ---------------------------------------------------------------------------

def _next_char_id(characters: Dict[str, Dict[str, Any]]) -> str:
    n = 1
    while f"C-{n:03d}" in characters:
        n += 1
    return f"C-{n:03d}"


def _next_relation_id(relations: List[Dict[str, Any]]) -> str:
    existing = {r.get("id") for r in relations if isinstance(r, dict)}
    n = 1
    while f"REL-{n:03d}" in existing:
        n += 1
    return f"REL-{n:03d}"


def _thread_ref(item: Any) -> Tuple[str, Dict[str, Any]]:
    if isinstance(item, dict):
        return str(item.get("id") or "").strip(), item
    if isinstance(item, str):
        return item.strip(), {}
    return "", {}


def project_bible(bible: Dict[str, Any], deltas: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
    """把 deltas 依次应用到设定库，得到“当前状态”的投影（不写回磁盘）。"""
    world = copy.deepcopy(bible.get("world") or _empty_world())
    characters: Dict[str, Dict[str, Any]] = {}
    for char in ((bible.get("characters") or {}).get("characters") or []):
        if isinstance(char, dict) and char.get("id"):
            characters[char["id"]] = copy.deepcopy(char)
    relations: List[Dict[str, Any]] = []
    for rel in ((bible.get("relations") or {}).get("relations") or []):
        if isinstance(rel, dict):
            relations.append(copy.deepcopy(rel))
    threads: Dict[str, Dict[str, Any]] = {}
    for thread in ((bible.get("threads") or {}).get("threads") or []):
        if isinstance(thread, dict) and thread.get("id"):
            threads[thread["id"]] = copy.deepcopy(thread)

    events: List[Dict[str, Any]] = []
    claims: List[Dict[str, Any]] = []
    last_chapter = 0

    ordered = sorted(deltas or [], key=lambda d: int(d.get("chapter", 0)))
    for delta in ordered:
        chapter = int(delta.get("chapter", 0))
        last_chapter = max(last_chapter, chapter)

        for event in delta.get("events") or []:
            if isinstance(event, dict):
                events.append({**event, "chapter": chapter})

        for change in delta.get("state_changes") or []:
            if not isinstance(change, dict):
                continue
            char = characters.get(change.get("char"))
            field = change.get("field")
            if char is None or not field:
                continue
            old_value = char.get(field)
            char[field] = change.get("to")
            history = char.setdefault("state_history", [])
            # v0.7.2：静态账本可能已应用过本章增量，避免重复记 history
            if not any(item.get("chapter") == chapter and item.get("field") == field
                       for item in history if isinstance(item, dict)):
                history.append({
                    "chapter": chapter,
                    "field": field,
                    "from": old_value,
                    "to": change.get("to"),
                    "cause": change.get("cause", ""),
                    "evidence": change.get("evidence", ""),
                })

        for change in delta.get("relation_changes") or []:
            if not isinstance(change, dict):
                continue
            frm, to = change.get("from"), change.get("to")
            if not frm or not to:
                continue
            existing = next((r for r in relations if r.get("from") == frm and r.get("to") == to), None)
            if existing is None:
                relations.append({
                    "id": change.get("id") or _next_relation_id(relations),
                    "from": frm,
                    "to": to,
                    "type": change.get("type", "未知"),
                    "polarity": change.get("polarity", 0.0),
                    "intensity": change.get("intensity", 3),
                    "since_chapter": chapter,
                    "symmetric": change.get("symmetric", False),
                    "history": [{
                        "chapter": chapter,
                        "change": "建立关系",
                        "cause": change.get("cause", ""),
                        "evidence": change.get("evidence", ""),
                    }],
                    "evidence": change.get("evidence", ""),
                })
            else:
                for key in ("type", "polarity", "intensity", "symmetric"):
                    if key in change:
                        existing[key] = change[key]
                existing.setdefault("history", []).append({
                    "chapter": chapter,
                    "change": change.get("change") or change.get("type", ""),
                    "cause": change.get("cause", ""),
                    "evidence": change.get("evidence", ""),
                })

        operations = delta.get("threads") or {}
        for item in operations.get("opened") or []:
            tid, payload = _thread_ref(item)
            if not tid or tid in threads:
                continue
            threads[tid] = {
                "id": tid,
                "kind": payload.get("kind", "foreshadow"),
                "title": payload.get("title", ""),
                "detail": payload.get("detail", ""),
                "act": payload.get("act", ""),
                "setup_chapter": chapter,
                "due": payload.get("due", [None, None]),
                "status": "open",
                "payoff_chapter": None,
                "depends_on": payload.get("depends_on", []),
                "owner": payload.get("owner"),
                "source_chapter": chapter,
                "history": [],
            }
        for key in ("advanced", "closed"):
            for item in operations.get(key) or []:
                tid, payload = _thread_ref(item)
                thread = threads.get(tid)
                if thread is None:
                    continue
                if key == "advanced":
                    if thread.get("status") == "open":
                        thread["status"] = "advanced"
                else:
                    thread["status"] = "paid"
                    thread["payoff_chapter"] = payload.get("payoff_chapter", chapter)
                history = thread.setdefault("history", [])
                if not any(row.get("chapter") == chapter and row.get("change") == key
                           for row in history if isinstance(row, dict)):
                    history.append({
                        "chapter": chapter,
                        "change": key,
                        "evidence": payload.get("evidence", ""),
                    })

        for entity in delta.get("new_entities") or []:
            if isinstance(entity, str):
                entity = {"name": entity}
            if not isinstance(entity, dict):
                continue
            cid = entity.get("id") or _next_char_id(characters)
            if cid in characters:
                continue
            characters[cid] = {
                "id": cid,
                "name": entity.get("name", ""),
                "aliases": entity.get("aliases", []),
                "status": entity.get("status", "unknown"),
                "location": entity.get("location", ""),
                "first_chapter": chapter,
                "last_seen_chapter": chapter,
                "arc_stage": "",
                "description": entity.get("description", ""),
                "body_state": "",
                "psychology": "",
                "inventory": [],
                "abilities": [],
                "secrets": [],
                "events": [],
                "notes": [],
                "state_history": [],
                "source": f"delta/chapter_{chapter:03d}",
            }

        for claim in delta.get("world_claims") or []:
            if isinstance(claim, dict):
                claims.append({**claim, "chapter": chapter})

    return {
        "last_chapter": last_chapter,
        "characters": characters,
        "relations": relations,
        "threads": threads,
        "timeline": world.get("timeline", []),
        "events": events,
        "world_claims": claims,
        "world": world,
    }


def project_at_chapter(filepath: str, chapter: Optional[int] = None) -> Dict[str, Any]:
    """读取磁盘上的设定库与增量，投影到指定章（None 表示全部）。"""
    return project_bible(load_bible(filepath), load_deltas(filepath, chapter))


# ---------------------------------------------------------------------------
# 命令行：离线迁移 / 校验 / 投影
# ---------------------------------------------------------------------------

def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="story_bible 离线工具：从旧 txt 迁移设定库、校验、投影、追加增量",
    )
    parser.add_argument("--filepath", required=True, help="小说输出目录（含 Novel_architecture.txt）")
    parser.add_argument("--force", action="store_true", help="覆盖已存在的 story_bible（或 delta）")
    parser.add_argument("--validate-only", action="store_true", help="只校验，不迁移")
    parser.add_argument("--project", type=int, metavar="N", help="打印截至第 N 章的投影状态")
    parser.add_argument("--append-delta", metavar="FILE", help="追加一个 delta JSON 文件")
    args = parser.parse_args(argv)

    filepath = os.path.abspath(args.filepath)
    result: Dict[str, Any] = {"ok": True, "filepath": filepath}

    if not os.path.isdir(filepath):
        result.update({"ok": False, "error": f"目录不存在：{filepath}"})
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 2

    if args.append_delta:
        try:
            with open(args.append_delta, "r", encoding="utf-8") as f:
                delta = json.load(f)
            result["delta_appended"] = append_delta(filepath, delta, overwrite=args.force)
        except Exception as e:  # 命令行需要把失败原样告诉用户
            result.update({"ok": False, "error": f"追加 delta 失败：{e}"})
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 1

    if args.validate_only:
        if not bible_exists(filepath):
            result.update({"ok": False, "error": "story_bible 不存在，请先运行迁移"})
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 1
        issues = validate_bible(load_bible(filepath))
        result["issues"] = issues
        result["summary"] = summarize_issues(issues)
    else:
        boot = bootstrap_story_bible(filepath, overwrite=args.force)
        result["bootstrap"] = boot
        if boot.get("issues") is not None:
            result["summary"] = summarize_issues(boot["issues"])

    if args.project is not None:
        if not bible_exists(filepath):
            result.update({"ok": False, "error": "story_bible 不存在，无法投影"})
        else:
            result["projection"] = project_at_chapter(filepath, args.project)

    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
