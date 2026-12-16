# tests/test_v071_regressions.py
# -*- coding: utf-8 -*-
"""v0.7.1 回归：真实小模型自检暴露的五类硬伤，全部离线验证。

1. 文风问题不阻塞 commit；两轮后带 needs_review 提交并列出；单章失败不终止整轮；
2. 章表不足时明确报错、产物不含内置示例人物/地点；demo 只在显式 --demo 项目出现；
   检索过滤 demo 实体；
3. 分段写作按节拍产出，记录每段字数与重试；
4. 修订去重、引号成对、span 校验、同段只改一次；
5. 抽取 schema 失败先修复，仍失败则确定性兜底（participants + 伏笔 + patch_incomplete）。
"""

from __future__ import annotations

import json
import os

import pytest

from conftest import make_runner
from ainovel import __version__, api, selftest
from ainovel.engine import stages
from ainovel.errors import ProjectError
from ainovel.llm.mock import MockProvider
from ainovel.llm.roles import default_style_profile
from ainovel.quality import style as style_checks
from ainovel.quality.detector import measure
from ainovel.quality.reviser import apply_revisions, dedupe_paragraphs, quotes_balanced
from ainovel.retrieval import index_chapter, search
from ainovel.store import bible
from ainovel.store.project import ProjectStore

PROFILE = default_style_profile()
NEUTRAL_SEED = "旧城账房在父亲死后接手账目，一封匿名信让旧案重新浮出水面。"

# 3B 风格短输出：段落重复、有禁用词、引号成对
DRAFT_3B = (
    "他推开门。屋里很静。空气仿佛凝固了。\n\n"
    "他推开门。屋里很静。空气仿佛凝固了。\n\n"
    "灯芯爆了一下。他不由得停住脚。廊下没人。\n\n"
    "他把铜钥匙收进袖口。指腹在封口上蹭了一下。门外有脚步。\n\n"
    "雨在半夜停了。石阶上积着水，映出半扇窗。他没有回头。\n\n"
    "“谁在外面？”他问。没有人回答。\n\n"
    "风从门缝里钻进来。桌上的纸翻了一页，又落回去。他把灯往前挪了挪。"
)
# 修订模型把引号切坏 + 复制段落
BAD_REVISE = json.dumps({"paragraphs": [
    {"index": 0, "text": "“门没关。他回头看了一眼。"},
    {"index": 1, "text": "他推开门。屋里很静。空气仿佛凝固了。"},
]}, ensure_ascii=False)


def _new_project(tmp_path, name: str = "p", **kwargs) -> str:
    path = tmp_path / name
    api.create_project(str(path), NEUTRAL_SEED, chapters=kwargs.pop("chapters", 3),
                       words_per_chapter=kwargs.pop("words_per_chapter", 600),
                       provider="mock", **kwargs)
    return str(path)


# --------------------------------------------------------------------------- 1. 文风不阻断


def test_style_pending_commits_with_needs_review(store):
    provider = MockProvider("mock", draft_text=DRAFT_3B,
                            overrides={"revise": json.dumps({"paragraphs": []})})
    runner, _provider, _router = make_runner(store, provider=provider, min_words_ratio=0)
    result = runner.run(1)

    assert result.committed is True
    assert result.status == "committed"
    assert result.needs_review is True
    assert "style.banned_word" in result.review_codes
    assert "待复核" in result.message


def test_short_ratio_and_metaphor_are_hint_level():
    long_sentence = "他沿着长长的回廊一直走到尽头那扇半开的门前停下来听了听里面的动静才伸手。"
    text = "\n\n".join(long_sentence * 3 for _ in range(6))
    hits = [i for i in style_checks.check_style(text, PROFILE)
            if i.code == "style.short_sentence_ratio"]
    assert hits and all(i.severity == "minor" for i in hits)
    assert all(i.severity != "blocker" for i in style_checks.check_style(
        "月光像水一样铺在台阶上，他的影子像一根钉子。\n\n风像刀子，雨像针。", PROFILE))


