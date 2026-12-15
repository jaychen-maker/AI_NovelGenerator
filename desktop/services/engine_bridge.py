# desktop/services/engine_bridge.py
# -*- coding: utf-8 -*-
"""进程内调用 ainovel 引擎：读项目快照、章节正文、审校问题；后台线程跑生成。

约束：
- 不复制生成/账本/检索逻辑，只调用 `ainovel.api` 与 `ainovel.store` 的公开入口；
- 批量重跑上限 3 章是界面策略（长任务保护），在 `batch_allowed` 里集中判断；
- 写作台编辑只写 `drafts/NNNN.draft.md` 并记一条版本；终稿仍由引擎 commit 写 chapters/；
- 流式生成走 OpenAI 兼容 SSE / Ollama JSONL，停止后把已写内容存为
  `drafts/NNNN.partial.md`，绝不覆盖草稿与终稿；mock 模式保留。
"""

from __future__ import annotations

import os
from typing import Any, Dict, Iterable, List, Optional, Tuple

from PySide6.QtCore import QThread, Signal

from ainovel import api
from ainovel.domain import LLMRequest
from ainovel.errors import LLMError
from ainovel.llm import probe
from ainovel.llm.cost import compute_cost
from ainovel.llm.providers import build_provider
from ainovel.llm.roles import default_style_profile
from ainovel.llm.router import RoleRouter
from ainovel.prompts import templates
from ainovel.quality import rules as rule_checks
from ainovel.quality import style as style_checks
from ainovel.quality.merge import SEVERITY_ORDER, merge_issues
from ainovel.store import bible, versions
from ainovel.store.journal import Journal
from ainovel.store.project import ProjectStore
from ainovel.util import atomic_write_text, count_cjk_words, read_json, read_text

BATCH_LIMIT = 3


# --------------------------------------------------------------------------- 同步查询


def batch_allowed(chapters: Iterable[Any], limit: int = BATCH_LIMIT) -> Tuple[bool, str]:
    """批量重跑的统一保护：去重、非空、不超过上限。"""
    try:
        unique = list(dict.fromkeys(int(chapter) for chapter in chapters))
    except (TypeError, ValueError):
        return False, "章号必须是整数"
    if not unique:
        return False, "先选择至少一章"
    if len(unique) > int(limit):
        return False, f"批量重跑最多 {limit} 章（当前选了 {len(unique)} 章）"
    return True, ""


def default_provider(project_dir: str) -> Optional[str]:
    try:
        return ProjectStore(project_dir).load().get("provider") or None
    except Exception:
        return None


def project_snapshot(project_dir: str) -> Dict[str, Any]:
    """项目总览 + 章表行数据（含 state 里的真实状态，如 needs_review）。"""
    status = api.status(project_dir)
    store = ProjectStore(project_dir)
    plans = store.chapter_plans()
    rows: List[Dict[str, Any]] = []
    for item in status.get("chapters") or []:
        chapter = int(item.get("chapter") or 0)
        state = store.chapter_state(chapter)
        rows.append({
            "chapter": chapter,
            "title": item.get("title") or (plans.get(chapter) or {}).get("title") or "",
            "status": state.get("status") or item.get("status") or "pending",
            "words": int(item.get("words") or state.get("words") or 0),
            "target": int((plans.get(chapter) or {}).get("word_target") or 0),
            "policy_local": bool(state.get("policy_local")),
        })
    return {
        "project_dir": status.get("project_dir"),
        "provider": status.get("provider"),
        "chapters": rows,
        "stats": status.get("stats") or {},
        "last_committed_chapter": status.get("last_committed_chapter") or 0,
        "total": len(rows),
        "committed": sum(1 for row in rows if row["status"] == "committed"),
    }


