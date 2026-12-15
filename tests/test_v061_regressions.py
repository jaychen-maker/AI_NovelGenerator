# tests/test_v061_regressions.py
# -*- coding: utf-8 -*-
"""v0.6.1 验收回归：流式单终态、设定库损坏保护、依赖拆分、检索降级、fsync、导入副作用。"""

from __future__ import annotations

import os
import subprocess
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

from ainovel import __version__ as engine_version
from ainovel import api
from ainovel.errors import BibleDegradedError
from ainovel.store import bible
from ainovel.util import read_json, read_text

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


@pytest.fixture(scope="module")
def qapp():
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    yield app


# --------------------------------------------------------------------------- 1. 流式单终态


class DownProvider:
    """模拟 LM Studio / Ollama 未启动：连接被拒绝。"""

    def __init__(self, chunks=()):
        self.chunks = list(chunks)

    def stream_complete(self, binding, request, on_chunk=None, should_stop=None):
        for piece in self.chunks:
            if on_chunk:
                on_chunk(piece)
        raise ConnectionError("Connection refused")


def _roles(provider: str = "down") -> dict:
    return {
        "schema_version": 1,
        "roles": {"writer": {"bindings": [{
            "name": "writer-down", "provider": provider, "model": "fake",
            "temperature": 0.8, "max_output": 2000, "local": True,
        }]}},
    }


def test_stream_service_down_emits_only_failed_terminal(project_dir):
    from desktop.services import engine_bridge

    worker = engine_bridge.RealStreamWorker(
        project_dir, 1, roles=_roles(), providers={"down": DownProvider(["已写的一段。"])},
    )
    events = []
    worker.failed.connect(lambda message, text: events.append(("failed", message, text)))
    worker.finished_text.connect(lambda text, stopped: events.append(("finished", text, stopped)))
    worker.run()

    assert len(events) == 1, f"失败只能有一个终态，实际：{events}"
    kind, message, text = events[0]
    assert kind == "failed"
    assert "ConnectionError" in message
    assert text == "已写的一段。", "失败终态仍要带上已写内容供界面保留"
    assert not os.path.exists(os.path.join(project_dir, "chapters", "0001.md"))


def test_workspace_failure_status_is_not_overwritten(project_dir, qapp, tmp_path, monkeypatch):
    from desktop.app import MainWindow

    monkeypatch.setenv("AINOVEL_CONFIG_DIR", str(tmp_path / "cfg"))
    window = MainWindow(qapp)
    assert window.open_project(project_dir) is True
    window.workspace._current_chapter = 1
    window.workspace.editor.setPlainText("")

    window.workspace._on_stream_failed("ConnectionError: Connection refused", "已经写的一段。")
    status = window.workspace.status_label.text()
    assert "失败" in status and "ConnectionError" in status
    assert "生成完成" not in status
    assert window.workspace.generate_btn.isEnabled()
    partial = read_text(os.path.join(project_dir, "drafts", "0001.partial.md"))
    assert "已经写的一段" in partial
    window.workspace.shutdown()
    window.close()


# --------------------------------------------------------------------------- 2. 设定库损坏保护


def _characters_path(project_dir: str) -> str:
    return os.path.join(project_dir, "story_bible", "characters.json")


def test_corrupt_bible_reports_error_backs_up_and_recovers(project_dir):
    path = _characters_path(project_dir)
    original = read_text(path)
    before = read_json(path, {})
    assert before.get("characters"), "夹具里应有人物数据"
    count = len(before["characters"])

    with open(path, "w", encoding="utf-8") as handle:
        handle.write("{ 这不是合法 JSON")

    with pytest.raises(BibleDegradedError) as error:
        bible.load_bible_docs(project_dir)
    assert "characters.json" in str(error.value)

    with pytest.raises(BibleDegradedError):
        bible.save_bible_docs(project_dir, bible.load_bible_docs(project_dir, strict=False))

    backup_dir = error.value.extra.get("backup_dir") or ""
    backups = os.path.join(project_dir, "story_bible", "backup")
    assert os.path.isdir(backups), "拒绝覆盖前必须留下备份"
    assert os.path.isdir(os.path.join(backups, "last-good")), "初始化后应保留最近可用快照"

    restored_source = bible.restore_last_good(project_dir)
    assert os.path.isdir(restored_source)

    recovered = bible.load_bible_docs(project_dir)
    assert len(recovered["characters"]["characters"]) == count
    assert read_text(path) == original

    # 恢复后可正常保存
    docs = bible.load_bible_docs(project_dir)
    docs["characters"]["characters"].append({"id": "C-999", "name": "恢复测试"})
    bible.save_bible_docs(project_dir, docs)
    assert any(item.get("id") == "C-999"
               for item in bible.load_bible_docs(project_dir)["characters"]["characters"])


