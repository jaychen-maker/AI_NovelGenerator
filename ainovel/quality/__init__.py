# ainovel/quality/__init__.py
# -*- coding: utf-8 -*-
"""质量层：规则一致性、文风检测、span 修订。"""

from . import rules, style  # noqa: F401
from .reviser import apply_revisions, revision_blocks  # noqa: F401
