# ainovel/llm/mock.py
# -*- coding: utf-8 -*-
"""离线 mock provider：不联网、不花钱，产出结构合法的中文内容。

用途：
- CLI demo（`--provider mock`）与 pytest；
- 通过 failures 参数注入 policy/rate_limit/timeout/empty/invalid_json 等错误，
  验证降级与「本章切本地」。
"""

from __future__ import annotations

import json
import re
import time
from typing import Any, Dict, List, Optional

from ..domain import LLMRequest, LLMResponse, ModelBinding
from ..errors import error_for_kind
from ..util import estimate_tokens

_SHORT_LINES = [
    "门外有脚步。",
    "灯芯爆了一下。",
    "雨停了。",
    "屋里很静。",
    "他没有回头。",
    "风从门缝里钻进来。",
    "水还在滴。",
    "没有人说话。",
]

_DIALOGUES = [
    "你来晚了",
    "这茶是谁泡的",
    "东西还在你身上吗",
    "先坐下",
    "谁在外面",
    "天亮之前必须走",
]

_PARAGRAPHS = [
    "{loc}的檐水还在滴。{name}把手里的{item}收进袖口，指腹在封口上蹭了一下。{beat}廊下没人，只有灯在晃。",
    "门从里面推开。{other}站在半步外，肩膀抵着门框。{beat}“{dialogue}。”{name}没接话，把伞靠在墙边。",
    "灯芯爆了一下。桌上有两只碗，一只已经空了。{beat}{name}数着自己的呼吸，数到第三下才开口。",
    "巷子深处传来木门合上的声音。{name}停住脚，回头看了一眼。{beat}“{dialogue}？”没有人回答。",
    "雨在半夜停了。{loc}的石阶上积着水，映出半扇窗。{beat}{other}蹲下去，用手指抹了一道水痕。",
    "茶凉了，杯底留着一圈褐色的印。{name}把杯子转了半圈，又放下。{beat}“{dialogue}？”{other}没有作声。",
    "窗纸破了一个小口，风从那里钻进来。{beat}{name}把灯往前挪了挪，火苗歪向一边。屋里静得能听见水声。",
    "后院的柴堆塌了半边。{other}踩着碎木走过去，鞋底沾了泥。{beat}{name}跟在后头，手一直按着{item}。",
    "天快亮的时候，{loc}起了雾。{name}靠在门框上，眼睛没有闭。{beat}“{dialogue}。”{other}把外衣递过去。",
    "桌沿有一道旧划痕。{name}用指甲顺着划痕走了一遍，停在中段。{beat}“{dialogue}。”{other}把头低下去。",
    "风把门吹开又合上。{other}伸手扶住门板，指背上有一道新伤。{beat}{name}看见了，什么也没问。",
    "巷口的灯灭了。{name}把{item}放回怀里，起身去熄灯。{beat}灯灭之后，屋里只剩两个人的呼吸。他推开门，往巷子深处走。",
]


_CHAPTER_TAGS = [
    "檐水顺着瓦沟滴到石阶上，声音一下轻一下重",
    "楼道的灯灭了一盏，墙上的影子跟着短了半截",
    "风把窗纸吹得鼓起，又慢慢贴回木框上",
    "远处电梯响了一声，停在没人按过的楼层",
    "桌上的茶凉透了，杯底留着一圈浅褐色的印",
    "雨点打在铁皮雨棚上，先是密，后来稀了",
    "旧钟走到整点，却没有响，只抖了一下指针",
    "纸页翻过去又翻回来，边角被手指磨得发毛",
    "巷口的狗叫了两声，随后整条街都安静下来",
    "雾气贴着地面走，把门槛淹掉了半寸",
    "钢笔在纸上停住，墨点慢慢洇开成一个圆",
    "门轴缺了油，推开时发出一声短促的响",
]


def _ensure_period(text: str) -> str:
    text = (text or "").strip()
    if not text:
        return ""
    return text if text[-1] in "。！？…" else text + "。"


