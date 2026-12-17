# ainovel/selftest.py
# -*- coding: utf-8 -*-
"""一键自检：种子 → 设定 → 章表 → 3 章定稿，并输出可读报告。

用法：
    python -m ainovel.selftest --project /tmp/selftest/project \
        --base-url http://127.0.0.1:1234/v1 --model qwen2.5-14b \
        --chapters 3

产物（默认写到 `<project>-report/`，可用 --out 指定）：
    report.html        中文 HTML 报告（含三章正文全文）
    metrics.json       每章字数/耗时/规则违规/AI 味/重复短语/对话/账本/降级
    chapters/NNNN.md   每章正文，便于人工读稿
    ledger.json        伏笔与账本快照

失败定位分三类：connection（连接）、format（模型输出格式）、pipeline（流水线）。
"""

from __future__ import annotations

import argparse
import html
import json
import os
import re
import sys
import time
import zipfile
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from . import __version__, api
from .domain import ChapterResult
from .engine.stages import DEFAULT_SEED, STAGES
from .errors import AinovelError
from .llm import probe
from .llm.roles import default_style_profile
from .quality import detector
from .quality import style as style_checks
from .store import bible
from .store.project import ProjectStore
from .util import atomic_write_json, atomic_write_text, count_cjk_words, read_text

CATEGORY_LABELS = {
    "": "无",
    "connection": "连接问题",
    "format": "模型输出格式问题",
    "pipeline": "流水线问题",
}
EXIT_CODES = {"": 0, "connection": 2, "format": 3, "pipeline": 4}
DEFAULT_WORDS_PER_CHAPTER = 1200
CONNECTION_MARKERS = ("auth", "network", "timeout", "connection", "refused", "401", "403")
FORMAT_MARKERS = ("invalidjson", "invalid_json", "invalid json", "缺少 beats", "草稿过短", "not json")
RETRY_MARKERS = ("retry", "retried", "repaired", "fallback", "revise_rejected", "revise_failed",
                 "segment_", "extract_")
_MODEL_SIZE_RE = re.compile(r"(\d+(?:\.\d+)?)\s*b(?![a-z])", re.IGNORECASE)


def model_size_billions(model: str) -> float:
    """从模型名里猜参数量（如 qwen2.5-3b → 3.0）；猜不到返回 0。"""
    match = _MODEL_SIZE_RE.search(str(model or ""))
    if not match:
        return 0.0
    try:
        return float(match.group(1))
    except ValueError:  # pragma: no cover - 正则已保证可转
        return 0.0


# --------------------------------------------------------------------------- 配置


def infer_provider(base_url: str) -> str:
    url = str(base_url or "").lower()
    if ":11434" in url or "/api/" in url or "/api" == url[-4:]:
        return "ollama"
    return "openai"


def build_roles(*, provider: str, base_url: str, model: str, api_key: str = "",
                api_key_env: str = "", temperature: float = 0.7,
                max_output: int = 6000, timeout: float = 180.0) -> Dict[str, Any]:
    """把自检用的单一 provider 铺到所有生成角色上。"""
    kind = probe.normalize_provider(provider)
    if kind == "mock":
        binding_provider = "mock"
    elif kind == "ollama":
        binding_provider = "ollama"
    else:
        binding_provider = "openai_compatible"
    roles = ("writer", "reviewer", "extractor", "style_detector", "summarizer", "architect")
    bindings = {}
    for role in roles:
        bindings[role] = {"bindings": [{
            "name": f"selftest-{role}",
            "provider": binding_provider,
            "model": model or f"mock-{role}",
            "base_url": base_url if binding_provider != "mock" else "",
            "api_key": api_key if binding_provider != "mock" else "",
            "api_key_env": api_key_env if binding_provider != "mock" else "",
            "temperature": temperature if role == "writer" else 0.2,
            "max_output": max_output,
            "timeout": timeout,
            "local": binding_provider != "openai_compatible",
            # 本地小模型单次输出偏短：主笔走分段写作（P0-3），其余角色保持单次
            "segment_mode": role == "writer" and binding_provider != "mock",
        }]}
    return {"schema_version": 1, "lock_local_after_policy": False,
            "max_attempts_per_binding": 1, "roles": bindings}


def build_retrieval(embed: Optional[Dict[str, Any]], llm_provider: str) -> Optional[Dict[str, Any]]:
    """把嵌入参数转成检索层覆盖配置；没配嵌入时返回 None（用项目默认 hash）。"""
    embed = dict(embed or {})
    provider = probe.normalize_provider(embed.get("provider") or "")
    if not provider or provider in ("hash", "mock", "none", "hybrid"):
        return None
    if not str(embed.get("model") or "").strip():
        return None
    interface = "ollama" if provider == "ollama" else "openai"
    return {"embedding": {
        "provider": "repo",
        "interface_format": interface,
        "base_url": str(embed.get("base_url") or ""),
        "model": str(embed.get("model") or ""),
        "api_key": str(embed.get("api_key") or ""),
        "api_key_env": str(embed.get("api_key_env") or ""),
    }}


def default_out_dir(project_dir: str) -> str:
    root = os.path.abspath(os.path.expanduser(project_dir)).rstrip(os.sep)
    return root + "-report"


