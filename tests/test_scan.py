"""chainmap 回归测试。

**数据隔离约定**：本文件只读取 `tests/fixtures/` 下的通用样例代码
（`com.example.demo` 之类的假业务），不引用任何真实项目源码。
`demo/` 与 `demo_result*/` 只存在于开发机的本地工作副本，
已被 `.gitignore` 排除，永远不进入本仓库，也不进入分发包。

每条断言都对应一个曾经踩过的坑，注释里写明了它在防什么。
改坏任何一条，说明对应能力退化了。
"""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from chainmap import scan_project

FIXTURES = Path(__file__).resolve().parent / "fixtures"


@lru_cache(maxsize=None)
def scan(name: str, langs: tuple[str, ...], ignore_defaults: bool = True):
    """扫描某个 fixture 目录。样本很小，缓存结果避免重复解析。"""
    return scan_project(
        str(FIXTURES / name),
        languages=list(langs) or None,
        ignore_defaults=ignore_defaults,
    )


JAVA = ("java",)
ALL_LANGS = ("java", "go", "python", "typescript")


# ---------------------------------------------------------------- 接口发现

def test_java_finds_all_endpoints():
    r = scan("java_sample", JAVA)
    assert len(r.chains) == 2
    # v3.0 修正：方法级注解不带路径时不再拼出尾斜杠
    assert {c.endpoint.path for c in r.chains} == {"/api/users/{id}", "/api/users"}
    assert {c.endpoint.http_method for c in r.chains} == {"GET", "POST"}


def test_path_normalization():
    """防 path 不规范回归：曾经 `@PostMapping` 无参拼出 `/api/users/`，
    类级路径漏写前导斜杠则整条 path 不以 `/` 开头（真实项目里 499 条）。"""
    r = scan("path_norm", JAVA)
    paths = {c.endpoint.path for c in r.chains}
    assert paths == {
        "/admin/count",          # 方法注解无参，不产生尾斜杠
        "/admin/count/list",     # 类级缺前导斜杠，补成绝对路径
        "/admin/count/",         # 方法级显式 "/"，源码本意保留
        "${oss.http.prefix:}/oss/bucket",  # 占位符前缀不补前导斜杠
    }
    assert all(p.startswith("/") or p.startswith("${") for p in paths)


def test_endpoint_id_is_unique():
    """防 id 撞车回归：曾经同一方法映射多路由时 4 个接口 id 相同。"""
    r = scan("java_sample", JAVA)
    ids = [c.endpoint.id for c in r.chains]
    assert len(ids) == len(set(ids))
    assert all(len(i) == 12 for i in ids)


def test_handler_recorded_as_qualified_name():
    r = scan("java_sample", JAVA)
    ep = next(c.endpoint for c in r.chains if c.endpoint.http_method == "GET")
    assert ep.handler_class == "com.example.demo.controller.UserController"
    assert ep.handler_method == "findById"
    assert ep.language == "java"
    assert ep.location.file.endswith("UserController.java")


# ---------------------------------------------------------------- 链路解析

def test_java_layer_sequence():
    """防层级标签回归：曾经用方法名而非类限定名判断层级，标签全错。"""
    r = scan("java_sample", JAVA)
    chain = next(c for c in r.chains if c.endpoint.http_method == "GET")
    assert [n.layer for n in chain.nodes] == ["controller", "service_impl", "mapper"]
    assert [n.method_name for n in chain.nodes] == ["findById", "findById", "selectById"]


def test_parent_links_form_a_tree():
    r = scan("java_sample", JAVA)
    for chain in r.chains:
        assert chain.nodes[0].parent is None
        for i, node in enumerate(chain.nodes[1:], start=1):
            assert node.parent is not None
            assert 0 <= node.parent < i, "父节点必须指向前面的节点"


