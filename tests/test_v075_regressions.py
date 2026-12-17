# tests/test_v075_regressions.py
# -*- coding: utf-8 -*-
"""v0.7.5 回归：第四轮真实 3B 读稿暴露的五类工程问题，全部离线验证。

P0-1 提示词尾巴泄漏 → 脚手架行剔除；
P0-2 身份硬事实 + unknown_address_term；
P0-3 文风检测可配、采样、不可用不出假分数、复读清单；
P0-4 字数下限补拍 / 去重封顶留痕；
P0-5 账本 participants 回退与 body_state 只留身体状态。
"""

from __future__ import annotations

import json
import os
from types import SimpleNamespace

from conftest import make_runner
from ainovel import __version__, selftest
from ainovel.context.assembler import _hard_facts_text
from ainovel.domain import LLMResponse
from ainovel.engine.chapter import ChapterRunner
from ainovel.engine.extract import normalize_delta
from ainovel.errors import LLMError
from ainovel.prompts import templates
from ainovel.quality import rules as rule_checks
from ainovel.quality import style as style_checks
from ainovel.quality.reviser import dedupe_with_report, near_duplicate, revision_blocks
from ainovel.store.project import ProjectStore
from ainovel.util import atomic_write_text, read_json, read_text

PROSE = (
    "他推开门，把账册放在桌上。屋里很静。\n\n"
    "灯芯爆了一下。他停住脚。\n\n"
    "廊下有人走过。脚步声很轻。\n\n"
    "他把灯往前挪。纸上有一点褐色。\n\n"
    "雨在半夜停了。石阶上有水。\n\n"
    "门外的人没有进来。门帘落下。\n\n"
    "他翻开第一页。封皮发潮。\n\n"
    "第二页的角上有一道新折痕。\n\n"
    "他把折痕对着灯看。纸背透出一点墨。\n\n"
    "窗外的车声远了。他听见自己的呼吸。\n\n"
    "他把账册合上。手指在封口停了一下。\n\n"
    "楼道里的灯灭了。他没有回头。\n\n"
    "钥匙串在口袋里响了一声。他按住。\n\n"
    "墙角堆着三只空木箱。箱盖上有灰。\n\n"
    "他蹲下去看箱底的钉子。钉头是新的。\n\n"
    "楼上有人挪动椅子。声音隔了两层楼板。\n\n"
    "他把箱子推回原处。地面留下一道划痕。\n\n"
    "划痕的方向朝着后门。后门虚掩着。\n\n"
    "门缝里有风。风带着一点铁锈味。\n\n"
    "他没有推门。他退回走廊中央。\n\n"
    "值班室的灯还亮着。钟指到十一点。\n\n"
    "他把今晚看到的写在纸上，折成两折。"
)

SHORT_PROSE = "\n\n".join(PROSE.split("\n\n")[:14])


class _Scripted:
    """按任务返回固定文本的离线 provider。"""

    name = "mock"

    def __init__(self, draft: str = PROSE, *, fail_task: str = "", fill: str = ""):
        self.draft = draft
        self.fail_task = fail_task
        self.fill = fill
        self.calls = []

    def complete(self, binding, request):
        task = str(getattr(request, "task", ""))
        self.calls.append(task)
        if task == self.fail_task:
            raise LLMError("模拟超时", kind="timeout")
        if task == "plan":
            text = json.dumps({"beats": [
                {"goal": "核对账册", "action": "他翻开账册", "turn": "少了一页"},
                {"goal": "试探陈叔", "action": "他问起旧账", "turn": "陈叔避开"},
                {"goal": "收束", "action": "他收起钥匙", "turn": "门外有人"},
            ], "emotion_curve": ["压抑", "紧绷"], "hook": "门外有人"})
        elif task == "draft":
            text = self.draft
        elif task.startswith("segment"):
            text = self.fill or self.draft
        elif task in ("audit", "style_detect"):
            text = json.dumps({"issues": []})
        elif task == "extract":
            text = json.dumps({
                "chapter": int(getattr(request, "chapter", 1)),
                "events": [{"summary": "核对账册", "participants": ["C-001"]}],
                "state_changes": [], "relation_changes": [], "new_entities": [],
                "threads": {"opened": [], "advanced": [], "closed": []},
                "world_claims": [], "l0": {"summary": "核对账册", "events": []},
            }, ensure_ascii=False)
        else:
            text = json.dumps({"issues": []})
        return LLMResponse(text=text, prompt_tokens=10, completion_tokens=20,
                           finish_reason="stop", model="scripted")


def _run_chapter(store, provider, *, chapter: int = 1, min_words_ratio=None):
    runner, _provider, _router = make_runner(
        store, provider=provider,
        **(dict(min_words_ratio=min_words_ratio) if min_words_ratio is not None else {}))
    return runner.run(chapter)


# --------------------------------------------------------------------------- P0-1


