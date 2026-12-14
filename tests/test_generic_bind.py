"""泛型绑定与工具类过滤的回归测试（v3.4）。

两条都是真实项目暴露出来的：

1. **泛型实参让链路断掉**——某开源后台项目的 `AuthController` 字段是
   `private AuthService<HttpServletRequest> authService;`，实现类是
   `class SimpleWebAuthServiceImpl implements AuthService<HttpServletRequest>`。
   两处都带 `<...>`，按类名查表就查不到，`/auth/check` 停在深度 1。
2. **大小写不敏感匹配的副作用**——`COMPONENT_NAME` 为了 Go 的 snake_case 包名
   必须忽略大小写，于是 `TLSSigAPIv2` 里的 "APIv2" 命中了 `Api`，工具类被拉进
   链路（内部项目 `/calls/signature` 深度 4→5）。

第 2 条的修法不能一刀切排除 util 包：`common.util.MultiLanguageService`
就在 util 包里，砍掉会漏真实下游。所以规则是"util 包 + 没有分层强后缀才排除"。
"""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from chainmap import scan_project

FIXTURES = Path(__file__).resolve().parent / "fixtures"


@lru_cache(maxsize=None)
def _scan():
    return scan_project(str(FIXTURES / "java_generic_bind"), languages=["java"])


def _chain(path: str):
    return next(c for c in _scan().chains if c.endpoint.path == path)


def test_generic_implements_binds_implementation():
    """`implements AuthService<HttpServletRequest>` 的实参被剥掉，接口能绑到实现类。"""
    chain = _chain("/auth/check")
    names = [n.symbol.qualified_name for n in chain.nodes if n.symbol]
    assert "com.example.generic.auth.SimpleAuthServiceImpl.check" in names, names


def test_generic_field_type_still_resolves():
    """字段声明带泛型实参时，receiver 的类型仍能解析到接口。"""
    chain = _chain("/auth/check")
    assert chain.resolved_depth >= 2, [n.method_name for n in chain.nodes]
    assert any(n.layer == "service_impl" for n in chain.nodes), [
        n.layer for n in chain.nodes
    ]


def test_util_package_sdk_class_excluded():
    """util 包里的厂商 SDK 工具类（`CloudSignerAPIv2`）不进链路。"""
    chain = _chain("/auth/check")
    names = [n.symbol.qualified_name for n in chain.nodes if n.symbol]
    assert not any("CloudSignerAPIv2" in n for n in names), names


def test_util_package_service_still_followed():
    """util 包里的 `TokenService` 有分层强后缀，仍然作为下游进链路。"""
    chain = _chain("/auth/check")
    names = [n.symbol.qualified_name for n in chain.nodes if n.symbol]
    assert any("TokenService" in n for n in names), names
