# tests/test_engine_demo.py
# -*- coding: utf-8 -*-
"""端到端：3 章闭环、分层摘要、设定库兼容、GUI 解耦。"""

from __future__ import annotations

import os
import re
import subprocess
import sys

from ainovel import api
from ainovel.store import bible


def test_three_chapter_demo_runs_end_to_end(project_dir):
    report = api.run(project_dir, chapters="1-3", provider="mock")
    assert not report.stopped_reason
    assert len(report.chapters) == 3
    assert all(chapter.committed for chapter in report.chapters)

    for chapter in (1, 2, 3):
        assert os.path.exists(os.path.join(project_dir, "chapters", f"{chapter:04d}.md"))
        assert os.path.exists(os.path.join(project_dir, "drafts", f"{chapter:04d}.draft.md"))
        assert os.path.exists(os.path.join(project_dir, "summaries", "chapters", f"{chapter:04d}.json"))

    # 终稿与草稿分离：终稿不能有 markdown 标题
    for chapter in (1, 2, 3):
        text = open(os.path.join(project_dir, "chapters", f"{chapter:04d}.md"), encoding="utf-8").read()
        assert text.strip()
        assert not re.search(r"^#{1,6}\s", text, re.MULTILINE)


def test_story_bible_deltas_are_compatible(project_dir):
    api.run(project_dir, chapters="1-2", provider="mock")
    deltas = bible.load_deltas(project_dir)
    assert [d["chapter"] for d in deltas] == [1, 2]
    for delta in deltas:
        errors = [i for i in bible.validate_delta(delta) if i.get("level") == "ERROR"]
        assert errors == []

    projection = bible.project_state(project_dir, 2)
    assert projection["last_chapter"] == 2
    assert projection["events"]
    assert bible.validate_bible(project_dir) == []


def test_l1_summary_generated_at_chapter_five(tmp_path):
    project = tmp_path / "five"
    api.create_project(str(project), chapters=5, words_per_chapter=400, provider="mock")
    report = api.run(str(project), chapters="1-5", provider="mock")
    assert not report.stopped_reason
    l1_path = os.path.join(str(project), "summaries", "blocks5", "0001-0005.json")
    assert os.path.exists(l1_path), "第 5 章应触发 L1 块摘要"


def test_ainovel_has_no_gui_imports():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    pattern = re.compile(r"(import customtkinter|from customtkinter|from ui\b|import ui\b)")
    offenders = []
    for base, _dirs, files in os.walk(os.path.join(root, "ainovel")):
        for name in files:
            if not name.endswith(".py"):
                continue
            path = os.path.join(base, name)
            with open(path, encoding="utf-8") as f:
                if pattern.search(f.read()):
                    offenders.append(path)
    assert offenders == []


def test_cli_smoke(tmp_path):
    project = tmp_path / "cli-demo"
    env = dict(os.environ)
    env["PYTHONPATH"] = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    base = [sys.executable, "-m", "ainovel.cli"]
    # v0.7.7：字数不足不定稿，先把目标调低，保证 mock 短稿也能到达 85%
    init = subprocess.run(base + ["init", "--project", str(project), "--words", "400"],
                          capture_output=True, text=True, env=env, cwd=env["PYTHONPATH"], timeout=180)
    assert init.returncode == 0, init.stderr[-2000:]
    result = subprocess.run(
        base + ["run", "--project", str(project), "--chapters", "1-2", "--provider", "mock"],
        capture_output=True, text=True, env=env, cwd=env["PYTHONPATH"], timeout=180,
    )
    assert result.returncode == 0, result.stderr[-2000:]
    assert os.path.exists(os.path.join(str(project), "chapters", "0002.md"))
