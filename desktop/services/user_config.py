# desktop/services/user_config.py
# -*- coding: utf-8 -*-
"""桌面端用户配置（不写仓库、不碰 config.json）。

路径优先级：
1. 环境变量 `AINOVEL_CONFIG_DIR`（测试与便携模式）
2. macOS: ~/Library/Application Support/AINovel
3. Windows: %APPDATA%/AINovel
4. 其它: $XDG_CONFIG_HOME/ainovel 或 ~/.config/ainovel

文件为单个 `settings.json`，包含模型角色链、审查自动切本地、忽略的问题。
API key 以明文保存在当前用户目录（文件权限 600），README 已注明。
"""

from __future__ import annotations

import copy
import os
import re
import sys
from typing import Any, Dict, List, Tuple

from ainovel.util import atomic_write_json, read_json

SCHEMA_VERSION = 1

ROLE_SPECS: List[Tuple[str, str, str]] = [
    ("writer", "主笔", "章节草稿与修订"),
    ("reviewer", "校验", "审校与一致性复核"),
    ("extractor", "抽取", "commit 时抽取增量"),
    ("style_detector", "文风", "去 AI 味评审与检测"),
    ("summarizer", "摘要", "L1–L3 摘要润色（预留）"),
    ("architect", "大纲", "向导六阶段"),
    ("embedding", "嵌入", "检索向量化"),
    ("reranker", "重排", "检索结果重排"),
]

ENGINE_ROLES = ("writer", "reviewer", "extractor", "style_detector", "summarizer", "architect")

# (provider key, 展示名)
PROVIDER_OPTIONS: Dict[str, List[Tuple[str, str]]] = {
    "engine": [
        ("mock", "Mock（仅演示，不生成真实文本）"),
        ("ollama", "Ollama（本地）"),
        ("lmstudio", "LM Studio（本地）"),
        ("vllm", "vLLM（本地）"),
        ("openai", "云端 OpenAI 兼容"),
        ("custom", "自定义 OpenAI 兼容"),
    ],
    "embedding": [
        ("hash", "Hash（离线确定性）"),
        ("repo", "仓库 embedding_adapters"),
        ("ollama", "Ollama（本地）"),
        ("lmstudio", "LM Studio（本地）"),
        ("vllm", "vLLM（本地）"),
        ("openai", "云端 OpenAI 兼容"),
        ("custom", "自定义 OpenAI 兼容"),
    ],
    "reranker": [
        ("none", "不重排"),
        ("hybrid", "Hybrid（向量 + 关键词）"),
        ("ollama", "Ollama（本地）"),
        ("openai", "云端 OpenAI 兼容"),
        ("custom", "自定义 HTTP 重排"),
    ],
}

_LOCAL_PROVIDERS = {"ollama", "lmstudio", "vllm", "hash", "hybrid", "none", "repo", "mock"}

# Provider 说明：设置页下拉框下方常驻显示，避免「选了 Mock 还以为在连真服务」
PROVIDER_NOTES: Dict[str, str] = {
    "mock": "仅演示：不调用任何模型，生成的是占位文本（不会产生真实正文）",
    "ollama": "本地 Ollama：走 /api/chat 与 /api/tags，默认 http://127.0.0.1:11434",
    "lmstudio": "本地 LM Studio：OpenAI 兼容，地址通常要带 /v1（默认 http://127.0.0.1:1234/v1）",
    "vllm": "本地 vLLM：OpenAI 兼容，默认 http://127.0.0.1:8000/v1",
    "openai": "云端 OpenAI 兼容：必须填 api_key 或 api_key_env，正文会发到该服务",
    "custom": "自定义 OpenAI 兼容地址：本地服务勾「本地模型」即可不填 key",
    "hash": "离线确定性哈希嵌入：零依赖、可复现，但不是语义模型",
    "repo": "仓库 embedding_adapters：OpenAI 兼容 / Azure / Ollama / Gemini / SiliconFlow",
    "none": "不重排：直接用向量相似度",
    "hybrid": "Hybrid 重排：向量 + 关键词加权，不调用模型",
}

# 这些 provider 需要联网校验 base_url（mock/hash/none/hybrid 不需要）
OFFLINE_PROVIDERS = {"mock", "hash", "none", "hybrid"}
# 云端 provider：必须提供 api_key 或 api_key_env
CLOUD_PROVIDERS = {"openai"}


