# tests/test_style_rules.py
# -*- coding: utf-8 -*-
"""验收点：文风规则能定位到段落。"""

from __future__ import annotations

from ainovel.llm.roles import default_style_profile
from ainovel.quality.style import check_style, split_paragraphs

PROFILE = default_style_profile()


def _codes(issues):
    return {issue.code for issue in issues}


def test_banned_word_located_to_paragraph():
    text = "他推开门，把伞靠在墙边。\n\n难以形容的安静压下来，他把灯挪近了一点。"
    issues = check_style(text, PROFILE)
    hits = [i for i in issues if i.code == "style.banned_word"]
    assert hits
    assert hits[0].paragraph == 1
    assert hits[0].span and hits[0].span[0] > 0
    assert "难以形容" in hits[0].message


def test_avg_sentence_length_located():
    long_sentence = "他把账册翻到最后一页又合上然后重新翻开确认那一行小字确实写在最下面并且没有被涂改过。"
    text = "".join(long_sentence for _ in range(12))
    issues = check_style(text, PROFILE)
    hits = [i for i in issues if i.code == "style.avg_sentence_len"]
    assert hits and hits[0].paragraph == 0


def test_short_sentence_ratio_located():
    long_sentence = "他沿着长长的回廊一直走到尽头那扇半开的门前停下来听了听里面的动静才伸手。"
    text = "\n\n".join(long_sentence * 3 for _ in range(6))
    issues = check_style(text, PROFILE)
    hits = [i for i in issues if i.code == "style.short_sentence_ratio"]
    assert hits
    assert all(isinstance(i.paragraph, int) for i in hits)


def test_metaphor_density_located():
    text = (
        "月光像水一样铺在台阶上，他的影子像一根钉子。\n\n"
        "风像刀子，雨像针，灯影像一只颤抖的手，屋檐像一张旧脸。"
    )
    issues = check_style(text, PROFILE)
    hits = [i for i in issues if i.code == "style.metaphor_density"]
    assert hits
    assert hits[0].paragraph in (0, 1)


def test_same_subject_run_located():
    text = "他推开门。他走进屋。他坐下了。桌上有一盏灯。"
    issues = check_style(text, PROFILE)
    hits = [i for i in issues if i.code == "style.same_subject_run"]
    assert hits and hits[0].paragraph == 0
    assert "连续 3 句" in hits[0].message


def test_repeated_paragraph_opener_located():
    text = "他推开门，屋里没人。\n\n他推开门，灯还亮着。\n\n他推开门，桌上多了一只碗。"
    issues = check_style(text, PROFILE)
    hits = [i for i in issues if i.code == "style.repeated_opener"]
    assert hits
    assert hits[0].paragraph == 0


def test_uplift_ending_located():
    text = "他推开门，屋里没人。\n\n或许明天一切都会好起来。"
    issues = check_style(text, PROFILE)
    hits = [i for i in issues if i.code == "style.uplift_ending"]
    assert hits and hits[0].paragraph == 1


def test_clean_text_has_no_style_issues():
    text = (
        "青石巷的檐水还在滴。沈砚把铜钥匙收进袖口，指腹在封口上蹭了一下。廊下没人。\n\n"
        "门从里面推开。阿棠站在半步外，肩膀抵着门框。“你来晚了。”沈砚没接话，把伞靠在墙边。"
    )
    issues = check_style(text, PROFILE)
    assert [i for i in issues if i.code.startswith("style.")] == []


def test_split_paragraphs_offsets():
    text = "第一段。\n\n第二段。"
    paragraphs = split_paragraphs(text)
    assert [p[2] for p in paragraphs] == ["第一段。", "第二段。"]
    assert paragraphs[1][0] == text.index("第二段")