def test_scaffold_tail_removed_from_final_prose(store):
    provider = _Scripted(draft=PROSE + "\n\n现在开始写：")
    result = _run_chapter(store, provider, min_words_ratio=0)

    final = read_text(store.paths.final_md(1))
    assert "现在开始写" not in final
    assert "他推开门，把账册放在桌上" in final
    assert any(str(item).startswith("prose_scaffold_removed") for item in result.degraded)


def test_scaffold_filter_keeps_normal_narration(store):
    runner, _p, _r = make_runner(store)
    text = "他推开门。\n\n以下是他的判断，不是旁白。\n\n【正文】\n\n他坐下。"
    cleaned, changed = runner._sanitize_prose(text, [])
    assert changed is True
    assert "【正文】" not in cleaned
    assert "以下是他的判断，不是旁白。" in cleaned


def test_prompts_do_not_end_with_imperative():
    assert not templates.draft_prompt("ctx", 1, 600).rstrip().endswith(("：", ":"))
    assert not templates.segment_prompt("ctx", 1, 1, 3, {"goal": "g"}, "", 600).rstrip().endswith(("：", ":"))


# --------------------------------------------------------------------------- P0-2


def test_identity_facts_block_in_context():
    plan = {"characters_involved": ["C-001", "C-002"], "location": "华联大厦"}
    projection = {
        "characters": {
            "C-001": {"id": "C-001", "name": "周牧", "role": "protagonist",
                      "location": "华联大厦", "description": "账务经理，谨慎。"},
            "C-002": {"id": "C-002", "name": "陈鹤", "role": "rival",
                      "location": "华联大厦", "description": "旧同事。"},
        },
        "world": {"geography": [], "rules": []},
        "threads": {}, "events": [],
    }
    text = _hard_facts_text(plan, projection, 1)
    assert "【身份硬事实（不可更改）】" in text
    assert "- 周牧 = 账务经理（华联大厦）" in text
    assert "不得改变任何人物的身份或职业" in text
    assert "不得使用本块未给出的称谓" in text


def test_unknown_address_term_flagged_and_targetable():
    projection = {"characters": {
        "C-001": {"name": "周牧"}, "C-002": {"name": "陈鹤"}}}
    text = "杨师傅把门推开。\n\n陈师傅点了一下头，周先生没有说话。"

    issues = rule_checks.check_unknown_address(text, projection, chapter=1)

    assert len(issues) == 1
    issue = issues[0]
    assert issue.code == "rule.unknown_address_term"
    assert issue.severity == "major"
    assert issue.paragraph == 0
    assert "杨师傅" in issue.evidence
    blocks = revision_blocks(text, issues)
    assert blocks and blocks[0]["index"] == 0


# --------------------------------------------------------------------------- P0-3


def test_style_sample_limits_to_800_chars():
    body = "甲" * 800 + "乙" * 800
    sample = ChapterRunner._style_sample(body)
    assert len(sample) <= 805  # 首尾各 400 + 省略号分隔
    assert sample.startswith("甲" * 400)
    assert sample.endswith("乙" * 400)
    assert ChapterRunner._style_sample("短文") == "短文"


def test_style_detect_timeout_marks_unavailable(store):
    runner, _p, _r = make_runner(store, provider=_Scripted(fail_task="style_detect"))
    degraded: list = []
    issues = runner._llm_audit(1, PROSE, "", degraded, role="style_detector", task="style_detect")
    assert issues == []
    assert "style_detect_unavailable" in degraded
    assert any(item.startswith("style_detect_timeout") for item in degraded)


def test_ai_score_none_when_style_detect_unavailable(project_dir):
    store = ProjectStore(project_dir)
    atomic_write_text(store.paths.draft_md(1), PROSE + "\n")
    fake = SimpleNamespace(status="drafted", committed=False, degraded=["style_detect_unavailable"],
                           words=100, elapsed_ms=10, cost_usd=0.0, tokens=1, calls=1,
                           segments=0, needs_review=False, review_codes=[], revisions=0,
                           message="", patch_incomplete=False)
    metrics = selftest.chapter_metrics(project_dir, 1, profile={}, result=fake)
    assert metrics["ai_score"] is None
    assert metrics["ai_score_status"] == "unavailable"
    assert metrics["ai_level"] == "unavailable"

    fake.degraded = []
    normal = selftest.chapter_metrics(project_dir, 1, profile={}, result=fake)
    assert isinstance(normal["ai_score"], int)
    assert normal["ai_score_status"] == "ok"


def test_repetition_report_locates_duplicates():
    text = "他把灯往前挪。屋里很静，只有檐水在响。\n\n" \
           "他把灯往前挪。屋里很静，只有檐水在响。\n\n" \
           "他推开门，把账册放在桌上。廊下没有人。"
    rows = style_checks.repetition_report(text)
    assert rows
    kinds = {row["kind"] for row in rows}
    assert "sentence" in kinds and "ngram" in kinds
    assert all(isinstance(row.get("paragraph"), int) for row in rows)
    issues = style_checks.check_repetition(text)
    assert issues and all(issue.paragraph is not None for issue in issues)


