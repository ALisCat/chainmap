"""类级注解收集（v3.5）的回归测试。

`@Inner` 这类业务框架的自定义注解可以挂在方法上，也可以挂在 Controller 类上。
修复前只收方法级注解，类级注解除 tags 外一律不进 JSON。这里锁住：

- 类级注解与参数原样进 `class_annotations` / `class_annotation_args`（不解读语义）
- `annotations` 仍只含方法级注解（v2.1 契约不变）
- `--no-annotation-args`（emit_annotation_args=False）同时关闭两处原始键值
- 非 Java 语言的这两个字段恒为空
"""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from chainmap import scan_project

FIXTURES = Path(__file__).resolve().parent / "fixtures"


@lru_cache(maxsize=None)
def scan(name: str, langs: tuple[str, ...], emit_annotation_args: bool = True):
    return scan_project(
        str(FIXTURES / name),
        languages=list(langs) or None,
        ignore_defaults=True,
        emit_annotation_args=emit_annotation_args,
    )


def _by_path(r) -> dict[str, object]:
    return {c.endpoint.path: c.endpoint for c in r.chains}


def test_class_annotations_collected():
    """类上的 @Inner / @RestController / @RequestMapping / @Tag 都要进 class_annotations。"""
    eps = _by_path(scan("java_class_annotations", ("java",)))
    ping = eps["/api/v1/audit/ping"]
    assert ping.class_annotations == ["RestController", "RequestMapping", "Inner", "Tag"]
    # annotations 语义不变：仍然只含方法上的注解
    assert ping.annotations == ["GetMapping"]


def test_class_annotation_args_collected():
    """类级注解的参数原文要保留，@Inner(value = false) 不能丢。"""
    eps = _by_path(scan("java_class_annotations", ("java",)))
    ping = eps["/api/v1/audit/ping"]
    assert ping.class_annotation_args["inner"] == {"value": "false"}
    assert ping.class_annotation_args["requestmapping"] == {"value": "/api/v1/audit"}
    assert ping.class_annotation_args["tag"] == {"name": "审计"}


def test_method_level_annotations_not_polluted():
    """方法上单独写 @Inner 时，方法级 annotation_args 与类级是分开的两份。"""
    eps = _by_path(scan("java_class_annotations", ("java",)))
    submit = eps["/api/v1/audit/submit"]
    assert submit.annotations == ["Inner", "PostMapping"]
    assert submit.annotation_args["inner"] == {}
    assert submit.class_annotation_args["inner"] == {"value": "false"}


def test_tag_inheritance_unchanged():
    """类级 @Tag 仍然向方法继承到 tags，行为不变。"""
    eps = _by_path(scan("java_class_annotations", ("java",)))
    assert eps["/api/v1/audit/ping"].tags == ["审计"]
    assert eps["/api/v1/audit/submit"].tags == ["审计"]


def test_no_annotation_args_clears_both():
    """--no-annotation-args 关掉原始键值后，类级键值也应为空，注解名仍在。"""
    eps = _by_path(scan("java_class_annotations", ("java",), emit_annotation_args=False))
    ping = eps["/api/v1/audit/ping"]
    assert ping.annotation_args == {}
    assert ping.class_annotation_args == {}
    assert "Inner" in ping.class_annotations


def test_non_java_languages_empty_class_annotations():
    """Go/Python/TS 没有类级注解概念，字段恒为空（形状一致，消费方不用按语言判空）。"""
    for name, lang in (("go_sample", "go"), ("python_sample", "python"), ("ts_sample", "typescript")):
        r = scan(name, (lang,))
        assert r.chains
        for c in r.chains:
            assert c.endpoint.class_annotations == []
            assert c.endpoint.class_annotation_args == {}

    # 序列化形状也带这两个键
    payload = scan("java_class_annotations", ("java",)).to_dict()
    ep = payload["chains"][0]["endpoint"]
    assert "class_annotations" in ep and "class_annotation_args" in ep
