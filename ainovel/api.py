# ainovel/api.py
# -*- coding: utf-8 -*-
"""门面接口：GUI/CLI 只调这里，不碰引擎内部实现。

所有函数只接收路径与纯数据；返回 dataclass 或 dict，可 JSON 序列化。
"""

from __future__ import annotations

import os
from typing import Any, Callable, Dict, List, Optional

from .domain import AuditReport, ChapterResult, ContextPack, RunReport
from .engine.chapter import ChapterRunner
from .engine.stages import DEFAULT_SEED, STAGES, create_project as _create_project, run_stage as _run_stage
from .errors import AinovelError, ProjectError
from .llm.budget import Budget
from .llm.cost import estimate_batch_cost
from .llm.mock import MockProvider
from .llm.roles import default_roles, mock_roles
from .llm.router import ChapterPolicyLock, RoleRouter
from .store import bible
from .store.journal import Journal
from .store.project import ProjectStore
from .util import now_iso, read_json, read_text

__all__ = [
    "create_project",
    "run",
    "run_stage",
    "build_context",
    "audit_chapter",
    "review_chapter",
    "status",
    "cost_report",
    "estimate",
    "rebuild_index_api",
    "index_status_api",
]


def create_project(
    project_dir: str,
    seed_text: Optional[str] = None,
    *,
    genre: str = "悬疑",
    chapters: int = 3,
    words_per_chapter: int = 1200,
    provider: str = "mock",
    force: bool = False,
    demo: bool = False,
    bootstrap: bool = True,
) -> Dict[str, Any]:
    return _create_project(
        project_dir,
        seed_text if seed_text is not None else DEFAULT_SEED,
        genre=genre,
        chapters=chapters,
        words_per_chapter=words_per_chapter,
        provider=provider,
        force=force,
        demo=demo,
        bootstrap=bootstrap,
    )


def _apply_provider_override(roles: Dict[str, Any], provider: Optional[str]) -> Dict[str, Any]:
    if not provider:
        return roles
    key = provider.strip().lower()
    if key in ("mock", "offline"):
        return mock_roles("mock-writer")
    filtered = {"schema_version": roles.get("schema_version", 1), "roles": {}}
    for name, role_cfg in (roles.get("roles") or {}).items():
        bindings = role_cfg.get("bindings") or []
        if key == "local":
            chosen = [b for b in bindings if b.get("local")]
        elif key == "cloud":
            chosen = [b for b in bindings if not b.get("local")]
        else:
            chosen = [b for b in bindings if key in (str(b.get("name") or "").lower(),
                                                    str(b.get("provider") or "").lower(),
                                                    str(b.get("model") or "").lower())]
        filtered["roles"][name] = {"bindings": chosen or bindings}
    return filtered


def build_router(
    store: ProjectStore,
    *,
    provider: Optional[str] = None,
    journal: Optional[Journal] = None,
    on_event: Optional[Callable[[Dict[str, Any]], None]] = None,
    roles_config: Optional[Dict[str, Any]] = None,
) -> tuple:
    """构造路由器 + 本章切本地的锁（锁会把状态写回 chapter state）。

    `roles_config` 供桌面端把用户配置的角色链接入引擎；None 时读项目内配置。
    """
    roles = roles_config or store.roles_config() or default_roles()
    roles = _apply_provider_override(roles, provider)

    def persist(chapter: int, role: str) -> None:
        state = store.chapter_state(chapter)
        state["policy_local"] = True
        state["policy_local_reason"] = {"role": role, "at": now_iso()}
        store.save_chapter_state(chapter, state)

    lock = ChapterPolicyLock(persist=persist)
    router = RoleRouter(
        roles,
        journal=journal,
        policy_lock=lock,
        on_event=on_event,
        providers={"mock": MockProvider("mock")} if provider in ("mock", "offline") else None,
    )
    return router, lock


def _parse_chapters(spec: Any, store: ProjectStore) -> List[int]:
    if spec is None or spec == "":
        plans = sorted(store.chapter_plans())
        return plans or [1]
    if isinstance(spec, range):
        return list(spec)
    if isinstance(spec, int):
        return [spec]
    if isinstance(spec, (list, tuple)):
        return [int(x) for x in spec]
    text = str(spec).strip()
    chapters: List[int] = []
    for part in text.split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            start, _, end = part.partition("-")
            chapters.extend(range(int(start), int(end) + 1))
        else:
            chapters.append(int(part))
    return chapters


