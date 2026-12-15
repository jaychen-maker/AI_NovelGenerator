# ainovel/prompts/templates.py
# -*- coding: utf-8 -*-
"""提示词模板。约定：除主笔正文外，结构化任务一律要求 JSON。"""

from __future__ import annotations

import json
from typing import Any, Dict, List

SYSTEM_WRITER = (
    "你是中文长篇小说的主笔。你的任务是按给定章表写正文：具体、克制、动作先行，"
    "不写总结抒情，不解释设定，不用套话。只输出正文，不输出标题、序号或任何说明。"
)

SYSTEM_ARCHITECT = (
    "你是长篇小说的结构设计者。输出必须是严格 JSON，字段齐全、可程序校验；"
    "不要输出 Markdown 代码块以外的任何解释。"
)

SYSTEM_REVIEWER = (
    "你是长篇小说的审校。只指出真实存在的问题：与设定/状态/时间线矛盾、逻辑断裂、"
    "人物动机突变、文风出戏。每条问题必须给出原文证据与修改建议。输出严格 JSON。"
)

SYSTEM_EXTRACTOR = (
    "你是设定抽取器。只从本章正文抽取「发生变化」的事实，输出严格 JSON 增量；"
    "不确定的字段宁可不写，绝不编造。"
)


def plan_prompt(chapter: int, plan: Dict[str, Any], style_text: str) -> str:
    payload = {
        "chapter": chapter,
        "title": plan.get("title"),
        "goal": plan.get("goal"),
        "conflict": plan.get("conflict"),
        "turn": plan.get("turn"),
        "hook": plan.get("hook"),
        "location": plan.get("location"),
        "characters": plan.get("characters_involved"),
        "word_target": plan.get("word_target"),
    }
    return (
        "为下面这一章设计 3–5 个节拍（beat），不要写正文。\n"
        f"章表：{json.dumps(payload, ensure_ascii=False)}\n"
        f"文风要求：{style_text}\n"
        "输出 JSON：{\"beats\":[{\"goal\":\"\",\"action\":\"\",\"turn\":\"\"}],"
        "\"emotion_curve\":[\"\",\"\"],\"hook\":\"\"}"
    )


def draft_prompt(context_text: str, chapter: int, word_target: int) -> str:
    return (
        f"{context_text}\n\n"
        "写作要求：\n"
        f"1. 只写第 {chapter} 章正文，约 {word_target} 字，不分节、不加小标题、不用 Markdown。\n"
        "2. 严格服从【P0·style】与【P0·task】；P1 的硬事实不可违背。\n"
        "3. 场景要有具体动作、器物、声音与空间关系；情绪只写身体反应和台词。\n"
        "4. 章末停在具体动作或一句台词上。\n"
        "现在开始写正文："
    )


def segment_prompt(context_text: str, chapter: int, index: int, total: int,
                   beat: Dict[str, Any], previous_tail: str, word_target: int) -> str:
    """分段写作（v0.7.1）：一次只写一个节拍，便于小模型稳定产出 600–900 字。"""
    beat_text = "；".join(str(beat.get(key)) for key in ("goal", "action", "turn")
                          if beat.get(key)) or str(beat)
    return (
        f"{context_text}\n\n"
        f"写作要求：只写第 {chapter} 章的第 {index}/{total} 个节拍，"
        f"约 {word_target} 字（不要少于 600 字，不要超过 900 字）。\n"
        f"【本节拍】{beat_text}\n"
        f"【上一段结尾】{previous_tail or '（本章开头，直接进入场景）'}\n"
        "1. 只写本节拍，不加标题、不分节、不总结全章、不提前收束。\n"
        "2. 与上一段自然衔接；写具体动作、器物、声音与空间关系，情绪只写身体反应和台词。\n"
        "3. 结尾停在一个动作或一句台词上，给下一拍留入口。\n"
        "现在开始写："
    )


def audit_prompt(chapter: int, text: str, facts_text: str) -> str:
    return (
        f"审校第 {chapter} 章正文。\n【已知事实】\n{facts_text}\n\n【正文】\n{text}\n\n"
        "只找语义层问题（规则层已单独检查）：人物动机突变、关系态度无铺垫反转、"
        "设定解释冲突、逻辑断裂、出戏句。\n"
        "输出 JSON：{\"issues\":[{\"type\":\"\",\"severity\":\"major|minor\",\"evidence\":\"原文句子\","
        "\"paragraph\":0,\"suggestion\":\"\"}]}；没有问题时输出 {\"issues\":[]}。"
    )


