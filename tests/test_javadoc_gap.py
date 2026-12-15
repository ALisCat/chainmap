"""Javadoc 与声明之间隔空行时的采集回归测试。

业务代码常见写法是 Javadoc 结束后空一行再写注解；旧实现按行号差 >1 直接丢弃，
导致医院项目 700 条接口的 doc 为空。这里锁住：

- 隔 1 行 / 多行空行的 `/** */` Javadoc 仍被收集，且 `@param` 标签保留在 doc
- 普通 `/* */` 块注释不因空行被误收
- 字段的 Javadoc 不会被后面的方法认领
"""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from chainmap import scan_project

FIXTURES = Path(__file__).resolve().parent / "fixtures"


@lru_cache(maxsize=None)
def scan():
    return scan_project(
        str(FIXTURES / "java_javadoc_gap"), languages=["java"], ignore_defaults=True
    )


def _by_path():
    return {c.endpoint.path: c for c in scan().chains}


def test_javadoc_after_one_blank_line_collected():
    """隔一行空行（只含空格）的 Javadoc 仍要收进 symbol.doc。"""
    c = _by_path()["/gap/{id}"]
    doc = c.nodes[0].symbol.doc
    assert "通过id查询诊断字典表" in doc
    assert "@param id id" in doc
    assert c.endpoint.title == "通过id查询"
    assert c.endpoint.description == "通过id查询"


def test_javadoc_after_multiple_blank_lines_collected():
    c = _by_path()["/gap/multi"]
    doc = c.nodes[0].symbol.doc
    assert "隔多行空行的接口" in doc
    assert c.endpoint.title == "隔多行空行的接口"


def test_plain_block_comment_not_collected_across_blank_line():
    """普通 /* */ 注释不享受空行放宽，避免把注释掉的代码当文档。"""
    c = _by_path()["/gap/plain"]
    assert c.nodes[0].symbol.doc == ""
    assert c.endpoint.title == ""


def test_field_javadoc_not_claimed_by_next_method():
    """prev_named_sibling 是字段而不是注释时，不能把字段注释算到方法头上。"""
    c = _by_path()["/gap/after-field"]
    assert c.nodes[0].symbol.doc == ""
    assert c.endpoint.title == ""
