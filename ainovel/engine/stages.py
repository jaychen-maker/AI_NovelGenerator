# ainovel/engine/stages.py
# -*- coding: utf-8 -*-
"""反向扩写六阶段（v0.2）：S1 种子 → S2 梗概 → S3 人物 → S4 世界观 →
S5 分卷详纲 → S6 章表，全部接 architect 角色链。

- 每个阶段先尝试 architect 模型（严格 JSON + 字段校验），失败或未配置时
  回退到确定性模板，保证离线可跑；
- 产物都是独立 JSON（outline/*.json、story_bible/*.json），可直接手改；
- 单阶段可 `force` 重跑，互不连带；每次运行的来源与降级原因写进
  outline/stage_state.json。
"""

from __future__ import annotations

import os
import re
import time
from typing import Any, Dict, List, Optional, Tuple

from ..domain import LLMRequest
from ..errors import LLMError, PolicyBlockedError, ProjectError
from ..llm.roles import default_roles, default_style_profile, mock_roles
from ..prompts import templates
from ..quality import rules as rule_checks
from ..store import bible
from ..store.project import DEFAULT_SETTINGS, ProjectStore, SCHEMA_VERSION
from ..util import atomic_write_json, first_json_object, now_iso, read_json
from .indexer import index_meta

STAGES = ("seed", "premise", "cast", "world", "volume_outline", "chapter_table")

DEMO_CAST: List[Dict[str, Any]] = [
    {
        "id": "C-001",
        "name": "沈砚",
        "aliases": ["沈三"],
        "role": "protagonist",
        "status": "alive",
        "location": "青石巷顾宅",
        "description": "顾宅账房，二十六岁，父亲死后接下账目，习惯把话听完再开口。",
        "body_state": "右臂旧伤，阴雨天发紧",
        "psychology": "对苏明远既依赖又提防",
        "inventory": [
            {"item": "寒铁匕首", "state": "断裂", "description": "父亲遗物，刃身从中段断开", "since_chapter": 2},
            {"item": "铜钥匙", "state": "normal", "description": "书房唯一的钥匙", "since_chapter": 1},
        ],
    },
    {
        "id": "C-002",
        "name": "苏明远",
        "aliases": ["苏老板"],
        "role": "rival",
        "status": "alive",
        "location": "青石巷顾宅",
        "description": "沈崇旧日同僚，如今替顾家管外账，袖口常年沾着檀香。",
        "body_state": "",
        "psychology": "试探沈砚知道多少",
        "inventory": [],
    },
    {
        "id": "C-003",
        "name": "阿棠",
        "aliases": ["棠姐"],
        "role": "ally",
        "status": "alive",
        "location": "青石巷顾宅",
        "description": "顾宅厨娘，耳朵灵，替沈砚留意宅中动静。",
        "body_state": "",
        "psychology": "护着沈砚，但有些事瞒着他",
        "inventory": [],
    },
    {
        "id": "C-004",
        "name": "沈崇",
        "aliases": ["沈父"],
        "role": "father",
        "status": "dead",
        "location": "城外义庄",
        "description": "沈砚之父，账房旧主，三个月前死在书房。",
        "body_state": "已入殓",
        "psychology": "",
        "inventory": [],
    },
]

DEMO_RULES: List[Dict[str, Any]] = [
    ("W-R001", "死者不能被普通手段复活；出现只能是回忆、尸体或遗物。", "法则"),
    ("W-R002", "入夜后青石巷宵禁，街上无行人，只有巡夜更声。", "时间"),
    ("W-R003", "寒铁锻造至少三日；新断口必有锉痕，旧断口发暗。", "设定"),
    ("W-R004", "顾宅书房只有一把钥匙，钥匙始终在沈砚身上。", "设定"),
    ("W-R005", "檀香只随南洋商船入城，本城半年只到过一批。", "设定"),
]

DEMO_GEOGRAPHY: List[Dict[str, Any]] = [
    {"id": "W-G001", "name": "青石巷顾宅", "description": "两进院落，前院账房，后院柴房与厨房。"},
    {"id": "W-G002", "name": "城外义庄", "description": "停灵之处，沈崇的棺木停在这里。"},
]

DEMO_THREADS: List[Dict[str, Any]] = [
    {
        "id": "T-001",
        "kind": "foreshadow",
        "title": "檀香信",
        "detail": "匿名威胁信带檀香味，与苏明远袖口一致。",
        "setup_chapter": 1,
        "due": [3, 5],
    },
    {
        "id": "T-002",
        "kind": "foreshadow",
        "title": "断刃",
        "detail": "父亲遗物寒铁匕首从中段断裂，断口有新锉痕。",
        "setup_chapter": 2,
        "due": [5, 8],
    },
]

_DEMO_CHAPTER_TEMPLATES: List[Dict[str, Any]] = [
    {
        "title": "檀香",
        "goal": "沈砚收到匿名威胁信，确认信纸上的檀香味",
        "conflict": "要不要把信交给苏明远",
        "turn": "信纸的香味与苏明远袖口一致",
        "hook": "苏明远袖口沾着同样的檀香",
        "characters_involved": ["沈砚", "阿棠"],
        "location": "青石巷顾宅",
        "key_items": ["檀香信"],
        "slot": "黄昏",
    },
    {
        "title": "断刃",
        "goal": "沈砚查父亲匕首断裂的原因",
        "conflict": "阿棠藏着半句真话不肯说完",
        "turn": "断口上有新锉痕，匕首是被人为弄断的",
        "hook": "柴房里多了一只不属于顾宅的木箱",
        "characters_involved": ["沈砚", "阿棠"],
        "location": "青石巷顾宅",
        "key_items": ["寒铁匕首"],
        "slot": "清晨",
    },
    {
        "title": "试探",
        "goal": "沈砚当面试探苏明远",
        "conflict": "苏明远反问沈砚知道多少",
        "turn": "苏明远承认昨夜到过书房",
        "hook": "苏明远临走时看了一眼书房那把锁",
        "characters_involved": ["沈砚", "苏明远"],
        "location": "青石巷顾宅",
        "key_items": ["铜钥匙"],
        "slot": "黄昏",
    },
]


def _story_time(index: int) -> str:
    """保证章与章之间时间单调递增（供时间倒退规则使用）。"""
    day = index // 2 + 1
    slot = _DEMO_CHAPTER_TEMPLATES[(index - 1) % len(_DEMO_CHAPTER_TEMPLATES)]["slot"]
    return f"第{day}日 {slot}"


def _deterministic_seed(seed_text: str, genre: str, *, demo: bool = False) -> Dict[str, Any]:
    logline = (seed_text or "").strip().replace("\n", " ")[:200]
    if demo:
        if not logline:
            logline = "账房沈砚收到一封带檀香味的匿名信，父亲之死另有隐情。"
        return {
            "schema_version": 1,
            "logline": logline,
            "protagonist": "沈砚",
            "desire": "查清父亲死亡的真相，把顾家的账目握在自己手里",
            "obstacle": "苏明远掌握外账与父亲旧日关系，且不断试探他的底线",
            "unique_setting": "檀香只随南洋商船入城，香味成为串联线索的物证",
            "genre": genre,
            "risk_level": "low",
            "created_at": now_iso(),
        }
    # 非 demo：只用用户种子推导，绝不引入内置示例人物/地点
    if not logline:
        logline = "一个普通人在旧城被卷进一桩旧案，必须在真相与安稳之间做出选择。"
    return {
        "schema_version": 1,
        "logline": logline,
        "protagonist": "主角",
        "desire": "查清旧案真相",
        "obstacle": "对手掌握关键证据并不断试探",
        "unique_setting": logline[:40],
        "genre": genre,
        "risk_level": "low",
        "created_at": now_iso(),
    }


def _deterministic_premise(seed: Dict[str, Any], genre: str, *, demo: bool = False) -> Dict[str, Any]:
    if demo:
        premise = (
            "沈砚接手顾家账房后收到一封匿名威胁信，信纸带檀香味。他先怀疑外账管事苏明远，"
            "又发现父亲留下的寒铁匕首被人为折断、断口有新锉痕。阿棠欲言又止，宅中木箱来路不明。"
            "中段沈砚以查账为名试探苏明远，反被对方点破他在翻父亲的旧信，二人从暗斗转为明争；"
            "父亲之死从“急病”变成“灭口”，沈砚也第一次动手。终局他必须在交出账本换平安与"
            "揭开真相之间选择，而檀香味的来源会把他引向比苏明远更高的一层人。"
        )
    else:
        logline = str(seed.get("logline") or "").strip() or "一个普通人被卷进旧案"
        premise = (
            f"{logline}。故事从中段的一次试探开始：主角先被误导，再发现关键物证，"
            "与对手从暗斗转为明争。中段代价具体化，主角第一次主动出手；终局他必须在"
            "公开真相与保住身边人之间选择，而旧案的源头会指向比对手更高的一层人。"
        )
    return {
        "schema_version": 1,
        "premise": premise,
        "themes": ["隐忍与爆发", "信任的价格", "未说完的话"],
        "compass": "终局方向：主角拿到完整证据并指认真凶，代价是失去现有的位置；长线：旧案源头与身边人的隐瞒。",
        "tone": "冷硬悬疑，克制的第三人称限知",
        "genre": genre,
        "created_at": now_iso(),
    }