def copy_committed_chapter(project_dir: str, out_dir: str, chapter: int) -> bool:
    """v0.7.9：把项目里已定稿的章节正文复制到自检输出目录，逐章复制不攒到最后。"""
    final = ProjectStore(project_dir).paths.final_md(chapter)
    if not os.path.exists(final):
        return False
    text = read_text(final).strip()
    if not text:
        return False
    directory = os.path.join(out_dir, "chapters")
    os.makedirs(directory, exist_ok=True)
    atomic_write_text(os.path.join(directory, f"{int(chapter):04d}.md"), text + "\n")
    return True


# --------------------------------------------------------------------------- 分类


def classify_failure(message: str = "", degraded: Optional[List[str]] = None) -> str:
    """按失败文本判断是连接、模型输出格式，还是流水线问题。"""
    blob = " ".join([str(message or ""), *[str(item) for item in (degraded or [])]]).lower()
    if not blob.strip():
        return ""
    if any(marker in blob for marker in FORMAT_MARKERS):
        return "format"
    if any(marker in blob for marker in CONNECTION_MARKERS):
        return "connection"
    return "pipeline"


def failure_hint(category: str) -> str:
    if category == "connection":
        return "先确认模型服务已启动、地址与 key 正确（设置页「测试连接」应显示成功）"
    if category == "format":
        return "模型能连上但输出不是约定 JSON：换更会写 JSON 的模型，或降低 temperature"
    if category == "pipeline":
        return ("模型与格式都正常，问题在生成/审校/账本环节：先看项目目录 "
                "outline/raw/<阶段>_attempt*.json（原始 prompt 与模型返回），"
                "再看 drafts/audit 与「降级记录」")
    return ""


# --------------------------------------------------------------------------- 指标


_PUNCT_RE = re.compile(r"[，。！？、；：“”‘’…—（）()《》〈〉\s·]")


def dialogue_stats(text: str) -> Dict[str, Any]:
    """对话长度分布：只看以引号开头的句子。"""
    sentences = [sentence for _start, _end, sentence in style_checks.split_sentences(text or "")]
    dialogue = [s.lstrip("“”\"'‘’「").strip() for s in sentences
                if s.strip().startswith(("“", "「", "\""))]
    lengths = [len(_PUNCT_RE.sub("", item)) for item in dialogue]
    lengths = [length for length in lengths if length > 0]
    total = len(sentences)
    return {
        "sentences": total,
        "dialogue_sentences": len(dialogue),
        "ratio": round(len(dialogue) / total, 4) if total else 0.0,
        "avg_len": round(sum(lengths) / len(lengths), 1) if lengths else 0.0,
        "max_len": max(lengths) if lengths else 0,
        "min_len": min(lengths) if lengths else 0,
    }


def ledger_snapshot(project_dir: str, chapter: int) -> Dict[str, Any]:
    """截至本章的伏笔与账本状态；损坏时返回 degraded 原因而不是抛异常。"""
    try:
        projection = bible.project_state(project_dir, chapter)
    except Exception as error:
        return {"degraded": f"{type(error).__name__}: {error}"}
    characters = list((projection.get("characters") or {}).values())
    threads = list((projection.get("threads") or {}).values())
    opened = [thread for thread in threads if thread.get("status") in ("open", "advanced")]
    closed = [thread for thread in threads if thread.get("status") not in ("open", "advanced")]
    overdue: List[Dict[str, Any]] = []
    for thread in opened:
        due = thread.get("due") or [None, None]
        due_by = due[1] if isinstance(due, list) and len(due) > 1 else None
        try:
            due_by = int(due_by)
        except (TypeError, ValueError):
            continue
        if chapter > due_by:
            overdue.append({"id": thread.get("id"), "title": thread.get("title"), "due_by": due_by})
    try:
        deltas = len(bible.load_deltas(project_dir, chapter))
    except Exception:  # 账本增量读不到不影响其它指标
        deltas = 0
    return {
        "characters": len(characters),
        "alive": sum(1 for item in characters if item.get("status") == "alive"),
        "threads_open": len(opened),
        "threads_closed": len(closed),
        "overdue": overdue,
        "deltas": deltas,
        "threads": [{"id": t.get("id"), "title": t.get("title"), "status": t.get("status"),
                     "due": t.get("due")} for t in threads],
    }