def run(
    project_dir: str,
    *,
    chapters: Any = None,
    resume: bool = True,
    provider: Optional[str] = None,
    stop_after: Optional[str] = None,
    guidance: str = "",
    on_event: Optional[Callable[[Dict[str, Any]], None]] = None,
    seed_text: Optional[str] = None,
    roles: Optional[Dict[str, Any]] = None,
    retrieval: Optional[Dict[str, Any]] = None,
    continue_on_failure: bool = False,
    on_chapter: Optional[Callable[[ChapterResult], None]] = None,
) -> RunReport:
    """按章跑闭环。

    continue_on_failure=True（自检使用）时，单章失败或需要人工确认不会终止整轮，
    失败的章节以 status=failed 记入报告，便于一次跑完全部章节。
    on_chapter 在每章跑完后立即回调（自检用它逐章复制已提交正文）。
    """
    store = ProjectStore(project_dir)
    if not store.exists():
        create_project(store.root, seed_text or DEFAULT_SEED, provider=provider or "mock")
    store.ensure_layout()
    journal = Journal(store)
    router, lock = build_router(store, provider=provider, journal=journal,
                                on_event=on_event, roles_config=roles)
    runner = ChapterRunner(store, router, journal, policy_lock=lock, retrieval=retrieval)

    targets = _parse_chapters(chapters, store)
    report = RunReport(project_dir=store.root)
    import time

    started = time.monotonic()
    for chapter in targets:
        try:
            result = runner.run(chapter, resume=resume, stop_after=stop_after, guidance=guidance)
        except AinovelError as error:
            report.stopped_reason = f"chapter {chapter}: {type(error).__name__}: {error}"
            if on_event:
                on_event({"type": "chapter_failed", "chapter": chapter, "error": error.to_dict()})
            report.chapters.append(ChapterResult(chapter=chapter, status="failed", committed=False,
                                                message=f"{type(error).__name__}: {error}",
                                                degraded=[f"chapter_failed:{type(error).__name__}"]))
            if continue_on_failure:
                continue
            break
        report.chapters.append(result)
        report.cost_usd += result.cost_usd
        if on_chapter:
            try:
                on_chapter(result)
            except Exception:  # 回调失败不影响主流程
                pass
        if result.status in ("needs_review", "degraded"):
            report.stopped_reason = f"chapter {chapter}: {result.status}"
            if continue_on_failure:
                continue
            break
    report.elapsed_ms = int((time.monotonic() - started) * 1000)
    journal.append("run_finished", chapters=targets, cost_usd=round(report.cost_usd, 8),
                   stopped_reason=report.stopped_reason, elapsed_ms=report.elapsed_ms)
    return report


def run_stage(project_dir: str, stage: str, *, chapters: int = 3, words_per_chapter: int = 1200,
              genre: str = "悬疑", force: bool = False,
              provider: Optional[str] = None, use_llm: bool = True,
              roles: Optional[Dict[str, Any]] = None,
              demo: Optional[bool] = None,
              table_chunk_size: int = 0) -> Dict[str, Any]:
    """单阶段重跑。use_llm=False 时只走确定性模板（离线/无密钥）。

    table_chunk_size>0 时覆盖章表单批章数（v0.7.3 分批生成）。
    """
    store = ProjectStore(project_dir)
    if not store.exists():
        raise ProjectError(f"项目不存在：{store.root}")
    router = None
    if use_llm:
        effective = provider
        if effective is None and roles is None and store.load().get("provider") == "mock":
            effective = "mock"
        journal = Journal(store)
        router, _lock = build_router(store, provider=effective, journal=journal,
                                     roles_config=roles)
    return _run_stage(store, stage, chapters=chapters, words_per_chapter=words_per_chapter,
                      genre=genre, force=force, router=router, demo=demo,
                      table_chunk_size=table_chunk_size)


def build_context(project_dir: str, chapter: int, *, budget: Optional[int] = None,
                  retrieval: Optional[Dict[str, Any]] = None) -> ContextPack:
    store = ProjectStore(project_dir)
    plan = store.chapter_plan(chapter)
    budget_obj = Budget.from_settings(store.settings())
    if budget:
        budget_obj.window = int(budget)
    from .context.assembler import build_context as _build
    from .engine.indexer import build_query
    from .retrieval import ensure_index, search

    projection = bible.project_state(store.root, max(0, chapter - 1))
    ensure_index(store, cfg_override=retrieval)
    retrieved = search(store, build_query(plan, projection), chapter=chapter,
                       cfg_override=retrieval)
    return _build(store, chapter, budget=budget_obj, plan=plan, retrieval=retrieved.hits)