def _deterministic_cast(*, demo: bool = False) -> List[Dict[str, Any]]:
    if demo:
        return [dict(item) for item in DEMO_CAST]
    return [
        {"id": "C-001", "name": "主角", "aliases": [], "role": "protagonist", "status": "alive",
         "location": "", "description": "谨慎，习惯先听完再开口。", "body_state": "",
         "psychology": "想查清旧案，又怕连累身边人", "inventory": []},
        {"id": "C-002", "name": "对手", "aliases": [], "role": "rival", "status": "alive",
         "location": "", "description": "掌握关键证据，不断试探主角底线。", "body_state": "",
         "psychology": "试探主角知道多少", "inventory": []},
    ]


def _deterministic_world(*, demo: bool = False) -> Dict[str, List[Dict[str, Any]]]:
    if demo:
        return {
            "rules": [bible.make_rule(rid, statement, rule_type=rule_type, hard=True)
                      for rid, statement, rule_type in DEMO_RULES],
            "geography": [dict(item) for item in DEMO_GEOGRAPHY],
        }
    return {
        "rules": [
            bible.make_rule("W-R001", "入夜后旧城宵禁，街上只有巡夜人。", rule_type="时间", hard=True),
            bible.make_rule("W-R002", "关键物证只有一件，且不可复制。", rule_type="设定", hard=True),
        ],
        "geography": [{"id": "W-G001", "name": "旧城", "description": "两进院落与一条石街。"}],
    }


def _deterministic_volumes(chapters: int, *, demo: bool = False,
                           logline: str = "") -> Dict[str, Any]:
    total = max(chapters, 12)
    goal = "查清父亲死因，站稳账房的位置" if demo else \
        (f"围绕「{str(logline)[:36]}」推进第一阶段，闭合一条因果线" if logline
         else "推进第一阶段主线，闭合一条因果线")
    return {
        "schema_version": 1,
        "volumes": [
            {
                "id": "V1",
                "title": "第一卷 檀香" if demo else "第一卷",
                "goal": goal,
                "chapter_range": [1, total],
                "status": "detailed",
            }
        ],
        "created_at": now_iso(),
    }


def _deterministic_arcs(chapters: int, *, demo: bool = False,
                        logline: str = "") -> Dict[str, Any]:
    total = max(chapters, 12)
    goal = "从匿名信查到苏明远，再查到他背后的人" if demo else \
        (f"从起点推进到「{str(logline)[:32]}」的第一层真相" if logline
         else "从起点推进到第一层真相")
    return {
        "schema_version": 1,
        "arcs": [
            {
                "id": "A1",
                "volume_id": "V1",
                "goal": goal,
                "chapter_range": [1, total],
                "status": "detailed",
            }
        ],
        "created_at": now_iso(),
    }


def _chapter_foreshadow_ops(chapter: int, hook: str, title: str) -> List[Dict[str, Any]]:
    """非 demo 项目的确定性伏笔安排：本章 plant 一条，上一章 advance，三章前 payoff。"""
    ops: List[Dict[str, Any]] = []
    if chapter > 3:
        ops.append({"id": f"T-{chapter - 3:03d}", "op": "payoff"})
    if chapter > 1:
        ops.append({"id": f"T-{chapter - 1:03d}", "op": "advance"})
    ops.append({"id": f"T-{chapter:03d}", "op": "plant",
                "title": (hook or title or f"第{chapter}章线索")[:24]})
    return ops


def _deterministic_chapters(chapters: int, words_per_chapter: int, *, demo: bool = False,
                            cast: Optional[List[str]] = None,
                            location: str = "") -> List[Dict[str, Any]]:
    """确定性章表：demo 项目用内置示例，其余项目只用 cast/location 推导，不含内置样例。"""
    plans: List[Dict[str, Any]] = []
    cast_names = [str(name) for name in (cast or ([] if not demo else ["沈砚", "苏明远", "阿棠"]))]
    if not cast_names:
        cast_names = ["主角", "对手"]
    for index in range(1, chapters + 1):
        if demo:
            template = _DEMO_CHAPTER_TEMPLATES[(index - 1) % len(_DEMO_CHAPTER_TEMPLATES)]
            repeat = (index - 1) // len(_DEMO_CHAPTER_TEMPLATES)
            title = template["title"] if repeat == 0 else f"{template['title']}·{repeat + 1}"
            goal, conflict = template["goal"], template["conflict"]
            turn, hook = template["turn"], template["hook"]
            involved = list(template["characters_involved"])
            loc = template["location"]
            items = list(template["key_items"])
            ops = [{"id": "T-001", "op": "plant" if index == 1 else "advance"}]
        else:
            lead = cast_names[0]
            rival = cast_names[1] if len(cast_names) > 1 else "对手"
            title = f"第{index}章"
            goal = f"{lead}推进第 {index} 个转折"
            conflict = f"{lead}与{rival}围绕线索的试探"
            turn = "试探被识破，线索指向意料之外的人"
            hook = f"第{index}章末尾出现新的物证"
            involved = cast_names[:2]
            loc = location or "旧城"
            items = ["线索"]
            ops = _chapter_foreshadow_ops(index, hook, title)
        plans.append({
            "chapter": index,
            "volume": 1,
            "arc": 1,
            "title": title,
            "goal": goal,
            "conflict": conflict,
            "turn": turn,
            "hook": hook,
            "emotion_curve": ["压抑", "紧绷", "决断"],
            "pov": "C-001",
            "characters_involved": involved,
            "key_items": items,
            "location": loc,
            "story_time": _story_time(index),
            "word_target": words_per_chapter,
            "foreshadow_ops": ops,
            "hook_type": "物件",
            "status": "planned",
        })
    return plans


# --------------------------------------------------------------------------- 阶段状态


def _stage_state(store: ProjectStore) -> Dict[str, Any]:
    return read_json(os.path.join(store.paths.outline_dir, "stage_state.json"), {}) or {"stages": {}}


def _record_stage(store: ProjectStore, stage: str, *, source: str, path: str = "",
                  degraded: Optional[List[str]] = None, extra: Optional[Dict[str, Any]] = None) -> None:
    state = _stage_state(store)
    stages = state.setdefault("stages", {})
    stages[stage] = {
        "source": source,
        "path": path,
        "degraded": list(degraded or []),
        "updated_at": now_iso(),
        **(extra or {}),
    }
    state["updated_at"] = now_iso()
    atomic_write_json(os.path.join(store.paths.outline_dir, "stage_state.json"), state)


# --------------------------------------------------------------------------- architect 调用

RAW_DIR = "raw"
_MODEL_NAME_FIELDS = ("name", "姓名", "角色名", "人物名", "名称", "名字", "角色", "人物")
_MODEL_DESC_FIELDS = ("description", "描述", "简介", "人物描述", "人物介绍", "设定", "人物设定")
_COMMON_SURNAMES = set(
    "赵钱孙李周吴郑王冯陈褚卫蒋沈韩杨朱秦尤许何吕施张孔曹严华金魏陶姜戚谢邹喻柏水窦章"
    "云苏潘葛奚范彭郎鲁韦昌马苗凤花方俞任袁柳鲍史唐费廉岑薛雷贺倪汤滕殷罗毕郝邬安常"
    "乐于时傅皮卞齐康伍余元顾孟平黄和穆萧尹姚邵湛汪祁毛禹狄米贝明臧计伏成戴谈宋茅庞"
    "熊纪舒屈项祝董梁杜阮蓝闵席季麻强贾路娄危江童颜郭梅盛林刁钟徐邱骆高夏蔡田樊胡凌"
    "霍虞万支柯昝管卢莫房裘缪干解应宗丁宣贲邓郁单杭洪包诸左石崔吉钮龚程嵇邢滑裴陆荣"
    "翁荀羊惠甄曲封芮储靳汲邴糜松井段富巫乌焦巴弓牧隗山谷车侯宓蓬全郗班仰秋仲伊宫宁"
)
_NAME_IN_DESC_RE = re.compile(r"(?:姓名|名字|名称|名叫|叫)\s*[：:是为]?\s*([\u4e00-\u9fa5]{2,4})")
_DANGLING_TAIL_RE = re.compile(r"[，,、；;\s]*(?:的|事|和|与|或|在|把|被|是|而|但|就|都|对|为|从|向|将|着|地|得)$")
_CLAUSE_SPLIT_RE = re.compile(r"[，,、；;：:]")


