# desktop/pages/settings.py
# -*- coding: utf-8 -*-
"""设置：角色模型链、连通性测试与「审查时自动切本地」开关。

配置写入用户目录（macOS 为 ~/Library/Application Support/AINovel/settings.json），
不写仓库、不写 config.json；API key 明文保存在 600 权限文件里。
"""

from __future__ import annotations

from typing import Any, Dict, Optional

from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from ..services import engine_bridge, user_config
from ..widgets import page_header

ROLE_LABEL = {key: label for key, label, _desc in user_config.ROLE_SPECS}
ROLE_DESC = {key: desc for key, _label, desc in user_config.ROLE_SPECS}


def _options_for(role_key: str):
    if role_key == "embedding":
        return user_config.PROVIDER_OPTIONS["embedding"]
    if role_key == "reranker":
        return user_config.PROVIDER_OPTIONS["reranker"]
    return user_config.PROVIDER_OPTIONS["engine"]


class SettingsPage(QWidget):
    def __init__(self, window) -> None:
        super().__init__()
        self.window = window
        self.current_role = "writer"
        self.last_test: Optional[bool] = None

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 24, 24, 24)
        layout.setSpacing(12)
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
        self.base_url_edit = QLineEdit()
        self.base_url_edit.setPlaceholderText("Ollama: http://127.0.0.1:11434　LM Studio: http://127.0.0.1:1234/v1")
        self.model_edit = QLineEdit()
        self.model_edit.setPlaceholderText("qwen3:14b / deepseek-chat …")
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
        form.addRow("base_url", self.base_url_edit)
        form.addRow("model", self.model_edit)
        form.addRow("api_key", self.api_key_edit)
        form.addRow("api_key_env", self.api_key_env_edit)
        form.addRow("", self.local_check)
        form.addRow("temperature", self.temperature_edit)
        form.addRow("max_output", self.max_output_edit)
        right_layout.addLayout(form)

        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        self.test_btn = QPushButton("测试连接")
        self.test_btn.clicked.connect(self.test_connection)
        self.save_btn = QPushButton("保存设置")
        self.save_btn.setObjectName("primary")
        self.save_btn.clicked.connect(self.save_settings)
        buttons.addWidget(self.test_btn)
        buttons.addWidget(self.save_btn)
        buttons.addStretch(1)
        right_layout.addLayout(buttons)
        self.status = QLabel("")
        self.status.setObjectName("muted")
        self.status.setWordWrap(True)
        right_layout.addWidget(self.status)
        right_layout.addStretch(1)
        splitter.addWidget(right)
        splitter.setSizes([240, 900])
        layout.addWidget(splitter, 1)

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
        self.base_url_edit.setText(str(role.get("base_url") or ""))
        self.model_edit.setText(str(role.get("model") or ""))
        self.api_key_edit.setText(str(role.get("api_key") or ""))
        self.api_key_env_edit.setText(str(role.get("api_key_env") or ""))
        self.local_check.setChecked(bool(role.get("local")))
        self.temperature_edit.setText(str(role.get("temperature") if role.get("temperature") is not None else ""))
        self.max_output_edit.setText(str(role.get("max_output") if role.get("max_output") is not None else ""))
        self.status.setText(f"当前：{self.provider_combo.currentText()}")

    def _on_provider_changed(self) -> None:
        provider = str(self.provider_combo.currentData() or "")
        self.local_check.setChecked(provider in {
            "mock", "ollama", "lmstudio", "vllm", "hash", "repo", "none", "hybrid",
        })
        if provider == "ollama" and not self.base_url_edit.text().strip():
            self.base_url_edit.setText("http://127.0.0.1:11434")
        elif provider == "lmstudio" and not self.base_url_edit.text().strip():
            self.base_url_edit.setText("http://127.0.0.1:1234/v1")
        elif provider == "vllm" and not self.base_url_edit.text().strip():
            self.base_url_edit.setText("http://127.0.0.1:8000/v1")
        self._mark_dirty()

    def _mark_dirty(self) -> None:
        if hasattr(self, "status"):
            self.status.setText("有未保存的修改")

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

    # ------------------------------------------------------------------ 动作
    def save_settings(self) -> bool:
        self._flush_current()
        self.window.user_config.setdefault("policy", {})["auto_switch_local"] = \
            bool(self.auto_local.isChecked())
        try:
            path = self.window.persist_user_config()
        except Exception as error:
            self.last_test = False
            self.status.setText(f"保存失败：{type(error).__name__}: {error}")
            return False
        self.path_label.setText(f"配置文件：{path}")
        self.status.setText(f"已保存到 {path}（重新打开仍然生效）")
        return True

    def test_connection(self) -> bool:
        self._flush_current()
        role = self._collect_current()
        ok, message = engine_bridge.test_connection(role)
        self.last_test = ok
        self.status.setText(("连接成功 · " if ok else "连接失败 · ") + message)
        return ok
