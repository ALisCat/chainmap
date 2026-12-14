"""TypeScript / NestJS + Express 适配器。

接口发现：@Controller + @Get/@Post（NestJS），router.get/post（Express）
实现绑定：implements + 类型注解 + 构造函数注入
"""
from __future__ import annotations

import re
from dataclasses import replace

from tree_sitter import Language, Node

import tree_sitter_typescript as tsts

from ..core.adapter import LanguageAdapter, clean_doc, doc_body, path_param_names
from ..models import (
    CallSite, Endpoint, EntityDef, EntityRef, FieldInfo, LocalVar, Location,
    ParamInfo, Symbol, make_endpoint_id,
)

HTTP_DECORATORS = {"get", "post", "put", "delete", "patch", "requestmapping"}
ROUTE_METHODS = {"get", "post", "put", "delete", "patch", "use"}

# NestJS 参数装饰器 → 输入来源。这里的判断依据比 Java 更硬：装饰器就是绑定方式。
PARAM_DECORATOR_SOURCES = {
    "param": "path", "query": "query", "body": "body",
    "headers": "header", "header": "header",
    "cookie": "cookie", "session": "cookie",
    "uploadedfile": "form", "uploadedfiles": "form",
}

# 这些装饰器注入的是框架对象（整个请求/响应/上传流），不是某个具名入参，
# 登记成参数只会让下游看到一个叫 `req` 的伪输入面。
SKIP_PARAM_DECORATORS = {"req", "request", "res", "response", "next", "ip", "hostparam"}

# 表达访问控制的装饰器：guard 本身就是鉴权/授权机制，名字不必再过滤。
AUTH_DECORATORS = {
    "useguards", "apibearerauth", "apibasicauth", "apicookieauth",
    "apisecurity", "apiauth",
}

# 不对外暴露的接口：Swagger 里隐藏，或整个控制器排除
HIDDEN_DECORATORS = {"apiexcludeendpoint", "apiexcludecontroller", "apihideproperty"}