def _raw_dir(store: ProjectStore) -> str:
    path = os.path.join(store.paths.outline_dir, RAW_DIR)
    os.makedirs(path, exist_ok=True)
    return path


def _reset_raw(store: ProjectStore, stage: str) -> None:
    """重跑阶段前清掉本阶段的旧原始输出，避免 attempt 序号和上一次混在一起。"""
    directory = _raw_dir(store)
    prefix = f"{stage}_attempt"
    for name in os.listdir(directory):
        if name.startswith(prefix) and name.endswith(".json"):
            try:
                os.remove(os.path.join(directory, name))
            except OSError:  # 清不掉不影响本次运行
                pass


def _log_raw(store: ProjectStore, stage: str, attempt: int, *, prompt: str, system: str,
             raw: str, elapsed_ms: int, ok: bool, source: str,
             degraded: Optional[List[str]] = None,
             extra: Optional[Dict[str, Any]] = None) -> str:
    """P0-3：每次 architect 调用都把 prompt、原始返回、attempt 与耗时落盘。"""
    path = os.path.join(_raw_dir(store), f"{stage}_attempt{int(attempt)}.json")
    atomic_write_json(path, {
        "stage": stage,
        "attempt": int(attempt),
        "created_at": now_iso(),
        "elapsed_ms": int(elapsed_ms),
        "ok": bool(ok),
        "source": source,
        "system": system,
        "prompt": prompt,
        "raw": raw,
        "degraded": list(degraded or []),
        **(extra or {}),
    })
    return path


class _AttemptCounter:
    """同一阶段内的调用序号（raw 文件名用），也用于报告 attempts。"""

    def __init__(self) -> None:
        self.value = 0

    def next(self) -> int:
        self.value += 1
        return self.value


def _mark_raw(store: ProjectStore, stage: str, attempt: int, *, ok: bool,
              notes: Optional[List[str]] = None) -> None:
    """把本次调用是否被阶段真正采纳回写到 raw 文件（JSON 合法 ≠ 内容可用）。"""
    path = os.path.join(_raw_dir(store), f"{stage}_attempt{int(attempt)}.json")
    data = read_json(path, {})
    if not isinstance(data, dict) or not data:
        return
    data["ok"] = bool(ok)
    data["accepted"] = bool(ok)
    if notes:
        data["degraded"] = list(data.get("degraded") or []) + list(notes)
    atomic_write_json(path, data)


def _call_architect(store: ProjectStore, router: Any, stage: str, prompt: str,
                    fallback: Dict[str, Any], *, chapters: int,
                    words_per_chapter: int, attempt: int = 1,
                    extra_meta: Optional[Dict[str, Any]] = None
                    ) -> Tuple[Optional[Dict[str, Any]], str, List[str]]:
    """调用 architect 角色；任何失败都返回 (None, "deterministic", 降级原因)。

    无论成功失败，都把 prompt 与模型原始返回写到 outline/raw/<stage>_attempt<N>.json。
    """
    if router is None:
        return None, "deterministic", []
    request = LLMRequest(
        role="architect",
        task="architect",
        system=templates.SYSTEM_ARCHITECT,
        user=prompt,
        chapter=0,
        expect_json=True,
        meta={
            "stage": stage,
            "fallback": fallback,
            "chapters": chapters,
            "words_per_chapter": words_per_chapter,
            "seed_text": store.seed_text()[:400],
            **(extra_meta or {}),
        },
    )
    raw_text = ""
    notes: List[str] = []
    source = "deterministic"
    data: Optional[Dict[str, Any]] = None
    usage: Dict[str, Any] = {}
    started = time.monotonic()
    try:
        response = router.call(request)
        raw_text = str(getattr(response, "text", "") or "")
        usage = {
            "prompt_tokens": int(getattr(response, "prompt_tokens", 0) or 0),
            "completion_tokens": int(getattr(response, "completion_tokens", 0) or 0),
            "finish_reason": str(getattr(response, "finish_reason", "") or ""),
            "model": str(getattr(response, "model", "") or ""),
        }
        candidate = first_json_object(raw_text)
        if isinstance(candidate, dict):
            data, source = candidate, "llm"
        else:
            notes.append("architect_invalid_json")
    except PolicyBlockedError:
        notes.append("architect_policy_blocked")
    except LLMError as error:
        notes.append(f"architect_failed:{error.kind}")
    except Exception as error:  # 传输层/适配层的意外错误同样只降级，不炸整条流水线
        notes.append(f"architect_failed:{type(error).__name__}")
    elapsed_ms = int((time.monotonic() - started) * 1000)
    _log_raw(store, stage, attempt, prompt=prompt, system=templates.SYSTEM_ARCHITECT,
             raw=raw_text, elapsed_ms=elapsed_ms, ok=source == "llm", source=source,
             degraded=notes, extra={"usage": usage, "meta": extra_meta or {}})
    return data, source, notes


def _pick_field(item: Dict[str, Any], fields: Tuple[str, ...]) -> str:
    for field in fields:
        value = item.get(field)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


_NAME_STOPWORDS = frozenset({
    "信息", "未知", "不详", "无名", "某人", "路人", "名字", "姓名",
    "保密", "不愿透露", "不详的老", "身份", "不详老人",
})
_NAME_BAD_TOKENS = ("的", "了", "是", "没有", "任何")


def _valid_extracted_name(name: str) -> bool:
    """v0.7.4：从描述里抽出的名字必须是 2–4 个汉字，且不能是描述性词串。

    否则会把「没有任何名字信息」抽成「信息」、「不详的老」抽成「不详的老」，
    往账本里塞造假人物。
    """
    value = str(name or "").strip()
    if not 2 <= len(value) <= 4:
        return False
    if not re.fullmatch(r"[\u4e00-\u9fa5]{2,4}", value):
        return False
    if value in _NAME_STOPWORDS:
        return False
    return not any(token in value for token in _NAME_BAD_TOKENS)


def _name_from_description(description: str) -> str:
    """从 description 里提取人名：先认「姓名：X」，再认「周牧，账务经理」这种开头。

    抽出来的候选还要过 `_valid_extracted_name`，形态不对就当没抽到（v0.7.4）。
    """
    text = str(description or "").strip()
    if not text:
        return ""
    for match in _NAME_IN_DESC_RE.finditer(text):
        candidate = match.group(1).strip()
        if _valid_extracted_name(candidate):
            return candidate
    head = re.split(r"[，。；：、,;.\s（(“\"]", text, maxsplit=1)[0].strip()
    if head and head[0] in _COMMON_SURNAMES and _valid_extracted_name(head):
        return head
    return ""


def _valid_provided_name(name: str) -> bool:
    """模型直接给的 name 也要过一遍黑名单，避免把「未知」「不详」当人名。"""
    value = str(name or "").strip()
    if not 1 <= len(value) <= 12:
        return False
    if value in _NAME_STOPWORDS:
        return False
    return not any(token in value for token in _NAME_BAD_TOKENS)


def _normalize_characters(raw: Any, fallback: List[Dict[str, Any]]
                          ) -> Tuple[List[Dict[str, Any]], List[str], bool]:
    """人物归一（v0.7.3）：字段别名都认、缺 name 从 description 提取、无名字条目丢弃并记录。

    v0.7.4：抽名/给名都要过形态校验，抽不出真名的条目记 name_missing 并丢弃，
    绝不把「信息」「未知」「不详的老」写进账本。
    返回 (characters, notes, complete)；人数不足时调用方用同一模型重试一次。
    """
    notes: List[str] = []
    characters: List[Dict[str, Any]] = []
    if not isinstance(raw, list):
        return [dict(item) for item in fallback], ["architect_cast_not_list"], False
    dropped = 0
    seen_ids = set()
    for index, item in enumerate(raw):
        if not isinstance(item, dict):
            notes.append(f"character[{index}]_not_object")
            dropped += 1
            continue
        name = _pick_field(item, _MODEL_NAME_FIELDS)
        if name and not _valid_provided_name(name):
            notes.append(f"character[{index}]_name_invalid:{name}")
            name = ""
        description = _pick_field(item, _MODEL_DESC_FIELDS)
        if not name:
            name = _name_from_description(description)
            if name:
                notes.append(f"character[{index}]_name_from_description:{name}")
        if not name:
            notes.append(f"character[{index}]_name_missing")
            dropped += 1
            continue
        char_id = str(item.get("id") or f"C-{len(characters) + 1:03d}")
        if char_id in seen_ids:
            notes.append(f"character[{index}]_duplicate_id")
            continue
        seen_ids.add(char_id)
        inventory = [
            {"item": str(inv.get("item")), "state": str(inv.get("state") or "normal"),
             "description": str(inv.get("description") or "")}
            for inv in (item.get("inventory") or [])
            if isinstance(inv, dict) and inv.get("item")
        ]
        character = bible.make_character(
            char_id,
            name,
            aliases=[str(a) for a in (item.get("aliases") or [])],
            status=str(item.get("status") or "alive"),
            location=_pick_field(item, ("location", "地点", "所在地")) or str(item.get("location") or ""),
            description=description,
            body_state=_pick_field(item, ("body_state", "身体状态", "状态")),
            psychology=_pick_field(item, ("psychology", "心理", "动机")),
            role=_pick_field(item, ("role", "身份", "定位")),
            inventory=inventory,
            first_chapter=1,
        )
        character["source"] = "architect"
        characters.append(character)
    # v0.7.4：丢弃个别无名条目不再强制整阶段重试，只要还有 ≥2 个真名就采用
    complete = len(characters) >= 2
    if len(characters) < 2:
        notes.append(f"architect_cast_too_few:{len(characters)}")
    if dropped:
        notes.append(f"architect_cast_dropped:{dropped}")
    return characters, notes, complete


