# desktop/services/engine_bridge.py
# -*- coding: utf-8 -*-
"""进程内调用 ainovel 引擎：读项目快照、章节正文、审校问题；后台线程跑生成。

约束：
- 不复制生成/账本/检索逻辑，只调用 `ainovel.api` 与 `ainovel.store` 的公开入口；
- 批量重跑上限 3 章是界面策略（长任务保护），在 `batch_allowed` 里集中判断；
- 流式生成这一轮是 mock 占位，不发真实模型请求，停止后把已写内容存为
  `drafts/NNNN.partial.md`，绝不覆盖草稿与终稿。
"""

from __future__ import annotations

import os
import urllib.error
import urllib.request
from typing import Any, Dict, Iterable, List, Optional, Tuple

from PySide6.QtCore import QThread, Signal

from ainovel import api
from ainovel.llm.roles import default_style_profile
from ainovel.quality import rules as rule_checks
from ainovel.quality import style as style_checks
from ainovel.store import bible
from ainovel.store.project import ProjectStore
from ainovel.util import atomic_write_text, count_cjk_words, read_json, read_text, sha1_of

BATCH_LIMIT = 3
SEVERITY_ORDER = {"blocker": 0, "major": 1, "minor": 2}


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


def _issue_key(chapter: int, issue: Dict[str, Any]) -> str:
    return sha1_of(chapter, issue.get("code"), issue.get("paragraph"),
                   (issue.get("message") or "")[:60])[:16]


def health_report(project_dir: str, ignored: Optional[Iterable[str]] = None) -> Dict[str, Any]:
    """全书规则 + 文风体检；不调用模型，按严重度排序并带段落定位。"""
    store = ProjectStore(project_dir)
    plans = store.chapter_plans()
    profile = store.style_profile() or default_style_profile()
    ignored_keys = set(ignored or [])
    items: List[Dict[str, Any]] = []
    scanned = 0
    for chapter in sorted(plans):
        text = read_text(store.paths.final_md(chapter)).strip() or \
            read_text(store.paths.draft_md(chapter)).strip()
        if not text:
            continue
        scanned += 1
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
            data["key"] = _issue_key(chapter, data)
            data["ignored"] = data["key"] in ignored_keys
            items.append(data)

    items.sort(key=lambda item: (
        SEVERITY_ORDER.get(item.get("severity"), 3),
        int(item.get("chapter") or 0),
        item.get("paragraph") if item.get("paragraph") is not None else 9999,
    ))
    by_severity = {key: 0 for key in SEVERITY_ORDER}
    for item in items:
        by_severity[item.get("severity", "minor")] = by_severity.get(item.get("severity", "minor"), 0) + 1
    return {
        "items": items,
        "scanned_chapters": scanned,
        "ignored_count": sum(1 for item in items if item.get("ignored")),
        "by_severity": by_severity,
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
    """测试 OpenAI 兼容服务的 /models；mock/hash/none 等本地实现直接通过。"""
    provider = str((role or {}).get("provider") or "mock")
    if provider in ("mock", "hash", "none", "hybrid", "repo"):
        return True, f"{provider} 为本地实现，无需联网"
    base_url = str((role or {}).get("base_url") or "").strip()
    if not base_url:
        return False, "缺少 base_url"
    if provider == "ollama" and "/v1" not in base_url.rstrip("/"):
        url = base_url.rstrip("/") + "/api/tags"
    else:
        url = base_url.rstrip("/") + "/models"
    headers = {"Accept": "application/json"}
    api_key = str((role or {}).get("api_key") or "").strip()
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    request = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=4) as response:
            body = response.read(300).decode("utf-8", errors="replace")
            return True, f"HTTP {response.status} · {url} · {body[:120]}"
    except urllib.error.HTTPError as error:
        body = error.read(200).decode("utf-8", errors="replace")
        return False, f"HTTP {error.code} · {url} · {body[:120]}"
    except Exception as error:
        return False, f"{type(error).__name__}: {error}（{url}）"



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
