# ainovel/quality/style.py
# -*- coding: utf-8 -*-
"""规则级文风检查（零成本、可离线、可定位到段落）。

检查项：禁用词、平均句长、短句占比、比喻密度、连续同主语开头、
段首重复、章末升华句。

v0.7.1 校准：
- 中文分句按「。！？!?…」与换行切分，换行不再被算进上一句；
- 短句占比、比喻密度降为提示级（minor），只参与 AI 味评分，不再判死段落；
- 情绪直说类命中（禁用词/升华句）按千字频率计分，见 detector.measure。
"""

from __future__ import annotations

import re
from collections import Counter
from typing import Any, Dict, List, Optional, Tuple

from ..domain import Issue

_SENT_RE = re.compile(r"[^。！？!?…\n\r]+[。！？!?…]?")
_PUNCT_RE = re.compile(r"[。！？!?…，、；：“”‘’\s（）()《》\-—…]")
_PARA_SPLIT_RE = re.compile(r"\n\s*\n+")
_PRONOUNS = ("他", "她", "它", "他们", "她们")


def split_paragraphs(text: str) -> List[Tuple[int, int, str]]:
    """返回 [(start, end, paragraph_text)]，空段丢弃。"""
    paragraphs: List[Tuple[int, int, str]] = []
    cursor = 0
    for match in _PARA_SPLIT_RE.finditer(text or ""):
        segment = text[cursor:match.start()]
        stripped = segment.strip()
        if stripped:
            lead = len(segment) - len(segment.lstrip())
            paragraphs.append((cursor + lead, match.start(), stripped))
        cursor = match.end()
    segment = (text or "")[cursor:]
    stripped = segment.strip()
    if stripped:
        lead = len(segment) - len(segment.lstrip())
        paragraphs.append((cursor + lead, len(text), stripped))
    return paragraphs


def split_sentences(text: str) -> List[Tuple[int, int, str]]:
    sentences = []
    for match in _SENT_RE.finditer(text or ""):
        raw = match.group(0)
        stripped = raw.strip()
        if not stripped:
            continue
        lead = len(raw) - len(raw.lstrip())
        sentences.append((match.start() + lead, match.end(), stripped))
    return sentences


def _sentence_len(sentence: str) -> int:
    return len(_PUNCT_RE.sub("", sentence))


def _first_token(sentence: str) -> str:
    text = sentence.lstrip("“”\"'‘’ ")
    for pronoun in _PRONOUNS:
        if text.startswith(pronoun):
            return "他" if pronoun.startswith("他") else pronoun
    return ""


def _paragraph_opener(paragraph: str) -> str:
    text = paragraph.lstrip("“”\"'‘’—- ")
    return text[:2]


def _issue(code: str, message: str, paragraph: int, span: Tuple[int, int], evidence: str,
           suggestion: str = "", severity: str = "major") -> Issue:
    return Issue(
        code=code,
        kind="style",
        severity=severity,
        message=message,
        paragraph=paragraph,
        span=[int(span[0]), int(span[1])],
        evidence=evidence[:120],
        suggestion=suggestion,
        source="style_rules",
    )


