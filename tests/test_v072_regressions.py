# tests/test_v072_regressions.py
# -*- coding: utf-8 -*-
"""v0.7.2 回归：真实 3B 重跑暴露的七条路径，全部离线验证。"""

from __future__ import annotations

import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from conftest import make_runner
from ainovel import __version__, api, selftest
from ainovel.engine import stages
from ainovel.llm.mock import MockProvider
from ainovel.quality.reviser import dedupe_paragraphs, near_duplicate, quotes_balanced
from ainovel.store import bible
from ainovel.store.project import ProjectStore

NEUTRAL_SEED = "旧城账房在父亲死后接手账目，一封匿名信让旧案重新浮出水面。"

DRAFT_SAFE = (
    "他推开门，把账册放在桌上。屋里很静，只有檐水在响。\n\n"
    "灯芯爆了一下。他停住脚，听见廊下有脚步。\n\n"
    "“谁在外面？”他问。没有人回答。\n\n"
    "雨在半夜停了。石阶上积着水，映出半扇窗。\n\n"
    "他把灯往前挪了挪，看清了纸背的一点褐色。\n\n"
    "门外的人没有进来。风把门帘吹起一角，又落下去。"
)


def _new_project(tmp_path, name="p", **kwargs) -> str:
    path = tmp_path / name
    api.create_project(str(path), NEUTRAL_SEED, chapters=kwargs.pop("chapters", 3),
                       words_per_chapter=kwargs.pop("words_per_chapter", 600),
                       provider="mock", **kwargs)
    return str(path)


# --------------------------------------------------------------------------- 1. 阶段失败终止


class _ShortTableHandler(BaseHTTPRequestHandler):
    """architect 阶段正常返回，唯独章表只给 1 章。"""

    def log_message(self, *args):
        return

    def _send(self, code, payload):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):  # noqa: N802
        return self._send(404, {"error": "not found"})

    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("Content-Length") or 0)
        payload = json.loads(self.rfile.read(length).decode("utf-8", "replace") or "{}")
        messages = payload.get("messages") or []
        user = next((item.get("content") or "" for item in messages
                     if item.get("role") == "user"), "")
        if "设计 3–6 个核心人物" in user:
            content = {"characters": [
                {"id": "C-001", "name": "周牧", "aliases": [], "role": "protagonist",
                 "status": "alive", "location": "华联大厦", "description": "账务经理。",
                 "body_state": "", "psychology": "查旧账", "inventory": []},
                {"id": "C-002", "name": "陈叔", "aliases": [], "role": "rival",
                 "status": "alive", "location": "华联大厦", "description": "旧同事。",
                 "body_state": "", "psychology": "试探周牧", "inventory": []}]}
        elif "设计世界观硬规则" in user:
            content = {"rules": [{"id": "W-R001", "statement": "入夜只留一个门。", "type": "时间"}],
                       "geography": [{"id": "W-G001", "name": "华联大厦", "description": "旧楼。"}]}
        elif "前两卷与首弧" in user:
            content = {"volumes": [{"id": "V1", "title": "第一卷", "goal": "查旧账",
                                    "chapter_range": [1, 12], "status": "detailed"}],
                       "arcs": [{"id": "A1", "volume_id": "V1", "goal": "查到第一层真相",
                                 "chapter_range": [1, 3], "status": "detailed"}]}
        elif "写章表" in user:
            content = {"chapters": [{"chapter": 1, "title": "唯一章", "goal": "周牧查账",
                                     "conflict": "陈叔试探", "turn": "账册少一页",
                                     "hook": "背面有字", "characters_involved": ["周牧"],
                                     "location": "华联大厦", "story_time": "第1日 黄昏",
                                     "word_target": 600}]}
        elif "把用户输入扩写成故事种子" in user:
            content = {"logline": "周牧在华联大厦接手旧账。", "protagonist": "周牧",
                       "desire": "查账", "obstacle": "陈叔", "unique_setting": "旧账册",
                       "risk_level": "low"}
        elif "400–500 字梗概" in user:
            content = {"premise": "周牧接手旧账，发现少了一页。", "themes": ["信任"],
                       "compass": "查到第一层真相", "tone": "冷硬"}
        else:
            text = "ok"
            return self._send(200, {"choices": [{"message": {"content": text},
                                                 "finish_reason": "stop"}],
                                    "usage": {"prompt_tokens": 5, "completion_tokens": 2}})
        self._send(200, {"choices": [{"message": {"content": json.dumps(content, ensure_ascii=False)},
                                      "finish_reason": "stop"}],
                         "usage": {"prompt_tokens": 20, "completion_tokens": 80}})


