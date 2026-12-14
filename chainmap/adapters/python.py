"""Python 适配器。

接口发现：@app.get/post/...、@router.get、Django path()/re_path()
实现绑定：类继承 + 方法名匹配 + 类型注解
"""
from __future__ import annotations

import re
from dataclasses import replace
from pathlib import Path

from tree_sitter import Language, Node

import tree_sitter_python as tsp

from ..core.adapter import LanguageAdapter, doc_body, path_param_names
from ..models import (
    CallSite, Endpoint, EntityDef, EntityRef, FieldInfo, LocalVar, Location,
    ParamInfo, Symbol, make_endpoint_id,
)

ROUTE_DECORATORS = {"get", "post", "put", "delete", "patch", "route", "api_route", "view"}

# FastAPI 上这些路由装饰器遵循"参数声明即来源"的语义：标量参数默认取 query，
# pydantic 模型参数默认取 body。Flask 的 `@app.route` 不是这套语义，参数从
# `request.*` 里手动读，所以两者要分开处理。
FASTAPI_ROUTES = {"get", "post", "put", "delete", "patch", "api_route"}

# FastAPI 参数来源装饰器 → source
PARAM_SOURCES = {
    "query": "query", "path": "path", "body": "body", "header": "header",
    "cookie": "cookie", "form": "form", "file": "form",
}

# Flask 侧从 `request.<属性>` 读入参 → source
FLASK_SOURCES = {
    "args": "query", "values": "query", "form": "form", "files": "form",
    "json": "body", "data": "body", "headers": "header", "cookies": "cookie",
}

# 标量类型：FastAPI 下无注解且不在路径模板里的标量参数一律走 query
SCALAR_TYPES = {
    "int", "str", "float", "bool", "bytes", "any", "decimal", "date",
    "datetime", "time", "timedelta", "uuid", "uuid4",
}

# FastAPI 注入的框架对象（整个请求/响应/上传流），不是某个请求输入字段。
FRAMEWORK_OBJECTS = {
    "request", "response", "backgroundtasks", "websocket", "uploadfile",
    "starletterequest", "httprequest",
}

# 鉴权特征：Python 没有统一声明方式，只能认 `Depends(get_current_user)`
# 这类依赖名与 `@login_required` 这类装饰器名。名字不带鉴权语义的一律不记，
# 否则 `Depends(get_db)` 会被误当成"这个接口要鉴权"。
AUTH_HINTS = re.compile(
    r"(auth|login|token|jwt|permission|role|current_user|user_id|security|guard|verify)",
    re.IGNORECASE,
)


def docstring_text(raw: str) -> str:
    """把三引号字符串洗成正文并统一缩进。"""
    s = (raw or "").strip()
    for quote in ('"""', "'''"):
        if s.startswith(quote) and s.endswith(quote) and len(s) >= 6:
            s = s[3:-3]
            break
    lines = [ln.rstrip() for ln in s.splitlines()]
    while lines and not lines[0].strip():
        lines.pop(0)
    while lines and not lines[-1].strip():
        lines.pop()
    indent = min((len(ln) - len(ln.lstrip()) for ln in lines if ln.strip()), default=0)
    return "\n".join(ln[indent:] if ln.strip() else "" for ln in lines)