def check_style(text: str, profile: Dict[str, Any]) -> List[Issue]:
    issues: List[Issue] = []
    paragraphs = split_paragraphs(text)
    if not paragraphs:
        return [Issue(code="style.empty", kind="style", severity="blocker", message="正文为空")]

    # 1) 禁用词 / 连接词
    banned = list(profile.get("banned_words") or [])
    for word in banned:
        hits = [m.start() for m in re.finditer(re.escape(word), text)]
        if not hits:
            continue
        pos = hits[0]
        para_idx, para_start = _locate(paragraphs, pos)
        sentence = _sentence_at(text, pos)
        issues.append(
            _issue(
                "style.banned_word",
                f"出现禁用词「{word}」（共 {len(hits)} 处）",
                para_idx,
                (pos, pos + len(word)),
                sentence,
                f"删掉「{word}」，把情绪写成动作或台词",
            )
        )

    connectors = list(profile.get("banned_connectors") or [])
    for word in connectors:
        hits = [m.start() for m in re.finditer(re.escape(word), text)]
        if not hits:
            continue
        pos = hits[0]
        para_idx, _ = _locate(paragraphs, pos)
        issues.append(
            _issue(
                "style.connector",
                f"出现说明文连接词「{word}」",
                para_idx,
                (pos, pos + len(word)),
                _sentence_at(text, pos),
                "删掉连接词，直接用动作衔接",
            )
        )

    # 2) 平均句长
    all_sentences = split_sentences(text)
    lengths = [_sentence_len(s) for _, _, s in all_sentences]
    max_avg = float(profile.get("max_avg_sentence_len") or 34)
    if len(lengths) >= 8:
        avg = sum(lengths) / len(lengths)
        if avg > max_avg:
            worst_idx, worst_start, worst_len, worst_text = 0, 0, -1, ""
            for idx, (start, _end, para) in enumerate(paragraphs):
                sent_lens = [_sentence_len(s) for _, _, s in split_sentences(para)]
                if sent_lens and max(sent_lens) > worst_len:
                    worst_len = max(sent_lens)
                    worst_idx = idx
                    worst_text = para
                    worst_start = start
            issues.append(
                _issue(
                    "style.avg_sentence_len",
                    f"平均句长 {avg:.1f} 字，超过上限 {max_avg:.0f} 字",
                    worst_idx,
                    (worst_start, worst_start + len(worst_text)),
                    worst_text,
                    "把长句拆成两句，插入 8–12 字的短句",
                )
            )

    # 3) 短句占比
    short_limit = int(profile.get("short_sentence_len") or 12)
    min_ratio = float(profile.get("min_short_sentence_ratio") or 0.15)
    if len(lengths) >= 8:
        short_ratio = sum(1 for length in lengths if length <= short_limit) / len(lengths)
        if short_ratio < min_ratio:
            flagged = 0
            for idx, (start, end, para) in enumerate(paragraphs):
                if any(_sentence_len(s) <= short_limit for _, _, s in split_sentences(para)):
                    continue
                issues.append(
                    _issue(
                        "style.short_sentence_ratio",
                        f"短句占比 {short_ratio:.2f}，低于建议值 {min_ratio:.2f}（仅提示）",
                        idx,
                        (start, end),
                        para,
                        f"在这一段加一个 {short_limit} 字以内的短句",
                        severity="minor",
                    )
                )
                flagged += 1
                if flagged >= 3:
                    break

    # 4) 比喻密度
    markers = list(profile.get("metaphor_markers") or ["像", "如同", "仿佛", "好似", "宛如", "似的"])
    marker_hits = []
    for marker in markers:
        marker_hits.extend(m.start() for m in re.finditer(re.escape(marker), text))
    max_per_1000 = float(profile.get("max_metaphor_per_1000") or 3)
    chars = max(1, len(_PUNCT_RE.sub("", text)))
    density = len(marker_hits) / chars * 1000
    if density > max_per_1000:
        counts = []
        for idx, (start, end, para) in enumerate(paragraphs):
            count = sum(len(re.findall(re.escape(m), para)) for m in markers)
            if count:
                counts.append((count, idx, start, end, para))
        counts.sort(reverse=True)
        # v0.7.7：只改比喻最密的一段，且从 minor 升为 major，进定向修订
        for count, idx, start, end, para in counts[:1]:
            issues.append(
                _issue(
                    "style.metaphor_density",
                    f"比喻密度 {density:.1f}/千字，超过建议值 {max_per_1000:.0f}/千字",
                    idx,
                    (start, end),
                    para,
                    "删掉公共意象比喻，改成具体动作或器物细节",
                    severity="major",
                )
            )

    # 5) 连续同主语开头
    max_run = int(profile.get("max_same_subject_run") or 2)
    for idx, (start, _end, para) in enumerate(paragraphs):
        run_subject = ""
        run_len = 0
        run_start = 0
        for sent_start, sent_end, sentence in split_sentences(para):
            subject = _first_token(sentence)
            if subject and subject == run_subject:
                run_len += 1
            else:
                run_subject = subject
                run_len = 1 if subject else 0
                run_start = sent_start
            if subject and run_len > max_run:
                issues.append(
                    _issue(
                        "style.same_subject_run",
                        f"连续 {run_len} 句以「{subject}」开头",
                        idx,
                        (start + run_start, start + sent_end),
                        sentence,
                        "换主语或改成环境/动作起句",
                        severity="minor",
                    )
                )
                break

    # 6) 段首重复
    openers = Counter()
    opener_paras: Dict[str, List[int]] = {}
    for idx, (_start, _end, para) in enumerate(paragraphs):
        opener = _paragraph_opener(para)
        if len(opener) < 2:
            continue
        openers[opener] += 1
        opener_paras.setdefault(opener, []).append(idx)
    limit = int(profile.get("max_repeated_paragraph_opener") or 2)
    for opener, count in openers.items():
        if count > limit:
            idx = opener_paras[opener][0]
            start, end, para = paragraphs[idx]
            issues.append(
                _issue(
                    "style.repeated_opener",
                    f"段首「{opener}」在 {count} 个段落重复出现",
                    idx,
                    (start, end),
                    para,
                    "换一种起段方式（对话、动作、器物、声音）",
                    severity="minor",
                )
            )

    # 7) 章末升华句
    last_idx = len(paragraphs) - 1
    last_start, last_end, last_para = paragraphs[last_idx]
    uplift = list(profile.get("uplift_patterns") or [])
    last_sentence = split_sentences(last_para)[-1][2] if split_sentences(last_para) else last_para
    hit = next((pattern for pattern in uplift if pattern in last_sentence), "")
    if hit:
        issues.append(
            _issue(
                "style.uplift_ending",
                f"章末出现总结/升华句（「{hit}」）",
                last_idx,
                (last_start, last_end),
                last_sentence,
                "把最后一句改成具体动作或一句台词",
            )
        )
    elif last_sentence.strip().endswith(("。", "！", "？")) and re.search(
        r"(明白|意识到|懂得|命运|未来|一切)$", last_sentence.rstrip("。！？")
    ):
        issues.append(
            _issue(
                "style.uplift_ending",
                "章末像总结句，缺少具体动作",
                last_idx,
                (last_start, last_end),
                last_sentence,
                "把最后一句改成具体动作或一句台词",
            )
        )

    # 8) 复读清单（v0.7.5）：精确重复句 + 8-gram 重复片段，带段号供定向修订
    issues.extend(check_repetition(text))

    return issues


