# tests/test_v074_regressions.py
# -*- coding: utf-8 -*-
"""v0.7.4 回归：cast 假人名与目标句尾随分隔符，两条都离线验证。

C1：description 抽名必须过形态校验与黑名单，「信息 / 未知 / 不详的老」不得变成人物；
C2：卷目标以「，、；：」结尾也算截断，修复后记 goal_truncated:minor。
"""

from __future__ import annotations

import json
import os

from ainovel import __version__, api
from ainovel.domain import LLMResponse
from ainovel.engine import stages
from ainovel.llm.roles import mock_roles
from ainovel.llm.router import RoleRouter
from ainovel.store import bible
from ainovel.store.project import ProjectStore

NEUTRAL_SEED = "旧城账房在父亲死后接手账目，一封匿名信让旧案重新浮出水面。"
CHAPTERS = 3
WORDS = 500


class _ScriptedArchitect:
    """按 stage 脚本化返回的 architect provider（离线）。"""

    name = "mock"

    def __init__(self, handler):
        self.handler = handler
        self.calls = []

    def complete(self, binding, request):
        meta = dict(getattr(request, "meta", None) or {})
        self.calls.append({"stage": meta.get("stage"), "prompt": request.user})
        payload = self.handler(meta, request.user)
        text = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False)
        return LLMResponse(text=text, prompt_tokens=8, completion_tokens=16,
                           finish_reason="stop", model="scripted")


def _run(store: ProjectStore, stage: str, handler):
    router = RoleRouter(mock_roles("mock"), providers={"mock": _ScriptedArchitect(handler)})
    return stages.run_stage(store, stage, force=True, router=router,
                            chapters=CHAPTERS, words_per_chapter=WORDS)


def _new_project(tmp_path, name: str = "p") -> ProjectStore:
    path = tmp_path / name
    api.create_project(str(path), NEUTRAL_SEED, chapters=CHAPTERS,
                       words_per_chapter=WORDS, provider="mock", bootstrap=False)
    return ProjectStore(str(path))


VALID_CAST = {
    "characters": [
        {"id": "C-001", "name": "周牧", "role": "protagonist", "status": "alive",
         "location": "华联大厦", "description": "账务经理，谨慎。"},
        {"id": "C-002", "name": "陈叔", "role": "rival", "status": "alive",
         "location": "华联大厦", "description": "旧同事，试探周牧。"},
    ]
}


# --------------------------------------------------------------------------- C1 假人名


def test_bogus_descriptions_do_not_create_characters(tmp_path):
    """「没有任何名字信息 / 不详的老 / 身份未知」都不得产生新人物。"""
    store = _new_project(tmp_path)
    payload = {"characters": VALID_CAST["characters"] + [
        {"id": "C-003", "role": "路人甲", "description": "没有任何名字信息"},
        {"id": "C-004", "role": "群众", "description": "不详的老"},
        {"id": "C-005", "role": "旁观者", "description": "身份未知"},
    ]}

    outcome = _run(store, "cast", lambda meta, prompt: payload)

    docs = bible.load_bible_docs(store.root)
    names = [item["name"] for item in docs["characters"]["characters"]]
    assert names == ["周牧", "陈叔"]
    assert len(names) == 2  # 账本人物数量不变
    for fake in ("信息", "不详的老", "未知", "路人甲"):
        assert fake not in names
    degraded = "；".join(outcome["degraded"])
    assert "name_missing" in degraded
    assert "name_from_description:信息" not in degraded
    assert "name_from_description:未知" not in degraded
    # 假人名不得进入账本（上下文与检索都从账本取人）
    cast_json = json.loads(open(os.path.join(store.paths.outline_dir, "cast.json"),
                                encoding="utf-8").read())
    written = [item["name"] for item in cast_json["characters"]]
    assert written == ["周牧", "陈叔"]


def test_direct_name_unknown_is_rejected(tmp_path):
    """模型直接把 name 填成「未知」也要按 name_missing 丢弃。"""
    store = _new_project(tmp_path)
    payload = {"characters": VALID_CAST["characters"] + [
        {"id": "C-003", "name": "未知", "role": "ally", "description": "账房同事。"},
        {"id": "C-004", "name": "保密", "role": "ally", "description": "档案室的人。"},
    ]}

    outcome = _run(store, "cast", lambda meta, prompt: payload)

    names = [item["name"] for item in bible.load_bible_docs(store.root)["characters"]["characters"]]
    assert names == ["周牧", "陈叔"]
    assert "name_invalid" in "；".join(outcome["degraded"])
    assert "name_missing" in "；".join(outcome["degraded"])


def test_valid_description_names_still_extracted(tmp_path):
    """加了校验之后，真正写在描述里的姓名仍然要抽出来。"""
    store = _new_project(tmp_path)
    payload = {"characters": [
        {"id": "C-001", "name": "周牧", "role": "protagonist", "description": "账务经理。"},
        {"id": "C-002", "description": "姓名：孙可，负责档案室。", "role": "ally"},
        {"id": "C-003", "description": "林晚，华联大厦前台，二十七岁。", "role": "ally"},
    ]}

    outcome = _run(store, "cast", lambda meta, prompt: payload)

    names = [item["name"] for item in bible.load_bible_docs(store.root)["characters"]["characters"]]
    assert names == ["周牧", "孙可", "林晚"]
    assert "name_from_description:孙可" in "；".join(outcome["degraded"])
    assert stages._name_from_description("没有任何名字信息") == ""
    assert stages._name_from_description("不详的老") == ""
    assert stages._name_from_description("身份未知") == ""


# --------------------------------------------------------------------------- C2 尾随分隔符


def test_trailing_comma_goal_is_truncated_and_repaired(tmp_path):
    """`围绕旧案推进主线，` 视为截断：修复成完整句，并记 goal_truncated:minor。"""
    store = _new_project(tmp_path)

    def handler(meta, prompt):
        if meta.get("stage") == "volume_outline":
            return {"volumes": [{"id": "V1", "title": "第一卷 旧账",
                                 "goal": "围绕旧案推进主线，",
                                 "chapter_range": [1, CHAPTERS], "status": "detailed"}],
                    "arcs": [{"id": "A1", "volume_id": "V1", "goal": "查到第一层真相",
                              "chapter_range": [1, CHAPTERS], "status": "detailed"}]}
        return {"ok": True}

    outcome = _run(store, "volume_outline", handler)

    volume = (store.outline_volumes().get("volumes") or [{}])[0]
    assert volume["goal"] == "围绕旧案推进主线"
    assert volume["goal"][-1] not in "，,、；;：:"
    notes = "；".join(outcome["degraded"])
    assert "goal_truncated:minor" in notes
    assert outcome["source"] == "llm"


def test_truncation_detection_covers_separators():
    for text in ("围绕旧案推进主线，", "查到第一层；", "旧账、", "目标："):
        assert stages._looks_truncated(text), text
    for text in ("围绕旧案推进主线", "查到第一层真相"):
        assert not stages._looks_truncated(text), text
    repaired, changed = stages._repair_truncated_goal("围绕旧案推进主线，", "兜底句")
    assert changed is True
    assert repaired == "围绕旧案推进主线"
    # 只剩半句修不动时用兜底句，也不能留尾随分隔符
    fallback, changed = stages._repair_truncated_goal("推进，", "围绕主线推进，闭合一条因果线")
    assert changed is True and fallback == "围绕主线推进，闭合一条因果线"


# --------------------------------------------------------------------------- 版本


def test_version_is_0_7_6():
    from desktop import __version__ as desktop_version

    assert __version__ == "0.7.6"
    assert desktop_version == "0.7.6"
