# ainovel/store/__init__.py
# -*- coding: utf-8 -*-
"""事实层：项目目录、原子写、设定库适配、摘要、事件日志。"""

from .bible import (  # noqa: F401
    append_delta,
    bible_health,
    delta_path,
    init_bible,
    load_bible_docs,
    load_deltas,
    project_state,
    restore_last_good,
    validate_delta,
)
from .journal import Journal  # noqa: F401
from .project import ProjectPaths, ProjectStore  # noqa: F401
from .summaries import read_l0, read_l1, write_l0, write_l1_if_needed  # noqa: F401