def _draft_text(meta: Dict[str, Any]) -> str:
    plan = meta.get("plan") or {}
    chapter_plan = meta.get("chapter_plan") or {}
    beats: List[str] = []
    for beat in plan.get("beats") or []:
        if isinstance(beat, dict):
            text = beat.get("action") or beat.get("summary") or beat.get("goal") or ""
        else:
            text = str(beat)
        text = _ensure_period(text)
        if text:
            beats.append(text)
    if not beats:
        goal = _ensure_period(str(chapter_plan.get("goal") or chapter_plan.get("title") or "他把线索收好"))
        beats = [goal]
    # 每章加入不同细节，避免连续章节正文近似重复（v0.7.2 跨章查重）
    chapter_no = int(meta.get("chapter") or 0)
    if chapter_no:
        tag = _CHAPTER_TAGS[(chapter_no - 1) % len(_CHAPTER_TAGS)]
        beats = [f"{beat}{tag}。" for beat in beats]

    characters = [c for c in (meta.get("characters") or []) if isinstance(c, dict)]
    names = [c.get("name") for c in characters if c.get("name") and c.get("status") != "dead"]
    if not names:
        names = ["主角"]
    item = meta.get("key_item") or (chapter_plan.get("key_items") or ["铜钥匙"])[0]
    loc = meta.get("location") or chapter_plan.get("location") or "旧城"
    target_chars = int(meta.get("word_target") or 1500)
    count = max(6, min(30, int(target_chars / 54) + 1))

    paragraphs: List[str] = []
    for i in range(count):
        template = _PARAGRAPHS[i % len(_PARAGRAPHS)]
        paragraph = template.format(
            loc=loc,
            name=names[i % len(names)],
            other=names[(i + 1) % len(names)] if len(names) > 1 else "来人",
            item=item,
            beat=beats[i % len(beats)],
            dialogue=_DIALOGUES[i % len(_DIALOGUES)],
        )
        # 末段固定在最后一个模板，保证章末停在动作上
        if i == count - 1:
            paragraph = _PARAGRAPHS[-1].format(
                loc=loc,
                name=names[0],
                other=names[-1],
                item=item,
                beat=beats[-1],
                dialogue=_DIALOGUES[-1],
            )
        paragraphs.append(paragraph)
    return "\n\n".join(paragraphs)


def _plan_json(meta: Dict[str, Any]) -> str:
    chapter_plan = meta.get("chapter_plan") or {}
    goal = chapter_plan.get("goal") or "推进本章主线"
    conflict = chapter_plan.get("conflict") or "与对手的试探"
    turn = chapter_plan.get("turn") or "试探被识破"
    cast = meta.get("characters") or []
    lead = cast[0].get("name") if cast else "主角"
    rival = cast[1].get("name") if len(cast) > 1 else "对手"
    beats = [
        {"goal": goal, "action": f"{lead}在{meta.get('location') or '屋里'}核对线索", "turn": "发现细节不对"},
        {"goal": conflict, "action": f"{lead}试探{rival}", "turn": turn},
        {"goal": "收束本章", "action": f"{lead}把线索收进怀里", "turn": "留下新的疑点"},
    ]
    return json.dumps(
        {
            "beats": beats,
            "emotion_curve": ["压抑", "紧绷", "决断"],
            "hook": chapter_plan.get("hook") or "门外多了一双湿鞋",
            "pov": chapter_plan.get("pov") or "",
        },
        ensure_ascii=False,
    )


