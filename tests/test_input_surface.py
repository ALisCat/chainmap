"""非 Java 语言的输入面回归测试（v3.3）。

**数据隔离约定**：只读取 `tests/fixtures/` 下的虚构样例，不引用真实项目源码。

为什么单独成文件：`test_scan.py` 覆盖的是语言无关的契约（链路结构、id 稳定性、
索引），这里覆盖的是"每种语言能不能把入参来源和数据结构说清楚"。后者是下游
安全分析的前提，退化时必须一眼定位到是哪个语言。

核心不变量：**语言覆盖不能静默缺失**。适配器没实现时产出的是空数组，而空数组
与"这个接口真的没有入参"在 JSON 里长得一模一样——下游会把带 body 的写接口当成
无输入接口。所以每个语言都要断言"至少判出一个来源"，而不是"有 key 就行"。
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


def _entry(r, path: str) -> dict[str, dict]:
    """取某接口入口符号的参数详情，按参数名索引。"""
    chain = next(c for c in r.chains if c.endpoint.path == path)
    sym = chain.nodes[0].symbol
    assert sym is not None
    return {p.name: p.to_dict() for p in sym.param_details}


def test_every_language_reports_input_surface():
    """四种语言都必须给出参数来源，不能让空数组冒充"无入参"。

    断言口径是"每个语言至少有一条接口把来源判出来"，不是"每条接口都有参数"：
    Go 的 `http.HandleFunc` 净 handler 从 `r` 里手动取值，静态扫描确实无从判定，
    这类空数组是诚实的。真正的退化是整门语言全空——那说明适配器没实现。
    """
    for fixture, lang in LANGS:
        r = scan(fixture, lang)
        assert r.chains, f"{lang} 没有发现接口"
        with_params = [
            chain for chain in r.chains
            if chain.nodes[0].symbol is not None and chain.nodes[0].symbol.param_details
        ]
        assert with_params, f"{lang} 整门语言没有任何接口产出 param_details"
        for chain in with_params:
            sources = {p.source for p in chain.nodes[0].symbol.param_details}
            assert sources - {"unknown"}, (
                f"{lang} {chain.endpoint.path} 有参数但来源全部是 unknown"
            )


# ---------------------------------------------------------------- Go

def test_go_param_sources_come_from_body_reads():
    """Go 的来源不在签名里，在函数体的读取动作里。"""
    r = scan("go_sample", "go")
    create = _entry(r, "/api/users")
    assert create["req"]["source"] == "body"
    assert create["req"]["type"] == "CreateUserReq"   # 从 `var req CreateUserReq` 回查

    detail = _entry(r, "/api/users/:id")
    assert detail["id"]["source"] == "path"               # c.Param
    assert detail["page"]["source"] == "query"            # c.Query
    assert detail["Authorization"]["source"] == "header"  # c.GetHeader


def test_go_framework_handles_are_not_params():
    """`w http.ResponseWriter, r *http.Request` 是框架句柄，不是输入面。"""
    assert _entry(scan("go_sample", "go"), "/api/legacy/{id}") == {}


def test_go_struct_fields_and_tags():
    """Go 的对外字段名与校验规则都在 struct tag 里，必须保留。"""
    r = scan("go_sample", "go")
    req = next(e for e in r.entities if e.name == "CreateUserReq")
    fields = {f.name: f for f in req.fields}
    assert set(fields) == {"Name", "Age", "Tags", "Phone"}
    assert 'json:"name"' in fields["Name"].annotations
    assert 'binding:"required,max=20"' in fields["Name"].annotations


def test_go_unexported_fields_skipped():
    """未导出字段不参与 JSON 编解码，不是对外数据结构。"""
    impl = next(e for e in scan("go_sample", "go").entities if e.name == "UserServiceImpl")
    assert impl.fields == []


# ---------------------------------------------------------------- Python

def test_python_fastapi_param_sources():
    """FastAPI 的参数装饰器就是绑定方式；路径模板兜住没写 Path() 的路径参数。"""
    r = scan("python_sample", "python")
    ps = _entry(r, "/api/users/{user_id}")
    assert ps["user_id"]["source"] == "path"     # 路径模板
    assert ps["page"]["source"] == "query"       # 标量参数默认 query
    assert ps["keyword"]["source"] == "query"    # Query(...)
    assert ps["keyword"]["description"] == "姓名模糊搜索"
    assert ps["token"]["source"] == "header"     # Header(...)

    body = _entry(r, "/api/users")
    assert body["req"]["source"] == "body"       # Body(...)
    assert body["req"]["type"] == "CreateUserReq"
    assert body["req"]["required"] is True       # Body(...) 表示必填

    avatar = _entry(r, "/api/users/{user_id}/avatar")
    assert avatar["user_id"]["source"] == "path"
    assert avatar["user_id"]["required"] is True  # Path(...)


def test_python_model_fields_keep_constraints():
    """pydantic 的 Field(...) 里有长度/正则约束，是输入面分析的关键信号。"""
    req = next(e for e in scan("python_sample", "python").entities if e.name == "CreateUserReq")
    fields = {f.name: f for f in req.fields}
    assert set(fields) == {"name", "age", "tags", "phone"}
    assert any("max_length=20" in a for a in fields["name"].annotations)
    assert fields["tags"].type == "list[str]"


# ---------------------------------------------------------------- TypeScript

def test_typescript_param_decorators():
    """NestJS 参数装饰器直接给出 source，不需要猜。"""
    r = scan("ts_sample", "typescript")
    ps = _entry(r, "/api/users/:id")
    assert ps["id"]["source"] == "path"          # @Param
    assert ps["detail"]["source"] == "query"     # @Query
    assert ps["detail"]["required"] is False     # `detail?: boolean`

    # `@Post('/')` 与 `@Post()` 都映射到 controller 根，尾斜杠已归一
    create = _entry(r, "/api/users")
    assert create["dto"]["source"] == "body"     # @Body
    assert create["dto"]["type"] == "CreateUserDto"


def test_typescript_dto_fields_with_validators():
    """DTO 字段上的 class-validator 装饰器就是输入校验规则。"""
    r = scan("ts_sample", "typescript")
    dto = next(e for e in r.entities if e.name == "CreateUserDto")
    fields = {f.name: f for f in dto.fields}
    assert set(fields) == {"name", "age", "phone"}
    assert "IsString()" in fields["name"].annotations
    assert "MaxLength(20)" in fields["name"].annotations


def test_typescript_constructor_injection_is_not_a_field():
    """构造函数注入是依赖，不是数据结构。"""
    ctrl = next(e for e in scan("ts_sample", "typescript").entities
                if e.name == "UserController")
    assert ctrl.fields == []


# ---------------------------------------------------------------- 结构一致性

@lru_cache(maxsize=None)
def _mixed():
    """把整个 fixtures 目录当多语言项目扫一次，四种语言的结果在同一份 JSON 里。"""
    return scan_project(str(FIXTURES), languages=None, ignore_defaults=True)


def _keysets(result) -> dict[str, dict[str, set[str]]]:
    """按语言收集各类对象的键集合（并集，只收非空对象）。"""
    out: dict[str, dict[str, set[str]]] = {}
    for chain in result.chains:
        lang = chain.endpoint.language
        buckets = out.setdefault(lang, {k: set() for k in
                                        ("endpoint", "symbol", "param", "entity", "field")})
        buckets["endpoint"] |= set(chain.endpoint.to_dict())
        for node in chain.nodes:
            sym = node.symbol
            if sym is None:
                continue
            buckets["symbol"] |= set(sym.to_dict())
            for p in sym.param_details:
                buckets["param"] |= set(p.to_dict())
    for ent in result.entities:
        buckets = out.setdefault(ent.language, {k: set() for k in
                                               ("endpoint", "symbol", "param", "entity", "field")})
        buckets["entity"] |= set(ent.to_dict())
        for f in ent.fields:
            buckets["field"] |= set(f.to_dict())
    return out


def test_json_shape_is_language_independent():
    """四种语言产出的字段集合必须完全一致。

    共用同一套 dataclass 序列化，字段名/层级/数组形状不该随语言变。一旦某个
    适配器自己拼了 dict 或漏填字段，下游就可能遇到"这个语言的 endpoint 没有
    location"这类差异，解析代码被迫按语言分支。有这条断言，任何漂移都会暴露。
    """
    sets = _keysets(_mixed())
    assert {"java", "go", "python", "typescript"} <= set(sets), f"缺少语言：{set(sets)}"
    base = sets["java"]
    for lang, buckets in sets.items():
        if lang == "java":
            continue
        for kind, keys in base.items():
            assert buckets[kind] == keys, (
                f"{lang} 的 {kind} 字段与 Java 不一致："
                f"缺 {sorted(keys - buckets[kind])}，多 {sorted(buckets[kind] - keys)}"
            )