def test_all_languages_resolve_past_entrypoint():
    """防链路截断回归：曾经 Go/Python 只剩入口一层，因为局部变量没类型绑定。"""
    for name, lang in (
        ("java_sample", "java"), ("go_sample", "go"),
        ("python_sample", "python"), ("ts_sample", "typescript"),
    ):
        r = scan(name, (lang,))
        assert r.chains, f"{lang} 没发现任何接口"
        for chain in r.chains:
            assert len(chain.nodes) >= 3, f"{lang} 链路只有 {len(chain.nodes)} 层，疑似断链"
            assert chain.nodes[-1].layer == "mapper", f"{lang} 未到达数据访问层"


def test_chain_depth_is_bounded():
    """防链路爆炸回归：曾经同名方法全局兜底，单条链路涨到 870 层。"""
    r = scan("java_sample", JAVA)
    for chain in r.chains:
        assert len(chain.nodes) <= 12


def test_no_pojo_accessor_nodes():
    """防 POJO 噪声回归：曾经 getter/setter 占节点总数 58%。"""
    allowed = {"findById", "create", "selectById", "insert", "convert", "toEntity"}
    r = scan("java_sample", JAVA)
    for chain in r.chains:
        for node in chain.nodes:
            assert node.method_name in allowed, f"非分层组件方法进入了链路：{node.method_name}"


def test_node_kind_is_structured():
    """kind 必须是枚举值，消费方要靠它判断节点性质。"""
    r = scan("java_sample", JAVA)
    for chain in r.chains:
        for node in chain.nodes:
            assert node.kind in ("real", "framework", "cycle")


# ---------------------------------------------------------------- 实体

def test_entity_names_unique_per_chain():
    r = scan("java_sample", JAVA)
    chain = next(c for c in r.chains if c.endpoint.http_method == "GET")
    names = [e.name for e in chain.entities]
    assert len(names) == len(set(names))
    assert "UserVO" in names


def test_source_nodes_point_inside_array():
    r = scan("java_sample", JAVA)
    for chain in r.chains:
        for ent in chain.entities:
            for idx in ent.source_nodes:
                assert 0 <= idx < len(chain.nodes)


def test_endpoint_entities_carry_roles():
    r = scan("java_sample", JAVA)
    chain = next(c for c in r.chains if c.endpoint.http_method == "POST")
    roles = {e.name: e.roles for e in chain.entities}
    assert roles.get("UserCreateDTO") == ["param"]


# ------------------------------------------------- 语义字段（schema 2.2）

def test_title_priority_operation_over_javadoc():
    """契约优先级：@Operation.summary 高于文档注释首行。"""
    r = scan("java_semantic", JAVA)
    ep = next(c.endpoint for c in r.chains if c.endpoint.path == "/semantic/{id}")
    assert ep.title == "查询用户"
    assert ep.description == "按 ID 查询用户详情"


def test_title_falls_back_to_javadoc():
    r = scan("java_semantic", JAVA)
    ep = next(c.endpoint for c in r.chains if c.endpoint.path == "/semantic/doc-only")
    assert ep.title == "仅靠注释提供标题的接口"


def test_tags_inherited_from_class_annotation():
    r = scan("java_semantic", JAVA)
    for chain in r.chains:
        assert chain.endpoint.tags == ["用户管理"]


def test_tags_not_polluted_by_closing_paren():
    """防解析回归：注解参数解析曾把右括号当成裸值塞进 tags。"""
    r = scan("java_semantic", JAVA)
    for chain in r.chains:
        assert not any(t.strip() in (")", "(", "") for t in chain.endpoint.tags)


def test_auth_expression_captured():
    r = scan("java_semantic", JAVA)
    ep = next(c.endpoint for c in r.chains if c.endpoint.path == "/semantic/{id}")
    assert ep.auth == [{"annotation": "PreAuthorize", "expr": "hasRole('ADMIN')"}]

    legacy = next(c.endpoint for c in r.chains if c.endpoint.path == "/semantic/legacy")
    assert legacy.auth == [{"annotation": "Secured", "expr": "ROLE_DOCTOR"}]