def provider_note(provider: str) -> str:
    return PROVIDER_NOTES.get(str(provider or ""), "")


def role_needs_network(role: Dict[str, Any]) -> bool:
    return str((role or {}).get("provider") or "mock") not in OFFLINE_PROVIDERS


def validate_role(role: Dict[str, Any]) -> List[Tuple[str, str]]:
    """按 provider 校验表单字段；返回 [(字段名, 缺什么)]，空列表代表合法。

    只做界面层的前置校验，不访问网络；真正的连通性由「测试连接」验证。
    """
    data = normalize_role(role)
    provider = str(data.get("provider") or "mock")
    if provider in OFFLINE_PROVIDERS:
        return []
    problems: List[Tuple[str, str]] = []
    base_url = str(data.get("base_url") or "")
    model = str(data.get("model") or "")
    if not base_url:
        problems.append(("base_url", "缺少 base_url"))
    elif not re.match(r"^https?://", base_url):
        problems.append(("base_url", "base_url 需要以 http:// 或 https:// 开头"))
    if not model:
        problems.append(("model", "缺少 model 名称"))
    needs_key = provider in CLOUD_PROVIDERS or (
        provider == "custom" and not data.get("local")
    )
    if needs_key and not data.get("api_key") and not data.get("api_key_env"):
        problems.append(("api_key", "云端 provider 需要 api_key 或 api_key_env"))
    return problems



def _default_role(key: str) -> Dict[str, Any]:
    if key == "embedding":
        return {
            "provider": "hash", "base_url": "", "model": "hash-256", "api_key": "",
            "api_key_env": "", "local": True, "batch_size": 32,
        }
    if key == "reranker":
        return {
            "provider": "none", "base_url": "", "model": "", "api_key": "",
            "api_key_env": "", "local": True,
        }
    return {
        "provider": "mock",
        "base_url": "",
        "model": f"mock-{key}",
        "api_key": "",
        "api_key_env": "",
        "local": True,
        "temperature": 0.8 if key == "writer" else 0.2,
        "max_output": 6000 if key in ("writer", "architect") else 3000,
        "timeout": 60,
    }


def default_config() -> Dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "policy": {"auto_switch_local": True},
        "ui": {"theme": "dark"},
        "roles": {key: _default_role(key) for key, _label, _desc in ROLE_SPECS},
        "ignored_issues": [],
    }


def config_dir() -> str:
    override = os.environ.get("AINOVEL_CONFIG_DIR", "").strip()
    if override:
        return os.path.abspath(os.path.expanduser(override))
    if sys.platform == "darwin":
        return os.path.join(os.path.expanduser("~"), "Library", "Application Support", "AINovel")
    if os.name == "nt":
        base = os.environ.get("APPDATA") or os.path.join(os.path.expanduser("~"), "AppData", "Roaming")
        return os.path.join(base, "AINovel")
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config")
    return os.path.join(base, "ainovel")


def config_path() -> str:
    return os.path.join(config_dir(), "settings.json")


def _merge(base: Dict[str, Any], incoming: Dict[str, Any]) -> Dict[str, Any]:
    merged = copy.deepcopy(base)
    for key, value in (incoming or {}).items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = _merge(merged[key], value)
        else:
            merged[key] = copy.deepcopy(value)
    return merged


def load() -> Dict[str, Any]:
    data = read_json(config_path(), None)
    if not isinstance(data, dict):
        return default_config()
    config = _merge(default_config(), data)
    for key, _label, _desc in ROLE_SPECS:
        config["roles"].setdefault(key, _default_role(key))
    if not isinstance(config.get("ignored_issues"), list):
        config["ignored_issues"] = []
    return config


def save(config: Dict[str, Any]) -> str:
    path = config_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    atomic_write_json(path, config)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return path


def normalize_role(role: Dict[str, Any]) -> Dict[str, Any]:
    """把表单值收敛成可存的结构；provider 决定 local 默认值。"""
    data = dict(role or {})
    provider = str(data.get("provider") or "mock")
    data["provider"] = provider
    if "local" not in data or data.get("local") is None:
        data["local"] = provider in _LOCAL_PROVIDERS
    else:
        data["local"] = bool(data["local"])
    for key in ("base_url", "model", "api_key", "api_key_env"):
        data[key] = str(data.get(key) or "").strip()
    for key in ("temperature", "max_output", "timeout", "batch_size"):
        if key in data:
            try:
                data[key] = float(data[key]) if key == "temperature" else int(data[key])
            except (TypeError, ValueError):
                data.pop(key, None)
    return data