def chapter_text(project_dir: str, chapter: int) -> Dict[str, Any]:
    """优先终稿，其次草稿，最后流式占位残留。"""
    store = ProjectStore(project_dir)
    final = read_text(store.paths.final_md(chapter)).strip()
    draft = read_text(store.paths.draft_md(chapter)).strip()
    partial = read_text(os.path.join(store.paths.drafts_dir, f"{chapter:04d}.partial.md")).strip()
    if final:
        return {"text": final, "source": "final", "words": count_cjk_words(final)}
    if draft:
        return {"text": draft, "source": "draft", "words": count_cjk_words(draft)}
    if partial:
        return {"text": partial, "source": "partial", "words": count_cjk_words(partial)}
    return {"text": "", "source": "", "words": 0}


def chapter_issues(project_dir: str, chapter: int) -> Tuple[List[Dict[str, Any]], str]:
    try:
        report = api.audit_chapter(project_dir, chapter)
    except Exception as error:  # 还没有正文时不是错误，只是无问题可查
        return [], f"{type(error).__name__}: {error}"
    return [issue.to_dict() for issue in report.issues], ""


def plan_for(project_dir: str, chapter: int) -> Dict[str, Any]:
    return ProjectStore(project_dir).chapter_plan(chapter)


# --------------------------------------------------------------------------- 体检 / 前情