@pytest.fixture
def short_table_server():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _ShortTableHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()


def test_selftest_aborts_when_chapter_table_short(short_table_server, tmp_path):
    project = tmp_path / "project"
    result = selftest.run_selftest(
        str(project), base_url=short_table_server + "/v1", model="a-model",
        provider="openai", chapters=3, out_dir=str(tmp_path / "out"),
        words_per_chapter=400, timeout=10,
    )
    assert result["ok"] is False
    assert result["failure"]["category"] == "pipeline"
    assert "chapter_table" in result["failure"]["message"]
    assert "章生成失败" in result["failure"]["message"]
    chapters_dir = project / "chapters"
    assert not chapters_dir.exists() or not list(chapters_dir.glob("*.md"))
    for path in project.rglob("*.md"):
        text = path.read_text(encoding="utf-8")
        assert "主角" not in text and "对手" not in text
    assert (tmp_path / "out" / "report.html").is_file()
    assert result["paths"].get("zip_path")

    # CLI 也必须返回非 0
    rc = selftest.main([
        "--project", str(tmp_path / "project-cli"),
        "--base-url", short_table_server + "/v1", "--model", "a-model",
        "--provider", "openai", "--chapters", "3", "--words", "400",
        "--timeout", "10", "--out", str(tmp_path / "out-cli"),
    ])
    assert rc != 0


# --------------------------------------------------------------------------- 2. demo 文案


def test_demo_words_only_in_demo_branches():
    non_demo_outputs = [
        json.dumps(stages._deterministic_seed("旧城旧账。", "悬疑"), ensure_ascii=False),
        json.dumps(stages._deterministic_volumes(3), ensure_ascii=False),
        json.dumps(stages._deterministic_arcs(3), ensure_ascii=False),
        json.dumps(stages._deterministic_chapters(3, 600), ensure_ascii=False),
        json.dumps(stages._deterministic_world(), ensure_ascii=False),
        json.dumps(stages._deterministic_cast(), ensure_ascii=False),
    ]
    for payload in non_demo_outputs:
        for word in ("沈砚", "青石巷", "苏明远", "檀香", "账房"):
            assert word not in payload, f"非 demo 输出出现示例词 {word}"

    demo_payload = json.dumps(stages._deterministic_chapters(2, 600, demo=True),
                              ensure_ascii=False)
    assert "沈砚" in demo_payload


# --------------------------------------------------------------------------- 3. 审校不否决


def test_reviewer_major_commits_with_needs_review(store):
    provider = MockProvider("mock", reviewer_issues=[{
        "type": "motivation", "severity": "major", "paragraph": 0,
        "message": "人物动机突变", "evidence": "他忽然改口", "suggestion": "补一句原因",
    }])
    runner, _p, _r = make_runner(store, provider=provider, min_words_ratio=0)
    result = runner.run(1)
    assert result.committed is True
    assert result.needs_review is True
    assert any("reviewer.motivation" in code for code in result.review_codes)


def test_unlocated_reviewer_issue_downgraded(store):
    provider = MockProvider("mock", reviewer_issues=[{
        "type": "logic", "severity": "major", "paragraph": 999,
        "message": "整体逻辑问题",
    }])
    runner, _p, _r = make_runner(store, provider=provider, min_words_ratio=0)
    result = runner.run(1)
    assert result.committed is True
    assert result.needs_review is False
    assert any("reviewer_unlocated_downgraded" in note for note in result.degraded)


