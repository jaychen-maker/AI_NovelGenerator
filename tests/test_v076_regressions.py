# tests/test_v076_regressions.py
# -*- coding: utf-8 -*-
"""v0.7.6 回归：规则类问题进自动修订、复读口径统一。"""

from __future__ import annotations

import json
import os

from conftest import make_runner
from ainovel import __version__, selftest
from ainovel.domain import AuditReport, Issue, LLMResponse
from ainovel.engine.chapter import RULE_SET_VERSION
from ainovel.store.project import ProjectStore
from ainovel.util import atomic_write_json, atomic_write_text, read_json, read_text, sha1_of

PROSE = (
    "杨师傅把门推开，把账册放在桌上。屋里很静。\n\n"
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

REVISED = "沈砚把门推开，把账册放在桌上。屋里很静。"


class _Scripted:
    name = "mock"

    def __init__(self, draft: str = PROSE, revise: str = ""):
        self.draft = draft
        self.revise = revise
        self.calls = []

    def complete(self, binding, request):
        task = str(getattr(request, "task", ""))
        self.calls.append(task)
        if task == "plan":
            text = json.dumps({"beats": [{"goal": "a", "action": "b", "turn": "c"}],
                               "hook": "门外有人"})
        elif task == "draft":
            text = self.draft
        elif task.startswith("segment"):
            text = self.draft
        elif task == "revise":
            text = self.revise or json.dumps({"paragraphs": []})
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
        return LLMResponse(text=text, prompt_tokens=5, completion_tokens=5,
                           finish_reason="stop", model="scripted")


class _NoRevise(_Scripted):
    def complete(self, binding, request):
        assert getattr(request, "task", "") != "revise", "阻断规则不应触发自动修订"
        return super().complete(binding, request)


def _report(chapter: int, issues: list) -> AuditReport:
    return AuditReport(chapter=chapter, issues=issues, checked_at="t", degraded=[])


# --------------------------------------------------------------------------- P0-1


def test_unknown_address_is_autorevised(store):
    provider = _Scripted(revise=json.dumps({"paragraphs": [{"index": 0, "text": REVISED}]},
                                           ensure_ascii=False))
    runner, _p, _r = make_runner(store, provider=provider, min_words_ratio=0)
    result = runner.run(1)

    assert result.committed is True
    assert result.revisions >= 1
    final = read_text(store.paths.final_md(1))
    assert "杨师傅" not in final
    assert "沈砚" in final

    style = read_json(store.paths.p("drafts", "0001.style.json"), {})
    codes = {code for row in (style.get("history") or []) for code in row.get("target_codes") or []}
    assert "rule.unknown_address_term" in codes
    assert style.get("rounds") == result.revisions

    saved = read_json(store.paths.audit_json(1), {}) or {}
    assert "rule.unknown_address_term" not in [item.get("code") for item in saved.get("issues") or []]


def test_hard_rule_is_not_autorevised(store):
    runner, _p, _r = make_runner(store, provider=_NoRevise())
    text = PROSE
    report = _report(1, [Issue(code="rule.dead_character", kind="rule", severity="blocker",
                               message="死者出场", paragraph=0, span=[0, 10],
                               evidence="沈崇站在门口")])
    degraded: list = []
    new_text, final_report, rounds = runner._revise(
        1, text, report, store.chapter_plan(1), None, 600, 2, degraded)

    assert rounds == 0
    assert new_text == text
    assert any(item.code == "rule.dead_character" for item in final_report.issues)
    assert runner._revisable(Issue(code="rule.unknown_address_term", kind="rule",
                                   severity="major", message="", paragraph=0))
    assert not runner._revisable(Issue(code="rule.dead_character", kind="rule",
                                       severity="blocker", message="", paragraph=0))


def test_unbalanced_quote_revision_is_rejected(store):
    bad = json.dumps({"paragraphs": [{"index": 0, "text": "“沈砚把门推开，把账册放在桌上。屋里很静。"}]},
                     ensure_ascii=False)
    runner, _p, _r = make_runner(store, provider=_Scripted(revise=bad))
    report = _report(1, [Issue(code="rule.unknown_address_term", kind="rule", severity="major",
                               message="称谓", paragraph=0, span=[0, 4], evidence="杨师傅")])
    degraded: list = []
    new_text, _report_after, rounds = runner._revise(
        1, PROSE, report, store.chapter_plan(1), None, 600, 2, degraded)

    assert rounds >= 1
    assert "杨师傅" in new_text
    assert any(item.startswith("revise_rejected:unbalanced_quotes") for item in degraded)


def test_revise_cache_invalidated_by_rule_set_version(store):
    runner, _p, _r = make_runner(
        store, provider=_Scripted(revise=json.dumps(
            {"paragraphs": [{"index": 0, "text": REVISED}]}, ensure_ascii=False)))
    issue = Issue(code="rule.unknown_address_term", kind="rule", severity="major",
                  message="称谓", paragraph=0, span=[0, 4], evidence="杨师傅")
    # 模拟旧版本留下的缓存：段哈希一致、audit 内容一致，但缺少规则集标记
    runner._save_state(1, {"chapter": 1, "status": "audited",
                           "steps": {"revise": {"hash": sha1_of(PROSE), "rounds": 0}}})
    atomic_write_json(store.paths.audit_json(1), _report(1, [issue]).to_dict())
    atomic_write_json(store.paths.p("drafts", "0001.style.json"), {"rounds": 0})

    degraded: list = []
    new_text, _after, rounds = runner._revise(
        1, PROSE, _report(1, [issue]), store.chapter_plan(1), None, 600, 2, degraded)

    assert RULE_SET_VERSION
    assert rounds >= 1
    assert "杨师傅" not in new_text


# --------------------------------------------------------------------------- P1-2


def test_single_repeats_caliber(project_dir):
    store = ProjectStore(project_dir)
    text = "他把灯往前挪。屋里很静，只有檐水在响。\n\n" \
           "他把灯往前挪。屋里很静，只有檐水在响。\n\n" \
           "他推开门，把账册放在桌上。廊下没有人。"
    open_path = store.paths.draft_md(1)
    atomic_write_text(open_path, text + "\n")

    class _Result:
        status = "drafted"
        committed = False
        degraded = []
        elapsed_ms = 1
        cost_usd = 0.0
        tokens = 1
        calls = 1
        segments = 0
        needs_review = False
        review_codes = []
        revisions = 0
        message = ""
        patch_incomplete = False

    metrics = selftest.chapter_metrics(project_dir, 1, profile={}, result=_Result())
    assert "repeated_phrases" not in metrics
    assert metrics["repeats"]
    assert all(isinstance(row.get("paragraph"), int) for row in metrics["repeats"])

    metrics["text"] = text
    html = selftest.build_report_html({
        "provider": {}, "connection": {}, "failure": {},
        "totals": {"chapters": 1, "committed": 0, "words": len(text),
                   "rule_violations": 0, "ai_score_avg": None},
        "chapters": [metrics], "steps": [], "degraded": [], "sections": {},
    })
    assert "复读（带段号）" in html
    assert "重复短语" not in html
    assert "第2段" in html


def test_version_is_0_7_8():
    from desktop import __version__ as desktop_version

    assert __version__ == "0.7.8"
    assert desktop_version == "0.7.8"
    assert os.path.basename(__file__).startswith("test_v076")
