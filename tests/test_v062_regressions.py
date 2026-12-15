# tests/test_v062_regressions.py
# -*- coding: utf-8 -*-
"""v0.6.2 复验回归：嵌入直连、账本损坏阻断提交、旧入口提示、体积/版本文档。"""

from __future__ import annotations

import builtins
import importlib
import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

import pytest

from ainovel import __version__, api
from ainovel.store import bible
from ainovel.util import read_text

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _vec(text: str) -> list:
    return [float(len(text or "")), 0.25, 1.0]


class _EmbeddingHandler(BaseHTTPRequestHandler):
    """本地 mock：OpenAI / Azure / Ollama 三种嵌入接口。"""

    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b"{}"
        try:
            body = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            body = {}
        path = urlsplit(self.path).path
        if path.startswith("/v1/embeddings"):
            inputs = body.get("input")
            inputs = [inputs] if isinstance(inputs, str) else list(inputs or [])
            data = [{"index": index, "embedding": _vec(text)}
                    for index, text in enumerate(inputs)]
            data.reverse()  # 故意乱序，验证按 index 排序
            self._json({"data": data})
        elif path.startswith("/openai/deployments/"):
            payload = body.get("input")
            payload = [payload] if isinstance(payload, str) else list(payload or [])
            self._json({"data": [{"index": index, "embedding": _vec(text)}
                                 for index, text in enumerate(payload)]})
        elif path == "/api/embeddings":
            self._json({"embedding": _vec(str(body.get("prompt") or ""))})
        elif path == "/api/embed":
            inputs = body.get("input")
            inputs = [inputs] if isinstance(inputs, str) else list(inputs or [])
            self._json({"embeddings": [_vec(text) for text in inputs]})
        else:
            self.send_error(404)

    def _json(self, payload: dict) -> None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *_args) -> None:  # 测试不打印访问日志
        return


@pytest.fixture
def embedding_server(monkeypatch):
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    monkeypatch.setenv("no_proxy", "127.0.0.1,localhost")
    server = ThreadingHTTPServer(("127.0.0.1", 0), _EmbeddingHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()


# --------------------------------------------------------------------------- N1 嵌入直连


def test_repo_embedder_calls_openai_lmstudio_and_ollama(embedding_server, monkeypatch):
    from ainovel.retrieval import embeddings as retrieval_embeddings

    cases = (
        ("openai", f"{embedding_server}/v1", "sk-test", "cloud-embed"),
        ("ml studio", f"{embedding_server}/v1", "", "local-embed"),
        ("ollama", embedding_server, "", "nomic-embed-text"),
    )
    for interface, base_url, api_key, model in cases:
        retrieval_embeddings._EMBEDDER_CACHE.clear()
        embedder, info, reason = retrieval_embeddings.build_embedder({
            "provider": "repo",
            "interface_format": interface,
            "base_url": base_url,
            "api_key": api_key,
            "model": model,
        })
        assert reason == "", f"{interface} 不应降级：{reason}"
        assert embedder is not None
        assert embedder.embed_query("abc") == [3.0, 0.25, 1.0]
        assert embedder.embed_documents(["a", "bb"]) == [
            [1.0, 0.25, 1.0], [2.0, 0.25, 1.0],
        ]


def test_azure_embedding_adapter_uses_api_key_header(embedding_server):
    from embedding_adapters import create_embedding_adapter

    url = f"{embedding_server}/openai/deployments/dep/embeddings?api-version=2024-02-01"
    adapter = create_embedding_adapter("azure openai", "azure-key", url, "azure-embed")
    assert adapter.embed_query("abcd") == [4.0, 0.25, 1.0]


def test_embedding_code_no_longer_imports_langchain():
    source = read_text(os.path.join(ROOT, "embedding_adapters.py"))
    assert "from langchain_openai" not in source
    assert "import langchain_openai" not in source
    core = read_text(os.path.join(ROOT, "requirements.txt"))
    assert "requests" in core


# --------------------------------------------------------------------------- N2 账本损坏阻断


def test_corrupt_bible_blocks_commit_and_recovers(project_dir):
    path = os.path.join(project_dir, "story_bible", "characters.json")
    assert read_text(path).strip()
    with open(path, "w", encoding="utf-8") as handle:
        handle.write("{ 坏掉的 JSON")

    report = api.run(project_dir, chapters=[1], provider="mock", resume=False)
    assert report.chapters, "即使被阻断也要返回本章结果"
    result = report.chapters[-1]
    assert result.committed is False
    assert result.status == "degraded"
    assert result.patch_incomplete is True
    assert any("bible_degraded" in item for item in result.degraded), result.degraded
    assert "阻断提交" in result.message
    assert report.stopped_reason, "批量任务必须在降级章停止"
    assert not os.path.exists(os.path.join(project_dir, "chapters", "0001.md"))
    assert not os.path.exists(os.path.join(project_dir, "story_bible", "deltas",
                                           "chapter_001.json"))

    from ainovel.store.project import ProjectStore
    state = ProjectStore(project_dir).chapter_state(1)
    assert state["status"] == "degraded"
    assert state["steps"]["commit"]["patch_incomplete"] is True
    assert state["steps"]["commit"]["extract_source"] == "blocked"

    bible.restore_last_good(project_dir)
    assert read_text(path).strip(), "恢复后设定库应可读"

    recovered = api.run(project_dir, chapters=[1], provider="mock", resume=False)
    assert recovered.chapters[-1].committed is True
    assert os.path.exists(os.path.join(project_dir, "story_bible", "deltas",
                                       "chapter_001.json"))
    state = ProjectStore(project_dir).chapter_state(1)
    assert state["steps"]["commit"]["patch_incomplete"] is False


# --------------------------------------------------------------------------- N3 旧入口


def test_legacy_entry_prints_clear_hint_without_deps(monkeypatch, capsys):
    legacy_main = importlib.import_module("main")
    real_import = builtins.__import__

    def blocked(name, *args, **kwargs):
        if name == "customtkinter" or name.startswith("customtkinter."):
            raise ModuleNotFoundError(f"No module named '{name}'", name=name)
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", blocked)
    assert legacy_main.main() == 2
    captured = capsys.readouterr()
    assert "python -m desktop" in captured.err
    assert "requirements-legacy.txt" in captured.err


def test_legacy_requirements_and_readme_are_explicit():
    legacy = read_text(os.path.join(ROOT, "requirements-legacy.txt"))
    for package in ("customtkinter", "langchain-openai", "chromadb"):
        assert package in legacy
    zh = read_text(os.path.join(ROOT, "README_zh-CN.md"))
    en = read_text(os.path.join(ROOT, "README.md"))
    assert "requirements-legacy.txt" in zh
    assert "requirements-legacy.txt" in en
    assert "历史代码" in zh


# --------------------------------------------------------------------------- N4 体积与版本


def test_docs_report_measured_size_and_current_version():
    assert read_text(os.path.join(ROOT, "requirements.txt")).find("706") >= 0
    assert "706" in read_text(os.path.join(ROOT, "README_v0.6.md"))
    assert "706" in read_text(os.path.join(ROOT, "使用说明.md"))
    assert __version__ == "0.7.2"