def test_refuses_to_overwrite_non_empty_bible_with_empty_docs(project_dir):
    docs = bible.load_bible_docs(project_dir)
    count = len(docs["characters"]["characters"])
    assert count > 0
    docs["characters"]["characters"] = []

    with pytest.raises(BibleDegradedError) as error:
        bible.save_bible_docs(project_dir, docs)
    assert "拒绝覆盖" in str(error.value)
    assert error.value.extra.get("backup_dir")

    on_disk = read_json(_characters_path(project_dir), {})
    assert len(on_disk.get("characters") or []) == count, "拒绝覆盖后磁盘数据必须保持原样"

    # 显式删除最后一条时才允许缩小
    bible.save_bible_docs(project_dir, docs, allow_shrink=True)
    assert read_json(_characters_path(project_dir), {}).get("characters") == []


# --------------------------------------------------------------------------- 3. 依赖拆分


def test_requirements_are_split_and_drop_unused_torch():
    core = read_text(os.path.join(ROOT, "requirements.txt")).lower()
    assert "torch" not in core
    assert "nvidia" not in core
    assert "chromadb" not in core, "chromadb 属于可选依赖"
    optional = read_text(os.path.join(ROOT, "requirements-optional.txt")).lower()
    assert "chromadb" in optional
    dev = read_text(os.path.join(ROOT, "requirements-dev.txt")).lower()
    assert "pytest" in dev and "requirements-optional.txt" in dev


# --------------------------------------------------------------------------- 4. 检索降级进结果


def test_retrieval_degraded_reason_reaches_run_result(project_dir, monkeypatch):
    def unavailable(_cfg):
        return None, {"provider": "broken"}, "forced_embed_failure"

    monkeypatch.setattr("ainovel.retrieval.index.build_embedder", unavailable)
    report = api.run(project_dir, chapters=[1], provider="mock", resume=False,
                     retrieval={"embedding": {"provider": "repo"}})
    result = report.chapters[-1]
    assert any("retrieval_degraded" in item and "forced_embed_failure" in item
               for item in result.degraded), result.degraded


def test_chapters_page_shows_retrieval_degraded_reason(project_dir, qapp, tmp_path, monkeypatch):
    from desktop.app import MainWindow

    monkeypatch.setenv("AINOVEL_CONFIG_DIR", str(tmp_path / "cfg"))
    window = MainWindow(qapp)
    assert window.open_project(project_dir) is True
    window.chapters_page._on_chapter_done(
        1, True, "降级：retrieval_degraded：forced_embed_failure",
    )
    window.chapters_page._on_finished({"failed": [], "committed": 1, "total": 1})
    assert "retrieval_degraded" in window.chapters_page.status_label.text()
    window.workspace.shutdown()
    window.close()


# --------------------------------------------------------------------------- 5. fsync 可配置


def test_fsync_is_opt_in_and_records_timing(tmp_path, monkeypatch):
    from ainovel import util

    target = tmp_path / "a.txt"
    monkeypatch.delenv("AINOVEL_FSYNC", raising=False)
    before = util.write_stats()
    util.atomic_write_text(str(target), "一")
    after = util.write_stats()
    assert after["writes"] == before["writes"] + 1
    assert after["fsyncs"] == before["fsyncs"], "默认不逐次 fsync"

    monkeypatch.setenv("AINOVEL_FSYNC", "1")
    util.atomic_write_text(str(target), "二")
    forced = util.write_stats()
    assert forced["fsyncs"] == after["fsyncs"] + 1
    assert forced["fsync_ms"] >= 0.0
    assert target.read_text(encoding="utf-8") == "二"


# --------------------------------------------------------------------------- 6. 导入副作用


def test_import_does_not_create_files_in_cwd(tmp_path):
    env = dict(os.environ)
    env["PYTHONPATH"] = ROOT
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    for module in ("novel_generator", "main"):
        subprocess.run([sys.executable, "-c", f"import {module}"], cwd=str(tmp_path),
                       env=env, capture_output=True, text=True)
        assert not os.path.exists(tmp_path / "app.log"), f"import {module} 不应写 app.log"
        assert not os.path.exists(tmp_path / "config.json"), f"import {module} 不应写 config.json"


# --------------------------------------------------------------------------- 7. 版本统一


def test_version_is_unified():
    from desktop import __version__ as desktop_version

    assert engine_version == desktop_version
    assert engine_version.count(".") == 2
