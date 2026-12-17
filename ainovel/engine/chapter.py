# ainovel/engine/chapter.py
# -*- coding: utf-8 -*-
"""单章闭环：context → plan → draft → rule_check → audit → revise → commit。

关键约束：
- 草稿 drafts/NNNN.draft.md 与终稿 chapters/NNNN.md 分离，只有 commit 成功才写终稿；
- 每一步落盘 state（输入哈希 + 产物），同一输入复用产物，支持章级断点续跑；
- 修订只改问题段落（span），改完重跑规则与文风检查，最多 2 轮；
- commit 是小型 saga：终稿 → 抽取增量 → 账本 → 摘要 → 索引 → 进度，任一步失败不留半成品；
- 重复 commit 不覆盖账本：delta 内容相同视为幂等，不同则写 conflicts/ 并保留旧账本。
"""

from __future__ import annotations

import json
import os
import re
import time
from typing import Any, Dict, List, Optional, Tuple

from ..context.assembler import build_context
from ..domain import AuditReport, ChapterResult, ContextPack, Issue, LLMRequest
from ..errors import (
    BibleDegradedError,
    InvalidJSONError,
    LLMError,
    PolicyBlockedError,
    ProjectError,
)
from ..llm.budget import Budget
from ..llm.router import ChapterPolicyLock, RoleRouter
from ..prompts import templates
from ..quality import rules as rule_checks
from ..quality import style as style_checks
from ..quality.detector import detection_issues
from ..quality.loop import StyleLoop
from ..quality.reviser import (
    apply_revisions,
    dedupe_paragraphs,
    dedupe_with_report,
    duplicate_groups,
    duplicate_ratio,
    issues_for_revision,
    max_similarity,
    near_duplicate,
    quotes_balanced,
    revision_blocks,
)
from ..retrieval import ensure_index as ensure_retrieval_index
from ..retrieval import index_chapter as index_chapter_vectors
from ..retrieval import index_status as retrieval_index_status
from ..retrieval import search as retrieval_search
from ..store import bible, summaries, versions
from ..store.journal import Journal
from ..store.project import ProjectStore
from ..util import (
    atomic_write_json,
    atomic_write_text,
    count_cjk_words,
    ensure_dir,
    first_json_object,
    now_iso,
    read_json,
    read_text,
    sha1_of,
    strip_markdown_headings,
)
from .extract import DeltaExtractor
from .indexer import build_query, update_index

PROMPT_VERSION = "ainovel-v0.7.2"
# v0.7.6：规则集版本。新增/调整规则时改这里，旧的 audit/revise 缓存自动失效
RULE_SET_VERSION = "rules-v0.7.6"
# v0.7.2：只有这些硬规则能阻断提交；审校/文风类一律只记 needs_review
HARD_GATE_CODES = {"rule.dead_character", "rule.item_unavailable",
                   "rule.location_teleport", "rule.time_regression"}


def _sig_text(value: Any) -> str:
    return "" if value is None else str(value)


def _sig_int(value: Any) -> int:
    if value is None or isinstance(value, bool):
        return -1
    try:
        return int(value)
    except (TypeError, ValueError):
        return -1


def _issue_signature(item: Any) -> Tuple[str, int, str, str]:
    """v0.7.9：问题签名归一化（code/paragraph/severity/message），保证同类型、可重复排序。

    审计里同一 code 可能既有段号 2 也有段号 None；签名直接排序会拿 None 和 int 比较，
    在 7B 定稿时抛 TypeError。列表与 Issue 对象都要能转成可比较的定长元组。
    """
    if isinstance(item, dict):
        code, paragraph = item.get("code"), item.get("paragraph")
        severity, message = item.get("severity"), item.get("message")
    else:
        code, paragraph = getattr(item, "code", None), getattr(item, "paragraph", None)
        severity, message = getattr(item, "severity", None), getattr(item, "message", None)
    return (_sig_text(code), _sig_int(paragraph), _sig_text(severity), _sig_text(message))