def style_prompt(chapter: int, text: str, style_text: str) -> str:
    return (
        f"以文风质检员身份检查第 {chapter} 章。\n【文风要求】\n{style_text}\n\n【正文】\n{text}\n\n"
        "找出 AI 腔与出戏句：万能抒情句、形容词堆叠、说明文连接词、神态加说话过多、"
        "对话没有人物区分度、段落节奏单一。\n"
        "输出 JSON：{\"issues\":[{\"type\":\"style\",\"severity\":\"minor\",\"evidence\":\"原文\","
        "\"paragraph\":0,\"suggestion\":\"\"}]}；没有问题时输出 {\"issues\":[]}。"
    )


def revise_prompt(chapter: int, blocks: List[Dict[str, Any]], issues: List[Dict[str, Any]],
                  style_text: str) -> str:
    return (
        f"修订第 {chapter} 章中标出的段落。只改这些段落，不得改动情节走向、不得增删角色与事件。\n"
        f"【文风要求】\n{style_text}\n\n"
        f"【待改段落】\n{json.dumps(blocks, ensure_ascii=False, indent=2)}\n\n"
        f"【问题清单】\n{json.dumps(issues, ensure_ascii=False, indent=2)}\n\n"
        "输出 JSON：{\"paragraphs\":[{\"index\":原段落序号,\"text\":\"改写后的整段\"}]}，"
        "段落序号必须与输入一致；没有把握时保留原句。"
    )


def extract_prompt(chapter: int, text: str, characters: List[Dict[str, Any]],
                   threads: List[Dict[str, Any]]) -> str:
    char_brief = [
        {"id": c.get("id"), "name": c.get("name"), "status": c.get("status")} for c in characters
    ]
    thread_brief = [
        {"id": t.get("id"), "title": t.get("title"), "status": t.get("status")} for t in threads
    ]
    return (
        f"从第 {chapter} 章正文抽取增量事实。\n"
        f"【人物】{json.dumps(char_brief, ensure_ascii=False)}\n"
        f"【伏笔】{json.dumps(thread_brief, ensure_ascii=False)}\n"
        f"【正文】\n{text}\n\n"
        "输出 JSON：{\"chapter\":%d,\"events\":[{\"summary\":\"\",\"participants\":[],\"location\":\"\"}],"
        "\"state_changes\":[{\"char\":\"C-001\",\"field\":\"body_state\",\"to\":\"\",\"cause\":\"\","
        "\"evidence\":\"原文引句\"}],\"relation_changes\":[],\"new_entities\":[],"
        "\"threads\":{\"opened\":[],\"advanced\":[{\"id\":\"T-001\",\"evidence\":\"\"}],\"closed\":[]},"
        "\"l0\":{\"summary\":\"200–300字\",\"events\":[],\"open_threads\":[],\"style_notes\":\"\"}}\n"
        "要求：每个 op 必须有 evidence；没有变化就留空数组，不要编造。"
    ) % chapter


def extract_retry_prompt(errors: str) -> str:
    return (
        "上一次输出未通过 schema 校验，原因：" + (errors or "格式不合规") + "\n"
        "请严格按要求的字段与类型重新输出 JSON：不要改章节号，不要编造人物 id，"
        "state_changes 的 field 只能用 status/location/body_state/psychology/description/"
        "arc_stage/last_seen_chapter/role/aliases，每条都要有 evidence，l0.summary 不能为空。"
    )


def summary_prompt(start: int, end: int, l0_summaries: List[Dict[str, Any]]) -> str:
    return (
        f"把第 {start}–{end} 章的章摘要压缩成一条块摘要（400–600 字）。\n"
        f"【章摘要】{json.dumps(l0_summaries, ensure_ascii=False)}\n"
        "保留：主线推进、人物状态变化、未回收线索。输出 JSON："
        "{\"summary\":\"\",\"open_threads\":[\"\"]}"
    )