def is_offline(config: Dict[str, Any]) -> bool:
    """所有生成角色都是 mock 时，仍按离线 demo 处理。"""
    roles = (config or {}).get("roles") or {}
    for key in ENGINE_ROLES:
        if str((roles.get(key) or {}).get("provider") or "mock") != "mock":
            return False
    return True


def engine_roles_config(config: Dict[str, Any]) -> Dict[str, Any]:
    """转成 `ainovel` 的 roles 配置结构；只包含引擎认识的生成角色。"""
    roles: Dict[str, Any] = {}
    for key in ENGINE_ROLES:
        role = normalize_role((config.get("roles") or {}).get(key) or _default_role(key))
        provider = role["provider"]
        if provider == "mock":
            binding = {
                "name": f"mock-{key}",
                "provider": "mock",
                "model": role.get("model") or f"mock-{key}",
                "temperature": role.get("temperature", 0.7),
                "max_output": role.get("max_output", 4000),
                "timeout": role.get("timeout", 60),
                "local": True,
            }
        else:
            binding = {
                "name": f"{provider}-{key}",
                "provider": provider,
                "model": role.get("model") or "",
                "base_url": role.get("base_url") or "",
                "api_key": role.get("api_key") or "",
                "api_key_env": role.get("api_key_env") or "",
                "temperature": role.get("temperature", 0.7),
                "max_output": role.get("max_output", 4000),
                "timeout": role.get("timeout", 60),
                "local": bool(role.get("local")),
            }
        roles[key] = {"bindings": [binding]}
    return {
        "schema_version": SCHEMA_VERSION,
        "lock_local_after_policy": bool((config.get("policy") or {}).get("auto_switch_local", True)),
        "roles": roles,
    }


def find_role(config: Dict[str, Any], key: str) -> Dict[str, Any]:
    return normalize_role((config.get("roles") or {}).get(key) or _default_role(key))


def retrieval_overrides(config: Dict[str, Any]) -> Dict[str, Any]:
    """把嵌入 / 重排角色链转成检索层覆盖配置。

    - 嵌入：hash 直连；ollama / lmstudio / openai 等走仓库 embedding_adapters；
    - 重排：none / hybrid 直接用本地实现；LLM 服务走 `llm` 重排（失败回退 hybrid）。
    """
    embedding = find_role(config, "embedding")
    provider = str(embedding.get("provider") or "hash")
    if provider == "hash":
        embedding_cfg = {
            "provider": "hash",
            "model": embedding.get("model") or "hash-256",
            "dim": int(embedding.get("dim") or 0) or None,
        }
    else:
        interface = {
            "ollama": "ollama",
            "lmstudio": "ml studio",
            "openai": "openai",
            "vllm": "openai",
            "custom": "openai",
            "repo": "openai",
        }.get(provider, "openai")
        embedding_cfg = {
            "provider": "repo",
            "interface_format": interface,
            "base_url": embedding.get("base_url") or "",
            "model": embedding.get("model") or "",
            "api_key": embedding.get("api_key") or "",
            "api_key_env": embedding.get("api_key_env") or "",
        }
    embedding_cfg = {key: value for key, value in embedding_cfg.items() if value not in (None, "")}

    reranker = find_role(config, "reranker")
    rerank_provider = str(reranker.get("provider") or "none")
    if rerank_provider == "none":
        rerank_cfg = {"mode": "none", "enabled": False}
    elif rerank_provider == "hybrid":
        rerank_cfg = {"mode": "hybrid", "enabled": True, "vector_weight": 0.75}
    else:
        rerank_cfg = {
            "mode": "llm",
            "enabled": True,
            "provider": rerank_provider,
            "base_url": reranker.get("base_url") or "",
            "model": reranker.get("model") or "",
            "api_key": reranker.get("api_key") or "",
            "api_key_env": reranker.get("api_key_env") or "",
            "timeout": reranker.get("timeout") or 30,
        }
    return {"embedding": embedding_cfg, "rerank": rerank_cfg}
