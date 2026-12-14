"""Go swaggo 注解的语义字段回归测试（v3.4）。

gin 项目的对外契约几乎都写在 handler 上方的 swaggo 注释里：

    // @Summary 分页查询用户
    // @Description 按页码返回用户列表
    // @Tags user,admin
    // @Param page query int false "页码" default(1)
    // @Router /users [get]

在补齐之前，这些注解只是被原样留在 `Symbol.doc` 里，`title`/`description`/
`tags` 全空——实测 go-gin-example 的 15 个接口标题 100% 为空，而源码里每个
handler 都写了 `@Summary`。`@Param` 同样没被用上：参数来源只能靠读函数体的
`c.Query`/`c.PostForm` 反推，拿不到声明。

两条设计原则在这组用例里被固定下来：

1. **声明优先于实现**：`@Param id path` 与 `c.Query("id")` 冲突时取 `path`，
   实现细节留在 `annotations` 里（下游能看出文档与代码已脱节）。
2. **跨文件**：注册处（`main.go`）与处理器（`handlers/user.go`）分属两个包，
   只在本文件里找注释，一条注解都读不到。
"""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from chainmap import scan_project

FIXTURES = Path(__file__).resolve().parent / "fixtures"


@lru_cache(maxsize=None)
def _scan():
    return scan_project(str(FIXTURES / "go_swag"), languages=["go"])


def _endpoint(method: str, path: str):
    return next(
        c for c in _scan().chains
        if c.endpoint.path == path and c.endpoint.http_method == method
    )


def test_swag_summary_and_tags_from_other_package():
    """`@Summary`/`@Tags` 写在另一个包的文件里，也能挂到注册处的接口上。"""
    ep = _endpoint("GET", "/api/v1/users").endpoint
    assert ep.title == "分页查询用户"
    assert ep.tags == ["user", "admin"]


def test_swag_multiline_description():
    """多行 `@Description` 是同一段话的续行，按行拼回去而不是只取第一行。"""
    ep = _endpoint("GET", "/api/v1/users").endpoint
    assert ep.description == "按页码返回用户列表\n只返回启用状态的记录"


def test_swag_param_overrides_inferred_source():
    """`@Param id path` 与实现里的 `c.Query("id")` 冲突时，以声明为准。"""
    params = {p.name: p for p in _endpoint("GET", "/api/v1/users").nodes[0].symbol.param_details}
    assert params["id"].source == "path"
    assert params["id"].required is True
    # 实现读的是查询串，这条痕迹要留着：文档与代码已经不一致
    assert "Query" in params["id"].annotations


def test_swag_param_constraints_kept():
    """`default(1)`、`minimum(1)`、`enums(...)` 是下游做参数校验分析要用的约束。"""
    params = {p.name: p for p in _endpoint("GET", "/api/v1/users").nodes[0].symbol.param_details}
    assert "default(1)" in params["page"].annotations
    assert "minimum(1)" in params["page"].annotations
    assert params["page"].required is False

    create = {p.name: p for p in _endpoint("POST", "/api/v1/users").nodes[0].symbol.param_details}
    assert any("enums(" in a for a in create["name"].annotations), create["name"].annotations


def test_swag_formdata_maps_to_form():
    """swaggo 的 `formData` 对应 `source=form`（不是 body）。"""
    create = {p.name: p for p in _endpoint("POST", "/api/v1/users").nodes[0].symbol.param_details}
    assert create["name"].source == "form"
    assert create["name"].type == "string"


def test_swag_deprecated_marker():
    """单独一行的 `@Deprecated` 即表示废弃。"""
    assert _endpoint("GET", "/api/v1/ping").endpoint.deprecated is True


def test_falls_back_to_go_comment_convention():
    """没有 swaggo 注解时，仍按 Go 注释惯例取标题（首词是函数名则剥掉）。"""
    ep = _endpoint("GET", "/api/v1/health").endpoint
    assert ep.title == "健康检查"
    assert ep.tags == []


def test_swag_annotation_lines_never_become_title():
    """标题里不能出现 `@Router /x [get]` 这种注解行。"""
    ep = _endpoint("GET", "/api/v1/users").endpoint
    assert not ep.title.startswith("@")
    assert "@" not in ep.description