def test_sentences_split_on_newlines():
    sentences = style_checks.split_sentences("第一句\n第二句。\n\n第三句")
    assert [item[2] for item in sentences] == ["第一句", "第二句。", "第三句"]


def test_continue_on_failure_runs_all_chapters(project_dir):
    """单章失败（章表缺章）不终止整轮，失败章以 failed 记入报告。"""
    store = ProjectStore(project_dir)
    plans = store.chapter_plans()
    store.save_outline([plans[1], plans[3]], meta={"volume": 1, "arc": 1,
                                                  "generated_by": "test", "source": "test"})
    report = api.run(project_dir, chapters=[1, 2, 3], provider="mock", resume=False,
                     continue_on_failure=True)
    statuses = {item.chapter: item.status for item in report.chapters}
    assert statuses[1] == "committed"
    assert statuses[2] == "failed"
    assert statuses[3] == "committed"


# --------------------------------------------------------------------------- 2. demo 污染


def test_short_chapter_table_raises_without_demo(tmp_path):
    project = _new_project(tmp_path, "short")
    store = ProjectStore(project)
    provider = MockProvider("mock", overrides={"architect": json.dumps({
        "chapters": [{"chapter": 1, "title": "唯一章", "goal": "推进", "conflict": "冲突",
                      "turn": "转折", "hook": "钩子"}],
    }, ensure_ascii=False)})
    router = _mock_router(provider)

    with pytest.raises(ProjectError) as info:
        stages.run_stage(store, "chapter_table", force=True, router=router, chapters=3)
    # v0.7.3：整批两次不完整 → 缩到单章；模型永远只给第 1 章，所以第 2 章程失败
    assert "章生成失败" in str(info.value)

    polluted = []
    for base, _dirs, files in os.walk(project):
        for name in files:
            path = os.path.join(base, name)
            try:
                content = open(path, encoding="utf-8").read()
            except (OSError, UnicodeDecodeError):
                continue
            if "沈砚" in content or "青石巷" in content:
                polluted.append(os.path.relpath(path, project))
    assert polluted == [], f"非 demo 项目不能出现内置样例：{polluted}"


def test_demo_content_only_in_explicit_demo_project(tmp_path):
    project = _new_project(tmp_path, "demo", demo=True, chapters=2)
    store = ProjectStore(project)
    assert store.is_demo() is True
    names = [char["name"] for char in
             bible.load_bible_docs(project)["characters"]["characters"]]
    assert "沈砚" in names
    assert store.chapter_plan(1)["title"] == "檀香"

    normal = _new_project(tmp_path, "normal", chapters=2)
    normal_names = [char["name"] for char in
                    bible.load_bible_docs(normal)["characters"]["characters"]]
    assert "沈砚" not in normal_names
    assert ProjectStore(normal).is_demo() is False


def test_retrieval_filters_demo_entities(store):
    info = index_chapter(store, 1, "沈砚走进青石巷顾宅，把檀香信收进袖口。",
                         {"cast": ["沈砚"], "scene": "青石巷顾宅", "title": "檀香"})
    assert info["ok"] is True and info["added"] == 0, "demo 实体不应写入索引"

    result = search(store, "沈砚 青石巷", chapter=2)
    for hit in result.hits:
        assert "沈砚" not in str(hit.get("text") or "")
        assert "青石巷" not in str(hit.get("scene") or "")


# --------------------------------------------------------------------------- 3. 分段写作


def test_segment_mode_writes_by_beats_and_records_words(project_dir):
    store = ProjectStore(project_dir)
    project = store.load()
    project["settings"]["segment_mode"] = True
    store.save(project)
    plans = sorted(store.chapter_plans().values(), key=lambda item: item["chapter"])
    for plan in plans:
        plan["word_target"] = 1200
    store.save_outline(plans, meta={"volume": 1, "arc": 1,
                                    "generated_by": "test", "source": "test"})

    runner, _provider, _router = make_runner(store, min_words_ratio=0)
    result = runner.run(1)

    assert result.committed is True
    assert result.segments >= 3
    doc = json.loads(open(os.path.join(project_dir, "drafts", "0001.segments.json"),
                          encoding="utf-8").read())
    assert len(doc["segments"]) == result.segments
    assert all(row["words"] >= 500 for row in doc["segments"])
    assert doc["total_words"] >= 1200