def test_deprecated_and_hidden_flags():
    r = scan("java_semantic", JAVA)
    legacy = next(c.endpoint for c in r.chains if c.endpoint.path == "/semantic/legacy")
    assert legacy.deprecated is True
    assert legacy.hidden is True

    normal = next(c.endpoint for c in r.chains if c.endpoint.path == "/semantic/{id}")
    assert normal.deprecated is False
    assert normal.hidden is False


def test_annotation_args_keep_values():
    r = scan("java_semantic", JAVA)
    ep = next(c.endpoint for c in r.chains if c.endpoint.path == "/semantic/{id}")
    assert ep.annotation_args["operation"]["summary"] == "查询用户"
    assert ep.annotation_args["getmapping"]["value"] == "/{id}"


def test_annotation_args_can_be_disabled():
    """CLI --no-annotation-args 对应的 API 开关：只清空原始键值，语义字段保留。"""
    r = scan_project(
        str(FIXTURES / "java_semantic"), languages=["java"], emit_annotation_args=False
    )
    ep = next(c.endpoint for c in r.chains if c.endpoint.path == "/semantic/{id}")
    assert ep.annotation_args == {}
    assert ep.title == "查询用户"
    assert ep.tags == ["用户管理"]


def test_symbol_doc_keeps_raw_tags():
    r = scan("java_semantic", JAVA)
    chain = next(c for c in r.chains if c.endpoint.path == "/semantic/{id}")
    doc = chain.nodes[0].symbol.doc
    assert "查询单个用户" in doc
    assert "@param id 用户编号" in doc


# ------------------------------------------- 前端静态资源过滤（2.2 补丁）

def test_minified_and_static_assets_skipped():
    """防伪接口：min.js 与 Java 项目内嵌前端目录不应产出接口。"""
    r = scan("asset_filter", ALL_LANGS)
    assert r.stats.files_scanned == 1
    assert [c.endpoint.path for c in r.chains] == ["/real"]
    assert r.stats.languages.get("typescript", 0) == 0


def test_no_default_ignore_restores_assets():
    """开关必须可逆：关掉默认忽略后，前端脚本要能被扫到。"""
    r = scan("asset_filter", ALL_LANGS, ignore_defaults=False)
    assert r.stats.files_scanned == 3
    paths = {c.endpoint.path for c in r.chains}
    assert paths == {"/real", "/minified/fake", "/staticlib/fake"}


# ---------------------------------------------------------------- 契约

def test_schema_version():
    from chainmap.models import SCHEMA_VERSION

    r = scan("java_sample", JAVA)
    payload = r.to_dict()
    # 版本号只在 models.py 定义一份，文档与断言都对齐它；
    # 忘了升版本会让下游按旧字段表解析新结构。
    assert payload["schema_version"] == SCHEMA_VERSION == "3.4"
    assert set(payload) == {"schema_version", "project_root", "chains", "entities", "stats"}
    # v3.0 新增字段：自动模式下哪些语言没启用（grammar 未安装）
    assert isinstance(payload["stats"]["unavailable_languages"], list)
    # v3.1 新增字段：顶层实体清单条数
    assert payload["stats"]["entities_indexed"] == len(payload["entities"])


def test_sdk_default_loads_all_languages():
    """SDK 默认行为要和 CLI 对齐：不传 languages 时加载全部已安装适配器。

    曾经 scan_project() 不传 languages 只加载 Java，导致 TS/Go 文件被静默跳过。
    """
    r = scan_project(str(FIXTURES / "asset_filter"))
    available = set(r.stats.languages)
    assert available == {"java", "go", "python", "typescript"}
    # 装了 grammar 的语言都不会进 unavailable；缺的就是缺的，不能悄悄消失
    assert set(r.stats.unavailable_languages) <= available


def test_explicit_missing_grammar_raises():
    """显式点名一个语言却没有 grammar 时必须报错，不能静默返回空结果。"""
    import pytest
    with pytest.raises((RuntimeError, ValueError)):
        scan_project(str(FIXTURES / "java_sample"), languages=["rust"])