class TypeScriptAdapter(LanguageAdapter):
    name = "typescript"
    extensions = (".ts", ".tsx", ".js", ".jsx", ".mts", ".cts", ".mjs", ".cjs")
    route_annotations = tuple(sorted(HTTP_DECORATORS | ROUTE_METHODS))

    def __init__(self) -> None:
        super().__init__()
        # NestJS 的全局前缀写在 main.ts，与 controller 不在同一文件，收尾时统一补
        self._global_prefix = ""
        # module.configure() 里的挂载点：(中间件, 路径或 @控制器, 方法)
        self._module_routes: list[tuple[str, str, str]] = []

    def make_language(self) -> Language:
        return Language(tsts.language_typescript())

    def queries(self) -> dict[str, str]:
        return {
            "class": "(class_declaration) @c",
            "interface": "(interface_declaration) @i",
            "method": "(method_definition) @m",
            "decorator": "(decorator) @d",
            "call": "(call_expression) @c",
            "string": "(string) @s",
        }

    # ---------- 工具 ----------
    def _name(self, node: Node, source: bytes) -> str:
        n = node.child_by_field_name("name")
        if n is None:
            # 取第一个标识符类子节点
            for ch in node.named_children:
                if ch.type in ("type_identifier", "property_identifier", "identifier"):
                    return self.text(ch, source)
            return ""
        return self.text(n, source)

    def _strings(self, node: Node, source: bytes) -> list[str]:
        out: list[str] = []
        stack = [node]
        while stack:
            n = stack.pop()
            if n.type in ("string", "template_string"):
                val = self.unwrap_string(n, source)
                if val and val not in out:
                    out.append(val)
            stack.extend(reversed(n.children))
        return out

    def _heritage(self, node: Node, source: bytes) -> tuple[list[str], list[str]]:
        impl: list[str] = []
        ext: list[str] = []
        for ch in node.named_children:
            if ch.type != "class_heritage":
                continue
            for clause in ch.named_children:
                if clause.type == "implements_clause":
                    for t in clause.named_children:
                        impl.append(self.text(t, source))
                elif clause.type == "extends_clause":
                    for t in clause.named_children:
                        ext.append(self.text(t, source))
        return impl, ext

    def _method_types(self, node: Node, source: bytes) -> tuple[list[str], str]:
        params: list[str] = []
        ret = ""
        plist = node.child_by_field_name("parameters")
        if plist:
            for p in plist.named_children:
                if p.type in ("required_parameter", "optional_parameter"):
                    t = p.child_by_field_name("type")
                    if t is None:
                        continue
                    if t.named_child_count > 0:
                        inner = t.named_children[0]
                        params.append(self.text(inner, source))
                    else:
                        params.append(self.text(t, source))
        rt = node.child_by_field_name("return_type")
        if rt is not None:
            if rt.named_child_count > 0:
                ret = self.text(rt.named_children[0], source)
            else:
                ret = self.text(rt, source)
        return params, ret

    def _entities(self, params: list[str], ret: str) -> list[EntityRef]:
        skip = {"string", "number", "boolean", "void", "any", "unknown", "never", "Promise"}
        out: list[EntityRef] = []
        seen: set[tuple[str, str]] = set()
        for p in params:
            for n in re.findall(r"\b([A-Z][A-Za-z0-9_]*)\b", p or ""):
                if n not in skip and (n, "param") not in seen:
                    seen.add((n, "param"))
                    out.append(EntityRef(name=n, role="param"))
        for n in re.findall(r"\b([A-Z][A-Za-z0-9_]*)\b", ret or ""):
            if n not in skip and (n, "return") not in seen:
                seen.add((n, "return"))
                out.append(EntityRef(name=n, role="return"))
        return out

    # ---------- 请求输入面 ----------
    def _decorator_call(self, node: Node, source: bytes) -> tuple[str, str]:
        """拆出装饰器的 (名字, 第一个字符串参数)。`@Query('page')` → ('Query','page')。"""
        for ch in node.named_children:
            if ch.type == "call_expression":
                fn = ch.child_by_field_name("function")
                name = self.text(fn, source).split(".")[-1] if fn is not None else ""
                arg = ""
                args = ch.child_by_field_name("arguments")
                if args is not None:
                    for a in args.named_children:
                        if a.type in ("string", "template_string"):
                            arg = self.unwrap_string(a, source)
                            break
                return name, arg
            if ch.type in ("identifier", "member_expression"):
                return self.text(ch, source).split(".")[-1], ""
        return "", ""

    def _type_text(self, node: Node | None, source: bytes) -> str:
        """取类型注解里的类型文本，去掉 `: ` 前缀与 Promise/泛型外壳。"""
        if node is None:
            return ""
        if node.type == "type_annotation":
            if node.named_child_count > 0:
                node = node.named_children[0]
            else:
                return self.text(node, source).lstrip(":").strip()
        return self.text(node, source).strip()

    def _decorator_obj(self, dec: Node, source: bytes) -> dict[str, str]:
        """取装饰器对象参数里的键值：`@ApiOperation({ summary: 'x' })` → {"summary": "x"}。

        这是 NestJS 里与 Spring `@Operation` 等价的一处：接口标题、说明、废弃标记
        都写在对象字面量里，不解析就只能得到空标题。
        """
        out: dict[str, str] = {}
        for ch in dec.named_children:
            if ch.type != "call_expression":
                continue
            args = ch.child_by_field_name("arguments")
            if args is None:
                continue
            for a in args.named_children:
                if a.type != "object":
                    continue
                for pair in a.named_children:
                    if pair.type != "pair":
                        continue
                    kids = pair.named_children
                    if len(kids) < 2:
                        continue
                    key = self.text(kids[0], source).strip("'\"")
                    val = kids[1]
                    if val.type in ("string", "template_string"):
                        out[key] = self.unwrap_string(val, source)
                    else:
                        out[key] = self.text(val, source)
        return out

    def _first_arg_text(self, dec: Node, source: bytes) -> str:
        """取装饰器第一个参数的源码文本（`@UseGuards(JwtAuthGuard)` → `JwtAuthGuard`）。"""
        for ch in dec.named_children:
            if ch.type != "call_expression":
                continue
            args = ch.child_by_field_name("arguments")
            if args is None:
                continue
            first = next(iter(args.named_children), None)
            if first is not None:
                return self.text(first, source).strip()
        return ""

    def _method_doc(self, method: Node, source: bytes) -> str:
        """取方法上方 `/** */` 注释：跳过紧邻的装饰器再向前找注释节点。"""
        parent = method.parent
        if parent is None:
            return ""
        siblings = list(parent.named_children)
        try:
            idx = next(i for i, s in enumerate(siblings) if s.id == method.id)
        except StopIteration:
            return ""
        j = idx - 1
        while j >= 0 and siblings[j].type == "decorator":
            j -= 1
        if j < 0 or siblings[j].type != "comment":
            return ""
        return clean_doc(self.text(siblings[j], source))

    def _semantics(
        self, decs: list[Node], doc: str, source: bytes
    ) -> tuple[dict, dict, list[dict[str, str]]]:
        """从方法装饰器与注释提炼 (语义字段, annotation_args, auth)。

        `@ApiOperation({summary/description/deprecated})` 优先，注释兜底；
        `@ApiTags` 进 tags；guard 类装饰器进 auth；`@ApiExcludeEndpoint` 进 hidden。
        """
        kw: dict[str, str] = {}
        tags: list[str] = []
        auth: list[dict[str, str]] = []
        hidden = False
        for d in decs:
            name, _arg = self._decorator_call(d, source)
            low = name.lower()
            if low == "apioperation":
                kw = self._decorator_obj(d, source)
            elif low == "apitags":
                for s in self._strings(d, source):
                    if s and s not in tags:
                        tags.append(s)
            elif low in AUTH_DECORATORS:
                auth.append({"annotation": name, "expr": self._first_arg_text(d, source)})
            elif low in HIDDEN_DECORATORS:
                hidden = True

        body = doc_body(doc)
        title = kw.get("summary", "")
        desc = kw.get("description", "")
        if not title and body:
            title = body[0]
            body = body[1:]
        if not desc:
            rest = [ln for ln in body if not ln.lower().startswith("@deprecated")]
            if rest:
                desc = "\n".join(rest)
        deprecated = (
            kw.get("deprecated", "").strip().lower() == "true"
            or "@deprecated" in (doc or "").lower()
        )
        return (
            {
                "title": title,
                "description": desc,
                "tags": tags,
                "deprecated": deprecated,
                "hidden": hidden,
            },
            kw,
            auth,
        )

    def _method_route(self, method: Node, source: bytes) -> tuple[str, str]:
        """取方法上方的路由装饰器 (名字, 路径)。

        装饰器在 class_body 里是方法的兄弟节点，且必须紧邻其前：中间隔着别的
        方法就说明不属于它。按"向前收集连续 decorator"来配对。
        """
        parent = method.parent
        if parent is None:
            return "", ""
        siblings = list(parent.named_children)
        try:
            idx = next(i for i, s in enumerate(siblings) if s.id == method.id)
        except StopIteration:
            return "", ""
        for j in range(idx - 1, -1, -1):
            s = siblings[j]
            if s.type != "decorator":
                break
            name, arg = self._decorator_call(s, source)
            if name.lower() in HTTP_DECORATORS:
                return name.lower(), arg
        return "", ""

    def _params(self, node: Node, source: bytes, route_path: str = "") -> list[ParamInfo]:
        """解析方法形参，给出每个参数的来源与类型。

        优先级：参数装饰器 > 路径模板。两者都不命中就是 unknown —— Express 风格
        的 handler 从 `req.body` 里自己取字段，静态扫描拿不到字段名，硬猜会给出
        一个不存在的参数名，比空着更糟。
        """
        plist = node.child_by_field_name("parameters")
        if plist is None:
            return []
        path_names = path_param_names(route_path)
        out: list[ParamInfo] = []
        for p in plist.named_children:
            if p.type not in ("required_parameter", "optional_parameter"):
                continue
            pnode = p.child_by_field_name("pattern")
            name = ""
            if pnode is not None:
                name = self.text(pnode, source)
            if not name:
                first = next(
                    (c for c in p.named_children
                     if c.type in ("identifier", "property_identifier")), None
                )
                name = self.text(first, source) if first is not None else ""
            if not name:
                continue
            ptype = self._type_text(p.child_by_field_name("type"), source)
            kind = "unknown"
            anns: list[str] = []
            skip = False
            for d in p.named_children:
                if d.type != "decorator":
                    continue
                dname, _darg = self._decorator_call(d, source)
                key = dname.lower()
                raw = self.text(d, source).lstrip("@").strip()[:60]
                if key in SKIP_PARAM_DECORATORS:
                    skip = True
                    break
                if key in PARAM_DECORATOR_SOURCES:
                    kind = PARAM_DECORATOR_SOURCES[key]
                    anns.append(raw)
                else:
                    # 项目自定义装饰器（`@User('id')` 从 JWT 取用户、`@Tenant()`
                    # 从域名取租户）无法判断来源，但原文必须留下：下游据此知道
                    # 这个参数是"别处注入的"，而不是从请求里读的字段。
                    anns.append(raw)
            if skip:
                continue
            if kind == "unknown" and name in path_names:
                kind = "path"
            # `age?: number` 与 `number | undefined` 都是可选
            required = p.type == "required_parameter" and "undefined" not in ptype
            out.append(ParamInfo(
                name=name, type=ptype, source=kind, annotations=anns,
                required=required,
            ))
        return out

    # ---------- 实体定义 ----------
    def _fields_of(self, body: Node | None, source: bytes) -> list[FieldInfo]:
        """class 的属性声明与 interface 的属性签名都是数据字段。

        构造函数参数（`constructor(private svc: Svc)`）不是数据结构，是依赖注入，
        落在 `required_parameter` 上，这里天然不会收进来。
        """
        out: list[FieldInfo] = []
        if body is None:
            return out
        for ch in body.named_children:
            if ch.type not in ("public_field_definition", "property_signature"):
                continue
            nnode = ch.child_by_field_name("name")
            if nnode is None:
                continue
            anns: list[str] = []
            for d in ch.named_children:
                if d.type == "decorator":
                    raw = self.text(d, source).lstrip("@").strip()[:60]
                    if raw:
                        anns.append(raw)
            out.append(FieldInfo(
                name=self.text(nnode, source),
                type=self._type_text(ch.child_by_field_name("type"), source),
                annotations=anns,
            ))
        return out

    def extract_entities(
        self, root, source, rel_path, package=""
    ) -> list[EntityDef]:
        """导出 class / interface 定义及字段（DTO、实体、接口契约）。"""
        pkg = package.replace("/", ".").removesuffix(".index") if package else ""
        out: list[EntityDef] = []
        for key, cap, kind in (("class", "c", "class"), ("interface", "i", "interface")):
            for decl in self.captures(root, key).get(cap, []):
                name = self._name(decl, source)
                if not name:
                    continue
                impl, ext = self._heritage(decl, source)
                out.append(EntityDef(
                    qualified_name=f"{pkg}.{name}" if pkg else name,
                    name=name,
                    package=pkg,
                    kind=kind,
                    language=self.name,
                    extends=ext,
                    implements=impl,
                    fields=self._fields_of(decl.child_by_field_name("body"), source),
                    location=self.loc(decl, rel_path),
                ))
        return out

    # ---------- 接口发现 ----------
    def extract_endpoints(self, root, source, rel_path, package="") -> list[Endpoint]:
        endpoints: list[Endpoint] = []
        self._collect_module_middlewares(root, source)
        # NestJS：装饰器与 class / method 是兄弟节点，按位置关联
        def decorator_name(node: Node) -> str:
            txt = self.text(node, source).lower()
            for a in HTTP_DECORATORS | {"controller", "restcontroller"}:
                if "@" + a in txt:
                    return a
            return ""

        for cls in self.captures(root, "class").get("c", []):
            cls_name = self._name(cls, source)
            # 向上找兄弟装饰器（export_statement 或 program 下）
            parent = cls.parent
            base = ""
            cls_tags: list[str] = []
            cls_hidden = False
            if parent is not None:
                for sib in parent.named_children:
                    if sib.type != "decorator":
                        continue
                    dec_name, _ = self._decorator_call(sib, source)
                    low = dec_name.lower()
                    if low in ("controller", "restcontroller"):
                        strs = self._strings(sib, source)
                        base = strs[0] if strs else ""
                    elif low == "apitags":
                        # 类级分组向所有方法继承，方法级再各自追加
                        cls_tags.extend(s for s in self._strings(sib, source) if s)
                    elif low in HIDDEN_DECORATORS:
                        cls_hidden = True
            body = cls.child_by_field_name("body")
            if body is None:
                continue
            pending_decorators: list[Node] = []
            for ch in body.named_children:
                if ch.type == "decorator":
                    pending_decorators.append(ch)
                elif ch.type == "method_definition":
                    decs = pending_decorators
                    pending_decorators = []
                    hit = ""
                    hit_dec = None
                    for d in decs:
                        dn = decorator_name(d)
                        if dn in HTTP_DECORATORS:
                            hit, hit_dec = dn, d
                            break
                    if not hit:
                        continue
                    strs = self._strings(hit_dec, source) if hit_dec else []
                    sub = strs[0] if strs else ""
                    # NestJS 里 `@Get()` 与 `@Get('/')` 映射同一条路由，归一后再拼
                    path = self.join_path(base, sub.strip("/"))
                    mn = self._name(ch, source)
                    params, ret = self._method_types(ch, source)
                    qname = f"{package}.{cls_name}.{mn}" if package else f"{cls_name}.{mn}"
                    sem, kw, auth = self._semantics(
                        decs, self._method_doc(ch, source), source
                    )
                    if not sem["tags"]:
                        sem["tags"] = list(cls_tags)
                    if cls_hidden:
                        sem["hidden"] = True
                    endpoints.append(Endpoint(
                        id=make_endpoint_id(hit.upper(), path, qname),
                        http_method=hit.upper(), path=path,
                        handler_class=f"{package}.{cls_name}" if package else cls_name,
                        handler_method=mn, language=self.name, location=self.loc(ch, rel_path),
                        annotations=[hit], entities=self._entities(params, ret),
                        title=sem["title"], description=sem["description"],
                        tags=sem["tags"], deprecated=sem["deprecated"],
                        hidden=sem["hidden"], auth=auth,
                        annotation_args=(
                            {"apioperation": kw}
                            if kw and self.emit_annotation_args else {}
                        ),
                    ))
        # Express router.get(...)
        for c in self.captures(root, "call").get("c", []):
            fn = c.child_by_field_name("function")
            if fn is None or fn.type != "member_expression":
                continue
            prop = fn.child_by_field_name("property")
            method = self.text(prop, source) if prop else ""
            if method.lower() not in ROUTE_METHODS:
                continue
            args = c.child_by_field_name("arguments")
            path = ""
            if args:
                strs = self._strings(args, source)
                path = strs[0] if strs else ""
            if not path:
                continue
            qname = f"{package}.{method}{path}" if package else f"{method}{path}"
            endpoints.append(Endpoint(
                id=make_endpoint_id(method.upper(), path, qname),
                http_method=method.upper(), path=path,
                handler_class=package or rel_path, handler_method=method,
                language=self.name, location=self.loc(c, rel_path),
                annotations=[method],
            ))
        # `app.setGlobalPrefix('api')`：NestJS 的全局前缀写在 bootstrap 里，
        # 各 controller 只写自己的段。不补的话产出 `/articles`，真实路由是 `/api/articles`。
        for c in self.captures(root, "call").get("c", []):
            fn = c.child_by_field_name("function")
            if fn is None or fn.type != "member_expression":
                continue
            prop = fn.child_by_field_name("property")
            if prop is None or self.text(prop, source) != "setGlobalPrefix":
                continue
            args = c.child_by_field_name("arguments")
            if args is None:
                continue
            strs = self._strings(args, source)
            if strs and strs[0].strip("/"):
                self._global_prefix = strs[0].strip("/")
        return endpoints

    def _collect_module_middlewares(self, root: Node, source: bytes) -> None:
        """收集 `consumer.apply(X).forRoutes(...)` 的挂载点。

        NestJS 的鉴权不写在 controller 上，而写在 module 的 `configure()` 里，
        并且精确到"路径 + 方法"：

            consumer.apply(AuthMiddleware).forRoutes(
              {path: 'articles/feed', method: RequestMethod.GET},
              {path: 'articles', method: RequestMethod.POST},
            )

        只看 controller 会得到 `auth=[]`，下游据此判断"这些写接口没有拦截"，
        而实际上它们全都要登录——这是最危险的一类误判。
        """
        for node in self.walk(root):
            if node.type != "call_expression":
                continue
            fn = node.child_by_field_name("function")
            if fn is None or fn.type != "member_expression":
                continue
            prop = fn.child_by_field_name("property")
            if prop is None or self.text(prop, source) != "forRoutes":
                continue
            obj = fn.child_by_field_name("object")
            if obj is None:
                continue
            m = re.search(r"\.apply\(\s*([A-Za-z_$][\w.$]*)", self.text(obj, source), re.S)
            if m is None:
                continue
            mw = m.group(1)
            args = node.child_by_field_name("arguments")
            if args is None:
                continue
            for a in args.named_children:
                if a.type == "object":
                    path, method = "", "ALL"
                    for pair in a.named_children:
                        if pair.type != "pair":
                            continue
                        k = pair.child_by_field_name("key")
                        v = pair.child_by_field_name("value")
                        if k is None or v is None:
                            continue
                        key = self.text(k, source).strip("'\"")
                        if key == "path":
                            path = self.unwrap_string(v, source)
                        elif key == "method":
                            method = self.text(v, source).split(".")[-1].upper()
                    if path:
                        self._module_routes.append((mw, path, method))
                elif a.type == "string":
                    self._module_routes.append((mw, self.unwrap_string(a, source), "ALL"))
                elif a.type == "identifier":
                    # `forRoutes(ArticleController)`：整个 controller 全方法
                    self._module_routes.append((mw, "@" + self.text(a, source), "ALL"))

    def _module_auth(self, ep: Endpoint, rel_path: str) -> list[str]:
        """按注册的「路径 + 方法」给接口补鉴权。"""
        out: list[str] = []
        for mw, pat, method in self._module_routes:
            if method not in ("ALL", ep.http_method):
                continue
            if pat.startswith("@"):
                if pat[1:] and pat[1:] in (ep.handler_class or ""):
                    out.append(mw)
            elif pat.strip("/") == rel_path.strip("/"):
                out.append(mw)
        return out

    def finalize(self, endpoints: list[Endpoint]) -> list[Endpoint]:
        """补 NestJS 全局前缀（`app.setGlobalPrefix('api')`）与模块级中间件。

        全局前缀不属于任何 controller，写在 main.ts 的 bootstrap 里；
        中间件挂在 module 上，都只能在收尾阶段统一处理。
        """
        prefix = self._global_prefix
        out: list[Endpoint] = []
        for ep in endpoints:
            if ep.language != self.name:
                out.append(ep)          # 别的语言的接口不归这里管
                continue
            rel = ep.path
            if prefix:
                head = "/" + prefix.strip("/")
                if rel == head or not rel.strip("/"):
                    path = head
                elif rel.lstrip("/").startswith(prefix.strip("/") + "/"):
                    path = rel          # 已经手写了全前缀，不重复叠加
                else:
                    path = self.join_path(head, rel)
                rel = path[len(head):] or "/"
            else:
                path = ep.path
            auth = list(ep.auth)
            known = {a.get("expr") for a in auth}
            for mw in self._module_auth(ep, rel):
                if mw in known:
                    continue
                known.add(mw)
                auth.append({"annotation": "middleware", "expr": mw})
            if path == ep.path and len(auth) == len(ep.auth):
                out.append(ep)
                continue
            out.append(replace(ep, path=path, auth=auth, id=make_endpoint_id(
                ep.http_method, path,
                f"{ep.location.file}:{ep.handler_class}.{ep.handler_method}",
            )))
        return out

    # ---------- 符号 ----------
    def extract_symbols(self, root, source, rel_path, package="") -> list[Symbol]:
        symbols: list[Symbol] = []
        pkg = package.replace("/", ".").removesuffix(".index") if package else ""
        for key, cap, kind in (("class", "c", "class"), ("interface", "i", "interface")):
            for decl in self.captures(root, key).get(cap, []):
                name = self._name(decl, source)
                if not name:
                    continue
                impl, ext = self._heritage(decl, source)
                qn = f"{pkg}.{name}" if pkg else name
                symbols.append(Symbol(
                    kind=kind, name=name, qualified_name=qn, language=self.name,
                    location=self.loc(decl, rel_path), implements=impl, extends=ext,
                ))
                body = decl.child_by_field_name("body")
                if body:
                    for m in [x for x in body.named_children if x.type == "method_definition"]:
                        mn = self._name(m, source)
                        if not mn:
                            continue
                        params, ret = self._method_types(m, source)
                        _, route_path = self._method_route(m, source)
                        symbols.append(Symbol(
                            kind="method", name=mn, qualified_name=f"{qn}.{mn}",
                            language=self.name, location=self.loc(m, rel_path),
                            params=params, return_type=ret, entities=self._entities(params, ret),
                            param_details=self._params(m, source, route_path),
                            doc=self._method_doc(m, source),
                        ))
                        # 构造函数注入的参数登记为 field，供链路解析做变量→类型绑定
                        if mn == "constructor":
                            plist = m.child_by_field_name("parameters")
                            if plist:
                                from ..models import Symbol as _S
                                for p in plist.named_children:
                                    if p.type not in ("required_parameter", "optional_parameter"):
                                        continue
                                    pn = p.child_by_field_name("pattern")
                                    pt = p.child_by_field_name("type")
                                    if pn is None or pt is None:
                                        continue
                                    pname = self.text(pn, source)
                                    tnode = pt.named_children[0] if pt.named_children else pt
                                    symbols.append(_S(
                                        kind="field", name=pname, qualified_name=pname,
                                        language=self.name, location=self.loc(p, rel_path),
                                        declared_type=self.text(tnode, source),
                                    ))
        for f in self.captures(root, "call").get("c", []):
            pass
        return symbols

    # ---------- 调用 ----------
    def extract_calls(self, root, source, rel_path, package="") -> list[CallSite]:
        calls: list[CallSite] = []
        for c in self.captures(root, "call").get("c", []):
            fn = c.child_by_field_name("function")
            if fn is None:
                continue
            if fn.type == "member_expression":
                obj = fn.child_by_field_name("object")
                receiver = self.text(obj, source) if obj else ""
                prop = fn.child_by_field_name("property")
                method = self.text(prop, source) if prop else ""
            else:
                receiver, method = "", self.text(fn, source)
            if receiver.startswith("this."):
                receiver = receiver[5:]
            if method:
                calls.append(CallSite(
                    receiver=receiver, method=method, location=self.loc(c, rel_path)
                ))
        return calls

    # ---------- 局部变量 ----------
    def extract_locals(self, root, source, rel_path, package="") -> list[LocalVar]:
        """TS 局部变量：`const svc = new UserService()` 或带类型注解的声明。"""
        out: list[LocalVar] = []
        for node in self.walk(root):
            if node.type != "variable_declarator":
                continue
            nnode = node.child_by_field_name("name")
            if nnode is None:
                continue
            type_name = ""
            tnode = node.child_by_field_name("type")
            if tnode is not None:
                inner = tnode.child_by_field_name("type") if tnode.type == "type_annotation" else tnode
                type_name = self.text(inner, source).strip() if inner else ""
            if not type_name:
                value = node.child_by_field_name("value")
                if value is not None and value.type == "new_expression":
                    ctor = value.child_by_field_name("constructor")
                    if ctor is not None:
                        type_name = self.text(ctor, source).strip()
            if type_name:
                out.append(LocalVar(
                    self.text(nnode, source), type_name, self.loc(node, rel_path)
                ))
        return out

    def layer_hint(self, name, annotations, symbols_by_name):
        low = name.lower()
        if "controller" in low:
            return "controller"
        if "repo" in low or "dao" in low:
            return "mapper"
        if "service" in low:
            return "service_impl" if "impl" in low else "service"
        return "unknown"