def test_segment_failure_retries_once(project_dir):
    store = ProjectStore(project_dir)
    project = store.load()
    project["settings"]["segment_mode"] = True
    store.save(project)

    provider = MockProvider("mock", failures={"segment_1": ["empty"]})
    runner, _provider, _router = make_runner(store, provider=provider, min_words_ratio=0)
    result = runner.run(1)

    assert result.committed is True
    assert any("segment_retry:1" in note for note in result.degraded)


# --------------------------------------------------------------------------- 4. 修订去重与引号


def test_revision_rejects_duplicate_quote_and_span_mismatch():
    text = "第一段。\n\n第二段。\n\n第三段。"
    rejections = []
    new_text, replaced = apply_revisions(
        text,
        [{"index": 0, "text": "第二段。"},
         {"index": 1, "text": "“引号没闭合。"},
         {"index": 2, "text": "改过的第三段。"}],
        expected={0: "第一段。", 1: "第二段。", 2: "内容对不上。"},
        rejections=rejections,
    )
    reasons = {item["reason"] for item in rejections}
    assert "duplicate_paragraph" in reasons
    assert "unbalanced_quotes" in reasons
    assert "span_mismatch" in reasons
    assert replaced == 0 and new_text == text


def test_same_paragraph_revised_only_once():
    already = set()
    rejections = []
    text = "第一段。\n\n第二段。"
    first_text, replaced = apply_revisions(
        text, [{"index": 0, "text": "第一段改。"}], already=already, rejections=rejections)
    assert replaced == 1
    second_text, replaced_again = apply_revisions(
        first_text, [{"index": 0, "text": "第一段再改。"}], already=already,
        rejections=rejections)
    assert replaced_again == 0
    assert second_text == first_text
    assert any(item["reason"] == "already_revised" for item in rejections)


def test_dedupe_paragraphs_removes_repeats():
    text = "第一段。\n\n第二段。\n\n第一段。\n\n第二段。"
    deduped, removed = dedupe_paragraphs(text)
    assert removed == 2
    assert deduped == "第一段。\n\n第二段。"
    assert quotes_balanced("“引号成对。”") is True
    assert quotes_balanced("“引号没闭合。") is False


def test_engine_revision_dedupes_and_keeps_quotes(project_dir):
    """验收 1：3B 风格短输出 + 重复段 + 坏引号，跑完整 3 章。"""
    store = ProjectStore(project_dir)
    tags = [
        "檐水顺着瓦沟滴到石阶上，声音一下轻一下重。",
        "楼道的灯灭了一盏，墙上的影子跟着短了半截。",
        "风把窗纸吹得鼓起，又慢慢贴回木框上。",
    ]

    def chapter_draft(chapter: int) -> str:
        # 每章在每段中插入不同的细节句，避免跨章近似重复（v0.7.2）
        tag = tags[(chapter - 1) % len(tags)]
        paragraphs = DRAFT_3B.split("\n\n")
        return "\n\n".join(paragraph.replace("。", f"。{tag}", 1) for paragraph in paragraphs)

    results = []
    for chapter in (1, 2, 3):
        chapter_provider = MockProvider("mock", draft_text=chapter_draft(chapter),
                                        overrides={"revise": BAD_REVISE})
        chapter_runner, _p, _r = make_runner(store, provider=chapter_provider, min_words_ratio=0)
        results.append(chapter_runner.run(chapter))

    assert all(result.committed for result in results)
    for chapter in (1, 2, 3):
        text = open(os.path.join(project_dir, "chapters", f"{chapter:04d}.md"),
                    encoding="utf-8").read()
        paragraphs = [block.strip() for block in text.split("\n\n") if block.strip()]
        assert len(paragraphs) == len(set(paragraphs)), f"第 {chapter} 章终稿有重复段"
        assert quotes_balanced(text) is True, f"第 {chapter} 章引号不成对"
    degraded = " ".join(note for result in results for note in result.degraded)
    assert "duplicate_paragraphs_removed" in degraded
    assert "unbalanced_quotes" in degraded