class PythonAdapter(LanguageAdapter):
    name = "python"
    extensions = (".py",)
    route_annotations = tuple(sorted(ROUTE_DECORATORS))

    def __init__(self) -> None:
        super().__init__()
        # FastAPI 的路径前缀分三处写：`APIRouter(prefix="/items")`、
        # `include_router(..., prefix="/x")`、以及 app 级 `settings.API_V1_STR`。
        # 装饰器里只有最后一段，前缀要等全部文件解析完再回填（见 finalize）。
        self._router_prefixes: dict[tuple[str, str], str] = {}
        self._includes: list[tuple[str, str, str, str]] = []
        self._consts: dict[str, str] = {}
        self._route_sites: list[tuple[tuple[str, str], str, Endpoint]] = []
        # `SessionDep = Annotated[Session, Depends(get_session)]` 这类依赖别名。
        # 它们是 FastAPI 的注入点，不是请求输入字段，不能登记成 unknown 参数——
        # 下游会以为接口有个来源不明的入参。
        # 别名 → 原始表达式文本（`Annotated[User, Depends(get_current_user)]`）。
        # 只存名字不够：判断这层依赖是不是鉴权，要看被依赖的函数名。
        self._dep_aliases: dict[str, str] = {}

    def make_language(self) -> Language:
        return Language(tsp.language())

    def queries(self) -> dict[str, str]:
        return {
            "func": "(function_definition) @f",
            "class": "(class_definition) @c",
            "decorated": "(decorated_definition) @d",
            "decorator": "(decorator) @d",
            "call": "(call) @c",
            "typed": "(typed_parameter) @t",
        }

    # ---------- 工具 ----------
    def _func_name(self, node: Node, source: bytes) -> str:
        n = node.child_by_field_name("name")
        return self.text(n, source) if n else ""

    def _type_name(self, node: Node, source: bytes) -> str:
        if node is None:
            return ""
        # type 节点内含 identifier / attribute
        for ch in node.children:
            if ch.type in ("identifier", "attribute", "subscript"):
                return self.text(ch, source)
        return self.text(node, source)

    def _param_types(self, node: Node, source: bytes) -> tuple[list[str], str]:
        params: list[str] = []
        params_node = node.child_by_field_name("parameters")
        if params_node:
            for ch in params_node.named_children:
                if ch.type == "typed_parameter":
                    t = ch.child_by_field_name("type")
                    if t:
                        params.append(self._type_name(t, source))
        ret = self._type_name(node.child_by_field_name("return_type"), source)
        return params, ret

    def _entities(self, params: list[str], ret: str) -> list[EntityRef]:
        skip = {"int", "str", "bool", "float", "list", "dict", "None", "Any", "bytes"}
        out: list[EntityRef] = []
        seen: set[tuple[str, str]] = set()
        for p in params:
            for n in [p]:
                if n and n not in skip and (n, "param") not in seen:
                    seen.add((n, "param"))
                    out.append(EntityRef(name=n, role="param"))
        if ret and ret not in skip and (ret, "return") not in seen:
            out.append(EntityRef(name=ret, role="return"))
        return out

    def _decorator_info(self, dec: Node, source: bytes) -> tuple[str, str]:
        """返回 (装饰器名, 路径)。"""
        expr = dec.named_children[0] if dec.named_children else None
        name, path = "", ""
        if expr and expr.type == "call":
            fn = expr.child_by_field_name("function")
            if fn and fn.type == "attribute":
                at = fn.child_by_field_name("attribute")
                name = self.text(at, source) if at else ""
            elif fn:
                name = self.text(fn, source)
            args = expr.child_by_field_name("arguments")
            if args:
                for a in args.named_children:
                    if a.type == "string":
                        path = self.unwrap_string(a, source)
                        break
        return name, path

    def _decorator_kwargs(self, dec: Node, source: bytes) -> dict:
        """取装饰器的关键字参数，按字面量类型还原值（字符串/布尔/字符串列表）。

        FastAPI 把 `summary`/`description`/`tags`/`deprecated`/`include_in_schema`
        写在装饰器参数里，等价于 Spring 的 `@Operation`。原始键值同时进
        `annotation_args`，下游想自己判断时不用再回读源码。
        """
        out: dict = {}
        expr = dec.named_children[0] if dec.named_children else None
        if expr is None or expr.type != "call":
            return out
        args = expr.child_by_field_name("arguments")
        if args is None:
            return out
        for a in args.named_children:
            if a.type != "keyword_argument":
                continue
            knode = a.child_by_field_name("name")
            vnode = a.child_by_field_name("value")
            if knode is None or vnode is None:
                continue
            key = self.text(knode, source)
            if vnode.type == "string":
                out[key] = self.unwrap_string(vnode, source)
            elif vnode.type == "true":
                out[key] = "true"
            elif vnode.type == "false":
                out[key] = "false"
            elif vnode.type == "list":
                out[key] = [
                    self.unwrap_string(x, source) for x in vnode.named_children
                    if x.type == "string"
                ]
            else:
                out[key] = self.text(vnode, source)
        return out

    def _doc_of(self, func: Node, source: bytes) -> str:
        """取函数 docstring 原文；没有 docstring 时退回函数上方的 `#` 注释。"""
        body = func.child_by_field_name("body")
        if body is not None and body.named_children:
            first = body.named_children[0]
            if (first.type == "expression_statement" and first.named_children
                    and first.named_children[0].type == "string"):
                return docstring_text(self.text(first.named_children[0], source))
        return self._comment_above(func, source)

    def _comment_above(self, node: Node, source: bytes) -> str:
        """向上收集紧邻的 `#` 注释行。"""
        prev = node.prev_named_sibling
        if prev is None or prev.type != "comment":
            return ""
        lines: list[str] = []
        line = node.start_point[0]
        while prev is not None and prev.type == "comment" and prev.end_point[0] >= line - 1:
            lines.append(self.text(prev, source).lstrip("#").strip())
            line = prev.start_point[0]
            prev = prev.prev_named_sibling
        lines.reverse()
        return "\n".join(lines)

    def _semantics(self, kwargs: dict, doc: str) -> dict:
        """提炼接口语义：显式装饰器参数优先，docstring 兜底。

        与 Java 同一套优先级：`summary` > 注释首行，`description` > 注释其余行。
        """
        body = doc_body(doc)
        title = str(kwargs.get("summary") or "")
        desc = str(kwargs.get("description") or "")
        if not title and body:
            title = body[0]
            body = body[1:]
        if not desc:
            # `Deprecated:` 是标记行，不是接口说明，不该混进 description
            rest = [ln for ln in body if not ln.lower().startswith("deprecated:")]
            if rest:
                desc = "\n".join(rest)
        tags = kwargs.get("tags") or []
        if isinstance(tags, str):
            tags = [t.strip() for t in tags.split(",") if t.strip()]
        deprecated = (
            str(kwargs.get("deprecated", "")).lower() == "true"
            or "deprecated" in (doc or "").lower()
        )
        hidden = str(kwargs.get("include_in_schema", "")).lower() == "false"
        return {
            "title": title,
            "description": desc,
            "tags": [t for t in tags if isinstance(t, str) and t],
            "deprecated": deprecated,
            "hidden": hidden,
        }

    def _auth(self, func: Node, decs: list[Node], source: bytes) -> list[dict[str, str]]:
        """识别鉴权：`@login_required` 这类装饰器，`Depends(get_current_user)`
        这类依赖。名字不带鉴权语义的依赖（`get_db`）不记，避免把普通注入当鉴权。
        """
        out: list[dict[str, str]] = []
        for d in decs:
            name, _ = self._decorator_info(d, source)
            if name and AUTH_HINTS.search(name):
                out.append({"annotation": name, "expr": ""})
        params_node = func.child_by_field_name("parameters")
        if params_node is None:
            return out
        for ch in params_node.named_children:
            _n, ptype, value = self._param_parts(ch, source)
            if value is not None and value.type == "call":
                fn = value.child_by_field_name("function")
                fname = self.text(fn, source).split(".")[-1] if fn is not None else ""
                if fname != "Depends":
                    continue
                args = value.child_by_field_name("arguments")
                dep = next((self.text(a, source) for a in
                            (args.named_children if args is not None else [])), "")
                if dep and AUTH_HINTS.search(dep):
                    out.append({"annotation": "Depends", "expr": dep})
                continue
            # `current_user: CurrentUser`，而 CurrentUser 定义为
            # `Annotated[User, Depends(get_current_user)]`。真实项目几乎都这么写，
            # 不认别名等于整个项目都没有鉴权标注。
            base = re.sub(r"^(Optional|Annotated)\[(.*)\]$", r"\2", ptype).strip()
            base = re.split(r"[\[,|]", base)[0].strip().split(".")[-1]
            raw = self._dep_aliases.get(base)
            if not raw:
                continue
            m = re.search(r"Depends\(\s*([A-Za-z_][\w.]*)", raw)
            dep = m.group(1) if m else raw
            if AUTH_HINTS.search(dep) and not any(a["expr"] == dep for a in out):
                out.append({"annotation": "Depends", "expr": dep})
        return out

    # ---------- 请求输入面 ----------
    def _route_of(self, func: Node, source: bytes) -> tuple[str, str]:
        """取函数所属的路由装饰器 (名字, 路径)，非接口函数返回空对。

        `extract_endpoints` 已经算过一遍，但参数来源需要同样的信息（路径模板决定
        哪些参数是 path、装饰器名决定是 FastAPI 还是 Flask 语义），且符号提取
        与接口提取是两条独立路径，只能各自算。
        """
        parent = func.parent
        if parent is None or parent.type != "decorated_definition":
            return "", ""
        for d in parent.children:
            if d.type != "decorator":
                continue
            name, path = self._decorator_info(d, source)
            if name.lower() in ROUTE_DECORATORS:
                return name.lower(), path
        return "", ""

    def _param_parts(self, node: Node, source: bytes) -> tuple[str, str, Node | None]:
        """拆出一个形参的 (名字, 类型文本, 默认值节点)。"""
        name = ""
        ptype = ""
        for sub in node.named_children:
            if sub.type == "identifier" and not name:
                name = self.text(sub, source)
        tnode = node.child_by_field_name("type")
        if tnode is None:
            for sub in node.named_children:
                if sub.type == "type":
                    tnode = sub
                    break
        if tnode is not None:
            ptype = self.text(tnode, source).strip()
        value = node.child_by_field_name("value")
        if value is None:
            # Python grammar 里赋值的默认值字段叫 right（`x: int = 1`）
            value = node.child_by_field_name("right")
        if value is None:
            for sub in reversed(node.named_children):
                if sub.type in ("call", "none", "integer", "float", "string",
                                "list", "dictionary", "true", "false", "unary_operator"):
                    value = sub
                    break
        return name, ptype, value

    def _params(
        self, node: Node, source: bytes, route_name: str = "",
        route_path: str = "", pydantic: frozenset[str] = frozenset(),
    ) -> list[ParamInfo]:
        """解析形参列表，给出每个参数的来源、类型、必填性。

        优先级：显式来源装饰器（`Query()/Body()/Header()`）> 路径模板 > pydantic
        模型（body）> FastAPI 标量默认（query）> unknown。最后一步宁可 unknown：
        `dto: SomeReq` 若 SomeReq 定义在别的文件、无法确认是不是 pydantic 模型，
        猜 query 会让下游把一个 JSON body 当成查询串分析。
        """
        params_node = node.child_by_field_name("parameters")
        if params_node is None:
            return []
        path_names = path_param_names(route_path)
        is_fastapi = route_name in FASTAPI_ROUTES
        out: list[ParamInfo] = []
        for ch in params_node.named_children:
            if ch.type in ("list_splat_pattern", "dictionary_splat_pattern",
                           "positional_separator", "keyword_separator"):
                continue
            name, ptype, value = self._param_parts(ch, source)
            if not name or name in ("self", "cls"):
                continue

            kind = "unknown"
            anns: list[str] = []
            desc = ""
            required = value is None
            if value is not None and value.type == "call":
                fn = value.child_by_field_name("function")
                fname = self.text(fn, source).split(".")[-1] if fn is not None else ""
                args = value.child_by_field_name("arguments")
                if fname.lower() in PARAM_SOURCES:
                    kind = PARAM_SOURCES[fname.lower()]
                    anns.append(fname)
                elif fname == "Depends":
                    anns.append("Depends")   # 依赖注入，来源由被依赖项决定
                if kind != "unknown" and args is not None:
                    # FastAPI 的约定：`Query(...)` 必填，`Query(None)` / `Query("x")` 可选
                    first = next(iter(args.named_children), None)
                    required = first is not None and first.type == "ellipsis"
                    for a in args.named_children:
                        if a.type != "keyword_argument":
                            continue
                        knode = a.child_by_field_name("name")
                        vnode = a.child_by_field_name("value")
                        if knode is None or vnode is None:
                            continue
                        key = self.text(knode, source)
                        if key == "description" and vnode.type == "string":
                            desc = self.unwrap_string(vnode, source)
                        elif key == "default" and vnode.type != "ellipsis":
                            required = False

            if kind == "unknown":
                base = re.sub(r"^(Optional|Annotated)\[(.*)\]$", r"\2", ptype).strip()
                base = re.split(r"[\[,|]", base)[0].strip().split(".")[-1]
                if base in self._dep_aliases or base.lower() in FRAMEWORK_OBJECTS:
                    # 依赖注入与框架对象不是请求输入面，整条跳过
                    continue
                if name in path_names:
                    kind = "path"
                elif is_fastapi and base in pydantic:
                    kind = "body"
                elif is_fastapi and base.lower() in SCALAR_TYPES:
                    kind = "query"
                elif (
                    is_fastapi and value is None and base[:1].isupper()
                    and base.isidentifier()
                ):
                    # 大驼峰类型 + 无默认值 = pydantic/dataclass 模型，FastAPI 按 body 收。
                    # 模型常定义在别的文件（`from app.models import ItemCreate`），
                    # 拿不到定义就不能查证，但"类类型参数即 body"是框架的硬规则，
                    # 不是猜测。标量类型走上面的 query 分支，不会误伤。
                    kind = "body"
            out.append(ParamInfo(
                name=name, type=ptype, source=kind, annotations=anns,
                description=desc, required=required,
            ))
        return out

    # ---------- Flask：从 request.* 读取入参 ----------
    def _flask_params(
        self, node: Node, source: bytes, route_path: str = ""
    ) -> list[ParamInfo]:
        """Flask 没有参数级来源注解，来源写在函数体里：`request.args.get("q")`。

        只登记能确认的读取动作；`request` 整体传下去（`service.handle(request)`）
        这类拿不到字段名的写法不登记，避免产出无名字的伪参数。
        """
        body = node.child_by_field_name("body")
        if body is None:
            return []
        out: list[ParamInfo] = []
        seen: set[str] = set()

        def add(name: str, kind: str, ptype: str) -> None:
            if not name or name in seen:
                return
            seen.add(name)
            out.append(ParamInfo(name=name, type=ptype, source=kind))

        for n in self.walk(body):
            seg = ""
            if n.type == "call":
                fn = n.child_by_field_name("function")
                txt = self.text(fn, source) if fn is not None else ""
                if not txt.startswith("request."):
                    continue
                seg = txt.split(".")[1]
                args = n.child_by_field_name("arguments")
                name = ""
                if args is not None:
                    for a in args.named_children:
                        if a.type == "string":
                            name = self.unwrap_string(a, source)
                            break
                kind = FLASK_SOURCES.get(seg)
                if kind:
                    add(name or seg, kind, "string")
            elif n.type == "subscript":
                val = n.child_by_field_name("value")
                txt = self.text(val, source) if val is not None else ""
                if not txt.startswith("request."):
                    continue
                seg = txt.split(".")[1]
                kind = FLASK_SOURCES.get(seg)
                idx = n.child_by_field_name("subscript")
                if kind is None or idx is None or idx.type != "string":
                    continue
                add(self.unwrap_string(idx, source), kind, "string")
        return out

    # ---------- 接口发现 ----------
    def _collect_routing(self, root: Node, source: bytes, rel_path: str) -> None:
        """收集 FastAPI 的三段前缀：APIRouter(prefix=)、include_router(prefix=)、常量。

        `@router.get("/")` 里的 `"/"` 是相对 router 的；router 的前缀在另一个变量上，
        而这个 router 又可能被 `include_router` 拼进更上层的前缀。只看装饰器会把
        `/api/v1/items/` 记成 `/`，下游连接口属于哪个业务域都看不出来。
        """
        for node in self.walk(root):
            if node.type == "assignment":
                left = node.child_by_field_name("left")
                right = node.child_by_field_name("right")
                if left is None or right is None or left.type != "identifier":
                    continue
                var = self.text(left, source)
                if right.type == "string":
                    # `API_V1_STR: str = "/api/v1"`：类型注解在字节点上，
                    # 值仍挂在 assignment 的 right，直接当常量收。
                    # 只收全大写名——Python 的常量惯例，能避开函数内
                    # `token_type = "bearer"` 这类局部变量污染前缀解析。
                    if var.isupper():
                        self._consts.setdefault(var, self.unwrap_string(right, source))
                elif right.type == "call":
                    fn = right.child_by_field_name("function")
                    fname = self.text(fn, source).split(".")[-1] if fn is not None else ""
                    if fname == "APIRouter":
                        kw = self._call_kwargs(right, source)
                        self._router_prefixes[(rel_path, var)] = str(kw.get("prefix", ""))
                    elif fname == "Depends":
                        self._dep_aliases[var] = self.text(right, source)
                elif right.type == "subscript":
                    # `SessionDep = Annotated[Session, Depends(get_session)]`
                    raw_dep = self.text(right, source)
                    if "Depends(" in raw_dep:
                        self._dep_aliases[var] = raw_dep
            elif node.type == "call":
                fn = node.child_by_field_name("function")
                if fn is None or fn.type != "attribute":
                    continue
                attr = fn.child_by_field_name("attribute")
                if attr is None or self.text(attr, source) != "include_router":
                    continue
                obj = fn.child_by_field_name("object")
                args = node.child_by_field_name("arguments")
                if obj is None or args is None:
                    continue
                target = ""
                prefix = ""
                for a in args.named_children:
                    if a.type == "keyword_argument":
                        knode = a.child_by_field_name("name")
                        vnode = a.child_by_field_name("value")
                        if knode is not None and vnode is not None and self.text(knode, source) == "prefix":
                            prefix = self._raw_str(vnode, source)
                    elif not target:
                        target = self.text(a, source)
                if target:
                    self._includes.append(
                        (rel_path, self.text(obj, source), target, prefix)
                    )

    def _call_kwargs(self, call: Node, source: bytes) -> dict:
        """取一次调用的关键字参数（字符串/布尔/列表字面量还原值）。"""
        out: dict = {}
        args = call.child_by_field_name("arguments")
        if args is None:
            return out
        for a in args.named_children:
            if a.type != "keyword_argument":
                continue
            knode = a.child_by_field_name("name")
            vnode = a.child_by_field_name("value")
            if knode is None or vnode is None:
                continue
            out[self.text(knode, source)] = self._raw_str(vnode, source)
        return out

    def _raw_str(self, node: Node, source: bytes) -> str:
        """字符串字面量取内容，其余表达式原样保留——常量可能还没被扫到。"""
        if node.type == "string":
            return self.unwrap_string(node, source)
        return self.text(node, source)

    def _resolve_prefix(self, raw: str) -> str:
        """把前缀表达式还原成值：`"/x"` → `/x`，`settings.API_V1_STR` → `/api/v1`。

        常量在别的文件里定义，而文件解析顺序不保证，所以求值必须延后到收尾阶段。
        查不到就返回空串——不猜，让下游看到"没有前缀"而不是一个假路径。
        """
        raw = (raw or "").strip()
        if len(raw) >= 2 and raw[0] in "\"'" and raw[-1] == raw[0]:
            raw = raw[1:-1]
        if raw.startswith("/") or not raw:
            return raw                      # 已经是路径字面量
        if raw in self._consts:
            return self._consts[raw]
        return self._consts.get(raw.split(".")[-1], "")

    def extract_endpoints(self, root, source, rel_path, package="") -> list[Endpoint]:
        endpoints: list[Endpoint] = []
        self._collect_routing(root, source, rel_path)
        for dec_def in self.captures(root, "decorated").get("d", []):
            func = None
            decorators: list[Node] = []
            for ch in dec_def.children:
                if ch.type == "decorator":
                    decorators.append(ch)
                elif ch.type == "function_definition":
                    func = ch
            if func is None:
                continue
            hit = None
            hit_node = None
            for d in decorators:
                name, path = self._decorator_info(d, source)
                if name.lower() in ROUTE_DECORATORS:
                    hit, hit_node = (name, path), d
                    break
            if not hit:
                continue
            name, path = hit
            fname = self._func_name(func, source)
            params, ret = self._param_types(func, source)
            qname = f"{package}.{fname}" if package else fname
            http_method = name.upper()
            eid = make_endpoint_id(http_method, path or "/", qname)
            kwargs = self._decorator_kwargs(
                next(d for d in decorators if self._decorator_info(d, source)[0] == name),
                source,
            )
            sem = self._semantics(kwargs, self._doc_of(func, source))
            endpoints.append(Endpoint(
                id=eid, http_method=http_method, path=path or "/",
                handler_class=package or rel_path, handler_method=fname,
                language=self.name, location=self.loc(func, rel_path),
                annotations=[name], entities=self._entities(params, ret),
                title=sem["title"], description=sem["description"],
                tags=sem["tags"], deprecated=sem["deprecated"], hidden=sem["hidden"],
                auth=self._auth(func, decorators, source),
                annotation_args={name.lower(): kwargs} if self.emit_annotation_args else {},
            ))
            self._route_sites.append(((rel_path, self._decorator_receiver(hit_node, source)),
                                      path or "/", endpoints[-1]))
        return endpoints

    def _decorator_receiver(self, dec: Node, source: bytes) -> str:
        """`@router.get(...)` 的接收者（`router`）；`@app.get` 时是 `app`。"""
        expr = dec.named_children[0] if dec.named_children else None
        if expr is None or expr.type != "call":
            return ""
        fn = expr.child_by_field_name("function")
        if fn is None or fn.type != "attribute":
            return ""
        obj = fn.child_by_field_name("object")
        return self.text(obj, source) if obj is not None else ""

    def finalize(self, endpoints: list[Endpoint]) -> list[Endpoint]:
        """把 APIRouter / include_router 的前缀补进路径。

        FastAPI 项目几乎都把前缀拆在三处：路由文件里 `APIRouter(prefix="/items")`、
        聚合文件里 `include_router(items.router)`、入口里
        `include_router(api_router, prefix=settings.API_V1_STR)`。
        只读装饰器会把 `/api/v1/items/{id}` 记成 `/{id}`，路径完全不可用。
        """
        if not self._route_sites:
            return endpoints

        # 模块短名 → 文件，用于解析 `include_router(items.router)` 这类跨文件引用
        by_stem: dict[str, list[tuple[str, str]]] = {}
        for file, var in self._router_prefixes:
            by_stem.setdefault(Path(file).stem, []).append((file, var))

        def target_key(file: str, target: str) -> tuple[str, str] | None:
            target = target.strip()
            if not target:
                return None
            if "." in target:
                mod, var = target.rsplit(".", 1)
                mod = mod.split(".")[-1]
                hits = [k for k in by_stem.get(mod, []) if k[1] == var]
                return hits[0] if hits else None
            key = (file, target)
            if key in self._router_prefixes:
                return key
            # 裸名可能定义在别的文件（`include_router(api_router)` 与
            # `api_router = APIRouter()` 分居两处），全局唯一匹配才认。
            hits = [k for k in self._router_prefixes if k[1] == target]
            return hits[0] if len(hits) == 1 else None

        def prefixes(file: str, var: str, seen: frozenset) -> str:
            key = (file, var)
            if key in seen or key not in self._router_prefixes:
                return ""
            seen = seen | {key}
            own = self._resolve_prefix(self._router_prefixes[key])
            for inc_file, inc_obj, inc_target, inc_prefix in self._includes:
                if target_key(inc_file, inc_target) != key:
                    continue
                parent = prefixes(inc_file, inc_obj, seen)
                return self.join_path(self.join_path(parent, self._resolve_prefix(inc_prefix)), own)
            return own

        # 本语言接口 → 补完前缀的新版本；其余语言原样透传（finalize 会按语言
        # 依次调用，这里返回全量列表，不能把别人的接口吞掉）
        rebuilt: dict[int, Endpoint] = {}
        for key, raw, ep in self._route_sites:
            # FastAPI 里 `@router.get("/")` 与 `@router.get("")` 等价（都是 router 根）
            path = self.join_path(prefixes(key[0], key[1], frozenset()), raw.strip("/"))
            if path == ep.path:
                continue
            rebuilt[id(ep)] = replace(ep, path=path, id=make_endpoint_id(
                ep.http_method, path, f"{ep.location.file}:{ep.handler_method}",
            ))
        return [rebuilt.get(id(ep), ep) for ep in endpoints]

    # ---------- 符号 ----------
    def _pydantic_names(self, root: Node, source: bytes) -> frozenset[str]:
        """本文件里继承 pydantic BaseModel / SQLModel 的类名。

        FastAPI 把模型参数当 body。跨文件的模型这里看不到，那类参数会落到
        unknown —— 这是刻意的：宁可下游多问一句，也不能把 body 说成 query。
        """
        names: set[str] = set()
        for c in self.captures(root, "class").get("c", []):
            sc = c.child_by_field_name("superclasses")
            if sc is None:
                continue
            bases = {self.text(b, source).split(".")[-1].split("(")[0].strip()
                     for b in sc.named_children}
            if bases & {"BaseModel", "SQLModel"}:
                names.add(self._func_name(c, source))
        return frozenset(names)

    def extract_symbols(self, root, source, rel_path, package="") -> list[Symbol]:
        symbols: list[Symbol] = []
        pkg = package.replace("/", ".") if package else ""
        pydantic = self._pydantic_names(root, source)
        for c in self.captures(root, "class").get("c", []):
            name = self._func_name(c, source)
            if not name:
                continue
            bases: list[str] = []
            superclasses = c.child_by_field_name("superclasses")
            if superclasses:
                for b in superclasses.named_children:
                    bases.append(self.text(b, source))
            qn = f"{pkg}.{name}" if pkg else name
            symbols.append(Symbol(
                kind="class", name=name, qualified_name=qn, language=self.name,
                location=self.loc(c, rel_path), extends=bases,
            ))
            body = c.child_by_field_name("body")
            if body:
                for f in [x for x in body.named_children if x.type == "function_definition"]:
                    fn = self._func_name(f, source)
                    if not fn:
                        continue
                    params, ret = self._param_types(f, source)
                    symbols.append(Symbol(
                        kind="method", name=fn, qualified_name=f"{qn}.{fn}",
                        language=self.name, location=self.loc(f, rel_path),
                        params=params, return_type=ret, entities=self._entities(params, ret),
                        param_details=self._params(f, source, pydantic=pydantic),
                        doc=self._doc_of(f, source),
                    ))
                # 类属性声明（`repo: UserRepo`）：作为字段符号，供 self.repo 解析类型
                for stmt in body.named_children:
                    assign = next(
                        (x for x in stmt.named_children if x.type == "assignment"), None
                    )
                    if assign is None:
                        continue
                    lnode = assign.child_by_field_name("left")
                    tnode = assign.child_by_field_name("type")
                    if lnode is None or tnode is None or lnode.type != "identifier":
                        continue
                    fname = self.text(lnode, source)
                    symbols.append(Symbol(
                        kind="field", name=fname, qualified_name=fname,
                        language=self.name, location=self.loc(assign, rel_path),
                        declared_type=self.text(tnode, source).strip(),
                    ))

        # 类内方法已索引，顶层函数跳过它们
        class_methods: set[int] = set()
        for c in self.captures(root, "class").get("c", []):
            body = c.child_by_field_name("body")
            if body:
                for f in body.named_children:
                    if f.type == "function_definition":
                        class_methods.add(f.id)

        for f in self.captures(root, "func").get("f", []):
            if f.id in class_methods:
                continue
            name = self._func_name(f, source)
            if not name:
                continue
            params, ret = self._param_types(f, source)
            qn = f"{pkg}.{name}" if pkg else name
            route_name, route_path = self._route_of(f, source)
            details = self._params(
                f, source, route_name=route_name, route_path=route_path, pydantic=pydantic,
            )
            if route_name == "route":   # Flask：来源写在函数体的 request.* 里
                known = {p.name for p in details}
                details.extend(
                    p for p in self._flask_params(f, source, route_path) if p.name not in known
                )
            symbols.append(Symbol(
                kind="function", name=name, qualified_name=qn, language=self.name,
                location=self.loc(f, rel_path), params=params, return_type=ret,
                entities=self._entities(params, ret), param_details=details,
                doc=self._doc_of(f, source),
            ))
        return symbols

    # ---------- 实体定义 ----------
    def _class_fields(self, node: Node, source: bytes) -> list[FieldInfo]:
        """类体里的字段声明：`name: str`、`age: int = 0`、`n: str = Field(...)`。

        方法、`pass`、`class Config` 之类都不是数据字段。字段上的 `Field(...)`
        原样保留（截断），下游能直接看到长度/正则/范围这类校验约束。
        """
        out: list[FieldInfo] = []
        body = node.child_by_field_name("body")
        if body is None:
            return out
        for stmt in body.named_children:
            target = stmt
            if stmt.type == "expression_statement":
                target = next(
                    (x for x in stmt.named_children if x.type == "assignment"), None
                )
            if target is None or target.type != "assignment":
                continue
            left = target.child_by_field_name("left")
            tnode = target.child_by_field_name("type")
            if left is None or tnode is None or left.type != "identifier":
                continue
            anns: list[str] = []
            value = target.child_by_field_name("value") or target.child_by_field_name("right")
            if value is not None and value.type == "call":
                fn = value.child_by_field_name("function")
                fname = self.text(fn, source).split(".")[-1] if fn is not None else ""
                if fname in ("Field", "Annotated"):
                    anns.append(self.text(value, source)[:80])
            out.append(FieldInfo(
                name=self.text(left, source),
                type=self.text(tnode, source).strip(),
                annotations=anns,
            ))
        return out

    def extract_entities(
        self, root: Node, source: bytes, rel_path: str, package: str = ""
    ) -> list[EntityDef]:
        """导出类定义及其字段（pydantic 模型、dataclass、ORM 实体同形处理）。"""
        pkg = package.replace("/", ".") if package else ""
        out: list[EntityDef] = []
        for c in self.captures(root, "class").get("c", []):
            name = self._func_name(c, source)
            if not name:
                continue
            bases: list[str] = []
            sc = c.child_by_field_name("superclasses")
            if sc is not None:
                for b in sc.named_children:
                    bases.append(self.text(b, source).split("(")[0].strip())
            is_enum = any(b.split(".")[-1] in ("Enum", "StrEnum", "IntEnum") for b in bases)
            out.append(EntityDef(
                qualified_name=f"{pkg}.{name}" if pkg else name,
                name=name,
                package=pkg,
                kind="enum" if is_enum else "class",
                language=self.name,
                extends=bases,
                fields=self._class_fields(c, source),
                location=self.loc(c, rel_path),
            ))
        return out

    # ---------- 调用 ----------
    def extract_calls(self, root, source, rel_path, package="") -> list[CallSite]:
        calls: list[CallSite] = []
        for c in self.captures(root, "call").get("c", []):
            fn = c.child_by_field_name("function")
            if fn is None:
                continue
            if fn.type == "attribute":
                obj = fn.child_by_field_name("object")
                receiver = self.text(obj, source) if obj else ""
                attr = fn.child_by_field_name("attribute")
                method = self.text(attr, source) if attr else ""
            else:
                receiver, method = "", self.text(fn, source)
            if method:
                calls.append(CallSite(
                    receiver=receiver, method=method, location=self.loc(c, rel_path)
                ))
        return calls

    # ---------- 局部变量 ----------
    def extract_locals(self, root, source, rel_path, package="") -> list[LocalVar]:
        """Python 局部/实例变量类型：`service = UserService()`、`self.repo = UserRepo()`。"""
        out: list[LocalVar] = []
        for node in self.walk(root):
            if node.type != "assignment":
                continue
            left = node.child_by_field_name("left")
            if left is None:
                continue
            name = ""
            if left.type == "identifier":
                name = self.text(left, source)
            elif left.type == "attribute":
                attr = left.child_by_field_name("attribute")
                if attr is not None:
                    name = self.text(attr, source)
            if not name:
                continue
            type_name = ""
            tnode = node.child_by_field_name("type")
            if tnode is not None:
                type_name = self.text(tnode, source).strip()
            if not type_name:
                type_name = self._ctor_type(node.child_by_field_name("right"), source)
            if type_name:
                out.append(LocalVar(name, type_name, self.loc(node, rel_path)))
        return out

    def _ctor_type(self, right: Node | None, source: bytes) -> str:
        """从 `Type(...)` 调用里取类名；非类构造返回空串。"""
        if right is None or right.type != "call":
            return ""
        fn = right.child_by_field_name("function")
        if fn is None or fn.type != "identifier":
            return ""
        name = self.text(fn, source)
        return name if name[:1].isupper() else ""

    def layer_hint(self, name, annotations, symbols_by_name):
        low = name.lower()
        if "view" in low or "handler" in low or "api" in low:
            return "controller"
        if "repo" in low or "dao" in low:
            return "mapper"
        if "service" in low:
            return "service_impl" if "impl" in low else "service"
        return "unknown"