def audit_chapter(project_dir: str, chapter: int) -> AuditReport:
    store = ProjectStore(project_dir)
    text = read_text(store.paths.draft_md(chapter)).strip() or read_text(store.paths.final_md(chapter)).strip()
    if not text:
        raise ProjectError(f"第 {chapter} 章还没有草稿或终稿，无法审校")
    journal = Journal(store)
    router, lock = build_router(store, journal=journal)
    runner = ChapterRunner(store, router, journal, policy_lock=lock)
    plan_row = store.chapter_plan(chapter)
    prev_plan = store.chapter_plans().get(chapter - 1)
    degraded: List[str] = []
    report = runner._detect(chapter, text, plan_row, prev_plan, degraded, with_llm=False)  # noqa: SLF001
    return report


def review_chapter(project_dir: str, chapter: int, *, roles: Optional[Dict[str, Any]] = None,
                   text: Optional[str] = None) -> Dict[str, Any]:
    """只调用 reviewer 角色做 LLM 评审（体检中心用），不跑规则层。"""
    store = ProjectStore(project_dir)
    body = text if text is not None else (
        read_text(store.paths.final_md(chapter)).strip()
        or read_text(store.paths.draft_md(chapter)).strip()
    )
    if not (body or "").strip():
        return {"chapter": chapter, "issues": [], "degraded": ["no_text"], "available": False}
    journal = Journal(store)
    router, lock = build_router(store, journal=journal, roles_config=roles)
    runner = ChapterRunner(store, router, journal, policy_lock=lock)
    issues, degraded = runner.review_llm(chapter, body)
    return {
        "chapter": chapter,
        "issues": [issue.to_dict() for issue in issues],
        "degraded": list(degraded),
        "available": not degraded,
    }


def status(project_dir: str) -> Dict[str, Any]:
    store = ProjectStore(project_dir)
    project = store.load()
    progress = (project.get("progress") or {}).get("chapters") or {}
    stats = project.get("stats") or {}
    plans = store.chapter_plans()
    chapters = []
    for chapter in sorted(plans):
        entry = progress.get(str(chapter)) or {}
        chapters.append(
            {
                "chapter": chapter,
                "title": plans[chapter].get("title"),
                "status": entry.get("status") or (
                    "committed" if os.path.exists(store.paths.final_md(chapter)) else "pending"
                ),
                "words": entry.get("words") or 0,
            }
        )
    return {
        "project_dir": store.root,
        "engine_mode": project.get("engine_mode"),
        "provider": project.get("provider"),
        "chapters": chapters,
        "stats": stats,
        "last_committed_chapter": (project.get("progress") or {}).get("last_committed_chapter") or 0,
    }


def cost_report(project_dir: str) -> Dict[str, Any]:
    store = ProjectStore(project_dir)
    return Journal(store).cost_summary()


def estimate(project_dir: str, chapters: Any) -> Dict[str, Any]:
    store = ProjectStore(project_dir)
    targets = _parse_chapters(chapters, store)
    summary = Journal(store).cost_summary()
    calls = max(1, int(summary.get("calls") or 0))
    avg_prompt = int((summary.get("prompt_tokens") or 0) / calls) if summary.get("calls") else 8000
    avg_completion = int((summary.get("completion_tokens") or 0) / calls) if summary.get("calls") else 2000
    roles = store.roles_config() or default_roles()
    from .domain import ModelBinding

    bindings = [ModelBinding.from_dict(b) for b in ((roles.get("roles") or {}).get("writer") or {}).get("bindings", [])]
    result = estimate_batch_cost(
        chapters=len(targets),
        avg_prompt_tokens=avg_prompt,
        avg_completion_tokens=avg_completion,
        bindings=bindings,
    )
    result["chapters_range"] = targets
    result["basis"] = "events_average" if summary.get("calls") else "default_assumption"
    return result


def rebuild_index_api(project_dir: str) -> Dict[str, Any]:
    from .retrieval import rebuild

    return rebuild(ProjectStore(project_dir), reason="api_rebuild")


def index_status_api(project_dir: str) -> Dict[str, Any]:
    from .retrieval import index_status

    return index_status(ProjectStore(project_dir))
