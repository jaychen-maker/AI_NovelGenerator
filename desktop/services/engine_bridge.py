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
from typing import Any, Dict, Iterable, List, Optional, Tuple

from PySide6.QtCore import QThread, Signal

from ainovel import api
from ainovel.store.project import ProjectStore
from ainovel.util import atomic_write_text, count_cjk_words, read_text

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
                 provider: Optional[str] = None, parent=None) -> None:
        super().__init__(parent)
        self.project_dir = project_dir
        self.chapters = [int(chapter) for chapter in chapters]
        self.provider = provider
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
                report = api.run(self.project_dir, chapters=[chapter],
                                 provider=self.provider or default_provider(self.project_dir),
                                 resume=True)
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