def chapter_metrics(project_dir: str, chapter: int, *, profile: Dict[str, Any],
                    result: Any) -> Dict[str, Any]:
    store = ProjectStore(project_dir)
    final = read_text(store.paths.final_md(chapter)).strip()
    draft = read_text(store.paths.draft_md(chapter)).strip()
    text = final or draft
    audit_issues: List[Any] = []
    audit_degraded: List[str] = []
    audit_error = ""
    if text:
        try:
            audit = api.audit_chapter(project_dir, chapter)
            audit_issues = list(audit.issues)
            audit_degraded = list(audit.degraded)
        except Exception as error:
            audit_error = f"{type(error).__name__}: {error}"
    rule_issues = [issue for issue in audit_issues if issue.kind == "rule"]
    style_issues = [issue for issue in audit_issues if issue.kind in ("style", "detect")]
    metrics = detector.measure(text, profile, audit_issues)
    degraded = list(getattr(result, "degraded", None) or [])
    # v0.7.5：文风检测超时/全部失败时不把规则分当结果（避免假分数参与均值）
    unavailable = [str(item) for item in list(degraded) + list(audit_degraded)
                   if "style_detect_unavailable" in str(item) or "style_detect_timeout" in str(item)]
    ai_score: Optional[int] = metrics.get("score")
    ai_status = "ok"
    ai_reason = ""
    if unavailable and text:
        ai_score = None
        ai_status = "unavailable"
        ai_reason = "文风检测不可用（超时/失败），未把规则分当结果"
    return {
        "chapter": chapter,
        "status": str(getattr(result, "status", "")),
        "committed": bool(getattr(result, "committed", False)),
        "patch_incomplete": bool(getattr(result, "patch_incomplete", False)),
        "words": count_cjk_words(text) if text else 0,
        "elapsed_ms": int(getattr(result, "elapsed_ms", 0) or 0),
        "cost_usd": float(getattr(result, "cost_usd", 0.0) or 0.0),
        "tokens": int(getattr(result, "tokens", 0) or 0),
        "calls": int(getattr(result, "calls", 0) or 0),
        "segments": int(getattr(result, "segments", 0) or 0),
        "needs_review": bool(getattr(result, "needs_review", False)),
        "review_codes": list(getattr(result, "review_codes", []) or []),
        "revisions": int(getattr(result, "revisions", 0) or 0),
        "message": str(getattr(result, "message", "") or ""),
        "rule_violations": {
            "blocker": sum(1 for issue in rule_issues if issue.severity == "blocker"),
            "major": sum(1 for issue in rule_issues if issue.severity == "major"),
            "minor": sum(1 for issue in rule_issues if issue.severity == "minor"),
            "total": len(rule_issues),
            "codes": sorted({issue.code for issue in rule_issues}),
        },
        "style_issues": len(style_issues),
        "ai_score": ai_score,
        "ai_score_status": ai_status,
        "ai_score_reason": ai_reason,
        "ai_level": metrics.get("level") if ai_score is not None else "unavailable",
        "style_metrics": metrics,
        "repeats": style_checks.repetition_report(text),
        "dialogue": dialogue_stats(text),
        "ledger": ledger_snapshot(project_dir, chapter),
        "degraded": degraded,
        "audit_degraded": audit_degraded,
        "audit_error": audit_error,
        "text": text,
    }


# --------------------------------------------------------------------------- 主流程


def _step(steps: List[Dict[str, Any]], name: str, ok: bool, *, elapsed_ms: int = 0,
          source: str = "", detail: Any = "") -> None:
    """记录一个步骤。v0.7.3：同名步骤只保留一条最终状态，不再先 True 后 False 重复。"""
    entry = {"name": name, "ok": bool(ok), "elapsed_ms": int(elapsed_ms),
             "source": source, "detail": detail}
    for index, existing in enumerate(steps):
        if existing.get("name") == name:
            entry["attempts"] = int(existing.get("attempts") or 1) + 1
            steps[index] = entry
            return
    steps.append(entry)


def _read_seed(seed_text: Optional[str], seed_file: str) -> str:
    if seed_text:
        return seed_text
    if seed_file:
        with open(seed_file, "r", encoding="utf-8") as handle:
            return handle.read()
    return DEFAULT_SEED


