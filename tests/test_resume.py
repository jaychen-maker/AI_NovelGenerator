# tests/test_resume.py
# -*- coding: utf-8 -*-
"""验收点：draft 后中断可续跑，不重复起草、commit 只执行一次。"""

from __future__ import annotations

import os

from conftest import make_runner


def test_resume_after_draft_does_not_redraft(store):
    runner, provider, _ = make_runner(store)
    first = runner.run(1, stop_after="draft")

    assert first.status == "drafted"
    assert os.path.exists(store.paths.draft_md(1))
    assert not os.path.exists(store.paths.final_md(1)), "草稿阶段不能写终稿"
    tasks = [call["task"] for call in provider.calls]
    assert tasks.count("plan") == 1
    assert tasks.count("draft") == 1

    # 新 runner 模拟进程重启（状态只在磁盘上）
    runner2, _, _ = make_runner(store, provider=provider)
    second = runner2.run(1, resume=True)

    assert second.committed is True
    assert os.path.exists(store.paths.final_md(1))
    tasks = [call["task"] for call in provider.calls]
    assert tasks.count("draft") == 1, "续跑不应重新起草"
    assert tasks.count("plan") == 1, "续跑不应重新规划"

    # 已提交后再跑：不产生任何模型调用
    calls_before = len(provider.calls)
    third = runner2.run(1, resume=True)
    assert third.committed is True
    assert len(provider.calls) == calls_before


def test_resume_continues_after_audit(store):
    runner, provider, _ = make_runner(store)
    runner.run(1, stop_after="audit")
    assert os.path.exists(store.paths.audit_json(1))
    assert not os.path.exists(store.paths.final_md(1))

    runner2, _, _ = make_runner(store, provider=provider)
    result = runner2.run(1, resume=True)
    assert result.committed is True
    assert [c["task"] for c in provider.calls].count("draft") == 1


def test_no_resume_forces_full_regeneration(store):
    runner, provider, _ = make_runner(store)
    runner.run(1, stop_after="draft")
    runner.run(1, resume=False)
    tasks = [call["task"] for call in provider.calls]
    assert tasks.count("draft") == 2, "--no-resume 应重新起草"
