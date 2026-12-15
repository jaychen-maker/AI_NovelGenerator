# desktop/pages/settings.py
# -*- coding: utf-8 -*-
"""设置：角色模型链、字段校验、模型列表、真实连通性测试、嵌入测试与一键自检。

配置写入用户目录（macOS 为 ~/Library/Application Support/AINovel/settings.json），
不写仓库、不写 config.json；API key 明文保存在 600 权限文件里。

v0.7.0 交互约定：
- Mock 是本机演示，页面顶部常驻提示，禁止把它当成「连接成功」；
- 测试连接真实发一次最小对话（max_tokens=8，「只回复 ok」），结果常驻带时间戳；
- 字段不合法时输入框标红、按钮禁用并写明缺什么。
"""

from __future__ import annotations

import json
import os
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional

from PySide6.QtCore import Qt, QThread, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QScrollArea,
    QSplitter,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from ..services import engine_bridge, user_config
from ..widgets import page_header

ROLE_LABEL = {key: label for key, label, _desc in user_config.ROLE_SPECS}
ROLE_DESC = {key: desc for key, _label, desc in user_config.ROLE_SPECS}
RESULT_LABELS = {"connection": "测试连接", "models": "获取模型列表",
                 "embedding": "测试嵌入", "selftest": "自检"}
MOCK_BANNER_TEXT = (
    "当前为演示模式：Provider = Mock，不会调用真实模型，生成的是占位文本。"
    "要写真实正文，请把 Provider 改成 Ollama / LM Studio / vLLM / 云端。"
)


def _options_for(role_key: str):
    if role_key == "embedding":
        return user_config.PROVIDER_OPTIONS["embedding"]
    if role_key == "reranker":
        return user_config.PROVIDER_OPTIONS["reranker"]
    return user_config.PROVIDER_OPTIONS["engine"]


def _stamp() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


class ProbeWorker(QThread):
    """后台跑一次网络探测，避免设置页假死。"""

    done = Signal(str, dict)

    def __init__(self, kind: str, job: Callable[[], Dict[str, Any]], parent=None) -> None:
        super().__init__(parent)
        self.kind = kind
        self.job = job

    def run(self) -> None:  # QThread 入口
        try:
            result = self.job()
        except Exception as error:
            result = {"ok": False, "error_type": type(error).__name__,
                      "message": f"{type(error).__name__}: {error}",
                      "hint": "查看详情里的原始错误"}
        if not isinstance(result, dict):
            result = {"ok": False, "error_type": "unexpected",
                      "message": f"探测返回了 {type(result).__name__}"}
        result.setdefault("checked_at", _stamp())
        self.done.emit(self.kind, result)


def _repolish(widget: QWidget) -> None:
    style = widget.style()
    if style is not None:
        style.unpolish(widget)
        style.polish(widget)
    widget.update()


