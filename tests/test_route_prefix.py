"""路由前缀解析：路径必须拼到能被直接请求的完整形态。

三个真实项目暴露出来的同一类缺陷——**路由注册处写的是相对路径，前缀写在别处**：

- gin：`articles.ArticlesRegister(v1.Group("/articles"))`，函数体里只有 `"/:slug"`；
- FastAPI：`APIRouter(prefix="/items")` + `include_router(prefix="/shop")`
  + `app.include_router(api_router, prefix=settings.API_V1_STR)` 三段叠加；
- NestJS：`app.setGlobalPrefix('api')` 写在 main.ts，controller 只写自己那段。

修之前，一个 3200 行的真实项目会产出 `GET /`、`GET /{id}` 这种下游根本无法
定位的路径——接口清单看着有 20 条，实际上没有一条能对上真实路由。
"""
from __future__ import annotations

from chainmap import scan_project

FIXTURES = "tests/fixtures"


def scan(fixture: str, lang: str):
    return scan_project(f"{FIXTURES}/{fixture}", languages=[lang])


def paths(result) -> set[str]:
    return {c.endpoint.path for c in result.chains}


def test_gin_route_group_prefix_from_caller():
    """三层 Group 叠加：前缀全在调用方，注册函数只有最后一段。"""
    assert paths(scan("go_prefix", "go")) == {
        "/api/v1/shop/orders",
    }


def test_fastapi_router_prefix_chain():
    """APIRouter(prefix) + include_router(prefix) + app 级常量，三段都要拼上。"""
    assert paths(scan("py_prefix", "python")) == {
        "/api/v1/shop/orders",
        "/api/v1/shop/orders/{order_id}",
    }


def test_nestjs_global_prefix():
    """`app.setGlobalPrefix('api')` 写在 main.ts，要能给所有 controller 补上。"""
    assert paths(scan("ts_prefix", "typescript")) == {
        "/api/orders",
        "/api/orders/:id",
    }


def test_test_files_are_not_endpoints():
    """测试里注册的路由不对外暴露，默认不能出现在接口清单里。

    真实案例：gin 的 realworld 示例把路由注册抄进了 `articles/unit_test.go`，
    产出 `GET /test`、`POST /users` 这种根本不存在的接口，还会和真实的
    `/api/users` 混在一起，下游分不清哪个能打。
    """
    found = paths(scan("go_prefix", "go"))
    assert "/test-only" not in found
    assert not any("test" in p for p in found), found


def test_include_tests_switch_restores_them():
    """显式要求时仍能扫测试代码（排查测试里的路由冲突会用到）。"""
    r = scan_project(f"{FIXTURES}/go_prefix", languages=["go"], include_tests=True)
    assert "/test-only" in {c.endpoint.path for c in r.chains}


def test_paths_are_absolute_and_unique():
    """所有 path 以 `/` 开头，且同一 (方法, 路径) 不重复。"""
    for fixture, lang in (("go_prefix", "go"), ("py_prefix", "python"),
                          ("ts_prefix", "typescript")):
        r = scan(fixture, lang)
        seen = set()
        for c in r.chains:
            ep = c.endpoint
            assert ep.path.startswith("/"), f"{lang} 路径不是绝对路径：{ep.path}"
            assert "//" not in ep.path, f"{lang} 路径有重复斜杠：{ep.path}"
            assert ep.path == "/" or not ep.path.endswith("/"), \
                f"{lang} 路径有尾斜杠：{ep.path}"
            key = (ep.http_method, ep.path)
            assert key not in seen, f"{lang} 重复接口：{key}"
            seen.add(key)


def test_endpoint_id_is_stable_across_runs():
    """同一份源码扫两次必须得到完全相同的 id 与路径。

    前缀解析依赖"全部文件解析完后才求值"和调用点枚举顺序，这两步任何
    一处不稳定，下游按 id 做的关联就会失效。
    """
    a = [(c.endpoint.id, c.endpoint.path) for c in scan("go_prefix", "go").chains]
    b = [(c.endpoint.id, c.endpoint.path) for c in scan("go_prefix", "go").chains]
    assert a == b


def test_gin_use_only_affects_later_routes():
    """`v1.Use(AuthMiddleware(true))` 只对之后注册的路由生效。

    gin 的 Use 是"往当前组的 handler 链追加"，不是"整组生效"。忽略顺序会把
    注册、登录这类裸接口也标成有鉴权——真实项目里 `POST /api/users` 恰恰写在
    Use 之前，误标会让下游漏掉最该看的一类接口。
    """
    r = scan("go_auth_order", "go")
    auth_of = {
        (c.endpoint.http_method, c.endpoint.path): [a["expr"] for a in c.endpoint.auth]
        for c in r.chains
    }
    assert auth_of[("POST", "/api/users")] == []          # Use 之前注册，裸的
    assert auth_of[("GET", "/api/me")] == ["AuthMiddleware(true)"]  # Use 之后


def test_python_depends_alias_is_auth_but_plain_dep_is_not():
    """`CurrentUser = Annotated[..., Depends(get_current_user)]` 要算鉴权，
    `DbDep = Annotated[..., Depends(get_db)]` 不算。

    真实 FastAPI 项目几乎都把依赖包成别名，路由签名里只有 `user: CurrentUser`。
    不认别名，整个项目的 `auth` 会全空；不区分普通依赖，又会把数据库会话
    当成鉴权，两种都会让下游判断失真。
    """
    r = scan("py_prefix", "python")
    auth_of = {
        (c.endpoint.http_method, c.endpoint.path): [a["expr"] for a in c.endpoint.auth]
        for c in r.chains
    }
    assert auth_of[("POST", "/api/v1/shop/orders")] == ["get_current_user"]
    assert auth_of[("GET", "/api/v1/shop/orders/{order_id}")] == []


def test_nestjs_module_middleware_targets_specific_methods():
    """NestJS 的鉴权挂在 module 的 `forRoutes({path, method})` 上，精确到单个方法。

    同一个 controller 里 GET 公开、POST 要登录是常态，按 controller 整片打标
    会把公开接口也说成有鉴权。
    """
    r = scan("ts_prefix", "typescript")
    auth_of = {
        (c.endpoint.http_method, c.endpoint.path): [a["expr"] for a in c.endpoint.auth]
        for c in r.chains
    }
    assert auth_of[("POST", "/api/orders")] == ["AuthMiddleware"]
    assert auth_of[("GET", "/api/orders/:id")] == []