def run_selftest(
    project_dir: str,
    *,
    base_url: str = "",
    model: str = "",
    api_key: str = "",
    api_key_env: str = "",
    provider: str = "",
    chapters: int = 3,
    out_dir: str = "",
    seed_text: Optional[str] = None,
    seed_file: str = "",
    words_per_chapter: int = DEFAULT_WORDS_PER_CHAPTER,
    timeout: float = 180.0,
    embed: Optional[Dict[str, Any]] = None,
    on_event: Optional[Any] = None,
) -> Dict[str, Any]:
    """跑一次完整自检并落盘报告；返回结果 dict（不抛异常）。"""
    started = time.monotonic()
    started_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    project_dir = os.path.abspath(os.path.expanduser(project_dir))
    out_dir = os.path.abspath(os.path.expanduser(out_dir or default_out_dir(project_dir)))
    kind = probe.normalize_provider(provider) or (infer_provider(base_url) if base_url else "mock")
    chapters = max(1, int(chapters))

    result: Dict[str, Any] = {
        "version": __version__,
        "ok": False,
        "partial": False,
        "project_dir": project_dir,
        "out_dir": out_dir,
        "provider": {"kind": kind, "base_url": base_url, "model": model},
        "started_at": started_at,
        "finished_at": "",
        "elapsed_ms": 0,
        "steps": [],
        "connection": {},
        "embedding": {},
        "chapters": [],
        "totals": {},
        "degraded": [],
        "warnings": [],
        "sections": {"blocked": [], "degraded": [], "retries": []},
        "failure": {"category": "", "message": "", "hint": ""},
        "paths": {},
    }

    def emit(message: str) -> None:
        if on_event:
            try:
                on_event(message)
            except Exception:  # 回调异常不影响自检
                pass

    size = model_size_billions(model)
    if size and size < 7:
        result["warnings"].append(
            f"模型参数量约 {size:g}B（<7B）：章表将按 1–3 章分批生成，耗时会更长；"
            "长篇质量可能不足，仅提示，不阻断自检")
        emit(f"提示：{size:g}B 模型章表将按 1–3 章分批，耗时会更长（继续）")

    # 1) 连接预检：连不上就不必跑整条流水线
    emit("检查连接…")
    step_started = time.monotonic()
    if kind == "mock":
        connection = {"ok": True, "skipped": True, "message": "Mock 演示模式：不联网，直接跑离线流水线"}
    else:
        connection = probe.probe_chat(base_url=base_url, model=model, api_key=api_key,
                                      api_key_env=api_key_env, provider=kind, timeout=min(timeout, 60))
    result["connection"] = connection
    _step(result["steps"], "测试连接", bool(connection.get("ok")),
          elapsed_ms=int((time.monotonic() - step_started) * 1000),
          source="跳过" if connection.get("skipped") else "",
          detail=connection.get("content") or connection.get("message") or "")
    if not connection.get("ok"):
        category = "connection" if kind != "mock" else "pipeline"
        message = connection.get("message") or connection.get("hint") or "连接失败"
        result["failure"] = {"category": category, "message": message,
                             "hint": connection.get("hint") or failure_hint(category)}
        result["finished_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        result["elapsed_ms"] = int((time.monotonic() - started) * 1000)
        result["sections"] = _sections(result, message)
        result["paths"] = write_report(result, out_dir)
        result["paths"]["zip_path"] = zip_report(out_dir)
        atomic_write_json(os.path.join(out_dir, "metrics.json"), result)
        return result

    # 2) 嵌入预检（可选）
    if embed and probe.normalize_provider((embed or {}).get("provider") or "") not in (
            "", "hash", "mock", "none", "hybrid"):
        emit("检查嵌入…")
        step_started = time.monotonic()
        embedding = probe.probe_embedding(
            base_url=str(embed.get("base_url") or ""),
            model=str(embed.get("model") or ""),
            api_key=str(embed.get("api_key") or ""),
            api_key_env=str(embed.get("api_key_env") or ""),
            provider=str(embed.get("provider") or ""),
            timeout=min(timeout, 60),
        )
        result["embedding"] = embedding
        _step(result["steps"], "测试嵌入", bool(embedding.get("ok")),
              elapsed_ms=int((time.monotonic() - step_started) * 1000),
              detail=f"dim={embedding.get('dim')}" if embedding.get("ok") else embedding.get("message") or "")
        if not embedding.get("ok"):
            # 嵌入不可用不阻断正文写作，只记录降级
            result["degraded"].append(f"embedding_unavailable：{embedding.get('message') or embedding.get('hint')}")

    roles = build_roles(provider=kind, base_url=base_url, model=model, api_key=api_key,
                        api_key_env=api_key_env, timeout=timeout)
    retrieval = build_retrieval(embed, kind)

    # 3) 建项目（离线骨架，随后用真实角色重跑六个阶段）
    emit("初始化项目…")
    step_started = time.monotonic()
    try:
        api.create_project(project_dir, _read_seed(seed_text, seed_file), genre="悬疑",
                           chapters=chapters, words_per_chapter=words_per_chapter,
                           provider="mock", bootstrap=False)
        init_ok, init_detail = True, ""
    except Exception as error:
        init_ok, init_detail = False, f"{type(error).__name__}: {error}"
    _step(result["steps"], "初始化项目", init_ok,
          elapsed_ms=int((time.monotonic() - step_started) * 1000), detail=init_detail)
    if not init_ok:
        category = "pipeline"
        result["failure"] = {"category": category, "message": init_detail,
                             "hint": failure_hint(category)}
        result["finished_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        result["elapsed_ms"] = int((time.monotonic() - started) * 1000)
        result["sections"] = _sections(result, init_detail)
        result["paths"] = write_report(result, out_dir)
        result["paths"]["zip_path"] = zip_report(out_dir)
        atomic_write_json(os.path.join(out_dir, "metrics.json"), result)
        return result

    # 4) 种子 → 设定 → 章表（真实 architect 角色）
    raw_dir = os.path.join(project_dir, "outline", "raw")
    result["raw_dir"] = raw_dir
    failed_stage = ""
    failed_detail = ""
    for stage in STAGES:
        emit(f"生成阶段 {stage}…")
        step_started = time.monotonic()
        outcome: Dict[str, Any] = {}
        ok = False
        detail: Any = ""
        stage_failed_detail = ""
        try:
            outcome = api.run_stage(project_dir, stage, chapters=chapters,
                                    words_per_chapter=words_per_chapter, force=True,
                                    roles=roles)
            ok = True
            detail = outcome
        except Exception as error:
            detail = f"{type(error).__name__}: {error}"
        degraded = list((outcome or {}).get("degraded") or [])
        for item in degraded:
            result["degraded"].append(f"{stage}：{item}")
        if ok and kind != "mock" and str((outcome or {}).get("source") or "") != "llm":
            # 真实 provider 下阶段降级（如人物/章表退回模板）视为失败，不带着占位继续写
            ok = False
            stage_failed_detail = (f"阶段降级为 {outcome.get('source')}："
                                   + ("；".join(degraded)[:200] or "模型输出不完整"))
        # 同一阶段只记一条最终状态（v0.7.3）
        _step(result["steps"], f"阶段·{stage}", ok,
              elapsed_ms=int((time.monotonic() - step_started) * 1000),
              source=str((outcome or {}).get("source") or ""),
              detail=(stage_failed_detail
                      or ("；".join(degraded) if degraded else detail)))
        if not ok:
            failed_stage, failed_detail = stage, str(stage_failed_detail or detail)
            break

    if failed_stage:
        # v0.7.2：阶段失败直接终止，绝不带着 init 占位章表去写正文
        message = f"阶段 {failed_stage} 失败：{failed_detail}"
        result["failure"] = {"category": "pipeline", "message": message,
                             "hint": failure_hint("pipeline")}
        result["degraded"].append(f"stage_failed:{failed_stage}：{failed_detail[:200]}")
        # v0.7.3：失败报告指向原始 prompt/返回目录，而不是空的 drafts/audit
        result["degraded"].append(f"raw_dir:{raw_dir}")
        emit(f"阶段 {failed_stage} 失败，终止自检（未写任何章节）；原始输出见 {raw_dir}")
        result["finished_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        result["elapsed_ms"] = int((time.monotonic() - started) * 1000)
        result["sections"] = _sections(result, message)
        result["paths"] = write_report(result, out_dir)
        result["paths"]["zip_path"] = zip_report(out_dir)
        atomic_write_json(os.path.join(out_dir, "metrics.json"), result)
        return result

    # 5) 三章定稿
    emit(f"写 {chapters} 章…")
    step_started = time.monotonic()
    report = None
    run_error = ""
    os.makedirs(os.path.join(out_dir, "chapters"), exist_ok=True)

    def _on_chapter(chapter_result: Any) -> None:
        # v0.7.9：每章 commit 后立即复制，后续章节崩了也不丢已提交正文
        if getattr(chapter_result, "committed", False):
            copy_committed_chapter(project_dir, out_dir, int(chapter_result.chapter))

    try:
        report = api.run(project_dir, chapters=list(range(1, chapters + 1)), resume=False,
                         roles=roles, retrieval=retrieval, on_event=on_event,
                         continue_on_failure=True, on_chapter=_on_chapter)
    except Exception as error:
        run_error = f"{type(error).__name__}: {error}"
    # 兜底再扫一遍：异常路径/续跑路径都可能已经有定稿章节
    committed_copied = [chapter for chapter in range(1, chapters + 1)
                        if copy_committed_chapter(project_dir, out_dir, chapter)]
    run_ok = bool(report and not report.stopped_reason and not run_error)
    _step(result["steps"], "章节定稿", run_ok,
          elapsed_ms=int((time.monotonic() - step_started) * 1000),
          detail=run_error or (getattr(report, "stopped_reason", "") if report else ""))
    if report:
        for chapter_result in report.chapters:
            for item in getattr(chapter_result, "degraded", None) or []:
                result["degraded"].append(f"第 {chapter_result.chapter} 章：{item}")

    # 6) 指标
    store = ProjectStore(project_dir)
    profile = store.style_profile() or default_style_profile()
    results_by_chapter = {int(item.chapter): item for item in (report.chapters if report else [])}
    emit("统计指标…")
    for chapter in range(1, chapters + 1):
        chapter_result = results_by_chapter.get(chapter)
        if chapter_result is None:
            if chapter not in committed_copied:
                continue
            # v0.7.9：后续章节崩了，报告仍保留已定稿章节
            chapter_result = ChapterResult(
                chapter=chapter, status="committed", committed=True,
                message="已提交；后续章节失败，自检保留本章结果")
        result["chapters"].append(chapter_metrics(project_dir, chapter, profile=profile,
                                                  result=chapter_result))

    texts = [item for item in result["chapters"] if item["words"] > 0]
    result["totals"] = {
        "chapters": len(result["chapters"]),
        "target": chapters,
        "committed": sum(1 for item in result["chapters"] if item["committed"]),
        "words": sum(item["words"] for item in result["chapters"]),
        "elapsed_ms": int((time.monotonic() - started) * 1000),
        "cost_usd": round(sum(item["cost_usd"] for item in result["chapters"]), 8),
        "rule_violations": sum(item["rule_violations"]["total"] for item in texts),
        "ai_score_avg": (
            round(sum(int(item["ai_score"]) for item in texts
                      if isinstance(item.get("ai_score"), (int, float))) /
                  max(1, sum(1 for item in texts if isinstance(item.get("ai_score"), (int, float)))), 1)
            if any(isinstance(item.get("ai_score"), (int, float)) for item in texts) else None
        ),
        "ai_score_unavailable": sum(1 for item in texts
                                    if item.get("ai_score_status") == "unavailable"),
        "tokens": sum(int(item.get("tokens") or 0) for item in result["chapters"]),
        "calls": sum(int(item.get("calls") or 0) for item in result["chapters"]),
        "segments": sum(int(item.get("segments") or 0) for item in result["chapters"]),
        "needs_review": sum(1 for item in result["chapters"] if item.get("needs_review")),
        "degraded": len(result["degraded"]),
    }

    stopped = getattr(report, "stopped_reason", "") if report else ""
    result["ok"] = bool(run_ok and len(texts) == chapters
                        and all(item["committed"] for item in result["chapters"]))
    # v0.7.9：有章节已定稿但整轮没完成 → 报告标「部分完成」，已提交正文照常交付
    result["partial"] = bool(not result["ok"] and result["totals"]["committed"] > 0)
    if result["partial"]:
        result["warnings"].append(
            f"部分完成：{result['totals']['committed']}/{chapters} 章已定稿，"
            "其余章节失败，已保留已提交正文")
    if not result["ok"]:
        category = classify_failure(run_error or stopped, result["degraded"])
        category = category or "pipeline"
        result["failure"] = {
            "category": category,
            "message": run_error or stopped or "有章节没有完成定稿",
            "hint": failure_hint(category),
        }
    result["finished_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    result["elapsed_ms"] = int((time.monotonic() - started) * 1000)
    result["sections"] = _sections(result, run_error or stopped)
    emit("生成报告…")
    result["paths"] = write_report(result, out_dir)
    try:
        result["paths"]["zip_path"] = zip_report(out_dir)
        atomic_write_json(os.path.join(out_dir, "metrics.json"), result)
    except Exception as error:  # 打包失败不影响报告本身
        result["paths"]["zip_path"] = ""
        result["degraded"].append(f"zip_failed:{type(error).__name__}: {error}")
        result["sections"] = _sections(result, run_error or stopped)
        write_report(result, out_dir)
    return result


def _sections(result: Dict[str, Any], stopped: str) -> Dict[str, List[str]]:
    """把结果拆成「阻塞 / 降级 / 重试」三节，便于两轮自检对比。"""
    blocked: List[str] = []
    if stopped:
        blocked.append(f"运行中止：{stopped}")
    for item in result.get("chapters") or []:
        chapter = item.get("chapter")
        if not item.get("committed"):
            blocked.append(f"第 {chapter} 章未提交（{item.get('status') or 'unknown'}）："
                           f"{item.get('message') or ''}".rstrip("："))
        elif item.get("needs_review"):
            codes = "、".join(item.get("review_codes") or []) or "文风提示"
            blocked.append(f"第 {chapter} 章已提交，但需复核：{codes}")
    degraded = [str(item) for item in (result.get("degraded") or [])]
    retries = [item for item in degraded
               if any(marker in item.lower() for marker in RETRY_MARKERS)]
    return {"blocked": blocked, "degraded": degraded, "retries": retries}


# --------------------------------------------------------------------------- 报告


def _esc(value: Any) -> str:
    return html.escape(str(value if value is not None else ""))


def _paragraphs(text: str) -> str:
    blocks = [block.strip() for block in re.split(r"\n\s*\n", text or "") if block.strip()]
    if not blocks:
        return "<p class=\"muted\">（无正文）</p>"
    return "\n".join(f"<p>{_esc(block)}</p>" for block in blocks)


def build_report_html(result: Dict[str, Any]) -> str:
    failure = result.get("failure") or {}
    category = failure.get("category") or ""
    provider = result.get("provider") or {}
    connection = result.get("connection") or {}
    totals = result.get("totals") or {}

    rows = []
    for item in result.get("chapters") or []:
        ledger = item.get("ledger") or {}
        # v0.7.6：只保留一套带段号的复读清单，不再叠加 6-gram 词频
        repeats = item.get("repeats") or []
        repeated = "；".join(
            f"{row.get('text')}（第{int(row.get('paragraph') or 0) + 1}段）"
            for row in repeats[:5]) or "—"
        if isinstance(item.get("ai_score"), (int, float)):
            ai_cell = f"{item['ai_score']}（{_esc(item['ai_level'])}）"
        else:
            ai_cell = "不可用（超时）"
        rows.append(
            "<tr>"
            f"<td>{item['chapter']}</td>"
            f"<td>{'成功' if item['committed'] else '未完成'}</td>"
            f"<td>{item['words']}</td>"
            f"<td>{item['elapsed_ms']}</td>"
            f"<td>{item.get('segments', 0)} 段 / {item.get('tokens', 0)} tok</td>"
            f"<td>{item['rule_violations']['total']}</td>"
            f"<td>{item['style_issues']}</td>"
            f"<td>{ai_cell}</td>"
            f"<td>{_esc(repeated)}</td>"
            f"<td>{item['dialogue']['dialogue_sentences']}/{item['dialogue']['sentences']}"
            f"（均 {item['dialogue']['avg_len']} 字）</td>"
            f"<td>开 {ledger.get('threads_open', '—')} / 闭 {ledger.get('threads_closed', '—')}"
            f" / 逾期 {len(ledger.get('overdue') or [])}</td>"
            "</tr>"
        )
    chapter_rows = "\n".join(rows) or "<tr><td colspan=\"11\">没有跑出章节</td></tr>"

    step_rows = "\n".join(
        "<tr>"
        f"<td>{_esc(step.get('name'))}</td>"
        f"<td>{'通过' if step.get('ok') else '失败'}</td>"
        f"<td>{_esc(step.get('source'))}</td>"
        f"<td>{step.get('elapsed_ms')} ms</td>"
        f"<td><code>{_esc(step.get('detail'))[:400]}</code></td>"
        "</tr>"
        for step in result.get("steps") or []
    )

    degraded_rows = "\n".join(
        f"<li>{_esc(item)}</li>" for item in (result.get("degraded") or [])
    ) or "<li class=\"muted\">没有降级记录</li>"

    ledger_rows = []
    for item in result.get("chapters") or []:
        ledger = item.get("ledger") or {}
        threads = ledger.get("threads") or []
        thread_text = "；".join(
            f"{thread.get('id')} {thread.get('title')}（{thread.get('status')}）"
            for thread in threads
        ) or "—"
        ledger_rows.append(
            "<tr>"
            f"<td>{item['chapter']}</td>"
            f"<td>{ledger.get('characters', '—')}</td>"
            f"<td>{ledger.get('deltas', '—')}</td>"
            f"<td>{'是' if item.get('patch_incomplete') else '否'}</td>"
            f"<td>{_esc(thread_text)}</td>"
            "</tr>"
        )
    ledger_table = "\n".join(ledger_rows) or "<tr><td colspan=\"5\">—</td></tr>"

    chapter_sections = "\n".join(
        f"<h3>第 {item['chapter']} 章（{item['words']} 字 · {item['elapsed_ms']} ms）</h3>\n"
        f"<div class=\"body\">{_paragraphs(item.get('text') or '')}</div>"
        for item in result.get("chapters") or []
    ) or "<p class=\"muted\">没有正文</p>"

    verdict_class = "ok" if result.get("ok") else "bad"
    if result.get("ok"):
        verdict_text = "通过"
    elif result.get("partial"):
        verdict_text = (f"部分完成（{totals.get('committed', 0)}/{totals.get('target', 0)} 章已定稿，"
                        "已保留已提交正文）")
    else:
        verdict_text = f"未通过 · {CATEGORY_LABELS.get(category, category)}"
    failure_block = ""
    if not result.get("ok"):
        raw_dir = str(result.get("raw_dir") or "")
        raw_line = (f"<p>原始 prompt 与模型返回：<code>{_esc(raw_dir)}</code></p>"
                    if raw_dir else "")
        failure_block = (
            f"<div class=\"box bad\"><b>失败定位：{_esc(CATEGORY_LABELS.get(category, category))}</b>"
            f"<p>{_esc(failure.get('message') or '')}</p>"
            f"<p class=\"muted\">排查建议：{_esc(failure.get('hint') or '')}</p>"
            f"{raw_line}</div>"
        )

    connection_text = "跳过（Mock 演示）" if connection.get("skipped") else (
        f"成功 · {connection.get('model')} · {connection.get('latency_ms')} ms · "
        f"返回「{connection.get('content')}」" if connection.get("ok") else
        f"失败 · {connection.get('error_type') or ''} "
        f"{('HTTP ' + str(connection.get('http_status'))) if connection.get('http_status') else ''}"
        f" · {connection.get('message') or ''}"
    )

    warnings = result.get("warnings") or []
    warnings_block = ""
    if warnings:
        warnings_block = (
            '<div class="box warn"><b>提示</b><ul>'
            + "".join(f"<li>{_esc(item)}</li>" for item in warnings)
            + "</ul></div>"
        )
    sections = result.get("sections") or {}

    def _section_items(items: Any, empty: str) -> str:
        rows = "".join(f"<li>{_esc(item)}</li>" for item in (items or []))
        return rows or f'<li class="muted">{empty}</li>'

    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<title>AINovel 自检报告 v{_esc(result.get('version'))}</title>
<style>
  :root {{ color-scheme: light; }}
  body {{ font-family: -apple-system, "PingFang SC", "Microsoft YaHei", sans-serif;
         margin: 0 auto; max-width: 1100px; padding: 28px 20px 80px; color: #1f2328;
         background: #f6f7f9; line-height: 1.7; }}
  h1 {{ font-size: 26px; margin: 0 0 4px; }}
  h2 {{ font-size: 19px; margin: 34px 0 10px; border-left: 4px solid #2f6fed; padding-left: 10px; }}
  h3 {{ font-size: 16px; margin: 22px 0 8px; }}
  .muted {{ color: #5f6670; }}
  .box {{ background: #fff; border: 1px solid #d8dce2; border-radius: 10px; padding: 14px 16px; }}
  .box.ok {{ border-left: 5px solid #2e7d32; }}
  .box.bad {{ border-left: 5px solid #c0392b; }}
  .box.warn {{ border-left: 5px solid #b26a00; background: #fff8e6; margin-top: 12px; }}
  table {{ width: 100%; border-collapse: collapse; background: #fff; font-size: 13px; }}
  th, td {{ border-bottom: 1px solid #e3e6ea; padding: 7px 8px; text-align: left; vertical-align: top; }}
  th {{ background: #eef0f3; font-weight: 600; }}
  code {{ font-size: 12px; color: #4a5160; word-break: break-all; }}
  .body p {{ margin: 0 0 12px; text-indent: 2em; }}
  .verdict {{ display: inline-block; padding: 2px 10px; border-radius: 999px; font-weight: 700; }}
  .verdict.ok {{ background: #e6f4ea; color: #2e7d32; }}
  .verdict.bad {{ background: #fdecea; color: #c0392b; }}
</style>
</head>
<body>
<h1>AINovel 一键自检报告</h1>
<p class="muted">版本 v{_esc(result.get('version'))} · 开始 {_esc(result.get('started_at'))} ·
结束 {_esc(result.get('finished_at'))} · 总耗时 {result.get('elapsed_ms')} ms</p>
<p>结论：<span class="verdict {verdict_class}">{_esc(verdict_text)}</span></p>
{failure_block}

<h2>一、连接与配置</h2>
<div class="box">
  <p>Provider：{_esc(provider.get('kind'))}　模型：{_esc(provider.get('model') or '（未填）')}　
     地址：{_esc(provider.get('base_url') or '（未填）')}</p>
  <p>测试连接：{_esc(connection_text)}</p>
  <p>章数：{totals.get('chapters', 0)}　成功：{totals.get('committed', 0)}　
     总字数：{totals.get('words', 0)}　规则违规：{totals.get('rule_violations', 0)}　
     平均 AI 味：{totals.get('ai_score_avg') if totals.get('ai_score_avg') is not None else '不可用（超时）'}</p>
</div>
{warnings_block}

<h2>二、运行步骤</h2>
<table>
<tr><th>步骤</th><th>结果</th><th>来源</th><th>耗时</th><th>详情</th></tr>
{step_rows}
</table>

<h2>三、每章指标</h2>
<table>
<tr><th>章</th><th>状态</th><th>字数</th><th>耗时(ms)</th><th>分段 / tokens</th><th>规则违规</th><th>文风问题</th>
<th>AI 味</th><th>复读（带段号）</th><th>对话句/总句</th><th>伏笔</th></tr>
{chapter_rows}
</table>

<h2>四、伏笔与账本</h2>
<table>
<tr><th>章</th><th>人物数</th><th>增量条数</th><th>增量不完整</th><th>伏笔状态</th></tr>
{ledger_table}
</table>

<h2>五、阻塞 / 降级 / 重试</h2>
<h3>阻塞</h3>
<ul>{_section_items(sections.get("blocked"), "没有阻塞项")}</ul>
<h3>降级记录</h3>
<ul>{degraded_rows}</ul>
<h3>重试</h3>
<ul>{_section_items(sections.get("retries"), "本轮没有重试记录")}</ul>

<h2>六、正文全文</h2>
{chapter_sections}
</body>
</html>
"""


def write_report(result: Dict[str, Any], out_dir: str) -> Dict[str, str]:
    """落盘 metrics.json / report.html / chapters/*.md / ledger.json。"""
    os.makedirs(out_dir, exist_ok=True)
    chapters_dir = os.path.join(out_dir, "chapters")
    os.makedirs(chapters_dir, exist_ok=True)
    for item in result.get("chapters") or []:
        text = (item.get("text") or "").strip()
        if text:
            atomic_write_text(os.path.join(chapters_dir, f"{int(item['chapter']):04d}.md"),
                              text + "\n")
    metrics_path = os.path.join(out_dir, "metrics.json")
    atomic_write_json(metrics_path, result)
    ledger_path = os.path.join(out_dir, "ledger.json")
    atomic_write_json(ledger_path, {
        "generated_at": result.get("finished_at"),
        "chapters": [
            {"chapter": item["chapter"], "ledger": item.get("ledger") or {},
             "patch_incomplete": bool(item.get("patch_incomplete"))}
            for item in (result.get("chapters") or [])
        ],
    })
    report_path = os.path.join(out_dir, "report.html")
    atomic_write_text(report_path, build_report_html(result))
    return {
        "report": report_path,
        "metrics": metrics_path,
        "ledger": ledger_path,
        "chapters": chapters_dir,
    }


def zip_report(out_dir: str) -> str:
    """把整个自检目录压成同级 zip，方便回传。"""
    root = os.path.abspath(os.path.expanduser(out_dir)).rstrip(os.sep)
    parent = os.path.dirname(root)
    zip_path = os.path.join(parent, os.path.basename(root) + ".zip")
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as archive:
        for directory, _dirs, files in os.walk(root):
            for name in files:
                full = os.path.join(directory, name)
                archive.write(full, os.path.relpath(full, parent))
    return zip_path


# --------------------------------------------------------------------------- CLI


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m ainovel.selftest",
        description="AINovel 一键自检：真实 provider 跑「种子→设定→章表→3 章定稿」并生成报告",
    )
    parser.add_argument("--project", required=True, help="新建的项目目录（不能已有 project.json）")
    parser.add_argument("--chapters", type=int, default=3, help="章数，默认 3")
    parser.add_argument("--base-url", default="", help="OpenAI 兼容地址或 Ollama 地址")
    parser.add_argument("--model", default="", help="模型名")
    parser.add_argument("--api-key", default="", help="云端 key（本地可留空）")
    parser.add_argument("--api-key-env", default="", help="从环境变量读 key")
    parser.add_argument("--provider", default="", help="openai | ollama | mock（默认按 base_url 推断）")
    parser.add_argument("--embed-base-url", default="")
    parser.add_argument("--embed-model", default="")
    parser.add_argument("--embed-api-key", default="")
    parser.add_argument("--embed-provider", default="")
    parser.add_argument("--seed", default="", help="故事种子文件（txt/md）；不填用内置示例")
    parser.add_argument("--words", type=int, default=DEFAULT_WORDS_PER_CHAPTER, help="每章目标字数")
    parser.add_argument("--out", default="", help="报告目录；默认 <project>-report")
    parser.add_argument("--timeout", type=float, default=180.0)
    parser.add_argument("--version", action="version", version=f"ainovel.selftest {__version__}")
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    embed = None
    if args.embed_model or args.embed_provider:
        embed = {
            "provider": args.embed_provider or infer_provider(args.embed_base_url or args.base_url),
            "base_url": args.embed_base_url or args.base_url,
            "model": args.embed_model,
            "api_key": args.embed_api_key or args.api_key,
        }
    result = run_selftest(
        args.project,
        base_url=args.base_url,
        model=args.model,
        api_key=args.api_key,
        api_key_env=args.api_key_env,
        provider=args.provider,
        chapters=args.chapters,
        out_dir=args.out,
        seed_file=args.seed,
        words_per_chapter=args.words,
        timeout=args.timeout,
        embed=embed,
        on_event=lambda message: print(f"[selftest] {message}", file=sys.stderr, flush=True),
    )
    summary = {
        "ok": result["ok"],
        "failure": result["failure"],
        "warnings": result.get("warnings") or [],
        "totals": result["totals"],
        "paths": result["paths"],
        "elapsed_ms": result["elapsed_ms"],
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    if result["paths"].get("report"):
        print(f"HTML 报告：{result['paths']['report']}", file=sys.stderr)
    if result["ok"]:
        return 0
    category = (result.get("failure") or {}).get("category") or "pipeline"
    return EXIT_CODES.get(category, 4)


if __name__ == "__main__":
    raise SystemExit(main())
