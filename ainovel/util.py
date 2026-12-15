# ainovel/util.py
# -*- coding: utf-8 -*-
"""通用小工具：原子写、JSON 读写、哈希、token 估算、时间。"""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import time
from datetime import datetime
from typing import Any, Dict, Optional

_CJK_RE = re.compile(r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af\uf900-\ufaff]")

# 落盘统计：测试与界面可读取；满足「记录耗时」
WRITE_STATS: Dict[str, float] = {"writes": 0, "fsyncs": 0, "write_ms": 0.0, "fsync_ms": 0.0}


def fsync_enabled() -> bool:
    """默认批量/延迟落盘；AINOVEL_FSYNC=1 时每次写入都 fsync。"""
    return os.environ.get("AINOVEL_FSYNC", "").strip().lower() in ("1", "true", "yes", "on")


def write_stats() -> Dict[str, float]:
    return dict(WRITE_STATS)


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def ensure_dir(path: str) -> str:
    os.makedirs(path, exist_ok=True)
    return path


def atomic_write_text(path: str, text: str) -> None:
    """临时文件 + os.replace；默认不逐次 fsync，AINOVEL_FSYNC=1 时强制。"""
    directory = os.path.dirname(os.path.abspath(path))
    ensure_dir(directory)
    fd, tmp = tempfile.mkstemp(dir=directory, prefix=".tmp-", suffix=".part")
    started = time.perf_counter()
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            WRITE_STATS["write_ms"] += (time.perf_counter() - started) * 1000.0
            if fsync_enabled():
                fsync_started = time.perf_counter()
                os.fsync(f.fileno())
                WRITE_STATS["fsync_ms"] += (time.perf_counter() - fsync_started) * 1000.0
                WRITE_STATS["fsyncs"] += 1
        os.replace(tmp, path)
        WRITE_STATS["writes"] += 1
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def atomic_write_json(path: str, data: Any) -> None:
    atomic_write_text(path, json.dumps(data, ensure_ascii=False, indent=2) + "\n")


def read_text(path: str, default: str = "") -> str:
    try:
        with open(path, "r", encoding="utf-8") as f:
            return f.read()
    except (FileNotFoundError, OSError):
        return default


def read_json(path: str, default: Any = None) -> Any:
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, OSError, json.JSONDecodeError):
        return default


def sha1_of(*parts: Any) -> str:
    h = hashlib.sha1()
    for part in parts:
        if not isinstance(part, str):
            part = json.dumps(part, ensure_ascii=False, sort_keys=True, default=str)
        h.update(part.encode("utf-8"))
        h.update(b"\x00")
    return h.hexdigest()


def stable_hash(obj: Any) -> str:
    return sha1_of(json.dumps(obj, ensure_ascii=False, sort_keys=True, default=str))


def estimate_tokens(text: str) -> int:
    """中文按 字数×1.5，其他按字符数/4，统一 ×1.05。只用于预算。"""
    if not text:
        return 0
    cjk = len(_CJK_RE.findall(text))
    other = max(0, len(text) - cjk)
    return int((cjk * 1.5 + other / 4.0) * 1.05) + 1


def count_cjk_words(text: str) -> int:
    """中文“字数”统计：汉字 + 非空白标点以外字符，粗略等同于写作习惯的字数。"""
    if not text:
        return 0
    return len(re.sub(r"\s+", "", text))


def truncate_to_tokens(text: str, max_tokens: int) -> str:
    """按估算 token 截断文本（保留前部），用于非关键分区裁剪。"""
    if max_tokens <= 0 or not text:
        return ""
    if estimate_tokens(text) <= max_tokens:
        return text
    # 中文字符 ≈ 1.575 token，保守按 1.5 折算
    keep_chars = max(1, int(max_tokens / 1.5))
    if keep_chars >= len(text):
        return text
    cut = text[:keep_chars]
    # 尽量在句子边界收尾
    for sep in ("。", "！", "？", "\n"):
        idx = cut.rfind(sep)
        if idx >= keep_chars * 0.6:
            return cut[: idx + 1] + "…"
    return cut + "…"


def first_json_object(text: str) -> Optional[dict]:
    """从模型回复里提取第一个 JSON 对象（容忍 ```json 包裹与前后寒暄）。"""
    if not text:
        return None
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```[a-zA-Z]*\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned).strip()
    try:
        data = json.loads(cleaned)
        return data if isinstance(data, dict) else None
    except json.JSONDecodeError:
        pass
    start = cleaned.find("{")
    while start != -1:
        depth = 0
        in_str = False
        escape = False
        for i in range(start, len(cleaned)):
            ch = cleaned[i]
            if in_str:
                if escape:
                    escape = False
                elif ch == "\\":
                    escape = True
                elif ch == '"':
                    in_str = False
                continue
            if ch == '"':
                in_str = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    try:
                        data = json.loads(cleaned[start : i + 1])
                    except json.JSONDecodeError:
                        break
                    return data if isinstance(data, dict) else None
        start = cleaned.find("{", start + 1)
    return None


def strip_markdown_headings(text: str) -> str:
    """正文里出现 markdown 标题属于格式违规，直接清理。"""
    lines = []
    for line in (text or "").splitlines():
        if re.match(r"^\s{0,3}#{1,6}\s+", line):
            line = re.sub(r"^\s{0,3}#{1,6}\s+", "", line)
        if re.match(r"^\s*```", line):
            continue
        lines.append(line)
    return "\n".join(lines)
