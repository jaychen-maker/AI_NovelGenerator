# tests/conftest.py
# -*- coding: utf-8 -*-
"""测试夹具：全部离线，只使用 mock provider，不调用任何真实付费 API。"""

from __future__ import annotations

import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from ainovel.engine.chapter import ChapterRunner  # noqa: E402
from ainovel.engine.stages import DEFAULT_SEED, create_project  # noqa: E402
from ainovel.llm.mock import MockProvider  # noqa: E402
from ainovel.llm.roles import mock_roles  # noqa: E402
from ainovel.llm.router import ChapterPolicyLock, RoleRouter  # noqa: E402
from ainovel.store.journal import Journal  # noqa: E402
from ainovel.store.project import ProjectStore  # noqa: E402


@pytest.fixture
def project_dir(tmp_path):
    path = tmp_path / "demo"
    create_project(str(path), DEFAULT_SEED, chapters=3, words_per_chapter=600, provider="mock")
    return str(path)


@pytest.fixture
def store(project_dir):
    return ProjectStore(project_dir)


def make_runner(store, *, provider=None, failures=None, roles=None, events=None,
                policy_lock=None, draft_text=None, min_words_ratio=None):
    provider = provider or MockProvider("mock", failures=failures, draft_text=draft_text)
    journal = Journal(store)
    router = RoleRouter(
        roles or mock_roles("mock"),
        providers={"mock": provider, "mock-cloud": provider, "mock-local": provider},
        journal=journal,
        policy_lock=policy_lock or ChapterPolicyLock(),
        on_event=(events.append if events is not None else None),
    )
    runner = ChapterRunner(store, router, journal, policy_lock=router.policy_lock)
    if min_words_ratio is not None:
        # 只给「不测字数下限」的用例放开，引擎默认仍要求 85%
        runner.settings = {**runner.settings, "min_words_ratio": min_words_ratio}
    return runner, provider, router


def dual_binding_roles():
    """云端 binding（会注入 policy 拦截）+ 本地 binding。"""
    def bindings():
        return [
            {"name": "mock-cloud", "provider": "mock", "model": "cloud-model",
             "temperature": 0.7, "max_output": 2000, "local": False},
            {"name": "mock-local", "provider": "mock", "model": "local-model",
             "temperature": 0.7, "max_output": 2000, "local": True},
        ]

    return {
        "schema_version": 1,
        "max_attempts_per_binding": 1,
        "roles": {role: {"bindings": bindings()} for role in
                  ("writer", "reviewer", "extractor", "style_detector", "summarizer")},
    }