def health_report(project_dir: str, ignored: Optional[Iterable[str]] = None, *,
                  roles: Optional[Dict[str, Any]] = None,
                  reviewer: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """全书规则 + 文风体检，可选合并 reviewer LLM 评审。

    - 规则与文风永远跑，不依赖模型；
    - 传了 `roles`（引擎角色链）与 `reviewer`（设置里的校验角色）时逐章调 LLM 评审；
    - 评审失败/降级只记录原因，界面仍展示规则结果。
    """
    store = ProjectStore(project_dir)
    plans = store.chapter_plans()
    profile = store.style_profile() or default_style_profile()
    ignored_keys = list(ignored or [])
    rule_items: List[Dict[str, Any]] = []
    texts: Dict[int, str] = {}
    for chapter in sorted(plans):
        text = read_text(store.paths.final_md(chapter)).strip() or \
            read_text(store.paths.draft_md(chapter)).strip()
        if not text:
            continue
        texts[chapter] = text
        projection = bible.project_state(store.root, max(0, chapter - 1))
        issues = rule_checks.check_rules(
            text=text, chapter=chapter, plan=plans[chapter],
            projection=projection, prev_plan=plans.get(chapter - 1),
        )
        for issue in style_checks.check_style(text, profile):
            issue.chapter = chapter
            issues.append(issue)
        for issue in issues:
            data = issue.to_dict()
            data["chapter"] = chapter
            rule_items.append(data)

    review = {
        "enabled": bool(roles and reviewer),
        "available": False,
        "chapters": 0,
        "issues": 0,
        "degraded": [],
        "model": "",
    }
    review_items: List[Dict[str, Any]] = []
    if review["enabled"]:
        role = dict(reviewer or {})
        review["model"] = f"{role.get('provider') or '?'}/{role.get('model') or ''}".rstrip("/")
        for chapter, text in texts.items():
            try:
                result = api.review_chapter(project_dir, chapter, roles=roles, text=text)
            except Exception as error:  # 评审不可用不能拖垮体检
                review["degraded"].append(f"第 {chapter} 章：{type(error).__name__}: {error}")
                continue
            review["chapters"] += 1
            for reason in result.get("degraded") or []:
                review["degraded"].append(f"第 {chapter} 章：{reason}")
            for issue in result.get("issues") or []:
                data = dict(issue)
                data["chapter"] = chapter
                data["kind"] = "reviewer"
                review_items.append(data)
        review["issues"] = len(review_items)
        review["available"] = bool(review["chapters"] and not review["degraded"])

    items = merge_issues(rule_items, review_items, ignored_keys=ignored_keys)
    by_severity = {key: 0 for key in SEVERITY_ORDER}
    for item in items:
        by_severity[item.get("severity", "minor")] = by_severity.get(item.get("severity", "minor"), 0) + 1
    return {
        "items": items,
        "scanned_chapters": len(texts),
        "ignored_count": sum(1 for item in items if item.get("ignored")),
        "by_severity": by_severity,
        "review": review,
    }


def recap_blocks(project_dir: str) -> Dict[str, Any]:
    """读取 L0–L3 摘要文件，供前情回顾页按层级浏览。"""
    store = ProjectStore(project_dir)
    levels: Dict[str, List[Dict[str, Any]]] = {"L0": [], "L1": [], "L2": [], "L3": []}

    def _add(level: str, path: str, label: str) -> None:
        doc = read_json(path, None)
        if not isinstance(doc, dict):
            return
        rng = doc.get("range") or []
        levels[level].append({
            "level": level,
            "label": label,
            "range": rng,
            "summary": doc.get("summary") or "",
            "events": doc.get("events") or [],
            "open_threads": doc.get("open_threads") or [],
            "stale": bool(doc.get("stale")),
            "stale_reason": doc.get("stale_reason") or "",
            "revision": doc.get("revision") or 1,
            "updated_at": doc.get("updated_at") or doc.get("created_at") or "",
            "path": path,
        })

    chapters_dir = store.paths.p("summaries", "chapters")
    if os.path.isdir(chapters_dir):
        for name in sorted(os.listdir(chapters_dir)):
            if name.endswith(".json"):
                chapter = int(name[:4]) if name[:4].isdigit() else 0
                _add("L0", os.path.join(chapters_dir, name), f"第 {chapter:03d} 章")
    for level, sub in (("L1", "blocks5"), ("L2", "blocks10")):
        directory = store.paths.p("summaries", sub)
        if not os.path.isdir(directory):
            continue
        for name in sorted(os.listdir(directory)):
            if not name.endswith(".json"):
                continue
            stem = name[:-5]
            label = f"第 {stem.replace('-', '–')} 章" if "-" in stem else stem
            _add(level, os.path.join(directory, name), label)
    volumes_dir = store.paths.p("summaries", "volumes")
    if os.path.isdir(volumes_dir):
        for name in sorted(os.listdir(volumes_dir)):
            if not name.endswith(".json"):
                continue
            doc = read_json(os.path.join(volumes_dir, name), {}) or {}
            title = ((doc.get("volume") or {}).get("title") or name[:-5])
            _add("L3", os.path.join(volumes_dir, name), str(title))

    for level in levels:
        levels[level].sort(key=lambda item: (
            int((item.get("range") or [0])[0] or 0), item.get("label") or ""
        ))
    return {"levels": levels, "counts": {level: len(items) for level, items in levels.items()}}


# --------------------------------------------------------------------------- 设置连通性


def test_connection(role: Dict[str, Any]) -> Tuple[bool, str]:
    """真实发一次最小对话请求；mock 等离线实现返回 False +「无需连接」。"""
    result = probe_chat(role)
    if result.get("skipped"):
        return False, str(result.get("message") or "Mock 模式无需连接")
    if result.get("ok"):
        return True, (
            f"HTTP {result.get('http_status')} · {result.get('model')} · "
            f"{result.get('latency_ms')} ms · 返回「{result.get('content')}」"
        )
    bits = [str(result.get("error_type") or "error")]
    if result.get("http_status"):
        bits.append(f"HTTP {result.get('http_status')}")
    bits.append(str(result.get("message") or ""))
    if result.get("hint"):
        bits.append(f"排查：{result.get('hint')}")
    return False, " · ".join(bit for bit in bits if bit)


def probe_chat(role: Dict[str, Any]) -> Dict[str, Any]:
    """按角色配置发一次最小对话请求（max_tokens=8，「只回复 ok」）。"""
    data = dict(role or {})
    return probe.probe_chat(
        base_url=str(data.get("base_url") or ""),
        model=str(data.get("model") or ""),
        api_key=str(data.get("api_key") or ""),
        api_key_env=str(data.get("api_key_env") or ""),
        provider=str(data.get("provider") or "mock"),
        timeout=float(data.get("timeout") or 30),
    )


def list_models(role: Dict[str, Any]) -> Dict[str, Any]:
    data = dict(role or {})
    return probe.list_models(
        base_url=str(data.get("base_url") or ""),
        api_key=str(data.get("api_key") or ""),
        api_key_env=str(data.get("api_key_env") or ""),
        provider=str(data.get("provider") or "mock"),
        timeout=8.0,
    )


def test_embedding(role: Dict[str, Any]) -> Dict[str, Any]:
    data = dict(role or {})
    return probe.probe_embedding(
        base_url=str(data.get("base_url") or ""),
        model=str(data.get("model") or ""),
        api_key=str(data.get("api_key") or ""),
        api_key_env=str(data.get("api_key_env") or ""),
        provider=str(data.get("provider") or "hash"),
        timeout=float(data.get("timeout") or 30),
    )



# --------------------------------------------------------------------------- 版本历史 / 写作台保存


def version_list(project_dir: str, chapter: int) -> List[Dict[str, Any]]:
    return versions.list_versions(project_dir, chapter)


def version_summary(project_dir: str, chapter: int) -> Dict[str, Any]:
    return versions.chapter_summary(project_dir, chapter)


def version_load(project_dir: str, chapter: int, version_id: str) -> Dict[str, Any]:
    return versions.load_version(project_dir, chapter, version_id)


def version_compare(project_dir: str, chapter: int, version_id: str, *,
                    against: str = "previous",
                    current_text: Optional[str] = None) -> Dict[str, Any]:
    """把某个版本与「上一版」或「当前正文」做段级比较。"""
    rows = versions.list_versions(project_dir, chapter)
    target = versions.load_version(project_dir, chapter, version_id)
    if not target:
        raise ValueError(f"版本不存在：{version_id}")
    target_label = f"{versions.KIND_LABELS.get(target.get('kind'), target.get('kind'))} {version_id}"
    if against == "current":
        old_text = target.get("text") or ""
        new_text = current_text if current_text is not None else \
            (chapter_text(project_dir, chapter).get("text") or "")
        old_label, new_label = target_label, "当前正文"
        old_summary = versions.summarize(target)
        new_summary = {"kind": "current", "chapter": chapter, "chars": len(new_text)}
    else:
        ids = [row["id"] for row in rows]
        index = ids.index(version_id) if version_id in ids else -1
        older_id = ids[index + 1] if 0 <= index < len(ids) - 1 else ""
        if not older_id:
            return {
                "chapter": chapter, "ops": [], "stats": versions.diff_stats([]),
                "old": {}, "new": versions.summarize(target),
                "old_label": "", "new_label": target_label,
            }
        older = versions.load_version(project_dir, chapter, older_id)
        old_text = older.get("text") or ""
        new_text = target.get("text") or ""
        old_label, new_label = f"版本 {older_id}", target_label
        old_summary = versions.summarize(older)
        new_summary = versions.summarize(target)
    ops = versions.diff_paragraphs(old_text, new_text)
    return {
        "chapter": chapter,
        "ops": ops,
        "stats": versions.diff_stats(ops),
        "old": old_summary,
        "new": new_summary,
        "old_label": old_label,
        "new_label": new_label,
    }


def version_restore(project_dir: str, chapter: int, version_id: str) -> Dict[str, Any]:
    """恢复成新分支：只新增版本记录，旧版本与正文文件都保留。"""
    row = versions.restore_as_branch(project_dir, chapter, version_id)
    return versions.summarize(row)


def save_partial(project_dir: str, chapter: int, text: str) -> str:
    """停止流式后保留已写内容；不覆盖草稿与终稿。"""
    cleaned = (text or "").strip()
    if not cleaned:
        return ""
    atomic_write_text(os.path.join(project_dir, "drafts", f"{int(chapter):04d}.partial.md"),
                      cleaned + "\n")
    return f"drafts/{int(chapter):04d}.partial.md"


def save_draft(project_dir: str, chapter: int, text: str, *, kind: str = "draft",
               note: str = "") -> Dict[str, Any]:
    """写作台保存段落编辑：写 drafts/NNNN.draft.md 并记一条版本。"""
    store = ProjectStore(project_dir)
    cleaned = (text or "").strip()
    if not cleaned:
        raise ValueError("正文为空，未保存")
    atomic_write_text(store.paths.draft_md(chapter), cleaned + "\n")
    row = versions.record_version(store, chapter, cleaned, kind,
                                  note=note or "写作台保存", source="desktop")
    return {
        "path": f"drafts/{int(chapter):04d}.draft.md",
        "words": count_cjk_words(cleaned),
        "version": versions.summarize(row),
    }


# --------------------------------------------------------------------------- 流式占位


class MockStreamWorker(QThread):
    """假流式：按节拍吐段落，用于验证「生成中 / 停止保留」交互。

    不调用任何模型；文本由章表字段拼成，明确标记为占位草稿。
    """

    chunk = Signal(str)
    finished_text = Signal(str, bool)  # (全文, 是否被用户停止)

    def __init__(self, plan: Dict[str, Any], *, delay_ms: int = 45, parent=None) -> None:
        super().__init__(parent)
        self.plan = dict(plan or {})
        self.delay_ms = int(delay_ms)
        self._stop = False

    def request_stop(self) -> None:
        self._stop = True

    @staticmethod
    def build_paragraphs(plan: Dict[str, Any]) -> List[str]:
        title = str(plan.get("title") or "未命名")
        goal = str(plan.get("goal") or "推进本章主线")
        conflict = str(plan.get("conflict") or "与对手周旋")
        turn = str(plan.get("turn") or "线索指向意料之外的人")
        hook = str(plan.get("hook") or "门外多了一双湿鞋")
        location = str(plan.get("location") or "旧城")
        cast = "、".join(str(name) for name in (plan.get("characters_involved") or [])) or "主角"
        return [
            f"【占位草稿·第{plan.get('chapter') or ''}章 {title}】",
            f"{location}的檐水还在滴。{cast}站在门边，谁都没有先开口。",
            f"这一章的推进目标是：{goal}。眼前的麻烦是：{conflict}。",
            f"灯芯爆了一下。桌上摊着账册，页脚被风掀起又落下。",
            f"{cast}把关键物件收进袖口，指腹在封口上蹭了一下，然后停住。",
            f"转折：{turn}。屋里安静下来，只剩两个人的呼吸。",
            f"章末钩子：{hook}。",
            "（以上为 v0.3 流式占位文本，不调用真实模型；接主笔模型后替换为真实草稿。）",
        ]

    def run(self) -> None:  # QThread 入口
        parts: List[str] = []
        for paragraph in self.build_paragraphs(self.plan):
            if self._stop:
                break
            piece = paragraph + "\n\n"
            parts.append(piece)
            self.chunk.emit(piece)
            if self.delay_ms:
                self.msleep(self.delay_ms)
        self.finished_text.emit("".join(parts), self._stop)


# --------------------------------------------------------------------------- 真实流式


def build_stream_request(project_dir: str, chapter: int) -> LLMRequest:
    """按当前章表、上下文与已有计划拼出主笔写作请求（不调用模型）。"""
    store = ProjectStore(project_dir)
    plan_row = store.chapter_plan(chapter)
    word_target = int(plan_row.get("word_target") or store.settings().get("word_target") or 1500)
    pack = api.build_context(project_dir, chapter)
    plan = read_json(store.paths.plan_json(chapter), {}) or {}
    beats = plan.get("beats") or []
    if beats:
        beat_block = "【本章节拍】\n" + "\n".join(
            f"{idx}. " + (
                "；".join(str(beat.get(key)) for key in ("goal", "action", "turn") if beat.get(key))
                if isinstance(beat, dict) else str(beat)
            )
            for idx, beat in enumerate(beats, 1)
        )
    else:
        goal = plan_row.get("goal") or plan_row.get("title") or "推进本章主线"
        beat_block = f"【本章节拍】\n1. {goal}"
    user = templates.draft_prompt(pack.render() + "\n\n" + beat_block, chapter, word_target)
    return LLMRequest(role="writer", task="draft", system=templates.SYSTEM_WRITER,
                      user=user, chapter=chapter)


class RealStreamWorker(QThread):
    """真实流式生成：OpenAI 兼容 SSE 或 Ollama JSONL，逐段追加，可中途停止。

    `roles` 是 `user_config.engine_roles_config()` 的结果；`providers` 只给测试注入
    假 provider 用，正常路径留空即可。
    """

    chunk = Signal(str)
    finished_text = Signal(str, bool)  # 唯一成功终态：(全文, 是否被停止)
    failed = Signal(str, str)          # 唯一失败终态：(错误信息, 已写内容)
    stats = Signal(dict)

    def __init__(self, project_dir: str, chapter: int, *, roles: Optional[Dict[str, Any]] = None,
                 providers: Optional[Dict[str, Any]] = None, parent=None) -> None:
        super().__init__(parent)
        self.project_dir = project_dir
        self.chapter = int(chapter)
        self.roles = roles or {}
        self.providers = dict(providers or {})
        self._stop = False
        self._parts: List[str] = []

    def request_stop(self) -> None:
        self._stop = True

    def _on_chunk(self, piece: str) -> None:
        if not piece:
            return
        self._parts.append(piece)
        self.chunk.emit(piece)

    def run(self) -> None:  # QThread 入口
        # 单终态：成功/停止走 finished_text，异常走 failed，二者互斥且只发一次
        try:
            request = build_stream_request(self.project_dir, self.chapter)
            router = RoleRouter(self.roles, providers=self.providers)
            bindings = router.bindings_for("writer")
            if not bindings:
                raise LLMError("写作台没有可用的主笔模型绑定", kind="provider")
            binding = bindings[0]
            provider = build_provider(binding, registry=self.providers)
            stream = getattr(provider, "stream_complete", None)
            if callable(stream):
                response = stream(binding, request, on_chunk=self._on_chunk,
                                  should_stop=lambda: self._stop)
                stopped = self._stop or str(getattr(response, "finish_reason", "")) == "stopped"
            else:  # 没有流式实现的 provider 退化为一次性返回
                response = provider.complete(binding, request)
                self._on_chunk(response.text)
                stopped = self._stop
            cost = compute_cost(binding, getattr(response, "prompt_tokens", 0),
                                getattr(response, "completion_tokens", 0))
            payload = {
                "chapter": self.chapter,
                "binding": binding.name,
                "model": binding.model,
                "prompt_tokens": int(getattr(response, "prompt_tokens", 0) or 0),
                "completion_tokens": int(getattr(response, "completion_tokens", 0) or 0),
                "latency_ms": int(getattr(response, "latency_ms", 0) or 0),
                "cost_usd": round(cost, 8),
                "stopped": stopped,
            }
            self.stats.emit(payload)
            try:
                Journal(ProjectStore(self.project_dir)).append("stream_finished", **payload)
            except Exception:  # 日志写失败不影响正文保留
                pass
        except Exception as error:
            self.failed.emit(f"{type(error).__name__}: {error}", "".join(self._parts))
            return
        self.finished_text.emit("".join(self._parts), stopped)


# --------------------------------------------------------------------------- 批量重跑


class RunChaptersWorker(QThread):
    """逐章调用 api.run，单章失败不拖垮其余章；供「失败单章重试」使用。"""

    chapter_started = Signal(int)
    chapter_done = Signal(int, bool, str)
    finished_all = Signal(dict)

    def __init__(self, project_dir: str, chapters: List[int], *,
                 provider: Optional[str] = None,
                 roles: Optional[Dict[str, Any]] = None,
                 retrieval: Optional[Dict[str, Any]] = None,
                 parent=None) -> None:
        super().__init__(parent)
        self.project_dir = project_dir
        self.chapters = [int(chapter) for chapter in chapters]
        self.provider = provider
        self.roles = roles
        self.retrieval = retrieval
        self._cancel = False

    def cancel(self) -> None:
        self._cancel = True

    def run(self) -> None:
        failed: List[int] = []
        committed = 0
        for chapter in self.chapters:
            if self._cancel:
                failed.extend(self.chapters[self.chapters.index(chapter):])
                break
            self.chapter_started.emit(chapter)
            ok = False
            message = ""
            try:
                provider = self.provider
                if provider is None and self.roles is None:
                    provider = default_provider(self.project_dir)
                report = api.run(self.project_dir, chapters=[chapter],
                                 provider=provider, resume=True, roles=self.roles,
                                 retrieval=self.retrieval)
                result = report.chapters[-1] if report.chapters else None
                ok = bool(result and result.committed and not report.stopped_reason)
                message = (result.message if result else "") or report.stopped_reason or ""
                degraded = list(getattr(result, "degraded", None) or [])
                if degraded:
                    note = "；降级：" + "、".join(degraded[:4])
                    message = (message + note) if message else note.lstrip("；")
            except Exception as error:  # 单章异常只影响本章
                message = f"{type(error).__name__}: {error}"
            if ok:
                committed += 1
            else:
                failed.append(chapter)
            self.chapter_done.emit(chapter, ok, message)
        self.finished_all.emit({
            "failed": failed,
            "committed": committed,
            "total": len(self.chapters),
        })


# --------------------------------------------------------------------------- 一键自检


class SelfTestWorker(QThread):
    """用当前保存的配置跑一次自检（3 章），完成后打包 zip。"""

    progress = Signal(str)
    done = Signal(dict)

    def __init__(self, project_dir: str, out_dir: str, *, writer: Dict[str, Any],
                 embedding: Optional[Dict[str, Any]] = None, chapters: int = 3,
                 parent=None) -> None:
        super().__init__(parent)
        self.project_dir = project_dir
        self.out_dir = out_dir
        self.writer = dict(writer or {})
        self.embedding = dict(embedding or {})
        self.chapters = int(chapters)

    def _embed_config(self) -> Optional[Dict[str, Any]]:
        provider = str(self.embedding.get("provider") or "")
        if provider in ("", "hash", "mock", "none", "hybrid"):
            return None
        if not str(self.embedding.get("model") or "").strip():
            return None
        return {
            "provider": provider,
            "base_url": str(self.embedding.get("base_url") or ""),
            "model": str(self.embedding.get("model") or ""),
            "api_key": str(self.embedding.get("api_key") or ""),
            "api_key_env": str(self.embedding.get("api_key_env") or ""),
        }

    def run(self) -> None:  # QThread 入口
        from ainovel.selftest import run_selftest, zip_report

        writer = self.writer
        try:
            result = run_selftest(
                self.project_dir,
                base_url=str(writer.get("base_url") or ""),
                model=str(writer.get("model") or ""),
                api_key=str(writer.get("api_key") or ""),
                api_key_env=str(writer.get("api_key_env") or ""),
                provider=str(writer.get("provider") or ""),
                chapters=self.chapters,
                out_dir=self.out_dir,
                timeout=float(writer.get("timeout") or 180),
                embed=self._embed_config(),
                on_event=self.progress.emit,
            )
        except Exception as error:  # 自检本身失败也要留下可展示的结论
            result = {
                "ok": False,
                "out_dir": self.out_dir,
                "failure": {"category": "pipeline",
                            "message": f"{type(error).__name__}: {error}",
                            "hint": "自检入口就失败了：先确认项目目录可写、依赖完整"},
                "paths": {},
                "totals": {},
            }
        try:
            result["zip_path"] = zip_report(self.out_dir)
        except Exception as error:
            result["zip_path"] = ""
            result.setdefault("zip_error", f"{type(error).__name__}: {error}")
        self.done.emit(result)
