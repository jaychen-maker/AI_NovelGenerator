# tests/test_style_loop.py
# -*- coding: utf-8 -*-
"""验收点：去 AI 味闭环最多两轮、只改问题 span、每轮记录前后指标。"""

from __future__ import annotations

import json
import os
import re

from conftest import make_runner
from ainovel.llm.mock import MockProvider
from ainovel.llm.roles import default_style_profile
from ainovel.quality import style as style_checks
from ainovel.quality.detector import detection_issues, measure
from ainovel.quality.loop import StyleLoop
from ainovel.quality.reviser import apply_revisions, revision_blocks
from ainovel.util import read_json

PROFILE = default_style_profile()

BAD_TEXT = (
    "他推开门。屋里很静。空气仿佛凝固了，他心里五味杂陈，难以形容。\n\n"
    "灯芯爆了一下。他不由得停住脚。空气中弥漫着一股旧纸味，他深深地吸了一口气。\n\n"
    "阿棠站在门框边。她眼底闪过一丝慌乱，又很快低下去。\n\n"
    "他把铜钥匙收进袖口。指腹在封口上蹭了一下。廊下没人。\n\n"
    "雨停了。檐水还在滴。他微微地把灯往前挪了一点，然后坐下。\n\n"
    "门外有脚步。他没有回头。"
)


def _clean(paragraph: str) -> str:
    cleaned = paragraph
    for word in PROFILE["banned_words"]:
        cleaned = cleaned.replace(word, "")
    parts = []
    for sentence in re.split(r"(?<=[。！？])", cleaned):
        if len(sentence) > 40 and "，" in sentence:
            chunks = sentence.split("，")
            mid = max(1, len(chunks) // 2)
            parts.append("，".join(chunks[:mid]) + "。")
            parts.append("，".join(chunks[mid:]))
        elif sentence.strip():
            parts.append(sentence)
    cleaned = re.sub(r"。[。]+", "。", "".join(parts)).strip()
    return cleaned or paragraph


def _issues(text):
    return style_checks.check_style(text, PROFILE) + detection_issues(text, PROFILE)


def test_loop_reduces_score_and_records_metrics():
    before = measure(BAD_TEXT, PROFILE, _issues(BAD_TEXT))
    assert before["score"] > 35

    def revise(text, targets):
        blocks = revision_blocks(text, targets)
        revised = [{"index": block["index"], "text": _clean(block["text"])} for block in blocks]
        new_text, replaced = apply_revisions(text, revised)
        return new_text, replaced, _issues(new_text)

    result = StyleLoop(profile=PROFILE, max_rounds=2, threshold=35).run(
        BAD_TEXT, _issues(BAD_TEXT), revise
    )

    assert 1 <= result.rounds <= 2, "闭环最多两轮"
    assert result.metrics_after["score"] < result.metrics_before["score"]
    for row in result.history:
        assert row["before"]["score"] >= row["after"]["score"]
        assert "avg_sentence_len" in row["before"]
        assert row["replaced_paragraphs"] >= 0
        assert row["targets"] >= 1


def test_loop_only_touches_problem_paragraphs():
    paragraphs = [paragraph for paragraph in BAD_TEXT.split("\n\n")]
    touched = []

    def revise(text, targets):
        blocks = revision_blocks(text, targets)
        touched.extend(block["index"] for block in blocks)
        revised = [{"index": block["index"], "text": _clean(block["text"])} for block in blocks]
        new_text, replaced = apply_revisions(text, revised)
        return new_text, replaced, _issues(new_text)

    result = StyleLoop(profile=PROFILE, max_rounds=1, threshold=35).run(
        BAD_TEXT, _issues(BAD_TEXT), revise
    )
    assert set(touched).issubset(set(range(len(paragraphs))))
    updated = result.text.split("\n\n")
    untouched = [i for i in range(len(paragraphs)) if i not in set(touched)]
    for index in untouched:
        assert updated[index] == paragraphs[index], "未命中的段落不能被改写"


def test_loop_stops_when_no_located_targets():
    clean = "青石巷的檐水还在滴。沈砚把铜钥匙收进袖口。廊下没人。"
    result = StyleLoop(profile=PROFILE, max_rounds=2, threshold=35).run(clean, [], lambda *_: None)
    assert result.rounds == 0
    assert result.converged is True
    assert result.stopped_reason == "converged"


def test_engine_records_style_rounds_in_json(store):
    provider = MockProvider("mock", draft_text=BAD_TEXT)
    runner, _provider, _router = make_runner(store, provider=provider, min_words_ratio=0)
    result = runner.run(1)
    assert result.committed is True
    assert 0 <= result.revisions <= 2

    style_path = os.path.join(store.root, "drafts", "0001.style.json")
    assert os.path.exists(style_path), "每轮指标必须落盘"
    doc = read_json(style_path, {})
    assert doc["threshold"] == 35
    assert doc["rounds"] == result.revisions
    assert "metrics_before" in doc and "metrics_after" in doc
    assert doc["metrics_after"]["score"] <= doc["metrics_before"]["score"]

    final = open(store.paths.final_md(1), encoding="utf-8").read()
    assert "难以形容" not in final, "问题段落应被实际改写"
    assert "五味杂陈" not in final
