# tests/test_v078_regressions.py
# -*- coding: utf-8 -*-
"""v0.7.8 回归：去重封顶按字数、封顶明细留痕、拍内重写阈值不过敏感。"""

from __future__ import annotations

import os

from conftest import make_runner
from ainovel import __version__
from ainovel.domain import LLMResponse
from ainovel.llm.mock import MockProvider
from ainovel.quality.reviser import dedupe_with_report, max_similarity
from ainovel.util import count_cjk_words, read_json

SHORTS = [
    "他把灯芯挑亮了一层。",
    "窗台上的水痕淡了。",
    "廊下的脚步停了两次。",
    "纸页边角被手指磨毛。",
    "茶凉了，杯底发涩。",
    "门轴响了一声，又静了。",
    "远处的车声慢慢远了。",
    "他数着自己的呼吸。",
    "风把门帘吹起一角。",
    "灯灭之后屋里更静。",
]

LONG_PARA = (
    "他把账册翻到最后一页，纸背有一道新折痕，像是有人用力压过。"
    "窗外的雨声忽然轻了，屋檐滴水一下一下落在石阶上。"
    "他伸手摸那道折痕，指腹沾到一点褐色，凑近闻了闻，有股铁锈味。"
)


def _capped_text() -> str:
    """12 段：一段长段被复制，复制段占全章约 31% 字数。"""
    return "\n\n".join(SHORTS + [LONG_PARA, LONG_PARA])


# --------------------------------------------------------------------------- P0-1


def test_cap_basis_is_words_not_paragraphs():
    text = _capped_text()
    expected_ratio = count_cjk_words(LONG_PARA) / count_cjk_words(text)
    assert 0.28 < expected_ratio < 0.34

    new_text, rows, capped = dedupe_with_report(text)
    assert capped is True
    assert len(rows) == 1
    assert rows[0]["words"] == count_cjk_words(LONG_PARA)
    assert len([p for p in new_text.split("\n\n") if p.strip()]) == 11


def test_engine_reports_cap_with_word_fields(store):
    runner, _p, _r = make_runner(store, min_words_ratio=0)
    degraded: list = []
    text = _capped_text()

    new_text, capped, changed = runner._settle_duplicates(
        1, text, stage="draft", degraded=degraded)

    assert capped is True
    assert changed is True
    payload = read_json(store.paths.p("drafts", "0001.dedupe.json"), {})
    assert payload["capped"] is True
    assert payload["limit_basis"] == "words"
    assert payload["removed"] == 1
    assert payload["removed_words"] == count_cjk_words(LONG_PARA)
    assert payload["total_words"] == count_cjk_words(text)
    assert payload["removed_ratio"] > 0.2
    assert payload["rows"][0]["action"] == "remove"
    assert any(str(item).startswith("dedupe_capped") for item in degraded)
    assert len([p for p in new_text.split("\n\n") if p.strip()]) == 11


def test_capped_dedupe_marks_needs_review(store):
    provider = MockProvider("mock", draft_text=_capped_text())
    runner, _p, _r = make_runner(store, provider=provider, min_words_ratio=0)
    result = runner.run(1)

    assert result.needs_review is True
    assert "dedupe_capped" in result.review_codes
    assert os.path.exists(store.paths.final_md(1))


def test_small_word_ratio_is_not_capped():
    text = "\n\n".join(SHORTS + [SHORTS[0]])
    assert count_cjk_words(SHORTS[0]) / count_cjk_words(text) < 0.2

    new_text, rows, capped = dedupe_with_report(text)
    assert capped is False
    assert len(rows) == 1
    assert len([p for p in new_text.split("\n\n") if p.strip()]) == 10


# --------------------------------------------------------------------------- P0-2


def test_capped_followup_removals_have_full_details(store):
    repeated = "楼道的灯灭了一盏，墙上的影子跟着短了半截。他站住。"
    text = "\n\n".join([repeated] * 16)
    runner, _p, _r = make_runner(store, min_words_ratio=0)
    degraded: list = []

    new_text, capped, changed = runner._settle_duplicates(
        1, text, stage="draft", degraded=degraded)

    assert capped is True
    assert changed is True
    payload = read_json(store.paths.p("drafts", "0001.dedupe.json"), {})
    removes = [row for row in payload["rows"] if row.get("action") == "remove"]
    assert len(removes) == 15
    assert payload["removed"] == 15
    assert payload["removed_words"] == 15 * count_cjk_words(repeated)
    assert all(row.get("words") == count_cjk_words(repeated) for row in removes)
    assert all("similarity" in row and "reason" in row for row in removes)
    assert len([p for p in new_text.split("\n\n") if p.strip()]) == 1


# --------------------------------------------------------------------------- P0-3


def test_beat_guard_thresholds(store, monkeypatch):
    import ainovel.engine.chapter as chapter_mod

    runner, _p, _r = make_runner(store, min_words_ratio=0)
    calls: list = []

    def fake_call(role, task, system, user, **kwargs):
        calls.append(task)
        return LLMResponse(text="门外没有人。风停了。他站着没动。" * 8,
                           prompt_tokens=1, completion_tokens=1,
                           finish_reason="stop", model="scripted")

    monkeypatch.setattr(runner, "_call", fake_call)
    monkeypatch.setattr(chapter_mod, "duplicate_ratio", lambda piece, existing: 0.0)

    # 0.22 轻度相似：只记录，不重写
    monkeypatch.setattr(chapter_mod, "max_similarity", lambda piece, existing: 0.22)
    degraded: list = []
    piece = "他数到第七声，门外的人没有进来。"
    out = runner._guard_beat_duplicates(1, piece, "他把灯往前挪了挪。", [], {},
                                        "ctx", "", 600, 2, 3, degraded)
    assert out == piece
    assert calls == []
    assert any(item.startswith("beat_similarity:2:0.22") for item in degraded)

    # 0.9 近似段：触发重写
    calls.clear()
    degraded.clear()
    monkeypatch.setattr(chapter_mod, "max_similarity", lambda piece, existing: 0.9)
    runner._guard_beat_duplicates(1, piece, "他把灯往前挪了挪。", [], {},
                                  "ctx", "", 600, 2, 3, degraded)
    assert calls == ["segment_2_dedupe"]
    assert any(item.startswith("beat_duplicate:2") for item in degraded)

    # 整拍重复率 >0.35：触发重写
    calls.clear()
    degraded.clear()
    monkeypatch.setattr(chapter_mod, "max_similarity", lambda piece, existing: 0.1)
    monkeypatch.setattr(chapter_mod, "duplicate_ratio", lambda piece, existing: 0.4)
    runner._guard_beat_duplicates(1, piece, "他把灯往前挪了挪。", [], {},
                                  "ctx", "", 600, 2, 3, degraded)
    assert calls == ["segment_2_dedupe"]
    assert any(item.startswith("beat_duplicate:2") for item in degraded)


def test_max_similarity_ignores_light_overlap():
    left = "他数到第七声，门外的人没有进来。"
    right = "雨在半夜停了，石阶上积着水。"
    assert max_similarity(left, right) < 0.2
    assert max_similarity(left, left) == 1.0


# --------------------------------------------------------------------------- 版本


def test_version_is_0_7_8():
    from desktop import __version__ as desktop_version

    assert __version__ == "0.7.9"
    assert desktop_version == "0.7.9"
    assert os.path.basename(__file__).startswith("test_v078")
