# tests/test_ledger_rules.py
# -*- coding: utf-8 -*-
"""验收点：五条一致性规则都能命中（并验证不误报）。"""

from __future__ import annotations

from ainovel.quality import rules as R


def _projection(characters=None, threads=None):
    return {"characters": characters or {}, "threads": threads or {}}


def test_dead_character_rule():
    projection = _projection(
        characters={"C-9": {"id": "C-9", "name": "沈崇", "aliases": ["沈父"], "status": "dead"}}
    )
    text = "沈崇推门进来，把伞靠在墙边。他说了一句什么。"
    issues = R.check_rules(text=text, chapter=3, plan={"characters_involved": ["沈砚"]},
                           projection=projection, prev_plan=None)
    hits = [i for i in issues if i.code == "rule.dead_character"]
    assert hits and hits[0].severity == "blocker"
    assert hits[0].paragraph == 0


def test_dead_character_recall_is_allowed():
    projection = _projection(
        characters={"C-9": {"id": "C-9", "name": "沈崇", "status": "dead"}}
    )
    text = "沈砚想起沈崇生前在书房说过的最后一句话。"
    issues = R.check_rules(text=text, chapter=3, plan={}, projection=projection, prev_plan=None)
    assert not [i for i in issues if i.code == "rule.dead_character"]


def test_broken_item_rule():
    projection = _projection(
        characters={
            "C-1": {
                "id": "C-1", "name": "沈砚", "status": "alive",
                "inventory": [{"item": "寒铁匕首", "state": "断裂"}],
            }
        }
    )
    text = "沈砚拔出寒铁匕首，抵住门缝。"
    issues = R.check_rules(text=text, chapter=2, plan={}, projection=projection, prev_plan=None)
    assert [i for i in issues if i.code == "rule.item_unavailable"]


def test_location_teleport_rule():
    text = "灯灭了，屋里只剩呼吸声。"
    issues = R.check_rules(
        text=text,
        chapter=4,
        plan={"location": "城外义庄"},
        projection=_projection(),
        prev_plan={"location": "青石巷顾宅"},
    )
    assert [i for i in issues if i.code == "rule.location_teleport"]


def test_location_with_travel_marker_is_fine():
    text = "天没亮他就出门，赶到城外义庄时，门房正在扫台阶。"
    issues = R.check_rules(
        text=text,
        chapter=4,
        plan={"location": "城外义庄"},
        projection=_projection(),
        prev_plan={"location": "青石巷顾宅"},
    )
    assert not [i for i in issues if i.code == "rule.location_teleport"]


def test_time_regression_rule():
    issues = R.check_rules(
        text="灯灭了。",
        chapter=5,
        plan={"story_time": "第一日 黄昏", "location": "青石巷顾宅"},
        projection=_projection(),
        prev_plan={"story_time": "第三日 清晨", "location": "青石巷顾宅"},
    )
    assert [i for i in issues if i.code == "rule.time_regression"]


def test_time_forward_is_fine():
    issues = R.check_rules(
        text="灯灭了。",
        chapter=5,
        plan={"story_time": "第五日 深夜", "location": "青石巷顾宅"},
        projection=_projection(),
        prev_plan={"story_time": "第二日 黄昏", "location": "青石巷顾宅"},
    )
    assert not [i for i in issues if i.code == "rule.time_regression"]


def test_foreshadow_overdue_rule():
    projection = _projection(
        threads={
            "T-001": {"id": "T-001", "title": "檀香信", "status": "open", "due": [3, 5]},
            "T-002": {"id": "T-002", "title": "断刃", "status": "open", "due": [9, 12]},
        }
    )
    issues = R.check_rules(text="他把信收好。", chapter=7, plan={}, projection=projection, prev_plan=None)
    overdue = [i for i in issues if i.code == "rule.foreshadow_overdue"]
    assert len(overdue) == 1
    assert "檀香信" in overdue[0].message


def test_parse_story_time():
    assert R.parse_story_time("第三日 黄昏") > R.parse_story_time("第二日 清晨")
    assert R.parse_story_time("第12天 深夜") > R.parse_story_time("第9日 正午")
    assert R.parse_story_time("某个时候") is None