# --------------------------------------------------------------------------- 4. 正文净化


def test_prose_sanitizes_ids_and_truncated_fragments(store):
    draft = (
        "C-001 推开门，把账册放在桌上。屋里很静，只有檐水在响。\n\n"
        "“门外是谁？\n\n"
        "C-999 走进来，把伞靠在墙边。他没有说话。\n\n"
        "灯芯爆了一下。他停住脚，听见廊下有脚步。\n\n"
        "雨在半夜停了。石阶上积着水，映出半扇窗。\n\n"
        "他在椅子坐下，把账册翻到最后一页，纸边有一道新折痕。\n\n"
        "门外传来电梯的响声。楼道里的灯灭了一盏，又亮起来。\n\n"
        "门外的人没有进来。风把门帘吹起一角，又落下去。\n\n"
        "他把灯往前挪了挪，"
    )
    provider = MockProvider("mock", draft_text=draft)
    runner, _p, _r = make_runner(store, provider=provider, min_words_ratio=0)
    result = runner.run(1)

    assert result.committed is True
    text = open(os.path.join(store.root, "chapters", "0001.md"), encoding="utf-8").read()
    assert "C-" not in text
    assert quotes_balanced(text) is True
    for paragraph in [item.strip() for item in text.split("\n\n") if item.strip()]:
        assert not paragraph.endswith(("，", "、", "“", "「"))
    degraded = " ".join(result.degraded)
    assert "prose_id_replaced" in degraded
    assert "prose_id_dropped" in degraded
    assert "prose_truncated_dropped" in degraded


def test_prompt_strips_placeholder_names(store):
    docs = bible.load_bible_docs(store.root)
    docs["characters"]["characters"] = [
        {"id": "C-001", "name": "周牧", "aliases": [], "status": "alive", "location": "华联大厦",
         "description": "", "body_state": "", "psychology": "", "inventory": []},
        {"id": "C-002", "name": "陈叔", "aliases": [], "status": "alive", "location": "华联大厦",
         "description": "", "body_state": "", "psychology": "", "inventory": []},
    ]
    bible.save_bible_docs(store.root, docs)
    runner, _p, _r = make_runner(store, min_words_ratio=0)
    assert runner._strip_placeholders("主角走进大楼，对手在等他。") == "周牧走进大楼，陈叔在等他。"


# --------------------------------------------------------------------------- 5. 近似重复


def test_near_duplicate_thresholds():
    base = "他沿着回廊走到尽头那扇半开的门前停下来听了听里面的动静才伸手。"
    assert near_duplicate(base, base + "然后推门。")
    changed = base[:-2] + "离开。"
    assert near_duplicate(base, changed)

    text = f"{base}\n\n{base + '他退后一步。'}\n\n完全不同的一段，写着雨声和灯影。"
    deduped, removed = dedupe_paragraphs(text)
    assert removed == 1
    assert deduped.count("回廊") == 1


def test_cross_chapter_near_duplicate_removed(project_dir):
    store = ProjectStore(project_dir)
    first, _p, _r = make_runner(store, provider=MockProvider("mock", draft_text=DRAFT_SAFE),
                                min_words_ratio=0)
    assert first.run(1).committed

    repeated = DRAFT_SAFE.split("\n\n")[0]
    extra = "\n\n".join([
        "他回到桌前，把灯芯挑亮，账册的封皮有些发潮。",
        "第二天清晨，楼下有人敲门，敲了三下就停了。",
        "陈叔站在门口，手里拿着一只旧信封，没有进来。",
        "两个人隔着门槛看了一会儿，谁都没有先开口。",
        "远处传来电梯的响声，楼道里的灯灭了一盏。",
        "他把信封接过来，纸角上有一个被水浸开的章。",
    ])
    second, _p, _r = make_runner(
        store, provider=MockProvider("mock", draft_text=repeated + "\n\n" + extra),
        min_words_ratio=0)
    result = second.run(2)
    assert result.committed is True
    text = open(os.path.join(project_dir, "chapters", "0002.md"), encoding="utf-8").read()
    assert repeated not in text
    assert "duplicate_paragraphs_removed" in " ".join(result.degraded)


