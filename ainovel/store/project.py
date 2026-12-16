# ainovel/store/project.py
# -*- coding: utf-8 -*-
"""项目目录布局与 project.json 读写。

目录（相对项目根）：
    project.json  seed.md  config/roles.json  config/style_profile.json
    outline/{seed,premise,volumes,arcs,chapters}.json
    story_bible/{world,characters,relations,threads,chapter_plan}.json + deltas/
    drafts/0001.{plan.json,draft.md,audit.json,state.json}
    chapters/0001.md
    summaries/chapters/0001.json  summaries/blocks5/0001-0005.json
    index/{meta.json,chunks.jsonl}
    runs/events.jsonl
"""

from __future__ import annotations

import copy
import os
from typing import Any, Dict, List, Optional

from ..errors import ProjectError
from ..util import atomic_write_json, read_json, read_text, ensure_dir, now_iso

SCHEMA_VERSION = 1

# 检索默认配置：auto 表示「有 chromadb 用 chroma，否则本地向量库」；
# mock demo 会显式写成 local，避免测试依赖可选包。
DEFAULT_RETRIEVAL: Dict[str, Any] = {
    "backend": "auto",  # auto | chroma | local | keyword
    "embedding": {"provider": "hash", "model": "ainovel-hash-384", "dim": 384, "normalize": True},
    "chunking": {"size": 450, "overlap": 60},
    "rerank": {"mode": "hybrid", "vector_weight": 0.75},
    "query_k": 6,
    "max_per_chapter": 2,
}

DEFAULT_SETTINGS: Dict[str, Any] = {
    "language": "zh",
    "word_target": 1200,
    "context_window": 32768,
    "reserved_output": 4096,
    "safety_ratio": 0.05,
    "target_ratio": 0.85,
    "max_revision_rounds": 2,
    "engine_mode": "v2",
    "segment_mode": False,
    # v0.7.3：章表按批生成，每批最多这么多章（弱模型可调到 1）
    "table_chunk_size": 3,
    "retrieval": DEFAULT_RETRIEVAL,
    "style_max_ai_score": 35,
    # v0.7.7：文风检测放宽到 300s、送检 800 字、输出 400 tokens
    "style_detect_timeout": 300,
    "style_detect_max_tokens": 400,
    # v0.7.7：低于目标这个比例就不定稿（正文留在 drafts/）
    "min_words_ratio": 0.85,
}


class ProjectPaths:
    def __init__(self, root: str) -> None:
        self.root = os.path.abspath(root)

    def p(self, *parts: str) -> str:
        return os.path.join(self.root, *parts)

    @property
    def project_json(self) -> str:
        return self.p("project.json")

    @property
    def seed_md(self) -> str:
        return self.p("seed.md")

    @property
    def config_dir(self) -> str:
        return self.p("config")

    @property
    def roles_json(self) -> str:
        return self.p("config", "roles.json")

    @property
    def style_json(self) -> str:
        return self.p("config", "style_profile.json")

    @property
    def outline_dir(self) -> str:
        return self.p("outline")

    @property
    def chapters_json(self) -> str:
        return self.p("outline", "chapters.json")

    @property
    def drafts_dir(self) -> str:
        return self.p("drafts")

    @property
    def chapters_dir(self) -> str:
        return self.p("chapters")

    @property
    def summaries_dir(self) -> str:
        return self.p("summaries")

    @property
    def summary_l0_dir(self) -> str:
        return self.p("summaries", "chapters")

    @property
    def summary_l1_dir(self) -> str:
        return self.p("summaries", "blocks5")

    @property
    def summary_l2_dir(self) -> str:
        return self.p("summaries", "blocks10")

    @property
    def summary_l3_dir(self) -> str:
        return self.p("summaries", "volumes")

    @property
    def knowledge_dir(self) -> str:
        return self.p("knowledge")

    @property
    def index_dir(self) -> str:
        return self.p("index")

    @property
    def runs_dir(self) -> str:
        return self.p("runs")

    @property
    def conflicts_dir(self) -> str:
        return self.p("conflicts")

    @property
    def versions_dir(self) -> str:
        return self.p("versions")

    def version_dir(self, chapter: int) -> str:
        return self.p("versions", f"{chapter:04d}")

    def draft_md(self, chapter: int) -> str:
        return self.p("drafts", f"{chapter:04d}.draft.md")

    def plan_json(self, chapter: int) -> str:
        return self.p("drafts", f"{chapter:04d}.plan.json")

    def audit_json(self, chapter: int) -> str:
        return self.p("drafts", f"{chapter:04d}.audit.json")

    def state_json(self, chapter: int) -> str:
        return self.p("drafts", f"{chapter:04d}.state.json")

    def final_md(self, chapter: int) -> str:
        return self.p("chapters", f"{chapter:04d}.md")

    def l0_json(self, chapter: int) -> str:
        return self.p("summaries", "chapters", f"{chapter:04d}.json")

    def l1_json(self, start: int, end: int) -> str:
        return self.p("summaries", "blocks5", f"{start:04d}-{end:04d}.json")

    def l2_json(self, start: int, end: int) -> str:
        return self.p("summaries", "blocks10", f"{start:04d}-{end:04d}.json")

    def l3_json(self, volume_id: str) -> str:
        return self.p("summaries", "volumes", f"{volume_id}.json")

    def conflict_json(self, chapter: int) -> str:
        return self.p("conflicts", f"chapter_{chapter:03d}.json")