class ChapterRunner:
    def __init__(
        self,
        store: ProjectStore,
        router: RoleRouter,
        journal: Optional[Journal] = None,
        *,
        policy_lock: Optional[ChapterPolicyLock] = None,
        settings: Optional[Dict[str, Any]] = None,
        style_profile: Optional[Dict[str, Any]] = None,
        retrieval: Optional[Dict[str, Any]] = None,
    ) -> None:
        self.store = store
        self.router = router
        self.journal = journal or Journal(store)
        self.settings = settings or store.settings()
        self.style_profile = style_profile if style_profile is not None else (store.style_profile() or {})
        self.retrieval = retrieval
        self.policy_lock = policy_lock or router.policy_lock
        if getattr(self.policy_lock, "_persist", None) is None:
            self.policy_lock.set_persist(self._persist_policy_local)
        self._retrieval_ready: Optional[Dict[str, Any]] = None

    def _persist_policy_local(self, chapter: int, role: str) -> None:
        state = self.store.chapter_state(chapter)
        state["policy_local"] = True
        state["policy_local_reason"] = {"role": role, "at": now_iso()}
        self.store.save_chapter_state(chapter, state)

    def _save_state(self, chapter: int, state: Dict[str, Any]) -> None:
        """保存断点；保留由 policy lock 异步写入的「本章已切本地」标记。"""
        fresh = self.store.chapter_state(chapter)
        if fresh.get("policy_local"):
            state["policy_local"] = True
        if fresh.get("policy_local_reason"):
            state["policy_local_reason"] = fresh["policy_local_reason"]
        self.store.save_chapter_state(chapter, state)

    # ------------------------------------------------------------------ 公共入口
    def run(
        self,
        chapter: int,
        *,
        resume: bool = True,
        stop_after: Optional[str] = None,
        guidance: str = "",
    ) -> ChapterResult:
        started = time.monotonic()
        store = self.store
        store.ensure_layout()
        plan_row = store.chapter_plan(chapter)
        prev_plan = store.chapter_plans().get(chapter - 1)
        word_target = int(plan_row.get("word_target") or self.settings.get("word_target") or 1500)
        max_rounds = int(self.settings.get("max_revision_rounds") or 2)

        state = store.chapter_state(chapter) if resume else {"chapter": chapter, "steps": {}, "status": "pending"}
        state["chapter"] = chapter
        if not resume:
            state.update({"steps": {}, "status": "pending", "policy_local": False})
        if state.get("policy_local"):
            self.policy_lock.lock(chapter, "writer")
        self._save_state(chapter, state)

        if state.get("status") == "committed" and resume and os.path.exists(store.paths.final_md(chapter)):
            return self._result(chapter, state, started, duplicate=True, committed=True,
                                message="本章已提交，跳过")

        calls_before = len(self.router.calls)
        degraded: List[str] = []

        # 0) 账本必须可读：损坏时显式降级并阻断，绝不带着空人物表去抽取/写增量
        ledger_error = self._ledger_load_error()
        if ledger_error:
            return self._block_commit(chapter, state, started, ledger_error, degraded,
                                      calls_before=calls_before)

        # 0.1) 真实模型不得拿占位设定开写（v0.7.2）
        placeholder_error = self._writable_guard(chapter)
        if placeholder_error:
            raise ProjectError(f"占位章表不允许进入写作：{placeholder_error}；"
                               "请先重跑 cast 与 chapter_table 阶段")

        # 1) context
        pack, ctx_hash = self._ensure_context(chapter, plan_row, guidance, word_target, degraded)
        self._mark(state, "context", ctx_hash)
        self._save_state(chapter, state)
        if stop_after == "context":
            return self._result(chapter, state, started, calls_before=calls_before, degraded=degraded)

        # 2) plan
        plan_obj, plan_hash = self._ensure_plan(chapter, plan_row, pack, ctx_hash, degraded)
        self._mark(state, "plan", plan_hash, artifact=store.paths.plan_json(chapter))
        state["status"] = "planned"
        self._save_state(chapter, state)
        if stop_after == "plan":
            return self._result(chapter, state, started, calls_before=calls_before, degraded=degraded)

        # 3) draft
        text, draft_hash, segments = self._ensure_draft(chapter, plan_obj, pack, plan_hash,
                                                        word_target, guidance, degraded)
        self._mark(state, "draft", draft_hash, artifact=store.paths.draft_md(chapter),
                   segments=len(segments), segment_words=[row.get("words") for row in segments],
                   segment_rows=segments)
        state["status"] = "drafted"
        self._save_state(chapter, state)
        if stop_after == "draft":
            return self._result(chapter, state, started, calls_before=calls_before, words=count_cjk_words(text),
                                degraded=degraded)

        # 4) rule_check + audit
        report = self._ensure_audit(chapter, text, plan_row, prev_plan, draft_hash, degraded)
        self._mark(state, "audit", draft_hash, artifact=store.paths.audit_json(chapter),
                   rules=RULE_SET_VERSION)
        state["status"] = "audited"
        self._save_state(chapter, state)
        if stop_after == "audit":
            return self._result(chapter, state, started, calls_before=calls_before, words=count_cjk_words(text),
                                issues=len(report.issues), degraded=degraded)

        # 5) revise（只改问题段落）
        pre_revise_text = text
        text, report, revisions = self._revise(chapter, text, report, plan_row, prev_plan, word_target,
                                               max_rounds, degraded)
        # v0.7.2：修订后再净化与近似重复检查，命中就保留原文段落
        text, sanitized = self._sanitize_prose(text, degraded, chapter=chapter)
        text, capped, dedupe_changed = self._settle_duplicates(
            chapter, text, stage="revise", degraded=degraded)
        if count_cjk_words(text) < 120 and count_cjk_words(pre_revise_text) >= 120:
            text = pre_revise_text
            degraded.append("post_revise_cleaned_all_kept_original")
        if sanitized or dedupe_changed:
            reviewer_issues = [i for i in report.issues if i.kind == "reviewer"]
            report = self._detect(chapter, text, plan_row, prev_plan, degraded, with_llm=False)
            report.issues.extend(reviewer_issues)
        draft_hash = sha1_of(text)
        self._mark(state, "revise", draft_hash, rounds=revisions, rules=RULE_SET_VERSION)
        self._mark(state, "audit", draft_hash, artifact=store.paths.audit_json(chapter),
                   rules=RULE_SET_VERSION)
        self._save_state(chapter, state)
        if stop_after == "revise":
            return self._result(chapter, state, started, calls_before=calls_before, words=count_cjk_words(text),
                                issues=len(report.issues), revisions=revisions, degraded=degraded)

        # 6) commit
        # v0.7.1：只有非文风类 blocker/major 才暂停；文风问题最高 major，永不阻断成稿
        remaining = [i for i in report.blocking_issues if self._should_gate(i)]
        if remaining:
            state["status"] = "needs_review"
            self._save_state(chapter, state)
            return self._result(
                chapter, state, started, calls_before=calls_before, words=count_cjk_words(text),
                issues=len(report.issues), revisions=revisions, degraded=degraded,
                message=f"修订 {revisions} 轮后仍有 {len(remaining)} 条可定位问题，已暂停等待人工确认",
            )

        style_pending = [i for i in report.issues
                         if (i.kind in ("style", "detect")
                             or (i.kind == "reviewer" and i.severity in ("blocker", "major"))
                             or i.code == "rule.unknown_address_term")
                         and i.severity in ("blocker", "major")]
        # v0.7.7：补拍后仍不足 85% 不再定稿，正文留在 drafts/ 等人工处理
        words_final = count_cjk_words(text)
        extra_codes: set = set()
        raw_ratio = self.settings.get("min_words_ratio")
        try:
            min_ratio = float(raw_ratio) if raw_ratio is not None else 0.85
        except (TypeError, ValueError):
            min_ratio = 0.85
        if words_final < int(word_target * min_ratio):
            degraded.append(f"too_short：{words_final} 字 < 目标 {word_target} 的 85%，未定稿")
            state["status"] = "needs_review"
            state["needs_review"] = True
            state["review_codes"] = ["too_short"] + (["dedupe_capped"] if capped else [])
            self._save_state(chapter, state)
            return self._result(
                chapter, state, started, calls_before=calls_before, words=words_final,
                issues=len(report.issues), revisions=revisions, degraded=degraded,
                message=(f"正文 {words_final} 字，未达目标 {word_target} 的 85%："
                         "最多补写 6 拍仍不足，正文留在 drafts/，请人工补写或降低目标"),
            )
        if any(str(item).startswith("dedupe_capped") for item in degraded):
            extra_codes.add("dedupe_capped")
        review_codes = sorted({i.code for i in style_pending} | extra_codes)
        state["needs_review"] = bool(review_codes)
        state["review_codes"] = review_codes
        result = self._commit(chapter, text, report, plan_row, draft_hash, state, started, calls_before,
                              revisions, degraded)
        if review_codes:
            result.needs_review = True
            result.review_codes = review_codes
            note = f"已提交；仍有 {len(style_pending)} 条文风提示待复核：" + "、".join(review_codes)
            result.message = (result.message + "；" if result.message else "") + note
        return result

    # ------------------------------------------------------------------ 账本保护
    def _ledger_load_error(self) -> str:
        """设定库/账本任一文件读取失败时返回原因；正常返回空串。"""
        try:
            if not bible.bible_exists(self.store.root):
                return ""
            bible.load_bible_docs(self.store.root)
        except BibleDegradedError as error:
            return str(error)
        except Exception as error:  # 账本适配层其它读取异常也按降级处理
            return f"{type(error).__name__}: {error}"
        return ""

    def _writable_guard(self, chapter: int) -> str:
        """真实 provider 下，人物或章表仍是占位内容时拒绝写作（返回原因）。"""
        if self.store.is_demo():
            return ""
        try:
            bindings = self.router.bindings_for("writer")
        except Exception:
            bindings = []
        if not bindings or all(getattr(item, "provider", "") == "mock" for item in bindings):
            return ""
        try:
            docs = bible.load_bible_docs(self.store.root) if bible.bible_exists(self.store.root) else {}
        except BibleDegradedError:
            return ""
        names = [str(char.get("name") or "").strip()
                 for char in ((docs.get("characters") or {}).get("characters") or [])
                 if char.get("name")]
        if not names:
            return "人物表为空"
        if all(name in self.PLACEHOLDER_NAMES for name in names):
            return f"人物表仍是占位（{'、'.join(names)}）"
        involved = [str(item) for item in (self.store.chapter_plan(chapter).get("characters_involved") or [])]
        if not involved or all(name in self.PLACEHOLDER_NAMES for name in involved):
            return f"第 {chapter} 章出场人物仍是占位（{'、'.join(involved) or '空'}）"
        return ""

    def _block_commit(self, chapter: int, state: Dict[str, Any], started: float, reason: str,
                      degraded: List[str], *, calls_before: Optional[int] = None) -> ChapterResult:
        """显式 degraded：不写终稿、不写 delta，留下 patch_incomplete 供界面/CLI 判断。"""
        degraded.append(f"bible_degraded：{reason}")
        state["status"] = "degraded"
        state.setdefault("steps", {})["commit"] = {
            "blocked": "bible_degraded",
            "patch_incomplete": True,
            "extract_source": "blocked",
            "reason": reason[:500],
            "at": now_iso(),
        }
        self._save_state(chapter, state)
        if self.journal:
            self.journal.append("chapter_blocked", chapter=chapter,
                                reason=reason[:500], patch_incomplete=True)
        return self._result(chapter, state, started, calls_before=calls_before,
                            committed=False, degraded=degraded,
                            message=f"设定库/账本加载失败，已阻断提交：{reason}")

    # ------------------------------------------------------------------ 步骤
    def _ensure_context(self, chapter: int, plan_row: Dict[str, Any], guidance: str,
                        word_target: int, degraded: List[str]) -> Tuple[ContextPack, str]:
        budget = Budget.from_settings(self.settings)
        projection = bible.project_state(self.store.root, max(0, chapter - 1))

        if self._retrieval_ready is None:
            # 签名不一致会触发显式重建；失败只降级，不阻断写作
            self._retrieval_ready = ensure_retrieval_index(self.store, cfg_override=self.retrieval)
            if not (self._retrieval_ready or {}).get("ok"):
                degraded.append(
                    "retrieval_index_degraded："
                    + str((self._retrieval_ready or {}).get("reason") or "索引不可用")
                )
        retrieved = retrieval_search(self.store, build_query(plan_row, projection), chapter=chapter,
                                     cfg_override=self.retrieval)
        # 检索降级原因同步进 ChapterResult，界面可直接展示，不必去翻 context.json
        for reason in retrieved.degraded or []:
            degraded.append(f"retrieval_degraded：{reason}")
        pack = build_context(
            self.store,
            chapter,
            budget=budget,
            plan=plan_row,
            guidance=guidance,
            word_target=word_target,
            retrieval=retrieved.hits,
        )
        ctx_hash = sha1_of(pack.fingerprint(), guidance, word_target, PROMPT_VERSION)
        manifest = pack.manifest()
        manifest["hash"] = ctx_hash
        manifest["guidance"] = guidance
        manifest["retrieval"] = {
            "backend": retrieved.backend,
            "rerank": retrieved.rerank,
            "hits": len(retrieved.hits),
            "degraded": retrieved.degraded,
            "index": {
                "backend": (self._retrieval_ready or {}).get("backend"),
                "signature": (self._retrieval_ready or {}).get("signature"),
                "rebuilt": (self._retrieval_ready or {}).get("rebuilt"),
                "collections": (retrieval_index_status(self.store, cfg_override=self.retrieval) or {}).get("collections"),
            },
        }
        atomic_write_json(self.store.paths.p("drafts", f"{chapter:04d}.context.json"), manifest)
        return pack, ctx_hash

    def _ensure_plan(self, chapter: int, plan_row: Dict[str, Any], pack: ContextPack, ctx_hash: str,
                     degraded: List[str]) -> Tuple[Dict[str, Any], str]:
        path = self.store.paths.plan_json(chapter)
        plan_hash = sha1_of(ctx_hash, self._binding_signature("writer"), PROMPT_VERSION, "plan")
        state = self.store.chapter_state(chapter)
        step = (state.get("steps") or {}).get("plan") or {}
        if step.get("hash") == plan_hash and os.path.exists(path):
            data = read_json(path, {}) or {}
            if data.get("beats"):
                return data, plan_hash

        style_text = self._style_brief()
        user = templates.plan_prompt(chapter, plan_row, style_text)
        meta = {"chapter": chapter, "plan": plan_row, "chapter_plan": plan_row,
                "characters": self._cast_for_meta(chapter),
                "location": plan_row.get("location"),
                "word_target": plan_row.get("word_target")}
        plan_obj: Optional[Dict[str, Any]] = None
        try:
            response = self._call("writer", "plan", templates.SYSTEM_WRITER, user, chapter=chapter,
                                  expect_json=True, meta=meta)
            plan_obj = first_json_object(response.text)
            if not plan_obj or not isinstance(plan_obj.get("beats"), list):
                raise InvalidJSONError("plan 输出缺少 beats", provider=response.provider, model=response.model)
        except PolicyBlockedError:
            raise
        except LLMError as error:
            degraded.append(f"plan_llm_failed:{error.kind}")

        if plan_obj is None:
            plan_obj = self._fallback_plan(plan_row)
            plan_obj["source"] = "fallback"
            degraded.append("plan_fallback：使用章表生成节拍（未调用模型）")
        else:
            plan_obj["source"] = "llm"
        plan_obj["chapter"] = chapter
        atomic_write_json(path, plan_obj)
        return plan_obj, plan_hash

    def _ensure_draft(self, chapter: int, plan_obj: Dict[str, Any], pack: ContextPack, plan_hash: str,
                      word_target: int, guidance: str, degraded: List[str]
                      ) -> Tuple[str, str, List[Dict[str, Any]]]:
        path = self.store.paths.draft_md(chapter)
        segment_mode = self._segment_enabled()
        draft_hash = sha1_of(plan_hash, self._binding_signature("writer"), word_target, guidance,
                             PROMPT_VERSION, "segment" if segment_mode else "single")
        state = self.store.chapter_state(chapter)
        step = (state.get("steps") or {}).get("draft") or {}
        if step.get("hash") == draft_hash and os.path.exists(path):
            text = read_text(path).strip()
            if text:
                return text, draft_hash, list(step.get("segment_rows") or [])

        beats = plan_obj.get("beats") or []
        beat_block = "【本章节拍】\n" + "\n".join(
            f"{idx}. " + ("；".join(str(beat.get(k)) for k in ("goal", "action", "turn") if beat.get(k))
                          if isinstance(beat, dict) else str(beat))
            for idx, beat in enumerate(beats, 1)
        )
        context_text = self._strip_placeholders(pack.render() + "\n\n" + beat_block)
        segments: List[Dict[str, Any]] = []
        if segment_mode:
            segmented = self._draft_by_segments(chapter, pack, beats, word_target, degraded)
            if segmented is None:
                degraded.append("segment_first_empty_fallback_single")
                text = self._single_draft(chapter, plan_obj, context_text, word_target)
            else:
                text, segments = segmented
        else:
            text = self._single_draft(chapter, plan_obj, context_text, word_target)

        raw_text = text
        text, capped, _dedupe_changed = self._settle_duplicates(
            chapter, text, stage="draft", degraded=degraded)
        text, sanitized = self._sanitize_prose(text, degraded, chapter=chapter)
        if sanitized:
            text, removed = dedupe_paragraphs(text)
            if removed:
                degraded.append(f"sanitize_duplicate_removed:{removed}")
        if count_cjk_words(text) < 120 and count_cjk_words(raw_text) >= 120:
            internal_text, _ = dedupe_paragraphs(raw_text)
            if self._recent_paragraphs(chapter) and count_cjk_words(internal_text) >= 120:
                # 只剩跨章近似重复：拒绝把重复章当新章提交
                raise LLMError("整章与近 3 章高度重复，已拒绝提交", kind="empty")
            # 去重/净化把正文删空时回退原文，避免整章空稿
            text = raw_text
            degraded.append("dedupe_all_removed_kept_original")
        # v0.7.5：低于目标 85% 时先补写缺失节拍（最多 3 拍）
        # v0.7.7：分段模式已在 _draft_by_segments 里补到 6 拍，不再额外补写
        plan_row = self.store.chapter_plan(chapter)
        if not segments and count_cjk_words(text) < int(word_target * 0.85):
            text = self._fill_shortfall(chapter, text, context_text, plan_row,
                                        word_target, degraded)
        words = count_cjk_words(text)
        if words < word_target * 0.5:
            degraded.append(f"draft_short：{words} 字 < 目标 {word_target} 的 50%")
        atomic_write_text(path, text + "\n")
        if segments:
            atomic_write_json(self.store.paths.p("drafts", f"{chapter:04d}.segments.json"), {
                "chapter": chapter,
                "segment_mode": True,
                "target_words": word_target,
                "total_words": words,
                "segments": segments,
                "at": now_iso(),
            })
        versions.record_version(self.store, chapter, text, "draft",
                                note="引擎生成草稿", source="engine")
        return text, draft_hash, segments

    def _single_draft(self, chapter: int, plan_obj: Dict[str, Any], context_text: str,
                      word_target: int) -> str:
        user = templates.draft_prompt(context_text, chapter, word_target)
        meta = {
            "chapter": chapter,
            "plan": plan_obj,
            "chapter_plan": plan_obj,
            "characters": self._cast_for_meta(chapter),
            "location": self.store.chapter_plan(chapter).get("location"),
            "word_target": word_target,
            "banned_words": self.style_profile.get("banned_words") or [],
        }
        response = self._call("writer", "draft", templates.SYSTEM_WRITER, user,
                              chapter=chapter, meta=meta)
        text = strip_markdown_headings(response.text).strip()
        if len(text) < 120:
            raise LLMError("草稿过短，疑似被截断", kind="empty", provider=response.provider,
                           model=response.model)
        return text

    # ------------------------------------------------------------------ 分段写作
    SEGMENT_MIN_WORDS = 600
    SEGMENT_MAX_WORDS = 900
    SEGMENT_LIMIT = 8
    # v0.7.7：一章最多写 6 拍，补不齐就不再定稿
    BEAT_LIMIT = 6

    def _segment_enabled(self) -> bool:
        """settings.segment_mode 或 writer binding 的 segment_mode 任一开启即生效。"""
        if bool(self.settings.get("segment_mode")):
            return True
        try:
            return any(bool(getattr(binding, "segment_mode", False))
                       for binding in self.router.bindings_for("writer"))
        except Exception:  # pragma: no cover - 配置异常时退回单次写作
            return False

    def _draft_by_segments(self, chapter: int, pack: ContextPack, beats: List[Any],
                           word_target: int, degraded: List[str]
                           ) -> Optional[Tuple[str, List[Dict[str, Any]]]]:
        """按节拍分段写作：每拍 600–900 字，不足补拍，超过上限停止并标记。"""
        plan_row = self.store.chapter_plan(chapter)
        beats = [dict(beat) for beat in beats if isinstance(beat, dict)] or \
            list(self._fallback_plan(plan_row)["beats"])
        while len(beats) < 3:
            beats.append({"goal": f"推进第 {len(beats) + 1} 个节拍",
                          "action": "把上一拍的线索推向下一步", "turn": "局面再变一次"})
        beats = beats[:6]
        segment_words = max(self.SEGMENT_MIN_WORDS,
                            min(self.SEGMENT_MAX_WORDS, int(word_target / max(1, len(beats)))))
        min_words = int(word_target * 0.85)
        max_words = int(word_target * 2.5)
        context_text = self._strip_placeholders(pack.render())
        rows: List[Dict[str, Any]] = []
        texts: List[str] = []
        total = 0
        tail = ""
        index = 0
        while index < len(beats) and len(rows) < self.BEAT_LIMIT and total < max_words:
            beat = beats[index]
            attempt = 0
            piece = ""
            call_start = len(self.router.calls)
            started = time.monotonic()
            # v0.7.7：把本章已写内容里重复率最高的句子注入下一拍，作为禁用句
            existing_text = "\n\n".join(texts)
            forbidden = style_checks.repeated_fragments(existing_text, limit=8)
            while attempt < 2:
                attempt += 1
                try:
                    user = templates.segment_prompt(context_text, chapter, index + 1, len(beats),
                                                    beat, tail, segment_words, forbidden)
                    response = self._call(
                        "writer", f"segment_{index + 1}", templates.SYSTEM_WRITER, user,
                        chapter=chapter,
                        meta={
                            "chapter": chapter,
                            "plan": {"beats": [beat]},
                            "chapter_plan": plan_row,
                            "characters": self._cast_for_meta(chapter),
                            "location": plan_row.get("location"),
                            "word_target": segment_words,
                            "segment": {"index": index + 1, "total": len(beats),
                                        "goal": beat.get("goal"), "tail": tail},
                            "banned_words": self.style_profile.get("banned_words") or [],
                        },
                    )
                    piece = strip_markdown_headings(response.text).strip()
                    if count_cjk_words(piece) < 120:
                        raise LLMError("分段过短，疑似被截断", kind="empty",
                                       provider=response.provider, model=response.model)
                    break
                except PolicyBlockedError:
                    raise
                except LLMError as error:
                    degraded.append(f"segment_retry:{index + 1}:{error.kind}")
                    piece = ""
            if not piece:
                if texts:
                    degraded.append(f"segment_aborted:beat_{index + 1}")
                    break
                # v0.7.2：首段空输出 → 缩短 prompt、降温再试一次；仍空则回退整章单次生成
                try:
                    short_user = templates.segment_prompt(
                        context_text[-800:], chapter, 1, len(beats), beat, "", segment_words)
                    response = self._call(
                        "writer", f"segment_{index + 1}", templates.SYSTEM_WRITER, short_user,
                        chapter=chapter, max_output=max(1200, segment_words * 2), temperature=0.2,
                        meta={"chapter": chapter, "plan": {"beats": [beat]},
                              "chapter_plan": plan_row, "word_target": segment_words,
                              "segment": {"index": 1, "total": len(beats), "short_prompt": True}},
                    )
                    piece = strip_markdown_headings(response.text).strip()
                    if count_cjk_words(piece) < 120:
                        piece = ""
                    else:
                        attempt += 1
                except PolicyBlockedError:
                    raise
                except LLMError as error:
                    degraded.append(f"segment_short_prompt_failed:{error.kind}")
                if not piece:
                    degraded.append("segment_first_empty")
                    return None
            # v0.7.7：本拍写完先与本章已写内容比对，重复率过高就重写/删重复句
            piece = self._guard_beat_duplicates(
                chapter, piece, "\n\n".join(texts), forbidden, beat, context_text, tail,
                segment_words, index + 1, len(beats), degraded)
            piece_words = count_cjk_words(piece)
            rows.append({
                "index": index + 1,
                "goal": str(beat.get("goal") or ""),
                "words": piece_words,
                "tokens": self._tokens_since(call_start),
                "elapsed_ms": int((time.monotonic() - started) * 1000),
                "attempts": attempt,
            })
            texts.append(piece)
            total += piece_words
            tail = piece[-200:]
            index += 1
            if index >= len(beats) and total < min_words and len(rows) < self.BEAT_LIMIT:
                beats.append(self._fill_beat(plan_row, index + 1))
                degraded.append(f"segment_fill:{index + 1}")
            if total > max_words:
                degraded.append(f"draft_over_limit：{total} 字 > 上限 {max_words}")
                break
        if total < min_words:
            degraded.append(f"draft_short：{total} 字 < 目标 {word_target} 的 85%")
        return "\n\n".join(texts), rows

    def _fill_beat(self, plan_row: Dict[str, Any], index: int) -> Dict[str, Any]:
        """补拍节拍：从章表的 hook / turn 推进一步，不引入新设定。"""
        lead = (plan_row.get("characters_involved") or ["主角"])[0]
        return {
            "goal": f"补拍第 {index} 拍：{plan_row.get('hook') or '把局面再推一步'}",
            "action": f"{lead}顺着上一条线索继续查，代价更具体",
            "turn": plan_row.get("turn") or "线索指向新的疑点",
        }

    def _guard_beat_duplicates(self, chapter: int, piece: str, existing: str,
                               forbidden: List[str], beat: Dict[str, Any], context_text: str,
                               tail: str, segment_words: int, index: int, total_beats: int,
                               degraded: List[str]) -> str:
        """v0.7.8：整拍重复率 >0.35 或存在相似度 ≥0.9 的近似段才重写；再不行删重复句。"""
        if not existing.strip():
            return piece
        ratio = duplicate_ratio(piece, existing)
        top = max_similarity(piece, existing)
        if not (ratio > 0.35 or top >= 0.9):
            if top >= 0.2:
                # 轻度相似（如 0.22）只记录，不额外花一次重写调用
                degraded.append(f"beat_similarity:{index}:{top:.2f}")
            return piece
        degraded.append(f"beat_duplicate:{index}:{ratio:.2f}")
        banned = (list(forbidden) + style_checks.repeated_fragments(piece, limit=4))[:8]
        candidate = ""
        try:
            user = templates.segment_prompt(context_text, chapter, index, total_beats, beat,
                                            tail, segment_words, banned)
            response = self._call(
                "writer", f"segment_{index}_dedupe", templates.SYSTEM_WRITER, user,
                chapter=chapter,
                meta={"chapter": chapter, "plan": {"beats": [beat]},
                      "chapter_plan": self.store.chapter_plan(chapter),
                      "word_target": segment_words,
                      "segment": {"index": index, "total": total_beats, "dedupe": True}},
            )
            candidate = strip_markdown_headings(response.text).strip()
        except PolicyBlockedError:
            raise
        except LLMError as error:
            degraded.append(f"beat_duplicate_rewrite_failed:{error.kind}")
        if candidate and count_cjk_words(candidate) >= 120 \
                and duplicate_ratio(candidate, existing) <= 0.35 \
                and max_similarity(candidate, existing) < 0.9:
            degraded.append(f"beat_duplicate_rewritten:{index}")
            return candidate
        kept: List[str] = []
        removed = 0
        for para in piece.split("\n\n"):
            if not para.strip():
                continue
            if max_similarity(para, existing) >= 0.9:
                removed += 1
                continue
            kept.append(para)
        degraded.append(f"beat_duplicate_removed:{index}:{removed}")
        return "\n\n".join(kept)

    def _merge_two(self, chapter: int, first: str, second: str,
                   degraded: List[str]) -> str:
        try:
            response = self._call(
                "writer", "merge_duplicate", templates.SYSTEM_WRITER,
                templates.merge_paragraphs_prompt(first, second), chapter=chapter,
                meta={"chapter": chapter,
                      "word_target": max(120, count_cjk_words(first + second))},
            )
        except PolicyBlockedError:
            raise
        except LLMError as error:
            degraded.append(f"dedupe_merge_call_failed:{error.kind}")
            return ""
        merged = strip_markdown_headings(response.text).strip()
        if count_cjk_words(merged) < 40 or not quotes_balanced(merged):
            return ""
        if near_duplicate(merged, first) or near_duplicate(merged, second):
            return ""
        return merged

    def _merge_duplicates(self, chapter: int, text: str, external: List[str],
                          degraded: List[str]) -> Tuple[str, List[Dict[str, Any]]]:
        """v0.7.8：把重复段做一次合并改写，保留独有细节；返回 (新文本, 合并明细)。"""
        groups = duplicate_groups(text, external=external)[:2]
        if not groups:
            return text, []
        paragraphs = [para for para in text.split("\n\n") if para.strip()]
        merged_rows: List[Dict[str, Any]] = []
        for group in groups:
            keep, dup = group.get("keep"), group.get("index")
            if not isinstance(keep, int) or not isinstance(dup, int):
                continue
            if keep >= len(paragraphs) or dup >= len(paragraphs):
                continue
            merged = self._merge_two(chapter, paragraphs[keep], paragraphs[dup], degraded)
            if not merged:
                continue
            merged_rows.append({
                "index": dup,
                "keep": keep,
                "words": count_cjk_words(paragraphs[dup]),
                "similarity": group.get("similarity"),
                "reason": "duplicate",
                "action": "merge",
                "text": paragraphs[dup][:60],
            })
            paragraphs[keep] = merged
            paragraphs[dup] = ""
        if not merged_rows:
            degraded.append("dedupe_merge_failed")
            return text, []
        degraded.append(f"dedupe_merged:{len(merged_rows)}")
        return "\n\n".join(para for para in paragraphs if para.strip()), merged_rows

    def _settle_duplicates(self, chapter: int, text: str, *, stage: str,
                           degraded: List[str]) -> Tuple[str, bool, bool]:
        """v0.7.8：去重封顶时先合并改写，仍重复就删掉，绝不留重复段。

        封顶路径下所有被删/被合并段落都写入 drafts/NNNN.dedupe.json
        （段号、字数、相似度、原因、动作），不再只记 degraded 计数。
        返回 (新文本, 是否触发封顶, 是否有改动)。
        """
        external = self._recent_paragraphs(chapter)
        total_words = count_cjk_words(text)
        new_text, rows, capped = dedupe_with_report(text, external=external)
        report_rows: List[Dict[str, Any]] = list(rows)
        if rows:
            prefix = "post_revise_" if stage == "revise" else ""
            degraded.append(f"{prefix}duplicate_paragraphs_removed:{len(rows)}")
        if capped:
            new_text, merged_rows = self._merge_duplicates(chapter, new_text, external, degraded)
            report_rows.extend(merged_rows)
            if duplicate_groups(new_text, external=external):
                new_text, rows2, _ = dedupe_with_report(new_text, external=external, max_ratio=1.0)
                report_rows.extend(rows2)
                degraded.append(f"dedupe_duplicates_removed:{len(rows2)}")
            degraded.append("dedupe_capped：重复段已合并/删除，仍需人工复核")
        if report_rows:
            self._write_dedupe(chapter, report_rows, capped, stage=stage,
                               total_words=total_words)
        return new_text, capped, bool(rows) or new_text != text

    def _write_dedupe(self, chapter: int, rows: List[Dict[str, Any]], capped: bool,
                      *, stage: str, total_words: int = 0) -> None:
        """v0.7.8：删除/合并明细写入 drafts/NNNN.dedupe.json（含字数口径）。"""
        removed = [row for row in rows if row.get("action", "remove") == "remove"]
        merged = [row for row in rows if row.get("action") == "merge"]
        removed_words = sum(int(row.get("words") or 0) for row in removed)
        atomic_write_json(self.store.paths.p("drafts", f"{chapter:04d}.dedupe.json"), {
            "chapter": chapter,
            "stage": stage,
            "capped": bool(capped),
            "limit_basis": "words",
            "removed": len(removed),
            "merged": len(merged),
            "removed_words": removed_words,
            "total_words": total_words,
            "removed_ratio": round(removed_words / total_words, 4) if total_words else 0.0,
            "rows": rows,
            "at": now_iso(),
        })

    def _fill_shortfall(self, chapter: int, text: str, context_text: str,
                        plan_row: Dict[str, Any], word_target: int,
                        degraded: List[str]) -> str:
        """v0.7.5：终稿不足目标 85% 时补写缺失节拍，最多 3 拍；不足就如实记录。"""
        target = int(word_target * 0.85)
        fills = 0
        for index in range(3):
            if count_cjk_words(text) >= target:
                break
            beat = self._fill_beat(plan_row, index + 1)
            tail = text[-200:]
            try:
                user = templates.segment_prompt(context_text[-1500:], chapter, index + 1, 3,
                                                beat, tail, 600)
                response = self._call(
                    "writer", f"segment_fill_{index + 1}", templates.SYSTEM_WRITER, user,
                    chapter=chapter,
                    meta={"chapter": chapter, "plan": {"beats": [beat]},
                          "chapter_plan": plan_row, "word_target": 600,
                          "segment": {"index": index + 1, "total": 3, "fill": True}},
                )
            except PolicyBlockedError:
                raise
            except LLMError as error:
                degraded.append(f"shortfall_fill_failed:{error.kind}")
                break
            piece = strip_markdown_headings(response.text).strip()
            piece, _changed = self._sanitize_prose(piece, degraded, chapter=chapter)
            if count_cjk_words(piece) < 80:
                degraded.append(f"shortfall_fill_empty:{index + 1}")
                break
            # 补出来的节拍不能是已有段落的复读，否则等于把整章写两遍
            if any(near_duplicate(paragraph, existing) for existing in text.split("\n\n")
                   for paragraph in piece.split("\n\n") if paragraph.strip()):
                degraded.append(f"shortfall_fill_duplicate:{index + 1}")
                break
            text = text.rstrip() + "\n\n" + piece
            fills += 1
        if fills:
            degraded.append(f"shortfall_fill:{fills}")
        return text

    def _tokens_since(self, start: int) -> int:
        rows = self.router.calls[start:]
        return sum(int(row.get("prompt_tokens") or 0) + int(row.get("completion_tokens") or 0)
                   for row in rows)

    # ------------------------------------------------------------------ 正文净化与近似重复
    PLACEHOLDER_NAMES = {"主角", "对手", "配角", "路人", "角色A", "角色B"}
    _ID_IN_TEXT = re.compile(r"C-\d{3}")
    # v0.7.5：提示词尾巴/脚手架行（模型把「现在开始写：」也抄进正文）
    _SCAFFOLD_LINE_RE = re.compile(
        r"^(?:#+\s*)?(?:【?正文】?|正文如下|以下是(?:本章|第[\d一二三四五六七八九十百]+章)?(?:正文)?|"
        r"现在开始写(?:正文|下一章)?|（本章完）|\(本章完\)|本章完|全文完|【本章完】)[：:。]?$"
    )

    def _strip_scaffold(self, text: str, degraded: List[str]) -> str:
        """删掉整行就是写作指令/meta 的行，只做整行精确匹配，不动正常叙述。"""
        lines = (text or "").splitlines()
        kept: List[str] = []
        removed = 0
        for line in lines:
            if self._SCAFFOLD_LINE_RE.match(line.strip()):
                removed += 1
                continue
            kept.append(line)
        if not removed:
            return text
        degraded.append(f"prose_scaffold_removed:{removed}")
        return "\n".join(kept).strip()

    def _cast_index(self) -> Tuple[Dict[str, str], List[str]]:
        """id/姓名/别名 → 真名；返回 (映射, 真名列表)。"""
        mapping: Dict[str, str] = {}
        names: List[str] = []
        try:
            docs = bible.load_bible_docs(self.store.root) if bible.bible_exists(self.store.root) else {}
        except BibleDegradedError:
            docs = {}
        for char in ((docs.get("characters") or {}).get("characters") or []):
            name = str(char.get("name") or "").strip()
            char_id = str(char.get("id") or "").strip()
            if not name:
                continue
            names.append(name)
            if char_id:
                mapping[char_id] = name
            mapping[name] = name
            for alias in char.get("aliases") or []:
                mapping[str(alias)] = name
        return mapping, names

    def _real_cast(self) -> List[str]:
        _mapping, names = self._cast_index()
        real = [name for name in names if name not in self.PLACEHOLDER_NAMES]
        return real or names

    def _strip_placeholders(self, text: str) -> str:
        """prompt 里同时有真名与占位名时，只保留真名。"""
        real = self._cast_index()[1]
        real = [name for name in real if name not in self.PLACEHOLDER_NAMES]
        if not real:
            return text
        lead = real[0]
        rival = real[1] if len(real) > 1 else lead
        return (text or "").replace("主角", lead).replace("对手", rival)

    def _sanitize_prose(self, text: str, degraded: List[str], *, chapter: int = 0
                        ) -> Tuple[str, bool]:
        """写作后处理：脚手架行剔除、占位名→真名、C-xxx→人名（映射不到删句）、丢弃截断残句。"""
        original_text = text
        text = self._strip_scaffold(text, degraded)
        mapping, names = self._cast_index()
        real = [name for name in names if name not in self.PLACEHOLDER_NAMES]
        changed = text != original_text
        if real:
            lead = real[0]
            rival = real[1] if len(real) > 1 else ""
            if "主角" in text:
                text = text.replace("主角", lead)
                changed = True
                degraded.append("placeholder_replaced:主角")
            if rival and "对手" in text:
                text = text.replace("对手", rival)
                changed = True
                degraded.append("placeholder_replaced:对手")

        paragraphs = [para for _s, _e, para in style_checks.split_paragraphs(text)]
        kept: List[str] = []
        for index, para in enumerate(paragraphs):
            sentences = re.split(r"(?<=[。！？!?…])", para)
            rebuilt: List[str] = []
            dropped_sentence = False
            for sentence in sentences:
                for char_id in self._ID_IN_TEXT.findall(sentence):
                    name = mapping.get(char_id)
                    if name:
                        sentence = sentence.replace(char_id, name)
                        changed = True
                        degraded.append(f"prose_id_replaced:{char_id}")
                    else:
                        dropped_sentence = True
                        degraded.append(f"prose_id_dropped:{char_id}")
                        break
                if dropped_sentence:
                    continue
                rebuilt.append(sentence)
            candidate = "".join(rebuilt).strip()
            if not candidate:
                if para.strip():
                    degraded.append("prose_empty_paragraph_dropped")
                continue
            truncated = not quotes_balanced(candidate) or candidate.endswith(
                ("，", "、", "“", "「", "『"))
            if index == len(paragraphs) - 1 and candidate.endswith("："):
                truncated = True
            if truncated:
                degraded.append("prose_truncated_dropped")
                continue
            kept.append(candidate)
        cleaned = "\n\n".join(kept)
        if cleaned != text:
            changed = True
        return cleaned, changed

    def _recent_paragraphs(self, chapter: int, lookback: int = 3) -> List[str]:
        """近 3 章终稿段落，用于跨章近似重复检查。"""
        paragraphs: List[str] = []
        for previous in range(max(1, chapter - lookback), chapter):
            path = self.store.paths.final_md(previous)
            if not os.path.exists(path):
                continue
            paragraphs.extend(para for _s, _e, para in style_checks.split_paragraphs(read_text(path)))
        return paragraphs

    def _ensure_audit(self, chapter: int, text: str, plan_row: Dict[str, Any],
                      prev_plan: Optional[Dict[str, Any]], draft_hash: str,
                      degraded: List[str]) -> AuditReport:
        state = self.store.chapter_state(chapter)
        step = (state.get("steps") or {}).get("audit") or {}
        path = self.store.paths.audit_json(chapter)
        if step.get("hash") == draft_hash and step.get("rules") == RULE_SET_VERSION \
                and os.path.exists(path):
            saved = read_json(path, {}) or {}
            return self._report_from_dict(chapter, saved)

        report = self._detect(chapter, text, plan_row, prev_plan, degraded, with_llm=True)
        atomic_write_json(path, report.to_dict())
        return report

    def _detect(self, chapter: int, text: str, plan_row: Dict[str, Any],
                prev_plan: Optional[Dict[str, Any]], degraded: List[str],
                *, with_llm: bool) -> AuditReport:
        projection = bible.project_state(self.store.root, max(0, chapter - 1))
        issues: List[Issue] = []
        issues.extend(
            rule_checks.check_rules(text=text, chapter=chapter, plan=plan_row,
                                    projection=projection, prev_plan=prev_plan)
        )
        issues.extend(style_checks.check_style(text, self.style_profile))
        issues.extend(detection_issues(text, self.style_profile))

        for code in ("rule.location_teleport", "rule.time_regression", "rule.foreshadow_overdue"):
            if any(issue.code == code for issue in issues):
                degraded.append(f"plan_level_issue:{code}")

        if with_llm:
            facts = "\n".join(
                f"- {issue.code}: {issue.message}" for issue in issues
            ) or "（规则层未发现问题）"
            issues.extend(self._llm_audit(chapter, text, facts, degraded, role="reviewer", task="audit"))
            issues.extend(self._llm_audit(chapter, text, facts, degraded, role="style_detector",
                                          task="style_detect"))

        report = AuditReport(chapter=chapter, issues=issues, checked_at=now_iso(), degraded=list(degraded))
        return report

    @staticmethod
    def _style_sample(text: str, limit: int = 800) -> str:
        """文风送检文本采样：最多 800 字（首尾各 400），规则检测仍跑全文。"""
        body = text or ""
        if len(body) <= limit:
            return body
        head = limit // 2
        return body[:head] + "\n……\n" + body[-head:]

    def _llm_audit(self, chapter: int, text: str, facts: str, degraded: List[str],
                   *, role: str, task: str) -> List[Issue]:
        if role == "reviewer":
            user = templates.audit_prompt(chapter, text, facts)
            system = templates.SYSTEM_REVIEWER
        else:
            # v0.7.5：只送采样文本，避免小模型被长文拖到超时
            user = templates.style_prompt(chapter, self._style_sample(text), self._style_brief())
            system = templates.SYSTEM_REVIEWER
        try:
            if role == "style_detector":
                # 文风检测只做提示：超时与输出长度可配，超时降级为规则检测
                timeout = float(self.settings.get("style_detect_timeout") or 300.0)
                max_tokens = int(self.settings.get("style_detect_max_tokens") or 400)
                response = self._call(role, task, system, user, chapter=chapter, expect_json=True,
                                      meta={"chapter": chapter, "issues": []},
                                      max_output=max_tokens, temperature=0.2, timeout=timeout,
                                      no_retry=True)
            else:
                response = self._call(role, task, system, user, chapter=chapter, expect_json=True,
                                      meta={"chapter": chapter, "issues": []})
        except PolicyBlockedError:
            raise
        except LLMError as error:
            if role == "style_detector":
                degraded.append(f"style_detect_timeout：已降级为规则检测（{error.kind}）")
                degraded.append("style_detect_unavailable")
                return []
            degraded.append(f"{task}_degraded:{error.kind}")
            return []
        data = first_json_object(response.text)
        if not data or not isinstance(data.get("issues"), list):
            if role == "style_detector":
                degraded.append("style_detect_invalid_json")
                degraded.append("style_detect_unavailable")
                return []
            degraded.append(f"{task}_invalid_json")
            return []
        paragraph_count = len(style_checks.split_paragraphs(text))
        issues: List[Issue] = []
        for raw in data["issues"][:20]:
            if not isinstance(raw, dict):
                continue
            paragraph = raw.get("paragraph")
            if isinstance(paragraph, str) and paragraph.isdigit():
                paragraph = int(paragraph)
            if not isinstance(paragraph, int) or paragraph < 0 or paragraph >= paragraph_count:
                paragraph = None
            severity = str(raw.get("severity") or "major").lower()
            if severity not in ("blocker", "major", "minor"):
                severity = "major"
            if paragraph is None and severity != "minor":
                # 定位不到段落的审校条目不能改稿，降为 minor，不参与 gate
                severity = "minor"
                degraded.append(f"{role}_unlocated_downgraded")
            issues.append(
                Issue(
                    code=f"{role}.{raw.get('type') or 'issue'}",
                    kind="reviewer" if role == "reviewer" else "detect",
                    severity=severity,
                    message=str(raw.get("message") or raw.get("type") or "审校问题"),
                    paragraph=paragraph,
                    span=None,
                    evidence=str(raw.get("evidence") or "")[:160],
                    suggestion=str(raw.get("suggestion") or ""),
                    source=role,
                    chapter=chapter,
                )
            )
        return issues

    def review_llm(self, chapter: int, text: str, *, role: str = "reviewer",
                   task: str = "audit") -> Tuple[List[Issue], List[str]]:
        """只调用 LLM 评审角色（不跑规则），供体检中心合并展示。

        返回 (issues, degraded)；评审不可用时 issues 为空、degraded 写明原因。
        """
        degraded: List[str] = []
        facts = "（仅 LLM 评审；规则层结果由界面单独展示）"
        issues = self._llm_audit(chapter, text, facts, degraded, role=role, task=task)
        return issues, degraded

    def _revise(self, chapter: int, text: str, report: AuditReport, plan_row: Dict[str, Any],
                prev_plan: Optional[Dict[str, Any]], word_target: int, max_rounds: int,
                degraded: List[str]) -> Tuple[str, AuditReport, int]:
        state = self.store.chapter_state(chapter)
        step = (state.get("steps") or {}).get("revise") or {}
        audit_path = self.store.paths.audit_json(chapter)
        style_path = self.store.paths.p("drafts", f"{chapter:04d}.style.json")
        saved_audit = read_json(audit_path, {}) or {}
        # v0.7.6：缓存键要带上问题签名，否则新规则（如称谓检查）加了也不会重跑修订
        # v0.7.9：签名先归一化再排序，段号 None 与数字混排不再抛 TypeError
        current_sig = sorted(_issue_signature(i) for i in report.issues)
        saved_sig = sorted(_issue_signature(i) for i in saved_audit.get("issues") or []
                           if isinstance(i, dict))
        if (step.get("hash") == sha1_of(text) and step.get("rules") == RULE_SET_VERSION
                and current_sig == saved_sig
                and os.path.exists(audit_path) and os.path.exists(style_path)):
            if saved_audit:
                return text, self._report_from_dict(chapter, saved_audit), int(step.get("rounds") or 0)

        threshold = float(self.settings.get("style_max_ai_score") or 35)
        revised_indices: set = set()

        def revise_once(current_text: str, targets: List[Issue]):
            blocks = revision_blocks(current_text, targets)
            if not blocks:
                return None
            expected = {int(block["index"]): str(block["text"]) for block in blocks}
            user = templates.revise_prompt(chapter, blocks, issues_for_revision(targets),
                                           self._style_brief())
            meta = {
                "chapter": chapter,
                "paragraphs": blocks,
                "banned_words": self.style_profile.get("banned_words") or [],
                "issues": issues_for_revision(targets),
                "word_target": word_target,
            }
            try:
                response = self._call("writer", "revise", templates.SYSTEM_WRITER, user,
                                      chapter=chapter, expect_json=True, meta=meta)
            except PolicyBlockedError:
                raise
            except LLMError as error:
                degraded.append(f"revise_failed:{error.kind}")
                return None
            data = first_json_object(response.text)
            if not data or not isinstance(data.get("paragraphs"), list):
                degraded.append("revise_invalid_json")
                return None
            rejections: List[Dict[str, Any]] = []
            new_text, replaced = apply_revisions(current_text, data["paragraphs"],
                                                 expected=expected, already=revised_indices,
                                                 rejections=rejections,
                                                 blocked=self._recent_paragraphs(chapter))
            for item in rejections:
                degraded.append(f"revise_rejected:{item.get('reason')}:{item.get('index')}")
            if replaced:
                new_text, duplicates = dedupe_paragraphs(new_text)
                if duplicates:
                    degraded.append(f"revise_duplicate_removed:{duplicates}")
            if replaced == 0:
                degraded.append("revise_no_change")
            # 修完重跑规则 + 文风 + 检测；只有审校层还有 blocker 时才再调评审模型
            with_llm = any(issue.kind == "reviewer" for issue in targets)
            new_report = self._detect(chapter, new_text, plan_row, prev_plan, degraded,
                                      with_llm=with_llm)
            if replaced:
                atomic_write_text(self.store.paths.draft_md(chapter), new_text + "\n")
            atomic_write_json(audit_path, new_report.to_dict())
            return new_text, replaced, new_report.issues

        loop = StyleLoop(profile=self.style_profile, max_rounds=max_rounds, threshold=threshold,
                         gate=lambda issue: self._revisable(issue))
        result = loop.run(text, report.issues, revise_once)

        final_report = AuditReport(chapter=chapter, issues=result.issues, checked_at=now_iso(),
                                   degraded=list(degraded))
        if result.text.strip() and result.text != text:
            versions.record_version(
                self.store, chapter, result.text, "revision",
                note=f"修订 {result.rounds} 轮", source="engine",
                meta={"rounds": result.rounds, "converged": result.converged},
            )
        atomic_write_json(audit_path, final_report.to_dict())
        atomic_write_json(style_path, {
            "chapter": chapter,
            "threshold": threshold,
            "rounds": result.rounds,
            "converged": result.converged,
            "stopped_reason": result.stopped_reason,
            "metrics_before": result.metrics_before,
            "metrics_after": result.metrics_after,
            "history": result.history,
            "at": now_iso(),
        })
        return result.text, final_report, result.rounds

    @staticmethod
    def _has_reviewer_blockers(report: AuditReport) -> bool:
        return any(i.kind == "reviewer" and i.blocking and i.paragraph is not None for i in report.issues)

    def _commit(self, chapter: int, text: str, report: AuditReport, plan_row: Dict[str, Any],
                draft_hash: str, state: Dict[str, Any], started: float, calls_before: int,
                revisions: int, degraded: List[str]) -> ChapterResult:
        store = self.store
        final_path = store.paths.final_md(chapter)

        # 提交前再查一次：长任务期间设定库可能被外部改坏
        ledger_error = self._ledger_load_error()
        if ledger_error:
            return self._block_commit(chapter, state, started, ledger_error, degraded,
                                      calls_before=calls_before)

        if os.path.exists(final_path) and read_text(final_path).strip():
            state["status"] = "committed"
            state["steps"]["commit"] = {"hash": draft_hash, "at": now_iso(), "duplicate": True}
            self._save_state(chapter, state)
            return self._result(chapter, state, started, calls_before=calls_before,
                                words=count_cjk_words(text), issues=len(report.issues),
                                revisions=revisions, degraded=degraded, duplicate=True, committed=True,
                                message="终稿已存在，本次提交按重复处理：不覆盖正文与账本")

        atomic_write_text(final_path, text.strip() + "\n")
        versions.record_version(store, chapter, text, "final",
                                note="引擎提交终稿", source="engine")

        delta, l0, patch_incomplete, extract_source = self._extract(chapter, text, plan_row, degraded)
        duplicate_delta = False
        if delta is not None:
            delta_path = bible.delta_path(store.root, chapter)
            payload = {k: v for k, v in delta.items() if k != "l0"}
            try:
                bible.append_delta(store.root, payload)
                try:
                    bible_stats = bible.apply_delta_to_bible(store.root, payload)
                    state.setdefault("ledger_applied", bible_stats)
                except Exception as error:  # 静态账本写回失败不丢增量，但如实降级
                    degraded.append(f"ledger_apply_failed:{type(error).__name__}")
            except FileExistsError:
                existing = read_json(delta_path, {}) or {}
                if bible.canonical_delta(existing) == bible.canonical_delta(payload):
                    duplicate_delta = True
                else:
                    conflict = {
                        "chapter": chapter,
                        "detected_at": now_iso(),
                        "reason": "delta 已存在且内容不同，保留旧账本，人工确认",
                        "existing": existing,
                        "incoming": payload,
                    }
                    atomic_write_json(store.paths.conflict_json(chapter), conflict)
                    degraded.append(f"ledger_conflict：conflicts/chapter_{chapter:03d}.json")
        if l0:
            summaries.write_l0(store, chapter, l0)
        summaries.write_l1_if_needed(store, chapter)
        summaries.write_l2_if_needed(store, chapter)
        summaries.write_l3_if_needed(store, chapter)
        try:
            hierarchy = summaries.refresh_hierarchy(store, chapter)
        except Exception as error:  # 摘要刷新失败不阻断提交
            hierarchy = {"error": f"{type(error).__name__}: {error}"}
            degraded.append(f"summary_refresh_failed:{type(error).__name__}")
        index_info = update_index(store, chapter, text)
        vector_info = index_chapter_vectors(store, chapter, text, {
            "cast": plan_row.get("characters_involved") or [],
            "scene": plan_row.get("location"),
            "title": plan_row.get("title"),
        }, cfg_override=self.retrieval)
        if not vector_info.get("ok"):
            degraded.append(f"vector_index_degraded：{str(vector_info.get('reason') or '')[:100]}")

        state["status"] = "committed"
        state["steps"]["commit"] = {
            "hash": draft_hash,
            "at": now_iso(),
            "delta": bible.delta_path(store.root, chapter) if delta is not None else None,
            "extract_source": extract_source,
            "patch_incomplete": patch_incomplete,
            "duplicate_delta": duplicate_delta,
            "index": index_info,
            "vector_index": vector_info,
            "hierarchy": {
                "stale_marked": len((hierarchy or {}).get("stale_marked") or []),
                "recomputed": len((hierarchy or {}).get("recomputed") or []),
                "error": (hierarchy or {}).get("error"),
            },
        }
        self._save_state(chapter, state)
        store.update_progress(chapter, "committed", words=count_cjk_words(text),
                              issues=len(report.issues), revisions=revisions)
        cost, tokens = self._consume_calls(calls_before)
        elapsed = int((time.monotonic() - started) * 1000)
        store.add_stats(chapter, cost_usd=cost, tokens=tokens, elapsed_ms=elapsed)
        if self.journal:
            self.journal.append("chapter_committed", chapter=chapter, words=count_cjk_words(text),
                                cost_usd=round(cost, 8), tokens=tokens,
                                duplicate_delta=duplicate_delta, patch_incomplete=patch_incomplete)
        message = "账本已有同章增量，按幂等处理，未覆盖" if duplicate_delta else ""
        return self._result(chapter, state, started, calls_before=calls_before, words=count_cjk_words(text),
                            issues=len(report.issues), revisions=revisions, degraded=degraded,
                            committed=True, message=message)

    # ------------------------------------------------------------------ 抽取与写回
    def _extract(self, chapter: int, text: str, plan_row: Dict[str, Any],
                 degraded: List[str]) -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]], bool, str]:
        """LLM 抽取 + schema 校验 + 重试；失败回退确定性抽取，绝不写坏账本。"""
        projection = bible.project_state(self.store.root, max(0, chapter - 1))
        extractor = DeltaExtractor(self._call, retries=1)
        outcome = extractor.run(chapter, text, plan_row, projection)
        degraded.extend(outcome.degraded)
        return outcome.delta, outcome.l0, outcome.patch_incomplete, outcome.source

    @staticmethod
    def _fallback_l0(chapter: int, plan_row: Dict[str, Any]) -> Dict[str, Any]:
        return {
            "summary": f"{plan_row.get('goal') or plan_row.get('title') or ''}".strip() or f"第{chapter}章",
            "events": [{"summary": plan_row.get("goal") or "", "chapter": chapter}],
            "open_threads": [],
            "style_notes": "抽取失败，摘要由章表回填",
        }

    # ------------------------------------------------------------------ 工具
    def _call(self, role: str, task: str, system: str, user: str, *, chapter: int,
              expect_json: bool = False, meta: Optional[Dict[str, Any]] = None,
              max_output: Optional[int] = None, temperature: Optional[float] = None,
              timeout: Optional[float] = None, no_retry: bool = False):
        request = LLMRequest(
            role=role,
            task=task,
            system=system,
            user=user,
            chapter=chapter,
            max_output=max_output,
            temperature=temperature,
            timeout=timeout,
            no_retry=no_retry,
            expect_json=expect_json,
            meta=meta or {},
        )
        self._save_artifact(chapter, task, user)
        response = self.router.call(request)
        self._save_artifact(chapter, task, response.text, response=True)
        return response

    def _save_artifact(self, chapter: int, task: str, content: str, *, response: bool = False) -> None:
        directory = ensure_dir(os.path.join(self.store.paths.runs_dir, "artifacts", f"chapter_{chapter:04d}"))
        name = f"{task}.{'response' if response else 'prompt'}.txt"
        atomic_write_text(os.path.join(directory, name), content)

    def _binding_signature(self, role: str) -> str:
        try:
            return "|".join(f"{b.name}:{b.model}:{b.temperature}" for b in self.router.bindings_for(role))
        except Exception:  # pragma: no cover - 配置异常时不影响主流程
            return ""

    def _style_brief(self) -> str:
        profile = self.style_profile
        banned = "、".join(profile.get("banned_words") or [])
        return (
            f"{profile.get('register') or ''}；视角：{profile.get('pov') or '第三人称限知'}；"
            f"禁用词：{banned}；章末停在具体动作或台词上。"
        )

    def _cast_for_meta(self, chapter: int) -> List[Dict[str, Any]]:
        plan_row = self.store.chapter_plan(chapter)
        projection = bible.project_state(self.store.root, max(0, chapter - 1))
        from ..context.assembler import resolve_cast

        return resolve_cast(plan_row, projection)

    def _fallback_plan(self, plan_row: Dict[str, Any]) -> Dict[str, Any]:
        goal = plan_row.get("goal") or "推进本章主线"
        conflict = plan_row.get("conflict") or "与对手的试探"
        turn = plan_row.get("turn") or "试探被识破"
        lead = (plan_row.get("characters_involved") or ["主角"])[0]
        return {
            "beats": [
                {"goal": goal, "action": f"{lead}核对本章的关键线索", "turn": "发现细节不对"},
                {"goal": conflict, "action": f"{lead}与对方周旋", "turn": turn},
                {"goal": "收束本章", "action": f"{lead}把线索收好", "turn": plan_row.get("hook") or "留下新的疑点"},
            ],
            "emotion_curve": ["压抑", "紧绷", "决断"],
            "hook": plan_row.get("hook") or "",
        }

    def _mark(self, state: Dict[str, Any], name: str, hash_value: str, **extra: Any) -> None:
        state.setdefault("steps", {})[name] = {"hash": hash_value, "at": now_iso(), **extra}

    @staticmethod
    def _revisable(issue: Issue) -> bool:
        """v0.7.6：带段号的问题都能进定向修订，唯独硬规则阻断项不自动改写。

        死者出场、道具不可用、地点瞬移、时间倒退属于事实冲突，改一句话解决不了，
        交给人工处理；`rule.unknown_address_term` 这类可定位的非阻断规则照常修订。
        """
        if issue.paragraph is None:
            return False
        return not (issue.kind == "rule" and issue.code in HARD_GATE_CODES)

    @staticmethod
    def _should_gate(issue: Issue) -> bool:
        """只有硬规则能阻断 commit（v0.7.2）。

        死者出场、时间倒退、道具已毁、地点瞬移属于事实冲突，必须人工处理；
        reviewer/文风类问题最高只记 needs_review，不阻断成稿。
        """
        if issue.kind != "rule":
            return False
        return issue.code in HARD_GATE_CODES

    def _report_from_dict(self, chapter: int, data: Dict[str, Any]) -> AuditReport:
        issues: List[Issue] = []
        for raw in data.get("issues") or []:
            if not isinstance(raw, dict):
                continue
            fields = {k: raw.get(k) for k in (
                "code", "kind", "severity", "message", "paragraph", "span", "evidence",
                "suggestion", "source", "chapter",
            )}
            fields["code"] = fields.get("code") or "issue"
            fields["kind"] = fields.get("kind") or "reviewer"
            fields["severity"] = fields.get("severity") or "major"
            fields["message"] = fields.get("message") or ""
            fields["chapter"] = chapter
            issues.append(Issue(**fields))
        return AuditReport(chapter=chapter, issues=issues, checked_at=data.get("checked_at") or "",
                           degraded=list(data.get("degraded") or []))

    def _consume_calls(self, calls_before: int) -> Tuple[float, int]:
        rows = self.router.calls[calls_before:]
        cost = sum(float(row.get("cost_usd") or 0) for row in rows)
        tokens = sum(int(row.get("prompt_tokens") or 0) + int(row.get("completion_tokens") or 0)
                     for row in rows)
        return cost, tokens

    def _result(self, chapter: int, state: Dict[str, Any], started: float, *,
                calls_before: Optional[int] = None, words: int = 0, issues: int = 0,
                revisions: int = 0, committed: bool = False, duplicate: bool = False,
                degraded: Optional[List[str]] = None, message: str = "") -> ChapterResult:
        rows = self.router.calls[calls_before or 0:]
        cost = sum(float(row.get("cost_usd") or 0) for row in rows)
        tokens = sum(int(row.get("prompt_tokens") or 0) + int(row.get("completion_tokens") or 0)
                     for row in rows)
        fresh = self.store.chapter_state(chapter)
        commit_step = (state.get("steps") or {}).get("commit") or {}
        draft_step = (state.get("steps") or {}).get("draft") or {}
        review_codes = list(state.get("review_codes") or fresh.get("review_codes") or [])
        return ChapterResult(
            chapter=chapter,
            status=str(state.get("status") or "pending"),
            draft_path=self.store.paths.draft_md(chapter) if os.path.exists(self.store.paths.draft_md(chapter)) else "",
            final_path=self.store.paths.final_md(chapter) if os.path.exists(self.store.paths.final_md(chapter)) else "",
            audit_path=self.store.paths.audit_json(chapter) if os.path.exists(self.store.paths.audit_json(chapter)) else "",
            plan_path=self.store.paths.plan_json(chapter) if os.path.exists(self.store.paths.plan_json(chapter)) else "",
            issues=issues,
            revisions=revisions,
            patch_incomplete=bool(commit_step.get("patch_incomplete")),
            committed=committed,
            duplicate_commit=duplicate,
            policy_local=bool(fresh.get("policy_local") or state.get("policy_local")),
            words=words,
            cost_usd=round(cost, 8),
            elapsed_ms=int((time.monotonic() - started) * 1000),
            tokens=tokens,
            calls=len(rows),
            segments=int(draft_step.get("segments") or 0),
            needs_review=bool(review_codes),
            review_codes=review_codes,
            degraded=list(degraded or []),
            message=message,
        )


def resume_policy_lock(store: ProjectStore, chapter: int, lock: ChapterPolicyLock) -> None:
    """断点续跑时恢复「本章已切本地」的锁定状态。"""
    state = store.chapter_state(chapter)
    if state.get("policy_local"):
        lock.lock(chapter, "writer")