def test_semantic_keys_always_present():
    """新增字段的形状要稳定：即使语言没实现，key 也必须存在。"""
    keys = {
        "title", "description", "tags", "deprecated", "hidden",
        "auth", "annotation_args", "annotations", "entities", "duplicates",
    }
    for name, lang in (("java_sample", "java"), ("go_sample", "go")):
        r = scan(name, (lang,))
        for chain in r.chains:
            assert keys <= set(chain.endpoint.to_dict())


# ------------------------------------------------ 参数结构化与实体字段（3.1）

def _params_of(path: str) -> dict[str, dict]:
    """取某接口入口方法的参数详情，按参数名索引。"""
    r = scan("entity_fields", JAVA)
    chain = next(c for c in r.chains if c.endpoint.path == path)
    sym = chain.nodes[0].symbol
    assert sym is not None
    return {p.name: p.to_dict() for p in sym.param_details}


def test_param_source_inference():
    """参数来源必须按注解推导，推导不出就 unknown，不能猜。

    这直接决定下游把哪个参数当 body、哪个当 query 分析。
    """
    ps = _params_of("/param/save")
    assert ps["req"]["source"] == "body"        # @RequestBody
    assert ps["page"]["source"] == "query"      # @RequestParam
    assert ps["token"]["source"] == "header"    # @RequestHeader
    assert ps["sid"]["source"] == "cookie"      # @CookieValue
    assert ps["keyword"]["source"] == "query"   # 无注解的简单类型
    # 复杂类型无注解：绑定方式取决于 Content-Type，只能 unknown
    assert _params_of("/param/query/{id}")["filter"]["source"] == "unknown"


def test_param_required_and_description():
    """required 只认显式 required=false 或有默认值；参数级说明取 @Parameter。"""
    ps = _params_of("/param/save")
    assert ps["req"]["required"] is True
    assert ps["page"]["required"] is False       # @RequestParam(required = false)
    assert ps["size"]["required"] is False       # defaultValue = "10"
    assert ps["pn"]["description"] == "页码说明"
    assert "Valid" in ps["req"]["annotations"]   # 校验注解不能丢


def test_entity_fields_extracted():
    """实体必须带字段：下游识别敏感数据全靠它，只有类名等于没有。"""
    r = scan("entity_fields", JAVA)
    user_req = next(e for e in r.entities if e.qualified_name == "com.example.entity.UserReq")
    names = {f.name: f for f in user_req.fields}
    assert set(names) == {"userName", "phone", "age", "tags"}
    assert names["phone"].annotations == ["NotNull"]
    assert names["tags"].type == "List<String>"
    # 父类字段不展开，用 extends 指路
    assert user_req.extends == []


def test_entity_ref_qualified_name_disambiguation():
    """同名不同包的类不能混成一个：同包优先，仍有歧义就留空。"""
    r = scan("entity_fields", JAVA)
    same_pkg = next(c for c in r.chains if c.endpoint.path == "/entity/byPath/{id}")
    refs = {x.name: x.qualified_name for x in same_pkg.endpoint.entities}
    assert refs["UserReq"] == "com.example.entity.UserReq"   # 同包消歧
    assert refs["UserVO"] == "com.example.entity.UserVO"     # 全局唯一

    ambiguous = next(c for c in r.chains if c.endpoint.path == "/param/save")
    aref = {x.name: x.qualified_name for x in ambiguous.endpoint.entities}
    assert aref["UserReq"] == ""   # 两个候选都不同包 -> 宁可留空也不张冠李戴


def test_no_entity_fields_switch():
    """开关只清空字段，条目与限定名保留，形状不变。"""
    r = scan_project(str(FIXTURES / "entity_fields"), languages=["java"], emit_entity_fields=False)
    assert r.entities, "实体条目不能为空"
    assert all(e.fields == [] for e in r.entities)
    assert any(e.qualified_name == "com.example.entity.UserReq" for e in r.entities)