def architect_seed_prompt(seed: str, genre: str, chapters: int, words_per_chapter: int) -> str:
    return (
        "把用户输入扩写成故事种子（雪花法第 1 层，100–200 字）。\n"
        f"用户输入：{seed}\n类型：{genre}；计划 {chapters} 章，每章约 {words_per_chapter} 字。\n"
        "输出 JSON：{\"logline\":\"100–200字\",\"protagonist\":\"\",\"desire\":\"\",\"obstacle\":\"\","
        "\"unique_setting\":\"\",\"risk_level\":\"low|medium|high\"}"
    )


def architect_premise_prompt(seed_json: Dict[str, Any], genre: str) -> str:
    return (
        "把故事种子扩写成 400–500 字梗概（雪花法第 2 层），并给出终局方向。\n"
        f"种子：{json.dumps(seed_json, ensure_ascii=False)}\n类型：{genre}\n"
        "输出 JSON：{\"premise\":\"400–500字，含三幕转折\",\"themes\":[\"\"],"
        "\"compass\":\"终局方向+3–5条长线\",\"tone\":\"\"}"
    )


def architect_cast_prompt(seed_json: Dict[str, Any], premise: Dict[str, Any], chapters: int) -> str:
    return (
        "按种子与梗概设计 3–6 个核心人物（雪花法第 3 层），要有欲望、缺陷与互相牵制的关系。\n"
        f"种子：{json.dumps(seed_json, ensure_ascii=False)}\n"
        f"梗概：{json.dumps(premise, ensure_ascii=False)}\n"
        f"预计 {chapters} 章。\n"
        "输出 JSON：{\"characters\":[{\"id\":\"C-001\",\"name\":\"\",\"aliases\":[],"
        "\"role\":\"protagonist|rival|ally|mentor|father\",\"status\":\"alive|dead|missing\","
        "\"location\":\"\",\"description\":\"\",\"body_state\":\"\",\"psychology\":\"\","
        "\"inventory\":[{\"item\":\"\",\"state\":\"normal\",\"description\":\"\"}]}]}"
    )


def architect_world_prompt(seed_json: Dict[str, Any], premise: Dict[str, Any]) -> str:
    return (
        "设计世界观硬规则与主要地点（雪花法第 3 层）。规则必须可被正文违反与检查。\n"
        f"种子：{json.dumps(seed_json, ensure_ascii=False)}\n"
        f"梗概：{json.dumps(premise, ensure_ascii=False)}\n"
        "输出 JSON：{\"rules\":[{\"id\":\"W-R001\",\"statement\":\"\",\"type\":\"法则|时间|设定\"}],"
        "\"geography\":[{\"id\":\"W-G001\",\"name\":\"\",\"description\":\"\"}]}"
    )


def architect_volumes_prompt(seed_json: Dict[str, Any], premise: Dict[str, Any]) -> str:    return (
        "按梗概设计前两卷与首弧（雪花法第 3 层）。\n"
        f"种子：{json.dumps(seed_json, ensure_ascii=False)}\n"
        f"梗概：{json.dumps(premise, ensure_ascii=False)}\n"
        "输出 JSON：{\"volumes\":[{\"id\":\"V1\",\"title\":\"\",\"goal\":\"\",\"chapter_range\":[1,50],"
        "\"status\":\"detailed\"}],\"arcs\":[{\"id\":\"A1\",\"volume_id\":\"V1\",\"goal\":\"\","
        "\"chapter_range\":[1,12],\"status\":\"detailed\"}]}"
    )


def architect_chapters_prompt(seed_json: Dict[str, Any], volumes: Dict[str, Any],
                              count: int) -> str:
    return (
        f"把首弧拆成 {count} 章章表（雪花法第 4 层）。每章必须有 goal / conflict / turn / hook。\n"
        f"种子：{json.dumps(seed_json, ensure_ascii=False)}\n"
        f"卷弧：{json.dumps(volumes, ensure_ascii=False)}\n"
        "输出 JSON：{\"chapters\":[{\"chapter\":1,\"title\":\"\",\"goal\":\"\",\"conflict\":\"\","
        "\"turn\":\"\",\"hook\":\"\",\"characters_involved\":[\"\"],\"location\":\"\","
        "\"story_time\":\"\",\"word_target\":3000}]}"
    )
