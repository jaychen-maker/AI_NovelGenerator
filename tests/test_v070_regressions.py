# tests/test_v070_regressions.py
# -*- coding: utf-8 -*-
"""v0.7.0 回归：Mock 不假成功、字段校验、模型列表、测试连接、一键自检报告。

网络相关测试全部打到本地 mock HTTP 服务，不访问外网、不调用任何付费 API。
"""

from __future__ import annotations

import json
import os
import socket
import threading
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from ainovel import selftest  # noqa: E402
from ainovel.llm import probe  # noqa: E402
from desktop.services import user_config  # noqa: E402

# 干净的中文段落：无禁用词、短句为主、章末停在具体动作上
PROSE = (
    "檐水一滴一滴落到青石上。沈砚把账册合上，手指压在封皮上。门外有人走过，脚步很轻。\n\n"
    "阿棠端来一盏冷茶，放在桌角。她没有说话，只把袖子往上卷了卷。沈砚看了她一眼，又低下头。\n\n"
    "“信是谁送来的？”阿棠问。\n\n"
    "沈砚摇头。他把那页纸对着灯举起来，纸背透出一点褐色。檀香的味道还在。"
)


class _Handler(BaseHTTPRequestHandler):
    mode = "ok"
    requests: list = []
    DETAILS = [
        "檐水顺着瓦沟滴到石阶上，声音一下轻一下重",
        "楼道的灯灭了一盏，墙上的影子跟着短了半截",
        "风把窗纸吹得鼓起，又慢慢贴回木框上",
        "远处电梯响了一声，停在没人按过的楼层",
        "桌上的茶凉透了，杯底留着一圈浅褐色的印",
        "雨点打在铁皮雨棚上，先是密，后来稀了",
        "旧钟走到整点，却没有响，只抖了一下指针",
        "纸页翻过去又翻回来，边角被手指磨得发毛",
        "巷口的狗叫了两声，随后整条街都安静下来",
        "雾气贴着地面走，把门槛淹掉了半寸",
        "钢笔在纸上停住，墨点慢慢洇开成一个圆",
        "门轴缺了油，推开时发出一声短促的响",
    ]

    def log_message(self, *args):  # 静音
        return

    @staticmethod
    def _stage_content(user: str) -> str:
        """按 architect 阶段返回合法 JSON，让自检走到真实写章路径（v0.7.2）。"""
        import re

        if "设计 3–6 个核心人物" in user:
            return json.dumps({"characters": [
                {"id": "C-001", "name": "周牧", "aliases": [], "role": "protagonist",
                 "status": "alive", "location": "华联大厦", "description": "账务经理，谨慎。",
                 "body_state": "", "psychology": "想查清旧账", "inventory": []},
                {"id": "C-002", "name": "陈叔", "aliases": [], "role": "rival",
                 "status": "alive", "location": "华联大厦", "description": "旧同事。",
                 "body_state": "", "psychology": "试探周牧", "inventory": []},
            ]}, ensure_ascii=False)
        if "设计世界观硬规则" in user:
            return json.dumps({
                "rules": [{"id": "W-R001", "statement": "入夜后大厦只留一个门。", "type": "时间"}],
                "geography": [{"id": "W-G001", "name": "华联大厦", "description": "旧写字楼。"}],
            }, ensure_ascii=False)
        if "前两卷与首弧" in user:
            return json.dumps({
                "volumes": [{"id": "V1", "title": "第一卷", "goal": "查清旧账",
                             "chapter_range": [1, 12], "status": "detailed"}],
                "arcs": [{"id": "A1", "volume_id": "V1", "goal": "从旧账查到第一层真相",
                          "chapter_range": [1, 3], "status": "detailed"}],
            }, ensure_ascii=False)
        if "写章表" in user:
            # v0.7.3：章表分批，只返回本次请求的区间
            span = re.search(r"第 (\d+)–(\d+) 章", user)
            single = re.search(r"只写第 (\d+) 章", user)
            if span and "写章表第" in user:
                start, end = int(span.group(1)), int(span.group(2))
            elif single:
                start = end = int(single.group(1))
            else:
                match = re.search(r"拆成 (\d+) 章", user)
                start, end = 1, (int(match.group(1)) if match else 3)
            chapters = [{"chapter": index, "title": f"第{index}章",
                         "goal": f"周牧推进第{index}步",
                         "conflict": "周牧与陈叔互相试探", "turn": "旧账里出现新的签名",
                         "hook": "周牧在账册背面发现一行字", "characters_involved": ["周牧", "陈叔"],
                         "location": "华联大厦", "story_time": f"第{index}日 黄昏",
                         "word_target": 400} for index in range(start, end + 1)]
            return json.dumps({"chapters": chapters}, ensure_ascii=False)
        if "把用户输入扩写成故事种子" in user:
            return json.dumps({"logline": "周牧在华联大厦接手旧账，发现一笔对不上的款子。",
                               "protagonist": "周牧", "desire": "查清旧账",
                               "obstacle": "陈叔掌握关键凭证", "unique_setting": "旧账册",
                               "risk_level": "low"}, ensure_ascii=False)
        if "400–500 字梗概" in user:
            return json.dumps({"premise": "周牧接手旧账后发现一笔对不上的款子，开始暗中核对凭证。",
                               "themes": ["信任"], "compass": "查到第一层真相",
                               "tone": "冷硬"}, ensure_ascii=False)
        return ""

    def _send(self, code: int, payload: dict) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):  # noqa: N802 - BaseHTTPRequestHandler 约定
        _Handler.requests.append(("GET", self.path, {}))
        if self.path.endswith("/models"):
            return self._send(200, {"data": [{"id": "b-model"}, {"id": "a-model"}]})
        if self.path.endswith("/api/tags"):
            return self._send(200, {"models": [{"name": "qwen3:14b"},
                                               {"name": "nomic-embed-text"}]})
        return self._send(404, {"error": "not found"})

    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length).decode("utf-8", "replace")
        payload = json.loads(raw or "{}")
        _Handler.requests.append(("POST", self.path, payload))
        if self.path.endswith("/chat/completions"):
            if _Handler.mode == "auth":
                return self._send(401, {"error": {"message": "invalid api key"}})
            if _Handler.mode == "prose":
                messages = payload.get("messages") or []
                user = next((item.get("content") or "" for item in messages
                             if item.get("role") == "user"), "")
                if "以文风质检员身份检查" in user or "审校第" in user:
                    # v0.7.5：审校/文风角色必须回合法 JSON，否则 ai_score 判 unavailable
                    return self._send(200, {
                        "choices": [{"message": {"content": json.dumps({"issues": []})},
                                     "finish_reason": "stop"}],
                        "usage": {"prompt_tokens": 12, "completion_tokens": 20},
                    })
                stage_content = _Handler._stage_content(user)
                content = stage_content or PROSE
                if not stage_content and ("写正文" in user or "只写第" in user):
                    # 不同章/不同节拍给出不同细节，避免触发跨章近似重复（v0.7.2）
                    import re

                    chapter = re.search(r"第 (\d+) 章", user)
                    segment = re.search(r"第 (\d+)/(\d+) 个节拍", user)
                    key = (int(chapter.group(1)) if chapter else 0) * 3 + \
                        (int(segment.group(1)) if segment else 0)
                    tag = _Handler.DETAILS[key % len(_Handler.DETAILS)]
                    content = "\n\n".join(paragraph.replace("。", f"。{tag}。", 1)
                                          for paragraph in PROSE.split("\n\n"))
            else:
                content = "ok"
            return self._send(200, {
                "choices": [{"message": {"content": content}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 12, "completion_tokens": 80},
            })
        if self.path.endswith("/api/embeddings"):
            return self._send(200, {"embedding": [0.5, 0.6, 0.7]})
        if self.path.endswith("/embeddings"):
            return self._send(200, {"data": [{"embedding": [0.1, 0.2, 0.3, 0.4], "index": 0}]})
        return self._send(404, {"error": "not found"})


@pytest.fixture
def mock_server():
    _Handler.mode = "ok"
    _Handler.requests = []
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()


@pytest.fixture
def qapp():
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    yield app


def _dead_base_url() -> str:
    """拿一个刚释放的端口，保证连接被拒绝。"""
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return f"http://127.0.0.1:{port}/v1"


# --------------------------------------------------------------------------- 1. Mock 不再假成功


def test_mock_provider_never_reports_connection_success(qapp, tmp_path, monkeypatch):
    from desktop.app import MainWindow

    monkeypatch.setenv("AINOVEL_CONFIG_DIR", str(tmp_path / "cfg"))
    window = MainWindow(qapp)
    try:
        page = window.settings_page
        assert page.select_role("writer")
        assert page.provider_combo.currentData() == "mock"
        assert page.test_connection(blocking=True) is False
        assert "无需连接" in page.status.text()
        assert "成功" not in page.result_title.text()
        assert "Mock" in page.result_title.text()
        assert not page.test_btn.isEnabled(), "Mock 下测试连接必须禁用"
        assert page.test_btn.text() == "Mock 模式无需连接"
        assert not page.mock_banner.isHidden(), "Mock 时页面顶部要常驻演示模式提示"
        # 直连探测层也不能把 mock 当成功
        assert probe.probe_chat(provider="mock", base_url="", model="mock-writer")["ok"] is False
    finally:
        window.workspace.shutdown()
        window.close()


# --------------------------------------------------------------------------- 2. 字段校验


def test_validate_role_by_provider():
    assert user_config.validate_role({"provider": "mock"}) == []

    missing = user_config.validate_role({"provider": "ollama", "base_url": "", "model": ""})
    fields = {field for field, _message in missing}
    assert fields == {"base_url", "model"}

    bad_scheme = user_config.validate_role(
        {"provider": "lmstudio", "base_url": "127.0.0.1:1234/v1", "model": "qwen"})
    assert any(field == "base_url" for field, _message in bad_scheme)

    cloud = user_config.validate_role(
        {"provider": "openai", "base_url": "https://api.example.com/v1", "model": "chat"})
    assert any(field == "api_key" for field, _message in cloud)

    cloud_env = user_config.validate_role({
        "provider": "openai", "base_url": "https://api.example.com/v1",
        "model": "chat", "api_key_env": "OPENAI_API_KEY"})
    assert cloud_env == []

    local_custom = user_config.validate_role({
        "provider": "custom", "base_url": "http://127.0.0.1:8080/v1",
        "model": "local", "local": True})
    assert local_custom == []


def test_settings_marks_invalid_fields_and_disables_buttons(qapp, tmp_path, monkeypatch):
    from desktop.app import MainWindow

    monkeypatch.setenv("AINOVEL_CONFIG_DIR", str(tmp_path / "cfg"))
    window = MainWindow(qapp)
    try:
        page = window.settings_page
        page.select_role("writer")
        page.provider_combo.setCurrentIndex(page.provider_combo.findData("ollama"))
        page.base_url_edit.setText("")
        page.model_edit.setText("")
        qapp.processEvents()
        assert page.base_url_edit.property("invalid") == "true"
        assert page.model_edit.property("invalid") == "true"
        assert page.validation_label.isVisible() or not page.validation_label.isHidden()
        assert "base_url" in page.validation_label.text()
        assert not page.test_btn.isEnabled()
        assert not page.save_btn.isEnabled()
        assert page.save_settings() is False

        page.base_url_edit.setText("http://127.0.0.1:11434")
        page.model_edit.setText("qwen3:14b")
        qapp.processEvents()
        assert page.base_url_edit.property("invalid") == "false"
        assert page.test_btn.isEnabled()
        assert page.save_btn.isEnabled()
    finally:
        window.workspace.shutdown()
        window.close()


# --------------------------------------------------------------------------- 3. 模型列表


def test_list_models_parses_openai_and_ollama(mock_server):
    openai = probe.list_models(base_url=mock_server + "/v1", provider="openai")
    assert openai["ok"] is True
    assert openai["models"] == ["a-model", "b-model"]

    ollama = probe.list_models(base_url=mock_server, provider="ollama")
    assert ollama["ok"] is True
    assert "qwen3:14b" in ollama["models"]

    failed = probe.list_models(base_url=_dead_base_url(), provider="openai", timeout=2)
    assert failed["ok"] is False
    assert failed["error_type"] == "network"
    assert failed["hint"]


def test_list_models_fills_dropdown(qapp, mock_server, tmp_path, monkeypatch):
    from desktop.app import MainWindow

    monkeypatch.setenv("AINOVEL_CONFIG_DIR", str(tmp_path / "cfg"))
    window = MainWindow(qapp)
    try:
        page = window.settings_page
        page.select_role("writer")
        page.provider_combo.setCurrentIndex(page.provider_combo.findData("openai"))
        page.base_url_edit.setText(mock_server + "/v1")
        page.model_edit.setText("a-model")
        page.api_key_edit.setText("sk-test")
        assert page.list_models(blocking=True) is True
        items = [page.model_combo.itemData(index) for index in range(page.model_combo.count())]
        assert "a-model" in items and "b-model" in items
        page.model_combo.setCurrentIndex(items.index("b-model"))
        assert page.model_edit.text() == "b-model"
    finally:
        window.workspace.shutdown()
        window.close()


# --------------------------------------------------------------------------- 4. 测试连接


def test_probe_chat_success_and_failure(mock_server):
    ok = probe.probe_chat(base_url=mock_server + "/v1", model="a-model", provider="openai",
                          timeout=5)
    assert ok["ok"] is True
    assert ok["content"] == "ok"
    assert ok["latency_ms"] >= 1
    assert ok["http_status"] == 200

    _Handler.mode = "auth"
    auth = probe.probe_chat(base_url=mock_server + "/v1", model="a-model", provider="openai",
                            timeout=5)
    _Handler.mode = "ok"
    assert auth["ok"] is False
    assert auth["error_type"] == "auth"
    assert auth["http_status"] == 401
    assert "api_key" in auth["hint"]

    down = probe.probe_chat(base_url=_dead_base_url(), model="a-model", provider="openai",
                            timeout=2)
    assert down["ok"] is False
    assert down["error_type"] == "network"
    assert "启动" in down["hint"]


def test_connection_result_stays_on_page_with_timestamp(qapp, mock_server, tmp_path, monkeypatch):
    from desktop.app import MainWindow

    monkeypatch.setenv("AINOVEL_CONFIG_DIR", str(tmp_path / "cfg"))
    window = MainWindow(qapp)
    try:
        page = window.settings_page
        page.select_role("writer")
        page.provider_combo.setCurrentIndex(page.provider_combo.findData("openai"))
        page.base_url_edit.setText(mock_server + "/v1")
        page.model_edit.setText("a-model")
        page.api_key_edit.setText("sk-test")
        assert page.test_connection(blocking=True) is True
        title = page.result_title.text()
        assert "成功" in title and ":" in title
        assert "ok" in page.result_detail_label.text()
        # 结果常驻：切换角色再切回来也不清空
        page.select_role("reviewer")
        page.select_role("writer")
        assert page.result_title.text() == title
    finally:
        window.workspace.shutdown()
        window.close()


# --------------------------------------------------------------------------- 5. 测试嵌入


def test_probe_embedding_reports_dim(mock_server):
    ok = probe.probe_embedding(base_url=mock_server + "/v1", model="embed", provider="openai",
                               timeout=5)
    assert ok["ok"] is True
    assert ok["dim"] == 4

    ollama = probe.probe_embedding(base_url=mock_server, model="nomic-embed-text",
                                   provider="ollama", timeout=5)
    assert ollama["ok"] is True
    assert ollama["dim"] == 3

    skipped = probe.probe_embedding(provider="hash", model="hash-256")
    assert skipped["ok"] is False and skipped["skipped"] is True


# --------------------------------------------------------------------------- 6. 一键自检报告


def test_selftest_writes_report_with_local_http(mock_server, tmp_path):
    _Handler.mode = "prose"
    project_dir = tmp_path / "selftest-project"
    out_dir = tmp_path / "selftest-out"
    result = selftest.run_selftest(
        str(project_dir),
        base_url=mock_server + "/v1",
        model="a-model",
        provider="openai",
        chapters=3,
        out_dir=str(out_dir),
        words_per_chapter=400,
        timeout=10,
    )

    assert result["ok"] is True, result.get("failure")
    assert result["totals"]["committed"] == 3
    assert len(result["chapters"]) == 3
    for item in result["chapters"]:
        assert item["words"] > 0
        assert isinstance(item["ai_score"], int)
        assert "total" in item["rule_violations"]
        assert item["dialogue"]["sentences"] > 0
        assert "threads_open" in item["ledger"]
        assert isinstance(item["repeats"], list)
        assert "repeated_phrases" not in item
        assert item["text"].strip()

    degraded = " ".join(result["degraded"])
    assert "stage_failed" not in degraded

    report_path = out_dir / "report.html"
    metrics_path = out_dir / "metrics.json"
    assert report_path.is_file() and metrics_path.is_file()
    html = report_path.read_text(encoding="utf-8")
    for section in ("测试连接", "运行步骤", "每章指标", "伏笔与账本", "降级记录", "正文全文"):
        assert section in html
    assert "檐水一滴一滴落到青石上" in html
    assert (out_dir / "chapters" / "0001.md").is_file()

    payload = json.loads(metrics_path.read_text(encoding="utf-8"))
    assert payload["ok"] is True
    assert payload["totals"]["chapters"] == 3

    zip_path = selftest.zip_report(str(out_dir))
    with zipfile.ZipFile(zip_path) as archive:
        names = archive.namelist()
    assert any(name.endswith("report.html") for name in names)
    assert any(name.endswith("metrics.json") for name in names)


def test_selftest_connection_failure_is_located(tmp_path):
    out_dir = tmp_path / "selftest-fail"
    result = selftest.run_selftest(
        str(tmp_path / "project"),
        base_url=_dead_base_url(),
        model="a-model",
        provider="openai",
        chapters=3,
        out_dir=str(out_dir),
        timeout=2,
    )
    assert result["ok"] is False
    assert result["failure"]["category"] == "connection"
    assert result["failure"]["hint"]
    assert (out_dir / "report.html").is_file()
    html = (out_dir / "report.html").read_text(encoding="utf-8")
    assert "连接问题" in html
    assert "失败定位" in html

    # 模型输出格式问题也能被区分出来
    assert selftest.classify_failure("InvalidJSONError: plan 输出缺少 beats") == "format"
    assert selftest.classify_failure("NetworkError: Connection refused") == "connection"
    assert selftest.classify_failure("chapter 2: needs_review") == "pipeline"


# --------------------------------------------------------------------------- 7. 全局状态反馈


def test_banner_keeps_failure_after_later_messages(qapp):
    from desktop.app import MainWindow

    window = MainWindow(qapp)
    try:
        banner = window.banner
        banner.show_failure("第 2 章生成失败", "LLMTimeoutError: 请求超时（60s）")
        banner.show_status("info", "已刷新章表")
        assert banner.last_failure["title"] == "第 2 章生成失败"
        assert not banner.failure_label.isHidden()
        assert "请求超时" in banner.details_box.toPlainText()
        banner.show_status("success", "第 3 章已提交")
        assert banner.last_failure is not None, "成功消息不能覆盖最近一次失败"
        banner.clear()
        assert banner.last_failure is None
        assert banner.failure_label.isHidden()
    finally:
        window.workspace.shutdown()
        window.close()


def test_chapters_rows_and_batch_summary(project_dir, qapp, tmp_path, monkeypatch):
    from PySide6.QtCore import Qt

    from desktop.app import MainWindow

    monkeypatch.setenv("AINOVEL_CONFIG_DIR", str(tmp_path / "cfg"))
    window = MainWindow(qapp)
    try:
        assert window.open_project(project_dir) is True
        page = window.chapters_page
        page._running = {1, 2}
        page.refresh()
        row = page._row_of(1)
        assert page.model.item(row, 2).text() == "生成中"

        page._on_chapter_done(1, True, "")
        page._on_chapter_done(2, False, "LLMTimeoutError: 请求超时（60s）")
        page._on_finished({"failed": [2], "committed": 1, "total": 2})

        assert page.model.item(page._row_of(1), 2).text() == "成功"
        failed_row = page._row_of(2)
        assert page.model.item(failed_row, 2).text() == "失败"
        assert "请求超时" in page.model.item(failed_row, 2).toolTip()
        assert page.model.item(failed_row, 2).data(Qt.UserRole) == "failed"
        assert "成功 1 章，失败 1 章" in window.banner.title_label.text()
        assert "请求超时" in window.banner.detail_label.text()
        assert "失败章：2" in page.status_label.text()
    finally:
        window.workspace.shutdown()
        window.close()


def test_version_is_v070():
    import ainovel
    import desktop

    assert ainovel.__version__ == "0.7.7"
    assert desktop.__version__ == "0.7.7"