def test_scan_is_reproducible():
    """同一份源码扫两次，JSON 必须逐字节等价。

    tree-sitter 的 `QueryCursor.captures()` 不保证匹配顺序，实测同一文件连续
    提取三次顺序都不同；表现为同文件多个同名嵌套类被随机去重、链路同层节点
    顺序漂移。产出物要喂给下游工具，不可复现等于不可信。
    """
    a = scan_project(str(FIXTURES / "entity_fields"), languages=["java"]).to_dict()
    b = scan_project(str(FIXTURES / "entity_fields"), languages=["java"]).to_dict()
    assert a == b


def test_static_fields_excluded():
    """static 字段（serialVersionUID、常量表）不是实体数据结构，不进 fields。"""
    r = scan("entity_fields", JAVA)
    # UserReq 没有 static 字段，此处用 UserVO 反向确认没有混入常量
    for ent in r.entities:
        assert all(f.name != "serialVersionUID" for f in ent.fields)


# ------------------------------------------------- 继承解析（v3.2，extends_refs）

def test_extends_refs_same_package_wins():
    """同名父类时优先取同包那个，避免张冠李戴。

    两个 BaseEntity 分处 com.example.base 与 com.example.entity；
    OrderVo 在 com.example.entity 下，必须解析到同包那一个。
    """
    r = scan("schema32", JAVA)
    order = next(e for e in r.entities if e.name == "OrderVo")
    assert order.extends == ["BaseEntity"]          # 裸名形状不变
    assert order.extends_refs[0].qualified_name == "com.example.entity.BaseEntity"


def test_extends_refs_ambiguous_left_empty():
    """无同包候选时不猜，留空让下游知道解析不出来。"""
    r = scan("schema32", JAVA)
    web = next(e for e in r.entities if e.name == "WebVo")
    assert web.extends == ["BaseEntity"]
    assert web.extends_refs[0].qualified_name == ""


def test_extends_refs_kept_when_fields_off():
    """--no-entity-fields 只清字段，继承指路信息必须保留。

    继承来的字段要靠这条指向下游自己去找；连它一起清掉，下游就彻底拿不到父类字段。
    """
    r = scan_project(str(FIXTURES / "schema32"), languages=["java"], emit_entity_fields=False)
    order = next(e for e in r.entities if e.name == "OrderVo")
    assert order.fields == []
    assert order.extends_refs[0].qualified_name == "com.example.entity.BaseEntity"


# ------------------------------------------- 有效 HTTP 方法（v3.2，不改 id）

def test_http_method_effective_declared():
    """@GetMapping 这类本身就是具体方法，来源标 declared。"""
    r = scan("schema32", JAVA)
    ep = {c.endpoint.handler_method: c.endpoint for c in r.chains}["get"]
    assert (ep.http_method, ep.http_method_effective, ep.http_method_source) == (
        "GET", "GET", "declared"
    )


def test_http_method_effective_from_annotation():
    """@RequestMapping(method=...) 给的才是真实方法，来源标 annotation。"""
    r = scan("schema32", JAVA)
    ep = {c.endpoint.handler_method: c.endpoint for c in r.chains}["save"]
    assert ep.http_method == "ANY"           # 原字段不动
    assert ep.http_method_effective == "POST"
    assert ep.http_method_source == "annotation"


def test_http_method_effective_from_handler_name():
    """什么都没写时靠方法名前缀兜底，来源标 handler_name，下游自行判断可信度。"""
    r = scan("schema32", JAVA)
    ep = {c.endpoint.handler_method: c.endpoint for c in r.chains}["list"]
    assert ep.http_method_effective == "GET"
    assert ep.http_method_source == "handler_name"


def test_http_method_effective_unknown_keeps_any():
    """推不出就保持 ANY，不硬猜一个读写结论。"""
    r = scan("schema32", JAVA)
    ep = {c.endpoint.handler_method: c.endpoint for c in r.chains}["greeting"]
    assert ep.http_method_effective == "ANY"
    assert ep.http_method_source == "unknown"