def _normalize_rules(raw: Any, fallback: List[Dict[str, Any]]) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], List[str]]:
    notes: List[str] = []
    rules: List[Dict[str, Any]] = []
    if isinstance(raw, list):
        for index, item in enumerate(raw):
            if not isinstance(item, dict) or not str(item.get("statement") or "").strip():
                notes.append(f"rule[{index}]_missing_statement")
                continue
            rules.append(bible.make_rule(
                str(item.get("id") or f"W-R{index + 1:03d}"),
                str(item["statement"]).strip(),
                rule_type=str(item.get("type") or "设定"),
                hard=bool(item.get("hard", True)),
            ))
    if not rules:
        return [dict(item) for item in fallback], [], notes + ["architect_world_incomplete"]
    return rules, [], notes


def _looks_truncated(text: str) -> bool:
    """目标句是否是半句：以「事」「的」「和」等虚词收尾，或以「，、；：」等分隔符收尾。"""
    value = str(text or "").strip()
    if not value:
        return False
    if value[-1] in "，,、；;：:":
        return True
    return bool(_DANGLING_TAIL_RE.search(value))


def _repair_truncated_goal(goal: str, fallback: str) -> Tuple[str, bool]:
    """v0.7.3：截断的目标句先按分句回退修复；修不动就用兜底句，绝不原样留着。"""
    text = str(goal or "").strip()
    if not text or not _looks_truncated(text):
        return text, False
    clauses = [clause.strip() for clause in _CLAUSE_SPLIT_RE.split(text) if clause.strip()]
    while clauses and (_looks_truncated(clauses[-1]) or len(clauses[-1]) < 4):
        clauses.pop()
    candidate = "，".join(clauses).strip("，,、；;：: ")
    if len(candidate) >= 6:
        return candidate, True
    return fallback, True


def _volume_title_fallback(index: int, logline: str) -> str:
    head = str(logline or "").strip().replace("\n", " ")
    if head:
        return head[:12]
    return f"第{index}卷"


def _normalize_volumes(raw: Dict[str, Any], chapters: int, *, demo: bool = False,
                       logline: str = ""
                       ) -> Tuple[Dict[str, Any], Dict[str, Any], List[str], bool]:
    notes: List[str] = []
    volumes: List[Dict[str, Any]] = []
    for index, item in enumerate(raw.get("volumes") or []):
        if not isinstance(item, dict):
            notes.append(f"volume[{index}]_not_object")
            continue
        title = str(item.get("title") or "").strip()
        if not title:
            # P0-4：卷标题缺失用 logline 前 12 字或「第 N 卷」兜底，只记 minor，不判整卷失败
            title = _volume_title_fallback(index + 1, logline)
            notes.append(f"volume[{index}]_title_fallback:minor:{title}")
        rng = item.get("chapter_range") or [1, max(chapters, 12)]
        try:
            start, end = int(rng[0]), int(rng[1])
        except (TypeError, ValueError, IndexError):
            notes.append(f"volume[{index}]_bad_range")
            continue
        if end < start:
            start, end = min(start, end), max(start, end)
        goal = str(item.get("goal") or "").strip()
        fallback_goal = f"围绕「{title}」推进主线，闭合一条因果线"
        repaired_goal, repaired = _repair_truncated_goal(goal, fallback_goal)
        if repaired:
            # v0.7.4：以「，、；：」或虚词收尾都算截断，统一记 goal_truncated:minor
            detail = "已修复" if repaired_goal != fallback_goal else "用兜底目标句"
            notes.append(f"volume[{index}]_goal_truncated:minor:{detail}")
        volumes.append({
            "id": str(item.get("id") or f"V{index + 1}"),
            "title": title,
            "goal": repaired_goal or fallback_goal,
            "chapter_range": [start, end],
            "status": str(item.get("status") or "detailed"),
        })
    if not volumes:
        return (_deterministic_volumes(chapters, demo=demo, logline=logline),
                _deterministic_arcs(chapters, demo=demo, logline=logline),
                notes + ["architect_volumes_incomplete"], False)

    arcs: List[Dict[str, Any]] = []
    for index, item in enumerate(raw.get("arcs") or []):
        if not isinstance(item, dict):
            continue
        rng = item.get("chapter_range") or volumes[0]["chapter_range"]
        try:
            start, end = int(rng[0]), int(rng[1])
        except (TypeError, ValueError, IndexError):
            start, end = volumes[0]["chapter_range"]
        goal = str(item.get("goal") or "").strip()
        repaired_goal, repaired = _repair_truncated_goal(goal, "主线推进")
        if repaired:
            notes.append(f"arc[{index}]_goal_repaired:minor")
        arcs.append({
            "id": str(item.get("id") or f"A{index + 1}"),
            "volume_id": str(item.get("volume_id") or volumes[0]["id"]),
            "goal": repaired_goal or "主线推进",
            "chapter_range": [start, end],
            "status": str(item.get("status") or "detailed"),
        })
    if not arcs:
        arcs = [{
            "id": "A1",
            "volume_id": volumes[0]["id"],
            "goal": "主线推进",
            "chapter_range": list(volumes[0]["chapter_range"]),
            "status": "detailed",
        }]
    return ({"schema_version": 1, "volumes": volumes},
            {"schema_version": 1, "arcs": arcs}, notes, True)