def repeated_fragments(text: str, *, limit: int = 8, ngram: int = 6,
                       min_count: int = 2) -> List[str]:
    """v0.7.7：重复次数最高的句子/6-gram，作为下一拍的「禁用句」。"""
    paragraphs = split_paragraphs(text or "")
    if not paragraphs:
        return []
    counter: Counter = Counter()
    for _start, _end, para in paragraphs:
        for _s, _e, sentence in split_sentences(para):
            key = _PUNCT_RE.sub("", sentence).strip()
            if len(key) >= 8:
                counter[key] += 1
        chars = _PUNCT_RE.sub("", para)
        for offset in range(max(0, len(chars) - ngram + 1)):
            counter[chars[offset:offset + ngram]] += 1
    rows = [(key, count) for key, count in counter.items() if count >= min_count]
    rows.sort(key=lambda item: (-item[1], -len(item[0])))
    return [key for key, _count in rows[:limit]]


def repetition_report(text: str, *, ngram: int = 8, limit: int = 8) -> List[Dict[str, Any]]:
    """复读清单：精确重复句与 8-gram 重复片段，每条都带段号。"""
    paragraphs = split_paragraphs(text or "")
    if not paragraphs:
        return []
    rows: List[Dict[str, Any]] = []
    seen_sentences: Dict[str, int] = {}
    for index, (_start, _end, para) in enumerate(paragraphs):
        for _s, _e, sentence in split_sentences(para):
            key = _PUNCT_RE.sub("", sentence)
            if len(key) < 8:
                continue
            if key in seen_sentences:
                rows.append({
                    "kind": "sentence",
                    "text": sentence[:60],
                    "paragraph": index,
                    "first": seen_sentences[key],
                })
            else:
                seen_sentences[key] = index
    grams: Dict[str, List[int]] = {}
    for index, (_start, _end, para) in enumerate(paragraphs):
        chars = _PUNCT_RE.sub("", para)
        if len(chars) < ngram:
            continue
        for offset in range(len(chars) - ngram + 1):
            bucket = grams.setdefault(chars[offset:offset + ngram], [])
            if not bucket or bucket[-1] != index:
                bucket.append(index)
    repeated = [(gram, places) for gram, places in grams.items() if len(places) > 1]
    repeated.sort(key=lambda item: (-len(item[1]), item[0]))
    for gram, places in repeated[:limit]:
        rows.append({
            "kind": "ngram",
            "text": gram,
            "paragraph": places[-1],
            "paragraphs": places,
        })
    return rows[:limit + 4]


def check_repetition(text: str, *, limit: int = 6) -> List[Issue]:
    """把复读清单转成可定位的 minor 问题，供修订环节定点改写。"""
    paragraphs = split_paragraphs(text or "")
    issues: List[Issue] = []
    seen: set = set()
    for row in repetition_report(text)[:limit]:
        index = int(row.get("paragraph") or 0)
        if index >= len(paragraphs) or index in seen:
            continue
        seen.add(index)
        start, end, _para = paragraphs[index]
        if row["kind"] == "sentence":
            first = int(row.get("first") or 0) + 1
            message = f"复读：这句话与第 {first} 段几乎完全相同"
            code = "style.repeated_sentence"
        else:
            places = "、".join(str(int(p) + 1) for p in (row.get("paragraphs") or []))
            message = f"复读：8 字片段「{row.get('text')}」在第 {places} 段重复出现"
            code = "style.repeated_ngram"
        issues.append(
            _issue(
                code,
                message,
                index,
                (start, min(end, start + 60)),
                str(row.get("text") or "")[:120],
                "删掉重复句，换成新信息或新动作",
                severity="minor",
            )
        )
    return issues


def _locate(paragraphs: List[Tuple[int, int, str]], pos: int) -> Tuple[int, int]:
    for idx, (start, end, _para) in enumerate(paragraphs):
        if start <= pos < end:
            return idx, start
    return 0, paragraphs[0][0] if paragraphs else 0


def _sentence_at(text: str, pos: int) -> str:
    for start, end, sentence in split_sentences(text):
        if start <= pos <= end:
            return sentence
    return ""