class SettingsPage(QWidget):
    def __init__(self, window) -> None:
        super().__init__()
        self.window = window
        self.current_role = "writer"
        self.last_test: Optional[bool] = None
        self.last_results: Dict[str, Dict[str, Any]] = {}
        self._workers: List[ProbeWorker] = []
        self._pending = 0
        self._selftest_worker: Optional[engine_bridge.SelfTestWorker] = None

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 24, 24, 24)
        layout.setSpacing(12)

        self.mock_banner = QLabel(MOCK_BANNER_TEXT)
        self.mock_banner.setObjectName("demoBanner")
        self.mock_banner.setWordWrap(True)
        self.mock_banner.hide()
        layout.addWidget(self.mock_banner)

        layout.addWidget(page_header(
            "设置",
            "每个角色独立配置 provider / base_url / model / key；本地可直接用 Ollama、LM Studio、vLLM，"
            "云端走 OpenAI 兼容接口。保存后重开仍生效。",
        ))

        top = QHBoxLayout()
        self.auto_local = QCheckBox("内容审查被拦截时自动切本地并锁定本章")
        self.auto_local.stateChanged.connect(self._mark_dirty)
        top.addWidget(self.auto_local)
        top.addStretch(1)
        layout.addLayout(top)
        self.path_label = QLabel(f"配置文件：{user_config.config_path()}")
        self.path_label.setObjectName("pathLabel")
        self.path_label.setWordWrap(True)
        layout.addWidget(self.path_label)

        splitter = QSplitter()
        left = QWidget()
        left_layout = QVBoxLayout(left)
        left_layout.setContentsMargins(0, 0, 0, 0)
        self.role_list = QListWidget()
        for key, label, _desc in user_config.ROLE_SPECS:
            item = QListWidgetItem(f"{label}　{key}")
            item.setData(0x0100, key)
            self.role_list.addItem(item)
        self.role_list.currentRowChanged.connect(self._on_role_changed)
        left_layout.addWidget(self.role_list, 1)
        splitter.addWidget(left)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        right = QWidget()
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_layout.setSpacing(8)
        self.role_title = QLabel("主笔")
        self.role_title.setObjectName("statValue")
        self.role_desc = QLabel("")
        self.role_desc.setObjectName("muted")
        right_layout.addWidget(self.role_title)
        right_layout.addWidget(self.role_desc)

        form = QFormLayout()
        form.setSpacing(8)
        self.provider_combo = QComboBox()
        self.provider_combo.currentIndexChanged.connect(self._on_provider_changed)
        self.provider_note = QLabel("")
        self.provider_note.setObjectName("muted")
        self.provider_note.setWordWrap(True)
        self.base_url_edit = QLineEdit()
        self.base_url_edit.setPlaceholderText("Ollama: http://127.0.0.1:11434　LM Studio: http://127.0.0.1:1234/v1")
        self.model_edit = QLineEdit()
        self.model_edit.setPlaceholderText("qwen3:14b / deepseek-chat …")
        self.model_combo = QComboBox()
        self.model_combo.setMinimumWidth(180)
        self.model_combo.addItem("（点「获取模型列表」）", "")
        self.model_combo.currentIndexChanged.connect(self._on_model_selected)
        model_row = QWidget()
        model_layout = QHBoxLayout(model_row)
        model_layout.setContentsMargins(0, 0, 0, 0)
        model_layout.setSpacing(6)
        model_layout.addWidget(self.model_edit, 1)
        model_layout.addWidget(self.model_combo)
        self.api_key_edit = QLineEdit()
        self.api_key_edit.setEchoMode(QLineEdit.Password)
        self.api_key_edit.setPlaceholderText("本地模型可留空；云端填 key")
        self.api_key_env_edit = QLineEdit()
        self.api_key_env_edit.setPlaceholderText("可选：从环境变量读 key，如 DEEPSEEK_API_KEY")
        self.local_check = QCheckBox("本地模型（不把正文发到云端）")
        self.temperature_edit = QLineEdit()
        self.temperature_edit.setPlaceholderText("0.8")
        self.max_output_edit = QLineEdit()
        self.max_output_edit.setPlaceholderText("6000")
        form.addRow("Provider", self.provider_combo)
        form.addRow("", self.provider_note)
        form.addRow("base_url", self.base_url_edit)
        form.addRow("model", model_row)
        form.addRow("api_key", self.api_key_edit)
        form.addRow("api_key_env", self.api_key_env_edit)
        form.addRow("", self.local_check)
        form.addRow("temperature", self.temperature_edit)
        form.addRow("max_output", self.max_output_edit)
        right_layout.addLayout(form)

        self.validation_label = QLabel("")
        self.validation_label.setObjectName("fieldError")
        self.validation_label.setWordWrap(True)
        self.validation_label.hide()
        right_layout.addWidget(self.validation_label)

        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        self.test_btn = QPushButton("测试连接")
        self.test_btn.clicked.connect(lambda: self.test_connection())
        self.list_models_btn = QPushButton("获取模型列表")
        self.list_models_btn.clicked.connect(lambda: self.list_models())
        self.test_embed_btn = QPushButton("测试嵌入")
        self.test_embed_btn.clicked.connect(lambda: self.test_embedding())
        buttons.addWidget(self.test_btn)
        buttons.addWidget(self.list_models_btn)
        buttons.addWidget(self.test_embed_btn)
        buttons.addStretch(1)
        right_layout.addLayout(buttons)

        actions = QHBoxLayout()
        actions.setSpacing(8)
        self.save_btn = QPushButton("保存设置")
        self.save_btn.setObjectName("primary")
        self.save_btn.clicked.connect(self.save_settings)
        self.selftest_btn = QPushButton("运行自检（3 章）")
        self.selftest_btn.clicked.connect(self.run_selftest)
        actions.addWidget(self.save_btn)
        actions.addWidget(self.selftest_btn)
        actions.addStretch(1)
        right_layout.addLayout(actions)

        self.status = QLabel("")
        self.status.setObjectName("muted")
        self.status.setWordWrap(True)
        right_layout.addWidget(self.status)
        self.effective_label = QLabel("")
        self.effective_label.setObjectName("pathLabel")
        self.effective_label.setWordWrap(True)
        right_layout.addWidget(self.effective_label)

        self.result_frame = QFrame()
        self.result_frame.setObjectName("probeResult")
        self.result_frame.setProperty("kind", "info")
        result_layout = QVBoxLayout(self.result_frame)
        result_layout.setContentsMargins(12, 10, 12, 10)
        result_layout.setSpacing(4)
        head = QHBoxLayout()
        self.result_title = QLabel("测试结果会常驻显示在这里")
        self.result_title.setObjectName("probeTitle")
        self.result_title.setWordWrap(True)
        self.result_expand = QPushButton("展开详情")
        self.result_expand.setObjectName("link")
        self.result_expand.setCheckable(True)
        self.result_expand.toggled.connect(self._toggle_result_detail)
        head.addWidget(self.result_title, 1)
        head.addWidget(self.result_expand)
        result_layout.addLayout(head)
        self.result_detail_label = QLabel("")
        self.result_detail_label.setObjectName("probeDetail")
        self.result_detail_label.setWordWrap(True)
        self.result_detail_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        result_layout.addWidget(self.result_detail_label)
        self.result_json = QTextEdit()
        self.result_json.setObjectName("probeJson")
        self.result_json.setReadOnly(True)
        self.result_json.setMaximumHeight(140)
        self.result_json.hide()
        result_layout.addWidget(self.result_json)
        right_layout.addWidget(self.result_frame)
        right_layout.addStretch(1)

        scroll.setWidget(right)
        splitter.addWidget(scroll)
        splitter.setSizes([240, 900])
        layout.addWidget(splitter, 1)

        for widget in (self.base_url_edit, self.model_edit, self.api_key_edit,
                       self.api_key_env_edit, self.temperature_edit, self.max_output_edit):
            widget.textChanged.connect(self._on_field_changed)

        self.refresh()
        self.role_list.setCurrentRow(0)

    # ------------------------------------------------------------------ 表单
    def refresh(self) -> None:
        self.auto_local.setChecked(
            bool((self.window.user_config.get("policy") or {}).get("auto_switch_local", True))
        )
        self._populate_role(self.current_role)

    def select_role(self, key: str) -> bool:
        keys = [item for item, _label, _desc in user_config.ROLE_SPECS]
        if key not in keys:
            return False
        self._flush_current()
        self.current_role = key
        index = keys.index(key)
        if self.role_list.currentRow() != index:
            self.role_list.setCurrentRow(index)
        else:
            self._populate_role(key)
        return True

    def _on_role_changed(self, row: int) -> None:
        keys = [item for item, _label, _desc in user_config.ROLE_SPECS]
        if not (0 <= row < len(keys)):
            return
        if keys[row] != self.current_role:
            self._flush_current()
            self.current_role = keys[row]
        self._populate_role(self.current_role)

    def _populate_role(self, key: str) -> None:
        role = user_config.find_role(self.window.user_config, key)
        self.role_title.setText(f"{ROLE_LABEL.get(key, key)}（{key}）")
        self.role_desc.setText(ROLE_DESC.get(key, ""))
        self.provider_combo.blockSignals(True)
        self.provider_combo.clear()
        options = _options_for(key)
        current = str(role.get("provider") or options[0][0])
        for provider_key, label in options:
            self.provider_combo.addItem(label, provider_key)
        index = self.provider_combo.findData(current)
        if index < 0:
            self.provider_combo.addItem(f"{current}（自定义）", current)
            index = self.provider_combo.count() - 1
        self.provider_combo.setCurrentIndex(index)
        self.provider_combo.blockSignals(False)
        self.provider_note.setText(user_config.provider_note(current))
        self.base_url_edit.setText(str(role.get("base_url") or ""))
        self.model_edit.setText(str(role.get("model") or ""))
        self.api_key_edit.setText(str(role.get("api_key") or ""))
        self.api_key_env_edit.setText(str(role.get("api_key_env") or ""))
        self.local_check.setChecked(bool(role.get("local")))
        self.temperature_edit.setText(str(role.get("temperature") if role.get("temperature") is not None else ""))
        self.max_output_edit.setText(str(role.get("max_output") if role.get("max_output") is not None else ""))
        self.model_combo.blockSignals(True)
        self.model_combo.setCurrentIndex(0)
        self.model_combo.blockSignals(False)
        self._update_effective_label()
        self._refresh_validation()

    def _on_provider_changed(self) -> None:
        provider = str(self.provider_combo.currentData() or "")
        self.provider_note.setText(user_config.provider_note(provider))
        self.local_check.setChecked(provider in {
            "mock", "ollama", "lmstudio", "vllm", "hash", "repo", "none", "hybrid",
        })
        if provider == "mock":
            self.base_url_edit.setText("")
            self.api_key_edit.setText("")
            if not self.model_edit.text().strip().startswith("mock"):
                self.model_edit.setText(f"mock-{self.current_role}")
        elif provider == "ollama" and not self.base_url_edit.text().strip():
            self.base_url_edit.setText("http://127.0.0.1:11434")
        elif provider == "lmstudio" and not self.base_url_edit.text().strip():
            self.base_url_edit.setText("http://127.0.0.1:1234/v1")
        elif provider == "vllm" and not self.base_url_edit.text().strip():
            self.base_url_edit.setText("http://127.0.0.1:8000/v1")
        self._mark_dirty()

    def _mark_dirty(self) -> None:
        if hasattr(self, "status"):
            self.status.setText("有未保存的修改")
        if hasattr(self, "validation_label"):
            self._refresh_validation()

    def _on_field_changed(self) -> None:
        self._mark_dirty()

    def _on_model_selected(self, index: int) -> None:
        if index <= 0:
            return
        model = self.model_combo.itemData(index) or self.model_combo.itemText(index)
        if model:
            self.model_edit.setText(str(model))

    def _collect_current(self) -> Dict[str, Any]:
        role = {
            "provider": self.provider_combo.currentData(),
            "base_url": self.base_url_edit.text(),
            "model": self.model_edit.text(),
            "api_key": self.api_key_edit.text(),
            "api_key_env": self.api_key_env_edit.text(),
            "local": self.local_check.isChecked(),
            "temperature": self.temperature_edit.text(),
            "max_output": self.max_output_edit.text(),
        }
        return user_config.normalize_role(role)

    def _flush_current(self) -> None:
        if not hasattr(self, "provider_combo"):
            return
        self.window.user_config.setdefault("roles", {})[self.current_role] = self._collect_current()

    # ------------------------------------------------------------------ 校验 UI
    def _set_invalid(self, widget: QWidget, invalid: bool) -> None:
        if bool(widget.property("invalid")) == bool(invalid):
            return
        widget.setProperty("invalid", "true" if invalid else "false")
        _repolish(widget)

    def _refresh_validation(self) -> None:
        if not hasattr(self, "provider_combo"):
            return
        role = self._collect_current()
        problems = user_config.validate_role(role)
        fields = {field for field, _message in problems}
        for widget, field in (
            (self.base_url_edit, "base_url"),
            (self.model_edit, "model"),
            (self.api_key_edit, "api_key"),
            (self.api_key_env_edit, "api_key_env"),
        ):
            self._set_invalid(widget, field in fields)
        mock = str(role.get("provider") or "") == "mock"
        network = user_config.role_needs_network(role)
        for widget in (self.base_url_edit, self.model_edit, self.model_combo,
                       self.api_key_edit, self.api_key_env_edit, self.local_check):
            widget.setEnabled(not mock)
        self.base_url_edit.setPlaceholderText(
            "Mock 模式不使用 base_url" if mock
            else "Ollama: http://127.0.0.1:11434　LM Studio: http://127.0.0.1:1234/v1"
        )
        self.mock_banner.setVisible(mock)
        if problems:
            self.validation_label.setText("还缺：" + "；".join(message for _field, message in problems))
            self.validation_label.show()
        else:
            self.validation_label.hide()
        idle = self._pending == 0
        self.test_btn.setEnabled(bool(network and not problems and idle))
        self.test_btn.setText("测试连接" if network else "Mock 模式无需连接")
        self.list_models_btn.setEnabled(bool(network and not problems and idle))
        self.test_embed_btn.setVisible(self.current_role == "embedding")
        self.test_embed_btn.setEnabled(bool(network and not problems and idle))
        self.save_btn.setEnabled(bool(not problems and idle))
        self.selftest_btn.setEnabled(self._selftest_worker is None)

    def _update_effective_label(self) -> None:
        role = user_config.find_role(self.window.user_config, self.current_role)
        labels = dict(_options_for(self.current_role))
        provider = str(role.get("provider") or "mock")
        label = labels.get(provider, provider)
        self.effective_label.setText(
            f"当前生效（已保存）：{ROLE_LABEL.get(self.current_role, self.current_role)} · "
            f"{label} · {role.get('model') or '默认模型'}"
        )

    # ------------------------------------------------------------------ 动作
    def save_settings(self) -> bool:
        self._flush_current()
        role = self._collect_current()
        problems = user_config.validate_role(role)
        if problems:
            message = "；".join(item for _field, item in problems)
            self.status.setText(f"没有保存：{message}")
            self._refresh_validation()
            self._notify("warning", "设置未保存", f"字段不完整：{message}")
            return False
        self.window.user_config.setdefault("policy", {})["auto_switch_local"] = \
            bool(self.auto_local.isChecked())
        try:
            path = self.window.persist_user_config()
        except Exception as error:
            self.last_test = False
            self.status.setText(f"保存失败：{type(error).__name__}: {error}")
            self._notify("danger", "设置保存失败", f"{type(error).__name__}: {error}")
            return False
        self.path_label.setText(f"配置文件：{path}")
        labels = dict(_options_for(self.current_role))
        label = labels.get(str(role.get("provider")), str(role.get("provider")))
        self.status.setText(
            f"已保存：{ROLE_LABEL.get(self.current_role, self.current_role)} = "
            f"{label} / {role.get('model') or '默认模型'}（重新打开仍然生效）"
        )
        self._update_effective_label()
        workspace = getattr(self.window, "workspace", None)
        update_label = getattr(workspace, "_update_generate_label", None)
        if callable(update_label):
            update_label()
        self._notify(
            "success", "设置已保存",
            f"{ROLE_LABEL.get(self.current_role, self.current_role)}：{label} / "
            f"{role.get('model') or '默认模型'}\n配置文件：{path}",
            source="设置",
        )
        return True

    def test_connection(self, *, blocking: bool = False) -> bool:
        """真实发一次最小对话；返回 False 表示失败/无需连接，True 表示成功或已发起。"""
        self._flush_current()
        role = self._collect_current()
        if str(role.get("provider") or "") == "mock":
            message = "Mock 模式无需连接：演示模式不会调用真实模型"
            self.last_test = False
            self.status.setText(message)
            self._render_result("connection", {
                "ok": False, "skipped": True, "error_type": "mock",
                "message": message,
                "hint": "要真实生成，请把 Provider 改成 Ollama / LM Studio / vLLM / 云端",
                "checked_at": _stamp(),
            })
            self._notify("info", "测试连接：Mock 模式无需连接", message, source="设置")
            return False
        problems = user_config.validate_role(role)
        if problems:
            message = "；".join(item for _field, item in problems)
            self.status.setText(f"无法测试：{message}")
            self._refresh_validation()
            self._notify("warning", "无法测试连接", message, source="设置")
            return False
        job = lambda: engine_bridge.probe_chat(role)  # noqa: E731
        if blocking:
            result = job()
            result.setdefault("checked_at", _stamp())
            self._apply_probe("connection", result)
            return bool(result.get("ok"))
        self._start_probe("connection", job)
        return True

    def list_models(self, *, blocking: bool = False) -> bool:
        self._flush_current()
        role = self._collect_current()
        problems = user_config.validate_role(role)
        if problems:
            message = "；".join(item for _field, item in problems)
            self.status.setText(f"无法获取模型列表：{message}")
            self._refresh_validation()
            return False
        job = lambda: engine_bridge.list_models(role)  # noqa: E731
        if blocking:
            result = job()
            result.setdefault("checked_at", _stamp())
            self._apply_probe("models", result)
            return bool(result.get("ok"))
        self._start_probe("models", job)
        return True

    def test_embedding(self, *, blocking: bool = False) -> bool:
        self._flush_current()
        role = user_config.find_role(self.window.user_config, "embedding")
        job = lambda: engine_bridge.test_embedding(role)  # noqa: E731
        if blocking:
            result = job()
            result.setdefault("checked_at", _stamp())
            self._apply_probe("embedding", result)
            return bool(result.get("ok"))
        self._start_probe("embedding", job)
        return True

    # ------------------------------------------------------------------ 探测结果
    def _start_probe(self, kind: str, job: Callable[[], Dict[str, Any]]) -> None:
        self._pending += 1
        self._refresh_validation()
        self.status.setText(f"{RESULT_LABELS[kind]}中…（结果会保留在本页）")
        worker = ProbeWorker(kind, job, self)
        worker.done.connect(self._on_probe_done)
        worker.finished.connect(lambda: self._prune_workers())
        self._workers.append(worker)
        worker.start()

    def _prune_workers(self) -> None:
        self._workers = [worker for worker in self._workers if worker.isRunning()]

    def _on_probe_done(self, kind: str, result: Dict[str, Any]) -> None:
        self._pending = max(0, self._pending - 1)
        self._apply_probe(kind, result)
        self._refresh_validation()

    def _apply_probe(self, kind: str, result: Dict[str, Any]) -> None:
        self.last_results[kind] = result
        if kind == "connection":
            self.last_test = bool(result.get("ok")) and not result.get("skipped")
        if kind == "models" and result.get("ok"):
            self._fill_models(result.get("models") or [])
        self._render_result(kind, result)
        banner_kind = "success" if result.get("ok") else (
            "info" if result.get("skipped") else "danger")
        if kind == "connection":
            self.status.setText(("连接成功 · " if result.get("ok") else
                                 ("Mock 模式无需连接" if result.get("skipped") else "连接失败 · "))
                                + str(result.get("message") or result.get("hint") or ""))
        elif kind == "models":
            self.status.setText(
                f"已获取 {len(result.get('models') or [])} 个模型" if result.get("ok")
                else f"获取模型列表失败：{result.get('message') or result.get('hint') or ''}"
            )
        else:
            self.status.setText(
                f"嵌入可用：维度 {result.get('dim')} · {result.get('latency_ms')} ms"
                if result.get("ok") else
                f"嵌入不可用：{result.get('message') or result.get('hint') or ''}"
            )
        self._notify(banner_kind, f"{RESULT_LABELS[kind]}："
                                 f"{'成功' if result.get('ok') else ('无需连接' if result.get('skipped') else '失败')}",
                     str(result.get("message") or result.get("hint") or ""), source="设置")

    def _render_result(self, kind: str, result: Dict[str, Any]) -> None:
        label = RESULT_LABELS.get(kind, kind)
        stamp = result.get("checked_at") or _stamp()
        ok = bool(result.get("ok"))
        skipped = bool(result.get("skipped"))
        if skipped:
            title = f"{label}：Mock 模式无需连接 · {stamp}"
            frame_kind = "info"
        else:
            title = f"{label}：{'成功' if ok else '失败'} · {stamp}"
            frame_kind = "success" if ok else "danger"
        lines: List[str] = []
        if skipped:
            lines.append(str(result.get("message") or "当前配置不需要联网"))
            if result.get("hint"):
                lines.append(f"说明：{result.get('hint')}")
        elif ok:
            if kind == "connection":
                lines.append(f"模型：{result.get('model')}　耗时：{result.get('latency_ms')} ms")
                lines.append(f"返回：{(result.get('content') or '').strip()[:80]}")
            elif kind == "models":
                models = result.get("models") or []
                lines.append(f"共 {len(models)} 个：{'、'.join(models[:10])}"
                             + ("…" if len(models) > 10 else ""))
            elif kind == "selftest":
                totals = result.get("totals") or {}
                lines.append(
                    f"成功 {totals.get('committed', 0)}/{totals.get('chapters', 0)} 章 · "
                    f"总字数 {totals.get('words', 0)} · 平均 AI 味 {totals.get('ai_score_avg', 0)}"
                )
                if result.get("zip_path"):
                    lines.append(f"压缩包：{result.get('zip_path')}")
            else:
                lines.append(f"模型：{result.get('model')}　维度：{result.get('dim')} "
                             f"　耗时：{result.get('latency_ms')} ms")
        else:
            bits = []
            if result.get("error_type"):
                bits.append(f"错误类型：{result.get('error_type')}")
            if result.get("http_status"):
                bits.append(f"HTTP {result.get('http_status')}")
            if bits:
                lines.append("　·　".join(bits))
            if result.get("message"):
                lines.append(f"详情：{result.get('message')}")
            if result.get("hint"):
                lines.append(f"排查：{result.get('hint')}")
        self.result_title.setText(title)
        self.result_detail_label.setText("\n".join(lines))
        self.result_frame.setProperty("kind", frame_kind)
        _repolish(self.result_frame)
        self.result_json.setPlainText(json.dumps(result, ensure_ascii=False, indent=2))

    def _fill_models(self, models: List[str]) -> None:
        self.model_combo.blockSignals(True)
        self.model_combo.clear()
        self.model_combo.addItem("（选择列表里的模型）", "")
        for model in models:
            self.model_combo.addItem(model, model)
        self.model_combo.blockSignals(False)

    def _toggle_result_detail(self, checked: bool) -> None:
        self.result_json.setVisible(bool(checked))
        self.result_expand.setText("收起详情" if checked else "展开详情")

    # ------------------------------------------------------------------ 一键自检
    def run_selftest(self) -> bool:
        if self._selftest_worker is not None:
            self._notify("warning", "自检已在运行", "等当前自检结束后再点", source="设置")
            return False
        config = user_config.load()
        writer = user_config.find_role(config, "writer")
        embedding = user_config.find_role(config, "embedding")
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        base = os.path.join(os.path.expanduser("~"), "Documents", "AINovelSelftest")
        root = os.path.join(base, stamp)
        project_dir = os.path.join(root, "project")
        worker = engine_bridge.SelfTestWorker(
            project_dir, root, writer=writer, embedding=embedding, chapters=3, parent=self,
        )
        worker.progress.connect(self._on_selftest_progress)
        worker.done.connect(self._on_selftest_done)
        self._selftest_worker = worker
        self.selftest_btn.setEnabled(False)
        self.selftest_btn.setText("自检运行中…")
        self.status.setText(f"自检运行中：{root}")
        self._notify(
            "info", "自检开始：种子 → 设定 → 章表 → 3 章定稿",
            f"主笔：{writer.get('provider')} / {writer.get('model') or '默认模型'}\n输出目录：{root}",
            source="自检",
        )
        worker.start()
        return True

    def _on_selftest_progress(self, message: str) -> None:
        if hasattr(self, "status"):
            self.status.setText(f"自检：{message}")

    def _on_selftest_done(self, result: Dict[str, Any]) -> None:
        from ainovel.selftest import CATEGORY_LABELS

        self._selftest_worker = None
        self.selftest_btn.setEnabled(True)
        self.selftest_btn.setText("运行自检（3 章）")
        failure = result.get("failure") or {}
        category = failure.get("category") or ""
        paths = result.get("paths") or {}
        totals = result.get("totals") or {}
        out_dir = result.get("out_dir") or ""
        if result.get("ok"):
            title = "自检通过：3 章已定稿"
            detail = (
                f"耗时 {result.get('elapsed_ms')} ms · 总字数 {totals.get('words', 0)} · "
                f"平均 AI 味 {totals.get('ai_score_avg', 0)}\n"
                f"报告：{paths.get('report') or ''}\n压缩包：{result.get('zip_path') or '（未生成）'}"
            )
            self._notify("success", title, detail, source="自检")
        else:
            title = f"自检失败（{CATEGORY_LABELS.get(category, category or '未知')}）"
            detail = (
                f"{failure.get('message') or '没有跑完'}\n"
                f"排查：{failure.get('hint') or ''}\n"
                f"报告：{paths.get('report') or '（未生成）'}"
            )
            self._notify("danger", title, detail, source="自检")
        self.status.setText(title + "　·　" + str(paths.get("report") or out_dir))
        self._render_result("selftest", {
            "ok": bool(result.get("ok")),
            "checked_at": _stamp(),
            "message": failure.get("message") or "",
            "hint": failure.get("hint") or "",
            "totals": totals,
            "paths": paths,
            "zip_path": result.get("zip_path") or "",
        })
        if out_dir:
            QDesktopServices.openUrl(QUrl.fromLocalFile(out_dir))

    def _notify(self, kind: str, title: str, detail: str = "", *, source: str = "") -> None:
        banner = getattr(self.window, "banner", None)
        if banner is not None:
            banner.show_status(kind, title, detail, source=source)