# --------------------------------------------------------------------------- 5. 抽取兜底


def test_invalid_extract_json_falls_back_with_ledger_records(project_dir):
    store = ProjectStore(project_dir)
    provider = MockProvider("mock", overrides={"extract": "这不是 JSON"})
    runner, _provider, _router = make_runner(store, provider=provider, min_words_ratio=0)
    result = runner.run(1)

    assert result.committed is True
    commit = store.chapter_state(1)["steps"]["commit"]
    assert commit["extract_source"] == "fallback"
    assert commit["patch_incomplete"] is True

    delta = json.loads(open(bible.delta_path(project_dir, 1), encoding="utf-8").read())
    assert delta["source"] == "fallback"
    assert delta["events"][0]["participants"], "回退增量必须有 participants"
    threads = delta["threads"]
    assert threads["opened"] or threads["advanced"] or threads["closed"], "回退增量必须有伏笔记录"


def test_schema_invalid_extract_is_repaired_before_fallback(project_dir):
    store = ProjectStore(project_dir)
    payload = {
        "chapter": 1,
        "events": [{"summary": "主角核对账册并发现疑点"}],
        "state_changes": [{"char": "C-001", "field": "last_seen_chapter", "to": 1}],
        "threads": {"advanced": [{"id": "T-001"}]},
        "l0": {"summary": "主角核对账册并发现疑点。", "events": []},
    }
    provider = MockProvider("mock", overrides={
        "extract": json.dumps(payload, ensure_ascii=False)})
    runner, _provider, _router = make_runner(store, provider=provider, min_words_ratio=0)
    result = runner.run(1)

    assert result.committed is True
    commit = store.chapter_state(1)["steps"]["commit"]
    assert commit["extract_source"] == "llm_repaired"
    delta = json.loads(open(bible.delta_path(project_dir, 1), encoding="utf-8").read())
    assert delta["state_changes"][0]["evidence"]
    assert delta["threads"]["advanced"][0]["evidence"]


# --------------------------------------------------------------------------- 6. 自检与 P1


def test_selftest_writes_zip_and_small_model_warning(tmp_path):
    result = selftest.run_selftest(
        str(tmp_path / "selftest"), provider="mock", model="qwen2.5-3b",
        chapters=2, words_per_chapter=600,
    )
    assert result["ok"] is True, result.get("failure")
    zip_path = result["paths"].get("zip_path") or ""
    assert zip_path.endswith(".zip") and os.path.exists(zip_path)
    metrics = json.loads(open(result["paths"]["metrics"], encoding="utf-8").read())
    assert metrics["paths"]["zip_path"] == zip_path
    assert metrics["sections"]["blocked"] == []
    assert "retries" in metrics["sections"] and "degraded" in metrics["sections"]
    assert any("<7B" in item for item in result["warnings"])

    html = open(result["paths"]["report"], encoding="utf-8").read()
    for section in ("阻塞", "降级记录", "重试", "正文全文"):
        assert section in html


def _mock_router(provider: MockProvider):
    from ainovel.llm.router import RoleRouter

    return RoleRouter(
        {"schema_version": 1, "roles": {"architect": {"bindings": [
            {"name": "mock", "provider": "mock", "model": "mock", "local": True}]}}},
        providers={"mock": provider},
    )


def test_version_is_071():
    from desktop import __version__ as desktop_version

    assert __version__ == "0.7.7"
    assert desktop_version == "0.7.7"
