# ainovel/cli.py
# -*- coding: utf-8 -*-
"""命令行入口：python -m ainovel.cli <command> ...

示例：
    python -m ainovel.cli init    --project tmp/demo --seed fixtures/demo_seed.md
    python -m ainovel.cli run     --project tmp/demo --chapters 1-3 --provider mock
    python -m ainovel.cli context --project tmp/demo --chapter 3 --manifest
    python -m ainovel.cli audit   --project tmp/demo --chapter 3
    python -m ainovel.cli cost    --project tmp/demo --estimate --chapters 4-10
"""

from __future__ import annotations

import argparse
import json
import sys
from typing import Any, Dict

from . import __version__, api
from .errors import AinovelError


def _print(data: Any) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2))


def _load_seed(path: str) -> str:
    with open(path, "r", encoding="utf-8") as f:
        return f.read()


def _event_printer(verbose: bool):
    quiet_types = {"model_call"}

    def handler(event: Dict[str, Any]) -> None:
        if not verbose and event.get("type") in quiet_types:
            return
        print(json.dumps(event, ensure_ascii=False), file=sys.stderr, flush=True)

    return handler


def cmd_init(args: argparse.Namespace) -> int:
    seed = _load_seed(args.seed) if args.seed else None
    result = api.create_project(
        args.project,
        seed,
        genre=args.genre,
        chapters=args.count,
        words_per_chapter=args.words,
        provider=args.provider,
        force=args.force,
        demo=args.demo,
    )
    _print(result)
    return 0


def cmd_run(args: argparse.Namespace) -> int:
    report = api.run(
        args.project,
        chapters=args.chapters,
        resume=not args.no_resume,
        provider=args.provider,
        stop_after=args.stop_after,
        guidance=args.guidance or "",
        on_event=_event_printer(args.verbose),
    )
    _print(report.to_dict())
    return 0 if not report.stopped_reason else 3


def cmd_context(args: argparse.Namespace) -> int:
    pack = api.build_context(args.project, args.chapter, budget=args.window)
    if args.manifest or args.json:
        _print(pack.manifest())
        return 0
    print(f"第 {args.chapter} 章上下文：{pack.total_tokens} tokens / target {pack.budget.get('target')}")
    for section in pack.sections:
        print(f"- {section.priority} {section.name:<10} {section.tokens:>6} tokens"
              f"{' [trimmed]' if section.trimmed else ''}{' [pinned]' if section.pinned else ''}")
    if pack.dropped:
        print("  丢弃：" + ", ".join(item["name"] for item in pack.dropped))
    if pack.degraded:
        print("  降级：" + "；".join(pack.degraded))
    return 0


def cmd_audit(args: argparse.Namespace) -> int:
    report = api.audit_chapter(args.project, args.chapter)
    _print(report.to_dict())
    return 0 if not report.blocking_issues else 4


def cmd_cost(args: argparse.Namespace) -> int:
    if args.estimate:
        _print(api.estimate(args.project, args.chapters))
    else:
        _print(api.cost_report(args.project))
    return 0


def cmd_plan(args: argparse.Namespace) -> int:
    _print(
        api.run_stage(
            args.project,
            args.stage,
            chapters=args.count,
            words_per_chapter=args.words,
            genre=args.genre,
            force=args.force,
            provider=args.provider,
            use_llm=not args.offline,
        )
    )
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    _print(api.status(args.project))
    return 0


def cmd_index(args: argparse.Namespace) -> int:
    if args.status:
        _print(api.index_status_api(args.project))
    else:
        _print(api.rebuild_index_api(args.project))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="ainovel", description=f"ainovel v{__version__} 无 GUI 生成引擎")
    parser.add_argument("--version", action="version", version=f"ainovel {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    init = sub.add_parser("init", help="初始化项目（S1–S6 + 设定库）")
    init.add_argument("--project", required=True)
    init.add_argument("--seed", help="故事种子文件（txt/md）")
    init.add_argument("--genre", default="悬疑")
    init.add_argument("--count", type=int, default=3, help="章表章数")
    init.add_argument("--words", type=int, default=1200, help="每章目标字数")
    init.add_argument("--provider", default="mock", help="mock | local | cloud | 具体 binding 名")
    init.add_argument("--demo", action="store_true",
                      help="显式离线示例项目：允许内置示例人物/地点（仅限临时目录）")
    init.add_argument("--force", action="store_true")
    init.set_defaults(func=cmd_init)

    run = sub.add_parser("run", help="按章跑单章闭环")
    run.add_argument("--project", required=True)
    run.add_argument("--chapters", default="", help="例如 1-3 或 1,3,5（默认全部待写章）")
    run.add_argument("--provider", default=None, help="mock | local | cloud | binding 名")
    run.add_argument("--no-resume", action="store_true", help="忽略断点，强制重跑")
    run.add_argument("--stop-after", default=None, choices=["context", "plan", "draft", "audit", "revise"])
    run.add_argument("--guidance", default="", help="本次写作的额外指导")
    run.add_argument("--verbose", action="store_true", help="打印每次模型调用事件")
    run.set_defaults(func=cmd_run)

    context = sub.add_parser("context", help="查看本章上下文与 manifest")
    context.add_argument("--project", required=True)
    context.add_argument("--chapter", type=int, required=True)
    context.add_argument("--manifest", action="store_true", help="输出完整 manifest JSON")
    context.add_argument("--json", action="store_true", help="同 --manifest")
    context.add_argument("--window", type=int, default=None, help="覆盖 context_window")
    context.set_defaults(func=cmd_context)

    audit = sub.add_parser("audit", help="对现有草稿跑规则+文风检查")
    audit.add_argument("--project", required=True)
    audit.add_argument("--chapter", type=int, required=True)
    audit.set_defaults(func=cmd_audit)

    cost = sub.add_parser("cost", help="成本与耗时")
    cost.add_argument("--project", required=True)
    cost.add_argument("--estimate", action="store_true")
    cost.add_argument("--chapters", default="", help="估算范围，例如 4-10")
    cost.set_defaults(func=cmd_cost)

    plan = sub.add_parser("plan", help="单独重跑反向扩写某阶段")
    plan.add_argument("--project", required=True)
    plan.add_argument("--stage", required=True,
                      choices=["seed", "premise", "cast", "world", "volume_outline", "chapter_table"])
    plan.add_argument("--count", type=int, default=3)
    plan.add_argument("--words", type=int, default=1200)
    plan.add_argument("--genre", default="悬疑")
    plan.add_argument("--provider", default=None, help="mock | local | cloud | binding 名")
    plan.add_argument("--offline", action="store_true", help="不调用模型，只用确定性模板")
    plan.add_argument("--force", action="store_true")
    plan.set_defaults(func=cmd_plan)

    index = sub.add_parser("index", help="索引维护（向量 + 关键词）")
    index.add_argument("--project", required=True)
    index.add_argument("--rebuild", action="store_true", help="全量重建三个集合")
    index.add_argument("--status", action="store_true", help="查看后端、签名与各集合条数")
    index.set_defaults(func=cmd_index)

    status = sub.add_parser("status", help="项目进度与统计")
    status.add_argument("--project", required=True)
    status.set_defaults(func=cmd_status)

    return parser


def main(argv: Any = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except AinovelError as error:
        print(json.dumps(error.to_dict(), ensure_ascii=False, indent=2), file=sys.stderr)
        return 2
    except FileNotFoundError as error:
        print(json.dumps({"error": "FileNotFoundError", "message": str(error)}, ensure_ascii=False),
              file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