# --------------------------------------------------------------------------- P0-4


def test_short_draft_fills_beats_before_commit(store):
    fill = "他回到桌前，把灯芯挑亮。\n\n账册的封皮有些发潮。他用手按了按。\n\n" * 3
    provider = _Scripted(draft=SHORT_PROSE, fill=fill)
    result = _run_chapter(store, provider)
    assert any(str(item).startswith("shortfall_fill:") for item in result.degraded)
    draft = read_text(store.paths.draft_md(1))
    assert "把灯芯挑亮" in draft


def test_too_short_stays_in_drafts_with_needs_review(store):
    # v0.7.7：补拍后仍不足 85% 不定稿，正文留在 drafts/
    provider = _Scripted(draft=SHORT_PROSE)
    result = _run_chapter(store, provider)
    assert result.committed is False
    assert result.status == "needs_review"
    assert result.needs_review is True
    assert "too_short" in result.review_codes
    assert read_text(store.paths.draft_md(1)).strip()
    assert not os.path.exists(store.paths.final_md(1))


def test_dedupe_capped_merges_or_removes_duplicates(store):
    repeated = "楼道的灯灭了一盏，墙上的影子跟着短了半截。他站住。"
    runner, _p, _r = make_runner(store, min_words_ratio=0)
    degraded: list = []
    text = "\n\n".join([repeated] * 10)

    new_text, capped, changed = runner._settle_duplicates(
        1, text, stage="draft", degraded=degraded)

    assert capped is True
    assert changed is True
    payload = read_json(store.paths.p("drafts", "0001.dedupe.json"), {})
    assert payload.get("capped") is True
    assert payload["rows"][0]["similarity"] >= 0.9
    paragraphs = [p for p in new_text.split("\n\n") if p.strip()]
    assert len(paragraphs) < 10  # 不许把重复段原样留下
    assert any(str(item).startswith("dedupe_capped") for item in degraded)


def test_dedupe_without_cap_removes_all_duplicates():
    paragraphs = PROSE.split("\n\n")
    text = "\n\n".join(paragraphs + [paragraphs[0], paragraphs[0]])
    new_text, rows, capped = dedupe_with_report(text)
    assert capped is False
    assert len(rows) == 2
    assert len([p for p in new_text.split("\n\n") if p.strip()]) == len(paragraphs)


# --------------------------------------------------------------------------- P0-5


def _projection():
    return {"characters": {
        "C-001": {"id": "C-001", "name": "周牧", "aliases": ["老周"]},
        "C-002": {"id": "C-002", "name": "陈鹤", "aliases": []},
    }}


def test_participants_fallback_to_cast():
    plan = {"characters_involved": ["C-001"], "goal": "核对账册"}
    delta = normalize_delta(
        {"events": [{"summary": "他核对账册", "participants": []}]},
        3, projection=_projection(), plan_row=plan)
    assert delta["events"][0]["participants"] == ["C-001"]

    notes: list = []
    normalize_delta({"events": [{"summary": "", "participants": []}]}, 3,
                    projection=_projection(), plan_row=plan, notes=notes)
    assert "participants_fallback" in notes


def test_participants_fallback_from_summary_names():
    notes: list = []
    delta = normalize_delta(
        {"events": [{"summary": "陈鹤在走廊尽头等他", "participants": ["未知"]}]},
        3, projection=_projection(), plan_row={"characters_involved": []}, notes=notes)
    assert delta["events"][0]["participants"] == ["C-002"]
    assert "participants_fallback" in notes


def test_body_state_rejects_emotion_words():
    notes: list = []
    delta = normalize_delta({
        "events": [],
        "state_changes": [
            {"char": "C-001", "field": "body_state", "to": "右臂受伤，心里紧张"},
            {"char": "C-002", "field": "body_state", "to": "慌乱"},
        ],
    }, 3, projection=_projection(), notes=notes)

    changes = {(item["char"], item["field"]): item["to"] for item in delta["state_changes"]}
    assert changes[("C-001", "body_state")] == "右臂受伤"
    assert "紧张" in changes[("C-001", "emotional_state")]
    # v0.7.9：无法归入身体状态的值不再静默丢弃，而是置「未知」并保留原文
    assert changes[("C-002", "body_state")] == "未知"
    assert changes[("C-002", "physical_notes")] == "慌乱"
    assert changes[("C-002", "emotional_state")] == "慌乱"
    assert any(note.startswith("body_state_invalid") for note in notes)


def test_version_is_0_7_8():
    from desktop import __version__ as desktop_version

    assert __version__ == "0.7.9"
    assert desktop_version == "0.7.9"
    assert os.path.basename(__file__).startswith("test_v075")
