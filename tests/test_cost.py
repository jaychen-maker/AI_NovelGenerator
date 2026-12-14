# tests/test_cost.py
# -*- coding: utf-8 -*-
"""验收点：成本可查（每章 token/耗时/成本，批量前可估算）。"""

from __future__ import annotations

import json
import os

from conftest import make_runner
from ainovel import api


def test_events_record_tokens_latency_cost(store):
    runner, _provider, _router = make_runner(store)
    result = runner.run(1)
    assert result.committed is True

    events_path = os.path.join(store.paths.runs_dir, "events.jsonl")
    assert os.path.exists(events_path)
    rows = [json.loads(line) for line in open(events_path, encoding="utf-8") if line.strip()]
    calls = [row for row in rows if row.get("type") == "call"]
    assert calls, "每次模型调用都要记一行"
    for row in calls:
        assert row["chapter"] == 1
        assert row["prompt_tokens"] > 0
        assert row["completion_tokens"] > 0
        assert row["latency_ms"] >= 0
        assert "cost_usd" in row and "role" in row

    summary = api.cost_report(store.root)
    assert summary["calls"] == len(calls)
    assert summary["prompt_tokens"] > 0
    assert "1" in summary["by_chapter"]


def test_project_stats_and_chapter_cost(store):
    runner, _provider, _router = make_runner(store)
    result = runner.run(1)
    project = store.load()
    stats = project["stats"]
    assert stats["tokens_total"] > 0
    assert str(1) in stats["chapters"]
    assert stats["chapters"]["1"]["elapsed_ms"] >= 0
    assert result.cost_usd == 0.0  # mock 是本地模型，成本为 0


def test_estimate_before_batch(store):
    runner, _provider, _router = make_runner(store)
    runner.run(1)
    estimate = api.estimate(store.root, "2-4")
    assert estimate["chapters"] == 3
    assert isinstance(estimate["estimated_cost_usd"], list)
    assert len(estimate["estimated_cost_usd"]) == 2
    assert estimate["basis"] == "events_average"