class ProjectStore:
    """项目事实层的读写入口；引擎其它模块不直接 open() 用户文件。"""

    def __init__(self, project_dir: str) -> None:
        if not project_dir:
            raise ProjectError("项目目录为空")
        self.paths = ProjectPaths(project_dir)
        self._project: Optional[Dict[str, Any]] = None

    # ------------------------------------------------------------------ 基础
    @property
    def root(self) -> str:
        return self.paths.root

    def exists(self) -> bool:
        return os.path.isfile(self.paths.project_json)

    def ensure_layout(self) -> None:
        for directory in (
            self.paths.config_dir,
            self.paths.outline_dir,
            self.paths.drafts_dir,
            self.paths.chapters_dir,
            self.paths.summary_l0_dir,
            self.paths.summary_l1_dir,
            self.paths.summary_l2_dir,
            self.paths.summary_l3_dir,
            self.paths.knowledge_dir,
            self.paths.index_dir,
            self.paths.runs_dir,
            self.paths.conflicts_dir,
            self.paths.versions_dir,
            self.paths.p("story_bible", "deltas"),
        ):
            ensure_dir(directory)

    def load(self) -> Dict[str, Any]:
        if self._project is None:
            data = read_json(self.paths.project_json, None)
            if not isinstance(data, dict):
                raise ProjectError(
                    f"项目不存在或 project.json 损坏：{self.paths.project_json}；先运行 `python -m ainovel.cli init`"
                )
            self._project = data
        return self._project

    def save(self, project: Optional[Dict[str, Any]] = None) -> None:
        if project is not None:
            self._project = project
        assert self._project is not None
        self._project["updated_at"] = now_iso()
        atomic_write_json(self.paths.project_json, self._project)

    def settings(self) -> Dict[str, Any]:
        data = copy.deepcopy(DEFAULT_SETTINGS)
        for key, value in (self.load().get("settings") or {}).items():
            if isinstance(value, dict) and isinstance(data.get(key), dict):
                merged = copy.deepcopy(data[key])
                merged.update(value)
                data[key] = merged
            else:
                data[key] = value
        return data

    def seed_text(self) -> str:
        return read_text(self.paths.seed_md).strip()

    def is_demo(self) -> bool:
        """显式 `--demo` 创建的临时项目才允许出现内置示例人物/地点。"""
        if self._project is not None:
            return bool(self._project.get("demo"))
        try:
            return bool(self.load().get("demo"))
        except ProjectError:
            return False

    # ------------------------------------------------------------------ 大纲
    def outline_seed(self) -> Dict[str, Any]:
        return read_json(self.paths.p("outline", "seed.json"), {}) or {}

    def outline_premise(self) -> Dict[str, Any]:
        return read_json(self.paths.p("outline", "premise.json"), {}) or {}

    def outline_volumes(self) -> Dict[str, Any]:
        return read_json(self.paths.p("outline", "volumes.json"), {}) or {}

    def outline_arcs(self) -> Dict[str, Any]:
        return read_json(self.paths.p("outline", "arcs.json"), {}) or {}

    def outline(self) -> Dict[str, Any]:
        data = read_json(self.paths.chapters_json, {}) or {}
        if isinstance(data, list):
            data = {"chapters": data}
        data.setdefault("chapters", [])
        return data

    def chapter_plans(self) -> Dict[int, Dict[str, Any]]:
        plans: Dict[int, Dict[str, Any]] = {}
        for item in self.outline().get("chapters", []):
            try:
                plans[int(item["chapter"])] = item
            except (KeyError, TypeError, ValueError):
                continue
        return plans

    def chapter_plan(self, chapter: int) -> Dict[str, Any]:
        plan = self.chapter_plans().get(chapter)
        if not plan:
            raise ProjectError(
                f"第 {chapter} 章不在章表中；请先运行 `python -m ainovel.cli plan --stage chapter_table`"
            )
        return plan

    def save_outline(self, chapters: List[Dict[str, Any]], meta: Optional[Dict[str, Any]] = None) -> None:
        payload = dict(meta or {})
        payload["schema_version"] = SCHEMA_VERSION
        payload["updated_at"] = now_iso()
        payload["chapters"] = chapters
        atomic_write_json(self.paths.chapters_json, payload)

    # ------------------------------------------------------------------ 配置
    def roles_config(self) -> Dict[str, Any]:
        return read_json(self.paths.roles_json, {}) or {}

    def style_profile(self) -> Dict[str, Any]:
        return read_json(self.paths.style_json, {}) or {}

    # ------------------------------------------------------------------ 进度
    def chapter_state(self, chapter: int) -> Dict[str, Any]:
        data = read_json(self.paths.state_json(chapter), {}) or {}
        data.setdefault("chapter", chapter)
        data.setdefault("steps", {})
        data.setdefault("status", "pending")
        data.setdefault("policy_local", False)
        return data

    def save_chapter_state(self, chapter: int, state: Dict[str, Any]) -> None:
        atomic_write_json(self.paths.state_json(chapter), state)

    def update_progress(self, chapter: int, status: str, **extra: Any) -> None:
        project = self.load()
        progress = project.setdefault("progress", {})
        chapters = progress.setdefault("chapters", {})
        entry = chapters.setdefault(str(chapter), {})
        entry.update({"status": status, "updated_at": now_iso(), **extra})
        progress["last_committed_chapter"] = max(
            int(progress.get("last_committed_chapter") or 0),
            chapter if status == "committed" else 0,
        )
        self.save()

    def add_stats(self, chapter: int, *, cost_usd: float, tokens: int, elapsed_ms: int) -> None:
        project = self.load()
        stats = project.setdefault("stats", {})
        stats["cost_total_usd"] = round(float(stats.get("cost_total_usd") or 0) + cost_usd, 8)
        stats["tokens_total"] = int(stats.get("tokens_total") or 0) + tokens
        stats["elapsed_ms_total"] = int(stats.get("elapsed_ms_total") or 0) + elapsed_ms
        per_chapter = stats.setdefault("chapters", {})
        per_chapter[str(chapter)] = {
            "cost_usd": round(cost_usd, 8),
            "tokens": tokens,
            "elapsed_ms": elapsed_ms,
            "at": now_iso(),
        }
        self.save()

    def next_pending_chapter(self) -> int:
        plans = sorted(self.chapter_plans())
        if not plans:
            return 1
        progress = (self.load().get("progress") or {}).get("chapters") or {}
        for chapter in plans:
            if (progress.get(str(chapter)) or {}).get("status") != "committed":
                return chapter
        return plans[-1] + 1
