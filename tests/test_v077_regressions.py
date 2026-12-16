# tests/test_v077_regressions.py
# -*- coding: utf-8 -*-
"""v0.7.7 回归：生成期防复读、短章阻断、比喻/禁用词进修订、文风超时口径、配角入账。"""

from __future__ import annotations

import json
import os
import time

from conftest import make_runner
from ainovel import __version__, selftest
from ainovel.domain import LLMResponse
from ainovel.engine.chapter import ChapterRunner
from ainovel.engine.extract import normalize_delta
from ainovel.quality import style as style_checks
from ainovel.quality.reviser import revision_blocks
from ainovel.store.project import DEFAULT_SETTINGS, ProjectStore
from ainovel.util import atomic_write_json, read_text

PIECE_A = (
    "他把账册放在桌上，屋里很静。灯芯爆了一下，他停住脚。窗外有风。\n\n"
    "廊下有人走过，脚步声很轻。他没有抬头，只把灯往前挪了挪。纸上有褐色。\n\n"
    "雨在半夜停了，石阶上积着水。他数到第七声，门外的人没有进来。\n\n"
    "他把封皮翻开，纸页发潮。角上那道折痕是新的，他按了按。"
)
PIECE_B = (
    "第二天清早，陈叔把外账本推到桌角。周牧没有伸手，先看封皮。\n\n"
    "封皮上的墨色比内页新。他用指甲刮了一下，刮出一点白屑。\n\n"
    "陈叔笑了一下，说账房只认数字。周牧把昨夜抄的纸页摊开。\n\n"
    "两串数字对不上，只差一个零。窗外的车声远了，他听见自己的呼吸。\n\n"
    "他把纸页折好，塞进内袋。走廊尽头那扇门开了一次，又合上。"
)


class _SegmentProvider:
    """按任务/序号返回固定文本；记录每次 prompt 便于检查禁用句注入。"""

    name = "mock"

    def __init__(self, pieces, *, plan_beats=3, word_target=600):
        self.pieces = list(pieces)
        self.prompts = []
        self.calls = []
        self.plan_beats = plan_beats
        self.word_target = word_target

    def complete(self, binding, request):
        task = str(getattr(request, "task", ""))
        self.calls.append(task)
        self.prompts.append(str(getattr(request, "user", "")))
        if task == "plan":
            text = json.dumps({"beats": [
                {"goal": f"推进第{i + 1}步", "action": "他查账", "turn": "线索变"}
                for i in range(self.plan_beats)
            ], "hook": "门外有人"})
        elif task == "draft":
            text = self.pieces[0]
        elif task.startswith("segment"):
            text = self.pieces[0]
        elif task in ("audit", "style_detect", "revise"):
            text = json.dumps({"issues": [], "paragraphs": []})
        elif task == "extract":
            text = json.dumps({
                "chapter": int(getattr(request, "chapter", 1)),
                "events": [{"summary": "查账", "participants": ["C-001"]}],
                "state_changes": [], "relation_changes": [], "new_entities": [],
                "threads": {"opened": [], "advanced": [], "closed": []},
                "world_claims": [], "l0": {"summary": "查账", "events": []},
            }, ensure_ascii=False)
        else:
            text = json.dumps({"issues": []})
        return LLMResponse(text=text, prompt_tokens=5, completion_tokens=5,
                           finish_reason="stop", model="scripted")


class _RepeatingProvider(_SegmentProvider):
    """第 2 拍重复第 1 拍；重写也重复 → 应删重复句。"""

    def complete(self, binding, request):
        task = str(getattr(request, "task", ""))
        if task == "segment_1":
            return super().complete(binding, request)
        if task in ("segment_2", "segment_2_dedupe", "segment_3_dedupe"):
            self.calls.append(task)
            self.prompts.append(str(getattr(request, "user", "")))
            return LLMResponse(text=PIECE_A, prompt_tokens=5, completion_tokens=5,
                               finish_reason="stop", model="scripted")
        if task == "segment_3":
            self.calls.append(task)
            self.prompts.append(str(getattr(request, "user", "")))
            return LLMResponse(text=PIECE_B, prompt_tokens=5, completion_tokens=5,
                               finish_reason="stop", model="scripted")
        return super().complete(binding, request)


def _segment_runner(store, provider, **settings):
    runner, _p, _r = make_runner(store, provider=provider)
    runner.settings = {**runner.settings, "segment_mode": True, **settings}
    return runner


def _set_word_target(store: ProjectStore, target: int) -> None:
    path = store.paths.chapters_json
    data = json.loads(open(path, encoding="utf-8").read())
    for plan in data.get("chapters") or []:
        plan["word_target"] = target
    atomic_write_json(path, data)


# --------------------------------------------------------------------------- P0-1


def test_beat_prompt_gets_forbidden_sentences_and_duplicates_removed(store):
    provider = _RepeatingProvider([PIECE_A, PIECE_A, PIECE_B])
    runner = _segment_runner(store, provider, min_words_ratio=0)
    result = runner.run(1)

    segment_prompts = [p for p in provider.prompts if "写作要求" in p]
    assert segment_prompts
    joined = " ".join(result.degraded)
    assert "beat_duplicate" in joined
    assert "beat_duplicate_removed" in joined
    draft = read_text(store.paths.draft_md(1))
    assert draft.count("他把账册放在桌上") == 1
    assert "陈叔把外账本推到桌角" in draft