def _normalize_chapters(raw: Any, count: int, words_per_chapter: int,
                        *, source: str, demo: bool = False,
                        cast: Optional[List[str]] = None,
                        location: str = "", start: int = 1,
                        volume: int = 1, arc: int = 1
                        ) -> Tuple[List[Dict[str, Any]], List[str]]:
    """只接受模型真正给出的章节，绝不用内置样例补足缺失章（v0.7.1）。

    v0.7.3：支持分批请求，start 是本批第一张的章号；模型给的 chapter 与本批
    位置对不上就跳过该条，由调用方判定本批不完整并缩到单章重试。
    """
    notes: List[str] = []
    plans: List[Dict[str, Any]] = []
    rows = raw if isinstance(raw, list) else []
    if not isinstance(raw, list):
        notes.append("chapter_table_not_list")
    cast_names = [str(name) for name in (cast or ([] if not demo else ["沈砚", "苏明远", "阿棠"]))]
    if not cast_names:
        cast_names = ["主角", "对手"]
    previous_time = None
    for offset in range(count):
        index = start + offset
        if offset >= len(rows):
            break
        item = rows[offset] if isinstance(rows[offset], dict) else {}
        if not item:
            notes.append(f"chapter_{index}_empty")
        declared = item.get("chapter")
        if declared is not None:
            try:
                declared_int = int(str(declared).strip())
            except (TypeError, ValueError):
                declared_int = None
            if declared_int is not None and declared_int != index:
                notes.append(f"chapter_number_mismatch:{declared_int}!={index}")
                continue
        title = str(item.get("title") or "").strip() or f"第{index}章"
        goal = str(item.get("goal") or "").strip()
        goal, repaired = _repair_truncated_goal(goal, title)
        if repaired:
            notes.append(f"chapter_{index}_goal_repaired:minor")
        base: Dict[str, Any] = {
            "chapter": index,
            "volume": volume,
            "arc": arc,
            "title": title,
            "goal": goal or title,
            "conflict": str(item.get("conflict") or "").strip(),
            "turn": str(item.get("turn") or "").strip(),
            "hook": str(item.get("hook") or "").strip(),
            "emotion_curve": ["压抑", "紧绷", "决断"],
            "pov": str(item.get("pov") or "C-001"),
            "characters_involved": cast_names[:2],
            "key_items": [],
            "location": str(item.get("location") or location or "旧城"),
            "story_time": _story_time(index),
            "word_target": words_per_chapter,
            "hook_type": "物件",
            "status": "planned",
            "source": source,
        }
        for key in ("conflict", "turn", "hook"):
            if not base[key]:
                notes.append(f"chapter_{index}_missing_{key}")
        if isinstance(item.get("characters_involved"), list) and item["characters_involved"]:
            base["characters_involved"] = [str(name) for name in item["characters_involved"]]
        if isinstance(item.get("key_items"), list) and item["key_items"]:
            base["key_items"] = [str(name) for name in item["key_items"]]
        if item.get("word_target"):
            try:
                base["word_target"] = max(200, int(item["word_target"]))
            except (TypeError, ValueError):
                notes.append(f"chapter_{index}_bad_word_target")

        story_time = str(item.get("story_time") or "").strip()
        parsed = rule_checks.parse_story_time(story_time) if story_time else None
        if story_time and parsed is None:
            notes.append(f"chapter_{index}_story_time_invalid")
        if parsed is None:
            story_time = _story_time(index)
        elif previous_time is not None and parsed <= previous_time:
            notes.append(f"chapter_{index}_story_time_regression")
            story_time = _story_time(index)
        base["story_time"] = story_time
        previous_time = rule_checks.parse_story_time(story_time)

        ops = item.get("foreshadow_ops")
        if isinstance(ops, list) and any(isinstance(op, dict) and op.get("id") for op in ops):
            base["foreshadow_ops"] = [op for op in ops if isinstance(op, dict) and op.get("id")]
        else:
            base["foreshadow_ops"] = _chapter_foreshadow_ops(index, base["hook"], title)
        plans.append(base)
    if len(plans) < count:
        notes.append(f"chapter_table_short:{len(plans)}/{count}@{start}")
    return plans, notes


def _fix_story_time_regressions(plans: List[Dict[str, Any]]) -> List[str]:
    """跨批校验时间线：后一批的第一次时间不能早于前一批最后一章。"""
    notes: List[str] = []
    previous = None
    for plan in sorted(plans, key=lambda item: int(item["chapter"])):
        parsed = rule_checks.parse_story_time(str(plan.get("story_time") or ""))
        if parsed is None or (previous is not None and parsed <= previous):
            plan["story_time"] = _story_time(int(plan["chapter"]))
            notes.append(f"chapter_{plan['chapter']}_story_time_regression")
        previous = rule_checks.parse_story_time(str(plan["story_time"]))
    return notes


def _chapter_batches(chapters: int, volumes: Any, chunk: int) -> List[Tuple[int, int, int]]:
    """按卷与 table_chunk_size 切批，返回 [(start, end, volume_no)]，覆盖 1..chapters。

    - 有分卷时按卷的 chapter_range 切，跨卷不混批；
    - 卷范围没覆盖到的章按单章补齐，保证不漏章；
    - 每批最多 chunk 章（默认 3，弱模型可配 1）。
    """
    chunk = max(1, int(chunk or 1))
    chapters = max(1, int(chapters))
    raw_volumes = []
    if isinstance(volumes, dict):
        raw_volumes = volumes.get("volumes") or []
    elif isinstance(volumes, list):
        raw_volumes = volumes
    spans: List[Tuple[int, int, int]] = []
    seen: set = set()
    for order, item in enumerate(raw_volumes, start=1):
        if not isinstance(item, dict):
            continue
        rng = item.get("chapter_range") or []
        try:
            start, end = int(rng[0]), int(rng[1])
        except (TypeError, ValueError, IndexError):
            continue
        if end < start:
            start, end = end, start
        start, end = max(1, start), min(chapters, end)
        if end < start:
            continue
        run_start = None
        previous = None
        for chapter in range(start, end + 1):
            if chapter in seen:
                if run_start is not None:
                    spans.append((run_start, previous, order))
                    run_start = None
                continue
            seen.add(chapter)
            if run_start is None:
                run_start = chapter
            elif chapter != previous + 1:
                spans.append((run_start, previous, order))
                run_start = chapter
            previous = chapter
        if run_start is not None:
            spans.append((run_start, previous, order))
    for chapter in range(1, chapters + 1):
        if chapter in seen:
            continue
        if spans:
            # 卷范围没覆盖到的章：连续章合成一段（避免每章单独一批）
            last_start, last_end, last_volume = spans[-1]
            if last_end + 1 == chapter and last_volume == 1:
                spans[-1] = (last_start, chapter, last_volume)
                continue
        spans.append((chapter, chapter, 1))
    if not spans:
        spans = [(1, chapters, 1)]
    spans.sort(key=lambda span: span[0])
    batches: List[Tuple[int, int, int]] = []
    for start, end, volume_no in spans:
        cursor = start
        while cursor <= end:
            stop = min(end, cursor + chunk - 1)
            batches.append((cursor, stop, volume_no))
            cursor = stop + 1
    return batches


# --------------------------------------------------------------------------- 入口


def _write_stage(store: ProjectStore, name: str, payload: Dict[str, Any]) -> str:
    path = os.path.join(store.paths.outline_dir, name)
    atomic_write_json(path, payload)
    return path