# --------------------------------------------------------------------------- 6. 空段与超时


def test_segment_first_empty_falls_back_to_single_draft(project_dir):
    store = ProjectStore(project_dir)
    project = store.load()
    project["settings"]["segment_mode"] = True
    store.save(project)

    provider = MockProvider("mock", failures={"segment_1": ["empty", "empty", "empty"]})
    runner, _p, _r = make_runner(store, provider=provider, min_words_ratio=0)
    result = runner.run(1)

    assert result.committed is True
    assert result.segments == 0
    assert any("segment_first_empty_fallback_single" in note for note in result.degraded)


def test_style_detect_timeout_degrades_to_rules(project_dir):
    store = ProjectStore(project_dir)
    provider = MockProvider("mock", failures={"style_detect": ["timeout"]})
    runner, _p, _r = make_runner(store, provider=provider, min_words_ratio=0)
    result = runner.run(1)

    assert result.committed is True
    assert any("style_detect_timeout" in note for note in result.degraded)


# --------------------------------------------------------------------------- 7. 账本落账


def test_delta_applied_to_threads_and_characters(project_dir):
    store = ProjectStore(project_dir)
    payload = {
        "chapter": 1,
        "events": [{"summary": "周牧核对账册", "participants": ["未知", "C-001"]}],
        "state_changes": [{"char": "C-001", "field": "location", "to": "账房",
                           "cause": "去核对账册", "evidence": "正文第一段"}],
        "threads": {"advanced": [{"id": "T-001", "evidence": "正文第二段"}]},
        "l0": {"summary": "周牧核对账册并发现少了一页。", "events": []},
    }
    provider = MockProvider("mock", overrides={"extract": json.dumps(payload, ensure_ascii=False)})
    runner, _p, _r = make_runner(store, provider=provider, min_words_ratio=0)
    result = runner.run(1)
    assert result.committed is True

    docs = bible.load_bible_docs(project_dir)
    char = next(item for item in docs["characters"]["characters"] if item["id"] == "C-001")
    assert char["location"] == "账房"
    assert any(item.get("chapter") == 1 and item.get("field") == "location"
               for item in char.get("state_history") or [])
    thread = next(item for item in docs["threads"]["threads"] if item["id"] == "T-001")
    assert thread["status"] in ("advanced", "paid")
    assert any(item.get("chapter") == 1 for item in thread.get("history") or [])

    delta = json.loads(open(bible.delta_path(project_dir, 1), encoding="utf-8").read())
    assert "未知" not in delta["events"][0]["participants"]
    assert "C-001" in delta["events"][0]["participants"]


def test_placeholder_cast_refuses_real_writer(project_dir):
    from ainovel.engine.chapter import ChapterRunner
    from ainovel.errors import ProjectError
    from ainovel.llm.router import ChapterPolicyLock, RoleRouter

    store = ProjectStore(project_dir)
    roles = selftest.build_roles(provider="ollama", base_url="http://127.0.0.1:1", model="qwen2.5-3b")
    router = RoleRouter(roles, providers={"ollama": MockProvider("ollama")},
                        policy_lock=ChapterPolicyLock())
    runner = ChapterRunner(store, router, policy_lock=router.policy_lock)
    with pytest.raises(ProjectError) as info:
        runner.run(1)
    assert "占位" in str(info.value)


def test_version_is_072():
    from desktop import __version__ as desktop_version

    assert __version__ == "0.7.8"
    assert desktop_version == "0.7.8"
