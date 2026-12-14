"""接口语义字段回归测试（v3.3）：title / description / tags / deprecated / hidden / auth。

**数据隔离约定**：只读取 `tests/fixtures/` 下的虚构样例。

这层信息决定下游 AI 能不能看懂"这个接口是干什么的"。四种语言的写法完全不同
（Go 用注释、Python 用装饰器参数 + docstring、TS 用 Swagger 装饰器），所以按语言
分开断言，防止某一种语言悄悄退化成空标题。

另一条不变量是 `symbol.doc` 的**洗净程度**：跨语言注释外壳不同，洗不干净下游就
只能自己再写一套剥离逻辑。
"""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from chainmap import scan_project

FIXTURES = Path(__file__).resolve().parent / "fixtures"

LANGS = (("go_sample", "go"), ("python_sample", "python"), ("ts_sample", "typescript"))


@lru_cache(maxsize=None)
def scan(name: str, lang: str):
    return scan_project(str(FIXTURES / name), languages=[lang])


def _endpoint(r, path: str):
    return next(c.endpoint for c in r.chains if c.endpoint.path == path)


def test_go_semantics_from_doc_and_middleware():
    """Go 的标题/说明来自紧邻注释，鉴权来自路由组挂的中间件。"""
    r = scan("go_sample", "go")
    create = _endpoint(r, "/api/users")
    assert create.title == "新建用户"          # `// CreateUser 新建用户` 剥掉函数名
    assert "手机号唯一" in create.description
    assert create.deprecated is False

    detail = _endpoint(r, "/api/users/:id")
    assert detail.title == "查询用户详情"
    assert detail.deprecated is True           # `Deprecated:` 标记
    assert "Deprecated" not in detail.description
    # 只认带鉴权语义的中间件，LoggerMiddleware 不能算访问控制
    assert [a["expr"] for a in detail.auth] == ["AuthMiddleware"]
    assert create.auth == []


def test_go_route_group_is_not_an_endpoint():
    """`engine.Group("/api", ...)` 只是分组，不是接口。

    曾经 `group` 在路由方法表里，导致每个路由组都多产出一条 `/api` 接口。
    """
    r = scan("go_sample", "go")
    assert {c.endpoint.path for c in r.chains} == {
        "/api/users", "/api/users/:id", "/api/legacy/{id}",
    }


def test_python_fastapi_semantics():
    """FastAPI 的语义写在装饰器参数里，等价于 Spring 的 @Operation。"""
    r = scan("python_sample", "python")
    detail = _endpoint(r, "/api/users/{user_id}")
    assert detail.title == "查询用户详情"
    assert detail.description == "按用户 ID 查询，支持分页与关键字过滤"
    assert detail.tags == ["用户"]
    assert detail.annotation_args["get"]["summary"] == "查询用户详情"

    hidden = _endpoint(r, "/api/users/{user_id}/avatar")
    assert hidden.hidden is True               # include_in_schema=False

    legacy = _endpoint(r, "/api/legacy/users")
    assert legacy.deprecated is True
    assert "Deprecated" not in legacy.description


def test_python_auth_recognised_from_depends():
    """`Depends(get_current_user)` 是鉴权，`Depends(get_db)` 只是普通注入。"""
    r = scan("python_sample", "python")
    create = _endpoint(r, "/api/users")
    assert [a["expr"] for a in create.auth] == ["get_current_user"]
    assert _endpoint(r, "/api/users/{user_id}").auth == []


def test_typescript_swagger_semantics():
    """NestJS：@ApiOperation 给标题说明，@ApiTags 类级继承，guard 即鉴权。"""
    r = scan("ts_sample", "typescript")
    detail = _endpoint(r, "/api/users/:id")
    assert detail.title == "查询用户详情"
    assert detail.description == "按用户 ID 返回基础资料"
    assert detail.tags == ["用户"]               # 类级 @ApiTags 向方法继承
    assert [a["expr"] for a in detail.auth] == ["JwtAuthGuard"]
    assert detail.annotation_args["apioperation"]["summary"] == "查询用户详情"

    debug = _endpoint(r, "/api/users/debug")
    assert debug.hidden is True                  # @ApiExcludeEndpoint
    assert debug.deprecated is True              # 注释里的 @deprecated
    assert debug.title == "内部调试接口"


def test_doc_is_plain_text_in_every_language():
    """`symbol.doc` 必须是洗过的正文：不能带 `//`、`/**`、行首 `*`。"""
    for fixture, lang in LANGS:
        r = scan(fixture, lang)
        docs = [
            nd.symbol.doc for c in r.chains for nd in c.nodes
            if nd.symbol is not None and nd.symbol.doc
        ]
        assert docs, f"{lang} 没有任何 symbol.doc"
        for doc in docs:
            assert "//" not in doc
            assert "/**" not in doc and "*/" not in doc
            assert not any(ln.startswith("*") for ln in doc.splitlines())