def run_stage(store: ProjectStore, stage: str, *, chapters: int = 3,
              words_per_chapter: int = 1200, genre: str = "悬疑",
              router: Any = None, force: bool = False,
              demo: Optional[bool] = None,
              table_chunk_size: int = 0) -> Dict[str, Any]:
    """执行一个反向扩写阶段；已存在产物时默认复用（可 force 重算）。

    demo=None 时读项目标记：只有显式 `--demo` 创建的临时项目才允许内置示例
    人物/地点/章表；真实项目缺少模型输出时明确报错，绝不用样例填充。
    table_chunk_size>0 时覆盖项目设置里的单批章数（v0.7.3）。
    """
    if stage not in STAGES:
        raise ProjectError(f"未知阶段：{stage}；可选：{', '.join(STAGES)}")
    store.ensure_layout()
    demo = store.is_demo() if demo is None else bool(demo)
    seed_text = store.seed_text()

    if stage == "seed":
        path = os.path.join(store.paths.outline_dir, "seed.json")
        if os.path.exists(path) and not force:
            source = (_stage_state(store)["stages"].get(stage) or {}).get("source") or "existing"
            return {"stage": stage, "path": path, "reused": True, "source": source}
        fallback = _deterministic_seed(seed_text, genre, demo=demo)
        data, source, degraded = _call_architect(
            store, router, stage,
            templates.architect_seed_prompt(seed_text, genre, chapters, words_per_chapter),
            fallback, chapters=chapters, words_per_chapter=words_per_chapter,
        )
        payload = dict(fallback)
        if source == "llm":
            if not str((data or {}).get("logline") or "").strip():
                source = "deterministic"
                degraded.append("architect_seed_invalid")
            else:
                for key in ("logline", "protagonist", "desire", "obstacle", "unique_setting",
                            "risk_level"):
                    if (data or {}).get(key):
                        payload[key] = data[key]
        payload.update({"schema_version": 1, "genre": genre, "source": source,
                        "created_at": payload.get("created_at") or now_iso()})
        written = _write_stage(store, "seed.json", payload)
        _record_stage(store, stage, source=source, path=written, degraded=degraded)
        return {"stage": stage, "path": written, "reused": False, "source": source,
                "degraded": degraded}

    if stage == "premise":
        path = os.path.join(store.paths.outline_dir, "premise.json")
        if os.path.exists(path) and not force:
            source = (_stage_state(store)["stages"].get(stage) or {}).get("source") or "existing"
            return {"stage": stage, "path": path, "reused": True, "source": source}
        seed = store.outline_seed() or _deterministic_seed(seed_text, genre, demo=demo)
        fallback = _deterministic_premise(seed, genre, demo=demo)
        data, source, degraded = _call_architect(
            store, router, stage, templates.architect_premise_prompt(seed, genre), fallback,
            chapters=chapters, words_per_chapter=words_per_chapter,
        )
        payload = dict(fallback)
        if source == "llm":
            if not str((data or {}).get("premise") or "").strip():
                source = "deterministic"
                degraded.append("architect_premise_invalid")
            else:
                for key in ("premise", "themes", "compass", "tone"):
                    if (data or {}).get(key):
                        payload[key] = data[key]
        payload.update({"schema_version": 1, "genre": genre, "source": source,
                        "created_at": payload.get("created_at") or now_iso()})
        written = _write_stage(store, "premise.json", payload)
        _record_stage(store, stage, source=source, path=written, degraded=degraded)
        return {"stage": stage, "path": written, "reused": False, "source": source,
                "degraded": degraded}

    if stage == "cast":
        docs = bible.load_bible_docs(store.root) if bible.bible_exists(store.root) else None
        if docs and docs["characters"].get("characters") and not force:
            source = (_stage_state(store)["stages"].get(stage) or {}).get("source") or "existing"
            return {"stage": stage, "reused": True, "source": source,
                    "characters": len(docs["characters"]["characters"])}
        fallback = _deterministic_cast(demo=demo)
        seed = store.outline_seed() or _deterministic_seed(seed_text, genre, demo=demo)
        premise = store.outline_premise() or _deterministic_premise(seed, genre, demo=demo)
        characters: List[Dict[str, Any]] = []
        source = "deterministic"
        degraded: List[str] = []
        counter = _AttemptCounter()
        if router is not None:
            _reset_raw(store, stage)
            for attempt_no in (1, 2):
                # P0-2：首次结果缺名/人数不足时，用同一模型简化提示再试一次
                prefix = "" if attempt_no == 1 else "retry:"
                prompt = (templates.architect_cast_prompt(seed, premise, chapters)
                          if attempt_no == 1
                          else templates.architect_cast_prompt_simple(seed, premise, chapters))
                used_attempt = counter.next()
                data, call_source, call_notes = _call_architect(
                    store, router, stage, prompt, {"characters": fallback},
                    chapters=chapters, words_per_chapter=words_per_chapter,
                    attempt=used_attempt,
                )
                degraded.extend(prefix + note for note in call_notes)
                if call_source != "llm":
                    degraded.append(f"{prefix}architect_cast_no_output")
                    continue
                candidate, norm_notes, complete = _normalize_characters(
                    (data or {}).get("characters"), fallback)
                _mark_raw(store, stage, used_attempt, ok=complete, notes=norm_notes)
                degraded.extend(prefix + note for note in norm_notes)
                if complete:
                    characters, source = candidate, "llm"
                    break
                degraded.append(f"{prefix}architect_cast_incomplete")
            if source != "llm":
                characters = fallback
                degraded.append("architect_cast_fallback：两次都没有可用人物，退回确定性模板")
        else:
            characters = fallback
        if force and docs:
            docs["characters"]["characters"] = characters
            bible.save_bible_docs(store.root, docs)
        else:
            _ensure_bible(store, characters=characters, rules=[], threads=[], plan=[], merge=True)
        written = _write_stage(store, "cast.json", {"characters": characters, "source": source})
        _record_stage(store, stage, source=source, path=written, degraded=degraded,
                      extra={"characters": len(characters), "attempts": counter.value})
        return {"stage": stage, "reused": False, "characters": len(characters),
                "source": source, "degraded": degraded, "path": written,
                "attempts": counter.value, "raw_dir": _raw_dir(store)}

    if stage == "world":
        docs = bible.load_bible_docs(store.root) if bible.bible_exists(store.root) else None
        if docs and docs["world"].get("rules") and not force:
            source = (_stage_state(store)["stages"].get(stage) or {}).get("source") or "existing"
            return {"stage": stage, "reused": True, "source": source,
                    "rules": len(docs["world"]["rules"])}
        fallback_world = _deterministic_world(demo=demo)
        fallback_rules = fallback_world["rules"]
        fallback_geography = fallback_world["geography"]
        seed = store.outline_seed() or _deterministic_seed(seed_text, genre, demo=demo)
        premise = store.outline_premise() or _deterministic_premise(seed, genre, demo=demo)
        rules, geography = fallback_rules, fallback_geography
        source = "deterministic"
        degraded: List[str] = []
        counter = _AttemptCounter()
        if router is not None:
            # P0-2：world 阶段同样加一次简化提示重试
            _reset_raw(store, stage)
            for attempt_no in (1, 2):
                prefix = "" if attempt_no == 1 else "retry:"
                prompt = (templates.architect_world_prompt(seed, premise) if attempt_no == 1
                          else templates.architect_world_prompt_simple(seed, premise))
                used_attempt = counter.next()
                data, call_source, call_notes = _call_architect(
                    store, router, stage, prompt,
                    {"rules": fallback_rules, "geography": fallback_geography},
                    chapters=chapters, words_per_chapter=words_per_chapter,
                    attempt=used_attempt,
                )
                degraded.extend(prefix + note for note in call_notes)
                if call_source != "llm":
                    degraded.append(f"{prefix}architect_world_no_output")
                    continue
                candidate_rules, _ignored, notes = _normalize_rules(
                    (data or {}).get("rules"), fallback_rules)
                _mark_raw(store, stage, used_attempt, ok=not notes, notes=notes)
                degraded.extend(prefix + note for note in notes)
                if notes:
                    degraded.append(f"{prefix}architect_world_incomplete")
                    continue
                rules, source = candidate_rules, "llm"
                candidate = (data or {}).get("geography")
                if isinstance(candidate, list) and candidate:
                    normalized = [
                        {"id": str(item.get("id") or f"W-G{idx + 1:03d}"),
                         "name": str(item.get("name") or "").strip(),
                         "description": str(item.get("description") or "")}
                        for idx, item in enumerate(candidate)
                        if isinstance(item, dict) and str(item.get("name") or "").strip()
                    ]
                    if normalized:
                        geography = normalized
                break
            if source != "llm":
                rules, geography = fallback_rules, fallback_geography
                degraded.append("architect_world_fallback：两次都没有可用规则，退回确定性模板")
        if force and docs:
            docs["world"]["rules"] = rules
            docs["world"]["geography"] = geography
            bible.save_bible_docs(store.root, docs)
        else:
            _ensure_bible(store, characters=[], rules=rules, threads=[], plan=[],
                          geography=geography, merge=True)
        written = _write_stage(store, "world.json",
                               {"rules": rules, "geography": geography, "source": source})
        _record_stage(store, stage, source=source, path=written, degraded=degraded,
                      extra={"rules": len(rules), "attempts": counter.value})
        return {"stage": stage, "reused": False, "rules": len(rules), "source": source,
                "degraded": degraded, "path": written, "attempts": counter.value,
                "raw_dir": _raw_dir(store)}

    if stage == "volume_outline":
        volumes_path = os.path.join(store.paths.outline_dir, "volumes.json")
        arcs_path = os.path.join(store.paths.outline_dir, "arcs.json")
        if os.path.exists(volumes_path) and os.path.exists(arcs_path) and not force:
            source = (_stage_state(store)["stages"].get(stage) or {}).get("source") or "existing"
            return {"stage": stage, "reused": True, "source": source}
        seed = store.outline_seed() or _deterministic_seed(seed_text, genre, demo=demo)
        premise = store.outline_premise() or _deterministic_premise(seed, genre, demo=demo)
        logline = str(seed.get("logline") or "")
        fallback_volumes = _deterministic_volumes(chapters, demo=demo, logline=logline)
        fallback_arcs = _deterministic_arcs(chapters, demo=demo, logline=logline)
        volumes, arcs = fallback_volumes, fallback_arcs
        source = "deterministic"
        degraded: List[str] = []
        counter = _AttemptCounter()
        if router is not None:
            # P0-2：volume 阶段同样加一次简化提示重试
            _reset_raw(store, stage)
            for attempt_no in (1, 2):
                prefix = "" if attempt_no == 1 else "retry:"
                prompt = (templates.architect_volumes_prompt(seed, premise) if attempt_no == 1
                          else templates.architect_volumes_prompt_simple(seed, premise))
                used_attempt = counter.next()
                data, call_source, call_notes = _call_architect(
                    store, router, stage, prompt,
                    {"volumes": fallback_volumes["volumes"], "arcs": fallback_arcs["arcs"]},
                    chapters=chapters, words_per_chapter=words_per_chapter,
                    attempt=used_attempt,
                )
                degraded.extend(prefix + note for note in call_notes)
                if call_source != "llm":
                    degraded.append(f"{prefix}architect_volumes_no_output")
                    continue
                candidate_volumes, candidate_arcs, notes, complete = _normalize_volumes(
                    data or {}, chapters, demo=demo, logline=logline)
                _mark_raw(store, stage, used_attempt, ok=complete, notes=notes)
                degraded.extend(prefix + note for note in notes)
                if complete:
                    volumes, arcs, source = candidate_volumes, candidate_arcs, "llm"
                    break
                degraded.append(f"{prefix}architect_volumes_incomplete")
            if source != "llm":
                volumes, arcs = fallback_volumes, fallback_arcs
                degraded.append("architect_volumes_fallback：两次都没有可用分卷，退回确定性模板")
        volumes = {**volumes, "source": source, "created_at": volumes.get("created_at") or now_iso()}
        arcs = {**arcs, "source": source, "created_at": arcs.get("created_at") or now_iso()}
        _write_stage(store, "volumes.json", volumes)
        written = _write_stage(store, "arcs.json", arcs)
        _record_stage(store, stage, source=source, path=written, degraded=degraded,
                      extra={"attempts": counter.value})
        return {"stage": stage, "reused": False, "source": source, "degraded": degraded,
                "volumes": len(volumes.get("volumes") or []), "attempts": counter.value,
                "raw_dir": _raw_dir(store)}

    # chapter_table
    if os.path.exists(store.paths.chapters_json) and not force:
        source = (_stage_state(store)["stages"].get(stage) or {}).get("source") or "existing"
        return {"stage": stage, "reused": True, "source": source,
                "chapters": len(store.chapter_plans())}
    seed = store.outline_seed() or _deterministic_seed(seed_text, genre, demo=demo)
    cast_names = _project_cast_names(store, demo=demo)
    location = _project_location(store, demo=demo)
    plans: List[Dict[str, Any]] = []
    source = "deterministic"
    degraded: List[str] = []
    attempts = 0
    if router is None:
        # 显式离线（use_llm=False）：确定性模板；非 demo 项目只用 cast/location 推导
        plans = _deterministic_chapters(chapters, words_per_chapter, demo=demo,
                                        cast=cast_names, location=location)
        if not demo:
            degraded.append("chapter_table_offline：未调用模型，按章表模板生成")
    else:
        # P0-1：章表不再一次要全表，按卷与 table_chunk_size 分批
        _reset_raw(store, stage)
        chunk = _table_chunk_size(store, table_chunk_size)
        try:
            plans, attempts = _generate_chapter_table(
                store, router, seed=seed, volumes=store.outline_volumes(),
                chapters=chapters, words_per_chapter=words_per_chapter,
                cast_names=cast_names, location=location, demo=demo,
                chunk=chunk, degraded=degraded,
            )
            source = "llm"
        except ProjectError:
            if not demo:
                _record_stage(store, stage, source="failed", path="", degraded=degraded,
                              extra={"chapters": 0, "attempts": attempts})
                raise
            # demo 项目才允许用内置样例补足（只出现在显式 --demo 的临时项目）
            plans = _deterministic_chapters(chapters, words_per_chapter, demo=True,
                                            cast=cast_names, location=location)
            source = "deterministic"
            degraded.append("chapter_table_demo_fallback：demo 项目用内置样例补足")
    plans = plans[:chapters]
    store.save_outline(plans, meta={"volume": 1, "arc": 1, "generated_by": "ainovel/stages",
                                    "source": source})
    docs = bible.load_bible_docs(store.root) if bible.bible_exists(store.root) else None
    name_to_id = {char["name"]: char["id"]
                  for char in ((docs or {}).get("characters", {}).get("characters") or [])}
    threads: List[Dict[str, Any]] = []
    if demo:
        threads = [bible.make_thread(t["id"], t["title"], detail=t["detail"],
                                     setup_chapter=t["setup_chapter"], due=t["due"])
                   for t in DEMO_THREADS]
    else:
        seen: set = set()
        for plan in plans:
            for op in plan.get("foreshadow_ops") or []:
                thread_id = str(op.get("id") or "")
                if op.get("op") != "plant" or not thread_id or thread_id in seen:
                    continue
                seen.add(thread_id)
                threads.append(bible.make_thread(
                    thread_id, str(op.get("title") or plan.get("hook") or plan["title"])[:40],
                    detail=str(plan.get("hook") or ""),
                    setup_chapter=int(plan["chapter"]),
                    due=[int(plan["chapter"]) + 2, int(plan["chapter"]) + 4],
                ))
    entries = []
    for plan in plans:
        ops = [op for op in (plan.get("foreshadow_ops") or []) if isinstance(op, dict)]
        entries.append(bible.make_chapter_plan_entry(
            plan["chapter"], title=plan["title"],
            cast=[name_to_id.get(name, name) for name in plan["characters_involved"]],
            location=plan["location"], story_day=None,
            plant=[str(op["id"]) for op in ops if op.get("op") == "plant"],
            advance=[str(op["id"]) for op in ops if op.get("op") == "advance"],
            payoff=[str(op["id"]) for op in ops if op.get("op") in ("payoff", "close", "closed")],
            notes={"goal": plan["goal"], "conflict": plan["conflict"],
                   "turn": plan["turn"], "hook": plan["hook"]},
        ))
    _ensure_bible(store, characters=[], rules=[], threads=threads, plan=entries, merge=True)
    _record_stage(store, stage, source=source, path=store.paths.chapters_json, degraded=degraded,
                  extra={"chapters": len(plans), "attempts": attempts})
    return {"stage": stage, "reused": False, "chapters": len(plans), "source": source,
            "degraded": degraded, "attempts": attempts, "raw_dir": _raw_dir(store)}


