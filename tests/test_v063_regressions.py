# tests/test_v063_regressions.py
# -*- coding: utf-8 -*-
"""v0.6.3 终验回归：检索重建失败只降级、可选依赖体积口径、版本统一。"""

from __future__ import annotations

import os

from ainovel import __version__, api
from ainovel.util import read_text

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def test_rebuild_failure_degrades_and_chapter_continues(project_dir):
    # 先用默认 hash 嵌入跑通第 1 章，制造已有索引
    api.run(project_dir, chapters=[1], provider="mock")

    # 写死 dim + 服务不可达：构建阶段不探测，重建阶段才失败
    broken = {
        "embedding": {
            "provider": "repo",
            "interface_format": "openai",
            "base_url": "http://127.0.0.1:1",
            "model": "dead-embed",
            "api_key": "test-key",
            "dim": 8,
        },
    }
    report = api.run(project_dir, chapters=[2], provider="mock", resume=False,
                     retrieval=broken)

    assert report.chapters, "检索失败不能中断整章"
    result = report.chapters[-1]
    assert result.committed is True, result.message
    assert not report.stopped_reason
    assert any("retrieval_index_degraded" in item and "rebuild_failed" in item
               for item in result.degraded), result.degraded


def test_optional_dependency_size_wording_is_synced():
    expected = ("下载约 200 MB", "安装后额外约 500 MB", "1.2 GB")
    for name in ("requirements-optional.txt", "README_v0.6.md", "使用说明.md"):
        text = read_text(os.path.join(ROOT, name))
        for phrase in expected:
            assert phrase in text, f"{name} 缺少体积口径：{phrase}"


def test_version_is_063_everywhere():
    from desktop import __version__ as desktop_version

    assert __version__ == "0.7.0"
    assert desktop_version == "0.7.0"