def test_forbidden_sentences_rendered_in_segment_prompt():
    from ainovel.prompts import templates

    fragments = style_checks.repeated_fragments(PIECE_A + "\n\n" + PIECE_A)
    assert fragments
    prompt = templates.segment_prompt("ctx", 2, 2, 3, {"goal": "查账"}, "", 600,
                                      fragments[:8])
    assert "禁用句" in prompt
    assert fragments[0] in prompt


# --------------------------------------------------------------------------- P0-2


def test_six_beats_still_short_stays_in_drafts(store):
    provider = _SegmentProvider([PIECE_A])
    _set_word_target(store, 2400)  # 6 拍 × 约 200 字仍不足 85%
    runner = _segment_runner(store, provider)
    result = runner.run(1)

    assert result.committed is False
    assert result.status == "needs_review"
    assert "too_short" in result.review_codes
    assert read_text(store.paths.draft_md(1)).strip()
    assert not os.path.exists(store.paths.final_md(1))
    segment_calls = [task for task in provider.calls if task.startswith("segment_")]
    assert len([task for task in segment_calls if not task.endswith("dedupe")]) <= 6


def test_normal_length_commits(store):
    provider = _SegmentProvider([PIECE_A + "\n\n" + PIECE_B])
    _set_word_target(store, 240)  # 约 236 字 ≥ 204
    runner = _segment_runner(store, provider)
    result = runner.run(1)
    assert result.committed is True
    assert os.path.exists(store.paths.final_md(1))


# --------------------------------------------------------------------------- P0-3


def test_metaphor_density_major_targets_densest_paragraph():
    text = ("他推开门，屋里很静。\n\n"
            "她的眼睛像灯，脸像纸，声音如同风，手指好似冰。\n\n"
            "他坐下，把账册翻开。")
    profile = {"metaphor_markers": ["像", "如同", "好似"], "max_metaphor_per_1000": 1}
    issues = style_checks.check_style(text, profile)
    metaphor = [issue for issue in issues if issue.code == "style.metaphor_density"]
    assert metaphor
    assert metaphor[0].severity == "major"
    assert metaphor[0].paragraph == 1
    blocks = revision_blocks(text, metaphor)
    assert blocks and blocks[0]["index"] == 1


def test_banned_words_and_repeats_are_revision_targets():
    text = ("他不由得后退一步，心里莫名的慌。\n\n"
            "他不由得后退一步，心里莫名的慌。\n\n"
            "灯灭了。他站着没动。")
    profile = {"banned_words": ["不由得", "莫名的"]}
    issues = style_checks.check_style(text, profile)
    codes = {issue.code for issue in issues}
    assert "style.banned_word" in codes
    assert "style.repeated_sentence" in codes or "style.repeated_ngram" in codes
    located = [issue for issue in issues if issue.paragraph is not None]
    assert located and revision_blocks(text, located)


# --------------------------------------------------------------------------- P0-4


def test_style_detect_defaults_and_slow_service(store):
    assert int(DEFAULT_SETTINGS["style_detect_timeout"]) == 300
    assert int(DEFAULT_SETTINGS["style_detect_max_tokens"]) == 400
    assert len(ChapterRunner._style_sample("甲" * 400 + "乙" * 400)) <= 805

    class _Slow:
        name = "mock"

        def complete(self, binding, request):
            time.sleep(3.1)
            return LLMResponse(text=json.dumps({"issues": []}), prompt_tokens=1,
                               completion_tokens=1, finish_reason="stop", model="slow")

    runner, _p, _r = make_runner(store, provider=_Slow())
    degraded: list = []
    started = time.monotonic()
    issues = runner._llm_audit(1, PIECE_A, "", degraded, role="style_detector",
                               task="style_detect")
    assert issues == []
    assert time.monotonic() - started >= 3.0
    assert "style_detect_unavailable" not in degraded


# --------------------------------------------------------------------------- P0-5


def test_participants_include_supporting_character_names():
    projection = {"characters": {
        "C-001": {"id": "C-001", "name": "周牧", "aliases": ["老周"]},
        "C-002": {"id": "C-002", "name": "陈鹤", "aliases": []},
    }}
    notes: list = []
    delta = normalize_delta({
        "events": [{"summary": "周牧核对账册", "participants": ["C-001"]}],
    }, 3, projection=projection, text="陈鹤在走廊尽头等他，手里拿着旧信封。", notes=notes)

    participants = delta["events"][0]["participants"]
    assert "C-001" in participants
    assert "C-002" in participants
    assert "participants_name_match" in notes


def test_version_is_0_7_8():
    from desktop import __version__ as desktop_version

    assert __version__ == "0.7.8"
    assert desktop_version == "0.7.8"
    assert os.path.basename(__file__).startswith("test_v077")
