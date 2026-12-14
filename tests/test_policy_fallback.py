# tests/test_policy_fallback.py
# -*- coding: utf-8 -*-
"""验收点：云端 PolicyBlocked 时自动切本地并锁定本章，下一章恢复云端。"""

from __future__ import annotations

import pytest

from conftest import dual_binding_roles, make_runner
from ainovel.engine.chapter import ChapterRunner
from ainovel.errors import PolicyBlockedError
from ainovel.llm.mock import MockProvider
from ainovel.llm.router import RoleRouter
from ainovel.store.journal import Journal


def _runner_with_bindings(store, events=None, cloud_failures=None, local_failures=None,
                          roles=None):
    cloud = MockProvider("cloud", failures=cloud_failures or {})
    local = MockProvider("local", failures=local_failures or {})
    journal = Journal(store)
    router = RoleRouter(
        roles or dual_binding_roles(),
        providers={"mock-cloud": cloud, "mock-local": local},
        journal=journal,
        on_event=(events.append if events is not None else None),
    )
    runner = ChapterRunner(store, router, journal, policy_lock=router.policy_lock)
    return runner, cloud, local, router


def test_policy_blocked_switches_to_local_and_locks_chapter(store):
    events = []
    runner, cloud, local, _ = _runner_with_bindings(store, events, cloud_failures={"draft": ["policy_blocked"]})

    result = runner.run(1)

    assert result.committed is True
    assert result.policy_local is True, "本章应被标记为切本地"

    fallbacks = [event for event in events if event.get("type") == "fallback"]
    assert fallbacks, "必须发出 fallback 事件"
    assert fallbacks[0]["reason"] == "policy_blocked"
    assert fallbacks[0]["to"] == "mock-local"

    # 被拦截后，本章后续步骤全部走本地
    assert any(call["task"] == "draft" for call in local.calls)
    assert all(call["binding"] == "mock-local" for call in local.calls)
    # 云端只在 plan 与 draft 上各尝试一次
    assert [call["task"] for call in cloud.calls] == ["plan", "draft"]

    # 锁定状态写回 chapter state，断点续跑仍走本地
    state = store.chapter_state(1)
    assert state["policy_local"] is True

    # 下一章重新按链选择：先试云端
    before_cloud = len(cloud.calls)
    runner.run(2)
    new_calls = cloud.calls[before_cloud:]
    assert new_calls and new_calls[0]["chapter"] == 2
    assert new_calls[0]["binding"] == "mock-cloud"


def test_policy_switch_without_lock_when_disabled(store):
    roles = dual_binding_roles()
    roles["lock_local_after_policy"] = False
    events = []
    runner, _cloud, local, _ = _runner_with_bindings(
        store, events, cloud_failures={"draft": ["policy_blocked"]}, roles=roles,
    )

    result = runner.run(1)

    assert result.committed is True
    assert result.policy_local is False, "关闭开关后本次切本地，但不锁定本章"
    assert store.chapter_state(1)["policy_local"] is False
    assert any(call["task"] == "draft" for call in local.calls)
    assert any(event.get("type") == "fallback" for event in events)


def test_policy_blocked_without_local_raises(store):
    roles = dual_binding_roles()
    for role in roles["roles"]:
        roles["roles"][role]["bindings"] = [roles["roles"][role]["bindings"][0]]  # 只留云端

    cloud = MockProvider("cloud", failures={"draft": ["policy_blocked"]})
    router = RoleRouter(roles, providers={"mock-cloud": cloud})
    runner = ChapterRunner(store, router, Journal(store), policy_lock=router.policy_lock)

    with pytest.raises(PolicyBlockedError):
        runner.run(1)


def test_retryable_error_falls_back_to_next_binding(store):
    events = []
    runner, cloud, local, _ = _runner_with_bindings(store, events, cloud_failures={"draft": ["timeout"]})
    result = runner.run(1)
    assert result.committed is True
    # timeout 不锁定本章，但会降级到本地
    assert any(call["task"] == "draft" for call in local.calls)
    assert not any(event.get("type") == "fallback" for event in events), "非 policy 错误不发 fallback 事件"
    assert store.chapter_state(1)["policy_local"] is False
