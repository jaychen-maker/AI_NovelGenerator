# ainovel/llm/roles.py
# -*- coding: utf-8 -*-
"""角色 → 模型链的默认配置与文风档案默认值。

角色：writer 主笔 / reviewer 校验 / extractor 设定抽取 / style_detector 文风检测 /
summarizer 摘要 / architect 大纲。链内按顺序降级，云端在前、本地兜底。
"""

from __future__ import annotations

import copy
from typing import Any, Dict


def _cloud(name: str, model: str, base_url: str, env: str, *, temperature: float, max_output: int,
           price_in: float, price_out: float) -> Dict[str, Any]:
    return {
        "name": name,
        "provider": "openai_compatible",
        "model": model,
        "base_url": base_url,
        "api_key_env": env,
        "temperature": temperature,
        "max_output": max_output,
        "timeout": 180,
        "local": False,
        "price_in": price_in,
        "price_out": price_out,
    }


def _local(name: str = "local-ollama", model: str = "qwen3:14b") -> Dict[str, Any]:
    return {
        "name": name,
        "provider": "ollama",
        "model": model,
        "base_url": "http://127.0.0.1:11434",
        "temperature": 0.8,
        "max_output": 4096,
        "timeout": 300,
        "local": True,
        "segment_mode": True,
    }


DEFAULT_ROLES: Dict[str, Any] = {
    "schema_version": 1,
    "lock_local_after_policy": True,
    "max_attempts_per_binding": 2,
    "roles": {
        "writer": {
            "bindings": [
                _cloud("cloud-deepseek", "deepseek-chat", "https://api.deepseek.com/v1",
                       "DEEPSEEK_API_KEY", temperature=0.85, max_output=6000,
                       price_in=0.00027, price_out=0.0011),
                _local(),
            ],
        },
        "reviewer": {
            "bindings": [
                _cloud("cloud-deepseek", "deepseek-chat", "https://api.deepseek.com/v1",
                       "DEEPSEEK_API_KEY", temperature=0.2, max_output=3000,
                       price_in=0.00027, price_out=0.0011),
                _local("local-ollama-review", "qwen3:14b"),
            ],
        },
        "style_detector": {
            "bindings": [
                _cloud("cloud-deepseek", "deepseek-chat", "https://api.deepseek.com/v1",
                       "DEEPSEEK_API_KEY", temperature=0.1, max_output=3000,
                       price_in=0.00027, price_out=0.0011),
                _local("local-ollama-style", "qwen3:14b"),
            ],
        },
        "extractor": {
            "bindings": [
                _cloud("cloud-deepseek", "deepseek-chat", "https://api.deepseek.com/v1",
                       "DEEPSEEK_API_KEY", temperature=0.1, max_output=4000,
                       price_in=0.00027, price_out=0.0011),
                _local("local-ollama-extract", "qwen3:8b"),
            ],
        },
        "summarizer": {
            "bindings": [
                _local("local-ollama-summary", "qwen3:8b"),
                _cloud("cloud-deepseek", "deepseek-chat", "https://api.deepseek.com/v1",
                       "DEEPSEEK_API_KEY", temperature=0.3, max_output=2000,
                       price_in=0.00027, price_out=0.0011),
            ],
        },
        "architect": {
            "bindings": [
                _cloud("cloud-deepseek", "deepseek-chat", "https://api.deepseek.com/v1",
                       "DEEPSEEK_API_KEY", temperature=0.6, max_output=8000,
                       price_in=0.00027, price_out=0.0011),
                _local("local-ollama-architect", "qwen3:32b"),
            ],
        },
    },
}

DEFAULT_STYLE_PROFILE: Dict[str, Any] = {
    "pov": "第三人称限知",
    "tense": "过去时",
    "register": "冷硬、具体、动作先行；情绪只写动作、身体反应与台词。",
    "voice_notes": "句子长短交替；每段至少一个短句；不用说明文连接词；章末停在动作或台词上。",
    "banned_words": [
        "难以形容",
        "五味杂陈",
        "说不出是什么滋味",
        "时间仿佛静止",
        "空气仿佛凝固",
        "而这一切，才刚刚开始",
        "莫名的",
        "不由得",
        "心中一凛",
        "深深地",
        "微微地",
        "淡淡的",
    ],
    "banned_connectors": ["首先", "其次", "最后", "总之", "与此同时", "综上所述"],
    "uplift_patterns": [
        "这一切",
        "才刚刚开始",
        "命运的",
        "或许",
        "也许",
        "从此以后",
        "而真正的",
        "注定",
    ],
    "max_avg_sentence_len": 34,
    "min_short_sentence_ratio": 0.15,
    "short_sentence_len": 12,
    "max_metaphor_per_1000": 3,
    "metaphor_markers": ["像", "如同", "仿佛", "好似", "宛如", "似的"],
    "max_same_subject_run": 2,
    "max_repeated_paragraph_opener": 2,
    "uplift_max_last_paragraph": 0,
}


def default_roles() -> Dict[str, Any]:
    return copy.deepcopy(DEFAULT_ROLES)


def default_style_profile() -> Dict[str, Any]:
    return copy.deepcopy(DEFAULT_STYLE_PROFILE)


def mock_roles(model: str = "mock-writer", *, local: bool = True) -> Dict[str, Any]:
    """把每个角色都指向 mock provider（离线 demo / 测试）。"""
    binding = {
        "name": model,
        "provider": "mock",
        "model": model,
        "temperature": 0.7,
        "max_output": 6000,
        "timeout": 30,
        "local": local,
    }
    roles = default_roles()
    for role in roles["roles"]:
        roles["roles"][role] = {"bindings": [dict(binding)]}
    return roles