def _table_chunk_size(store: ProjectStore, override: Any = None) -> int:
    """单批章数：显式参数 > 项目 settings.table_chunk_size > 默认 3。"""
    for candidate in (override, (store.settings() or {}).get("table_chunk_size")):
        try:
            value = int(candidate)
        except (TypeError, ValueError):
            continue
        if value >= 1:
            return value
    return 3


def _range_ok(plans: List[Dict[str, Any]], start: int, end: int) -> bool:
    """本批章号必须严格连续且数量正确。"""
    return [int(plan.get("chapter") or 0) for plan in plans] == list(range(start, end + 1))


def _request_chapter_rows(store: ProjectStore, router: Any, *, start: int, end: int,
                          seed: Dict[str, Any], volumes: Dict[str, Any], total: int,
                          words_per_chapter: int, cast_names: List[str], location: str,
                          demo: bool, previous: Optional[Dict[str, Any]],
                          counter: _AttemptCounter, degraded: List[str],
                          single: bool = False, simple: bool = False
                          ) -> List[Dict[str, Any]]:
    """发一次章表请求并归一化；返回本批的章（可能不足，由调用方判定）。"""
    if single:
        prompt = templates.architect_chapter_single_prompt(
            seed, volumes, chapter=start, total=total, previous=previous, simple=simple)
    else:
        prompt = templates.architect_chapters_range_prompt(
            seed, volumes, start=start, end=end, total=total, previous=previous, simple=simple)
    attempt = counter.next()
    extra_meta = {"chapter_start": start, "chapter_count": end - start + 1}
    data, call_source, notes = _call_architect(
        store, router, "chapter_table", prompt, {}, chapters=total,
        words_per_chapter=words_per_chapter, attempt=attempt, extra_meta=extra_meta,
    )
    if notes:
        degraded.extend(f"chapter_table_call{attempt}:{note}" for note in notes)
    if call_source != "llm":
        return []
    plans, norm_notes = _normalize_chapters(
        (data or {}).get("chapters"), end - start + 1, words_per_chapter,
        source="llm", demo=demo, cast=cast_names, location=location, start=start,
    )
    accepted = _range_ok(plans, start, end)
    _mark_raw(store, "chapter_table", attempt, ok=accepted, notes=norm_notes)
    if norm_notes:
        degraded.extend(f"chapter_table_call{attempt}:{note}" for note in norm_notes)
    return plans


def _generate_chapter_batch(store: ProjectStore, router: Any, *, start: int, end: int,
                            seed: Dict[str, Any], volumes: Dict[str, Any], total: int,
                            words_per_chapter: int, cast_names: List[str], location: str,
                            demo: bool, previous: Optional[Dict[str, Any]],
                            counter: _AttemptCounter, degraded: List[str]
                            ) -> List[Dict[str, Any]]:
    """生成 [start, end]：整批两次不完整就缩到 1 章逐章凑，仍失败明确报错（不占位）。"""
    expected = end - start + 1
    for simple in (False, True):
        plans = _request_chapter_rows(
            store, router, start=start, end=end, seed=seed, volumes=volumes, total=total,
            words_per_chapter=words_per_chapter, cast_names=cast_names, location=location,
            demo=demo, previous=previous, counter=counter, degraded=degraded,
            simple=simple,
        )
        if _range_ok(plans, start, end):
            return plans
        degraded.append(f"chapter_batch_incomplete:{start}-{end}:{len(plans)}/{expected}")
    collected: List[Dict[str, Any]] = []
    for chapter in range(start, end + 1):
        head = collected[-1] if collected else previous
        got: List[Dict[str, Any]] = []
        for simple in (False, True):
            got = _request_chapter_rows(
                store, router, start=chapter, end=chapter, seed=seed, volumes=volumes,
                total=total, words_per_chapter=words_per_chapter, cast_names=cast_names,
                location=location, demo=demo, previous=head, counter=counter,
                degraded=degraded, single=True, simple=simple,
            )
            if _range_ok(got, chapter, chapter):
                break
            got = []
            degraded.append(f"chapter_single_incomplete:{chapter}")
        if not got:
            raise ProjectError(
                f"第 {chapter} 章生成失败：第 {start}–{end} 章整批两次不完整，"
                f"单章两次也没有返回有效章表；原始输出见 outline/{RAW_DIR}/"
                f"chapter_table_attempt*.json（请换更强的模型或降低每批章数）"
            )
        collected.extend(got)
    return collected


