# desktop/services/wizard_bridge.py
# -*- coding: utf-8 -*-
"""向导桥：读写六个阶段的产物 JSON、确认点与单阶段重跑。

生成逻辑全部在 `ainovel.engine.stages`；这里只做路径映射、JSON 编辑落盘和
必要的账本同步（人物 / 世界观编辑后同步到 story_bible）。
"""

from __future__ import annotations

import os
from typing import Any, Dict, List, Optional, Tuple

from PySide6.QtCore import QThread, Signal

from ainovel import api
from ainovel.store import bible
from ainovel.store.project import ProjectStore
from ainovel.util import atomic_write_json, now_iso, read_json

STAGE_SPECS: List[Dict[str, str]] = [
    {"id": "seed", "label": "种子", "hint": "100–200 字故事种子与主角欲望/阻力"},
    {"id": "premise", "label": "梗概", "hint": "把种子扩成 400–800 字梗概与主题"},
    {"id": "cast", "label": "人物", "hint": "人物卡、关系与随身物品；写入设定库"},
    {"id": "world", "label": "世界观", "hint": "硬规则、地点与禁忌；写入设定库"},
    {"id": "volume_outline", "label": "分卷详纲", "hint": "卷、弧与章节区间"},
    {"id": "chapter_table", "label": "章表", "hint": "逐章目标/冲突/转折/钩子与字数目标"},
]
STAGE_IDS = [spec["id"] for spec in STAGE_SPECS]


def _outline_path(store: ProjectStore, name: str) -> str:
    return os.path.join(store.paths.outline_dir, name)


def _wizard_state(store: ProjectStore) -> Dict[str, Any]:
    return read_json(_outline_path(store, "wizard_state.json"), {}) or {"confirmed": []}


def confirm_stage(project_dir: str, stage: str) -> List[str]:
    if stage not in STAGE_IDS:
        raise ValueError(f"未知阶段：{stage}")
    store = ProjectStore(project_dir)
    state = _wizard_state(store)
    confirmed = [str(item) for item in state.get("confirmed") or []]
    if stage not in confirmed:
        confirmed.append(stage)
    atomic_write_json(_outline_path(store, "wizard_state.json"),
                      {"confirmed": confirmed, "updated_at": now_iso()})
    return confirmed


def stage_rows(project_dir: str) -> Dict[str, Dict[str, Any]]:
    store = ProjectStore(project_dir)
    state = read_json(_outline_path(store, "stage_state.json"), {}) or {}
    stages = state.get("stages") or {}
    confirmed = set(_wizard_state(store).get("confirmed") or [])
    rows: Dict[str, Dict[str, Any]] = {}
    for spec in STAGE_SPECS:
        stage = spec["id"]
        info = stages.get(stage) or {}
        rows[stage] = {
            "label": spec["label"],
            "hint": spec["hint"],
            "exists": bool(artifact_paths(project_dir, stage, existing=True)),
            "source": info.get("source") or ("existing" if artifact_paths(project_dir, stage, existing=True) else ""),
            "updated_at": info.get("updated_at") or "",
            "degraded": info.get("degraded") or [],
            "confirmed": stage in confirmed,
        }
    return rows


def artifact_paths(project_dir: str, stage: str, *, existing: bool = False) -> List[str]:
    store = ProjectStore(project_dir)
    mapping = {
        "seed": [_outline_path(store, "seed.json")],
        "premise": [_outline_path(store, "premise.json")],
        "cast": [_outline_path(store, "cast.json")],
        "world": [_outline_path(store, "world.json")],
        "volume_outline": [_outline_path(store, "volumes.json"), _outline_path(store, "arcs.json")],
        "chapter_table": [store.paths.chapters_json],
    }
    paths = mapping.get(stage) or []
    if existing:
        return [path for path in paths if os.path.exists(path)]
    return paths


def load_artifact(project_dir: str, stage: str) -> Any:
    store = ProjectStore(project_dir)
    if stage == "volume_outline":
        return {
            "volumes": (read_json(_outline_path(store, "volumes.json"), {}) or {}).get("volumes") or [],
            "arcs": (read_json(_outline_path(store, "arcs.json"), {}) or {}).get("arcs") or [],
        }
    if stage == "chapter_table":
        return store.outline()
    if stage not in STAGE_IDS:
        raise ValueError(f"未知阶段：{stage}")
    paths = artifact_paths(project_dir, stage)
    if not paths or not os.path.exists(paths[0]):
        return {}
    return read_json(paths[0], {}) or {}


def _update_stage_state(store: ProjectStore, stage: str, *, source: str) -> None:
    path = _outline_path(store, "stage_state.json")
    state = read_json(path, {}) or {"stages": {}}
    state.setdefault("stages", {})[stage] = {
        **(state["stages"].get(stage) or {}),
        "source": source,
        "updated_at": now_iso(),
        "path": (artifact_paths(store.root, stage, existing=True) or [""])[0],
    }
    state["updated_at"] = now_iso()
    atomic_write_json(path, state)