def _sanitize_paragraph(text: str, banned: List[str]) -> str:
    cleaned = text
    for word in banned:
        cleaned = cleaned.replace(word, "")
    # 长句在逗号处切开，制造长短交替
    sentences = re.split(r"(?<=[。！？])", cleaned)
    out: List[str] = []
    for sentence in sentences:
        if len(sentence) > 42 and "，" in sentence:
            parts = sentence.split("，")
            mid = max(1, len(parts) // 2)
            out.append("，".join(parts[:mid]) + "。")
            out.append("，".join(parts[mid:]))
        elif sentence.strip():
            out.append(sentence)
    cleaned = "".join(out)
    cleaned = re.sub(r"。[。]+", "。", cleaned).strip()
    return cleaned


def _revise_json(meta: Dict[str, Any]) -> str:
    banned = meta.get("banned_words") or []
    items = meta.get("paragraphs") or []
    revised = []
    for item in items:
        index = item.get("index")
        text = item.get("text") or ""
        revised.append({"index": index, "text": _sanitize_paragraph(text, banned)})
    return json.dumps({"paragraphs": revised}, ensure_ascii=False)


def _extract_json(meta: Dict[str, Any]) -> str:
    chapter = int(meta.get("chapter") or 1)
    chapter_plan = meta.get("chapter_plan") or {}
    cast = [c for c in (meta.get("characters") or []) if isinstance(c, dict)]
    participants = [c.get("id") for c in cast if c.get("id")]
    goal = chapter_plan.get("goal") or chapter_plan.get("title") or "推进主线"
    location = chapter_plan.get("location") or meta.get("location") or ""
    thread_ids = [t.get("id") for t in (meta.get("threads") or []) if t.get("id")]
    delta = {
        "chapter": chapter,
        "events": [
            {
                "summary": f"第{chapter}章：{goal}",
                "participants": participants,
                "location": location,
            }
        ],
        "state_changes": [
            {
                "char": char_id,
                "field": "last_seen_chapter",
                "to": chapter,
                "cause": "本章出场",
                "evidence": f"第{chapter}章正文",
            }
            for char_id in participants
        ],
        "relation_changes": [],
        "new_entities": [],
        "threads": {
            "opened": [],
            "advanced": [{"id": tid, "evidence": f"第{chapter}章推进"} for tid in thread_ids[:1]],
            "closed": [],
        },
    }
    summary = {
        "summary": f"{goal}。{chapter_plan.get('turn') or ''}".strip("。") + "。",
        "events": [{"summary": goal, "chapter": chapter}],
        "open_threads": thread_ids[:2],
        "style_notes": "长短句交替，章末停在动作上。",
    }
    return json.dumps({**delta, "l0": summary}, ensure_ascii=False)


def _summary_json(meta: Dict[str, Any]) -> str:
    start = meta.get("range") or [1, 5]
    return json.dumps(
        {
            "summary": f"第{start[0]}–{start[1]}章：主线推进，人物关系保持紧张。",
            "open_threads": [],
        },
        ensure_ascii=False,
    )


def _architect_json(meta: Dict[str, Any]) -> str:
    """六阶段扩写的 mock 产物。

    优先回显调用方给的 architect_response / fallback（阶段模块会把确定性模板
    作为 fallback 传进来，保证 mock demo 内容稳定）；没有时按 stage 给通用 JSON。
    """
    for key in ("architect_response", "fallback"):
        payload = meta.get(key)
        if isinstance(payload, dict) and payload:
            return json.dumps(payload, ensure_ascii=False)

    stage = str(meta.get("stage") or "")
    chapters = int(meta.get("chapters") or 3)
    words = int(meta.get("words_per_chapter") or 1200)
    seed_text = str(meta.get("seed_text") or "").strip().replace("\n", " ")[:160]
    logline = seed_text or "一个普通人在旧城里被卷进一桩旧案，必须在真相与安稳之间选择。"

    if stage == "seed":
        payload = {
            "logline": logline,
            "protagonist": "主角",
            "desire": "查清旧案真相",
            "obstacle": "对手掌握关键证据并不断试探",
            "unique_setting": "旧城的雨夜与一封信",
            "risk_level": "low",
        }
    elif stage == "premise":
        payload = {
            "premise": f"{logline}故事从中段的一次试探开始，主角先被误导，再发现关键物证，"
                       "最终在公开真相与保住身边人之间做出选择。",
            "themes": ["信任", "代价"],
            "compass": "终局：主角公开真相，代价是失去旧身份。",
            "tone": "克制冷硬",
        }
    elif stage == "cast":
        payload = {
            "characters": [
                {"id": "C-001", "name": "主角", "role": "protagonist", "status": "alive",
                 "location": "旧城", "description": "谨慎，习惯先听完再开口。"},
                {"id": "C-002", "name": "对手", "role": "rival", "status": "alive",
                 "location": "旧城", "description": "掌控旧案的关键证据。"},
            ]
        }
    elif stage == "world":
        payload = {
            "rules": [
                {"id": "W-R001", "statement": "旧城入夜后宵禁，街上只有巡夜人。", "type": "时间"},
                {"id": "W-R002", "statement": "关键物证只有一件，且不可复制。", "type": "设定"},
            ],
            "geography": [
                {"id": "W-G001", "name": "旧城", "description": "两进院落与一条石巷。"},
            ],
        }
    elif stage == "volume_outline":
        payload = {
            "volumes": [{"id": "V1", "title": "第一卷", "goal": "查清旧案的第一层",
                         "chapter_range": [1, max(chapters, 12)], "status": "detailed"}],
            "arcs": [{"id": "A1", "volume_id": "V1", "goal": "从被动卷入到主动查案",
                      "chapter_range": [1, max(chapters, 12)], "status": "detailed"}],
        }
    elif stage == "chapter_table":
        # v0.7.3：章表分批请求时只回本批区间，和真实模型的分批行为保持一致
        try:
            start = max(1, int(meta.get("chapter_start") or 1))
            count = max(1, int(meta.get("chapter_count") or chapters))
        except (TypeError, ValueError):
            start, count = 1, chapters
        payload = {"chapters": [
            {
                "chapter": index,
                "title": f"第{index}章",
                "goal": "推进主线并查一条线索",
                "conflict": "要不要把线索交出去",
                "turn": "线索指向意料之外的人",
                "hook": "门外多了一双湿鞋",
                "characters_involved": ["主角", "对手"],
                "location": "旧城",
                "story_time": f"第{index}日 黄昏",
                "word_target": words,
            }
            for index in range(start, min(chapters, start + count - 1) + 1)
        ]}
    else:
        payload = {"ok": True, "stage": stage}
    return json.dumps(payload, ensure_ascii=False)


class MockProvider:
    """确定性 mock：同一输入永远同一输出，便于断点与重复提交测试。"""

    name = "mock"

    def __init__(
        self,
        label: str = "mock",
        *,
        failures: Optional[Dict[str, Any]] = None,
        latency_ms: int = 3,
        draft_text: Optional[str] = None,
        reviewer_issues: Optional[List[Dict[str, Any]]] = None,
        overrides: Optional[Dict[str, str]] = None,
    ) -> None:
        self.label = label
        self.failures: Dict[str, Any] = dict(failures or {})
        self.latency_ms = latency_ms
        self.draft_text = draft_text
        self.reviewer_issues = reviewer_issues
        self.overrides: Dict[str, str] = dict(overrides or {})
        self.calls: List[Dict[str, Any]] = []

    def _maybe_fail(self, task: str, binding: ModelBinding, request: LLMRequest) -> None:
        spec = self.failures.get(task)
        if not spec:
            return
        kind: str
        if isinstance(spec, list):
            if not spec:
                return
            kind = spec.pop(0)
        else:
            kind = str(spec)
        raise error_for_kind(
            kind,
            f"[{self.label}] 注入错误：{kind}（task={task}）",
            provider=self.label,
            model=binding.model,
        )

    def complete(self, binding: ModelBinding, request: LLMRequest) -> LLMResponse:
        started = time.monotonic()
        self.calls.append({"task": request.task, "role": request.role, "chapter": request.chapter,
                           "binding": binding.name, "label": self.label})
        self._maybe_fail(request.task, binding, request)
        if self.latency_ms:
            time.sleep(self.latency_ms / 1000.0)

        meta = request.meta or {}
        task = request.task
        text = self.overrides.get(task)
        if text is not None:
            if not text.strip():
                raise error_for_kind("empty", "mock override 为空", provider=self.label, model=binding.model)
        elif task == "plan":
            text = _plan_json(meta)
        elif task == "draft" or task.startswith("segment"):
            text = self.draft_text if self.draft_text is not None else _draft_text(meta)
        elif task == "revise":
            text = _revise_json(meta)
        elif task in ("audit", "style_detect"):
            text = json.dumps({"issues": self.reviewer_issues or []}, ensure_ascii=False)
        elif task == "extract":
            text = _extract_json(meta)
        elif task in ("summary", "summarize"):
            text = _summary_json(meta)
        elif task == "architect":
            text = _architect_json(meta)
        else:
            text = json.dumps({"ok": True, "task": task}, ensure_ascii=False)

        if not text.strip():
            raise error_for_kind("empty", "mock 返回空内容", provider=self.label, model=binding.model)

        prompt_tokens = estimate_tokens(request.system) + estimate_tokens(request.user)
        completion_tokens = estimate_tokens(text)
        elapsed = max(1, int((time.monotonic() - started) * 1000))
        return LLMResponse(
            text=text,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            latency_ms=elapsed,
            finish_reason="stop",
            binding=binding.name,
            provider=self.label,
            model=binding.model,
            local=True,
        )