def test_effective_method_does_not_change_id():
    """id 由 http_method 推导，补 effective 不能顺手改了它，否则历史产物全失效。"""
    from chainmap.models import make_endpoint_id

    r = scan("schema32", JAVA)
    ep = {c.endpoint.handler_method: c.endpoint for c in r.chains}["save"]
    assert ep.id == make_endpoint_id(
        "ANY", "/order/save", "com.example.web.OrderController.save"
    )


# ----------------------------------------------------- 索引文件（v3.2）

def test_index_matches_main_file():
    """索引与主文件必须 id 一一对应，count 如实。"""
    import json as _json
    from chainmap.emitter.index_emitter import emit_index

    r = scan("schema32", JAVA)
    idx = _json.loads(emit_index(r))
    assert idx["count"] == len(r.chains)
    assert {e["id"] for e in idx["endpoints"]} == {
        c["endpoint"]["id"] for c in r.to_dict()["chains"]
    }


def test_index_omits_heavy_fields():
    """索引是导航层：不得带上 nodes 明细、参数详情、实体字段这类重内容。"""
    import json as _json
    from chainmap.emitter.index_emitter import emit_index

    idx = _json.loads(emit_index(scan("schema32", JAVA)))
    for ep in idx["endpoints"]:
        assert "nodes" in ep and isinstance(ep["nodes"], int)   # 只有数量
        assert "param_details" not in _json.dumps(ep)
        assert "annotation_args" not in ep
        assert "fields" not in ep


def test_chain_doc_matches_main_file():
    """分片内容必须与主文件里那一条完全一致，否则下游读到的和索引对不上。"""
    import json as _json
    from chainmap.emitter.index_emitter import emit_chain_doc

    r = scan("schema32", JAVA)
    for chain in r.chains:
        doc = _json.loads(emit_chain_doc(chain))
        assert doc["endpoint_id"] == chain.endpoint.id
        assert doc["chain"] == chain.to_dict()


# ----------------------------------------------- CLI 开关（索引 / 分片）

def test_cli_writes_index_by_default(tmp_path):
    from chainmap.cli import main

    rc = main([
        "scan", str(FIXTURES / "schema32"), "-l", "java", "-o", str(tmp_path), "--quiet",
    ])
    assert rc == 0
    assert (tmp_path / "chainmap.json").exists()
    assert (tmp_path / "index.json").exists()
    assert not (tmp_path / "chains").exists()


def test_cli_no_index_switch(tmp_path):
    """--no-index 必须回到"只有完整文件"的旧行为。"""
    from chainmap.cli import main

    rc = main([
        "scan", str(FIXTURES / "schema32"), "-l", "java", "-o", str(tmp_path),
        "--no-index", "--quiet",
    ])
    assert rc == 0
    assert (tmp_path / "chainmap.json").exists()
    assert not (tmp_path / "index.json").exists()


def test_cli_split_by_endpoint(tmp_path):
    """分片数必须等于接口数，文件名就是 endpoint id。"""
    import json as _json
    from chainmap.cli import main

    rc = main([
        "scan", str(FIXTURES / "schema32"), "-l", "java", "-o", str(tmp_path),
        "--split-by-endpoint", "--quiet",
    ])
    assert rc == 0
    files = sorted((tmp_path / "chains").glob("*.json"))
    idx = _json.loads((tmp_path / "index.json").read_text(encoding="utf-8"))
    assert len(files) == idx["count"]
    assert {f.stem for f in files} == {e["id"] for e in idx["endpoints"]}


def test_schema32_new_keys_present():
    """v3.2 新增字段的形状要稳定：即使推不出值，key 也必须存在。"""
    for chain in scan("schema32", JAVA).chains:
        d = chain.endpoint.to_dict()
        assert "http_method_effective" in d and "http_method_source" in d
    for ent in scan("schema32", JAVA).entities:
        assert "extends_refs" in ent.to_dict()