def save_artifact(project_dir: str, stage: str, payload: Any) -> str:
    """保存用户编辑后的 JSON；人物/世界观同时同步到 story_bible。"""
    store = ProjectStore(project_dir)
    if stage not in STAGE_IDS:
        raise ValueError(f"未知阶段：{stage}")

    if stage in ("seed", "premise"):
        if not isinstance(payload, dict):
            raise ValueError("该阶段产物必须是 JSON 对象")
        payload = dict(payload)
        payload["source"] = "edited"
        payload["edited_at"] = now_iso()
        path = artifact_paths(project_dir, stage)[0]
        atomic_write_json(path, payload)
    elif stage == "cast":
        characters = payload.get("characters") if isinstance(payload, dict) else payload
        if not isinstance(characters, list) or not characters:
            raise ValueError("人物产物需要非空 characters 数组")
        for index, item in enumerate(characters):
            if not isinstance(item, dict) or not str(item.get("name") or "").strip():
                raise ValueError(f"第 {index + 1} 个人物缺少 name")
        path = artifact_paths(project_dir, "cast")[0]
        atomic_write_json(path, {"characters": characters, "source": "edited"})
        if bible.bible_exists(store.root):
            docs = bible.load_bible_docs(store.root)
            docs["characters"]["characters"] = characters
            bible.save_bible_docs(store.root, docs)
    elif stage == "world":
        if not isinstance(payload, dict):
            raise ValueError("世界观产物必须是 JSON 对象")
        rules = payload.get("rules")
        geography = payload.get("geography") or []
        if not isinstance(rules, list) or not rules:
            raise ValueError("世界观产物需要非空 rules 数组")
        path = artifact_paths(project_dir, "world")[0]
        atomic_write_json(path, {"rules": rules, "geography": geography, "source": "edited"})
        if bible.bible_exists(store.root):
            docs = bible.load_bible_docs(store.root)
            docs["world"]["rules"] = rules
            docs["world"]["geography"] = geography
            bible.save_bible_docs(store.root, docs)
    elif stage == "volume_outline":
        if not isinstance(payload, dict) or not isinstance(payload.get("volumes"), list):
            raise ValueError("分卷详纲需要 volumes 数组")
        volumes = {"schema_version": 1, "volumes": payload["volumes"],
                   "source": "edited", "updated_at": now_iso()}
        arcs = {"schema_version": 1, "arcs": payload.get("arcs") or [],
                "source": "edited", "updated_at": now_iso()}
        atomic_write_json(artifact_paths(project_dir, "volume_outline")[0], volumes)
        path = artifact_paths(project_dir, "volume_outline")[1]
        atomic_write_json(path, arcs)
    else:  # chapter_table
        if isinstance(payload, list):
            chapters, meta = payload, {"source": "edited"}
        elif isinstance(payload, dict):
            chapters = payload.get("chapters")
            meta = {key: value for key, value in payload.items()
                    if key not in ("chapters", "schema_version", "updated_at")}
            meta["source"] = "edited"
        else:
            raise ValueError("章表产物必须是对象或数组")
        if not isinstance(chapters, list) or not chapters:
            raise ValueError("章表需要非空 chapters 数组")
        for index, item in enumerate(chapters):
            if not isinstance(item, dict) or not item.get("chapter") or not item.get("title"):
                raise ValueError(f"第 {index + 1} 章缺少 chapter 或 title")
        store.save_outline(chapters, meta=meta)
        path = store.paths.chapters_json

    _update_stage_state(store, stage, source="edited")
    return path


class StageWorker(QThread):
    """后台跑一个阶段，避免真实 architect 调用阻塞界面。"""

    finished_stage = Signal(dict)
    failed = Signal(str)

    def __init__(self, project_dir: str, stage: str, *, force: bool = False,
                 provider: Optional[str] = None, roles: Optional[Dict[str, Any]] = None,
                 chapters: int = 3, words_per_chapter: int = 1200,
                 parent=None) -> None:
        super().__init__(parent)
        self.project_dir = project_dir
        self.stage = stage
        self.force = force
        self.provider = provider
        self.roles = roles
        self.chapters = int(chapters)
        self.words_per_chapter = int(words_per_chapter)

    def run(self) -> None:  # QThread 入口
        try:
            result = api.run_stage(
                self.project_dir, self.stage, chapters=self.chapters,
                words_per_chapter=self.words_per_chapter, force=self.force,
                provider=self.provider, roles=self.roles,
            )
            self.finished_stage.emit(dict(result or {}))
        except Exception as error:
            self.failed.emit(f"{type(error).__name__}: {error}")
