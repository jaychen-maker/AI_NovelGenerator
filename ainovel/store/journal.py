# ainovel/store/journal.py
# -*- coding: utf-8 -*-
"""事件日志：runs/events.jsonl（只追加）。

每次模型调用、降级、章节提交都写一行，用于成本与耗时核查。
"""

from __future__ import annotations

import json
import os
import uuid
from typing import Any, Dict, List, Optional

from ..util import ensure_dir, now_iso
from .project import ProjectStore


class Journal:
    def __init__(self, store: ProjectStore, run_id: Optional[str] = None) -> None:
        self.store = store
        self.run_id = run_id or f"{now_iso().replace(':', '').replace('-', '')}-{uuid.uuid4().hex[:6]}"

    @property
    def path(self) -> str:
        return os.path.join(self.store.paths.runs_dir, "events.jsonl")

    def append(self, event_type: str, **fields: Any) -> Dict[str, Any]:
        ensure_dir(self.store.paths.runs_dir)
        row = {"ts": now_iso(), "run_id": self.run_id, "type": event_type}
        row.update(fields)
        with open(self.path, "a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
        return row

    def record_call(self, response: Any, *, role: str, task: str, chapter: int, status: str = "ok", kind: str = "") -> None:
        self.append(
            "call",
            chapter=chapter,
            role=role,
            task=task,
            binding=response.binding,
            provider=response.provider,
            model=response.model,
            local=bool(response.local),
            prompt_tokens=response.prompt_tokens,
            completion_tokens=response.completion_tokens,
            latency_ms=response.latency_ms,
            cost_usd=round(float(response.cost_usd or 0.0), 8),
            status=status,
            error_kind=kind,
        )

    def events(self) -> List[Dict[str, Any]]:
        if not os.path.isfile(self.path):
            return []
        rows: List[Dict[str, Any]] = []
        with open(self.path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    data = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(data, dict):
                    rows.append(data)
        return rows

    def cost_summary(self) -> Dict[str, Any]:
        rows = [e for e in self.events() if e.get("type") == "call"]
        total_cost = sum(float(r.get("cost_usd") or 0) for r in rows)
        prompt_tokens = sum(int(r.get("prompt_tokens") or 0) for r in rows)
        completion_tokens = sum(int(r.get("completion_tokens") or 0) for r in rows)
        latency = sum(int(r.get("latency_ms") or 0) for r in rows)
        by_chapter: Dict[str, Dict[str, Any]] = {}
        by_role: Dict[str, Dict[str, Any]] = {}
        for row in rows:
            for bucket, key in (
                (by_chapter, str(row.get("chapter") or 0)),
                (by_role, str(row.get("role") or "")),
            ):
                entry = bucket.setdefault(
                    key, {"calls": 0, "cost_usd": 0.0, "prompt_tokens": 0, "completion_tokens": 0, "latency_ms": 0}
                )
                entry["calls"] += 1
                entry["cost_usd"] = round(entry["cost_usd"] + float(row.get("cost_usd") or 0), 8)
                entry["prompt_tokens"] += int(row.get("prompt_tokens") or 0)
                entry["completion_tokens"] += int(row.get("completion_tokens") or 0)
                entry["latency_ms"] += int(row.get("latency_ms") or 0)
        return {
            "calls": len(rows),
            "cost_usd": round(total_cost, 8),
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "latency_ms": latency,
            "by_chapter": by_chapter,
            "by_role": by_role,
        }
