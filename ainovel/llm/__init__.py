# ainovel/llm/__init__.py
# -*- coding: utf-8 -*-
"""模型层：provider、角色路由、错误分类、预算与记账。"""

from .budget import Budget  # noqa: F401
from .cost import compute_cost, estimate_batch_cost  # noqa: F401
from .providers import MockProvider, OllamaProvider, OpenAICompatibleProvider, build_provider  # noqa: F401
from .roles import DEFAULT_ROLES, DEFAULT_STYLE_PROFILE  # noqa: F401
from .router import ChapterPolicyLock, RoleRouter  # noqa: F401