def _generate_chapter_table(store: ProjectStore, router: Any, *, seed: Dict[str, Any],
                            volumes: Dict[str, Any], chapters: int,
                            words_per_chapter: int, cast_names: List[str], location: str,
                            demo: bool, chunk: int, degraded: List[str]
                            ) -> Tuple[List[Dict[str, Any]], int]:
    """P0-1：按卷 + table_chunk_size 分批请求章表，校验连续后合并。"""
    counter = _AttemptCounter()
    plans: List[Dict[str, Any]] = []
    for start, end, volume_no in _chapter_batches(chapters, volumes, chunk):
        batch = _generate_chapter_batch(
            store, router, start=start, end=end, seed=seed, volumes=volumes,
            total=chapters, words_per_chapter=words_per_chapter, cast_names=cast_names,
            location=location, demo=demo, previous=plans[-1] if plans else None,
            counter=counter, degraded=degraded,
        )
        for plan in batch:
            plan["volume"] = volume_no
        plans.extend(batch)
    plans.sort(key=lambda item: int(item["chapter"]))
    numbers = [int(plan["chapter"]) for plan in plans]
    if numbers != list(range(1, chapters + 1)):
        missing = sorted(set(range(1, chapters + 1)) - set(numbers))
        detail = "、".join(f"第 {item} 章" for item in missing) or "章号不连续"
        raise ProjectError(f"章表合并失败：{detail} 缺失或重复，拒绝用占位补章")
    degraded.extend(_fix_story_time_regressions(plans))
    return plans, counter.value


def _project_cast_names(store: ProjectStore, *, demo: bool = False) -> List[str]:
    if demo:
        return [str(char["name"]) for char in DEMO_CAST]
    if bible.bible_exists(store.root):
        docs = bible.load_bible_docs(store.root)
        names = [str(char.get("name")) for char in (docs["characters"].get("characters") or [])
                 if char.get("name")]
        if names:
            return names
    return ["主角", "对手"]


def _project_location(store: ProjectStore, *, demo: bool = False) -> str:
    if demo:
        return str(DEMO_GEOGRAPHY[0]["name"])
    if bible.bible_exists(store.root):
        docs = bible.load_bible_docs(store.root)
        names = [str(item.get("name")) for item in (docs["world"].get("geography") or [])
                 if item.get("name")]
        if names:
            return names[0]
    return "旧城"


def _ensure_bible(store: ProjectStore, *, characters: List[Dict[str, Any]], rules: List[Dict[str, Any]],
                  threads: List[Dict[str, Any]], plan: List[Dict[str, Any]],
                  geography: Optional[List[Dict[str, Any]]] = None, merge: bool = True) -> None:
    """分阶段补全设定库：已存在的部分不覆盖。"""
    if not bible.bible_exists(store.root):
        bible.init_bible(
            store.root,
            characters=list(characters),
            world_rules=list(rules),
            threads=list(threads),
            chapter_plan=list(plan),
            geography=geography or [],
        )
        return
    if not merge:
        return
    docs = bible.load_bible_docs(store.root)
    changed = False
    if characters and not docs["characters"].get("characters"):
        docs["characters"]["characters"] = characters
        changed = True
    if rules and not docs["world"].get("rules"):
        docs["world"]["rules"] = rules
        changed = True
    if geography and not docs["world"].get("geography"):
        docs["world"]["geography"] = geography
        changed = True
    if threads and not docs["threads"].get("threads"):
        docs["threads"]["threads"] = threads
        changed = True
    if plan and not docs["chapter_plan"].get("chapters"):
        docs["chapter_plan"]["chapters"] = {str(entry["chapter"]): entry for entry in plan}
        changed = True
    if changed:
        bible.save_bible_docs(store.root, docs)


def create_project(
    project_dir: str,
    seed_text: str = "",
    *,
    genre: str = "悬疑",
    chapters: int = 3,
    words_per_chapter: int = 1200,
    provider: str = "mock",
    force: bool = False,
    demo: bool = False,
    bootstrap: bool = True,
) -> Dict[str, Any]:
    """初始化项目：目录、project.json、角色链、文风档案、S1–S6 与设定库。

    demo=True 时（仅 CLI `--demo` 的临时项目）才允许内置示例人物/地点/章表。
    """
    store = ProjectStore(project_dir)
    if store.exists() and not force:
        raise ProjectError(f"{store.root} 已存在项目（project.json）；如需重建请显式 force")
    store.ensure_layout()

    settings = dict(DEFAULT_SETTINGS)
    retrieval = {**DEFAULT_SETTINGS["retrieval"]}
    retrieval["embedding"] = dict(DEFAULT_SETTINGS["retrieval"]["embedding"])
    retrieval["chunking"] = dict(DEFAULT_SETTINGS["retrieval"]["chunking"])
    retrieval["rerank"] = dict(DEFAULT_SETTINGS["retrieval"]["rerank"])
    # mock demo 固定本地向量库，避免测试依赖 chromadb；真实项目默认 auto
    retrieval["backend"] = "local" if provider == "mock" else "auto"
    settings.update(
        {
            "word_target": words_per_chapter,
            "context_window": 32768 if provider == "mock" else 65536,
            "reserved_output": 4096,
            "retrieval": retrieval,
        }
    )
    project = {
        "schema_version": SCHEMA_VERSION,
        "engine_mode": "v2",
        "created_at": now_iso(),
        "title": _derive_title(seed_text),
        "genre": genre,
        "provider": provider,
        "demo": bool(demo),
        "settings": settings,
        "progress": {"chapters": {}, "last_committed_chapter": 0},
        "stats": {"cost_total_usd": 0.0, "tokens_total": 0, "elapsed_ms_total": 0, "chapters": {}},
    }
    store.save(project)

    if seed_text.strip():
        with open(store.paths.seed_md, "w", encoding="utf-8") as f:
            f.write(seed_text.strip() + "\n")
    elif not os.path.exists(store.paths.seed_md):
        with open(store.paths.seed_md, "w", encoding="utf-8") as f:
            f.write((DEMO_SEED if demo else DEFAULT_SEED).strip() + "\n")

    roles = mock_roles("mock-writer") if provider == "mock" else default_roles()
    atomic_write_json(store.paths.roles_json, roles)
    atomic_write_json(store.paths.style_json, default_style_profile())
    atomic_write_json(os.path.join(store.paths.index_dir, "meta.json"), index_meta(store))

    router = None
    if provider == "mock" and not demo:
        from ..llm.mock import MockProvider
        from ..llm.router import RoleRouter

        router = RoleRouter(roles, providers={"mock": MockProvider("mock")})

    results = []
    if bootstrap:
        for stage in STAGES:
            results.append(
                run_stage(store, stage, chapters=chapters, words_per_chapter=words_per_chapter,
                          genre=genre, router=router)
            )

    index_state: Dict[str, Any]
    try:
        from ..retrieval import ensure_index

        index_state = ensure_index(store)
    except Exception as error:  # 索引失败不能阻断项目初始化
        index_state = {"ok": False, "reason": f"{type(error).__name__}: {error}"}
    return {"project_dir": store.root, "settings": settings, "stages": results,
            "index": index_state}


def _derive_title(seed_text: str) -> str:
    first = (seed_text or "").strip().splitlines()
    line = first[0].strip().lstrip("#").strip() if first else ""
    return line[:24] or "未命名长篇"


DEFAULT_SEED = """# 旧案

一个在旧城做账的年轻人接手一桩旧账，发现一封没有署名的信。信上的日期
与一桩旧案对不上。他先怀疑管外账的同事，又发现关键物证被人动过。入夜后
旧城宵禁，街上只有巡夜人的脚步。
"""

DEMO_SEED = """# 檀香

账房沈砚在父亲死后接手顾家账目。第一日黄昏，他在书房发现一封匿名信，
信纸带着檀香味——那是南洋商船才带来的香料。父亲留下的寒铁匕首断成两截，
断口上有新锉痕。外账管事苏明远袖口也沾着同样的檀香。
"""
